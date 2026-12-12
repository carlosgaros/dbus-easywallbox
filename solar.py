"""Single-phase surplus policy. Positive grid power means import."""
import math


def target_current(grid_w, ev_w, voltage, maximum, minimum_w=1800, reserve_w=100):
    values = (ev_w, voltage, maximum, minimum_w, reserve_w)
    if not all(math.isfinite(float(value)) for value in values):
        raise ValueError('Non-finite solar input')
    if not 180 <= voltage <= 260 or not 6 <= maximum <= 32 or minimum_w < 0 or reserve_w < 0:
        raise ValueError('Invalid solar input range')
    minimum_raw = max(60, math.ceil(minimum_w / voltage * 10 - 1e-9))
    maximum_raw = math.floor(maximum * 10 + 1e-9)
    if minimum_raw > maximum_raw:
        raise ValueError('Configured maximum current cannot supply the minimum auto power')
    if grid_w is None:
        available = None
        raw = minimum_raw
    else:
        if not math.isfinite(float(grid_w)) or ev_w < 0:
            raise ValueError('Invalid grid/EV power')
        # Add back the EV power already present in the meter reading.
        available = ev_w - grid_w - reserve_w
        raw = max(minimum_raw, math.floor(available / voltage * 10 + 1e-9))
    raw = min(maximum_raw, raw)
    return {'amps': raw / 10, 'power': raw / 10 * voltage,
            'available': available, 'minimum_amps': minimum_raw / 10,
            'grid_supplement': max(0, raw / 10 * voltage - max(0, (available or 0) + reserve_w))}
