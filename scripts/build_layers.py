#!/usr/bin/env python3
"""
Build web/layers.json: the map's reference layers, clipped to Norwegian/Arctic waters
and simplified so the page loads fast. Run again only if the source files change.

Sources: src/cable-geo.json (subsea cables), src/pipelines.json (pipelines),
src/marine_border/ (Kartverket territorial waters + EEZ, Svalbard zone),
data/reference/norwegian_airports.csv (OurAirports: airports + heliports).
"""

import csv
import json
from pathlib import Path

from shapely.geometry import box, mapping, shape

BASE = Path(__file__).resolve().parent.parent
AREA = box(-10, 54, 45, 82)          # lon/lat window
TOL = 0.003                          # simplification, degrees (~100-300 m)
KEEP_MEDIUM = {'Gas', 'Oil', 'Mixed Hydrocarbons', None}
KEEP_STATUS = {'Active', 'Pre-commissioning'}


def rounded(geom):
    def r(c):
        return [r(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0], 3), round(c[1], 3)]
    g = mapping(geom)
    return {'type': g['type'], 'coordinates': r(g['coordinates'])}


def clip(path, keep=lambda p: True, name=lambda p: p.get('name')):
    out = []
    for f in json.loads((BASE / path).read_text())['features']:
        p = f.get('properties') or {}
        if not f.get('geometry') or not keep(p):
            continue
        g = shape(f['geometry']).intersection(AREA).simplify(TOL)
        if not g.is_empty:
            out.append({'type': 'Feature', 'properties': {'name': name(p)}, 'geometry': rounded(g)})
    return {'type': 'FeatureCollection', 'features': out}


def main():
    airports = [{'name': r['name'], 'type': r['type'], 'lat': round(float(r['latitude_deg']), 4),
                 'lon': round(float(r['longitude_deg']), 4)}
                for r in csv.DictReader((BASE / 'data/reference/norwegian_airports.csv').open(encoding='utf-8'), delimiter=';')
                if r.get('type') in ('large_airport', 'medium_airport', 'small_airport', 'heliport')]
    layers = {
        'cables': clip('src/cable-geo.json'),
        'pipelines': clip('src/pipelines.json',
                          keep=lambda p: p.get('medium') in KEEP_MEDIUM and p.get('status') in KEEP_STATUS,
                          name=lambda p: ' · '.join(x for x in (p.get('name'), p.get('medium'), p.get('operator')) if x)),
        'territorial': clip('src/marine_border/norway_territorial_waters.json', name=lambda p: 'Territorial waters (12 nm)'),
        'eez': {'type': 'FeatureCollection', 'features':
                clip('src/marine_border/norway_eez.json', name=lambda p: 'Norway EEZ')['features'] +
                clip('src/marine_border/svalbard_eez.json', name=lambda p: 'Svalbard zone')['features']},
        'airports': airports,
    }
    out = BASE / 'web' / 'layers.json'
    out.write_text(json.dumps(layers, separators=(',', ':'), ensure_ascii=False))
    print({k: len(v['features']) if isinstance(v, dict) else len(v) for k, v in layers.items()},
          f"-> {out.name} {out.stat().st_size // 1024} KB")


if __name__ == '__main__':
    main()
