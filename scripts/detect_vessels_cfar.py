#!/usr/bin/env python3
"""
Find ships in Sentinel-1 radar tiles (CFAR on the VH channel).

Why VH: in the cross-polarised channel the sea is dark (about -29 dB) even in
winter gales, while steel ships stay very bright (-10 to +10 dB). In VV, rough
sea is bright (-5 to -10 dB) and buries ships. All settings are in METRES, so
they hold at any pixel size; tiles are collected at 40 m (collect_satellite.py).

Per tile:
    1. Background = mean VH power over ~1 km, floored at -30 dB (calm water often
       reads exactly 0 after noise removal, which would make the background
       meaningless).
    2. Candidate pixels: VH > background + 10 dB.
    3. Connected blobs 30 m - 1 km long (a moving 275 m tanker smears to ~500 m).
    4. Drop blobs within 1 km of no-data (swath edges) and on land (Natural Earth).

Validated 2026-12-06 on 11 boxes (sanctioned tankers in open sea + the Helgeland
coast), against BarentsWatch AIS interpolated to the image time: 25/27 ships
>= 60 m found (the 2 misses had no radar coverage). Matching AIS and deciding
which detections are "dark" happens in correlate_detections.py.

Usage:
    python scripts/detect_vessels_cfar.py                # all tiles in metadata
    python scripts/detect_vessels_cfar.py --tile <name>  # one tile by filename
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import tifffile
from PIL import Image
from scipy.ndimage import binary_dilation, find_objects, label, uniform_filter
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

BASE_DIR = Path(__file__).resolve().parent.parent
SATELLITE_DIR = BASE_DIR / 'data' / 'satellite_imagery'
TILES_DIR = SATELLITE_DIR / 'tiles'
METADATA_PATH = SATELLITE_DIR / 'metadata.json'
DETECTIONS_PATH = SATELLITE_DIR / 'detections.json'
PNG_DIR = SATELLITE_DIR / 'radar_png'   # published to the radar-images branch, not committed
PNG_MAX_PX = 1200
LAND_GEOJSON_PATH = BASE_DIR / 'data' / 'ne_50m_land.geojson'

DETECTOR = 'vh-cfar-v2'          # tiles from older detectors are dropped from history
HISTORY_RETENTION_DAYS = 14

BACKGROUND_M = 1000              # window for the local sea background
BACKGROUND_FLOOR_DB = -30.0
CONTRAST_DB = 10.0               # ship pixel must be this much brighter than the sea
MIN_LENGTH_M = 30
MAX_LENGTH_M = 1000
EDGE_MASK_M = 1000               # ignore detections this close to no-data
COVERAGE_GRID = 40               # coarse data/no-data map saved per tile

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('ship-detector')

_LAND = None


def _on_water(lat: float, lon: float) -> bool:
    global _LAND
    if _LAND is None:
        if not LAND_GEOJSON_PATH.exists():
            logger.warning("Land mask %s not found, skipping land filter", LAND_GEOJSON_PATH)
            return True
        fc = json.loads(LAND_GEOJSON_PATH.read_text())
        _LAND = prep(unary_union([shape(f['geometry']) for f in fc['features']]))
    return not _LAND.contains(Point(lon, lat))


def _db(x: np.ndarray) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(x, 1e-6))


def pixel_size_m(bbox: list, width_px: int) -> float:
    min_lon, min_lat, max_lon, max_lat = bbox
    mid = math.radians((min_lat + max_lat) / 2)
    return (max_lon - min_lon) * 111_320 * math.cos(mid) / width_px


def detect_ships(vh: np.ndarray, bbox: list) -> list:
    """Ships in one VH image (linear power, NaN = no data) covering bbox."""
    h, w = vh.shape
    res = pixel_size_m(bbox, w)
    nodata = np.isnan(vh)
    vh = np.nan_to_num(vh, nan=0.0)

    win = max(int(BACKGROUND_M / res) | 1, 3)
    background = np.maximum(_db(uniform_filter(vh, size=win, mode='reflect')), BACKGROUND_FLOOR_DB)
    db = _db(vh)
    candidates = db > background + CONTRAST_DB
    if nodata.any():
        candidates &= ~binary_dilation(nodata, iterations=max(int(EDGE_MASK_M / res), 1))

    blobs, _ = label(candidates)
    ships = []
    min_lon, min_lat, max_lon, max_lat = bbox
    for i, sl in enumerate(find_objects(blobs), start=1):
        if sl is None:
            continue
        length = max(sl[0].stop - sl[0].start, sl[1].stop - sl[1].start) * res
        if not MIN_LENGTH_M <= length <= MAX_LENGTH_M:
            continue
        peak = np.where(blobs[sl] == i, db[sl], -999)
        r, c = np.unravel_index(peak.argmax(), peak.shape)
        r, c = r + sl[0].start, c + sl[1].start
        lat = max_lat - (r + 0.5) * (max_lat - min_lat) / h
        lon = min_lon + (c + 0.5) * (max_lon - min_lon) / w
        if not _on_water(lat, lon):
            continue
        ships.append({
            'lat': round(lat, 5), 'lon': round(lon, 5),
            'length_m': round(length),
            'peak_db': round(float(db[r, c]), 1),
            'contrast_db': round(float(db[r, c] - background[r, c]), 1),
        })
    logger.info("  %dx%d px @ %.0f m -> %d ships", w, h, res, len(ships))
    return ships


def coverage_grid(vh: np.ndarray, n: int = COVERAGE_GRID) -> list:
    """n x n rows of '1' (image has data) / '0' (no data), north row first.
    Lets the matcher tell 'not seen on radar' from 'no radar coverage there'."""
    h, w = vh.shape
    ok = ~np.isnan(vh)
    return [''.join('1' if ok[r * h // n:(r + 1) * h // n, c * w // n:(c + 1) * w // n].mean() > 0.5 else '0'
                    for c in range(n)) for r in range(n)]


def save_png(vh: np.ndarray, name: str) -> str:
    """Grey radar picture for the page (VH, -35 dB black .. -5 dB white, no-data transparent)."""
    f = max(1, math.ceil(max(vh.shape) / PNG_MAX_PX))
    h, w = (vh.shape[0] // f) * f, (vh.shape[1] // f) * f
    v = vh[:h, :w]
    lin = np.nan_to_num(v).reshape(h // f, f, w // f, f).mean(axis=(1, 3))
    valid = (~np.isnan(v)).reshape(h // f, f, w // f, f).mean(axis=(1, 3)) > 0.5
    grey = (np.clip((_db(lin) + 35) / 30, 0, 1) * 255).astype(np.uint8)
    rgba = np.dstack([grey, grey, grey, np.where(valid, 235, 0).astype(np.uint8)])
    PNG_DIR.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, 'RGBA').save(PNG_DIR / name, optimize=True)
    return name


def png_name(tile: dict) -> str:
    stamp = (tile.get('datetime') or '')[:19].replace('-', '').replace(':', '')
    zone = ''.join(ch if ch.isalnum() else '-' for ch in (tile.get('zone') or 'tile'))
    return f"{stamp}_{zone}.png"


def detect_tile(tile: dict):
    """(ships, coverage grid, png name) for one tile, or None if the file isn't usable."""
    path = TILES_DIR / (tile.get('filename') or '')
    if not tile.get('bbox') or not path.is_file():
        return None
    arr = tifffile.imread(str(path))
    if arr.ndim != 3 or arr.shape[-1] < 2:
        logger.warning("%s has no VH band, skipping", path.name)
        return None
    logger.info("Detecting ships in %s", path.name)
    vh = arr[..., 1].astype(np.float32)
    return detect_ships(vh, tile['bbox']), coverage_grid(vh), save_png(vh, png_name(tile))


def save(records: list) -> None:
    old = json.loads(DETECTIONS_PATH.read_text()) if DETECTIONS_PATH.exists() else {}
    by_id = {t['tile_id']: t for t in old.get('tiles', []) if t.get('detector') == DETECTOR}
    by_id.update({t['tile_id']: t for t in records})
    cutoff = datetime.now(timezone.utc) - timedelta(days=HISTORY_RETENTION_DAYS)
    tiles = sorted((t for t in by_id.values()
                    if datetime.fromisoformat(t['tile_datetime'].replace('Z', '+00:00')) >= cutoff),
                   key=lambda t: t['tile_datetime'], reverse=True)
    DETECTIONS_PATH.write_text(json.dumps({
        'generated_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'detector': DETECTOR,
        'params': {'background_m': BACKGROUND_M, 'background_floor_db': BACKGROUND_FLOOR_DB,
                   'contrast_db': CONTRAST_DB, 'length_m': [MIN_LENGTH_M, MAX_LENGTH_M]},
        'tiles': tiles,
    }, indent=1))
    logger.info("Wrote %s: %d tiles", DETECTIONS_PATH.name, len(tiles))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tile', help='Only this tile filename')
    args = ap.parse_args()

    tiles = json.loads(METADATA_PATH.read_text()).get('tiles', [])
    if args.tile:
        tiles = [t for t in tiles if t.get('filename') == args.tile]

    records = []
    for t in tiles:
        result = detect_tile(t)
        if result is None:      # file not on disk (older run) or unusable
            continue
        ships, coverage, image = result
        records.append({'tile_id': t.get('id'), 'filename': t.get('filename'), 'detector': DETECTOR,
                        'tile_datetime': t.get('datetime'), 'zone': t.get('zone'), 'bbox': t.get('bbox'),
                        'coverage': coverage, 'image': image, 'detections': ships})
    logger.info("%d tiles processed, %d ships", len(records), sum(len(r['detections']) for r in records))
    save(records)
    return 0


if __name__ == '__main__':
    sys.exit(main())
