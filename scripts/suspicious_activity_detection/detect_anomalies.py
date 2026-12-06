#!/usr/bin/env python3
"""
Find watched ships (sanctioned / Russian / Chinese / shadow-flag tankers) that
switched AIS off.

For each watched ship we fetch the last 48 h of positions from BarentsWatch's
historic API and look for silences longer than GAP_HOURS.

The key problem is telling "switched AIS off" apart from "out of range".
BarentsWatch hears ships two ways: coast stations (continuous, ~1 position/min)
and satellite AIS (a fix every few hours far offshore). So a silence only counts
when the ship was last heard by a coast station AND would still have been inside
coast-station coverage an hour later (projected from its speed and course).
Coverage = every grid cell where any ship has been heard by a coast station in
the last 48 h (stations don't move, so this map is stable). A ship that was about
to leave coverage when it went quiet is not flagged.

Writes data/anomalies/anomalies.json.
"""

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from src import barentswatch, cases as case_store
from src.ais_ship_types import get_ship_type
from src.mmsi_country_reference import MMSI_COUNTRY_MAP
from src.watchlist import load_shadow_fleet, watch_label

OUT = Path(__file__).parent.parent.parent / 'data' / 'anomalies' / 'anomalies.json'
WATCH_OUT = Path(__file__).parent.parent.parent / 'data' / 'watch.json'   # what the page reads
TRACK_STEP_MIN = 10                    # thin tracks to one point per 10 min for the page
GAP_HOURS = 3
WINDOW_HOURS = 48
COAST = {'terra', 'offshore'}          # BarentsWatch streams from coast/offshore stations
# Coverage grid ~5.5 x 4 km at 70°N, 1 h look-ahead. Tuned 2026-12-06 on the 36
# watched ships: caught 13/16 artificially removed silences (the 3 misses were on
# satellite-only reception, where silence proves nothing) with 0 false alarms;
# coarser cells flagged ships that had simply sailed out of range (Skagerrak).
CELL_LAT, CELL_LON = 0.05, 0.1
LOOKAHEAD_HOURS = 1                    # "would it still have been heard an hour later?"


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def cell(lat, lon):
    return (math.floor(lat / CELL_LAT), math.floor(lon / CELL_LON))


def build_coverage(latest: list, tracks: list) -> set:
    """Grid cells where any ship has been heard by a coast station."""
    points = latest + [p for track in tracks for p in track]
    return {cell(p['latitude'], p['longitude']) for p in points
            if p.get('stream') in COAST and p.get('latitude') is not None}


def dead_reckon(lat, lon, speed_kn, course_deg, hours):
    nm = (speed_kn or 0) * hours
    lat2 = lat + nm / 60 * math.cos(math.radians(course_deg or 0))
    lon2 = lon + nm / 60 * math.sin(math.radians(course_deg or 0)) / max(math.cos(math.radians(lat)), 0.01)
    return lat2, lon2


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def went_quiet_inside_coverage(p: dict, coverage: set) -> bool:
    """Last heard by a coast station, and still in coverage an hour later."""
    if p.get('stream') not in COAST:
        return False
    ahead = dead_reckon(p['latitude'], p['longitude'], p.get('speedOverGround'),
                        p.get('courseOverGround'), LOOKAHEAD_HOURS)
    return cell(*ahead) in coverage


def find_silences(ship: dict, track: list, coverage: set, now: datetime) -> list:
    """Return dark events for one ship: past silences (ended) and an ongoing one."""
    pts = sorted(track, key=lambda p: p['msgtime'])
    events = []

    for a, b in zip(pts, pts[1:]):
        hours = (parse_time(b['msgtime']) - parse_time(a['msgtime'])).total_seconds() / 3600
        if hours > GAP_HOURS and went_quiet_inside_coverage(a, coverage):
            events.append(('went_dark', a, b, hours))

    if pts:
        hours = (now - parse_time(pts[-1]['msgtime'])).total_seconds() / 3600
        if hours > GAP_HOURS and went_quiet_inside_coverage(pts[-1], coverage):
            events.append(('dark_now', pts[-1], None, hours))

    out = []
    for kind, a, b, hours in events:
        sanctioned = ship['watch'] == 'sanctioned'
        if kind == 'dark_now':
            severity = 'critical' if sanctioned else 'high'
        else:
            severity = 'high' if sanctioned else 'medium'
        out.append({
            'mmsi': ship['mmsi'],
            'vessel_name': ship['name'],
            'country': ship['country'],
            'watch': ship['watch'],
            'imo': ship['imo'],
            'sanction_sources': ship['sanction_sources'],
            'destination': ship['destination'],
            'anomaly_type': kind,
            'severity': severity,
            'detected_at': b['msgtime'] if b else iso(now),
            'details': {
                'gap_start': a['msgtime'],
                'gap_end': b['msgtime'] if b else None,
                'gap_duration_minutes': round(hours * 60),
                'last_position': {'lat': round(a['latitude'], 4), 'lon': round(a['longitude'], 4)},
                'last_speed_kn': a.get('speedOverGround'),
                'last_course': a.get('courseOverGround'),
                'reappeared_position': ({'lat': round(b['latitude'], 4), 'lon': round(b['longitude'], 4)}
                                        if b else None),
                'moved_km': (round(distance_km(a['latitude'], a['longitude'], b['latitude'], b['longitude']), 1)
                             if b else None),
            },
        })
    return out


def thin_track(track: list) -> list:
    """[[lat, lon], ...] with at most one point per TRACK_STEP_MIN minutes."""
    out, last_t = [], None
    for p in sorted(track, key=lambda p: p['msgtime']):
        t = parse_time(p['msgtime'])
        if last_t is None or t - last_t >= timedelta(minutes=TRACK_STEP_MIN):
            out.append([round(p['latitude'], 4), round(p['longitude'], 4)])
            last_t = t
    return out


def write_watch(ships: list, tracks: list, anomalies: list, now: datetime) -> None:
    """The one file the page reads: watched ships, their tracks, and dark events."""
    by_mmsi = {}
    for a in anomalies:  # newest first; prefer an ongoing silence over a past one
        cur = by_mmsi.get(a['mmsi'])
        if cur is None or (a['anomaly_type'] == 'dark_now' and cur['anomaly_type'] != 'dark_now'):
            by_mmsi[a['mmsi']] = a
    out = []
    for ship, track in zip(ships, tracks):
        a = by_mmsi.get(ship['mmsi'])
        dark = None
        if a:
            d = a['details']
            dark = {'now': a['anomaly_type'] == 'dark_now', 'hours': round(d['gap_duration_minutes'] / 60, 1),
                    'since': d['gap_start'], 'until': d['gap_end'], 'last': d['last_position'],
                    'reappeared': d['reappeared_position'], 'moved_km': d['moved_km']}
        out.append({**ship, 'track': thin_track(track), 'dark': dark})
    WATCH_OUT.write_text(json.dumps({'updated': iso(now), 'ships': out}, separators=(',', ':')))


def main() -> int:
    now = datetime.now(timezone.utc)
    token = barentswatch.get_token()
    latest = barentswatch.fetch_latest(token)
    sanctioned = load_shadow_fleet()

    ships = []
    for v in latest:
        mmsi = str(v['mmsi'])
        watch = watch_label(mmsi, v.get('imoNumber'), v.get('shipType'), sanctioned)
        if watch:
            listing = sanctioned.get(str(v.get('imoNumber'))) if watch == 'sanctioned' else None
            ships.append({
                'mmsi': mmsi, 'name': v.get('name') or 'Unknown', 'watch': watch,
                'country': MMSI_COUNTRY_MAP.get(mmsi[:3], 'Unknown'), 'imo': v.get('imoNumber'),
                'ship_type': get_ship_type(v.get('shipType') or 0), 'length_m': v.get('shipLength'),
                'destination': v.get('destination'),
                'sanction_sources': listing['sources'] if listing else None,
                'last': {'lat': round(v['latitude'], 4), 'lon': round(v['longitude'], 4),
                         'time': v['msgtime'], 'speed': v.get('speedOverGround'),
                         'course': v.get('courseOverGround')},
            })

    start, end = iso(now - timedelta(hours=WINDOW_HOURS)), iso(now)

    def fetch(ship):
        try:
            return barentswatch.fetch_track(token, ship['mmsi'], start, end)
        except Exception as exc:  # one failed track shouldn't sink the run
            print(f"  track fetch failed for {ship['name']}: {exc}")
            return []

    with ThreadPoolExecutor(8) as pool:
        tracks = list(pool.map(fetch, ships))
    coverage = build_coverage(latest, tracks)
    anomalies = [e for ship, track in zip(ships, tracks)
                 for e in find_silences(ship, track, coverage, now)]
    anomalies.sort(key=lambda a: a['detected_at'], reverse=True)

    severity = {'critical': 0, 'high': 0, 'medium': 0, 'low': 0}
    for a in anomalies:
        severity[a['severity']] += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        'timestamp': iso(now),
        'window_hours': WINDOW_HOURS,
        'vessels_analyzed': len(ships),
        'anomalies_detected': len(anomalies),
        'anomalies': anomalies,
        'statistics': {
            'dark_now': sum(a['anomaly_type'] == 'dark_now' for a in anomalies),
            'went_dark': sum(a['anomaly_type'] == 'went_dark' for a in anomalies),
        },
        'severity_breakdown': severity,
    }, indent=2))

    write_watch(ships, tracks, anomalies, now)

    cases = case_store.load()
    changed = case_store.update_from_events(cases, ships, anomalies, now)
    case_store.save(cases)
    print(f"Cases: {len(cases)} total, {changed} changes this run")

    print(f"Watched ships: {len(ships)}  |  dark events: {len(anomalies)}  -> {OUT.name}, {WATCH_OUT.name}")
    for a in anomalies:
        d = a['details']
        print(f"  {a['anomaly_type']:9s} {a['vessel_name']:22s} ({a['watch']}) "
              f"silent {d['gap_duration_minutes'] / 60:.1f} h from {d['gap_start'][:16]} "
              f"at {d['last_position']['lat']}N {d['last_position']['lon']}E")
    return 0


if __name__ == '__main__':
    sys.exit(main())
