"""Behaviour of watched ships over subsea cables and pipelines.

Three signatures, from documented incidents and the 14-day base rates (Dec 2026):
    slow             < SLOW_KN for >= SLOW_MIN minutes within NEAR_KM of a cable/pipeline,
                     away from land. Base rate: ~1 distinct incident per week among
                     157 watched ships (TAMBEY over the Svalbard cables; PIERRE over
                     Havfrue/AEC-2).
    slowdown         in transit (>= TRANSIT_KN), speed falls below DROP_FRACTION of the
                     previous 30-min median within DROP_NEAR_KM of a cable and stays there
                     >= DROP_MIN minutes. Eagle S cut speed ~75% just before Estlink 2;
                     Vezhen slowed ~30 min around the crossing. Base rate of sharp
                     mid-transit slowdowns: 16 in 14 days, none over infrastructure.
    repeated         >= REPEAT_N crossings of the same cable within 24 h (Svalbard 2022:
                     a trawler crossed the cable route 140+ times).
Fishing vessels with junk AIS are filtered by plausibility (no implied jumps > 30 kn).
Each event carries context: speeds before/after, nav status, and where it moored next.
"""

import json
import math
import statistics
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from shapely.geometry import LineString

from src import infrastructure, radar

NEAR_KM = 1.0
SLOW_KN, SLOW_MIN = 4.0, 30
TRANSIT_KN, DROP_FRACTION, DROP_NEAR_KM, DROP_MIN = 7.0, 0.4, 2.0, 10
REPEAT_N = 3
REPEAT_MAX_MEDIAN_KN = 6   # back-and-forth at working speed, not a transit over a winding/ring-shaped line
CROSS_GAP_MIN = 60          # a crossing between two positions further apart in time than this is not counted
MERGE_H = 6                 # episodes of one ship within this many hours are one event
MAX_PLAUSIBLE_KN = 30
LAYERS = Path(__file__).resolve().parent.parent / 'web' / 'layers.json'


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def nearest_line(lat: float, lon: float, max_km: float):
    """(index, kind, name, km) of the closest cable/pipeline within max_km, else None."""
    meta = infrastructure._index()[2]
    d, i = min(((infrastructure.distance_km(i, lat, lon), i) for i in infrastructure.around(lat, lon, max_km)), default=(None, None))
    return (i, *meta[i], d) if i is not None and d <= max_km else None


@lru_cache(maxsize=1)
def _places():
    """Airports/heliports as named reference points ('moored near Barentsburg')."""
    return [(a['lat'], a['lon'], a['name'].split(',')[0].replace(' Heliport', '').replace(' Airport', '')
             .replace(' Lufthavn', '').strip()) for a in json.loads(LAYERS.read_text())['airports']]


def nearest_place(lat, lon) -> tuple:
    return min(((_km(lat, lon, p[0], p[1]), p[2]) for p in _places()), default=(None, None))


def _offshore(lat, lon) -> bool:
    """Roughly 3 km or more from land (Natural Earth 1:50m), so ports and quays are excluded."""
    return all(radar.on_water(lat + dy, lon + dx) for dy, dx in ((0, 0), (0.027, 0), (-0.027, 0), (0, 0.06), (0, -0.06)))


def _clean(pts) -> list:
    """Drop glitch points: a fix that implies > MAX_PLAUSIBLE_KN from the last kept fix.
    (Rejecting whole tracks for one glitch missed real cases in the backtest.)"""
    kept = []
    for p in pts:
        if kept:
            a = kept[-1]
            h = (_t(p['msgtime']) - _t(a['msgtime'])).total_seconds() / 3600
            d = _km(a['latitude'], a['longitude'], p['latitude'], p['longitude'])
            if (h <= 0 and d > 0.5) or (h > 0 and d / 1.852 / h > MAX_PLAUSIBLE_KN):
                continue
        kept.append(p)
    return kept


def _median_speed(pts, t0, t1, times=None):
    times = times or [_t(p['msgtime']) for p in pts]
    v = [p.get('speedOverGround') or 0 for p in pts[bisect_left(times, t0):bisect_right(times, t1)]]
    return round(statistics.median(v), 1) if v else None


def _context(pts, start: datetime, end: datetime, times=None) -> dict:
    before = _median_speed(pts, start - timedelta(hours=2), start - timedelta(minutes=30), times)
    after = _median_speed(pts, end + timedelta(minutes=30), end + timedelta(hours=2), times)
    moored = None
    later = [p for p in pts if end < _t(p['msgtime']) <= end + timedelta(hours=24)]
    still = [p for p in later if (p.get('speedOverGround') or 0) < 0.5 or p.get('navigationalStatus') in (1, 5)]
    if len(still) >= 10:
        p = still[0]
        d, name = nearest_place(p['latitude'], p['longitude'])
        moored = {'time': p['msgtime'], 'lat': round(p['latitude'], 4), 'lon': round(p['longitude'], 4),
                  'near': name if d is not None and d <= 15 else None}
    return {'speed_before': before, 'speed_after': after, 'stopped_after': moored}


def union_minutes(spans) -> int:
    """Minutes covered by the spans; overlapping ones count once."""
    total, cur = 0.0, None
    for a, b in sorted(spans):
        if cur and a <= cur[1]:
            cur = (cur[0], max(cur[1], b))
        else:
            if cur: total += (cur[1] - cur[0]).total_seconds()
            cur = (a, b)
    if cur: total += (cur[1] - cur[0]).total_seconds()
    return round(total / 60)


def most_crossed(track: list, step_min: float) -> tuple:
    """((kind, name), times) of the line a stored track of [lat, lon] crosses most often, positions step_min apart;
    crossings within an hour of each other count once, as in find_events."""
    tree, geoms, meta = infrastructure._index()
    last, count = {}, {}
    for k, (a, b) in enumerate(zip(track, track[1:])):
        seg = LineString([(a[1], a[0]), (b[1], b[0])])
        for i in tree.query(seg):
            if geoms[i].intersects(seg) and (i not in last or (k - last[i]) * step_min >= 60):
                last[i] = k
                count[i] = count.get(i, 0) + 1
    if not count:
        return (None, None), 0
    i = max(count, key=count.get)
    return meta[i], count[i]


def find_events(ship: dict, track: list) -> list:
    pts = _clean([p for p in sorted(track, key=lambda p: p['msgtime']) if p.get('latitude') is not None])
    if len(pts) < 10:
        return []
    times = [_t(p['msgtime']) for p in pts]
    near = [nearest_line(p['latitude'], p['longitude'], DROP_NEAR_KM) for p in pts]
    episodes = []

    # slow over infrastructure
    cur = None
    for p, n in zip(pts, near):
        hit = n is not None and n[3] <= NEAR_KM and (p.get('speedOverGround') or 0) < SLOW_KN \
            and _offshore(p['latitude'], p['longitude'])
        if hit and cur and (_t(p['msgtime']) - cur['end']).total_seconds() <= 900:
            cur['end'] = _t(p['msgtime']); cur['pts'].append(p); cur['lines'].add(n[2])
        elif hit:
            if cur: episodes.append(cur)
            cur = {'type': 'slow', 'start': _t(p['msgtime']), 'end': _t(p['msgtime']), 'pts': [p], 'lines': {n[2]},
                   'kinds': {n[1]}}
        if hit:
            cur['kinds'].add(n[1])
    if cur: episodes.append(cur)
    episodes = [e for e in episodes if (e['end'] - e['start']).total_seconds() / 60 >= SLOW_MIN]

    # sharp slowdown at a crossing, while in transit
    for i, (p, n) in enumerate(zip(pts, near)):
        if n is None:
            continue
        t = _t(p['msgtime'])
        prior = _median_speed(pts, t - timedelta(minutes=30), t - timedelta(minutes=1), times)
        if not prior or prior < TRANSIT_KN or (p.get('speedOverGround') or 0) >= DROP_FRACTION * prior:
            continue
        low = pts[i:bisect_right(times, t + timedelta(minutes=DROP_MIN))]
        if low and all((q.get('speedOverGround') or 0) < DROP_FRACTION * prior for q in low) \
                and _t(low[-1]['msgtime']) - t >= timedelta(minutes=DROP_MIN - 2):
            episodes.append({'type': 'slowdown', 'start': t, 'end': _t(low[-1]['msgtime']), 'pts': low,
                             'lines': {n[2]}, 'kinds': {n[1]}, 'from_kn': prior})

    # repeated crossings of the same line within 24 h
    tree, geoms, meta = infrastructure._index()
    crossings = {}
    for a, b in zip(pts, pts[1:]):
        if _t(b['msgtime']) - _t(a['msgtime']) > timedelta(minutes=CROSS_GAP_MIN):
            continue
        seg = LineString([(a['longitude'], a['latitude']), (b['longitude'], b['latitude'])])
        for i in tree.query(seg):
            if geoms[i].intersects(seg):
                t = _t(b['msgtime'])
                prev = crossings.setdefault(int(i), [])
                if not prev or t - prev[-1] >= timedelta(hours=1):   # lanes parallel to a cable
                    prev.append(t)                                   # cross it many times in minutes
    for i, cross in crossings.items():
        cross.sort()
        for k in range(len(cross) - REPEAT_N + 1):
            if cross[k + REPEAT_N - 1] - cross[k] <= timedelta(hours=24):
                window = [x for x in cross if cross[k] <= x <= cross[k] + timedelta(hours=24)]
                if (_median_speed(pts, cross[k], window[-1], times) or 99) > REPEAT_MAX_MEDIAN_KN:
                    continue
                episodes.append({'type': 'repeated', 'start': cross[k], 'end': window[-1], 'lines': {meta[i][1]},
                                 'kinds': {meta[i][0]}, 'crossings': len(window),
                                 'pts': pts[bisect_left(times, cross[k]):bisect_right(times, window[-1])]})
                break

    # merge per ship: episodes within MERGE_H hours become one event
    episodes.sort(key=lambda e: e['start'])
    merged = []
    for e in episodes:
        if merged and e['start'] - merged[-1]['end'] <= timedelta(hours=MERGE_H):
            m = merged[-1]
            m['end'] = max(m['end'], e['end']); m['pts'] += e['pts']; m['lines'] |= e['lines']
            m['kinds'] |= e['kinds']; m['types'].add(e['type'])
            m['crossings'] = max(m.get('crossings', 0), e.get('crossings', 0))
            m['from_kn'] = m.get('from_kn') or e.get('from_kn')
        else:
            merged.append({**e, 'types': {e['type']}, 'slow_spans': [], 'slow_speeds': []})
        if e['type'] in ('slow', 'slowdown'):
            merged[-1]['slow_spans'].append((e['start'], e['end']))
            merged[-1]['slow_speeds'] += [q.get('speedOverGround') or 0 for q in e['pts']]

    out = []
    for e in merged:
        speeds = e['slow_speeds'] or [q.get('speedOverGround') or 0 for q in e['pts']]   # speeds while slow over the line
        first = e['pts'][0]
        shown = e['pts'][::max(len(e['pts']) // 60, 1)]
        out.append({
            'mmsi': ship['mmsi'], 'name': ship['name'], 'watch': ship['watch'], 'country': ship['country'],
            'imo': ship.get('imo'), 'ship_type': ship.get('ship_type'), 'length_m': ship.get('length_m'),
            'destination': ship.get('destination'), 'sanction_sources': ship.get('sanction_sources'),
            'start': e['start'].strftime('%Y-%m-%dT%H:%M:%SZ'), 'end': e['end'].strftime('%Y-%m-%dT%H:%M:%SZ'),
            'minutes': round((e['end'] - e['start']).total_seconds() / 60),   # whole span of the event
            'slow_minutes': union_minutes(e['slow_spans']),                    # time spent slow over the line(s)
            'types': sorted(e['types']), 'lines': sorted(e['lines']), 'line_kinds': sorted(e['kinds']),
            'speed_min': round(min(speeds), 1), 'speed_max': round(max(speeds), 1),
            'from_kn': e.get('from_kn'), 'crossings': e.get('crossings'),
            'nav_status': sorted({q.get('navigationalStatus') for q in e['pts'] if q.get('navigationalStatus') is not None}),
            'position': {'lat': round(first['latitude'], 4), 'lon': round(first['longitude'], 4)},
            'track': [[round(q['latitude'], 4), round(q['longitude'], 4)] for q in shown],
            # times behind 'track' and 'slow_minutes', so src/cases.py can add the new part to an event it already has
            'track_times': [_t(q['msgtime']).strftime('%Y-%m-%dT%H:%M:%SZ') for q in shown],
            'slow_spans': [[t.strftime('%Y-%m-%dT%H:%M:%SZ') for t in span] for span in e['slow_spans']],
            **_context(pts, e['start'], e['end'], times),
        })
    return out
