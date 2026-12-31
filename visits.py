"""
How many people open the site. Counted here on the server, without cookies and without an outside service.

A page opened in a browser adds one line to a file for the day: the page, the site that linked to it and a code for the visitor. The
code is the address and the browser mixed with a random key made that day. File and key are deleted when the day is over, so the code
says nothing afterwards, and the same visitor gets another one tomorrow. Addresses are never written down.

Every SAVE minutes the sums, nothing else, go to a private GitHub repository (REPO, one line per day in its README). The secret
STATS_TOKEN is a GitHub token that may write to that repository only; without it nothing is counted. The server's disk is emptied at
every update of the site, so each start has its own sums (BOOT) and a day adds them up: someone who comes both before and after an
update counts twice that day. Opening the site once with /?me leaves that browser out (the only cookie there is).
"""

import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from flask import request

REPO, SAVE = 'henrfo/arctic-visits', 20
TOKEN = os.getenv('STATS_TOKEN')
FOLDER = Path('/tmp/visits')
OWN = ('arcticshadowtracker.eu', 'arcticshadowtracker.fly.dev')
BOT = re.compile(r'bot|crawl|spider|slurp|preview|headless|monitor|python|curl|wget|scan', re.I)
STATE = {'on': bool(TOKEN), 'saved': None, 'error': None}


def once(name: str) -> str:
    """A random word kept in a file, the same for every process on this machine."""
    FOLDER.mkdir(exist_ok=True)
    f = FOLDER / name
    try:
        with open(f, 'x') as new:
            new.write(secrets.token_hex(16))
    except FileExistsError:
        pass
    for _ in range(50):                                      # the other process may be writing it
        if word := f.read_text():
            return word
        time.sleep(.01)
    raise OSError(f'{name} is empty')


def page(path: str) -> str:
    first = path.strip('/').split('/')[0]
    return {'': 'Map', 'kola': 'Kola', 'about.html': 'About', 'ship': 'Ships', 'finding': 'Findings'}.get(first, 'Other')


def person() -> bool:
    """A page opened in a browser by someone. Programs mostly do not say 'document', or say what they are."""
    h = request.headers
    return (request.method == 'GET' and h.get('Sec-Fetch-Dest') == 'document' and 'prefetch' not in h.get('Sec-Purpose', '')
            and not BOT.search(h.get('User-Agent') or 'bot') and 'me' not in request.cookies and 'me' not in request.args)


def note(response):
    """After every answer. A fault here must never reach the visitor."""
    try:
        if 'me' in request.args and response.mimetype == 'text/html':
            response.set_cookie('me', '1', max_age=2 * 365 * 86400, httponly=True, secure=True, samesite='Lax')
        if TOKEN and response.status_code == 200 and response.mimetype == 'text/html' and person():
            day = f'{datetime.now(timezone.utc):%Y-%m-%d}'
            who = (request.headers.get('Fly-Client-IP') or request.remote_addr or '') + (request.headers.get('User-Agent') or '')
            code = hashlib.sha256((once(f'{day}.key') + who).encode()).hexdigest()[:16]
            site = (urlparse(request.referrer or '').hostname or '').lower().removeprefix('www.')
            site = site if re.fullmatch(r'[a-z0-9.-]{3,60}', site) and site not in OWN else ''
            f = FOLDER / f'{day}.txt'
            if not f.exists() or f.stat().st_size < 5e6:
                with open(f, 'a') as out:
                    out.write(f'{code}\t{page(request.path)}\t{site}\n')
    except Exception as exc:
        STATE['error'] = type(exc).__name__
    return response


def sums(text: str) -> dict:
    rows = [line.split('\t') for line in text.splitlines()]
    return {'visitors': len({r[0] for r in rows}), 'opened': len(rows), 'pages': dict(Counter(r[1] for r in rows)),
            'from': dict(Counter(site for _, site in {(r[0], r[2]) for r in rows if r[2]}))}


def table(days: dict) -> str:
    """The README: one line per day, newest first. days: {day: {start: sums}}"""
    names = ('Map', 'Kola', 'About', 'Ships', 'Findings')
    out = ['# Visitors', '', '| Day | Visitors | ' + ' | '.join(names) + ' | Came from |', '|---|--:|' + '--:|' * len(names) + '---|']
    for day in sorted(days, reverse=True):
        parts = list(days[day].values())
        pages, sites = (sum((Counter(p[k]) for p in parts), Counter()) for k in ('pages', 'from'))
        out.append(f"| {day} | {sum(p['visitors'] for p in parts)} | " + ' | '.join(str(pages[n] or '') for n in names)
                   + ' | ' + ', '.join(f'`{s}` {n}' for s, n in sites.most_common(8)) + ' |')
    return '\n'.join(out + ['', 'Visitors: different browsers that day, without most bots and without your own. The other numbers: how many times each page was opened. '
                                'Came from: visitors who followed a link from that site. Days are in UTC.', ''])


def read(name: str) -> tuple:
    r = requests.get(f'https://api.github.com/repos/{REPO}/contents/{name}', headers={'Authorization': f'Bearer {TOKEN}'}, timeout=15)
    if r.status_code == 404:
        return '', None
    r.raise_for_status()
    return base64.b64decode(r.json()['content']).decode(), r.json()['sha']


def write(name: str, text: str, sha, message: str) -> None:
    requests.put(f'https://api.github.com/repos/{REPO}/contents/{name}', headers={'Authorization': f'Bearer {TOKEN}'}, timeout=15,
                 json={'message': message, 'content': base64.b64encode(text.encode()).decode(), **({'sha': sha} if sha else {})}).raise_for_status()


def save() -> None:
    """Put this start's sums in the repository, and throw away the days that are over."""
    today, mine = f'{datetime.now(timezone.utc):%Y-%m-%d}', sorted(FOLDER.glob('20*.txt'))
    if mine:
        boot, (old, sha) = once('boot')[:8], read('days.json')
        days = json.loads(old or '{}')
        for f in mine:
            days.setdefault(f.stem, {})[boot] = sums(f.read_text())
        new = json.dumps(days, indent=1, sort_keys=True)
        if new != old:
            write('days.json', new, sha, today)
        text, sha = read('README.md')
        if table(days) != text:
            write('README.md', table(days), sha, today)
    for f in FOLDER.glob('20*.*'):
        if f.stem < today:
            f.unlink()
    STATE.update(saved=f'{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}', error=None)


def keep_saving() -> None:
    FOLDER.mkdir(exist_ok=True)
    lock = open(FOLDER / 'lock', 'w')                        # two server processes: one saves
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        STATE['saved'] = 'by the other process'
        return
    while True:
        time.sleep(SAVE * 60)
        try:
            save()
        except Exception as exc:                             # tried again next time; nothing is lost before the next update of the site
            STATE['error'] = type(exc).__name__


def start(app) -> None:
    app.after_request(note)
    if TOKEN:
        threading.Thread(target=keep_saving, daemon=True).start()
