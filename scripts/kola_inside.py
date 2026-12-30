#!/usr/bin/env python3
"""
Where the ships in the Kola list were heard after they went in, per Global Fishing Watch's AIS (land stations and satellites, about
four days late): which stretch of water, from when to when, and calls at quays with the times. Only ships already in the list.

    python scripts/kola_inside.py        # needs GFW_TOKEN; once a day; writes data/kola/inside.json

A stretch says that the ship was heard there in those hours. Between them it was not heard, which is common on this coast and says
nothing about the ship.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from gfw_hours import report  # noqa: E402
from src import gfw  # noqa: E402

OUT = kola.STORE / 'inside.json'
EVERY = timedelta(hours=20)
AGAIN = timedelta(days=9)                                  # asked again this far back: hours are added for some days after
AREAS = {                                                  # [west, south, east, north]; they do not overlap
    'coast': [31.0, 69.32, 41.5, 73.5],
    'fjord': [32.7, 68.8, 33.75, 69.32],
    'white_sea': [31.0, 63.5, 44.5, 68.3],
    'pechora': [44.5, 67.5, 60.0, 72.0],
    'east': [60.0, 66.0, 85.0, 78.0],
}
QUAYS = ('fjord', 'white_sea')                             # port calls are asked for here


def ring(b: list) -> list:
    w, s, e, n = b
    return [[w, s], [e, s], [e, n], [w, n], [w, s]]


def stretches(hours: dict) -> list:
    """{area: [hour, ...]} -> [[area, first hour, last hour], ...] in order; a new one starts when the area changes."""
    out = []
    for h, a in sorted((h, a) for a, hs in hours.items() for h in hs):
        if out and out[-1][0] == a:
            out[-1][2] = h
        else:
            out.append([a, h, h])
    return out


def call(e: dict) -> dict:
    v = e.get('port_visit') or {}
    p = v.get('intermediateAnchorage') or v.get('startAnchorage') or {}
    return {'port': p.get('name'), 'lat': round(p.get('lat') or e['position']['lat'], 4), 'lon': round(p.get('lon') or e['position']['lon'], 4),
            'from': e['start'][:16], 'to': (e.get('end') or '')[:16] or None}


def run() -> int:
    now, old = datetime.now(timezone.utc), kola.load(OUT, {})
    if old.get('updated') and now - kola.parse(old['updated']) < EVERY:
        return 0
    if not gfw.token():
        print('No GFW_TOKEN: where the ships were heard inside is not updated.')
        return 0
    ours = {v['mmsi'] for v in kola.lines()}
    start = max(kola.START, kola.parse(old['to'] + ':00:00Z') - AGAIN) if old.get('to') else kola.START
    d0, d1 = f'{start:%Y-%m-%d}', f'{now + timedelta(days=1):%Y-%m-%d}'
    hours, calls, to, failed = old.get('hours', {}), {c['id']: c for c in old.get('calls', [])}, old.get('to', ''), []
    for a, b in AREAS.items():
        try:
            rows = report(ring(b), d0, d1)
        except Exception as exc:
            failed.append(f'{a}: {exc}')
            continue
        for r in rows:
            h, m = r['date'][:13].replace(' ', 'T'), str(r.get('mmsi') or r.get('ssvid'))
            to = max(to, h)
            if m in ours:
                hs = hours.setdefault(m, {}).setdefault(a, [])
                if h not in hs:
                    hs.append(h)
    for a in QUAYS:
        try:
            for e in gfw.port_visits(gfw.token(), AREAS[a], d0, d1):
                m = str((e.get('vessel') or {}).get('ssvid'))
                if m in ours:
                    calls[e['id']] = {'id': e['id'], 'mmsi': m, **call(e)}
        except Exception as exc:
            failed.append(f'port calls, {a}: {exc}')
    for x in hours.values():
        for a in x:
            x[a] = sorted(x[a])
    kola.save(OUT, {'updated': kola.iso(now) if not failed else old.get('updated'), 'to': to, 'hours': hours,
                    'calls': sorted(calls.values(), key=lambda c: c['from'])})
    print(f'{len(hours)} of {len(ours)} ships in the list heard inside, {len(calls)} port calls, data to {to}')
    for f in failed:
        print('  failed:', f)
    return 1 if len(failed) == len(AREAS) + len(QUAYS) else 0


if __name__ == '__main__':
    sys.exit(run())
