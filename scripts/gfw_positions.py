#!/usr/bin/env python3
"""
Where ships were, hour by hour, in an area, per Global Fishing Watch's AIS (land stations and satellites, 4 to 5 days late).

    python scripts/gfw_positions.py --area "31,68.8;45,68.8;45,72;31,72" --start 2026-12-24 --end 2026-12-25 --out gfw_area.json

Run on GitHub (workflow 'Global Fishing Watch: AIS in an area'), where GFW_TOKEN is. Tries which form of the request gives a
place for each ship.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import gfw  # noqa: E402


def ask(area, d0, d1, **extra):
    t = time.time()
    for wait in (0, 10, 20, 30, 45):
        time.sleep(wait)
        r = requests.post(f'{gfw.API}/4wings/report', headers={'Authorization': f'Bearer {gfw.token()}'}, timeout=170,
                          json={'geojson': {'type': 'Polygon', 'coordinates': [area]}},
                          params={'datasets[0]': 'public-global-presence:latest', 'format': 'JSON', 'date-range': f'{d0},{d1}', **extra})
        if r.status_code not in (429, 500, 502, 503, 504, 524):
            break
    rows = [x for e in r.json().get('entries') or [] for v in e.values() for x in v or []] if r.ok else []
    print(extra, r.status_code, f'{time.time() - t:.0f} s', len(rows), 'rows', len({x.get('mmsi') for x in rows}), 'ships', '' if r.ok else r.text[:300], flush=True)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ('--area', '--start', '--end'):
        ap.add_argument(k, required=True)
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    area = [[float(v) for v in p.split(',')] for p in a.area.split(';')]
    area += [area[0]] if area[0] != area[-1] else []
    out = {}
    for name, extra in {'high_hour': {'spatial-resolution': 'HIGH', 'temporal-resolution': 'HOURLY', 'group-by': 'VESSEL_ID'},
                        'low_hour': {'spatial-resolution': 'LOW', 'temporal-resolution': 'HOURLY', 'group-by': 'VESSEL_ID'},
                        'high_mmsi': {'spatial-resolution': 'HIGH', 'temporal-resolution': 'HOURLY', 'group-by': 'MMSI'},
                        'high_day': {'spatial-resolution': 'HIGH', 'temporal-resolution': 'DAILY', 'group-by': 'VESSEL_ID', 'spatial-aggregation': 'false'}}.items():
        out[name] = ask(area, a.start, a.end, **extra)
        print('   ', json.dumps(out[name][:2])[:500], flush=True)
    Path(a.out).write_text(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
