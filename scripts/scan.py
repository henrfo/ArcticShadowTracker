#!/usr/bin/env python3
"""
Radar minus AIS: every ship-sized object a Sentinel-1 pass sees in an area, minus what explains it.

    1. every object the radar sees (src/radar.py: VH channel, 40 m pixels),
    2. minus the ships on AIS at that minute (BarentsWatch and Kystdatahuset together; each ship moved
       to the image time). Kystdatahuset alone misses ships far offshore: tested 4-7 Dec 2026 at 73N 28E,
       it returned no ship where BarentsWatch heard 24 transmitters.
    3. minus fixed objects (seen at the same spot in several passes: rigs, production ships, skerries),
    = objects nobody accounts for.

Measured in reverse as well: of the ships AIS puts inside the image, how many the radar finds.

    python scripts/scan.py --bbox 26,70.6,31.8,73.3 --start 2026-11-30 --end 2026-12-07 --out OUT [--passes 5]

Writes OUT/scan.json and a radar picture of every object left over. Images are kept in OUT/cache, so a
second run costs no satellite quota.

As a job (the radar workflow runs it every 3 hours):

    python scripts/scan.py --job

scans every new pass over AREAS (six since 2026-12-30) at 80 m and adds it to data/detections/<month>.json: each object with its
position, size, the AIS ship it matched if any, whether it is a fixed object (same spot in three passes) and
whether an object without AIS was seen again in another pass within 24 h. Tested 2026-12-07: 80 m pixels find the
same 62 known ships of 60 m or more as 40 m, for a quarter of the quota (about 30 units a day for both areas).

    python scripts/scan.py --echoes site/echoes.json     # site build: the last ECHO_DAYS days for the page

Each object left over outside 12 nm is then looked at again at 10 m, in both radar channels, in a box CONFIRM_KM across
(confirm(), about 0.4 units): it holds when it is bright in VH and VV, as a ship's hull is, and at most 400 m long; its
10 m length and picture are kept as 'check10'. At 80 m one pixel is 80 m, so a single bright pixel can be sea clutter.
"""

import argparse
import json
import math
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image
from shapely import affinity
from shapely.geometry import Point, box, shape
from shapely.ops import unary_union
from shapely.prepared import prep
from scipy.ndimage import label

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import barentswatch, copernicus, kystdatahuset, radar, zones  # noqa: E402

AREAS = {'bear_island': [14.5, 73.4, 18.5, 74.5],        # fishing ground; north of 74.5 the satellite uses another mode
         'varanger': [26.0, 70.6, 31.8, 73.3],           # the approaches to the Varanger fjord and the Kola coast
         'north_cape': [20.5, 70.9, 26.0, 72.2],         # added 2026-12-08: the tanker route west from Murmansk
         'andoya': [11.5, 68.6, 17.0, 70.0],             # added 2026-12-08: Andøya and Vesterålen offshore, the Svalbard cable landing
         'svalbard_cable': [13.5, 70.0, 18.5, 73.4],     # added 2026-12-08: the Svalbard cable between Andøya and Bear Island
         'kola_gate': [31.8, 70.0, 34.5, 73.3],          # added 2026-12-30: east of 'varanger', the way in and out of the Kola coast
         'kola_coast': [32.4, 69.2, 41.0, 70.6]}         # added 2026-12-30: along the Russian coast, from Murmansk to the White Sea
COAST_AREAS = ('kola_coast',)  # Global Fishing Watch often hears nobody here either, also ships that are on AIS before and after. So an object
                              # is a ship seen by radar, with the ships heard near it: never 'not on AIS'
FIRST_LOOKBACK_H = 24 * 13    # an area scanned for the first time starts this far back
FAR_AREAS = ('kola_gate',)    # Norwegian receivers hear too few ships here: of the first 11 objects 'not on AIS', Global Fishing Watch had
                              # AIS for 9. Shown only once they have answered, and never followed beside another ship
JOB_RES_M = 80
JOB_LOOKBACK_H = 48
JOB_MIN_COVER = 0.15          # most passes image part of an area; the area actually imaged is stored per pass
JOB_MONTH_UNITS = 8500       # of Copernicus's 10,000 a month, counted in data/units.json with the position check
BESIDE_KM = (1.1, 5.0)       # a left-over object this far from a ship on AIS: look along that ship's track (scripts/beside.py)
TILE_KM = 96                 # Process API limit is 2500 px a side = 100 km at 40 m
RES_M = 40
SHIP_MIN_M = 60              # the detector is validated for ships this long (src/radar.py)
SHIP_MIN_PEAK_DB = -15
COAST_KM = 5                 # nearer land than this, skerries and quays look like ships
AIS_WINDOW_H = 3             # AIS fixes this long before and after the image
MATCH_KM = 0.5               # radar object this close to an AIS ship is that ship ...
MATCH_KM_PER_KN = 0.06       # ... plus this per knot: radar draws a moving ship beside its true place (~0.6 km at 10 kn)
MATCH_DRIFT = 0.5            # ... plus half of what it could have sailed since or until its nearest fix
MATCH_MAX_KM = 10
SAME_SHIP_KM = 1.0         # an object this close to the faint spot matched to its nearest AIS ship is that ship (same_ship)
ONE_SIDED_MAX_MIN = 60       # a ship with fixes on one side only is moved by speed and course, up to this long
SURE_FIX_MIN = 10            # 'AIS says it is here' for the detection rate: a fix this close to the image time
FIXED_M = 300                # same spot, for fixed objects (a production ship swings round its mooring)
FIXED_MIN_PASSES = 3
DUPLICATE_M = 500            # one ship cut in two by a tile edge
TWICE_H, TWICE_KN = 24, 20   # 'seen twice': another pass within this many hours, within reach at this speed
CHIP_KM = 8
CONFIRM_KM, CONFIRM_PX = 4, 400   # the 10 m look at each left-over object
CONFIRM_NEAR_M = 400         # the object at 10 m lies this close to where the 80 m scan put it
CONFIRM_PER_RUN = 30
GFW_AFTER_DAYS = 5         # Global Fishing Watch has an image's ships about this long after it
GFW_GIVE_UP_DAYS = 14
GFW_KM = 1.5               # their detection this close, in the same hour, is the same ship
GFW_PER_RUN = 30
ECHO_DAYS = 7                # the page shows ships not on AIS from this many days


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


# ---------- area ----------
def tiles(bbox: list) -> list:
    """bbox cut into pieces no larger than TILE_KM a side."""
    x0, y0, x1, y1 = bbox
    rows = math.ceil((y1 - y0) * 111.32 / TILE_KM)
    out = []
    for r in range(rows):
        a, b = y0 + (y1 - y0) * r / rows, y0 + (y1 - y0) * (r + 1) / rows
        cols = math.ceil((x1 - x0) * 111.32 * math.cos(math.radians(a)) / TILE_KM)
        for c in range(cols):
            out.append([round(x0 + (x1 - x0) * c / cols, 4), round(a, 4), round(x0 + (x1 - x0) * (c + 1) / cols, 4), round(b, 4)])
    return out


class Coast:
    """Is a position at least COAST_KM from land (Natural Earth 1:50m)?"""

    def __init__(self, bbox: list):
        x0, y0, x1, y1 = bbox
        self.k = math.cos(math.radians((y0 + y1) / 2))        # squeeze longitude so a degree is a degree
        fc = json.loads(radar.LAND_GEOJSON_PATH.read_text())
        land = unary_union([shape(f['geometry']) for f in fc['features']]).intersection(box(x0 - 2, y0 - 1, x1 + 2, y1 + 1))
        self.near = prep(affinity.scale(land, xfact=self.k, yfact=1, origin=(0, 0)).buffer(COAST_KM / 111.32))

    def clear(self, lat: float, lon: float) -> bool:
        return not self.near.contains(Point(lon * self.k, lat))


_INNER = []


def inside_12nm(lat: float, lon: float) -> bool:
    """Inside Norway's territorial waters or the waters inside its baseline (fjords and sounds), where small boats
    (under 15 m are not in the open AIS), fish farms and skerries are. The territorial-waters polygon has the
    internal waters as holes; filled here. Tested 2026-12-08: fish farms near Harstad counted as open sea before."""
    if not _INNER:
        from shapely.geometry import Polygon
        w = zones._data()[0]
        _INNER.append(prep(unary_union([Polygon(q.exterior) for q in getattr(w, 'geoms', [w])])))
    return _INNER[0].contains(Point(lon, lat))


def passes(scenes: list, area) -> list:
    """Scenes taken within two minutes of each other are one pass: [{'time', 'first', 'cover', ...}]."""
    groups = []
    for s in scenes:
        if groups and parse(s['time']) - parse(groups[-1][-1]['time']) <= timedelta(minutes=2):
            groups[-1].append(s)
        else:
            groups.append([s])
    out = []
    for g in groups:
        foot = unary_union([shape(s['geometry']) for s in g])
        first, last = parse(g[0]['time']), parse(g[-1]['time']) + timedelta(seconds=27)   # a scene lasts ~27 s
        out.append({'time': iso(first + (last - first) / 2), 'first': g[0]['time'], 'footprint': foot,
                    'cover': round(foot.intersection(area).area / area.area, 2),
                    'orbit': g[0]['orbit'], 'direction': g[0]['direction']})
    return out


# ---------- radar ----------
def coarsen(vh: np.ndarray, f: int) -> np.ndarray:
    """Average f x f pixels into one (power, not decibels). A block with any no-data is no-data."""
    h, w = (vh.shape[0] // f) * f, (vh.shape[1] // f) * f
    return vh[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3))


def fetch(token: str, tile: list, first_iso: str, cache: Path, used: list) -> np.ndarray:
    stem = f"{first_iso.replace(':', '').replace('-', '')}_{'_'.join(str(v) for v in tile)}.npz"
    fine = cache / f"vh_{stem}"                                   # 40 m
    name = fine if RES_M == 40 else cache / f"vh{RES_M}_{stem}"
    if name.exists():
        return np.load(name)['vh']
    if RES_M > 40 and RES_M % 40 == 0 and fine.exists():          # test coarser pixels on images already paid for
        return coarsen(np.load(fine)['vh'], RES_M // 40)
    vh = copernicus.download_vh16(token, tile, first_iso, RES_M)
    used.append(copernicus.units(vh.shape[1], vh.shape[0]))
    np.savez_compressed(name, vh=vh)
    return vh


def chip(vh: np.ndarray, tile: list, lat: float, lon: float, path: Path) -> None:
    """Grey radar picture CHIP_KM across, the object in the middle (-35 dB black .. -5 dB white)."""
    h, w = vh.shape
    x0, y0, x1, y1 = tile
    r, c = int((y1 - lat) / (y1 - y0) * h), int((lon - x0) / (x1 - x0) * w)
    half = int(CHIP_KM * 1000 / RES_M / 2)
    pad = np.full((h + 2 * half, w + 2 * half), np.nan, dtype=np.float32)
    pad[half:half + h, half:half + w] = vh
    cut = pad[r:r + 2 * half, c:c + 2 * half]
    grey = (np.clip((10 * np.log10(np.maximum(np.nan_to_num(cut), 1e-6)) + 35) / 30, 0, 1) * 255).astype(np.uint8)
    Image.fromarray(grey, 'L').resize((grey.shape[1] * 2, grey.shape[0] * 2), Image.NEAREST).save(path, optimize=True)


def covered(grids: list, lat: float, lon: float, well_inside: bool = False) -> bool:
    """Did the pass image this spot? well_inside: also clear of the image edge, where the detector does not look."""
    for tile, vh in grids:
        x0, y0, x1, y1 = tile
        if x0 <= lon < x1 and y0 <= lat < y1:
            h, w = vh.shape
            r, c = min(int((y1 - lat) / (y1 - y0) * h), h - 1), min(int((lon - x0) / (x1 - x0) * w), w - 1)
            if not well_inside:
                return not np.isnan(vh[max(r - 2, 0):r + 3, max(c - 2, 0):c + 3]).all()
            k = int(radar.EDGE_MASK_M * 1.5 / RES_M)       # the detector ignores the last km before no-data
            return not np.isnan(vh[max(r - k, 0):r + k + 1, max(c - k, 0):c + k + 1]).any()
    return False


def scanned_km2(grids: list, coast: Coast) -> tuple:
    """Sea area the pass actually imaged, at least COAST_KM from land (sampled every ~2 km): (all, outside 12 nm)."""
    total, outside, step = 0.0, 0.0, 50
    for tile, vh in grids:
        x0, y0, x1, y1 = tile
        h, w = vh.shape
        cell = (y1 - y0) * 111.32 / h * step * (x1 - x0) * 111.32 * math.cos(math.radians((y0 + y1) / 2)) / w * step
        for r in range(step // 2, h, step):
            lat = y1 - (r + 0.5) * (y1 - y0) / h
            for c in range(step // 2, w, step):
                lon = x0 + (c + 0.5) * (x1 - x0) / w
                if not np.isnan(vh[r, c]) and coast.clear(lat, lon):
                    total += cell
                    if not inside_12nm(lat, lon):
                        outside += cell
    return total, outside


# ---------- AIS ----------
def ais_fixes(bw_token: str, bbox: list, t: datetime) -> tuple:
    """({mmsi: [(time, lat, lon, speed_kn, course), ...]}, {mmsi: name}) from both AIS sources, AIS_WINDOW_H each side of t."""
    w = timedelta(hours=AIS_WINDOW_H)
    names = {}
    try:
        fixes = kystdatahuset.positions(bbox, t - w, t + w)
    except Exception as exc:
        print(f"    Kystdatahuset failed: {exc}")
        fixes = {}
    x0, y0, x1, y1 = bbox
    try:        # BarentsWatch keeps 14 days
        mmsis = barentswatch.fetch_mmsi_in_area(bw_token, [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], iso(t - w), iso(t + w))
    except Exception as exc:
        print(f"    BarentsWatch failed: {exc}")
        mmsis = []

    def one(mmsi):
        try:
            return mmsi, barentswatch.fetch_track(bw_token, mmsi, iso(t - w), iso(t + w))
        except Exception:
            return mmsi, []

    with ThreadPoolExecutor(8) as pool:
        for mmsi, pts in pool.map(one, mmsis):
            for q in pts:
                if q.get('latitude') is None:
                    continue
                fixes.setdefault(str(mmsi), []).append((parse(q['msgtime']), q['latitude'], q['longitude'],
                                                        q.get('speedOverGround'), q.get('courseOverGround')))
                if q.get('name'):
                    names[str(mmsi)] = q['name']
    for pts in fixes.values():
        pts.sort(key=lambda q: q[0])
    return fixes, names


def reach(speed_kn: float, gap_min: float) -> float:
    """How far from its computed place a ship's radar object may be."""
    return round(min(MATCH_KM + MATCH_KM_PER_KN * speed_kn + MATCH_DRIFT * (speed_kn + 2) * 1.852 * gap_min / 60, MATCH_MAX_KM), 2)


def ais_at(fixes: dict, t: datetime) -> list:
    """Every ship placed at time t: [{'mmsi', 'lat', 'lon', 'gap_min', 'how'}]."""
    out = []
    for mmsi, pts in fixes.items():
        before = [p for p in pts if p[0] <= t]
        after = [p for p in pts if p[0] > t]
        a, b = (before[-1] if before else None), (after[0] if after else None)
        if a and b:
            span = (b[0] - a[0]).total_seconds()
            f = (t - a[0]).total_seconds() / span if span else 0
            gap = min((t - a[0]).total_seconds(), (b[0] - t).total_seconds()) / 60
            made = km(a[1], a[2], b[1], b[2]) / 1.852 / (span / 3600) if span else 0      # knots made good
            out.append({'mmsi': mmsi, 'lat': a[1] + f * (b[1] - a[1]), 'lon': a[2] + f * (b[2] - a[2]),
                        'gap_min': round(gap, 1), 'how': 'between two fixes',
                        'reach_km': reach(max(a[3] or 0, b[3] or 0, made), gap)})
            continue
        p = a or b
        gap = abs((t - p[0]).total_seconds()) / 60
        if gap > ONE_SIDED_MAX_MIN:
            continue
        nm = (p[3] or 0) * (t - p[0]).total_seconds() / 3600           # negative when the fix is after the image
        course = math.radians(p[4] or 0)
        out.append({'mmsi': mmsi, 'lat': p[1] + nm / 60 * math.cos(course),
                    'lon': p[2] + nm / 60 * math.sin(course) / max(math.cos(math.radians(p[1])), 0.01),
                    'gap_min': round(gap, 1), 'how': 'from one fix, by speed and course',
                    'reach_km': reach(p[3] or 0, gap)})
    return out


def match(objects: list, ships: list) -> None:
    """Pair each AIS ship with at most one radar object, nearest pairs first. Marks both."""
    pairs = []
    for s in ships:
        for o in objects:
            if abs(o['lat'] - s['lat']) < 0.1:
                d = km(o['lat'], o['lon'], s['lat'], s['lon'])
                if d <= s['reach_km']:
                    pairs.append((d, id(o), id(s), o, s))
    taken = set()
    for d, io, is_, o, s in sorted(pairs, key=lambda p: p[:3]):
        if io in taken or is_ in taken:
            continue
        taken |= {io, is_}
        o['ais'] = {'mmsi': s['mmsi'], 'km': round(d, 2), 'gap_min': s['gap_min']}
        s['radar'] = {'km': round(d, 2), 'length_m': o['length_m']}


# ---------- one pass ----------
def scan_pass(p: dict, bbox: list, coast: Coast, token: str, bw_token: str, out: Path, used: list) -> dict:
    t = parse(p['time'])
    grids, objects = [], []
    for tile in tiles(bbox):
        if not p['footprint'].intersects(box(*tile)):
            continue
        vh = fetch(token, tile, p['first'], out / 'cache', used)
        if np.isnan(vh).all():
            continue
        grids.append((tile, vh))
        for o in radar.detect_ships(vh, tile):
            if coast.clear(o['lat'], o['lon']):
                objects.append({**o, 'tile': len(grids) - 1, 'inside_12nm': inside_12nm(o['lat'], o['lon'])})
    objects.sort(key=lambda o: -o['length_m'])
    kept = []
    for o in objects:                                  # the same ship on both sides of a tile edge
        if all(km(o['lat'], o['lon'], q['lat'], q['lon']) * 1000 > DUPLICATE_M for q in kept):
            kept.append(o)
    objects = kept

    x0, y0, x1, y1 = bbox
    wide = [x0 - 1.5, y0 - 0.5, x1 + 1.5, y1 + 0.5]    # ships just outside now may have been inside at image time
    fixes, names = ais_fixes(bw_token, wide, t)
    ships = [{**s, 'name': names.get(s['mmsi']), 'well_inside': covered(grids, s['lat'], s['lon'], True)}
             for s in ais_at(fixes, t) if covered(grids, s['lat'], s['lon'])]
    match(objects, ships)
    area, outside = scanned_km2(grids, coast)
    return {'time': p['time'], 'orbit': p['orbit'], 'direction': p['direction'], 'cover': p['cover'],
            'km2': round(area), 'km2_outside_12nm': round(outside), 'objects': objects, 'ships': ships, 'grids': grids}


def mark_fixed(results: list) -> list:
    """Objects seen at the same spot in FIXED_MIN_PASSES passes or more are fixed. Returns their positions."""
    spots = []                                         # [{'lat', 'lon', 'passes': set, 'objects': []}]
    for i, r in enumerate(results):
        for o in r['objects']:
            for s in spots:
                if km(o['lat'], o['lon'], s['lat'], s['lon']) * 1000 <= FIXED_M:
                    s['passes'].add(i); s['objects'].append(o)
                    break
            else:
                spots.append({'lat': o['lat'], 'lon': o['lon'], 'passes': {i}, 'objects': [o]})
    fixed = [s for s in spots if len(s['passes']) >= FIXED_MIN_PASSES]
    for s in fixed:
        for o in s['objects']:
            o['fixed'] = True
    return [{'lat': s['lat'], 'lon': s['lon'], 'passes': len(s['passes']),
             'length_m': max(o['length_m'] for o in s['objects'])} for s in fixed]


def seen_twice(report: dict) -> None:
    """A left-over object counts as seen twice when another pass within 24 h has a left-over object a ship could have reached."""
    left = [(parse(p['time']), o) for p in report['passes'] for o in p['detections'] if o['kind'] == 'none' and o['ship_sized']]
    for t, o in left:
        for u, q in left:
            hours = abs((u - t).total_seconds()) / 3600
            if q is not o and 0.5 <= hours <= TWICE_H and km(o['lat'], o['lon'], q['lat'], q['lon']) <= 2 + TWICE_KN * 1.852 * hours:
                o['seen_twice'] = True


def same_ship(o: dict, detections: list) -> bool:
    """Radar can draw one ship as two spots. When the AIS ship nearest to this object was matched to a spot too faint to be
    a ship itself, within SAME_SHIP_KM, the object is that ship (2026-12-22: RAINBOW SPIRIT, shown as a ship not on AIS)."""
    near = (o.get('near_ais') or {}).get('mmsi')
    return bool(near) and any((q.get('ais') or {}).get('mmsi') == near and not q['ship_sized']
                              and km(o['lat'], o['lon'], q['lat'], q['lon']) <= SAME_SHIP_KM for q in detections)


def classify(store: dict) -> None:
    """Across everything stored for an area: which objects are fixed, which are left over, which were seen twice.
    The 12 nm test is run again on every object, so an object stored under an older rule follows the current one."""
    for area in AREAS:
        hist = sorted((p for p in store['passes'] if p['area'] == area), key=lambda p: p['time'])
        for p in hist:
            for o in p['detections']:
                o.pop('fixed', None); o.pop('seen_twice', None)
                o['inside_12nm'] = inside_12nm(o['lat'], o['lon'])
        mark_fixed([{'objects': p['detections']} for p in hist])
        for p in hist:
            for o in p['detections']:
                o['kind'] = 'ais' if o.get('ais') else 'fixed' if o.get('fixed') else 'none'
                o['ship_sized'] = o['length_m'] >= SHIP_MIN_M and o['peak_db'] >= SHIP_MIN_PEAK_DB
            for o in p['detections']:
                if o['kind'] == 'none' and (same_ship(o, p['detections']) or (o.get('gfw') or {}).get('on_ais')):
                    o['kind'] = 'ais'
        seen_twice({'passes': hist})
        for p in hist:
            left = [o for o in p['detections'] if o['kind'] == 'none' and o['ship_sized'] and not o['inside_12nm']]
            p['left'] = len(left)
            p['left_seen_twice'] = sum(o.get('seen_twice', False) for o in left)


def left_over(o: dict) -> bool:
    return o['kind'] == 'none' and o['ship_sized'] and not o['inside_12nm']


def confirm(cop: str, o: dict, time_iso: str) -> dict:
    """A 10 m look at a left-over object, both channels (the download of scripts/beside.py): is something there that is
    bright in VH and VV and at most beside.MAX_LENGTH_M long, and how long is it?"""
    import beside
    half = CONFIRM_KM / 2 / 111.32
    half_lon = half / max(math.cos(math.radians(o['lat'])), 0.1)
    bbox = [o['lon'] - half_lon, o['lat'] - half, o['lon'] + half_lon, o['lat'] + half]
    db = beside.download(cop, bbox, time_iso, px=CONFIRM_PX, before_min=3, after_min=3)
    vv, vh = db[..., 0], db[..., 1]
    c, m_px = CONFIRM_PX // 2, CONFIRM_KM * 1000 / CONFIRM_PX
    if np.isnan(vh[c - 50:c + 50, c - 50:c + 50]).mean() > 0.1:
        return {'imaged': False}
    lab, n = label(vh > np.nanmedian(vh) + beside.VH_OVER_SEA_DB)
    best = None
    for i in range(1, n + 1):
        ys, xs = np.where(lab == i)
        off = math.hypot(ys.mean() - c, xs.mean() - c) * m_px
        if len(ys) >= beside.MIN_PX and off <= CONFIRM_NEAR_M and (best is None or off < best[0]):
            best = (off, ys, xs, i)
    stamp = time_iso.replace('-', '').replace(':', '')
    check = {'imaged': True, 'vh': best is not None, 'vv': False, 'length_m': None, 'bbox': [round(v, 5) for v in bbox],
             'image': radar.save_png(10 ** (vh / 10), f"echo-{stamp}-{o['lat']:.4f}_{o['lon']:.4f}.png")}
    if best:
        off, ys, xs, i = best
        vv_sea = np.nanmedian(vv) + beside.VV_OVER_SEA_DB
        bright = vv[ys.min():ys.max() + 1, xs.min():xs.max() + 1] > vv_sea
        by, bx = np.where(bright)
        check.update(vv=bool(np.nanmax(vv[lab == i]) >= vv_sea), off_m=round(off),
                     length_m=int((max(np.ptp(by), np.ptp(bx)) + 1) * m_px) if len(by) else None)
    check['holds'] = check['vh'] and check['vv'] and (check['length_m'] or 0) <= beside.MAX_LENGTH_M
    return check


def confirm_all(cop: str, store: dict, used: list) -> int:
    """confirm() every left-over object not yet looked at, newest first, up to CONFIRM_PER_RUN."""
    todo = [(p, o) for p in store['passes'] for o in p['detections'] if left_over(o) and 'check10' not in o]
    todo = sorted(todo, key=lambda po: po[0]['time'])[-CONFIRM_PER_RUN:]
    for p, o in todo:
        try:
            o['check10'] = confirm(cop, o, p['time'])
            used.append(copernicus.units(CONFIRM_PX, CONFIRM_PX, bands=2))
        except Exception as exc:
            print(f"  10 m look at {o['lat']}, {o['lon']} ({p['time'][:16]}) failed: {exc}")
    return len(todo)


def heard_near(o: dict, t: datetime) -> dict:
    """{MMSI: name} of the ships Global Fishing Watch heard within an hour of t in a box about 9 km to each side of the object."""
    from gfw_hours import report
    w, s, e, n = o['lon'] - .24, o['lat'] - .08, o['lon'] + .24, o['lat'] + .08
    hours = {f'{t + timedelta(hours=h):%Y-%m-%dT%H}' for h in (-1, 0, 1)}
    rows = report([[w, s], [e, s], [e, n], [w, n], [w, s]], f'{t - timedelta(days=1):%Y-%m-%d}', f'{t + timedelta(days=2):%Y-%m-%d}')
    return {str(r.get('mmsi') or r.get('ssvid')): r.get('shipName') for r in rows if r['date'][:13].replace(' ', 'T') in hours}


def second_opinion(store_dir: Path) -> int:
    """Global Fishing Watch looks for ships in the same radar images and has AIS from more satellites than we do. For each
    ship we saw without AIS, once their data is out: did they see it, and was it on AIS after all? Kept as o['gfw']
    {'seen', 'on_ais', 'mmsi', 'name'}; a ship they have AIS for is no longer shown (classify). Measured 2026-12-29 on our
    first 17: they saw all 17, 13 of them without AIS and 4 with."""
    from src import gfw
    tok, now, asked = gfw.token(), datetime.now(timezone.utc), 0
    if not tok:
        print('No GFW_TOKEN: no second opinion.')
        return 0
    for f in sorted((store_dir / 'detections').glob('*.json'))[-2:]:
        store = json.loads(f.read_text())
        changed = False
        for p in store['passes']:
            age = (now - parse(p['time'])).total_seconds() / 86400
            if not GFW_AFTER_DAYS <= age:
                continue
            for o in p['detections']:
                if not (left_over(o) and (o.get('check10') or {}).get('holds')) or 'gfw' in o or asked >= GFW_PER_RUN:
                    continue
                asked += 1
                if p['area'] in COAST_AREAS:
                    try:
                        o['gfw'] = {'heard': heard_near(o, parse(p['time']))}
                        changed = True
                    except Exception as exc:
                        print(f"  {p['time'][:16]} {o['lat']}, {o['lon']}: Global Fishing Watch not read: {exc}")
                    continue
                d = 0.05
                bbox = [o['lon'] - 3 * d, o['lat'] - d, o['lon'] + 3 * d, o['lat'] + d]
                try:
                    near = {}
                    for on in (True, False):
                        rows = [r for r in gfw.radar_detections(tok, bbox, p['time'][:10], on) if r['time'][11:13] in ('', p['time'][11:13])]
                        near[on] = min(((km(o['lat'], o['lon'], r['lat'], r['lon']), r) for r in rows), key=lambda x: x[0], default=(99, None))
                except Exception as exc:
                    print(f"  {p['time'][:16]} {o['lat']}, {o['lon']}: Global Fishing Watch not read: {exc}")
                    continue
                best = min(near, key=lambda k: near[k][0])
                if p['area'] in FAR_AREAS and not (best and near[best][0] <= GFW_KM):
                    try:                                   # did they hear any ship there within an hour of the image?
                        heard = heard_near(o, parse(p['time']))
                    except Exception as exc:
                        print(f"  {p['time'][:16]} {o['lat']}, {o['lon']}: Global Fishing Watch not read: {exc}")
                        continue
                    if heard:
                        o['gfw'] = {'seen': near[best][0] <= GFW_KM, 'on_ais': True, 'heard': sorted(heard)}
                        changed = True
                        continue
                if near[best][0] <= GFW_KM:
                    r = near[best][1]
                    o['gfw'] = {'seen': True, 'on_ais': best, **({'mmsi': r['mmsi'], 'name': r['name']} if best else {})}
                elif age > GFW_GIVE_UP_DAYS:
                    o['gfw'] = {'seen': False, 'on_ais': False}
                else:
                    continue
                changed = True
                print(f"  {p['time'][:16]} {o['lat']}, {o['lon']}: {o['gfw']}")
        if changed:
            classify(store)
            f.write_text(json.dumps(store, indent=1, ensure_ascii=False))
    print(f'{asked} ships not on AIS compared with Global Fishing Watch')
    return 0


def echoes(store_dir: Path, now: datetime, days: int = ECHO_DAYS) -> dict:
    """For the page: the last `days` days of the scan, and every object without AIS that held at 10 m. An object that
    is the other ship of a finding (scripts/ais_checks.py sightings, within 1.5 km and 10 minutes) names it."""
    from ais_checks import sightings
    from pages import is_finding
    since = iso(now - timedelta(days=days))
    passes = sorted((p for f in sorted((store_dir / 'detections').glob('*.json')) for p in json.loads(f.read_text())['passes']
                     if p['time'] >= since and p['area'] not in COAST_AREAS), key=lambda p: p['time'])
    cases = json.loads((store_dir / 'cases.json').read_text())['cases'] if (store_dir / 'cases.json').exists() else []
    seen = [(c['ref'], parse(t), lat, lon) for c in cases if c.get('ref') and is_finding(c) for t, lat, lon, _ in sightings(c)]
    out, looked = [], 0
    for p in passes:
        t = parse(p['time'])
        for o in p['detections']:
            c = o.get('check10') or {}
            looked += left_over(o) and bool(c.get('imaged'))
            if not (left_over(o) and c.get('holds')):
                continue
            if p['area'] in FAR_AREAS and (o.get('gfw') or {}).get('on_ais') is not False:
                continue                                   # waits for the second opinion
            if any(km(o['lat'], o['lon'], e['lat'], e['lon']) < 1 and abs((t - parse(e['time'])).total_seconds()) < 600 for e in out):
                continue                                   # the same ship in two areas' passes
            ref = next((r for r, u, lat, lon in seen if abs((t - u).total_seconds()) < 600 and km(o['lat'], o['lon'], lat, lon) <= 1.5), None)
            n = o.get('near_ais')
            out.append({'time': p['time'], 'area': p['area'], 'lat': o['lat'], 'lon': o['lon'], 'length_m': c.get('length_m'),
                        'image': c['image'], 'bbox': c['bbox'], 'seen_twice': bool(o.get('seen_twice')), 'gfw': bool((o.get('gfw') or {}).get('seen')),
                        'near': {'name': n.get('name'), 'mmsi': n['mmsi'], 'km': n['km']} if n else None, **({'ref': ref} if ref else {})})
    sized = [o for p in passes for o in p['detections'] if o.get('ship_sized') and not o.get('inside_12nm')]
    return {'from': since, 'to': iso(now), 'days': days, 'areas': len(AREAS) - len(COAST_AREAS), 'passes': len(passes),
            'km2': sum(p['km2_outside_12nm'] for p in passes), 'on_ais': sum(o.get('kind') == 'ais' for o in sized),
            'looked': looked, 'echoes': out}


def queue_beside(store: dict, store_dir: Path, times: set) -> int:
    """Ships on AIS with a left-over object close by, in passes added now: <store_dir>/beside_queue.json, for beside.py."""
    path = store_dir / 'beside_queue.json'
    queue = json.loads(path.read_text()) if path.exists() else {}
    for p in store['passes']:
        if p['time'] not in times or p['area'] in FAR_AREAS + COAST_AREAS:
            continue
        for o in p['detections']:
            n = o.get('near_ais')
            if (o['kind'] == 'none' and o['ship_sized'] and not o['inside_12nm'] and n and BESIDE_KM[0] <= n['km'] <= BESIDE_KM[1]
                    and n['gap_min'] <= SURE_FIX_MIN and not any(w in (n.get('name') or '').upper() for w in ('BUOY', 'BOUY'))):
                item = queue.setdefault(n['mmsi'], {'name': n.get('name'), 'first': p['time'], 'last': p['time']})
                item['last'] = max(item['last'], p['time'])
                print(f"  queued {n.get('name') or n['mmsi']}: object without AIS {n['km']} km away at {p['time'][:16]}")
    path.write_text(json.dumps(queue, indent=1, ensure_ascii=False))
    return len(queue)


def job(store_dir: Path) -> int:
    """Scan every new pass over AREAS and add it to <store_dir>/detections/<month>.json."""
    global RES_M
    now = datetime.now(timezone.utc)
    month = f'{now:%Y-%m}'
    units_path = store_dir / 'units.json'
    units = json.loads(units_path.read_text()) if units_path.exists() else {}
    if units.get(month, 0) >= JOB_MONTH_UNITS:
        print(f"Satellite quota for {month} spent ({units[month]:.0f} units): no sea scan.")
        return 0
    path = store_dir / 'detections' / f'{month}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    store = json.loads(path.read_text()) if path.exists() else {'res_m': JOB_RES_M, 'areas': AREAS, 'passes': []}
    store['areas'] = AREAS
    RES_M = JOB_RES_M
    cop, bw = copernicus.get_token(), barentswatch.get_token()
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'cache').mkdir()
    used, new, added = [], 0, set()
    for area, bbox in AREAS.items():
        coast = Coast(bbox)
        done = [parse(p['time']) for p in store['passes'] if p['area'] == area]
        back = JOB_LOOKBACK_H if done or now.day <= 2 else FIRST_LOOKBACK_H       # each month has its own file: not a first time then
        since = max(now - timedelta(hours=back), now.replace(day=1, hour=0, minute=0)) if back > JOB_LOOKBACK_H else now - timedelta(hours=back)
        scenes = [s for s in copernicus.find_scenes(cop, bbox, iso(since), iso(now))
                  if 'VH' in (s['polarizations'] or [])]
        for p in passes(scenes, box(*bbox)):
            if p['cover'] < JOB_MIN_COVER or any(abs((parse(p['time']) - d).total_seconds()) < 300 for d in done):
                continue
            try:
                r = scan_pass(p, bbox, coast, cop, bw, tmp, used)
            except Exception as exc:
                print(f"  {area} {p['time']}: failed: {exc}")
                continue
            def nearest(o):
                s = min(r['ships'], key=lambda s: km(o['lat'], o['lon'], s['lat'], s['lon']), default=None)
                return {'near_ais': {'mmsi': s['mmsi'], 'name': s.get('name'), 'km': round(km(o['lat'], o['lon'], s['lat'], s['lon']), 2),
                                     'gap_min': s['gap_min']}} if s else {}

            store['passes'].append({
                'area': area, 'time': r['time'], 'orbit': r['orbit'], 'direction': r['direction'], 'cover': r['cover'],
                'km2': r['km2'], 'km2_outside_12nm': r['km2_outside_12nm'], 'ais_ships': len(r['ships']),
                'detections': [{k: o[k] for k in ('lat', 'lon', 'length_m', 'peak_db', 'contrast_db', 'inside_12nm')}
                               | ({'ais': o['ais']} if o.get('ais') else nearest(o)) for o in r['objects']]})
            added.add(r['time'])
            new += 1
    classify(store)
    store['passes'].sort(key=lambda p: p['time'])
    looked = confirm_all(cop, store, used)
    path.write_text(json.dumps(store, indent=1, ensure_ascii=False))
    queued = queue_beside(store, store_dir, added)
    units[month] = round(units.get(month, 0) + sum(used), 1)
    units_path.write_text(json.dumps(units, indent=1))
    for p in store['passes'][-new:] if new else []:
        sized = [o for o in p['detections'] if o['ship_sized']]
        print(f"  {p['area']:12s} {p['time'][:16]}  {p['km2']:>6,} km2  objects {len(sized)}: on AIS {sum(o['kind'] == 'ais' for o in sized)}, "
              f"fixed {sum(o['kind'] == 'fixed' for o in sized)}, left over outside 12 nm {p['left']} (seen twice {p['left_seen_twice']})")
    total = sum(p['left'] for p in store['passes'])
    checked = [o['check10'] for p in store['passes'] for o in p['detections'] if left_over(o) and o.get('check10', {}).get('imaged')]
    print(f"  10 m look: {looked} objects now; of {len(checked)} looked at so far, {sum(c['holds'] for c in checked)} hold "
          f"(bright in both channels, at most 400 m)")
    print(f"{new} new passes, {sum(used):.0f} satellite units ({units[month]:.0f} this month); "
          f"{len(store['passes'])} passes stored for {month}, {total} left-over objects, "
          f"{sum(p['left_seen_twice'] for p in store['passes'])} of them seen twice; {queued} ships queued for the close look")
    return 0


def main() -> int:
    if '--job' in sys.argv:
        i = sys.argv.index('--store') if '--store' in sys.argv else None
        return job(Path(sys.argv[i + 1]) if i else BASE / 'data')
    if '--gfw' in sys.argv:
        return second_opinion(BASE / 'data')
    if '--echoes' in sys.argv:
        out = Path(sys.argv[sys.argv.index('--echoes') + 1])
        e = echoes(BASE / 'data', datetime.now(timezone.utc))
        out.write_text(json.dumps(e, ensure_ascii=False, separators=(',', ':')))
        print(f"{len(e['echoes'])} ships not on AIS in {e['passes']} passes ({e['km2']:,} km2 outside 12 nm), last {e['days']} days, in {out}")
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument('--bbox', required=True)
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--passes', type=int, default=5, help='newest passes covering most of the area')
    ap.add_argument('--min-cover', type=float, default=0.8)
    ap.add_argument('--res', type=int, default=40, help='pixel size in metres; 80 costs a quarter')
    ap.add_argument('--name', default='scan', help='file name of the result (OUT/<name>.json)')
    a = ap.parse_args()
    global RES_M
    RES_M = a.res
    bbox = [float(v) for v in a.bbox.split(',')]
    out = Path(a.out)
    (out / 'cache').mkdir(parents=True, exist_ok=True)
    (out / 'chips').mkdir(exist_ok=True)

    cop = copernicus.get_token()
    scenes = [s for s in copernicus.find_scenes(cop, bbox, a.start + 'T00:00:00Z', a.end + 'T23:59:59Z')
              if 'VH' in (s['polarizations'] or [])]
    todo = [p for p in passes(scenes, box(*bbox)) if p['cover'] >= a.min_cover][-a.passes:]
    print(f"{len(todo)} passes: " + ', '.join(f"{p['time'][:16]} ({p['cover']:.0%})" for p in todo))
    coast, used, results = Coast(bbox), [], []
    bw = barentswatch.get_token()
    for p in todo:
        r = scan_pass(p, bbox, coast, cop, bw, out, used)
        results.append(r)
        print(f"  {r['time'][:16]}  {r['km2']:>7,} km2  {len(r['objects'])} objects, {len(r['ships'])} ships on AIS in the image")
    fixed = mark_fixed(results)

    # ship lengths (for the detection rate) from the live AIS snapshot; ships that have left are unknown
    try:
        static = {str(s['mmsi']): s for s in barentswatch.fetch_latest(bw)}
    except Exception as exc:
        print(f"  no ship details: {exc}")
        static = {}

    report = {'bbox': bbox, 'generated': iso(datetime.now(timezone.utc)), 'units_used': round(sum(used), 1),
              'fixed': fixed, 'res_m': RES_M, 'passes': []}
    for r in results:
        left = []
        for o in r['objects']:
            o['kind'] = 'ais' if o.get('ais') else 'fixed' if o.get('fixed') else 'none'
            o['ship_sized'] = o['length_m'] >= SHIP_MIN_M and o['peak_db'] >= SHIP_MIN_PEAK_DB
            if o['kind'] == 'none' and o['ship_sized']:
                near = min(r['ships'], key=lambda s: km(o['lat'], o['lon'], s['lat'], s['lon']), default=None)
                if near:
                    o['nearest_ais'] = {'mmsi': near['mmsi'], 'km': round(km(o['lat'], o['lon'], near['lat'], near['lon']), 1),
                                        'gap_min': near['gap_min'], 'name': near.get('name')}
                o['chip'] = f"{r['time'][:16].replace(':', '').replace('-', '')}_{o['lat']:.4f}_{o['lon']:.4f}.png"
                tile, vh = r['grids'][o['tile']]
                chip(vh, tile, o['lat'], o['lon'], out / 'chips' / o['chip'])
                left.append(o)
        for s in r['ships']:
            d = static.get(s['mmsi']) or {}
            s.update(name=s.get('name') or d.get('name'), length_m=d.get('shipLength'), ship_type=d.get('shipType'))
        known = [s for s in r['ships'] if s['well_inside'] and s['gap_min'] <= SURE_FIX_MIN and s['how'] == 'between two fixes'
                 and coast.clear(s['lat'], s['lon']) and not any(w in (s['name'] or '').upper() for w in ('BUOY', 'BOUY'))]
        sure = [s for s in known if (s['length_m'] or 0) >= SHIP_MIN_M]
        mid = [s for s in known if 30 <= (s['length_m'] or 0) < SHIP_MIN_M]
        sized = [o for o in r['objects'] if o['ship_sized']]
        out12 = [o for o in left if not o['inside_12nm']]
        report['passes'].append({
            'time': r['time'], 'orbit': r['orbit'], 'direction': r['direction'], 'cover': r['cover'], 'km2': r['km2'],
            'objects': len(r['objects']), 'ship_sized': len(sized),
            'on_ais': sum(o['kind'] == 'ais' for o in sized), 'fixed': sum(o['kind'] == 'fixed' for o in sized),
            'left': len(left), 'left_outside_12nm': len(out12), 'km2_outside_12nm': r['km2_outside_12nm'],
            'left_outside_per_10000_km2': round(len(out12) / max(r['km2_outside_12nm'], 1) * 10000, 2),
            'known_ships_30_60m': len(mid), 'known_ships_30_60m_found': sum(1 for s in mid if s.get('radar')),
            'ais_ships_in_image': len(r['ships']),
            'known_ships_60m': len(sure), 'known_ships_found': sum(1 for s in sure if s.get('radar')),
            'missed': [{k: s.get(k) for k in ('mmsi', 'name', 'length_m', 'lat', 'lon', 'gap_min')} for s in sure if not s.get('radar')],
            'detections': [{k: v for k, v in o.items() if k != 'tile'} for o in r['objects']],
            'ships': r['ships'],
        })
        pr = report['passes'][-1]
        print(f"  {pr['time'][:16]}  ship-sized {pr['ship_sized']:>3}: on AIS {pr['on_ais']}, fixed {pr['fixed']}, left over {pr['left']}"
              f" ({pr['left_outside_12nm']} outside 12 nm, {pr['km2_outside_12nm']:,} km2)"
              f"  | known ships found: >= {SHIP_MIN_M} m {pr['known_ships_found']}/{pr['known_ships_60m']},"
              f" 30-{SHIP_MIN_M} m {pr['known_ships_30_60m_found']}/{pr['known_ships_30_60m']}")
    seen_twice(report)
    (out / f'{a.name}.json').write_text(json.dumps(report, indent=1, ensure_ascii=False))
    twice = sum(o.get('seen_twice', False) for p in report['passes'] for o in p['detections'])
    print(f"{report['units_used']} units used this run; {len(fixed)} fixed objects; left-over objects seen in two passes: {twice}; "
          f"results in {out / (a.name + '.json')}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
