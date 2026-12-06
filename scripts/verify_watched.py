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

VERIFIED = BASE / 'data' / 'verified.json'
WATCH = BASE / 'data' / 'watch.json'
WATCH_URL = 'https://henrfo.github.io/ArcticShadowTracker/watch.json'   # radar job has no local copy
MATCH_KM = 1.5
MIN_LENGTH_M = 100        # the detector reliably sees ships this size (backtest: 11/11)
BOX_DEG = 0.1             # half-size of the downloaded box
AIS_MAX_MIN = 20          # need an AIS fix this close to the image time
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


def ais_position(token: str, mmsi: str, t: datetime):
    """AIS position interpolated to t, or None if no fix within AIS_MAX_MIN on both sides."""
    w = timedelta(minutes=AIS_MAX_MIN)
    pts = sorted(barentswatch.fetch_track(token, mmsi, iso(t - w), iso(t + w)), key=lambda p: p['msgtime'])
    before = [p for p in pts if parse(p['msgtime']) <= t]
    after = [p for p in pts if parse(p['msgtime']) >= t]
    if not before or not after:
        return None
    a, b = before[-1], after[0]
    span = (parse(b['msgtime']) - parse(a['msgtime'])).total_seconds()
    f = (t - parse(a['msgtime'])).total_seconds() / span if span else 0
    return (a['latitude'] + f * (b['latitude'] - a['latitude']),
            a['longitude'] + f * (b['longitude'] - a['longitude']))


def check(cop: str, ship: dict, t: datetime, lat: float, lon: float) -> dict:
    half_lon = BOX_DEG / max(math.cos(math.radians(lat)), 0.1)
    bbox = [round(lon - half_lon, 4), round(lat - BOX_DEG, 4), round(lon + half_lon, 4), round(lat + BOX_DEG, 4)]
    vh = copernicus.download_vh(cop, bbox, iso(t))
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
        stamp = iso(t).replace('-', '').replace(':', '')
        result['image'] = radar.save_png(vh, f"verify-{ship['mmsi']}-{stamp}.png")
    return result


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
        'status': 'dark', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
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
    if not ships:
        print("No sanctioned ships >= 100 m in Norwegian zones right now.")
        return 0
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    cases = case_store.load()
    used = 0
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
    sys.exit(main())
