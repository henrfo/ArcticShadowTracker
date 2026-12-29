"""Find ships in Sentinel-1 radar images (CFAR on the VH channel).

Why VH: in the cross-polarised channel the sea is dark (about -29 dB) even in
winter gales, while steel ships stay very bright (-10 to +10 dB). In VV, rough
sea is bright (-5 to -10 dB) and buries ships. All settings are in METRES, so
they hold at any pixel size; images are fetched at 40 m (src/copernicus.py).

    1. Background = mean VH power over ~1 km, floored at -30 dB (calm water often
       reads exactly 0 after noise removal, which would make the background
       meaningless).
    2. Candidate pixels: VH > background + 10 dB.
    3. Connected blobs 30 m - 1 km long (a moving 275 m tanker smears to ~500 m).
    4. Drop blobs within 1 km of no-data (swath edges) and on land (Natural Earth).

Validated 2026-12-06 on 11 images (sanctioned tankers in open sea + the Helgeland
coast) against BarentsWatch AIS interpolated to the image time: 25/27 ships
>= 60 m found; the 2 misses had no radar coverage.
"""

import json
import logging
import math
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import binary_dilation, find_objects, label, uniform_filter
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

BASE_DIR = Path(__file__).resolve().parent.parent
LAND_GEOJSON_PATH = BASE_DIR / 'data' / 'ne_50m_land.geojson'
PNG_DIR = BASE_DIR / 'data' / 'radar_png'   # published to the radar-images branch, not committed
PNG_MAX_PX = 900

BACKGROUND_M = 1000              # window for the local sea background
BACKGROUND_FLOOR_DB = -30.0
CONTRAST_DB = 10.0               # ship pixel must be this much brighter than the sea
MIN_LENGTH_M = 30
MAX_LENGTH_M = 1000
EDGE_MASK_M = 1000               # ignore detections this close to no-data

SHIP_M = 60                      # ship_at: a bright spot at least this long is a ship ...
EDGE_CONTRAST_DB = 15.0          # ... and near the image's edge, where noise is stronger, at least this bright

logger = logging.getLogger('radar')
_LAND = None


def on_water(lat: float, lon: float) -> bool:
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
        if not on_water(lat, lon):
            continue
        ships.append({
            'lat': round(lat, 5), 'lon': round(lon, 5),
            'length_m': round(length),
            'peak_db': round(float(db[r, c]), 1),
            'contrast_db': round(float(db[r, c] - background[r, c]), 1),
        })
    logger.info("  %dx%d px @ %.0f m -> %d ships", w, h, res, len(ships))
    return ships


def ship_at(vh: np.ndarray, bbox: list, lat: float, lon: float, reach_km: float) -> dict:
    """Is there a ship within reach_km of (lat, lon)? {'verdict', 'km', 'length_m'}. Four answers, so that an image that
    cannot tell is never read as 'no ship' (measured 2026-12-29 on 51 images: scripts/verify_watched.py):

        confirmed     a bright spot of a ship's size; within EDGE_MASK_M of the image's edge it must stand out more
        unclear       something bright, but too small or too weak to call a ship
        no_coverage   nothing bright, but the image does not cover the whole circle
        not_found     the whole circle is in the image and nothing in it stands out from the sea
    """
    h, w = vh.shape
    res = pixel_size_m(bbox, w)
    nodata = np.isnan(vh)
    power = np.nan_to_num(vh, nan=0.0)
    win = max(int(BACKGROUND_M / res) | 1, 3)
    share = np.maximum(uniform_filter((~nodata).astype(float), size=win, mode='reflect'), 1 / win ** 2)
    background = np.maximum(_db(uniform_filter(power, size=win, mode='reflect') / share), BACKGROUND_FLOOR_DB)
    contrast = _db(power) - background
    y, x = np.mgrid[:h, :w]
    row, col = (bbox[3] - lat) / (bbox[3] - bbox[1]) * h - 0.5, (lon - bbox[0]) / (bbox[2] - bbox[0]) * w - 0.5
    dist = np.hypot(y - row, x - col) * res
    circle = dist <= reach_km * 1000
    blobs, _ = label((contrast > CONTRAST_DB) & ~nodata, np.ones((3, 3)))
    edge = binary_dilation(nodata, iterations=max(int(EDGE_MASK_M / res), 1)) if nodata.any() else nodata
    best = None
    for i in np.unique(blobs[circle]):
        if not i:
            continue
        ys, xs = np.nonzero(blobs == i)
        length = (max(np.ptp(ys), np.ptp(xs)) + 1) * res
        need = EDGE_CONTRAST_DB if edge[ys, xs].any() else CONTRAST_DB
        ship = SHIP_M <= length <= MAX_LENGTH_M and len(ys) >= 2 and contrast[ys, xs].max() >= need
        found = {'verdict': 'confirmed' if ship else 'unclear', 'km': round(float(dist[ys, xs].min()) / 1000, 2),
                 'length_m': round(length)}
        if best is None or (found['verdict'] != 'confirmed', found['km']) < (best['verdict'] != 'confirmed', best['km']):
            best = found
    if best:
        return best
    return {'verdict': 'no_coverage' if (nodata & circle).any() or not circle.any() else 'not_found'}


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
