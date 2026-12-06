"""Nearest subsea cable or pipeline to a position (data: web/layers.json, see scripts/build_layers.py)."""

import json
import math
from functools import lru_cache
from pathlib import Path

from shapely.geometry import Point, shape
from shapely.ops import nearest_points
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


def nearest(lat: float, lon: float) -> dict | None:
    """{'kind', 'name', 'km'} of the closest cable/pipeline, or None if the data is missing."""
    if not LAYERS.exists():
        return None
    tree, geoms, meta = _index()
    p = Point(lon, lat)
    # candidates by planar distance, then pick the truly nearest in km (degrees of longitude shrink up north)
    candidates = tree.query(p.buffer(1.5))
    if not len(candidates):
        candidates = [tree.nearest(p)]
    best = None
    for i in candidates:
        q = nearest_points(geoms[i], p)[0]
        d = _km(lat, lon, q.y, q.x)
        if best is None or d < best['km']:
            best = {'kind': meta[i][0], 'name': meta[i][1], 'km': round(d, 1)}
    return best
