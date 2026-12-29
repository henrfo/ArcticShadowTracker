"""Which of a ship's AIS positions can be believed.

Some messages that only satellites receive carry a real ship's number and a position that is not the ship's: the next one is
hundreds of km away, some on land or in the polar ice. Measured 2026-12-29 on the archive of 16 to 26 December: 50 of 64
Chinese ships were heard in five hours or fewer, all of them only by satellites, at positions spread over the whole area.

Rule. A position received by a station on the coast or offshore counts. One received by a satellite counts if it fits with the
others: two positions fit when they are at most FIT_H apart and MAX_KN is enough to get from one to the other. A ship heard
only by satellites needs MIN_FIT such positions, and at least one from a normal message: nearly all the false ones come from the
long-range message (type 27), whose positions are whole tenths of a minute. Then its other positions count too, if it can have
reached them.

Checked the same day against Global Fishing Watch: of 51 ships left out, 46 had a port call, fishing or drifting there after 16
December, all of them south of 41N.
"""

import math

FIT_H = 6
MAX_KN = 30
MIN_FIT = 3
SLACK_NM = 3              # rounding, and the coarse positions of long-range messages


def _reach(a: tuple, b: tuple) -> bool:
    nm = math.hypot(b[1] - a[1], ((b[2] - a[2] + 180) % 360 - 180) * math.cos(math.radians((a[1] + b[1]) / 2))) * 60
    return nm <= SLACK_NM + MAX_KN * abs(b[0] - a[0]) / 60


def _long_range(p: tuple) -> bool:
    return all(abs(v * 600 - round(v * 600)) < .04 for v in p[1:3])        # also after rounding to four decimals


def confirmed(points: list) -> list:
    """points: (minute, lat, lon, speed, course, stream), any order. Returns those that count, oldest first."""
    pts = sorted(points, key=lambda p: p[0])
    good = [p for p in pts if p[5] != 'satellite' or ((p[3] or 0) <= MAX_KN and (p[4] or 0) <= 360)]
    sure = []
    for i, p in enumerate(good):
        if p[5] != 'satellite':
            sure.append(p)
            continue
        near = [q for q in good[max(0, i - 1):i] + good[i + 1:i + 2] if 2 <= abs(q[0] - p[0]) <= FIT_H * 60]
        if any(_reach(p, q) for q in near):
            sure.append(p)
    if all(p[5] == 'satellite' for p in sure) and (len(sure) < MIN_FIT or all(_long_range(p) for p in good)):
        return []
    out, k = [], 0
    ids = {id(p) for p in sure}
    for p in good:                       # a position alone in its hours: reachable from the sure ones before and after it
        if id(p) in ids:
            k += 1
        elif not all(_reach(p, q) for q in sure[max(0, k - 1):k + 1]):
            continue
        out.append(p)
    return out
