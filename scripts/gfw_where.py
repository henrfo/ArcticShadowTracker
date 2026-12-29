#!/usr/bin/env python3
"""
Where each drifting ship was at given hours, per Global Fishing Watch's AIS. Their map of hourly positions is not
always available, but the list of ships heard in an area per hour is: the area is split in four again and again
around each ship, until the box is about 10 km.

    python scripts/gfw_where.py --bbox 26,70.6,40,74 --hours 2026-06-24T04,2026-06-25T04 --out gfw_area.json

For every ship drifting 12 h or more in the area at one of the hours: the box it was heard in that hour, or in the
nearest hour within 3 with a position. Run on GitHub (workflow 'Global Fishing Watch: AIS in an area').
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import gfw  # noqa: E402

H = {'Authorization': f'Bearer {gfw.token()}', 'Content-Type': 'application/json'}
CELL_KM, BUDGET_S = 10, 80 * 60
P = lambda s: datetime.fromisoformat(s.replace('Z', '')[:19])
cache = {}


def post(url, **kw):
    err = None
    for wait in (0, 3, 10, 30, 60):
        time.sleep(wait)
        try:
            r = requests.post(gfw.API + url, headers=H, timeout=120, **kw)
        except requests.RequestException as exc:
            err = str(exc)[:200]
            continue
        if r.ok:
            return r.json()
        err = f'{r.status_code} {r.text[:200]}'
        if r.status_code not in (429, 500, 502, 503, 504, 524):
            break
    raise RuntimeError(err)


def heard(box, day):
    """{ship: {hours it was heard in the box}} from the day before to the day after."""
    key = (tuple(round(v, 4) for v in box), day)
    if key not in cache:
        d = datetime.fromisoformat(day)
        j = post('/4wings/report', json={'geojson': gfw._polygon(box)},
                 params={'datasets[0]': 'public-global-presence:latest', 'spatial-aggregation': 'true', 'group-by': 'VESSEL_ID',
                         'temporal-resolution': 'HOURLY', 'format': 'JSON',
                         'date-range': f'{(d - timedelta(days=1)).date()},{(d + timedelta(days=2)).date()}'})
        out = {}
        for e in j.get('entries') or []:
            for rows in e.values():
                for r in rows or []:
                    out.setdefault(str(r.get('mmsi') or r.get('ssvid')), set()).add(r['date'][:13].replace(' ', 'T'))
        cache[key] = out
    return cache[key]


def size(b):
    return (b[3] - b[1]) * 111.2, (b[2] - b[0]) * 111.2 * math.cos(math.radians((b[1] + b[3]) / 2))


def where(ship, box, hour):
    day, t = hour[:10], P(hour + ':00:00')
    hours = heard(box, day).get(ship, set())
    near = sorted((h for h in hours if abs((P(h + ':00:00') - t).total_seconds()) <= 3 * 3600), key=lambda h: abs((P(h + ':00:00') - t).total_seconds()))
    if not near:
        return None
    h = near[0]
    while max(size(box)) > CELL_KM:
        kh, kw = size(box)
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if kw > 2 * kh:
            parts = [[box[0], box[1], x, box[3]], [x, box[1], box[2], box[3]]]
        elif kh > 2 * kw:
            parts = [[box[0], box[1], box[2], y], [box[0], y, box[2], box[3]]]
        else:
            parts = [[box[0], box[1], x, y], [x, box[1], box[2], y], [box[0], y, x, box[3]], [x, y, box[2], box[3]]]
        found = next((p for p in parts if h in heard(p, day).get(ship, ())), None)
        if not found:
            break
        box = found
    return {'heard': h, 'box': [round(v, 4) for v in box], 'hours_near': sorted(hours)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--bbox', required=True)
    ap.add_argument('--hours', required=True, help='YYYY-MM-DDTHH,...')
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    bbox, hours, start = [float(v) for v in a.bbox.split(',')], sorted(a.hours.split(',')), time.time()
    drifts = {}
    for day in sorted({h[:10] for h in hours}):
        d = datetime.fromisoformat(day)
        j = post('/events', params={'limit': 500, 'offset': 0},
                 json={'datasets': ['public-global-loitering-events:latest'], 'geometry': gfw._polygon(bbox),
                       'startDate': day, 'endDate': str((d + timedelta(days=1)).date())})
        drifts.update({e['id']: e for e in j.get('entries', []) if e['vessel'].get('type') not in ('fishing', 'gear', 'insufficient_data') and e['vessel'].get('flag') != 'NOR'
                       and P(e['end']) - P(e['start']) >= timedelta(hours=12)})
    rows, left = [], 0
    for e in sorted(drifts.values(), key=lambda e: -e['loitering']['totalDistanceKm']):
        for h in hours:
            if not P(e['start']) <= P(h + ':30:00') <= P(e['end']):
                continue
            if time.time() - start > BUDGET_S:
                left += 1
                continue
            b, r = e['boundingBox'], e['loitering']['totalDistanceKm'] / 2 + 10
            la = (b[1] + b[3]) / 2
            dy, dx = r / 111.2, r / 111.2 / math.cos(math.radians(la))
            box = [min(b[0], b[2]) - dx, min(b[1], b[3]) - dy, max(b[0], b[2]) + dx, max(b[1], b[3]) + dy]
            row = {'id': e['id'], 'ship': str(e['vessel']['ssvid']), 'hour': h}
            try:
                row['at'] = where(row['ship'], box, h)
            except Exception as exc:
                row['error'] = str(exc)
            rows.append(row)
    Path(a.out).write_text(json.dumps({'rows': rows, 'left': left}))
    print(len(drifts), 'drifts,', len(rows), 'looked up,', sum(bool(r.get('at')) for r in rows), 'placed,',
          sum('error' in r for r in rows), 'failed,', left, 'left,', len(cache), 'reports')
    return 0


if __name__ == '__main__':
    sys.exit(main())
