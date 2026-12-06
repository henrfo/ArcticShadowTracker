#!/usr/bin/env python3
"""
Investigate open cases with satellite radar: is the ship still there with its AIS off?

For each case (a watched ship that went silent, see src/cases.py):
    1. Find Sentinel-1 images taken during the silence (first 24 h).
    2. Work out where the ship should be at that moment:
         - ship back on AIS: on the line between where it went silent and where it
           reappeared (good estimate),
         - still silent: projected from its last speed and course (wider margin).
    3. Download only that area, find ship echoes (src/radar.py), and remove echoes
       of other ships that were transmitting AIS at the time (BarentsWatch).
    4. Verdict: 'found' (an unidentified ship-sized echo near the expected spot),
       'not_found', or 'no_coverage'.

Results are appended to the case; pictures go to data/radar_png/ (published to the
radar-images branch by the workflow). Notifications: scripts/notify.py.
"""

import logging
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import barentswatch, cases as case_store, copernicus, radar

LOOK_DAYS = 3            # investigate cases that started this recently
WINDOW_H = 24            # radar images up to this long into a silence
MAX_IMAGES_PER_RUN = 6   # keeps processing-unit use small
MATCH_KM = 1.5           # echo this close to an AIS ship = that ship
MIN_ECHO_M = 60          # ship-sized
MIN_PEAK_DB = -15
AIS_WINDOW_MIN = 20

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
log = logging.getLogger('investigate')


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def expected_position(case: dict, t: datetime) -> tuple:
    """(lat, lon, search radius km) for where the ship should be at time t."""
    last, t0 = case['last'], parse(case['since'])
    if case['back']:
        t1 = parse(case['back']['time'])
        f = min(max((t - t0) / (t1 - t0), 0), 1) if t1 > t0 else 0
        lat = last['lat'] + f * (case['back']['lat'] - last['lat'])
        lon = last['lon'] + f * (case['back']['lon'] - last['lon'])
        moved = case['moved_km'] or km(last['lat'], last['lon'], case['back']['lat'], case['back']['lon'])
        return lat, lon, min(max(5, 0.25 * moved), 60)
    hours = (t - t0).total_seconds() / 3600
    nm = (last.get('speed') or 0) * hours
    course = math.radians(last.get('course') or 0)
    lat = last['lat'] + nm / 60 * math.cos(course)
    lon = last['lon'] + nm / 60 * math.sin(course) / max(math.cos(math.radians(last['lat'])), 0.01)
    reach_km = hours * max(last.get('speed') or 0, 5) * 1.852
    return lat, lon, min(5 + 0.25 * reach_km, 60)


def ais_ships_at(token: str, bbox: list, t: datetime) -> list:
    """Ships BarentsWatch heard in bbox, positioned at time t (interpolated)."""
    x0, y0, x1, y1 = bbox
    w = timedelta(minutes=AIS_WINDOW_MIN)
    mmsis = barentswatch.fetch_mmsi_in_area(token, [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]],
                                            iso(t - w), iso(t + w))

    def one(mmsi):
        try:
            pts = sorted(barentswatch.fetch_track(token, mmsi, iso(t - w), iso(t + w)), key=lambda p: p['msgtime'])
        except Exception as exc:
            log.warning("  track %s failed: %s", mmsi, exc)
            return None
        before = [p for p in pts if parse(p['msgtime']) <= t]
        after = [p for p in pts if parse(p['msgtime']) >= t]
        if before and after:
            a, b = before[-1], after[0]
            span = (parse(b['msgtime']) - parse(a['msgtime'])).total_seconds()
            f = (t - parse(a['msgtime'])).total_seconds() / span if span else 0
            return {'mmsi': str(mmsi), 'name': a.get('name'),
                    'lat': a['latitude'] + f * (b['latitude'] - a['latitude']),
                    'lon': a['longitude'] + f * (b['longitude'] - a['longitude'])}
        if pts:
            p = before[-1] if before else after[0]
            return {'mmsi': str(mmsi), 'name': p.get('name'), 'lat': p['latitude'], 'lon': p['longitude']}
        return None

    with ThreadPoolExecutor(8) as pool:
        return [s for s in pool.map(one, mmsis) if s]


def check(case: dict, t: datetime, now: datetime, cop_token: str, bw_token: str) -> dict:
    lat, lon, radius = expected_position(case, t)
    half_lat = (radius + 5) / 111
    half_lon = half_lat / max(math.cos(math.radians(lat)), 0.1)
    bbox = [round(lon - half_lon, 4), round(lat - half_lat, 4), round(lon + half_lon, 4), round(lat + half_lat, 4)]
    vh = copernicus.download_vh(cop_token, bbox, iso(t))
    result = {'time': iso(t), 'expected': {'lat': round(lat, 4), 'lon': round(lon, 4)},
              'radius_km': round(radius, 1), 'bbox': bbox, 'echo': None}

    h, w = vh.shape
    r, c = int(h / 2), int(w / 2)
    if np.isnan(vh[max(r - 2, 0):r + 3, max(c - 2, 0):c + 3]).mean() > 0.5:
        result['verdict'] = 'no_coverage'
        return result

    others = [s for s in ais_ships_at(bw_token, bbox, t) if s['mmsi'] != case['mmsi']]
    unknown = [e for e in radar.detect_ships(vh, bbox)
               if e['length_m'] >= MIN_ECHO_M and e['peak_db'] >= MIN_PEAK_DB
               and all(km(e['lat'], e['lon'], s['lat'], s['lon']) > MATCH_KM for s in others)]
    near = sorted((km(e['lat'], e['lon'], lat, lon), e) for e in unknown)
    near = [(d, e) for d, e in near if d <= radius]
    result['other_ships_with_ais'] = len(others)
    if near:
        d, e = near[0]
        result['verdict'] = 'found'
        result['echo'] = {**e, 'km_from_expected': round(d, 1)}
    else:
        result['verdict'] = 'not_found'
    stamp = iso(t).replace('-', '').replace(':', '')
    result['image'] = radar.save_png(vh, f"{case['id']}_{stamp}.png")
    return result


def main() -> int:
    now = datetime.now(timezone.utc)
    cases = case_store.load()
    todo = [c for c in cases if c['status'] in ('dark', 'back') and now - parse(c['since']) < timedelta(days=LOOK_DAYS)]
    if not todo:
        log.info("No cases to investigate.")
        return 0

    cop_token, bw_token = copernicus.get_token(), barentswatch.get_token()
    budget = MAX_IMAGES_PER_RUN
    for case in todo:
        start = parse(case['since'])
        end = min(case_store.silence_end(case, now), start + timedelta(hours=WINDOW_H))
        done = {r['time'] for r in case['radar']}
        passes = [p for p in copernicus.find_passes(cop_token, case['last']['lat'], case['last']['lon'], iso(start), iso(end))
                  if iso(parse(p)) not in done]
        log.info("%s (%s): silent since %s, %d new radar images", case['name'], case['status'], case['since'], len(passes))
        for p in passes:
            if budget == 0:
                break
            budget -= 1
            try:
                result = check(case, parse(p), now, cop_token, bw_token)
            except Exception as exc:  # one bad image shouldn't stop the rest
                log.warning("  %s: check failed: %s", p, exc)
                continue
            case['radar'].append(result)
            log.info("  %s -> %s%s", result['time'], result['verdict'],
                     f" ({result['echo']['length_m']} m echo, {result['echo']['km_from_expected']} km from expected)"
                     if result['echo'] else '')
    case_store.save(cases)
    return 0


if __name__ == '__main__':
    sys.exit(main())
