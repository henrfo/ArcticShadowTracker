#!/usr/bin/env python3
"""
A ship on radar that is not on AIS, keeping close to a ship that is.

Found by the sea scan (scripts/scan.py): on 2026-12-04 and 2026-12-07 an object without AIS lay 1 nm from the
coast guard ship KV BARENTSHAV. Every radar pass along that ship's AIS track then showed it on six passes in a row.

    python scripts/beside.py --ship 259317000 --since 2026-11-28 [--write]   # every pass since a date; opens a case
    python scripts/beside.py --follow           # radar job: new passes for open cases, then ships the sea scan queued

The sea scan (scripts/scan.py --job) queues a ship on AIS when an object without AIS lies 0.6 to 2.7 nm from it
(data/beside_queue.json). Each run looks along up to QUEUE_PER_RUN queued ships' tracks, QUEUE_LOOKBACK_DAYS back,
and opens a case when the other ship is there on two passes or more. Nobody needs to run anything by hand.

For each pass over the AIS ship: a box BOX_KM across at 10 m, both radar channels. An object counts as another
ship when it is NEAR_KM to FAR_KM from the AIS position, shows in both channels (VH and VV well above the sea) and
no other ship on AIS is at that spot. The case opens with two such passes, if the object is at most 400 m long,
outside 12 nm and the baseline, and never at the same spot twice (a fish farm, skerry or platform comes back to its
spot). Radar does not show whose ship it is.
"""

import io
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests
import tifffile
from scipy.ndimage import label

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'scripts'))
from src import barentswatch, cases as case_store, copernicus, radar, seastate  # noqa: E402
import verify_watched as vw  # noqa: E402

BOX_KM = 11                  # wide enough for a ship 2.7 nm away
PX = 1100                    # 10 m pixels
NEAR_KM, FAR_KM = 1.1, 5.0   # 0.6 to 2.7 nm from the AIS ship
VH_OVER_SEA_DB, VV_OVER_SEA_DB = 12, 15
MIN_PX = 8
OTHER_AIS_KM = 1.0           # an AIS ship this close to the object explains it
PICTURE_KM = 4.4
FOLLOW_DAYS = 10
ALONE_TO_END = 3             # passes in a row without the other ship
QUEUE = BASE / 'data' / 'beside_queue.json'
QUEUE_PER_RUN = 2
QUEUE_LOOKBACK_DAYS = 4
QUEUE_PASSES = 8             # at most this many passes per queued ship (about 3 satellite units each)
RECHECK_DAYS = 3             # a ship looked at is not looked at again for this long, even if queued again
QUEUE_KEEP_DAYS = 14
MONTH_UNITS = 8500           # stop when the month's satellite quota (data/units.json) reaches this
FIXED_KM = 0.3               # the other object must move between passes: a platform or moored structure does not
MAX_LENGTH_M = 400           # longer than the longest ships: a fish farm, a skerry or a quay


def moves(seen: list) -> bool:
    """True when the object without AIS is a moving ship: never at the same spot (within FIXED_KM) in two passes,
    and not inside the baseline or 12 nm. A fish farm, skerry or platform comes back to its spot; on 2026-12-08 two
    cases near Harstad alternated between two such spots. The real case beside KV BARENTSHAV: closest two 5.6 km."""
    from scan import inside_12nm
    pts = [(c['other']['lat'], c['other']['lon']) for c in seen if c.get('other')]
    if any(inside_12nm(a, b) for a, b in pts):
        return False
    return all(vw.km(a[0], a[1], b[0], b[1]) > FIXED_KM for i, a in enumerate(pts) for b in pts[i + 1:])


def download(cop: str, bbox: list, time_iso: str, px: int = PX, before_min: int = 1, after_min: int = 2) -> np.ndarray:
    """VV and VH in decibels, shape (px, px, 2), NaN where there is no image."""
    t0 = vw.parse(time_iso)
    body = {
        'input': {'bounds': {'bbox': bbox, 'properties': {'crs': 'http://www.opengis.net/def/crs/EPSG/0/4326'}},
                  'data': [{'type': 'sentinel-1-grd', 'dataFilter': {
                      'timeRange': {'from': (t0 - timedelta(minutes=before_min)).isoformat(),
                                    'to': (t0 + timedelta(minutes=after_min)).isoformat()},
                      'mosaickingOrder': 'mostRecent'}}]},
        'output': {'width': px, 'height': px, 'responses': [{'identifier': 'default', 'format': {'type': 'image/tiff'}}]},
        'evalscript': "//VERSION=3\nfunction setup(){return{input:[{bands:['VV','VH','dataMask'],units:['LINEAR_POWER','LINEAR_POWER','DN']}],"
                      "output:{bands:2,sampleType:'UINT16'}}}\n"
                      "function e(v){return Math.min(65535,Math.max(1,Math.round((10*Math.log10(Math.max(v,1e-6))+60)*500)+1))}\n"
                      "function evaluatePixel(s){if(!s.dataMask)return[0,0];return[e(s.VV),e(s.VH)]}",
    }
    resp = requests.post(f'{copernicus.API}/process', json=body, timeout=300, headers={'Authorization': f'Bearer {cop}'})
    resp.raise_for_status()
    vw.SPENT[0] += copernicus.units(px, px, bands=2)
    raw = tifffile.imread(io.BytesIO(resp.content)).astype(np.float32)
    return np.where(raw == 0, np.nan, (raw - 1) / 500 - 60)


def look(cop: str, bw: str, mmsi: str, t: datetime, pts: list, stamp: str, scene: str = None) -> dict | None:
    """One pass: is another ship near the AIS ship? None when the AIS position is unknown or not imaged."""
    pos = vw.ais_position(bw, mmsi, t, pts)
    if pos is None:
        return None
    lat, lon = pos
    half = BOX_KM / 2 / 111.32
    half_lon = half / max(math.cos(math.radians(lat)), 0.1)
    bbox = [lon - half_lon, lat - half, lon + half_lon, lat + half]
    db = download(cop, bbox, vw.iso(t))
    vv, vh = db[..., 0], db[..., 1]
    c = PX // 2
    if np.isnan(vh[c - 150:c + 150, c - 150:c + 150]).mean() > 0.1:
        return None
    near = min(pts, key=lambda q: abs((vw.parse(q['msgtime']) - t).total_seconds()))
    check = {'time': vw.iso(t), 'ship': {'lat': round(lat, 5), 'lon': round(lon, 5), 'course': near.get('courseOverGround'),
                                         'speed': near.get('speedOverGround')}, 'result': 'alone'}
    if scene:
        check['scene'] = scene
    sea = seastate.at(lat, lon, t)
    if sea:
        check['sea'] = sea
    lab, n = label(vh > np.nanmedian(vh) + VH_OVER_SEA_DB)
    m_per_px = BOX_KM * 1000 / PX
    found = []
    for i in range(1, n + 1):
        ys, xs = np.where(lab == i)
        if len(ys) < MIN_PX:
            continue
        north, east = (c - ys.mean()) * m_per_px, (xs.mean() - c) * m_per_px
        d = math.hypot(north, east) / 1000
        peak_vv = float(np.nanmax(vv[lab == i]))
        if not NEAR_KM <= d <= FAR_KM or peak_vv < np.nanmedian(vv) + VV_OVER_SEA_DB:
            continue
        o_lat = lat + north / 111_320
        o_lon = lon + east / (111_320 * math.cos(math.radians(lat)))
        if not vw.far_from_land(o_lat, o_lon):
            continue
        bright = vv[ys.min():ys.max() + 1, xs.min():xs.max() + 1] > np.nanmedian(vv) + VV_OVER_SEA_DB
        by, bx = np.where(bright)
        length = int((max(np.ptp(by), np.ptp(bx)) + 1) * m_per_px) if len(by) else 0
        found.append({'lat': round(o_lat, 5), 'lon': round(o_lon, 5), 'km': round(d, 2),
                      'bearing': round(math.degrees(math.atan2(east, north)) % 360), 'length_m': length, 'peak_vv': peak_vv})
    if found:
        # other ships on AIS in the box explain objects at their own positions
        ring = [[bbox[0], bbox[1]], [bbox[2], bbox[1]], [bbox[2], bbox[3]], [bbox[0], bbox[3]], [bbox[0], bbox[1]]]
        w = timedelta(minutes=vw.STILL_MAX_MIN)
        others = []
        for m in barentswatch.fetch_mmsi_in_area(bw, ring, vw.iso(t - w), vw.iso(t + w)):
            if str(m) != str(mmsi):
                p = vw.ais_position(bw, m, t)
                if p:
                    others.append(p)
        found = [o for o in found if all(vw.km(o['lat'], o['lon'], p[0], p[1]) > OTHER_AIS_KM for p in others)]
    found = [o for o in found if o['length_m'] <= MAX_LENGTH_M]
    if found:
        o = max(found, key=lambda o: o['peak_vv'])
        check.update(result='beside', other={k: o[k] for k in ('lat', 'lon', 'km', 'bearing', 'length_m')})
        # picture: PICTURE_KM across, centred between the two ships
        mid_n = (o['lat'] - lat) * 111_320 / 2
        mid_e = (o['lon'] - lon) * 111_320 * math.cos(math.radians(lat)) / 2
        r0, c0 = int(c - mid_n / m_per_px), int(c + mid_e / m_per_px)
        h = int(PICTURE_KM * 1000 / m_per_px / 2)
        r0, c0 = min(max(r0, h), PX - h), min(max(c0, h), PX - h)
        cut = vh[r0 - h:r0 + h, c0 - h:c0 + h]
        c_lat, c_lon = lat + (c - r0) * m_per_px / 111_320, lon + (c0 - c) * m_per_px / (111_320 * math.cos(math.radians(lat)))
        dl = PICTURE_KM / 2 / 111.32
        dn = dl / max(math.cos(math.radians(lat)), 0.1)
        check['bbox'] = [round(c_lon - dn, 5), round(c_lat - dl, 5), round(c_lon + dn, 5), round(c_lat + dl, 5)]
        check['image'] = radar.save_png(10 ** (cut / 10), f"beside-{mmsi}-{stamp}.png")
    return check


def checks_since(cop: str, bw: str, mmsi: str, since: datetime, now: datetime, have: list, budget: int = 99) -> list:
    pts = sorted(barentswatch.fetch_track(bw, mmsi, vw.iso(since - timedelta(hours=1)), vw.iso(now)), key=lambda p: p['msgtime'])
    pts = [p for p in pts if p.get('latitude') is not None]
    done = [vw.parse(c['time']) for c in have]
    out = []
    for p in reversed(vw.passes_along(cop, pts, since, now)):        # newest first, so the budget keeps the recent ones
        t = vw.parse(p['time'])
        if len(out) >= budget or any(abs((t - d).total_seconds()) < 120 for d in done):
            continue
        pos = vw.ais_position(bw, mmsi, t, pts)
        x0, y0, x1, y1 = p['bbox']
        if pos is None or not (x0 <= pos[1] <= x1 and y0 <= pos[0] <= y1) or not vw.far_from_land(*pos):
            continue
        try:
            r = look(cop, bw, mmsi, t, pts, vw.iso(t).replace('-', '').replace(':', ''), p.get('id'))
        except Exception as exc:
            print(f"  {p['time']}: failed: {exc}")
            continue
        if r is None:
            continue
        out.append(r)
        done.append(t)
        print(f"  {r['time']} {r['ship']['lat']:.3f} {r['ship']['lon']:.3f} -> {r['result']}"
              + (f", {r['other']['km']} km at {r['other']['bearing']:03d} deg, {r['other']['length_m']} m" if r['result'] == 'beside' else ''))
    return sorted(out, key=lambda c: c['time'])


def update(case: dict) -> None:
    seen = [c for c in case['checks'] if c['result'] == 'beside']
    case['since'] = seen[0]['time']
    case['last'] = {'lat': seen[-1]['other']['lat'], 'lon': seen[-1]['other']['lon'], 'speed': None, 'course': None}
    lengths = sorted(c['other']['length_m'] for c in seen if c['other']['length_m'] >= 40)
    case['radar_length_m'] = [lengths[0], lengths[-1]] if lengths else None
    tail = [c['result'] for c in case['checks'][-ALONE_TO_END:]]
    if len(tail) == ALONE_TO_END and all(r == 'alone' for r in tail):
        case['status'] = 'ended'
        case['ended'] = {'time': case['checks'][-ALONE_TO_END]['time'],
                         'reason': f"Not beside {case['beside']['name']} in {ALONE_TO_END} radar images in a row"}


def open_case(cases: list, ship: dict, checks: list) -> dict:
    """A case for the ship not on AIS beside `ship`, or the existing one, with these checks."""
    mmsi = ship['mmsi']
    case = next((c for c in cases if c.get('kind') == 'no_ais' and (c.get('beside') or {}).get('mmsi') == str(mmsi)
                 and c['status'] != 'ended'), None)
    seen = [c for c in checks if c['result'] == 'beside']
    if case is None:
        case = {'id': f"noais-{mmsi}-{seen[0]['time'][:16].replace('-', '').replace(':', '')}", 'kind': 'no_ais',
                'name': 'Unidentified ship', 'mmsi': None, 'imo': None, 'watch': 'other', 'country': None,
                'ship_type': None, 'length_m': None, 'destination': None, 'sanction_sources': None,
                'beside': {'mmsi': str(mmsi), 'name': ' '.join(ship['name'].split())},
                'near': None, 'status': 'noted', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
                'radar': [], 'issue': None, 'notified': {'opened': False, 'radar': 0, 'closed': False}}
        cases.append(case)
    case['checks'] = sorted({c['time']: c for c in case.get('checks', []) + checks}.values(), key=lambda c: c['time'])
    update(case)
    return case


def from_queue(cases: list, cop: str, bw: str, now: datetime) -> int:
    """Look along the tracks of ships the sea scan queued. Returns how many were looked at."""
    queue = json.loads(QUEUE.read_text()) if QUEUE.exists() else {}
    looked = 0
    for mmsi, item in sorted(queue.items(), key=lambda kv: kv[1]['last'], reverse=True):
        checked = item.get('checked')
        if checked and (checked >= item['last'] or now - vw.parse(checked) < timedelta(days=RECHECK_DAYS)):
            continue
        if any(c.get('kind') == 'no_ais' and (c.get('beside') or {}).get('mmsi') == mmsi and c['status'] != 'ended' for c in cases):
            item['checked'] = vw.iso(now)                         # already a case: the follow-up takes care of it
            continue
        if looked >= QUEUE_PER_RUN:
            break
        try:
            ship = vw.ship_details(bw, mmsi)
        except SystemExit:
            item.update(checked=vw.iso(now), result='not on AIS now')
            continue
        print(f"{ship['name']} (queued: object without AIS close by at {item['last'][:16]}):")
        try:
            checks = checks_since(cop, bw, mmsi, now - timedelta(days=QUEUE_LOOKBACK_DAYS), now, [], budget=QUEUE_PASSES)
        except Exception as exc:
            print(f"  failed: {exc}")
            continue
        seen = [c for c in checks if c['result'] == 'beside']
        item.update(checked=vw.iso(now), result=f"another ship beside it on {len(seen)} of {len(checks)} passes")
        looked += 1
        if len(seen) >= 2 and not moves(seen):
            print("  -> not opened: the object came back to the same spot, or lay inside 12 nm (a fixed structure or a small boat)")
        elif len(seen) >= 2:
            case = open_case(cases, ship, checks)
            print(f"  -> case for a ship not on AIS beside {case['beside']['name']}")
    keep = vw.iso(now - timedelta(days=QUEUE_KEEP_DAYS))
    QUEUE.write_text(json.dumps({m: i for m, i in queue.items() if i['last'] >= keep}, indent=1, ensure_ascii=False))
    return looked


def create(mmsi: str, since: datetime, write: bool) -> int:
    now = datetime.now(timezone.utc)
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    ship = vw.ship_details(bw, mmsi)
    cases = case_store.load()
    case = next((c for c in cases if c.get('kind') == 'no_ais' and (c.get('beside') or {}).get('mmsi') == str(mmsi)), None)
    checks = sorted((case['checks'] if case else []) + checks_since(cop, bw, mmsi, since, now, case['checks'] if case else []),
                    key=lambda c: c['time'])
    seen = [c for c in checks if c['result'] == 'beside']
    print(f"{ship['name']}: another ship beside it on {len(seen)} of {len(checks)} passes; {vw.SPENT[0]:.0f} satellite units")
    if write and len(seen) >= 2 and not moves(seen):
        print("not opened: the object came back to the same spot, or lay inside 12 nm (a fixed structure or a small boat)")
    elif write and len(seen) >= 2:
        case = open_case(cases, ship, checks)
        case_store.save(cases)
        print(f"case {case.get('ref')} saved")
    return 0


def follow() -> int:
    """Radar job: new passes for open cases, then the queue. Counts the satellite quota in data/units.json."""
    now = datetime.now(timezone.utc)
    units_path = BASE / 'data' / 'units.json'
    units = json.loads(units_path.read_text()) if units_path.exists() else {}
    month = f'{now:%Y-%m}'
    if units.get(month, 0) >= MONTH_UNITS:
        print(f"Satellite quota for {month} spent ({units[month]:.0f} units): nothing looked at.")
        return 0
    cases = case_store.load()
    todo = [c for c in cases if c.get('kind') == 'no_ais' and c.get('beside') and not c.get('ended') and c['status'] not in ('cleared', 'set_aside')
            and now - vw.parse(c['checks'][-1]['time']) < timedelta(days=FOLLOW_DAYS)]
    queue = json.loads(QUEUE.read_text()) if QUEUE.exists() else {}
    if not todo and not queue:
        print("No ship to follow and none queued.")
        return 0
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    for c in todo:
        try:
            more = checks_since(cop, bw, c['beside']['mmsi'], vw.parse(c['checks'][-1]['time']), now, c['checks'])
        except Exception as exc:
            print(f"  {c.get('ref')}: failed: {exc}")
            continue
        if more:
            c['checks'] = sorted(c['checks'] + more, key=lambda x: x['time'])
            update(c)
    looked = from_queue(cases, cop, bw, now)
    case_store.save(cases)
    units[month] = round(units.get(month, 0) + vw.SPENT[0], 1)
    units_path.write_text(json.dumps(units, indent=1))
    print(f"{len(todo)} open cases followed, {looked} queued ships looked at, {vw.SPENT[0]:.0f} satellite units")
    return 0


def enrich(ref: str) -> int:
    """Scene ID and sea state for the images of an existing case (python scripts/beside.py --enrich REF)."""
    cases = case_store.load()
    case = next(c for c in cases if c.get('ref') == ref)
    cop = copernicus.get_token()
    for x in case['checks']:
        t, a = vw.parse(x['time']), x['ship']
        if 'scene' not in x:
            box = [a['lon'] - 0.01, a['lat'] - 0.01, a['lon'] + 0.01, a['lat'] + 0.01]
            near = [s for s in copernicus.find_passes(cop, box, vw.iso(t - timedelta(minutes=2)), vw.iso(t + timedelta(minutes=2))) if s.get('id')]
            if near:
                x['scene'] = min(near, key=lambda s: abs((vw.parse(s['time']) - t).total_seconds()))['id']
        if 'sea' not in x:
            sea = seastate.at(a['lat'], a['lon'], t)
            if sea:
                x['sea'] = sea
        print(f"  {x['time'][:16]} {x['result']:7s} {str(x.get('scene'))[:40]:40s} {x.get('sea')}")
    case_store.save(cases)
    return 0


if __name__ == '__main__':
    if '--enrich' in sys.argv:
        sys.exit(enrich(sys.argv[sys.argv.index('--enrich') + 1]))
    if '--follow' in sys.argv:
        sys.exit(follow())
    args = dict(zip(sys.argv[1:], sys.argv[2:]))
    sys.exit(create(args['--ship'], vw.parse(args['--since'][:10] + 'T00:00:00+00:00'), '--write' in sys.argv))
