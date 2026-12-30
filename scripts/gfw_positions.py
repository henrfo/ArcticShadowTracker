#!/usr/bin/env python3
"""
Which ships were heard in each part of an area, hour by hour, per Global Fishing Watch's AIS (land stations and satellites, about
five days late).

    python scripts/gfw_positions.py --area "" --start 2026-12-16 --end 2026-12-27 --out gfw_area.json

Run on GitHub (workflow 'Global Fishing Watch: AIS in an area'), where GFW_TOKEN is.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gfw_hours import report  # noqa: E402

box = lambda w, s, e, n: [[w, s], [e, s], [e, n], [w, n], [w, s]]
PARTS = {'fjord': box(32.7, 68.8, 33.75, 69.32), 'coast': box(31, 69.32, 41.5, 73.5), 'white_sea': box(31, 63.5, 44.5, 68.3), 'pechora': box(44.5, 67.5, 60, 72), 'east': box(60, 66, 85, 78),
         'north': box(41.5, 72, 60, 80), 'west': box(5, 68, 31, 80)}


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ('--area', '--start', '--end'):
        ap.add_argument(k, required=True)
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    out, names, t = {}, {}, time.time()
    for part, ring in PARTS.items():
        try:
            rows = report(ring, a.start, a.end)
        except Exception as exc:
            print(part, 'failed', exc, flush=True)
            continue
        for r in rows:
            m = str(r.get('mmsi') or r.get('ssvid'))
            names[m] = [r.get('shipName'), r.get('flag'), r.get('vesselType')]
            out.setdefault(m, {}).setdefault(part, set()).add(r['date'][:13].replace(' ', 'T'))
        print(part, len(rows), 'ship-hours', f'{time.time() - t:.0f} s', max((r['date'] for r in rows), default=None), flush=True)
    Path(a.out).write_text(json.dumps({'names': names, 'hours': {m: {p: sorted(h) for p, h in x.items()} for m, x in out.items()}}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
