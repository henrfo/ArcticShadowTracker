#!/usr/bin/env python3
"""
Is each large ship where its AIS says? Checked against Sentinel-1 radar on every run.

For a ship and a radar image that covers its AIS position:
    1. take the AIS position at the second the image was taken (see ais_position for which fixes count),
    2. download a small box (~22 km) around it and find ship-sized objects (src/radar.py),
    3. 'confirmed' if one is within MATCH_KM, 'not_found' if the image covers the spot and nothing is there,
       'unclear' if something is there that is too small or too near the image edge to tell, 'no_coverage' if the
       image does not cover the spot (radar.ship_at).

Who is checked, most pressing first, up to RUN_CHECKS a run and MONTH_UNITS of satellite quota a month:
    0. ships with an open position case: every new pass adds an image to the case
    1. cargo ships and tankers of BIG_M or more whose AIS made an impossible jump in the last 48 h
       (measured 2026-12-07: 224 such ships, 694,000 fixes in 7 days, no jump at all; JASMINE 8 made one on 28 Nov)
    2. those lying still outside 12 nm (8 ships on 2026-12-07, six of them at oil fields)
    3. sanctioned ships of 100 m or more
    4. every other cargo ship and tanker of BIG_M or more in Norwegian zones, longest unchecked first
Positions nearer land than COAST_KM are not checked: islands and quays look like ships.

A case opens after NEED_SANCTIONED images in a row without the ship for a sanctioned ship, NEED_OTHER for any other.
An image without the ship counts only if radar found at least two of three other ships on AIS in it (counts).
Measured 2026-12-29 on 51 stored images: 20 of 20 with the ship were confirmed again. Of the 31 stored as 'not_found',
13 stayed so (11 of them JASMINE 8); the rest were ships at an image edge or measured too short under the old rule.

Results: data/verified.json (per ship, last checks). Cases: data/cases.json. Quota used: data/units.json.

Only this job opens cases. Blind test 2026-12-20: run every 3 h on the AIS of 7-8 December with empty records and no ship
named, it made 69 checks, 66 of them found the ship, and the 3 misses were all JASMINE 8: one case, no false one.

One ship, every pass since a date, printed only (BarentsWatch keeps 14 days of AIS):

    python scripts/verify_watched.py --ship MMSI --since 2026-11-25
"""

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
from shapely.geometry import Point, shape

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import archive, barentswatch, cases as case_store, copernicus, infrastructure, radar, radio, seastate, zones  # noqa: E402
from src.ais_ship_types import get_ship_type  # noqa: E402
from src.mmsi_country_reference import MMSI_COUNTRY_MAP  # noqa: E402

VERIFIED = BASE / 'data' / 'verified.json'
UNITS = BASE / 'data' / 'units.json'
WATCH = BASE / 'data' / 'watch.json'
WATCH_URL = 'https://henrfo.github.io/ArcticShadowTracker/watch.json'   # radar job has no local copy
MATCH_KM = 1.5
MIN_LENGTH_M = 100        # the detector reliably sees ships this size (backtest: 11/11)
BOX_DEG = 0.1             # half-size of the downloaded box
AIS_MAX_MIN = 20          # need an AIS fix this close to the image time, before and after ...
STILL_MAX_MIN = 60        # ... or this close, when the ship moved less than STILL_KM between the two fixes
STILL_KM = 1.0
NEAR_MIN, NEAR_KN = 5, 5  # ... or one fix this close in time from a ship going this slowly or slower; a ship going slower
                          # still may have its fix longer ago, up to AIS_MAX_MIN, as it cannot have moved further
JUMP_KN, JUMP_KM = 30, 10 # two fixes in a row further apart than JUMP_KM that would take more than JUMP_KN
FOLLOW_DAYS = 10          # a position case gets new images for this long after its latest one
LOOKBACK_H = 48
MAX_IMAGES = 20           # new images for open cases, per run
RUN_CHECKS = 40           # ships checked per run
MONTH_UNITS = 6000        # of Copernicus's 10,000 a month; past this only cases and sanctioned ships are checked
KEEP_CHECKS = 10          # checks kept per sanctioned ship
KEEP_OTHER = 6            # ... per other ship
BIG_M = 100               # the detector finds ships this long reliably
STILL_KN = 1.0
UNUSABLE = ('no_coverage', 'unclear')      # the image cannot tell: kept in the archive, counts neither way
COAST_KM = 5
NEED_SANCTIONED, NEED_OTHER = 2, 3
SPENT = [0.0]             # satellite quota used by this run
ARCHIVING = [False]       # set by the scheduled jobs; the --ship report keeps nothing
CONTROL_MIN_M = 60        # other ships on AIS in a 'no ship' image that radar should also see
CONTROL_EDGE_KM = 2       # ... at least this far inside the image
CONTROL_KM, CONTROL_SHIPS, CONTROL_BOX_KM = 150, 3, 4    # nearest ships in the same image, this far at most
ENDED_SILENT_DAYS = 3     # a position case ends when the ship has not been on AIS here for this long
STATIC = {}               # MMSI -> ship length, from the live AIS snapshot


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
    minutes = abs((parse(near['msgtime']) - t).total_seconds()) / 60 if near else None
    slow_and_close = (near is not None and minutes <= AIS_MAX_MIN and (near.get('speedOverGround') or 0) <= NEAR_KN
                      and minutes * max(near.get('speedOverGround') or 0, 1) <= NEAR_MIN * NEAR_KN)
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


def lengths(bw: str) -> dict:
    if not STATIC:
        STATIC.update({str(v['mmsi']): v.get('shipLength') for v in barentswatch.fetch_latest(bw)})
    return STATIC


def controls(cop: str, bw: str, lat: float, lon: float, t: datetime, mmsi: str) -> dict | None:
    """The CONTROL_SHIPS nearest other ships of CONTROL_MIN_M or more on AIS that are in the same radar image (up to
    CONTROL_KM away), each looked at in a small cut-out of that image: did radar find them? Shows that radar was
    seeing ships in that image. A few hundredths of a satellite unit."""
    import scan                                        # scripts/scan.py: both AIS sources, ships moved to the image time
    half = CONTROL_KM / 111.32
    half_lon = half / max(math.cos(math.radians(lat)), 0.1)
    try:
        fixes, names = scan.ais_fixes(bw, [lon - half_lon, lat - half, lon + half_lon, lat + half], t)
    except Exception:
        return None
    size = lengths(bw)
    near = sorted((km(lat, lon, x['lat'], x['lon']), x) for x in scan.ais_at(fixes, t)
                  if x['mmsi'] != str(mmsi) and x['gap_min'] <= 10 and (size.get(x['mmsi']) or 0) >= CONTROL_MIN_M
                  and not any(w in (names.get(x['mmsi']) or '').upper() for w in ('BUOY', 'BOUY')))
    out = []
    for d, x in near:
        if len(out) >= CONTROL_SHIPS or d > CONTROL_KM:
            break
        if not far_from_land(x['lat'], x['lon']):
            continue
        h = CONTROL_BOX_KM / 111.32
        hl = h / max(math.cos(math.radians(x['lat'])), 0.1)
        box = [x['lon'] - hl, x['lat'] - h, x['lon'] + hl, x['lat'] + h]
        try:
            vh = copernicus.download_vh16(cop, box, iso(t))
        except Exception:
            continue
        SPENT[0] += copernicus.units(vh.shape[1], vh.shape[0])
        seen = radar.ship_at(vh, box, x['lat'], x['lon'], x['reach_km'])['verdict']
        if seen in ('no_coverage', 'unclear'):
            continue                                   # this image cannot tell
        found = seen == 'confirmed'
        out.append({'name': ' '.join((names.get(x['mmsi']) or x['mmsi']).split()), 'mmsi': x['mmsi'],
                    'km': round(d), 'found': found})
    return {'v': 2, 'ships': len(out), 'found': sum(c['found'] for c in out), 'list': out}


def check(cop: str, ship: dict, t: datetime, lat: float, lon: float, keep_image: bool = False,
          bw: str = None, scene: str = None) -> dict:
    """One radar check of one AIS position. The jobs keep every one in the archive, also those that failed (src/archive.py)."""
    try:
        result = look(cop, ship, t, lat, lon, keep_image, bw, scene)
    except Exception:
        if ARCHIVING[0]:
            archive.note_check(ship, {'time': iso(t), 'ais': {'lat': round(lat, 5), 'lon': round(lon, 5)}, 'verdict': 'failed'})
        raise
    if ARCHIVING[0]:
        archive.note_check(ship, result)
    return result


def look(cop: str, ship: dict, t: datetime, lat: float, lon: float, keep_image: bool, bw: str, scene: str) -> dict:
    half_lon = BOX_DEG / max(math.cos(math.radians(lat)), 0.1)
    bbox = [round(lon - half_lon, 4), round(lat - BOX_DEG, 4), round(lon + half_lon, 4), round(lat + BOX_DEG, 4)]
    vh = copernicus.download_vh16(cop, bbox, iso(t))
    h, w = vh.shape
    SPENT[0] += copernicus.units(w, h)
    result = {'time': iso(t), 'ais': {'lat': round(lat, 5), 'lon': round(lon, 5)}, 'bbox': bbox}
    seen = radar.ship_at(vh, bbox, lat, lon, MATCH_KM)
    result.update({k: v for k, v in seen.items() if k != 'length_m'})
    if result['verdict'] == 'no_coverage':
        return result
    if keep_image or result['verdict'] == 'not_found':
        try:
            scene = copernicus.scene_at(cop, lat, lon, t) or scene
        except Exception:
            pass
        if scene:
            result['scene'] = scene
        stamp = iso(t).replace('-', '').replace(':', '')
        result['image'] = radar.save_png(vh, f"verify-{ship['mmsi']}-{stamp}.png")
        sea = seastate.at(lat, lon, t)
        if sea:
            result['sea'] = sea
        if result['verdict'] == 'not_found' and bw:
            ctl = controls(cop, bw, lat, lon, t, ship['mmsi'])
            if ctl:
                result['controls'] = ctl
    return result


def enrich(ref: str) -> int:
    """Add scene, sea state and control ships to the images of an existing position case (python ... --enrich REF)."""
    cases = case_store.load()
    case = next(c for c in cases if c.get('ref') == ref)
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    out = []
    for x in case['satellite_checks']:
        t, a = parse(x['time']), x['ais']
        if 'scene' not in x:
            box = [a['lon'] - 0.01, a['lat'] - 0.01, a['lon'] + 0.01, a['lat'] + 0.01]
            near = [s for s in copernicus.find_passes(cop, box, iso(t - timedelta(minutes=2)), iso(t + timedelta(minutes=2))) if s.get('id')]
            if near:
                x['scene'] = min(near, key=lambda s: abs((parse(s['time']) - t).total_seconds()))['id']
        if 'sea' not in x:
            sea = seastate.at(a['lat'], a['lon'], t)
            if sea:
                x['sea'] = sea
        if x['verdict'] == 'not_found' and (x.get('controls') or {}).get('v') != 2:
            ctl = controls(cop, bw, a['lat'], a['lon'], t, case['mmsi'])
            if ctl:
                x['controls'] = ctl
        out.append(x)
        c = x.get('controls')
        print(f"  {x['time'][:16]} {x['verdict']:10s} scene {str(x.get('scene'))[:40]:40s} sea {x.get('sea')} "
              + (f"control ships found {c['found']}/{c['ships']}" if c else ''))
    case['satellite_checks'] = out
    case_store.save(cases)
    print(f"{ref}: {len(out)} images, {SPENT[0]:.0f} satellite units")
    return 0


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
            r = check(cop, ship, t, *pos, keep_image=True, bw=bw, scene=p.get('id'))
        except Exception as exc:
            print(f"  {ship['name']} {p['time']}: check failed: {exc}")
            continue
        if r['verdict'] in UNUSABLE:
            continue
        out.append(r)
        done.append(t)
        print(f"  {ship['name']:20s} {r['time']} -> {r['verdict']}" + (f" ({r['km']} km)" if 'km' in r else ''))
    return out, pts


def counts(c: dict) -> bool:
    """A 'no ship' image counts towards a finding only if radar saw the other ships on AIS in that same image: at least
    one, and at most one of three missed."""
    k = c.get('controls') or {}
    return c['verdict'] == 'not_found' and (k.get('ships') or 0) >= 1 and k['found'] / k['ships'] >= 2 / 3


def record_case(cases: list, ship: dict, checks: list, pts: list, need: int = NEED_SANCTIONED) -> dict | None:
    """A position case when the last `need` images that count show no ship; an existing one gets the new images."""
    case = next((c for c in cases if c.get('kind') == 'position_unconfirmed' and c['mmsi'] == ship['mmsi']
                 and c['status'] in ('noted', 'dark')), None)
    if case:
        checks = sorted({c['time']: c for c in case['satellite_checks'] + checks}.values(), key=lambda c: c['time'])
    else:
        usable = [c for c in checks if c['verdict'] == 'confirmed' or counts(c)]
        if len(usable) < need or any(c['verdict'] != 'not_found' for c in usable[-need:]):
            return None
    seen = [c for c in checks if c['verdict'] == 'confirmed']
    first_no = next((c for c in checks if c['verdict'] == 'not_found' and (not seen or c['time'] > seen[-1]['time'])), None)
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
    if first_no and 'ais_jump' not in case:
        start = parse(seen[-1]['time']) if seen else parse(first_no['time']) - timedelta(hours=LOOKBACK_H)
        jump = position_jump(pts, start, parse(first_no['time']))
        if jump:
            case['ais_jump'] = jump
    return case


def check_ship(mmsi: str, since: datetime) -> int:
    """Every pass over one ship's AIS position, printed. Saves nothing: only the job opens cases."""
    now = datetime.now(timezone.utc)
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    ship = ship_details(bw, mmsi)
    checks, _ = new_checks(cop, bw, ship, since, now, [], budget=60)
    print(f"{ship['name']}: {sum(c['verdict'] == 'confirmed' for c in checks)} images with the ship at its AIS position, "
          f"{sum(c['verdict'] == 'not_found' for c in checks)} without")
    return 0


def follow_cases(cases: list, cop: str, bw: str, now: datetime, budget: int) -> int:
    """New images for open position cases, whatever list the ship is on."""
    used = 0
    for c in cases:
        if c.get('kind') != 'position_unconfirmed' or c['status'] not in ('noted', 'dark') or not c.get('satellite_checks'):
            continue
        latest = parse(c['satellite_checks'][-1]['time'])
        if now - latest > timedelta(days=FOLLOW_DAYS):
            end(c, now, f'No radar image of its AIS position for {FOLLOW_DAYS} days')
            continue
        ship = {**{k: c.get(k) for k in ('mmsi', 'name', 'watch', 'ship_type')}, 'last': c['last']}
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
        newest = c['satellite_checks'][-1]
        heard = parse(pts[-1]['msgtime']) if pts else latest
        if newest['verdict'] == 'confirmed':
            end(c, parse(newest['time']), 'Radar shows a ship at its AIS position again')
        elif now - heard > timedelta(days=ENDED_SILENT_DAYS):
            end(c, heard, 'No longer on AIS in Norwegian waters')
    return used


def end(case: dict, t: datetime, reason: str) -> None:
    """A finding is over. The issue is commented and closed by notify.py."""
    case['status'] = 'ended'
    case['ended'] = {'time': iso(t), 'reason': reason}
    print(f"  {case.get('ref')} {case['name']}: ended ({reason})")


def far_from_land(lat: float, lon: float) -> bool:
    d = COAST_KM / 111.32
    e = d / max(math.cos(math.radians(lat)), 0.1)
    return all(radar.on_water(lat + dy, lon + dx) for dy, dx in ((0, 0), (d, 0), (-d, 0), (0, e), (0, -e)))


def scenes_between(cop: str, bbox: list, start: datetime, end: datetime) -> list:
    """Sentinel-1 scenes over bbox, newest first: [{'time', 'shape'}]. The catalogue returns 100 at most, so 2 h at a time."""
    found = {}
    t = start
    while t < end:
        t1 = min(t + timedelta(hours=2), end)
        for sc in copernicus.find_scenes(cop, bbox, iso(t), iso(t1)):
            if 'VH' in (sc['polarizations'] or []):
                found[sc['time']] = {'time': sc['time'], 'shape': shape(sc['geometry'])}
        t = t1
    return [found[k] for k in sorted(found, reverse=True)]


def candidates(bw: str, watch: dict, skip: set, now: datetime) -> list:
    """Ships to check, most pressing first: [(rank, ship, AIS fixes, jump)] (ranks as in the module text)."""
    sanctioned = {s['mmsi']: s for s in watch['ships']
                  if s['watch'] == 'sanctioned' and (s.get('length_m') or 0) >= MIN_LENGTH_M
                  and zones.in_norwegian_zones(s['last']['lat'], s['last']['lon'])}
    waters = zones._data()[0]
    try:
        not_heard = radio.flags()          # heard only by satellites where land stations hear everyone else (src/radio.py)
    except Exception:
        not_heard = {}
    pick = {}
    for v in barentswatch.fetch_latest(bw):
        m = str(v['mmsi'])
        if v.get('latitude') is None or m in skip:
            continue
        big = 70 <= (v.get('shipType') or 0) <= 89 and (v.get('shipLength') or 0) >= BIG_M
        if m in sanctioned or m in not_heard or (big and zones.in_norwegian_zones(v['latitude'], v['longitude'])):
            pick[m] = v

    def track(m):
        try:
            pts = barentswatch.fetch_track(bw, m, iso(now - timedelta(hours=LOOKBACK_H)), iso(now))
            return m, sorted((p for p in pts if p.get('latitude') is not None), key=lambda p: p['msgtime'])
        except Exception:
            return m, []

    with ThreadPoolExecutor(8) as pool:
        tracks = dict(pool.map(track, pick))
    out = []
    for m, v in pick.items():
        pts = tracks[m]
        if not pts:
            continue
        ship = sanctioned.get(m) or {
            'mmsi': m, 'imo': v.get('imoNumber'), 'name': (v.get('name') or m).strip(), 'watch': 'other',
            'country': MMSI_COUNTRY_MAP.get(m[:3], 'Unknown'), 'ship_type': get_ship_type(v.get('shipType') or 0),
            'length_m': v.get('shipLength'), 'destination': v.get('destination'), 'sanction_sources': None,
            'last': {'lat': v['latitude'], 'lon': v['longitude'], 'speed': v.get('speedOverGround'),
                     'course': v.get('courseOverGround')}}
        jump = position_jump(pts, now - timedelta(hours=LOOKBACK_H), now)
        still = (v.get('speedOverGround') or 0) < STILL_KN and not waters.contains(Point(v['longitude'], v['latitude']))
        out.append((0 if jump or m in not_heard else 1 if still else 2 if m in sanctioned else 3, ship, pts, jump))
    return out


def main() -> int:
    ARCHIVING[0] = True
    now = datetime.now(timezone.utc)
    month = f'{now:%Y-%m}'
    watch = json.loads(WATCH.read_text()) if WATCH.exists() else requests.get(WATCH_URL, timeout=60).json()
    verified = json.loads(VERIFIED.read_text()) if VERIFIED.exists() else {}
    units = json.loads(UNITS.read_text()) if UNITS.exists() else {}
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    cases = case_store.load()
    followed = follow_cases(cases, cop, bw, now, MAX_IMAGES)
    open_cases = {c['mmsi'] for c in cases if c.get('kind') == 'position_unconfirmed' and c['status'] in ('noted', 'dark')}

    todo = candidates(bw, watch, open_cases, now)
    if units.get(month, 0) >= MONTH_UNITS:
        todo = [c for c in todo if c[0] == 2]
        print(f"Satellite quota for {month} spent ({units[month]:.0f} units): sanctioned ships and cases only.")
    last_check = lambda ship: max((c['time'] for c in verified.get(ship['mmsi'], {}).get('checks', [])), default='')
    todo.sort(key=lambda c: (c[0], last_check(c[1])))
    print(f"{len(todo)} ships to check: {sum(c[0] == 0 for c in todo)} jumped, {sum(c[0] == 1 for c in todo)} lying still "
          f"outside 12 nm, {sum(c[0] == 2 for c in todo)} sanctioned, {sum(c[0] == 3 for c in todo)} other")
    used = 0
    if todo:
        lats = [p['latitude'] for c in todo for p in c[2][-1:]]
        lons = [p['longitude'] for c in todo for p in c[2][-1:]]
        scenes = scenes_between(cop, [min(lons) - 1, min(lats) - 0.5, max(lons) + 1, max(lats) + 0.5],
                                now - timedelta(hours=LOOKBACK_H), now)
        for rank, s, pts, jump in todo:
            if used >= RUN_CHECKS:
                break
            rec = verified.setdefault(s['mmsi'], {'name': s['name'], 'checks': []})
            rec['name'], rec['watch'] = s['name'], s['watch']
            if jump:
                rec['jump'] = jump
            rec['checks'] = [c for c in rec['checks'] if c['verdict'] not in UNUSABLE]
            newest = max((parse(c['time']) for c in rec['checks']), default=now - timedelta(hours=LOOKBACK_H))
            for sc in scenes:
                t = parse(sc['time'])
                if t <= newest + timedelta(minutes=2):
                    break
                pos = ais_position(bw, s['mmsi'], t, pts)
                if pos is None or not sc['shape'].contains(Point(pos[1], pos[0])) or not far_from_land(*pos):
                    continue
                try:
                    r = check(cop, s, t, *pos, keep_image=bool(rec['checks']) and rec['checks'][-1]['verdict'] == 'not_found',
                              bw=bw, scene=sc.get('id'))
                except Exception as exc:
                    print(f"  {s['name']} {sc['time']}: check failed: {exc}")
                    continue
                if r['verdict'] in UNUSABLE:
                    continue
                used += 1
                rec['checks'].append(r)
                print(f"  {s['name']:22s} {r['time']} -> {r['verdict']}" + (f" ({r['km']} km)" if 'km' in r else '')
                      + ('' if rank > 1 else '  [jumped]' if rank == 0 else '  [lying still]'))
                break                                                   # newest usable image per ship per run
            rec['checks'] = rec['checks'][-(KEEP_CHECKS if s['watch'] == 'sanctioned' else KEEP_OTHER):]
            case = record_case(cases, s, rec['checks'], pts, NEED_SANCTIONED if s['watch'] == 'sanctioned' else NEED_OTHER)
            if case and not case['notified']['opened']:
                print(f"  {s['name']}: no ship at its AIS position in {sum(c['verdict'] == 'not_found' for c in case['satellite_checks'])} "
                      f"images in a row -> case")
    units[month] = round(units.get(month, 0) + SPENT[0], 1)
    UNITS.write_text(json.dumps(units, indent=1))
    VERIFIED.write_text(json.dumps(verified, indent=1, ensure_ascii=False))
    case_store.save(cases)
    print(f"{used} ships checked, {followed} new images for open cases, {SPENT[0]:.0f} satellite units ({units[month]:.0f} this month)")
    return 0


if __name__ == '__main__':
    if '--enrich' in sys.argv:
        sys.exit(enrich(sys.argv[sys.argv.index('--enrich') + 1]))
    if '--ship' in sys.argv:
        args = dict(zip(sys.argv[1::1], sys.argv[2::1]))
        sys.exit(check_ship(args['--ship'], parse(args.get('--since', iso(datetime.now(timezone.utc) - timedelta(days=13)))[:10] + 'T00:00:00+00:00')))
    sys.exit(main())
