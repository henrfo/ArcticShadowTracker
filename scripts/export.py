#!/usr/bin/env python3
"""
Downloadable data for the site: ships in the area now and all cases, as CSV and GeoJSON.

    python scripts/export.py site/      # writes ships.csv, ships.geojson, cases.csv, cases.geojson, cases.json

AIS-derived fields are NLOD (BarentsWatch); sanctions fields are CC BY-NC 4.0 (OpenSanctions).
"""

import csv
import json
import sys
from pathlib import Path

from pages import is_finding  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src.cases import waiting  # noqa: E402
from src.watchlist import lists  # noqa: E402
PAGE = 'https://arcticshadowtracker.eu'
LICENCE = ('AIS-derived fields: NLOD (BarentsWatch, Norwegian Coastal Administration). Sanctions fields: '
           'CC BY-NC 4.0 (OpenSanctions), non-commercial use only. Method: ' + PAGE + '/methodology.html')
CATEGORY = {'sanctioned': 'listed', 'shadow_flag_tanker': 'tanker'}          # the names used outside the code


def blank(v):
    return '' if v is None else v


def write(out: Path, name: str, rows: list, generated: str) -> None:
    with open(out / f'{name}.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ['none'])
        w.writeheader()
        w.writerows(rows)
    (out / f'{name}.geojson').write_text(json.dumps({
        'type': 'FeatureCollection', 'generated': generated, 'licence': LICENCE,
        'features': [{'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [r['lon'], r['lat']]},
                      'properties': r} for r in rows]}, ensure_ascii=False))


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else BASE / 'site')
    watch = json.loads((BASE / 'data' / 'watch.json').read_text())
    cases = [c for c in json.loads((BASE / 'data' / 'cases.json').read_text())['cases'] if not waiting(c)]
    (out / 'cases.json').write_text(json.dumps({'cases': cases}, indent=1, ensure_ascii=False), encoding='utf-8')

    ships = [{'mmsi': s['mmsi'], 'imo': blank(s.get('imo')), 'name': s['name'], 'category': CATEGORY.get(s['watch'], s['watch']),
              'flag': s['country'], 'ship_type': blank(s.get('ship_type')), 'length_m': blank(s.get('length_m')),
              'destination': blank(s.get('destination')), 'lat': s['last']['lat'], 'lon': s['last']['lon'],
              'speed_kn': blank(s['last'].get('speed')), 'course': blank(s['last'].get('course')),
              'last_heard_utc': s['last']['time'], 'lists': lists(s.get('sanction_sources')),
              'listed_as': '; '.join((s.get('identity') or {}).get('known_as', [])),
              'sanctions_record': blank(s.get('sanction_url')), 'link': f"{PAGE}/#ship={s['mmsi']}"}
             for s in watch['ships'] if not (s.get('positions') or {}).get('unreliable')]
    write(out, 'ships', ships, watch['updated'])

    rows = [{'ref': c.get('ref', ''), 'kind': c.get('kind') or 'dark_coastal', 'status': c['status'], 'name': c['name'],
             'mmsi': blank(c.get('mmsi')), 'imo': blank(c.get('imo')), 'category': CATEGORY.get(c['watch'], c['watch']), 'flag': blank(c.get('country')),
             'since_utc': c['since'], 'end_utc': c.get('end') or (c.get('back') or {}).get('time') or (c.get('ended') or {}).get('time') or '',
             'lat': c['last']['lat'], 'lon': c['last']['lon'], 'backtest': bool(c.get('backtest')),
             'rules_version': blank((c.get('rules') or {}).get('version')), 'code_commit': blank((c.get('rules') or {}).get('commit')),
             'link': f"{PAGE}/finding/{c['ref']}.html" if is_finding(c) and c.get('ref') else f"{PAGE}/#case={c.get('ref') or c['id']}"}
            for c in sorted(cases, key=lambda c: c.get('ref', ''))]
    write(out, 'cases', rows, watch['updated'])
    print(f"Exported {len(ships)} ships and {len(rows)} cases to {out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
