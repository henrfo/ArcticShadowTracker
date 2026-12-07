#!/usr/bin/env python3
"""
Weekly report: one GitHub issue per week (posted on the first run from Monday on).

Covers the last 7 days: sanctioned / Russian / Chinese ships seen off Norway (with the
names sanctioned ships were listed under), how many were confirmed by satellite at their
AIS position, and every event (went dark, position not confirmed, over a cable or
pipeline, identity) with a link to its case.

    python scripts/digest.py            # post if this week's report isn't posted yet
    python scripts/digest.py --print    # just print it
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.formats import utc  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / 'data'
POSTED = DATA / 'digest.json'
PAGE = 'https://arcticshadowtracker.eu'
REPO = os.getenv('GITHUB_REPOSITORY', 'henrfo/ArcticShadowTracker')
KINDS = {'dark_coastal': 'AIS transmission gap', 'dark_offshore': 'AIS transmission gap (offshore)',
         'position_unconfirmed': 'No ship at the AIS position', 'no_ais': 'Ship not on AIS',
         'over_infrastructure': 'loitering over subsea infrastructure', 'identity': 'identity discrepancy'}


def load(name, default):
    p = DATA / name
    return json.loads(p.read_text()) if p.exists() else default


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def build(now: datetime) -> tuple:
    start = now - timedelta(days=7)
    seen = {m: r for m, r in load('seen.json', {}).items() if parse(r['last']) >= start}
    verified = load('verified.json', {})
    cases = [c for c in load('cases.json', {'cases': []})['cases']
             if c.get('status') != 'cleared' and not c.get('backtest') and parse(c['since']) >= start]
    week = now.isocalendar()
    title = f"Weekly report {week.year}-W{week.week:02d}: watched ships in Norwegian waters ({start:%Y-%m-%d} to {now:%Y-%m-%d})"

    sanc = sorted((r for r in seen.values() if r['watch'] == 'sanctioned'), key=lambda r: r['name'])
    confirmed = []
    for m, r in seen.items():
        checks = [c for c in verified.get(m, {}).get('checks', []) if parse(c['time']) >= start]
        if any(c['verdict'] == 'confirmed' for c in checks):
            confirmed.append(r['name'])
    state = sum(r['watch'] == 'norway_state' for r in seen.values())
    lines = [f"**{len(sanc)} sanctioned ships**, {sum(r['watch'] == 'russia' for r in seen.values())} other Russian "
             f"and {sum(r['watch'] == 'china' for r in seen.values())} Chinese ships were seen off Norway in the last 7 days."
             + (f" {state} Norwegian military and police vessels were on AIS." if state else ''),
             '',
             f"**Confirmed by satellite at their AIS position:** {len(confirmed)} "
             f"({', '.join(sorted(confirmed)) or 'none: no usable satellite image'})", '']
    if cases:
        lines.append(f"**Events ({len(cases)}):**")
        for c in sorted(cases, key=lambda c: c['since']):
            lines.append(f"- {c.get('ref', '')} · {utc(c['since'])} · **{c['name']}** · {KINDS.get(c.get('kind', 'dark_coastal'))}"
                         f" · {PAGE}/#case={c.get('ref') or c['id']}")
    else:
        lines.append("**Events:** none. No watched ship had an AIS transmission gap inside reliable coverage, broadcast a "
                     "position the satellite images contradicted, loitered over subsea infrastructure, or showed an "
                     "identity discrepancy.")
    lines += ['', '**Sanctioned ships seen, and the names they were sanctioned under:**']
    for r in sanc:
        was = f" (listed as {', '.join(r['known_as'][:4])})" if r.get('known_as') else ''
        lines.append(f"- {r['name']}{was}, {r['flag']} flag")
    lines += ['', f"Map: {PAGE}"]
    return title, '\n'.join(lines)


def main() -> int:
    now = datetime.now(timezone.utc)
    title, body = build(now)
    if '--print' in sys.argv:
        print(title, '\n', body, sep='')
        return 0
    week = f"{now.isocalendar().year}-W{now.isocalendar().week:02d}"
    posted = load('digest.json', {'posted': []})
    if week in posted['posted']:                 # once per calendar week, on its first run (normally Monday)
        print(f"Report for {week} already posted.")
        return 0
    out = subprocess.run(['gh', 'issue', 'create', '--repo', REPO, '--title', title, '--body', body],
                         check=True, capture_output=True, text=True)
    posted['posted'].append(week)
    posted.setdefault('reports', []).insert(0, {'week': week, 'title': title, 'url': out.stdout.strip().splitlines()[-1],
                                                 'posted': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'body': body})
    POSTED.write_text(json.dumps(posted, indent=1, ensure_ascii=False))
    print(f"Posted weekly report {week}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
