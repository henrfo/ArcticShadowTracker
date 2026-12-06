#!/usr/bin/env python3
"""
Data status for the page's bottom bar, written on each satellite run (data/status.json):
the newest satellite image checked, and the latest day the Danish Maritime Authority has
published AIS for (it publishes about 3 days later). AIS time and the sanctions list date
come with watch.json from the AIS job.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / 'scripts'))
from crosscheck_dk import published_days  # noqa: E402

DATA = BASE / 'data'


def main() -> int:
    now = datetime.now(timezone.utc)
    times = []
    verified = DATA / 'verified.json'
    if verified.exists():
        times += [c['time'] for v in json.loads(verified.read_text()).values() for c in v['checks']
                  if c.get('verdict') != 'no_coverage']
    for c in json.loads((DATA / 'cases.json').read_text())['cases']:
        times += [x['time'] for x in c.get('radar', []) + c.get('satellite_checks', []) if x.get('verdict') != 'no_coverage']
    try:
        days = published_days({now.strftime('%Y-%m'), (now.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')})
    except Exception as exc:                  # the bar just leaves Danish AIS out
        print(f"Danish AIS listing failed: {exc}")
        days = set()
    status = {'satellite_run': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
              'satellite_newest_image': max(times, default=None),
              'danish_ais_latest_day': max(days, default=None)}
    (DATA / 'status.json').write_text(json.dumps(status, indent=1))
    print(status)
    return 0


if __name__ == '__main__':
    sys.exit(main())
