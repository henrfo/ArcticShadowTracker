#!/usr/bin/env python3
"""
One page per ship that radar did not find at its AIS position in some picture, unless it has a finding (scripts/pages.py): the pictures
without it, and the last one before and the first one after with the ship at its AIS position.

    python scripts/ships.py site/        # site/ship/<mmsi>.html, and pages.json (which ships have a page)

No text is written for a single ship. HOLD_SHIPS (environment, MMSIs separated by commas): ships that get no page for now.
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pages import is_finding, page  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / 'data'


def load() -> dict:
    """{mmsi: {time: radar check}}, everything that was checked."""
    checks = {}
    for f in sorted((DATA / 'archive').glob('20*/*.json')):
        for r in json.loads(f.read_text()).get('radar_checks') or []:
            checks.setdefault(r['mmsi'], {})[r['time']] = r
    for r in json.loads((DATA / 'checks.json').read_text()):
        checks.setdefault(r['mmsi'], {})[r['time']] = r
    for f in sorted((DATA / 'kola').glob('20*.json')):       # the Kola log looks for its ships in every picture (scripts/kola.py)
        for v in json.loads(f.read_text())['lines']:
            for r in v.get('looks') or []:
                checks.setdefault(v['mmsi'], {}).setdefault(r['time'], r)
    for m, s in json.loads((DATA / 'verified.json').read_text()).items():
        for r in s['checks']:
            checks.setdefault(m, {})[r['time']] = {**checks.get(m, {}).get(r['time'], {}), **r}
    return checks


def shown(checks: list) -> list:
    """The pictures without the ship, and the nearest one before and after with it."""
    no = [i for i, c in enumerate(checks) if c['verdict'] == 'not_found']
    yes = [i for i, c in enumerate(checks) if c['verdict'] == 'confirmed' and c.get('image')]
    return [checks[i] for i in sorted({*no, *[i for i in yes if i < no[0]][-1:], *[i for i in yes if i > no[-1]][:1]})] if no else []


def main() -> int:
    out = Path(sys.argv[1]) / 'ship'
    out.mkdir(parents=True, exist_ok=True)
    held = set(re.findall(r'\d{9}', os.getenv('HOLD_SHIPS', '')))
    record = json.loads((DATA / 'archive' / 'ships.json').read_text())
    cases = json.loads((DATA / 'cases.json').read_text())['cases']
    has_finding = {str(c.get('mmsi')) for c in cases if is_finding(c) and c.get('ref')}
    read = json.loads((DATA / 'news.json').read_text()) if (DATA / 'news.json').exists() else {}
    made = []
    for m, checks in load().items():
        pics, s = shown([c for _, c in sorted(checks.items())]), record.get(m)
        if not pics or not s or m in held or m in has_finding:
            continue
        last = {k: s[k][-1][0] for k in ('name', 'imo', 'ship_type', 'length_m') if s.get(k)}
        news = sorted(((u, n) for u, n in read.get('articles', {}).items() if m in n['ships']), key=lambda x: x[1]['date'], reverse=True)
        (out / f'{m}.html').write_text(page({'kind': 'position_unconfirmed', 'status': 'seen', 'mmsi': m, 'country': s.get('flag'), 'name': f'MMSI {m}', **last,
                                             'since': pics[0]['time'], 'satellite_checks': pics}, news=news), encoding='utf-8')
        made.append(m)
    (out / 'pages.json').write_text(json.dumps({'built': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'news': read.get('updated'), 'ships': made}))
    print(f'{len(made)} ship pages')
    return 0


if __name__ == '__main__':
    sys.exit(main())
