import unittest
from solar import target_current


class SolarTests(unittest.TestCase):
    def test_import_keeps_minimum_instead_of_stopping(self):
        result = target_current(4200, 3400, 230, 32)
        self.assertEqual(result['amps'], 7.9)
        self.assertGreaterEqual(result['power'], 1800)

    def test_existing_charge_is_added_back(self):
        result = target_current(-1000, 3000, 230, 32)
        self.assertEqual(result['available'], 3900)
        self.assertAlmostEqual(result['amps'], 16.9)

    def test_one_phase_only_inputs(self):
        # No total-power or L1/L2 input exists in this calculation.
        result = target_current(1000, 2000, 230, 32)
        self.assertGreaterEqual(result['power'], 1800)
        self.assertLess(result['amps'], 9)

    def test_voltage_changes_minimum_current(self):
        for voltage in (180, 220, 230, 240, 260):
            result = target_current(5000, 3000, voltage, 32)
            self.assertGreaterEqual(result['power'] + 1e-9, 1800)
            self.assertLess(result['power'], 1800 + voltage * 0.1 + 1e-8)

    def test_maximum_is_enforced(self):
        self.assertEqual(target_current(-15000, 3000, 230, 32)['amps'], 32)
        self.assertEqual(target_current(-15000, 3000, 230, 16)['amps'], 16)

    def test_missing_grid_uses_minimum_only(self):
        self.assertEqual(target_current(None, 3000, 230, 32)['amps'], 7.9)

    def test_limits_and_invalid_measurements(self):
        with self.assertRaises(ValueError):
            target_current(0, 0, 230, 6)
        for voltage in (0, 300, float('nan')):
            with self.assertRaises(ValueError):
                target_current(0, 0, voltage, 32)


if __name__ == '__main__':
    unittest.main()
