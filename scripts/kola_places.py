#!/usr/bin/env python3
"""
Roughly where each ship of the Kola list that is inside was last heard, per Global Fishing Watch's AIS (about four days late). Their
positions per ship are not available for now, but the ships heard in an area per hour are: the area is split in four again and again,
keeping the parts where one of our ships was heard, until a part is about CELL_KM across. A ship that was in port then is put at the port.

    python scripts/kola_places.py        # needs GFW_TOKEN; after kola_inside.py; asks only for ships heard since last time; writes data/kola/places.json
"""

import math
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from gfw_hours import report  # noqa: E402
from kola_inside import AREAS, OUT as INSIDE, ring  # noqa: E402
from src import gfw  # noqa: E402

OUT = kola.STORE / 'places.json'
CELL_KM, BUDGET_S = 12, 5 * 60                             # all of them took under two minutes on 30 December 2026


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


def last_heard(ships: list, inside: dict) -> dict:
    """{MMSI: (the last hour it was heard after it went in, the area)}; a ship not heard since is not in it."""
    out = {}
    for v in ships:
        mine = [(h, a) for a, hs in inside.get('hours', {}).get(v['mmsi'], {}).items() for h in hs if h >= v['in']['t'][:13]]
        if mine:
            out[v['mmsi']] = max(mine)
    return out


def in_port(mmsi: str, hour: str, calls: list) -> dict | None:
    """The port the ship was in at that hour."""
    c = [c for c in calls if c['mmsi'] == mmsi and c['from'][:13] <= hour <= (c['to'] or '9')[:13]]
    return {'hour': hour, 'lat': c[-1]['lat'], 'lon': c[-1]['lon'], 'port': c[-1]['port']} if c else None


def split(box: list, want: set, ask, until: float) -> dict:
    """{(MMSI, hour): the small box it was heard in}; `ask(box, pairs)` gives the pairs heard in a box. What is not down to CELL_KM when the
    time is up, or could not be asked for, is left out and asked for again next time."""
    out, todo = {}, [(box, want)]
    while todo and time.time() < until:
        b, left = todo.pop()
        if max(size(b)) <= CELL_KM:
            out.update({x: b for x in left})
            continue
        for p in parts(b):
            got = ask(p, left) if left else set()
            if got:
                todo.append((p, got))
                left = left - got
    return out


def main() -> int:
    inside, old = kola.load(INSIDE, {}), kola.load(OUT, {})
    ships = kola.account(kola.lines())['not_out']
    heard, out, want = last_heard(ships, inside), {}, {}
    old = {v['mmsi']: old[v['mmsi']] for v in ships if v['mmsi'] in old and old[v['mmsi']]['hour'] >= v['in']['t'][:13]}       # not from an earlier stay
    for m, (h, a) in heard.items():
        place = in_port(m, h, inside.get('calls', [])) or (old[m] if old.get(m, {}).get('hour') == h else None)
        if place:
            out[m] = place
        else:
            want.setdefault(a, set()).add((m, h))
    if want and not gfw.token():
        print('No GFW_TOKEN: where the ships were last heard is not updated.')
        return 0
    until, failed = time.time() + BUDGET_S, []
    for a, pairs in want.items():
        days = sorted(h[:10] for _, h in pairs)
        end = (kola.parse(days[-1] + 'T00:00:00Z') + timedelta(days=1)).strftime('%Y-%m-%d')

        def ask(b, left):
            try:
                rows = report(ring(b), days[0], end)
            except Exception as exc:
                failed.append(f'{a}: {exc}'[:200])
                return set()
            return {(str(r.get('mmsi') or r.get('ssvid')), r['date'][:13].replace(' ', 'T')) for r in rows} & left
        for (m, h), b in split(AREAS[a], pairs, ask, until).items():
            out[m] = {'hour': h, 'lat': round((b[1] + b[3]) / 2, 3), 'lon': round((b[0] + b[2]) / 2, 3), 'km': round(max(size(b)))}
    for m in heard:                                        # not found this time: where it was heard before, with that hour
        if m not in out and m in old:
            out[m] = old[m]
    kola.save(OUT, out)
    print(f'{len(out)} of {len(heard)} ships placed, {sum(map(len, want.values()))} asked for')
    for f in failed[:5]:
        print('  failed:', f)
    return 0


if __name__ == '__main__':
    sys.exit(main())
