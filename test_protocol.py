import unittest
from protocol import Frames, Energy, current_raw, telemetry, victron_status

AD = '$DATA,READ,AD,50,58,119,253,8,0,0,148,3409,320,152,1,0,0,1,0,0,937,0,17,31,31'


class ProtocolTests(unittest.TestCase):
    def test_fragmentation(self):
        frames = Frames()
        source = (AD + '\n$BLE,AUTH,OK\npart').encode()
        result = []
        for i in range(0, len(source), 8):
            result.extend(frames.feed(source[i:i+8]))
        self.assertEqual(result, [AD, '$BLE,AUTH,OK'])
        self.assertEqual(frames.buffer, b'part')

    def test_live_sample(self):
        data = telemetry(AD)
        self.assertEqual((data['power'], data['current'], data['user'], data['safe']), (3409, 14.8, 15.2, 32))
        self.assertEqual(victron_status(data['state']), 2)

    def test_missing_field_rejected(self):
        parts = AD.split(',')
        parts[11] = ''
        with self.assertRaises(ValueError):
            telemetry(','.join(parts))

    def test_unknown_error_not_mislabelled(self):
        self.assertIsNone(victron_status(12))
        self.assertIsNone(victron_status(99))

    def test_current_bounds(self):
        self.assertEqual(current_raw(32, 32), 320)
        self.assertEqual(current_raw(20, 32), 200)
        for amps in (5, 33, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                current_raw(amps, 32)
        with self.assertRaises(ValueError):
            current_raw(20, 16)

    def test_energy_does_not_count_offline(self):
        meter = Energy()
        sample = dict(telemetry(AD), power=3600)
        meter.update(sample, 100)
        meter.update(sample, 110)
        self.assertAlmostEqual(meter.total, 0.01)
        meter.update(sample, 1000)
        self.assertAlmostEqual(meter.total, 0.01)
        self.assertEqual(meter.seconds, 10)
        meter.offline()
        meter.update(sample, 1010)
        self.assertAlmostEqual(meter.total, 0.01)

    def test_energy_session_reset_after_unplug(self):
        meter = Energy({'total_kwh': 5, 'session_kwh': 2, 'session_active': True})
        charging = dict(telemetry(AD), power=3600)
        unplugged = dict(charging, power=0, state=3)
        meter.update(unplugged, 0)
        meter.update(unplugged, 61)
        meter.update(charging, 70)
        self.assertEqual(meter.session, 0)
        self.assertEqual(meter.total, 5)

    def test_restart_preserves_totals_without_gap(self):
        meter = Energy({'total_kwh': 5, 'session_kwh': 2, 'session_seconds': 100, 'session_active': True})
        meter.update(telemetry(AD), 10000)
        self.assertEqual(meter.dump()['total_kwh'], 5)
        self.assertEqual(meter.dump()['session_kwh'], 2)


if __name__ == '__main__':
    unittest.main()
