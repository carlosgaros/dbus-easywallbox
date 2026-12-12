"""Pure easyWallbox protocol functions; no Venus OS dependency."""
import math

RX = 'a9da6040-0823-4995-94ec-9ce41ca28833'
TX = 'a73e9a10-628f-4494-a099-12efaf72258f'
SERVICE = '331a36f5-2459-45ea-9d95-6142f0c4b307'


class Frames:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, chunk):
        self.buffer.extend(chunk)
        if len(self.buffer) > 16384:
            self.buffer.clear()
            raise ValueError('BLE frame overflow')
        result = []
        while b'\n' in self.buffer:
            line, _, rest = self.buffer.partition(b'\n')
            self.buffer[:] = rest
            result.append(line.decode('ascii').strip())
        return result


def telemetry(line):
    fields = line.split(',')
    if fields[:3] != ['$DATA', 'READ', 'AD'] or len(fields) < 25:
        raise ValueError('Incomplete AD frame')
    indices = (4, 7, 9, 10, 11, 12, 13)
    v = {i: int(fields[i]) for i in indices}
    if not 0 <= v[11] <= 8500 or not 0 <= v[10] <= 400:
        raise ValueError('Out-of-range power/current')
    if not 0 <= v[12] <= 400 or not 0 <= v[13] <= 400:
        raise ValueError('Out-of-range current limit')
    return {'state': v[7], 'power': v[11], 'current': v[10] / 10,
            'safe': v[12] / 10, 'user': v[13] / 10,
            'cp': v[4] / 10, 'dpm': v[9] != 0}


def victron_status(raw):
    # Unknown/fault remains invalid; do not mislabel it as a particular safety fault.
    return {3: 0, 5: 6, 6: 1, 7: 6, 8: 2}.get(raw)


def current_raw(value, maximum):
    amps = float(value)
    if not math.isfinite(amps) or not 6 <= amps <= min(32, maximum):
        raise ValueError('Current outside permitted range')
    return round(amps * 10)


class Energy:
    """Integrates only consecutive fresh samples; never fills an offline interval."""
    def __init__(self, saved=None):
        saved = saved or {}
        self.total = float(saved.get('total_kwh', 0))
        self.session = float(saved.get('session_kwh', 0))
        self.seconds = float(saved.get('session_seconds', 0))
        self.active = bool(saved.get('session_active', False))
        self.previous = None
        self.unplugged_since = None

    def update(self, sample, now, max_gap=20):
        if sample['state'] == 3:
            if self.unplugged_since is None:
                self.unplugged_since = now
            elif now - self.unplugged_since >= 60:
                self.active = False
        else:
            self.unplugged_since = None
        if sample['state'] in (5, 6, 7, 8) and not self.active:
            self.session = 0
            self.seconds = 0
            self.active = True
        if self.previous:
            before, timestamp = self.previous
            dt = now - timestamp
            if 0 < dt <= max_gap:
                # Count only intervals during which the cable remained in the same session.
                if before['state'] == 8 and sample['state'] == 8:
                    kwh = (before['power'] + sample['power']) / 2 * dt / 3600000
                    self.total += kwh
                    self.session += kwh
                    self.seconds += dt
        self.previous = (sample, now)

    def offline(self):
        self.previous = None
        self.unplugged_since = None

    def dump(self):
        return {'total_kwh': self.total, 'session_kwh': self.session,
                'session_seconds': self.seconds, 'session_active': self.active}
