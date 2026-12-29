#!/usr/bin/env python3
"""
What is normal here, per Global Fishing Watch: every ship their Sentinel-1 detections found in the sea-scan areas
(scripts/scan.py AREAS), on AIS or not, per day since 2017, and hours of AIS presence per flag and month. Theirs goes back
nine years; ours began in December 2026. Terms: non-commercial use, credit Global Fishing Watch (CC BY-NC 4.0).

    python scripts/gfw_normal.py --from 2017 --to 2026 --out gfw_normal

Writes OUT/<year>.json: {'sar': {'on_ais': rows, 'not_on_ais': rows}, 'presence': rows}, rows as [date, lat, lon, value, flag].
Run on GitHub (workflow 'Global Fishing Watch: what is normal', started by hand), where GFW_TOKEN is. The API makes one
report at a time.
"""

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(Path(__file__).parent))
from scan import AREAS  # noqa: E402
from src import gfw  # noqa: E402

REGION = {'type': 'MultiPolygon', 'coordinates': [gfw._polygon(b)['coordinates'] for b in AREAS.values()]}


def rows_of(body: dict) -> list:
    out = []
    for e in body.get('entries') or []:
        for rows in e.values():
            out += rows or []
    return out


def report(tok: str, params: dict) -> list:
    head = {'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'}
    err = None
    for wait in (0, 15, 30, 60):
        time.sleep(wait)
        r = requests.post(f'{gfw.API}/4wings/report', timeout=170, headers=head, params={'format': 'JSON', **params},
                          json={'geojson': REGION})
        if r.ok:
            return rows_of(r.json())
        err = f'{r.status_code} {r.text[:300]}'
        if r.status_code not in (429, 500, 502, 503, 504, 524):
            break
        if r.status_code == 524:                       # it took too long to send: ask for the finished one
            time.sleep(45)
            last = requests.get(f'{gfw.API}/4wings/last-report', timeout=170, headers=head)
            if last.ok and last.json().get('entries'):
                return rows_of(last.json())
    raise RuntimeError(err)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='first', type=int, default=2017)
    ap.add_argument('--to', dest='last', type=int, default=date.today().year)
    ap.add_argument('--out', default='gfw_normal')
    a = ap.parse_args()
    tok = gfw.token()
    if not tok:
        print('No GFW_TOKEN.')
        return 1
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    for year in range(a.last, a.first - 1, -1):
        end = min(date(year + 1, 1, 1), date.today() - timedelta(days=5))
        span = f'{year}-01-01,{end}'
        got = {'range': span, 'sar': {}}
        for name, flag in (('on_ais', 'true'), ('not_on_ais', 'false')):
            try:
                rows = report(tok, {'datasets[0]': 'public-global-sar-presence:latest', 'date-range': span, 'spatial-resolution': 'HIGH',
                                    'temporal-resolution': 'DAILY', 'filters[0]': f"matched='{flag}'"})
                got['sar'][name] = [[r['date'], r['lat'], r['lon'], r['detections']] for r in rows]
            except Exception as exc:
                failed += 1
                print(f'{year} {name}: {exc}')
        try:
            rows = report(tok, {'datasets[0]': 'public-global-presence:latest', 'date-range': span, 'spatial-resolution': 'LOW',
                                'temporal-resolution': 'MONTHLY', 'group-by': 'FLAG'})
            got['presence'] = [[r['date'], r['lat'], r['lon'], round(r['hours'], 2), r.get('flag')] for r in rows]
        except Exception as exc:
            failed += 1
            print(f'{year} presence: {exc}')
        (out / f'{year}.json').write_text(json.dumps(got, separators=(',', ':')))
        print(year, {k: (len(v), sum(r[3] for r in v)) for k, v in got['sar'].items()}, 'presence rows', len(got.get('presence', [])), flush=True)
    return 1 if failed > 3 * (a.last - a.first + 1) / 2 else 0


if __name__ == '__main__':
    sys.exit(main())
