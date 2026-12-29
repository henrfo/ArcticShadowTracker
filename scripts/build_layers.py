#!/usr/bin/env python3
"""
Build web/layers.json: the map's reference layers, clipped to Norwegian/Arctic waters
and simplified so the page loads fast. Run again only if the source files change.

Sources: src/cables-osm.json (subsea cables as mapped in OpenStreetMap, ODbL; refreshed with --cables),
src/pipelines.json (pipelines),
src/marine_border/ (Kartverket territorial waters + EEZ, Svalbard zone),
data/reference/norwegian_airports.csv (OurAirports: airports + heliports).
"""

import csv
import json
import sys
from pathlib import Path

import requests

from shapely.geometry import box, mapping, shape

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import infrastructure  # noqa: E402

AREA = box(-10, 54, 45, 82)          # lon/lat window
TOL = 0.003                          # simplification, degrees (~100-300 m)
KEEP_MEDIUM = {'Gas', 'Oil', 'Mixed Hydrocarbons', None}
KEEP_STATUS = {'Active', 'Pre-commissioning'}
OVERPASS = 'https://overpass-api.de/api/interpreter'
CABLES = 'src/cables-osm.json'
TELECOM = {'fibre_optic', 'fiber_optic', 'optical', 'telephone', 'transmission'}
CABLE_TOL = 0.001                    # finer than the other layers: ships are measured against these lines
MIN_CABLE_KM = 15                    # shorter ones are fjord and sound crossings


def fetch_cables():
    """Named telecom cables in service, with the route mapped in OpenStreetMap. A cable without a mapped route is left out:
    the usual cable maps (TeleGeography) draw stylised lines, tens of km from the real cable."""
    query = '[out:json][timeout:170];(' + ''.join(f'way[{k}](54,-10,82,45);' for k in (
        '"communication"', '"seamark:type"="cable_submarine"')) + ');out tags geom;'
    r = requests.post(OVERPASS, data={'data': query}, timeout=180,
                      headers={'User-Agent': 'cable-route-fetch/1.0'})
    r.raise_for_status()
    by_name = {}
    for w in r.json()['elements']:
        t = w['tags']
        under_water = t.get('submarine') == 'yes' or t.get('location') == 'underwater' or t.get('seamark:type') == 'cable_submarine'
        telecom = t.get('communication') in ('line', 'cable') or t.get('seamark:cable_submarine:category') in TELECOM
        in_service = not any(k.startswith(('disused', 'abandoned', 'proposed', 'construction', 'end_date')) for k in t) \
            and t.get('seamark:cable_submarine:condition') != 'ruined' and 'PROPOSED' not in t.get('note', '')
        if t.get('name') and under_water and telecom and in_service and len(w['geometry']) > 1:
            by_name.setdefault(' '.join(t['name'].split()), []).append((w['id'], [[p['lon'], p['lat']] for p in w['geometry']]))
    features = []
    for name, ways in sorted(by_name.items()):
        km = sum(infrastructure._km(a[1], a[0], b[1], b[0]) for _, line in ways for a, b in zip(line, line[1:]))
        if km >= MIN_CABLE_KM:
            # one feature per mapped line, so crossings of two parallel cables are not added together
            features += [{'type': 'Feature', 'properties': {'name': name, 'osm_way': i},
                          'geometry': {'type': 'LineString', 'coordinates': line}} for i, line in ways]
    (BASE / CABLES).write_text(json.dumps({'type': 'FeatureCollection', 'license': '© OpenStreetMap contributors, ODbL 1.0',
                                           'features': features}, separators=(',', ':'), ensure_ascii=False))


def rounded(geom):
    def r(c):
        return [r(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0], 3), round(c[1], 3)]
    g = mapping(geom)
    return {'type': g['type'], 'coordinates': r(g['coordinates'])}


def clip(path, keep=lambda p: True, name=lambda p: p.get('name'), tol=TOL):
    out = []
    for f in json.loads((BASE / path).read_text())['features']:
        p = f.get('properties') or {}
        if not f.get('geometry') or not keep(p):
            continue
        g = shape(f['geometry']).intersection(AREA).simplify(tol)
        if not g.is_empty:
            out.append({'type': 'Feature', 'properties': {'name': name(p)}, 'geometry': rounded(g)})
    return {'type': 'FeatureCollection', 'features': out}


def main():
    if '--cables' in sys.argv:
        fetch_cables()
    airports = [{'name': r['name'], 'type': r['type'], 'lat': round(float(r['latitude_deg']), 4),
                 'lon': round(float(r['longitude_deg']), 4)}
                for r in csv.DictReader((BASE / 'data/reference/norwegian_airports.csv').open(encoding='utf-8'), delimiter=';')
                if r.get('type') in ('large_airport', 'medium_airport', 'small_airport', 'heliport')]
    layers = {
        'cables': clip(CABLES, tol=CABLE_TOL),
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
