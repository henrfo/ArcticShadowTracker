#!/usr/bin/env python3
"""
What the page's replay shows from before the 7 days of tracks in watch.json, from the archive: every watched ship's position
each hour, and every ship radar saw that is not on AIS, up to DAYS days back. The archive's AIS begins 2026-12-16, so the
replay grows by a day each day until it is DAYS long. Norwegian military and police ships are not in the archive.

    python scripts/replay.py site/replay.json
"""

import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).parent))
import scan  # noqa: E402

DAYS = 30
MAX_KN = 30               # a ship with a step faster than this sends corrupt AIS and is left out (2026-12-29: 11 of 132 ships,
                          # nearly all Chinese fishing vessels with 2 to 4 positions each, some 'at' 83N)


def broken(points: list) -> bool:
    for (t0, a, b), (t1, c, d) in zip(points, points[1:]):
        nm = math.hypot(c - a, (d - b) * math.cos(math.radians(a))) * 60
        if nm > 5 and nm / max((t1 - t0) / 60, 1 / 60) > MAX_KN:
            return True
    return False


def main() -> int:
    now = datetime.now(timezone.utc)
    first = (now - timedelta(days=DAYS)).strftime('%Y-%m-%d')
    ships, start = {}, None
    for f in sorted((BASE / 'data' / 'archive').glob('[0-9]*/*.json')):
        day = json.loads(f.read_text())
        if f.stem < first or not day['ships']:
            continue
        start = start or f.stem
        midnight = int(datetime.fromisoformat(f.stem).replace(tzinfo=timezone.utc).timestamp() // 60)
        for mmsi, s in day['ships'].items():
            r = ships.setdefault(mmsi, {'points': []})
            r.update(name=s['name'], country=s.get('flag'), watch=s['watch'])
            r['points'] += [[midnight + int(p[0][:2]) * 60 + int(p[0][3:]), round(p[1], 3), round(p[2], 3)] for p in s['positions']]
    ships = {m: s for m, s in ships.items() if not broken(s['points'])}
    seen = [e for e in scan.echoes(BASE / 'data', now, DAYS)['echoes'] if start and e['time'][:10] >= start]
    out = {'from': f'{start}T00:00:00Z' if start else None, 'ships': ships, 'echoes': seen}
    Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    print(f"replay from {start}: {len(ships)} ships, {sum(len(s['points']) for s in ships.values())} positions, {len(seen)} ships not on AIS")
    return 0


if __name__ == '__main__':
    sys.exit(main())
