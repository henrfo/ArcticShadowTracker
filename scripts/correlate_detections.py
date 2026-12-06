#!/usr/bin/env python3
"""
Match radar ship detections with AIS, and find ships on radar that have no AIS.

For each radar tile (detections.json from detect_vessels_cfar.py):
    1. Ask BarentsWatch which ships were in the tile area around the image time,
       and interpolate each ship's position to the exact second of the image.
    2. A detection within MATCH_KM of a ship is that ship ("seen on radar").
       Moving ships appear shifted along the satellite track in radar images,
       up to roughly 1 km, hence the margin.
    3. A detection with no AIS ship nearby that is tanker-sized and bright is a
       "dark candidate": something big is there, but it isn't broadcasting.
       Small unmatched blobs are ignored: near the coast they are mostly rocks
       and small boats that aren't required to carry AIS.

Caveat: BarentsWatch only hears Norwegian receivers. Near the edge of its
coverage (e.g. Skagerrak) a ship may broadcast AIS that we simply don't receive.

Writes detections back to detections.json (tiles marked 'correlated') and a small
summary for the page to data/satellite_imagery/radar.json.
"""

import json
import logging
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
from src import barentswatch
from src.watchlist import load_shadow_fleet, watch_label

SATELLITE_DIR = BASE_DIR / 'data' / 'satellite_imagery'
DETECTIONS_PATH = SATELLITE_DIR / 'detections.json'
RADAR_PATH = SATELLITE_DIR / 'radar.json'

MATCH_KM = 1.5
AIS_WINDOW_MIN = 20            # look for AIS fixes this close to the image time
DARK_MIN_LENGTH_M = 100        # tanker-sized
DARK_MIN_PEAK_DB = -10         # steel-ship bright in VH; rocks and sea are dimmer
PAGE_DAYS = 7                  # how much radar history the page shows
# Radar pictures live on an orphan branch (no history), refreshed by satellite_monitor.yml
IMAGE_BASE = 'https://raw.githubusercontent.com/henrfo/ArcticShadowTracker/radar-images'

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('correlate')


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def position_at(track: list, t: datetime):
    """Interpolated (lat, lon, point) at time t, or None if no fix is close enough."""
    pts = sorted(track, key=lambda p: p['msgtime'])
    before = [p for p in pts if parse_time(p['msgtime']) <= t]
    after = [p for p in pts if parse_time(p['msgtime']) >= t]
    if before and after:
        a, b = before[-1], after[0]
        span = (parse_time(b['msgtime']) - parse_time(a['msgtime'])).total_seconds()
        if span > 2 * AIS_WINDOW_MIN * 60:
            return None
        f = (t - parse_time(a['msgtime'])).total_seconds() / span if span else 0
        return (a['latitude'] + f * (b['latitude'] - a['latitude']),
                a['longitude'] + f * (b['longitude'] - a['longitude']), a)
    p = (before or after)[-1 if before else 0]
    if abs((parse_time(p['msgtime']) - t).total_seconds()) > AIS_WINDOW_MIN * 60:
        return None
    return p['latitude'], p['longitude'], p


def ais_ships_at(token: str, bbox: list, t: datetime, static: dict, sanctioned: dict) -> list:
    """Every ship BarentsWatch heard in bbox, positioned at time t."""
    x0, y0, x1, y1 = bbox
    w = timedelta(minutes=AIS_WINDOW_MIN)
    mmsis = barentswatch.fetch_mmsi_in_area(token, [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]],
                                            iso(t - w), iso(t + w))

    def one(mmsi):
        try:
            pos = position_at(barentswatch.fetch_track(token, mmsi, iso(t - w), iso(t + w)), t)
        except Exception as exc:  # one bad track shouldn't sink the tile
            logger.warning("  track %s failed: %s", mmsi, exc)
            return None
        if not pos or not (x0 <= pos[1] <= x1 and y0 <= pos[0] <= y1):
            return None
        lat, lon, p = pos
        s = static.get(str(mmsi), {})
        return {'mmsi': str(mmsi), 'name': p.get('name') or s.get('name') or 'Unknown',
                'lat': lat, 'lon': lon, 'length_m': s.get('shipLength'),
                'watch': watch_label(str(mmsi), s.get('imoNumber'), p.get('shipType'), sanctioned)}

    with ThreadPoolExecutor(8) as pool:
        return [s for s in pool.map(one, mmsis) if s]


def has_coverage(tile: dict, lat: float, lon: float) -> bool:
    """Did the radar image actually contain data at this spot?"""
    grid = tile.get('coverage')
    if not grid:
        return True
    x0, y0, x1, y1 = tile['bbox']
    n = len(grid)
    r = min(int((y1 - lat) / (y1 - y0) * n), n - 1)
    c = min(int((lon - x0) / (x1 - x0) * n), n - 1)
    return grid[r][c] == '1'


def correlate_tile(tile: dict, token: str, static: dict, sanctioned: dict) -> None:
    t = parse_time(tile['tile_datetime'])
    ships = [s for s in ais_ships_at(token, tile['bbox'], t, static, sanctioned)
             if has_coverage(tile, s['lat'], s['lon'])]
    seen = set()
    for d in tile['detections']:
        near = min(((distance_km(d['lat'], d['lon'], s['lat'], s['lon']), s) for s in ships),
                   key=lambda x: x[0], default=(None, None))
        if near[0] is not None and near[0] <= MATCH_KM:
            s = near[1]
            d['ais'] = {'mmsi': s['mmsi'], 'name': s['name'], 'watch': s['watch'], 'km': round(near[0], 2)}
            seen.add(s['mmsi'])
        else:
            d['ais'] = None
    tile['ais_ship_count'] = len(ships)
    tile['watched_in_image'] = [{'mmsi': s['mmsi'], 'name': s['name'], 'watch': s['watch'],
                                 'length_m': s['length_m'], 'seen': s['mmsi'] in seen,
                                 'lat': round(s['lat'], 5), 'lon': round(s['lon'], 5)}  # AIS at image time
                                for s in ships if s['watch']]
    tile['dark'] = [d for d in tile['detections'] if d['ais'] is None
                    and d['length_m'] >= DARK_MIN_LENGTH_M and d['peak_db'] >= DARK_MIN_PEAK_DB]
    tile['correlated'] = True
    logger.info("  %s: %d AIS ships, %d detections, %d matched, %d dark candidates",
                tile['tile_datetime'], len(ships), len(tile['detections']),
                sum(1 for d in tile['detections'] if d['ais']), len(tile['dark']))


def main() -> int:
    if not DETECTIONS_PATH.exists():
        logger.error("%s not found; run detect_vessels_cfar.py first", DETECTIONS_PATH)
        return 1
    data = json.loads(DETECTIONS_PATH.read_text())
    todo = [t for t in data.get('tiles', []) if not t.get('correlated')]
    if todo:
        token = barentswatch.get_token()
        static = {str(v['mmsi']): v for v in barentswatch.fetch_latest(token)}  # IMO + length
        sanctioned = load_shadow_fleet()
        for tile in todo:
            correlate_tile(tile, token, static, sanctioned)
        DETECTIONS_PATH.write_text(json.dumps(data, indent=1))

    cutoff = datetime.now(timezone.utc) - timedelta(days=PAGE_DAYS)
    passes = [{
        'time': t['tile_datetime'], 'bbox': t['bbox'], 'zone': t.get('zone'),
        'image': f"{IMAGE_BASE}/{t['image']}" if t.get('image') else None,
        'ais_ships': t.get('ais_ship_count', 0),
        'detections': len(t['detections']),
        'matched': sum(1 for d in t['detections'] if d.get('ais')),
        'watched': t.get('watched_in_image', []),
        'dark': [{k: d[k] for k in ('lat', 'lon', 'length_m', 'peak_db')} for d in t.get('dark', [])],
    } for t in data.get('tiles', []) if t.get('correlated') and parse_time(t['tile_datetime']) >= cutoff
        and any('1' in row for row in t.get('coverage', ['1']))]
    RADAR_PATH.write_text(json.dumps({'updated': iso(datetime.now(timezone.utc)), 'passes': passes},
                                     separators=(',', ':')))
    logger.info("Wrote %s: %d radar passes, %d dark candidates", RADAR_PATH.name, len(passes),
                sum(len(p['dark']) for p in passes))
    return 0


if __name__ == '__main__':
    sys.exit(main())
