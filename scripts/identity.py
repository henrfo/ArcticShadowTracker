#!/usr/bin/env python3
"""
Who is the ship in each finding? Names, flags and registered owners over time, from Global Fishing Watch.

    python scripts/identity.py           # findings without an identity, or checked more than 7 days ago

Stored in each case as 'gfw'. Needs GFW_TOKEN (radar job: secrets.GFW_TOKEN). Does nothing without it.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'scripts'))
from src import cases as case_store, gfw  # noqa: E402
from pages import is_finding  # noqa: E402

REFRESH_DAYS = 7


def main() -> int:
    tok = gfw.token()
    if not tok:
        print("No GFW_TOKEN: skipped.")
        return 0
    now = datetime.now(timezone.utc)
    cases = case_store.load()
    done = 0
    for c in cases:
        if not is_finding(c) or not c.get('mmsi') or c.get('kind') == 'no_ais':
            continue
        old = c.get('gfw') or {}
        if old.get('checked') and now - datetime.fromisoformat(old['checked'].replace('Z', '+00:00')) < timedelta(days=REFRESH_DAYS):
            continue
        try:
            found = gfw.identity(tok, c.get('imo'), c.get('mmsi'))
        except Exception as exc:
            print(f"  {c['name']}: Global Fishing Watch failed: {exc}")
            continue
        c['gfw'] = {**(found or {'names': [], 'owners': []}), 'checked': now.strftime('%Y-%m-%dT%H:%M:%SZ')}
        done += 1
        names = '; '.join(f"{n['name']} ({n['flag']}, {n['from']}-{n['to']}, {n['source']})" for n in c['gfw']['names'])
        owners = '; '.join(f"{o['name']} ({o['flag']}, {o['from']}-{o['to']})" for o in c['gfw']['owners'])
        print(f"  {c.get('ref')} {c['name']}: names: {names or 'none'} | owners: {owners or 'none'}")
    case_store.save(cases)
    print(f"{done} findings looked up in Global Fishing Watch")
    return 0


if __name__ == '__main__':
    sys.exit(main())
