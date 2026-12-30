#!/usr/bin/env python3
"""Test: which ships Global Fishing Watch heard near each object the scan of the Russian coast found (one report per object)."""
import json, sys, time
from datetime import datetime, timezone
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import scan
d, out, t0, now = json.load(open('data/coast_test/2026-12.json')), [], time.time(), datetime.now(timezone.utc)
for p in d['passes']:
    if (now - scan.parse(p['time'])).total_seconds() / 86400 < 3.3:
        continue
    for o in p['detections']:
        if (o.get('check10') or {}).get('holds') and not o.get('ais'):
            try:
                who = scan.heard_near(o, scan.parse(p['time']))
            except Exception as exc:
                who = f'failed: {exc}'[:120]
            out.append({'time': p['time'], 'lat': o['lat'], 'lon': o['lon'], 'length_m': o['check10'].get('length_m'), 'heard': who})
n = sum(1 for x in out if isinstance(x['heard'], list)); print(len(out), 'objects,', n, 'answered,', sum(1 for x in out if x['heard'] == []), f'with nobody heard near, {time.time() - t0:.0f} s')
Path('gfw_area.json').write_text(json.dumps(out))
