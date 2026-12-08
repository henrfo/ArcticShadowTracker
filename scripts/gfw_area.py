#!/usr/bin/env python3
"""
Who broadcast AIS in an area, per Global Fishing Watch (their AIS from land stations and satellites worldwide,
including where Norwegian receivers do not reach, such as Russian ports). For comparing what radar sees in a
port with what AIS says is there.

    python scripts/gfw_area.py --bbox 32.95,68.86,33.62,69.30 --start 2026-11-24 --end 2026-12-05 --out gfw_area.json

Run on GitHub (workflow 'Global Fishing Watch: AIS in an area', started by hand), where GFW_TOKEN is. Presence is
available up to about 96 hours ago.
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from src import gfw  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--bbox', required=True)
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True, help='exclusive, YYYY-MM-DD')
    ap.add_argument('--out', default='gfw_area.json')
    a = ap.parse_args()
    tok = gfw.token()
    if not tok:
        print('No GFW_TOKEN.')
        return 1
    bbox = [float(v) for v in a.bbox.split(',')]
    result = {'bbox': bbox, 'start': a.start, 'end': a.end}
    try:
        result['presence'] = gfw.presence(tok, bbox, a.start, a.end)
    except Exception as exc:
        result['presence_error'] = str(exc)
        print('presence failed:', exc)
    try:
        result['port_visits'] = gfw.port_visits(tok, bbox, a.start, a.end)
    except Exception as exc:
        result['port_visits_error'] = str(exc)
        print('port visits failed:', exc)
    Path(a.out).write_text(json.dumps(result, indent=1))

    rows = result.get('presence') or []
    if rows:
        print('fields:', sorted(rows[0].keys()))
    ships = defaultdict(lambda: {'days': set(), 'hours': 0.0, 'cells': set()})
    for r in rows:
        k = (r.get('mmsi') or r.get('ssvid'), r.get('shipName'), r.get('flag'), r.get('vesselType') or r.get('vessel_type'))
        ships[k]['days'].add(str(r.get('date'))[:10])
        ships[k]['hours'] += float(r.get('hours') or 0)
        if r.get('lat') is not None:
            ships[k]['cells'].add((round(r['lat'], 2), round(r['lon'], 2)))
    print(f"{len(ships)} ships on AIS in the area, {a.start} to {a.end}:")
    for k, v in sorted(ships.items(), key=lambda kv: min(kv[1]['days'])):
        print(f"  {k[0]}  {k[1]!s:28} {k[2]!s:4} {k[3]!s:10} days {min(v['days'])}..{max(v['days'])} ({len(v['days'])})"
              f"  {v['hours']:.0f} h  cells {sorted(v['cells'])[:4]}")
    pv = result.get('port_visits') or []
    print(f"{len(pv)} port visits:")
    for e in pv:
        ves, p = e.get('vessel') or {}, e.get('port_visit') or {}
        anc = p.get('startAnchorage') or {}
        print(f"  {ves.get('ssvid')} {ves.get('name')!s:28} {e.get('start', '')[:16]} -> {e.get('end', '')[:16]}"
              f"  {anc.get('name') or anc.get('topDestination')}  at dock: {anc.get('atDock')}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
