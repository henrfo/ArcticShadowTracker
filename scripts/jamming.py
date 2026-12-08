#!/usr/bin/env python3
"""
GPS interference near Norway, seen from aircraft: gpsjam.org's daily counts of aircraft reporting good and poor GPS
navigation accuracy, per H3 hexagon (resolution 4, about 20 km across), from several ADS-B networks.

Aircraft show where GPS is being disturbed; ships in the same place get wrong positions too, so the layer is
context for AIS anomalies near the coast (Finnmark and the Kola border are disturbed most days). It says nothing
where no aircraft fly, such as the open Barents Sea. For a ship's position finding, the radio check in
scripts/ais_checks.py answers the jamming question instead.

    python scripts/jamming.py        # radar job: writes data/jamming.json when gpsjam has a new day

data/jamming.json: the last DAYS days that gpsjam does not flag as suspect, summed per hexagon, region only, the
hexagons where POOR_SHARE or more of at least MIN_AIRCRAFT aircraft reported poor GPS:
{'updated', 'days', 'hexes': [{'ring': [[lat, lon], ...], 'good', 'bad'}]}. Credit: gpsjam.org.
"""

import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import h3
import requests

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / 'data' / 'jamming.json'
DATA = 'https://gpsjam.org/data'
LAT, LON = (57.0, 82.0), (-5.0, 45.0)      # the map: Norway, Svalbard, the Barents Sea and the Kola peninsula
DAYS = 7
MIN_AIRCRAFT = 3
POOR_SHARE = 0.1           # drawn: hexagons where at least this share of aircraft reported poor GPS
HEADERS = {'User-Agent': 'arcticshadowtracker.eu (open data project)'}


def get(url: str) -> str:
    r = requests.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.text


def main() -> int:
    manifest = list(csv.DictReader(io.StringIO(get(f'{DATA}/manifest.csv'))))
    days = [m['date'] for m in manifest if m.get('suspect') != 'true'][-DAYS:]
    old = json.loads(OUT.read_text()) if OUT.exists() else {}
    if old.get('days') == days:
        print(f"GPS interference: no new day (latest {days[-1]})")
        return 0
    total = {}
    for d in days:
        for row in csv.DictReader(io.StringIO(get(f'{DATA}/{d}-h3_4.csv'))):
            lat, lon = h3.cell_to_latlng(row['hex'])
            if not (LAT[0] <= lat <= LAT[1] and LON[0] <= lon <= LON[1]):
                continue
            g, b = total.get(row['hex'], (0, 0))
            total[row['hex']] = (g + int(row['count_good_aircraft']), b + int(row['count_bad_aircraft']))
    hexes = [{'ring': [[round(a, 3), round(o, 3)] for a, o in h3.cell_to_boundary(hx)], 'good': g, 'bad': b}
             for hx, (g, b) in sorted(total.items()) if g + b >= MIN_AIRCRAFT and b / (g + b) >= POOR_SHARE]
    OUT.write_text(json.dumps({'updated': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'days': days,
                               'source': 'gpsjam.org', 'hexes': hexes}, separators=(',', ':')))
    print(f"GPS interference {days[0]} to {days[-1]}: {len(hexes)} hexagons where {POOR_SHARE:.0%} or more of "
          f"{MIN_AIRCRAFT}+ aircraft reported poor GPS")
    return 0


if __name__ == '__main__':
    sys.exit(main())
