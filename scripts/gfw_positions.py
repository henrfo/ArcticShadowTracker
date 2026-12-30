#!/usr/bin/env python3
"""
Ships Global Fishing Watch found in Sentinel-1 images of an area, day by day: those it could match to AIS, with their number and name,
and those it could not. About five days late.

    python scripts/gfw_positions.py --area "31,68.8;45,68.8;45,72;31,72" --start 2026-12-16 --end 2026-12-26 --out gfw_area.json

Run on GitHub (workflow 'Global Fishing Watch: AIS in an area'), where GFW_TOKEN is.
"""

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import gfw  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ('--area', '--start', '--end'):
        ap.add_argument(k, required=True)
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    pts = [[float(v) for v in p.split(',')] for p in a.area.split(';')]
    bbox = [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]
    out, d, t = {}, date.fromisoformat(a.start), time.time()
    while d < date.fromisoformat(a.end):
        day = {}
        for on in (True, False):
            try:
                day['ais' if on else 'none'] = gfw.radar_detections(gfw.token(), bbox, str(d), on)
            except Exception as exc:
                day['error'] = str(exc)[:200]
        out[str(d)] = day
        named = day.get('ais') or []
        print(d, f'{time.time() - t:.0f} s', len(named), 'on AIS', len(day.get('none') or []), 'not', day.get('error', ''),
              sorted({r['time'][11:16] for r in named}), [r['name'] for r in named][:12], flush=True)
        d += timedelta(days=1)
    Path(a.out).write_text(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
