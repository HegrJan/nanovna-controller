import unittest
from types import SimpleNamespace
from unittest import mock
import nanovna as nv


def port(device, vid=None, pid=None):
    return SimpleNamespace(device=device, vid=vid, pid=pid, description="", hwid="")


NANOVNA = (0x0483, 0x5740)
LITEVNA = (0x04B4, 0x0008)
FTDI = (0x0403, 0x6001)


class TestPorts(unittest.TestCase):

    def test_usb_ids(self):
        self.assertTrue(nv.is_ascii_nanovna(port("COM9", *NANOVNA)))
        self.assertFalse(nv.is_ascii_nanovna(port("COM8", *LITEVNA)))
        self.assertTrue(nv.is_binary_nanovna(port("COM8", *LITEVNA)))
        self.assertFalse(nv.is_ascii_nanovna(port("COM1")))
        self.assertFalse(nv.is_binary_nanovna(port("COM1")))

    def test_list_order(self):
        ports = [port("COM10"), port("COM3", *FTDI), port("COM12", *NANOVNA),
                 port("COM1"), port("COM9", *NANOVNA)]
        with mock.patch.object(nv.list_ports, "comports", return_value=ports):
            result = [p.device for p in nv.list_serial_ports()]
        self.assertEqual(["COM9", "COM12", "COM1", "COM3", "COM10"], result)

    def test_sort_key_without_number(self):
        names = sorted(["/dev/ttyACM10", "/dev/ttyACM2", "/dev/cu.usbmodem"],
                       key=lambda d: nv.port_sort_key(port(d)))
        self.assertEqual(["/dev/cu.usbmodem", "/dev/ttyACM2", "/dev/ttyACM10"], names)

    def test_default_port(self):
        self.assertEqual("COM9", nv.default_port([port("COM9", *NANOVNA), port("COM3")]))
        self.assertEqual("COM3", nv.default_port([port("COM1"), port("COM3"), port("COM10")]))
        self.assertEqual("COM1", nv.default_port([port("COM1")]))
        self.assertEqual("COM6", nv.default_port([]))

    def test_relocated_port(self):
        # Configured port still present: keep it
        self.assertIsNone(nv.relocated_port("COM3", [port("COM3"), port("COM9", *NANOVNA)]))
        # Configured port gone, one NanoVNA: switch to it
        self.assertEqual("COM9", nv.relocated_port("COM7", [port("COM1"), port("COM9", *NANOVNA)]))
        # Gone, but no NanoVNA or several: keep it
        self.assertIsNone(nv.relocated_port("COM7", [port("COM1")]))
        self.assertIsNone(nv.relocated_port("COM7", [port("COM9", *NANOVNA), port("COM12", *NANOVNA)]))
        # Listing failed: keep it
        self.assertIsNone(nv.relocated_port("COM7", []))


if __name__ == "__main__":
    unittest.main()
