#!/usr/bin/env python3
"""
Check sanctioned ships against satellite images: is the ship really where its AIS says?

Every time a Sentinel-1 image covers a sanctioned ship in Norwegian waters:
    1. take its AIS position interpolated to the second the image was taken,
    2. download a small box (~20 km) around it and find ship-sized objects (src/radar.py),
    3. 'confirmed' if one is within MATCH_KM, 'not_found' if the image covers the spot
       and nothing is there, 'no_coverage' otherwise.

A single 'not_found' is recorded but not alarmed (detection can miss in rare conditions).
Two in a row for the same ship opens a case 'AIS position not confirmed': a possible
spoofed position, i.e. the ship is somewhere else while broadcasting a fake location.

Results: data/verified.json (per ship, last checks). Cases: data/cases.json.

Any ship can be checked the same way, on every pass since a date (BarentsWatch keeps 14 days of AIS):

    python scripts/verify_watched.py --ship 352005562 --since 2026-11-25 [--write]

--write records a case when the last two usable images show no ship. Open position cases are then followed
on every run: each new pass adds an image to the case.
"""

import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import barentswatch, cases as case_store, copernicus, infrastructure, radar, zones  # noqa: E402
from src.ais_ship_types import get_ship_type  # noqa: E402
from src.mmsi_country_reference import MMSI_COUNTRY_MAP  # noqa: E402

VERIFIED = BASE / 'data' / 'verified.json'
WATCH = BASE / 'data' / 'watch.json'
WATCH_URL = 'https://henrfo.github.io/ArcticShadowTracker/watch.json'   # radar job has no local copy
MATCH_KM = 1.5
MIN_LENGTH_M = 100        # the detector reliably sees ships this size (backtest: 11/11)
BOX_DEG = 0.1             # half-size of the downloaded box
AIS_MAX_MIN = 20          # need an AIS fix this close to the image time, before and after ...
STILL_MAX_MIN = 60        # ... or this close, when the ship moved less than STILL_KM between the two fixes
STILL_KM = 1.0
NEAR_MIN, NEAR_KN = 5, 5  # ... or one fix this close in time from a ship going this slowly or slower
JUMP_KN, JUMP_KM = 30, 10 # two fixes in a row further apart than JUMP_KM that would take more than JUMP_KN
FOLLOW_DAYS = 10          # a position case gets new images for this long after its latest one
LOOKBACK_H = 48
MAX_IMAGES = 20
KEEP_CHECKS = 10


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def ais_position(token: str, mmsi: str, t: datetime, pts: list = None):
    """AIS position interpolated to t, or None without a fix close enough on both sides (see AIS_MAX_MIN)."""
    w = timedelta(minutes=STILL_MAX_MIN)
    if pts is None:
        pts = sorted(barentswatch.fetch_track(token, mmsi, iso(t - w), iso(t + w)), key=lambda p: p['msgtime'])
    before = [p for p in pts if t - w <= parse(p['msgtime']) <= t]
    after = [p for p in pts if t <= parse(p['msgtime']) <= t + w]
    near = min(before[-1:] + after[:1], key=lambda p: abs((parse(p['msgtime']) - t).total_seconds()), default=None)
    slow_and_close = (near is not None and abs((parse(near['msgtime']) - t).total_seconds()) <= NEAR_MIN * 60
                      and (near.get('speedOverGround') or 0) <= NEAR_KN)
    if not before or not after:
        return (near['latitude'], near['longitude']) if slow_and_close else None
    a, b = before[-1], after[0]
    far = max((t - parse(a['msgtime'])).total_seconds(), (parse(b['msgtime']) - t).total_seconds()) / 60
    if far > AIS_MAX_MIN and km(a['latitude'], a['longitude'], b['latitude'], b['longitude']) > STILL_KM:
        return (near['latitude'], near['longitude']) if slow_and_close else None
    span = (parse(b['msgtime']) - parse(a['msgtime'])).total_seconds()
    f = (t - parse(a['msgtime'])).total_seconds() / span if span else 0
    return (a['latitude'] + f * (b['latitude'] - a['latitude']),
            a['longitude'] + f * (b['longitude'] - a['longitude']))


def check(cop: str, ship: dict, t: datetime, lat: float, lon: float, keep_image: bool = False) -> dict:
    half_lon = BOX_DEG / max(math.cos(math.radians(lat)), 0.1)
    bbox = [round(lon - half_lon, 4), round(lat - BOX_DEG, 4), round(lon + half_lon, 4), round(lat + BOX_DEG, 4)]
    vh = copernicus.download_vh16(cop, bbox, iso(t))
    h, w = vh.shape
    result = {'time': iso(t), 'ais': {'lat': round(lat, 5), 'lon': round(lon, 5)}, 'bbox': bbox}
    if np.isnan(vh[h // 2 - 2:h // 2 + 3, w // 2 - 2:w // 2 + 3]).mean() > 0.5:
        result['verdict'] = 'no_coverage'
        return result
    near = sorted((km(e['lat'], e['lon'], lat, lon), e) for e in radar.detect_ships(vh, bbox) if e['length_m'] >= 60)
    if near and near[0][0] <= MATCH_KM:
        result['verdict'] = 'confirmed'
        result['km'] = round(near[0][0], 2)
    else:
        result['verdict'] = 'not_found'
    if keep_image or result['verdict'] == 'not_found':
        stamp = iso(t).replace('-', '').replace(':', '')
        result['image'] = radar.save_png(vh, f"verify-{ship['mmsi']}-{stamp}.png")
    return result


# ---------- any ship, every pass ----------
def ship_details(bw: str, mmsi: str) -> dict:
    """Name, IMO, flag, type and latest position of a ship that is on AIS now."""
    s = next((v for v in barentswatch.fetch_latest(bw) if str(v['mmsi']) == str(mmsi)), None)
    if s is None:
        raise SystemExit(f"{mmsi} is not on AIS in Norwegian coverage right now")
    return {'mmsi': str(mmsi), 'imo': s.get('imoNumber'), 'name': (s.get('name') or str(mmsi)).strip(),
            'watch': 'other', 'country': MMSI_COUNTRY_MAP.get(str(mmsi)[:3], 'Unknown'),
            'ship_type': get_ship_type(s.get('shipType') or 0), 'length_m': s.get('shipLength'),
            'destination': s.get('destination'), 'sanction_sources': None,
            'last': {'lat': s['latitude'], 'lon': s['longitude'], 'speed': s.get('speedOverGround'),
                     'course': s.get('courseOverGround')}}


def passes_along(cop: str, pts: list, since: datetime, until: datetime) -> list:
    """Sentinel-1 scenes over the ship's AIS track, searched a day at a time: [{'time', 'bbox'}], oldest first."""
    found = {}
    day = since.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < until:
        d = [p for p in pts if day <= parse(p['msgtime']) < day + timedelta(days=1)]
        if d:
            lats, lons = [p['latitude'] for p in d], [p['longitude'] for p in d]
            area = [min(lons) - 0.2, min(lats) - 0.1, max(lons) + 0.2, max(lats) + 0.1]
            for p in copernicus.find_passes(cop, area, iso(max(day, since)), iso(min(day + timedelta(days=1), until))):
                found[p['time']] = p
        day += timedelta(days=1)
    return [found[t] for t in sorted(found)]


def position_jump(pts: list, start: datetime, end: datetime):
    """First two fixes in a row, between start and end, that no ship could sail between."""
    for a, b in zip(pts, pts[1:]):
        ta, tb = parse(a['msgtime']), parse(b['msgtime'])
        if tb < start or ta > end or tb <= ta:
            continue
        d = km(a['latitude'], a['longitude'], b['latitude'], b['longitude'])
        knots = d / 1.852 / ((tb - ta).total_seconds() / 3600)
        if d > JUMP_KM and knots > JUMP_KN:
            return {'time': iso(tb), 'lat': round(b['latitude'], 5), 'lon': round(b['longitude'], 5), 'km': round(d, 1),
                    'minutes': round((tb - ta).total_seconds() / 60), 'knots': round(knots),
                    'from': {'time': iso(ta), 'lat': round(a['latitude'], 5), 'lon': round(a['longitude'], 5),
                             'speed': a.get('speedOverGround'), 'course': a.get('courseOverGround')}}
    return None


def new_checks(cop: str, bw: str, ship: dict, since: datetime, now: datetime, have: list, budget: int) -> tuple:
    """Every pass over the ship's AIS position since `since` that is not checked yet: (checks, AIS fixes)."""
    pts = sorted(barentswatch.fetch_track(bw, ship['mmsi'], iso(since - timedelta(hours=1)), iso(now)), key=lambda p: p['msgtime'])
    pts = [p for p in pts if p.get('latitude') is not None]
    done = [parse(c['time']) for c in have]
    out = []
    for p in passes_along(cop, pts, since, now):
        t = parse(p['time'])
        if len(out) >= budget or any(abs((t - d).total_seconds()) < 120 for d in done):
            continue
        pos = ais_position(bw, ship['mmsi'], t, pts)
        x0, y0, x1, y1 = p['bbox']
        if pos is None or not (x0 <= pos[1] <= x1 and y0 <= pos[0] <= y1):
            continue
        try:
            r = check(cop, ship, t, *pos, keep_image=True)
        except Exception as exc:
            print(f"  {ship['name']} {p['time']}: check failed: {exc}")
            continue
        if r['verdict'] == 'no_coverage':
            continue
        out.append(r)
        done.append(t)
        print(f"  {ship['name']:20s} {r['time']} -> {r['verdict']}" + (f" ({r['km']} km)" if 'km' in r else ''))
    return out, pts


def record_case(cases: list, ship: dict, checks: list, pts: list) -> dict | None:
    """A position case when the last two usable images show no ship; an existing one gets the new images."""
    if len(checks) < 2 or any(c['verdict'] != 'not_found' for c in checks[-2:]):
        return None
    seen = [c for c in checks if c['verdict'] == 'confirmed']
    first_no = next(c for c in checks if c['verdict'] == 'not_found' and (not seen or c['time'] > seen[-1]['time']))
    case = next((c for c in cases if c.get('kind') == 'position_unconfirmed' and c['mmsi'] == ship['mmsi']
                 and c['status'] in ('noted', 'dark')), None)
    a = checks[-1]['ais']
    if case is None:
        case = {'id': f"{ship['mmsi']}-pos-{first_no['time'][:16].replace('-', '').replace(':', '')}",
                'kind': 'position_unconfirmed', **{k: ship.get(k) for k in ('mmsi', 'imo', 'name', 'watch', 'country', 'ship_type',
                                                                          'length_m', 'destination', 'sanction_sources')},
                'since': first_no['time'], 'near': infrastructure.nearest(a['lat'], a['lon']),
                'status': 'noted', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
                'radar': [], 'issue': None, 'notified': {'opened': False, 'radar': 0, 'closed': False}}
        cases.append(case)
    case['satellite_checks'] = checks
    case['last'] = {'lat': a['lat'], 'lon': a['lon'], 'speed': ship['last'].get('speed'), 'course': ship['last'].get('course')}
    if seen and 'ais_jump' not in case:
        jump = position_jump(pts, parse(seen[-1]['time']), parse(first_no['time']))
        if jump:
            case['ais_jump'] = jump
    return case


def check_ship(mmsi: str, since: datetime, write: bool) -> int:
    now = datetime.now(timezone.utc)
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    ship = ship_details(bw, mmsi)
    cases = case_store.load()
    old = next((c for c in cases if c.get('kind') == 'position_unconfirmed' and c['mmsi'] == ship['mmsi']), None)
    have = old['satellite_checks'] if old else []
    checks, pts = new_checks(cop, bw, ship, since, now, have, budget=60)
    checks = sorted(have + checks, key=lambda c: c['time'])
    print(f"{ship['name']}: {sum(c['verdict'] == 'confirmed' for c in checks)} images with the ship at its AIS position, "
          f"{sum(c['verdict'] == 'not_found' for c in checks)} without")
    if write:
        case = record_case(cases, ship, checks, pts)
        if case:
            case_store.save(cases)
            print(f"case {case.get('ref')} saved")
        else:
            print("no case: the last two usable images do not both lack the ship")
    return 0


def follow_cases(cases: list, cop: str, bw: str, now: datetime, budget: int) -> int:
    """New images for open position cases, whatever list the ship is on."""
    used = 0
    for c in cases:
        if c.get('kind') != 'position_unconfirmed' or c['status'] not in ('noted', 'dark') or not c.get('satellite_checks'):
            continue
        latest = parse(c['satellite_checks'][-1]['time'])
        if now - latest > timedelta(days=FOLLOW_DAYS):
            continue
        ship = {**{k: c.get(k) for k in ('mmsi', 'name')}, 'last': c['last']}
        try:
            more, pts = new_checks(cop, bw, ship, latest, now, c['satellite_checks'], budget - used)
        except Exception as exc:
            print(f"  {c['name']}: follow-up failed: {exc}")
            continue
        if more:
            c['satellite_checks'] = sorted(c['satellite_checks'] + more, key=lambda x: x['time'])
            a = more[-1]['ais']
            c['last'] = {**c['last'], 'lat': a['lat'], 'lon': a['lon']}
            used += len(more)
    return used


def open_spoof_case(cases: list, ship: dict, checks: list) -> bool:
    """Two 'not_found' in a row -> case 'position_unconfirmed' (once per pair)."""
    last2 = [c for c in checks if c['verdict'] != 'no_coverage'][-2:]
    if len(last2) < 2 or any(c['verdict'] != 'not_found' for c in last2):
        return False
    case_id = f"{ship['mmsi']}-pos-{last2[-1]['time'][:16].replace('-', '').replace(':', '')}"
    if any(c['id'] == case_id for c in cases):
        return False
    a = last2[-1]['ais']
    cases.append({
        'id': case_id, 'kind': 'position_unconfirmed', 'mmsi': ship['mmsi'], 'imo': ship.get('imo'),
        'name': ship['name'], 'watch': ship['watch'], 'country': ship['country'], 'ship_type': ship.get('ship_type'),
        'length_m': ship.get('length_m'), 'destination': ship.get('destination'),
        'sanction_sources': ship.get('sanction_sources'),
        'since': last2[0]['time'], 'last': {'lat': a['lat'], 'lon': a['lon'], 'speed': ship['last'].get('speed'),
                                            'course': ship['last'].get('course')},
        'near': infrastructure.nearest(a['lat'], a['lon']),
        'status': 'noted', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
        'satellite_checks': last2,
        'radar': [], 'issue': None, 'notified': {'opened': False, 'radar': 0, 'closed': False},
    })
    return True


def main() -> int:
    now = datetime.now(timezone.utc)
    watch = json.loads(WATCH.read_text()) if WATCH.exists() else requests.get(WATCH_URL, timeout=60).json()
    ships = [s for s in watch['ships']
             if s['watch'] == 'sanctioned' and (s.get('length_m') or 0) >= MIN_LENGTH_M
             and zones.in_norwegian_zones(s['last']['lat'], s['last']['lon'])]
    verified = json.loads(VERIFIED.read_text()) if VERIFIED.exists() else {}
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    cases = case_store.load()
    used = follow_cases(cases, cop, bw, now, MAX_IMAGES // 2)
    if not ships:
        print("No sanctioned ships >= 100 m in Norwegian zones right now.")
    for s in ships:
        rec = verified.setdefault(s['mmsi'], {'name': s['name'], 'checks': []})
        done = {c['time'] for c in rec['checks']}
        since = max([parse(c['time']) for c in rec['checks']] + [now - timedelta(hours=LOOKBACK_H)])
        pts = s['track'] or [[s['last']['lat'], s['last']['lon']]]
        lats, lons = [p[0] for p in pts], [p[1] for p in pts]
        area = [min(lons) - 0.2, min(lats) - 0.1, max(lons) + 0.2, max(lats) + 0.1]
        for p in reversed(copernicus.find_passes(cop, area, iso(since), iso(now))):   # newest first
            if used >= MAX_IMAGES or p['time'] in done:
                continue
            t = parse(p['time'])
            pos = ais_position(bw, s['mmsi'], t)
            if pos is None:
                continue
            x0, y0, x1, y1 = p['bbox']
            if not (x0 <= pos[1] <= x1 and y0 <= pos[0] <= y1):
                continue
            used += 1
            try:
                r = check(cop, s, t, *pos)
            except Exception as exc:
                print(f"  {s['name']} {p['time']}: check failed: {exc}")
                continue
            rec['checks'].append(r)
            done.add(r['time'])
            print(f"  {s['name']:20s} {r['time']} -> {r['verdict']}" + (f" ({r['km']} km)" if 'km' in r else ''))
            break                                                   # newest usable image per ship per run
        rec['checks'] = sorted(rec['checks'], key=lambda c: c['time'])[-KEEP_CHECKS:]
        rec['name'] = s['name']
        if open_spoof_case(cases, s, rec['checks']):
            print(f"  {s['name']}: AIS position not confirmed twice in a row -> case opened")
    VERIFIED.write_text(json.dumps(verified, indent=1, ensure_ascii=False))
    case_store.save(cases)
    print(f"{used} satellite checks, {len(ships)} sanctioned ships in Norwegian zones")
    return 0


if __name__ == '__main__':
    if '--ship' in sys.argv:
        args = dict(zip(sys.argv[1::1], sys.argv[2::1]))
        sys.exit(check_ship(args['--ship'], parse(args.get('--since', iso(datetime.now(timezone.utc) - timedelta(days=13)))[:10] + 'T00:00:00+00:00'),
                            '--write' in sys.argv))
    sys.exit(main())
