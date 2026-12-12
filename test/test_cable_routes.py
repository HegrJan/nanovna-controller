import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
import numpy as np
import deembed
from test.test_deembed import VF, direct_antenna, gamma, rg58


@unittest.skipUnless(importlib.util.find_spec("flask"), "Flask is not installed")
class TestCableRoutes(unittest.TestCase):
    """ The cable requests and the sweep, with a simulated NanoVNA. """

    @classmethod
    def setUpClass(cls):
        # main.py reads its configuration from the base directory when imported
        cls.base_dir = tempfile.mkdtemp()
        os.mkdir(cls.base_dir + "/static")
        with open(cls.base_dir + "/config.ini", "w") as f:
            f.write("[DEFAULT]\nworkdir={}\nlistenhost=localhost\nlistenport=0\n".format(cls.base_dir))
        with open(cls.base_dir + "/userconfig.json", "w") as f:
            json.dump({"port": "TEST", "points": 101}, f)
        argv = sys.argv
        sys.argv = ["main.py", cls.base_dir]
        cls.handlers = list(logging.getLogger().handlers)
        try:
            import main
        finally:
            sys.argv = argv
        cls.main = main

    @classmethod
    def tearDownClass(cls):
        for handler in list(logging.getLogger().handlers):
            if handler not in cls.handlers:
                logging.getLogger().removeHandler(handler)
                handler.close()
        shutil.rmtree(cls.base_dir, ignore_errors=True)

    class FakeNanovna:
        """ Measures a load behind 10 m of cable. """
        def __init__(self, load):
            self.load = load
        def connect_if_necessary(self, port):
            pass
        def run_command(self, command, timeout=None):
            return []
        def sweep_range(self):
            return 50000, 300000000
        def measure_s11(self, start_hz, end_hz, points=101):
            f = np.linspace(start_hz, end_hz, points)
            return [float(v) for v in f], [complex(v) for v in self.load(f)]
        def measure_s11_segments(self, ranges, points=101):
            f, rc = [], []
            for start_hz, end_hz in ranges:
                a, b = self.measure_s11(start_hz, end_hz, points)
                f.extend(a)
                rc.extend(b)
            return f, rc

    def setUp(self):
        real = self.main.nanovna.__class__
        for name in ("reflection_coefficient_to_vswr", "reflection_coefficient_to_z",
                "reflection_coefficient_to_s11", "reflection_coefficient_to_c",
                "reflection_coefficient_to_l"):
            if hasattr(real, name) and not hasattr(self.FakeNanovna, name):
                setattr(self.FakeNanovna, name, staticmethod(getattr(real, name)))
        self.main.user_config.pop("cables", None)
        self.client = self.main.app.test_client()

    def connect(self, load):
        self.main.nanovna = self.FakeNanovna(load)

    def connect_open(self):
        self.connect(lambda f: rg58(10.0).embed_end(f, 1.0))

    def connect_antenna(self):
        self.connect(lambda f: rg58(10.0).embed(f, gamma(direct_antenna(f))))

    def measure(self, **values):
        form = {"name": "Mast", "cal_preset": "0", "method": "open_short",
            "cable_type": "rg58", "max_frequency_mhz": "60"}
        form.update(values)
        return self.client.post("/api/cables/measure", data=form).get_json()

    def sweep(self, **values):
        args = {"cal_preset": "0", "start_frequency_mhz": "7", "end_frequency_mhz": "15",
            "step_frequency_mhz": "1", "one_row": "false", "vswr_thresholds": ""}
        args.update(values)
        return self.client.get("/api/sweep", query_string=args).get_json()

    def rows(self, result):
        return {row["header"]: row["cells"] for row in result["rows"]}

    def test_measure_sweep_and_delete(self):
        self.connect_open()
        result = self.measure()
        self.assertFalse(result["error"], result.get("message"))
        self.assertEqual("open", result["far_end"])
        self.assertEqual("54.0", result["measured"]["impedance"])
        with open(self.base_dir + "/userconfig.json") as f:
            self.assertIn("Mast", json.load(f)["cables"])
        # Not part of the settings
        self.assertNotIn("cables", self.client.get("/api/config").get_json())

        self.connect_antenna()
        plain = self.sweep()
        self.assertNotIn("removed_cable", plain)
        self.assertNotIn("VSWR Range", self.rows(plain))
        removed = self.sweep(cable="Mast")
        self.assertEqual("Mast", removed["removed_cable"]["name"])
        rows = self.rows(removed)
        self.assertEqual(["VSWR", "VSWR Range", "Real Z", "Real Z Uncertainty", "Imag Z",
            "Imag Z Uncertainty"], [row["header"] for row in removed["rows"]][:6])
        z = direct_antenna(np.array([10e6]))[0]
        self.assertAlmostEqual(z.real, float(rows["Real Z"][3]), delta=0.02 * abs(z))
        self.assertAlmostEqual(z.imag, float(rows["Imag Z"][3]), delta=0.02 * abs(z))
        self.assertGreater(abs(float(self.rows(plain)["Real Z"][3]) - z.real), 0.1 * abs(z))
        # The simple sweep has just the VSWR row
        self.assertEqual(1, len(self.sweep(cable="Mast", one_row="true")["rows"]))

        self.assertEqual([], self.client.post("/api/cables/delete", data={"name": "Mast"}).get_json()["cables"])
        self.assertTrue(self.sweep(cable="Mast")["error"])
        self.assertTrue(self.client.post("/api/cables/delete", data={"name": "Mast"}).get_json()["error"])

    def test_suspicious_cable_keeps_the_saved_one(self):
        self.connect_open()
        self.assertFalse(self.measure()["error"])
        saved = self.main.user_config["cables"]["Mast"]
        # Something is still connected to the far end
        self.connect(lambda f: rg58(10.0, loss_factor=2.0).embed_end(f, 1.0))
        self.assertTrue(self.measure()["error"])
        self.assertEqual(saved, self.main.user_config["cables"]["Mast"])

    def test_reflection_above_one(self):
        # 7 to 14 MHz; larger than 1 at 9 and 10 MHz, best match at 12 MHz
        self.connect(lambda f: np.where(np.abs(f - 9.5e6) < 0.8e6, 1.02,
            0.3 + 0.1 * np.abs(f - 12e6) / 1e6) * np.exp(1j * f / 1e6))
        for one_row in ("true", "false"):
            result = self.sweep(one_row=one_row)
            self.assertFalse(result["error"], result.get("message"))
            vswr = self.rows(result)["VSWR"]
            self.assertEqual(["∞", "∞"], vswr[2:4])
            self.assertGreaterEqual(min(float(v.replace("∞", "inf")) for v in vswr), 1.0)
            self.assertEqual(["12.000 best match"], [h for h in result["headers"] if "best" in h])
        # Nothing is the best match when nothing matches
        self.connect(lambda f: np.full(len(f), 1.01 + 0.01j))
        self.assertNotIn("best", " ".join(self.sweep()["headers"]))

    def test_wrong_point_next_to_a_shown_frequency(self):
        # Points at 7.00, 7.08, ... MHz; only the one at 9.96 MHz is wrong, and
        # 10 MHz is halfway between it and the next one
        self.connect(lambda f: np.where(np.abs(f - 9.96e6) < 1e3, 1.02, 0.5) * np.exp(1j * f / 1e6))
        vswr = self.rows(self.sweep())["VSWR"]
        self.assertEqual("7.33", vswr[3])
        self.assertEqual({"3.00"}, set(vswr[:3] + vswr[4:]))

    def test_exact_reflections(self):
        # A perfect open, short and match, and a resistor; also next to other points
        for rc in (1.0, -1.0, 0.0, 0.5):
            for load in (lambda f: np.full(len(f), rc),
                    lambda f: np.where(np.arange(len(f)) % 2, rc, 0.3 + 0.2j)):
                self.connect(load)
                result = self.sweep()
                self.assertFalse(result["error"], (rc, result.get("message")))
                text = json.dumps(result)
                self.assertNotIn("nan", text)
                self.assertNotIn("inf", text)

    def test_vswr_is_within_its_range(self):
        self.connect_open()
        self.measure()
        self.connect_antenna()
        # Few measured points, far apart
        self.main.user_config["points"] = 11
        try:
            rows = self.rows(self.sweep(cable="Mast", start_frequency_mhz="1", end_frequency_mhz="30",
                step_frequency_mhz="0.6"))
        finally:
            self.main.user_config["points"] = 101
        for vswr, text in zip(rows["VSWR"], rows["VSWR Range"]):
            low, high = text.replace("∞", "inf").split(" to ")
            self.assertTrue(float(low) <= float(vswr) <= float(high), (vswr, text))

    def test_measure_with_antenna(self):
        self.connect_antenna()
        result = self.measure(method="antenna", length_m="10", max_frequency_mhz="300")
        self.assertFalse(result["error"], result.get("message"))
        self.assertIsNone(result["far_end"])
        self.assertAlmostEqual(54.0, float(result["measured"]["impedance"]), delta=1.0)
        self.assertAlmostEqual(10.0, float(result["measured"]["length_m"]), delta=0.15)
        self.assertTrue(self.sweep(cable="Mast")["removed_cable"]["approximate"])

    def test_errors_save_nothing(self):
        self.connect_antenna()
        # An antenna instead of an open end, and missing or wrong values
        for values in ({}, {"name": " "}, {"cal_preset": ""}, {"method": "x"}, {"cable_type": "x"},
                {"max_frequency_mhz": "1"}, {"method": "antenna"}, {"method": "antenna", "length_m": "0"}):
            result = self.measure(**values)
            self.assertTrue(result["error"], values)
            self.assertIsInstance(result["message"], str)
        self.assertEqual([], self.client.get("/api/cables").get_json()["cables"])
        self.assertIn("rg58", [t["key"] for t in self.client.get("/api/cables").get_json()["cable_types"]])


if __name__ == '__main__':
    unittest.main()
