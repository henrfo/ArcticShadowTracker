#!/usr/bin/env python3
"""
Cross-check cases in southern waters against Danish AIS.

The Danish Maritime Authority publishes everything its AIS receivers heard, one file
per day (~600 MB zip), about 3 days later. If Danish stations heard the ship during
the hours it was silent in Norwegian data, it was transmitting all along and had only
left Norwegian range: the case is cleared. If they didn't hear it either, that
strengthens the case.

Only cases south of SOUTH_OF (Skagerrak, North Sea), where Danish receivers reach.
Cases wait as 'pending' until the day's file is published.

    python scripts/crosscheck_dk.py [--cache DIR]   # --cache: keep/reuse downloaded files
"""

import argparse
import csv
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import cases as case_store  # noqa: E402

DMA = 'http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com'
SOUTH_OF = 60.0            # deg N: Danish receivers can matter south of this
WINDOW_H = 6               # look for Danish reports this long after the silence began


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def published_days(months: set) -> set:
    days = set()
    for m in months:
        xml = requests.get(f'{DMA}/?list-type=2&prefix=aisdk-{m}', timeout=60).text
        days |= {k[6:16] for k in xml.split('<Key>')[1:] if k.startswith('aisdk-') and k[16:20] == '.zip'}
    return days


def danish_reports(day: str, mmsis: set, cache: Path | None) -> dict:
    """{mmsi: [UTC datetimes]} from the Danish file for one day."""
    path = (cache / f'aisdk-{day}.zip') if cache else Path(tempfile.mkstemp(suffix='.zip')[1])
    try:
        if not path.exists() or path.stat().st_size == 0:
            with requests.get(f'{DMA}/aisdk-{day}.zip', stream=True, timeout=600) as r:
                r.raise_for_status()
                with open(path, 'wb') as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
        mmsis = {m for m in mmsis if m.isdigit()}          # goes into a shell command: digits only
        pattern = ',(' + '|'.join(sorted(mmsis)) + '),'
        out = subprocess.run(f"unzip -p '{path}' | grep -E '{pattern}'", shell=True,
                             capture_output=True, text=True).stdout
    finally:
        if not cache:
            path.unlink(missing_ok=True)
    found = {}
    for row in csv.reader(out.splitlines()):
        if len(row) > 2 and row[2] in mmsis:
            t = datetime.strptime(row[0], '%d/%m/%Y %H:%M:%S').replace(tzinfo=timezone.utc)
            found.setdefault(row[2], []).append(t)
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', type=Path, help='directory to keep downloaded Danish files')
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    cases = case_store.load()
    todo = [c for c in cases if c['status'] in ('dark', 'back', 'lost') and c['last']['lat'] < SOUTH_OF
            and (c.get('verification') or {}).get('danish_ais') in (None, 'pending')]
    if not todo:
        print("No cases to cross-check against Danish AIS.")
        return 0

    windows = {c['id']: (parse(c['since']), min(case_store.silence_end(c, now), parse(c['since']) + timedelta(hours=WINDOW_H)))
               for c in todo}
    need = {c['id']: {(windows[c['id']][0] + timedelta(days=k)).strftime('%Y-%m-%d')
                      for k in range((windows[c['id']][1].date() - windows[c['id']][0].date()).days + 1)} for c in todo}
    published = published_days({d[:7] for days in need.values() for d in days})

    ready = [c for c in todo if need[c['id']] <= published]
    for c in todo:
        if c not in ready:
            c['verification'] = {'danish_ais': 'pending', 'note': 'Not yet checked against Danish AIS (published '
                                 'about 3 days later). Near the border a ship can leave Norwegian range while still transmitting.'}
    reports = {}
    for day in sorted({d for c in ready for d in need[c['id']]}):
        mmsis = {c['mmsi'] for c in ready if day in need[c['id']]}
        print(f"Danish AIS {day}: looking for {len(mmsis)} ships")
        for m, ts in danish_reports(day, mmsis, args.cache).items():
            reports.setdefault(m, []).extend(ts)

    for c in ready:
        a, b = windows[c['id']]
        heard = sorted(t for t in reports.get(c['mmsi'], []) if a < t <= b)
        if heard:
            c['status'] = 'cleared'
            c['verification'] = {'danish_ais': 'heard', 'reports': len(heard)}
            c['cleared'] = {'by': 'Danish Maritime Authority AIS',
                            'note': f"Danish stations received {len(heard)} AIS reports from {c['name']} between "
                                    f"{heard[0]:%d %b %H:%M} and {heard[-1]:%H:%M} UTC, while it was silent in "
                                    f"Norwegian data. It was transmitting and had only left Norwegian range."}
        else:
            c['verification'] = {'danish_ais': 'not_heard',
                                 'note': f"Danish stations did not hear it either in the {WINDOW_H} h after it went quiet."}
        print(f"  {c['name']}: {c['verification']['danish_ais']}" + (f" ({len(heard)} reports)" if heard else ''))
    case_store.save(cases)
    return 0


if __name__ == '__main__':
    sys.exit(main())
