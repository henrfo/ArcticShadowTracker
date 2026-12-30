#!/usr/bin/env python3
"""
Roughly where each ship of the Kola list that is inside was last heard, per Global Fishing Watch's AIS. Their positions per ship are
not available for now, but the list of ships heard in an area per hour is: the area is split in four again and again, keeping only the
parts where one of our ships was heard, until a part is about CELL_KM across.

    python scripts/kola_places.py --out gfw_area.json      # needs GFW_TOKEN (GitHub)
"""

import argparse
import json
import math
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from gfw_hours import report  # noqa: E402
from kola_inside import AREAS, OUT as INSIDE, ring  # noqa: E402

CELL_KM, BUDGET_S = 12, 40 * 60
CHECK = {'352005244': '2026-12-20T06', '477015300': '2026-12-21T14', '636026692': '2026-12-21T05', '257900000': '2026-12-25T12'}      # in port at that hour: the place is known
log = {'reports': 0, 'seconds': 0.0, 'skipped': 0}


def size(b):
    return (b[3] - b[1]) * 111.2, (b[2] - b[0]) * 111.2 * math.cos(math.radians((b[1] + b[3]) / 2))


def quarters(b):
    h, w = size(b)
    x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    if w > 2 * h:
        return [[b[0], b[1], x, b[3]], [x, b[1], b[2], b[3]]]
    if h > 2 * w:
        return [[b[0], b[1], b[2], y], [b[0], y, b[2], b[3]]]
    return [[b[0], b[1], x, y], [x, b[1], b[2], y], [b[0], y, x, b[3]], [x, y, b[2], b[3]]]


def heard(box, want, d0, d1):
    """The (ship, hour) pairs of `want` heard in the box."""
    t = time.time()
    rows = report(ring(box), d0, d1)
    log['reports'] += 1
    log['seconds'] += time.time() - t
    return {(str(r.get('mmsi') or r.get('ssvid')), r['date'][:13].replace(' ', 'T')) for r in rows} & want


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    start, hours = time.time(), kola.load(INSIDE, {})['hours']
    want = {k: set() for k in AREAS}
    for v in kola.account(kola.lines())['not_out']:
        mine = [(h, area) for area, hs in hours.get(v['mmsi'], {}).items() for h in hs if h >= v['in']['t'][:13]]
        if mine:
            h, area = max(mine)
            want[area].add((v['mmsi'], h))
    for m, h in CHECK.items():
        for area, hs in hours.get(m, {}).items():
            if h in hs:
                want[area].add((m, h))
    out, failed = [], []
    for area, targets in want.items():
        if not targets:
            continue
        days = sorted(h[:10] for _, h in targets)
        d0, d1 = days[0], str((kola.parse(days[-1] + 'T00:00:00Z') + timedelta(days=1)).date())
        todo = [(AREAS[area], targets)]
        while todo:
            todo.sort(key=lambda x: -len(x[1]))
            box, mine = todo.pop(0)
            if max(size(box)) <= CELL_KM or time.time() - start > BUDGET_S:
                out += [{'mmsi': m, 'hour': h, 'area': area, 'box': [round(x, 4) for x in box], 'km': round(max(size(box)), 1)} for m, h in mine]
                continue
            left, parts = set(mine), quarters(box)
            for i, p in enumerate(parts):
                if not left:
                    log['skipped'] += 1
                    continue
                try:
                    got = heard(p, left, d0, d1)
                except Exception as exc:
                    failed.append(f'{area} {p}: {exc}'[:200])
                    continue
                if got:
                    todo.append((p, got))
                    left -= got
            if left:                                       # heard in the whole, in no part: this is as near as it gets
                out += [{'mmsi': m, 'hour': h, 'area': area, 'box': [round(x, 4) for x in box], 'km': round(max(size(box)), 1), 'stopped': True} for m, h in left]
        print(area, len(targets), 'wanted;', log, f'{time.time() - start:.0f} s', flush=True)
    Path(a.out).write_text(json.dumps({'places': out, 'log': log, 'failed': failed, 'seconds': round(time.time() - start)}))
    print(len(out), 'placed;', log, 'failed', failed[:3])
    return 0


if __name__ == '__main__':
    sys.exit(main())
