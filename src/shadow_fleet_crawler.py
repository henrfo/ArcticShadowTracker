#!/usr/bin/env python3
"""
Refresh src/shadow_fleet.json: sanctioned and shadow-fleet vessels, keyed by IMO.

Source: OpenSanctions "maritime" collection (updated daily, ~5 MB CSV), which merges
US OFAC, EU, UK, Swiss, Canadian and Ukrainian (GUR "war & sanctions") vessel lists.
We keep rows whose risk tags include 'sanction' or 'mare.shadow'.
Licence: CC BY-NC 4.0 (free for non-commercial use, attribution required).

Matching is done on IMO number: it never changes, unlike name, flag or MMSI.
"""

import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

URL = "https://data.opensanctions.org/datasets/latest/maritime/maritime.csv"
OUT = Path(__file__).parent / 'shadow_fleet.json'
MIN_EXPECTED = 500  # refuse to overwrite the list with a suspiciously small download


def fetch_vessels() -> dict:
    resp = requests.get(URL, timeout=120)
    resp.raise_for_status()
    vessels = {}
    for row in csv.DictReader(io.StringIO(resp.content.decode('utf-8'))):
        imo = row['imo'].replace('IMO', '').strip()
        risk = row['risk']
        if not imo.isdigit() or not ('sanction' in risk or 'mare.shadow' in risk):
            continue
        # one row per sanctioning body: merge names, flags and sources per IMO
        v = vessels.setdefault(imo, {'name': row['caption'], 'names': [], 'flags': [], 'risk': '', 'sources': '', 'url': row['url']})
        for n in [row['caption']] + [a for a in row.get('aliases', '').split(';') if a]:
            if n and n.upper() not in {x.upper() for x in v['names']}:
                v['names'].append(n)
        for f in [x for x in row.get('flag', '').split(';') if x]:          # flag only, not 'associated countries'
            if f not in v['flags']:
                v['flags'].append(f)
        v['risk'] = ';'.join(sorted(set(filter(None, (v['risk'] + ';' + risk).split(';')))))
        v['sources'] = ';'.join(sorted(set(filter(None, (v['sources'] + ';' + row['datasets']).split(';')))))
    return vessels


def main() -> int:
    vessels = fetch_vessels()
    if len(vessels) < MIN_EXPECTED:
        print(f"Only {len(vessels)} vessels parsed (expected >= {MIN_EXPECTED}); keeping old list.")
        return 1
    OUT.write_text(json.dumps({
        'updated': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'source': URL,
        'licence': 'CC BY-NC 4.0, OpenSanctions (opensanctions.org)',
        'count': len(vessels),
        'vessels_by_imo': vessels,
    }, indent=1, ensure_ascii=False))
    print(f"Saved {len(vessels)} sanctioned/shadow vessels to {OUT.name}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
