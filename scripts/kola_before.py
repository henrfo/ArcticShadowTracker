#!/usr/bin/env python3
"""
The Kola list before it began: every passage from 1 January 2024 to kola.START, by the same rule (kola.passages, kola.counted), from the open
archive of the Norwegian Coastal Administration (Kystdatahuset, no login). Run by hand, once; the days it has are not fetched again.

    python scripts/kola_before.py outputs/kola-3y/ais        # the folder for the days (about 430 MB); writes data/kola/before.json

The archive has almost only what land stations hear, so passages are missing, and on 31 December 2026 it had nothing from November 2026.
"""

import gzip
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from src import kystdatahuset  # noqa: E402

FIRST = datetime(2024, 1, 1, tzinfo=timezone.utc)
OUT = kola.STORE / 'before.json'


def fetch(folder: Path, day: datetime) -> None:
    """One day of positions in the box: {MMSI: [[time, lat, lon, speed], ...]}. No file for a day the archive does not have."""
    f = folder / f'{day:%Y-%m-%d}.json.gz'
    if f.exists():
        return
    ships = {}
    for h in range(0, 24, 6):
        a = day + timedelta(hours=h)
        for wait in (5, 10, 20, None):
            try:
                r = requests.post(f'{kystdatahuset.API}/ais/positions/within-bbox-time', timeout=90, json={
                    'bbox': f'28,{kola.SOUTH},37,{kola.NORTH}', 'start': f'{a:%Y%m%d%H%M}', 'end': f'{a + timedelta(hours=6):%Y%m%d%H%M}', 'minSpeed': -1}).json()
                if 'no position data' in str(r.get('msg')):
                    return
                assert r['success'], r.get('msg')
                break
            except Exception:
                if wait is None:
                    raise
                time.sleep(wait)
        for x in r['data']:
            ships.setdefault(str(x[0]), []).append([x[1], x[3], x[2], x[5]])
    f.write_bytes(gzip.compress(json.dumps(ships).encode(), 6))


def main() -> int:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    end = kola.START + timedelta(days=14)                                # two weeks more: a ship can be over the line long before it is heard there
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: fetch(folder, FIRST + timedelta(days=i)), range((end - FIRST).days)))
    files, tracks = [f for f in sorted(folder.glob('20*.json.gz')) if f.name < f'{end:%Y-%m-%d}'], {}
    for f in files:
        for m, points in json.loads(gzip.decompress(f.read_bytes())).items():
            if len(m) == 9 and m[0] in '234567':
                last = ''
                for t, lat, lon, *_ in points:                           # one position every ten minutes is enough for the line
                    if t[:15] != last:
                        tracks.setdefault(m, []).append((kola.minutes(t + 'Z'), lat, lon))
                        last = t[:15]
    found = {m: p for m, fixes in tracks.items() if (p := kola.passages(m, sorted(fixes)))}
    said = kystdatahuset.static(list(found), datetime(2016, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc))
    keep, start = [], kola.iso(kola.START)
    for m, passages in found.items():
        s = said.get(m) or []
        for v in passages:
            day = kola.began(v)[:10]
            now = ([x for x in s if x['from'] <= day] or s[:1] or [{}])[-1]                 # what it said about itself that day
            if not kola.counted(m, now.get('name'), now.get('type') or 0, now.get('length_m'), now.get('imo'), s):
                continue
            v = {k: v[k] and v[k]['t'] < start and {x: v[k][x] for x in ('t', 'silent_h') if x in v[k]} or None for k in ('in', 'out')}
            if v['in'] or v['out']:
                keep.append({'mmsi': m, 'name': now.get('name'), 'imo': now.get('imo'), 'length_m': now.get('length_m'), **v})
    keep.sort(key=lambda v: (kola.began(v), v['mmsi']))
    OUT.write_text('{"lines":[\n' + ',\n'.join(json.dumps(v, ensure_ascii=False, separators=(',', ':')) for v in keep) + '\n]}\n')
    print(len(files), 'days,', len(keep), 'lines,', sum(bool(v[k]) for v in keep for k in ('in', 'out')), 'passages')
    return 0


if __name__ == '__main__':
    sys.exit(main())
