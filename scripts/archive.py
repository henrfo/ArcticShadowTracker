#!/usr/bin/env python3
"""
Write the archive file of each finished day: data/archive/<year>/<date>.json (src/archive.py says what the archive is).

A day is written DELAY_DAYS after it ends, when satellite AIS and radar images for it have arrived, and never changed after
that. Days without a file are made up for as long as BarentsWatch still has their AIS, so a few failed runs lose nothing.
"""

import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from src import archive, barentswatch  # noqa: E402

VERSION = 1               # of the file format; a new one when a field changes meaning (data/archive/README.md)
DELAY_DAYS = 3
AIS_DAYS = 13             # whole days BarentsWatch still has
GIVE_UP_DAYS = 11         # past this a day is written even if some ships could not be fetched; they are named in it
GAP_MIN = 60              # a silence longer than this is kept
NEXT_DAYS = 2             # how long after the day to look for the end of a silence
KEEP_CHECKS_DAYS = 14     # an archived check stays this long in data/checks.json, so a late retry is not filed twice


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def ship_day(track: list, start: datetime) -> dict | None:
    """The first position received in every hour of the day, and every silence that began that day; None if not heard."""
    end = start + timedelta(days=1)
    pts = sorted(((parse(p['msgtime']), p) for p in track if p.get('latitude') is not None), key=lambda x: x[0])
    day = [x for x in pts if start <= x[0] < end]
    if not day:
        return None
    where = lambda p: [round(p['latitude'], 4), round(p['longitude'], 4)]
    hours = {}
    for t, p in day:
        hours.setdefault(t.hour, [t.strftime('%H:%M'), *where(p), p.get('speedOverGround'), p.get('courseOverGround'), p.get('stream')])
    gaps = []
    for i, (t, p) in enumerate(pts):
        if not start <= t < end:
            continue
        after = pts[i + 1] if i + 1 < len(pts) else None
        if after and (after[0] - t).total_seconds() <= GAP_MIN * 60:
            continue
        gaps.append([iso(t), where(p), p.get('stream')] +
                    ([iso(after[0]), where(after[1]), after[1].get('stream'), round((after[0] - t).total_seconds() / 60)]
                     if after else [None, None, None, None]))
    return {'received': len(day), 'positions': list(hours.values()), 'gaps': gaps}


def scan_counts(day: str) -> dict:
    """The sea scan's passes that day, in numbers (each object: data/detections/<month>.json)."""
    store = archive.load(archive.DATA / 'detections' / f'{day[:7]}.json', {'passes': []})
    passes = [p for p in store['passes'] if p['time'][:10] == day]
    sized = [o for p in passes for o in p['detections'] if o.get('ship_sized')]
    out = [o for o in sized if o['kind'] == 'none' and not o['inside_12nm']]
    return {'passes': len(passes), 'km2': sum(p['km2'] for p in passes), 'km2_outside_12nm': sum(p['km2_outside_12nm'] for p in passes),
            'objects_on_ais': sum(o['kind'] == 'ais' for o in sized), 'objects_fixed': sum(o['kind'] == 'fixed' for o in sized),
            'objects_not_on_ais_outside_12nm': len(out),
            'of_them_seen_at_10m': sum(bool((o.get('check10') or {}).get('holds')) for o in out)}


def build(day: str, reg: dict, checks: list, token: str | None, now: datetime) -> dict | None:
    """One day's file, or None to try again on the next run. token None: AIS for the day is already gone."""
    start = parse(day + 'T00:00:00Z')
    ships, failed = {}, []
    if token:
        here = [m for m, r in reg.items() if r['first'] <= day <= r['last']]

        def fetch(m):
            for _ in range(2):
                try:
                    return m, barentswatch.fetch_track(token, m, iso(start), iso(min(start + timedelta(days=1 + NEXT_DAYS), now)))
                except Exception as exc:
                    err = exc
            print(f"  {day} {m}: track not fetched: {err}")
            return m, None

        with ThreadPoolExecutor(8) as pool:
            for m, track in pool.map(fetch, here):
                if track is None:
                    failed.append(m)
                    continue
                d = ship_day(track, start)
                if d:
                    r = reg[m]
                    at = lambda k: next((x[0] for x in reversed(r.get(k, [])) if x[1] <= day <= x[2]), None)
                    listed = lambda r: any(x[0] == 'sanctioned' and x[1] <= day <= x[2] for x in r.get('watch', []))
                    ships[m] = {'name': at('name'), 'imo': at('imo'), 'flag': r['flag'], 'watch': 'sanctioned' if listed(r) else at('watch'), **d}
        if failed and now - start < timedelta(days=GIVE_UP_DAYS):
            return None
    gaps = [g for s in ships.values() for g in s['gaps']]
    ais = {'ships': len(ships), 'by_category': dict(Counter(s['watch'] or 'unknown' for s in ships.values())),
           'ship_hours_heard': sum(len(s['positions']) for s in ships.values()),
           'silences_over_1h': len(gaps), 'silences_over_6h': sum(g[6] is None or g[6] > 360 for g in gaps),
           'not_fetched': failed} if token else None
    return {'v': VERSION, 'day': day, 'written': iso(now),
            'counts': {'ais': ais, 'radar_checks': dict(Counter(c['verdict'] for c in checks)), 'sea_scan': scan_counts(day)},
            'ships': dict(sorted(ships.items())) if token else None,
            'radar_checks': [{k: v for k, v in c.items() if k != 'archived'} for c in checks]}


def main() -> int:
    now = datetime.now(timezone.utc)
    today = now.date()
    days = [f'{today - timedelta(days=n):%Y-%m-%d}' for n in range(AIS_DAYS, DELAY_DAYS - 1, -1)]
    path = lambda d: archive.ARCHIVE / d[:4] / f'{d}.json'
    todo = [d for d in days if not path(d).exists()]
    if not todo:
        return 0
    reg, rows, token = archive.load(archive.SHIPS, {}), archive.load(archive.CHECKS, []), barentswatch.get_token()
    for d in todo:
        mine = [c for c in rows if not c.get('archived') and c['time'][:10] <= d]      # with any that came late for an earlier day
        out = build(d, reg, mine, token, now)
        if out is None:
            print(f"{d}: some tracks missing, trying again next run")
            continue
        path(d).parent.mkdir(parents=True, exist_ok=True)
        path(d).write_text(archive.dump_lines(out, deep=('ships', 'radar_checks')))
        for c in mine:
            c['archived'] = d
        print(f"{d}: {json.dumps(out['counts'])}")
    old = iso(now - timedelta(days=KEEP_CHECKS_DAYS))
    archive.save_checks([c for c in rows if not c.get('archived') or c['time'] >= old])
    return 0


if __name__ == '__main__':
    sys.exit(main())
