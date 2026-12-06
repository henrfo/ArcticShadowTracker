"""Where Norwegian receivers reliably hear every ship.

BarentsWatch only has Norwegian receivers. Near the edge of their range a ship that
sails away looks exactly like a ship that switched AIS off. The 14-day backtest
proved it: ATLANT 'went silent' 40 km outside Norwegian territorial waters in the
Skagerrak, but Danish stations heard it the whole time.

So silences only count here:
    - inside Norway's territorial waters (12 nm), or within TW_BUFFER_KM of them, or
    - within PLATFORM_KM of an offshore platform (platforms carry AIS receivers).
"""

import json
import math
from functools import lru_cache
from pathlib import Path

from shapely.geometry import Point, shape
from shapely.ops import nearest_points, unary_union

BASE = Path(__file__).resolve().parent.parent
TERRITORIAL = BASE / 'src' / 'marine_border' / 'norway_territorial_waters.json'
LAYERS = BASE / 'web' / 'layers.json'
TW_BUFFER_KM = 15
PLATFORM_KM = 25


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


@lru_cache(maxsize=1)
def _data():
    waters = unary_union([shape(f['geometry']) for f in json.loads(TERRITORIAL.read_text())['features']])
    from src import radar   # land mask, to tell offshore helidecks from heliports on land
    platforms = [(a['lat'], a['lon'], a['name']) for a in json.loads(LAYERS.read_text())['airports']
                 if a['type'] == 'heliport' and radar.on_water(a['lat'], a['lon'])]
    return waters, platforms


EEZ_FILES = [BASE / 'src' / 'marine_border' / 'norway_eez.json', BASE / 'src' / 'marine_border' / 'svalbard_eez.json']


@lru_cache(maxsize=1)
def _eez():
    return unary_union([shape(f['geometry']) for p in EEZ_FILES for f in json.loads(p.read_text())['features']])


def in_norwegian_zones(lat: float, lon: float) -> bool:
    """Inside Norway's EEZ or the Svalbard zone (where Norwegian satellite AIS listens)."""
    return _eez().contains(Point(lon, lat))


def reliable(lat: float, lon: float) -> tuple:
    """(True/False, reason) for whether Norwegian receivers reliably cover this spot."""
    waters, platforms = _data()
    p = Point(lon, lat)
    if waters.contains(p):
        return True, 'inside Norwegian territorial waters'
    q = nearest_points(waters, p)[0]
    d = _km(lat, lon, q.y, q.x)
    if d <= TW_BUFFER_KM:
        return True, f'{d:.0f} km outside Norwegian territorial waters'
    near = min(((_km(lat, lon, pl[0], pl[1]), pl[2]) for pl in platforms), default=(None, None))
    if near[0] is not None and near[0] <= PLATFORM_KM:
        return True, f'{near[0]:.0f} km from platform {near[1]}'
    return False, f'{d:.0f} km outside Norwegian territorial waters, no platform nearby'
