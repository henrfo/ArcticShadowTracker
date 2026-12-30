#!/usr/bin/env python3
"""
The tracks of the Kola list's ships past the border, where Norwegian AIS stops, per Global Fishing Watch's AIS (about four days late).
Their positions per ship are not available for now, but the ships heard in an area per hour are: the area is split in four again and
again, keeping the parts where one of our ships was heard, until a part is about CELL_KM across. A ship heard in more than one part in
the same hour is put in the middle of them. A ship in port in that hour is put at the port.

    python scripts/kola_tracks.py        # needs GFW_TOKEN; after kola_inside.py; asks only for hours it does not have; writes data/kola/tracks.json
"""

import math
import os
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from gfw_hours import report  # noqa: E402
from kola_inside import AREAS, OUT as INSIDE, ring  # noqa: E402
from src import gfw  # noqa: E402

OUT = kola.STORE / 'tracks.json'                           # {MMSI: [[hour, lat, lon], ...]}
CELL_KM = 12
BUDGET_S = 60 * float(os.environ.get('TRACKS_MINUTES', 8))      # what is not done then is done the next time


def size(b: list) -> tuple:
    return (b[3] - b[1]) * 111.2, (b[2] - b[0]) * 111.2 * math.cos(math.radians((b[1] + b[3]) / 2))


def parts(b: list) -> list:
    """The box in four, or in two when it is long."""
    h, w = size(b)
    x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    if w > 2 * h:
        return [[b[0], b[1], x, b[3]], [x, b[1], b[2], b[3]]]
    if h > 2 * w:
        return [[b[0], b[1], b[2], y], [b[0], y, b[2], b[3]]]
    return [[b[0], b[1], x, y], [x, b[1], b[2], y], [b[0], y, x, b[3]], [x, y, b[2], b[3]]]


def in_port(mmsi: str, hour: str, calls: list) -> tuple | None:
    """Where the port is that the ship was in at that hour."""
    c = [c for c in calls if c['mmsi'] == mmsi and c['from'][:13] <= hour <= (c['to'] or '')[:13]]
    return (c[-1]['lat'], c[-1]['lon']) if c else None


def split(box: list, want: set, ask, until: float) -> dict:
    """{(MMSI, hour): (lat, lon)}. `ask(box, pairs)` gives the pairs heard in a box, or None when there was no answer. A pair is only in
    the result when every part it was heard in has been followed to the end."""
    found, open_, todo = {}, set(), [(box, want)]
    while todo:
        b, mine = todo.pop()
        if max(size(b)) <= CELL_KM:
            for x in mine:
                found.setdefault(x, []).append(((b[1] + b[3]) / 2, (b[0] + b[2]) / 2))
            continue
        if time.time() > until:
            open_ |= mine
            continue
        for p in parts(b):
            got = ask(p, mine)
            if got is None:
                open_ |= mine
            elif got:
                todo.append((p, got))
    return {x: (sum(a for a, _ in at) / len(at), sum(o for _, o in at) / len(at)) for x, at in found.items() if x not in open_}


def main() -> int:
    inside, old = kola.load(INSIDE, {}), kola.load(OUT, {})
    have = {(m, h): (la, lo) for m, t in old.items() for h, la, lo in t}
    want, n = {}, 0
    for m, x in inside.get('hours', {}).items():
        for a, hs in x.items():
            for h in hs:
                if (m, h) in have:
                    continue
                port = in_port(m, h, inside.get('calls', []))
                if port:
                    have[m, h] = port
                else:
                    want.setdefault(a, set()).add((m, h))
                    n += 1
    if want and not gfw.token():
        print('No GFW_TOKEN: the tracks past the border are not updated.')
        return 0
    until, asked, failed = time.time() + BUDGET_S, [0], []
    for a, pairs in want.items():
        days = sorted(h[:10] for _, h in pairs)
        end = (kola.parse(days[-1] + 'T00:00:00Z') + timedelta(days=1)).strftime('%Y-%m-%d')

        def ask(b, mine):
            asked[0] += 1
            try:
                rows = report(ring(b), days[0], end)
            except Exception as exc:
                failed.append(f'{a}: {exc}'[:200])
                return None
            return {(str(r.get('mmsi') or r.get('ssvid')), r['date'][:13].replace(' ', 'T')) for r in rows} & mine
        got = split(AREAS[a], pairs, ask, until)
        have.update({x: (round(la, 3), round(lo, 3)) for x, (la, lo) in got.items()})
        print(f'{a}: {len(got)} of {len(pairs)} hours placed, {asked[0]} reports, {time.time() - until + BUDGET_S:.0f} s', flush=True)
    out = {}
    for (m, h), (la, lo) in sorted(have.items()):
        out.setdefault(m, []).append([h, la, lo])
    kola.save(OUT, out)
    print(f'{len(out)} ships, {len(have)} hourly positions past the border, {n} asked for')
    for f in failed[:5]:
        print('  failed:', f)
    return 0


if __name__ == '__main__':
    sys.exit(main())
