#!/usr/bin/env python3
"""
Which ships were heard inside an area, hour by hour, over years, per Global Fishing Watch's AIS (land stations and
satellites). For counting how often a place is visited, and by whom.

    python scripts/gfw_hours.py --area "10.9,78.3;10.9,78.2;8.0,77.8;7.9,78.3" --start 2017-01-01 --end 2026-12-26 --out gfw_area.json

`area` is a polygon, lon,lat;lon,lat;... Run on GitHub (workflow 'Global Fishing Watch: AIS in an area').
"""

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import gfw  # noqa: E402


def report(area, d0, d1):
    err = None
    for wait in (0, 10, 20, 30, 45, 60, 60, 90, 90, 120):
        time.sleep(wait)
        try:
            r = requests.post(f'{gfw.API}/4wings/report', headers={'Authorization': f'Bearer {gfw.token()}'}, timeout=170,
                              json={'geojson': {'type': 'Polygon', 'coordinates': [area]}},
                              params={'datasets[0]': 'public-global-presence:latest', 'spatial-aggregation': 'true', 'group-by': 'VESSEL_ID',
                                      'temporal-resolution': 'HOURLY', 'format': 'JSON', 'date-range': f'{d0},{d1}'})
        except requests.RequestException as exc:
            err = str(exc)[:200]
            continue
        if r.ok:
            return [x for e in r.json().get('entries') or [] for rows in e.values() for x in rows or []]
        err = f'{r.status_code} {r.text[:200]}'
        if r.status_code not in (429, 500, 502, 503, 504, 524):
            break
    raise RuntimeError(err)


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ('--area', '--start', '--end'):
        ap.add_argument(k, required=True)
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    area = [[float(v) for v in p.split(',')] for p in a.area.split(';')]
    area += [area[0]] if area[0] != area[-1] else []
    ships, hours, errors, d, end = {}, {}, [], date.fromisoformat(a.start), date.fromisoformat(a.end)
    while d < end:
        n = min(d + timedelta(days=90), end)
        try:
            rows = report(area, d, n)
            for r in rows:
                m = str(r.get('mmsi') or r.get('ssvid') or r.get('vesselId'))
                ships[m] = [r.get('shipName'), r.get('flag'), r.get('vesselType'), r.get('geartype')]
                hours.setdefault(m, set()).add(r['date'][:13].replace(' ', 'T'))
            print(d, n, len(rows), 'ship-hours', flush=True)
        except Exception as exc:
            errors.append(f'{d}: {exc}')
            print(errors[-1], flush=True)
        d = n
    Path(a.out).write_text(json.dumps({'area': area, 'start': a.start, 'end': a.end, 'ships': ships, 'hours': {m: sorted(h) for m, h in hours.items()}, 'errors': errors}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
