import math
import unittest
from unittest import mock
import numpy as np
import deembed
import tdr
from cable import SPEED_OF_LIGHT
from deembed import CableModel, CableResult

VF = 0.66
RG58_DB = (4.9, 17.7)


def rg58(length_m, z0=54.0, loss_factor=1.0):
    """ A lossy cable whose impedance isn't exactly 50 ohms. """
    a, b = deembed.loss_from_db(length_m, *RG58_DB)
    return CableModel(z0, length_m / (VF * SPEED_OF_LIGHT), a * loss_factor, b * loss_factor)


def gamma(z):
    return (z - 50.0) / (z + 50.0)


def wire(f, z, length_m):
    """ Impedance of an open wire which radiates more at higher frequencies. """
    loss = 0.3 * np.minimum(1.0, (f / 1e7) ** 2) + 0.005 * np.sqrt(f / 1e6)
    return z / np.tanh(loss + 2j * math.pi * f * length_m / SPEED_OF_LIGHT)


def direct_antenna(f):
    """ A wire connected with short leads. """
    return 1.0 / (1.0 / (wire(f, 300.0, 7.0) + 2j * math.pi * f * 20e-9) + 2j * math.pi * f * 2e-12)


def transformer_antenna(f):
    """
    A wire fed by a 9:1 transformer.  It is nearly matched at high frequencies,
    so the echo from the wire's end is stronger than the one at the cable end.
    """
    w = 2j * math.pi * f
    core = 1.0 / (9.0 / wire(f, 450.0, 9.0) + 1.0 / (w * 10e-6) + 1.0 / 2000.0)
    return 1.0 / (1.0 / (core + w * 100e-9) + w * 5e-12)


def noise(count, size=0.002):
    random = np.random.default_rng(1)
    return size * (random.normal(size=count) + 1j * random.normal(size=count))


def estimate(model, antenna, length_m, interference=()):
    """ Estimates the cable from a simulated sweep with the antenna attached. """
    step_hz, segments, points = deembed.plan_antenna_sweep(length_m, 300000000, VF, 301)
    count = segments * points
    f = step_hz * np.arange(1, count + 1, dtype=float)
    rc = model.embed(f, gamma(antenna(f))) + noise(count)
    for i in interference:
        rc[i] += 0.8
    return deembed.estimate_with_antenna(f, rc, step_hz, count,
        length_m / (VF * SPEED_OF_LIGHT), deembed.loss_from_db(length_m, *RG58_DB))


class TestCableModel(unittest.TestCase):

    def test_remove_reverses_embed(self):
        f = np.linspace(1e6, 60e6, 101)
        rc = gamma(direct_antenna(f))
        model = rg58(10.0)
        port = model.embed(f, rc)
        self.assertGreater(np.max(np.abs(port - rc)), 0.5)
        np.testing.assert_allclose(model.remove(f, port), rc, atol=1e-9)

    def test_matched_lossless_cable_only_turns_the_phase(self):
        model = CableModel(50.0, 25e-9, 0.0, 0.0)
        # A quarter of the wavelength turns an open into a short
        self.assertAlmostEqual(0.0, abs(model.embed([10e6], [1.0])[0] + 1.0), 6)

    def test_loss(self):
        # 100 m of the datasheet loss
        a, b = deembed.loss_from_db(100.0, *RG58_DB)
        model = CableModel(50.0, 100.0 / (VF * SPEED_OF_LIGHT), a, b)
        self.assertAlmostEqual(4.9, model.loss_db(10e6), delta=0.1)
        self.assertAlmostEqual(17.7, model.loss_db(100e6), delta=0.1)
        # Never negative, also for a pair below the square root law
        self.assertGreaterEqual(min(deembed.loss_from_db(10.0, 2.2, 6.28)), 0.0)

    def test_save_and_load(self):
        result = CableResult(rg58(10.0), deembed.METHOD_ANTENNA, 1.0, 0.7e-9, 0.25)
        self.assertEqual(result.to_dict(), CableResult.from_dict(result.to_dict()).to_dict())

    def test_limit_gamma(self):
        limited, above = deembed.limit_gamma([0.5j, -1.2, 1.01])
        self.assertEqual(0.5j, limited[0])
        self.assertAlmostEqual(-0.999, limited[1])
        self.assertAlmostEqual(0.999, limited[2])
        self.assertEqual(1, above)


class TestOpenOrShort(unittest.TestCase):

    def test_all_parameters(self):
        f = np.linspace(1e6, 60e6, 101)
        for length_m in (2.0, 10.0, 40.0):
            model = rg58(length_m)
            for end, state in ((1.0, "open"), (-1.0, "short")):
                rc = model.embed_end(f, end) + noise(101)
                rc[20] += 0.7
                result, found = deembed.fit_open_or_short(f, rc, VF, RG58_DB)
                self.assertEqual(state, found)
                self.assertAlmostEqual(54.0, result.model.z0, delta=0.3)
                self.assertAlmostEqual(model.delay_s * 1e9, result.model.delay_s * 1e9, delta=0.05)
                self.assertAlmostEqual(model.loss_db(30e6), result.model.loss_db(30e6), delta=0.05)
                # Only the wrong point is mentioned
                self.assertEqual(1, len(result.warnings), result.warnings)

    def test_other_ends_are_refused(self):
        f = np.linspace(1e6, 60e6, 101)
        for load in (gamma(direct_antenna(f)), gamma(transformer_antenna(f)), np.full(101, 0.02)):
            with self.assertRaises(Exception):
                deembed.fit_open_or_short(f, rg58(10.0).embed(f, load), VF, RG58_DB)

    def test_resistive_end_is_refused(self):
        f = np.linspace(1e6, 60e6, 101)
        rc = rg58(10.0, loss_factor=2.0).embed_end(f, 1.0)
        with self.assertRaisesRegex(Exception, "2.0 times as much.*not saved"):
            deembed.fit_open_or_short(f, rc, VF, RG58_DB)
        # Accepted when the loss of the type isn't known (a custom type)
        result, _ = deembed.fit_open_or_short(f, rc, VF, (0.0, 0.0))
        self.assertEqual([], result.warnings)

    def test_calibration_error_is_not_a_load(self):
        # Below 30 MHz, 3 m of a good cable lose about as much as the
        # calibration is wrong
        f = np.linspace(1e6, 30e6, 301)
        rc = rg58(3.0, z0=49.0, loss_factor=0.45).embed_end(f, 1.0) * (1.0 - 0.04 * f / 30e6)
        rc += 0.01 * np.exp(2j * math.pi * f / 13e6)
        # ... so it must not be refused
        deembed.fit_open_or_short(f, rc, 0.84, (2.5, 8.1))

    def test_connector_is_within_the_uncertainty(self):
        # As measured: 1.1 pF at the far end next to a 50 ohm load
        f = np.linspace(1e6, 300e6, 301)
        model = rg58(3.0, z0=49.0)
        result, _ = deembed.fit_open_or_short(f, model.embed_end(f, 1.0))
        z = 1.0 / (1.0 / 50.0 + 2j * math.pi * f * 1.1e-12)
        rc, gamma_error, _, imag_error = result.remove(f, model.embed(f, gamma(z)))
        self.assertTrue(np.all(np.abs(rc) < gamma_error))
        self.assertTrue(np.all(np.abs(z.imag) < imag_error))

    def test_calibration_error_is_magnified_by_the_loss(self):
        phase = np.exp(1j * np.linspace(0.0, 2.0 * math.pi, 101))
        for length_m in (3.0, 30.0, 60.0):
            for mhz in (30.0, 145.0):
                f = np.full(101, mhz * 1e6)
                model = rg58(length_m)
                result = CableResult(model, deembed.METHOD_OPEN_SHORT, 0.0, 0.0, 0.0)
                load = np.full(101, gamma(75.0))
                port = model.embed(f, load) + deembed.MEASUREMENT_ERROR * phase
                rc, gamma_error, _, _ = result.remove(f, port)
                difference = np.abs(np.abs(rc) - np.abs(load))
                self.assertTrue(np.all(difference <= gamma_error), (length_m, mhz))
                # ... and not far too large either
                self.assertLess(np.max(gamma_error), 2.0 * np.max(difference) + 0.0005 * mhz)

    def test_length_limits(self):
        f = np.linspace(1e6, 60e6, 101)
        with self.assertRaisesRegex(Exception, "too short"):
            deembed.fit_open_or_short(f, rg58(0.3).embed_end(f, 1.0))
        # Beyond the limit of the phase: refused or right, but never wrong
        refused = 0
        for length_m in range(60, 200, 5):
            model = rg58(float(length_m))
            try:
                result, _ = deembed.fit_open_or_short(f, model.embed_end(f, 1.0) + noise(101))
            except Exception:
                refused += 1
                continue
            self.assertAlmostEqual(model.delay_s * 1e9, result.model.delay_s * 1e9, delta=0.2)
        self.assertGreater(refused, 10)


class TestAntennaAttached(unittest.TestCase):

    def check(self, antenna, length_m, actual_length_m, loss_factor, interference=()):
        model = rg58(actual_length_m, loss_factor=loss_factor)
        result = estimate(model, antenna, length_m, interference)
        self.assertAlmostEqual(54.0, result.model.z0, delta=1.0)
        self.assertLess(abs(result.model.delay_s - model.delay_s), 1.2 * result.delay_error_s)
        # The antenna's values without the cable are within the uncertainty
        f = np.linspace(2e6, 30e6, 57)
        z = antenna(f)
        # ... even without the allowance for the calibration and connectors
        with mock.patch.multiple(deembed, MEASUREMENT_ERROR=0.0, MEASUREMENT_ERROR_PER_MHZ=0.0):
            rc, gamma_error, _, _ = result.remove(f, model.embed(f, gamma(z)))
        difference = np.abs(np.abs(rc) - np.abs(gamma(z)))
        self.assertTrue(np.all(difference < gamma_error + 0.005), np.max(difference - gamma_error))
        return result

    def test_direct_antenna(self):
        # The given length and the loss are slightly wrong
        self.assertEqual([], self.check(direct_antenna, 10.0, 10.15, 1.15).warnings)
        self.check(direct_antenna, 25.0, 24.6, 0.9)

    def test_transformer_with_stronger_later_echo(self):
        self.check(transformer_antenna, 10.0, 10.15, 1.1)

    def test_nearly_matched_load(self):
        # As a real dummy load: a weak reflection at its connector, followed by
        # a stronger one from inside
        def dummy_load(f):
            inner = 0.08 * np.exp(-4j * math.pi * f * 1.4e-9)
            return 54.0 * (1.0 + inner - 0.045) / (1.0 - inner + 0.045)

        model = rg58(3.0)
        result = estimate(model, dummy_load, 3.0)
        self.assertAlmostEqual(54.0, result.model.z0, delta=1.0)
        self.assertLess(abs(result.model.delay_s - model.delay_s), result.delay_error_s)

    def test_wrong_points(self):
        result = self.check(direct_antenna, 10.0, 10.0, 1.0, interference=(15, 100))
        self.assertIn("measured points looked wrong", " ".join(result.warnings))

    def test_sharp_resonance(self):
        # As a real CB antenna: nearly open except for 0.4 MHz around 28.7 MHz
        def resonant_antenna(f):
            return 35.0 + 2j * math.pi * 5e-6 * (f - 28.7e6 ** 2 / f)

        # It must be neither reported as wrong points nor distort the impedance
        result = self.check(resonant_antenna, 3.0, 3.1, 1.0)
        self.assertEqual([], result.warnings)
        self.assertAlmostEqual(54.0, result.model.z0, delta=0.2)

    def test_wrong_length(self):
        # At 15 m is the echo from the end of the antenna wire
        for length_m in (12.0, 15.0, 20.0):
            with self.assertRaisesRegex(Exception, "Check the cable length"):
                estimate(rg58(10.0), direct_antenna, length_m)
        with self.assertRaisesRegex(Exception, "at about 67 %"):
            estimate(rg58(10.0), direct_antenna, 15.0)
        result = estimate(rg58(10.0), direct_antenna, 9.3)
        self.assertIn("longer than expected", " ".join(result.warnings))

    def test_no_reflection(self):
        with self.assertRaises(Exception):
            estimate(rg58(10.0), lambda f: np.full(len(f), 54.0), 10.0)

    def test_too_short(self):
        with self.assertRaisesRegex(Exception, "too short"):
            estimate(rg58(0.4), direct_antenna, 0.4)

    def test_loss_is_limited_by_the_sweep(self):
        # Much less loss than the cable type should have
        result = estimate(rg58(25.0, loss_factor=0.3), direct_antenna, 25.0)
        self.assertLess(result.model.loss_db(10e6), 0.75 * rg58(25.0).loss_db(10e6))
        self.assertIn("loses at most", " ".join(result.warnings))


class TestRemoval(unittest.TestCase):

    def stored(self, end_hz=60e6):
        data = CableResult(rg58(10.0), deembed.METHOD_OPEN_SHORT, 0.5, 0.05e-9, 0.05).to_dict()
        data.update(velocity_factor=VF, end_hz=end_hz)
        return data

    def test_remove_stored_cable(self):
        f = np.linspace(5e6, 9e6, 101)
        z = 60.0 + 1j * (f - 7e6) / 1e4
        port = rg58(10.0).embed(f, gamma(z))
        rc, errors, notes = deembed.remove_stored_cable("My cable", self.stored(), list(f), list(port))
        np.testing.assert_allclose(rc, gamma(z), atol=1e-9)
        self.assertEqual(["gamma", "imag_z", "real_z"], sorted(errors))
        self.assertEqual("7.000", notes["best_frequency_mhz"])
        self.assertLess(float(notes["best_vswr_low"]), 1.2)
        self.assertGreater(float(notes["best_vswr_high"]), 1.2)
        self.assertEqual([], notes["warnings"])

    def test_warnings(self):
        f = np.linspace(5e6, 9e6, 101)
        port = rg58(10.0).embed(f, np.full(101, 0.9))
        # A measurement error, which must not count as a wrong cable
        port[50] = 1.2
        _, _, notes = deembed.remove_stored_cable("c", self.stored(8e6), list(f), list(port))
        self.assertEqual(2, len(notes["warnings"]), notes["warnings"])
        self.assertIn("7.0 MHz", notes["warnings"][0])
        self.assertIn("8.0 MHz", notes["warnings"][1])
        # Without a cable in between the removal gives impossible values
        _, _, notes = deembed.remove_stored_cable("c", self.stored(), list(f), [0.99] * 101)
        self.assertIn("isn't the connected one", notes["warnings"][0])

    def test_describe_cable(self):
        result = deembed.describe_cable("c", self.stored())
        self.assertEqual("54.0", result["impedance"])
        self.assertEqual("10.00", result["length_m"])
        self.assertEqual("50.54", result["delay_ns"])

    def test_vswr_range(self):
        self.assertEqual(("1.00", "1.50"), deembed.vswr_range(0.1, 0.1))
        self.assertEqual("∞", deembed.vswr_range(0.95, 0.1)[1])


class TestInputs(unittest.TestCase):

    def test_parse(self):
        self.assertEqual("RG-58 10 m", deembed.parse_name("  RG-58  10 m "))
        self.assertEqual(2.5, deembed.parse_positive(" 2.5", "Cable length"))
        for bad in (None, " ", "x" * 61):
            with self.assertRaises(Exception):
                deembed.parse_name(bad)
        for bad in (None, "", "0", "-1", "abc", "nan", "inf"):
            with self.assertRaises(Exception):
                deembed.parse_positive(bad, "Cable length")

    def test_cable_type(self):
        self.assertEqual((0.66, 4.9, 17.7), deembed.parse_cable_type({"cable_type": "rg58"}))
        custom = {"cable_type": "custom", "velocity_factor": "0.8", "method": "open_short"}
        self.assertEqual((0.8, 0.0, 0.0), deembed.parse_cable_type(custom))
        # The loss is needed with an antenna attached
        custom["method"] = "antenna"
        with self.assertRaisesRegex(Exception, "Cable loss is missing"):
            deembed.parse_cable_type(custom)
        custom["loss_db"] = "10"
        self.assertAlmostEqual(3.162, deembed.parse_cable_type(custom)[1], 3)
        with self.assertRaises(Exception):
            deembed.parse_cable_type({"cable_type": "unknown"})

    def test_plan(self):
        # Wide range for a short cable, and at least the whole of a long one
        for length_m in (2.0, 10.0, 100.0):
            step_hz, segments, points = deembed.plan_antenna_sweep(length_m, 300000000, VF, 101)
            self.assertGreaterEqual(VF * SPEED_OF_LIGHT / (2.0 * step_hz), 1.3 * length_m)
            self.assertLessEqual(step_hz * segments * points, 300000000)
            self.assertLessEqual(segments, tdr.MAX_SEGMENTS)


if __name__ == '__main__':
    unittest.main()
