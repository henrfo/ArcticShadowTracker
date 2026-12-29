"""Nearest subsea cable or pipeline to a position (data: web/layers.json, see scripts/build_layers.py)."""

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from shapely import get_coordinates, get_parts
from shapely.geometry import Point, box, shape
from shapely.strtree import STRtree

LAYERS = Path(__file__).resolve().parent.parent / 'web' / 'layers.json'


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


@lru_cache(maxsize=1)
def _index():
    data = json.loads(LAYERS.read_text())
    geoms, meta = [], []
    for kind, label in (('cables', 'subsea cable'), ('pipelines', 'pipeline')):
        for f in data[kind]['features']:
            geoms.append(shape(f['geometry']))
            meta.append((label, f['properties'].get('name') or 'unnamed'))
    return STRtree(geoms), geoms, meta


@lru_cache(maxsize=None)
def _segments(i: int):
    """Start and end points (lon, lat) of every segment of line i."""
    parts = [get_coordinates(g) for g in get_parts(_index()[1][i])]
    return np.vstack([p[:-1] for p in parts]), np.vstack([p[1:] for p in parts])


def distance_km(i: int, lat: float, lon: float) -> float:
    """Distance to line i, in a plane where a degree of longitude has its true length at this latitude. In plain degrees the
    nearest point is wrong up north: at 78N a degree of longitude is 23 km, a degree of latitude 111."""
    k = np.array([111.32 * math.cos(math.radians(lat)), 111.2])
    a, b = ((x - (lon, lat)) * k for x in _segments(i))
    d = b - a
    t = np.clip(-(a * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
    return float(np.sqrt((((a + t[:, None] * d)) ** 2).sum(1).min()))


def around(lat: float, lon: float, km: float):
    """The lines whose bounding box comes within km of the position."""
    dy = km / 111
    dx = dy / max(math.cos(math.radians(lat)), 0.05)
    return [int(i) for i in _index()[0].query(box(lon - dx, lat - dy, lon + dx, lat + dy))]


def nearest(lat: float, lon: float) -> dict | None:
    """{'kind', 'name', 'km'} of the closest cable/pipeline, or None if the data is missing."""
    if not LAYERS.exists():
        return None
    tree, _, meta = _index()
    d, i = min((distance_km(i, lat, lon), i) for i in around(lat, lon, 150) or [int(tree.nearest(Point(lon, lat)))])
    return {'kind': meta[i][0], 'name': meta[i][1], 'km': round(d, 1)}
