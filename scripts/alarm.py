#!/usr/bin/env python3
"""
Tell the owner when a part of the site has stopped updating, and when it works again: one GitHub issue (you get GitHub's email).

    python scripts/alarm.py              # .github/workflows/alarm.yml, every hour
    python scripts/alarm.py --dry-run    # print instead of posting
    python scripts/alarm.py --test       # open the issue although nothing is wrong; the next run closes it

It looks only at the live site: is it up, and how old is each part? So it notices any cause: a failing job, a lost login,
a job that is never started. The issue opens once, gets a comment when other parts stop, and is closed when all work.
Needs the `gh` CLI with GH_TOKEN (issues: write).
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

import requests

SITE = 'https://arcticshadowtracker.eu'
REPO = os.getenv('GITHUB_REPOSITORY', 'henrfo/ArcticShadowTracker')
RUNS = f'https://github.com/{REPO}/actions'
LABEL = 'stopped'
DRY = '--dry-run' in sys.argv
# part: (file, field, hours without an update before it counts as stopped)
PARTS = {
    'AIS': ('watch.json', 'updated', 3),                                # every 15 min
    'Sanctions list': ('watch.json', 'sources.sanctions_list', 16 * 24),  # every week
    'Radar job': ('status.json', 'satellite_run', 10),                  # every 3 h
    'Radar images': ('status.json', 'satellite_newest_image', 72),      # several a day
    'Ship pages': ('ship/pages.json', 'built', 3),                      # every 15 min
    'Kola log': ('kola/marks.json', 'updated', 14),                     # every 6 h
    'News links': ('ship/pages.json', 'news', 24),                      # every 3 h
}


def fetch(path: str) -> dict | None:
    """A file of the live site; None when it cannot be had in three tries over a minute."""
    for wait in (0, 20, 40):
        time.sleep(wait)
        try:
            r = requests.get(f'{SITE}/{path}', timeout=30)
            r.raise_for_status()
            return r.json() if path.endswith('.json') else {}
        except (requests.RequestException, ValueError) as exc:
            print(f'{path}: {exc}')
    return None


def stopped() -> dict:
    """{part: what is wrong}"""
    if fetch('') is None:
        return {'Site': f'{SITE} does not answer.'}
    now, out = datetime.now(timezone.utc), {}
    files = {f: fetch(f) for f in {f for f, _, _ in PARTS.values()}}
    for part, (file, field, hours) in PARTS.items():
        last = files[file] or {}
        for k in field.split('.'):
            last = (last or {}).get(k)
        if not last:
            out[part] = f'{file} has no time for it.' if files[file] is not None else f'{file} cannot be read.'
            continue
        age = (now - datetime.fromisoformat(last.replace('Z', '+00:00'))).total_seconds() / 3600
        print(f'{part}: {last}, {age:.1f} h old (limit {hours} h)')
        if age > hours:
            out[part] = f'last updated {last[:16].replace("T", " ")} UTC, {age:.0f} hours ago.'
    return out


def gh(*args) -> str:
    if DRY and args[1] != 'list':
        print('gh', *args)
        return ''
    return subprocess.run(['gh', *args, '--repo', REPO], check=True, capture_output=True, text=True).stdout.strip()


def main() -> int:
    bad = {'Test': 'nothing is wrong, this only shows that the email arrives.'} if '--test' in sys.argv else stopped()
    title = f"Not updating: {', '.join(bad)}"
    text = '\n'.join(f'- **{p}**: {why}' for p, why in bad.items()) + f'\n\nJobs: {RUNS}'
    found = json.loads(gh('issue', 'list', '--label', LABEL, '--state', 'open', '--json', 'number,title') or '[]')
    if bad and not found:
        gh('label', 'create', LABEL, '--force', '--description', 'A part of the site has stopped updating')
        gh('issue', 'create', '--title', title, '--label', LABEL, '--body', text + '\n\nThis closes by itself when it works again.')
    elif bad and found[0]['title'] != title:
        gh('issue', 'edit', str(found[0]['number']), '--title', title)
        gh('issue', 'comment', str(found[0]['number']), '--body', text)
    elif not bad:
        for i in found:
            gh('issue', 'close', str(i['number']), '--comment', 'Everything updates again.')
    print(title if bad else 'Everything updates.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
