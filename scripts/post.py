#!/usr/bin/env python3
"""
Post findings to Bluesky: one post per finding once it has stood for HOLD_HOURS (its sentence, its page as a link card
with its radar strip), one reply when it ends, and one reply if it is set aside. Nothing else: no post per image.
The delay leaves time to retract a mistake (a GitHub issue closed with the label 'not a finding', scripts/notify.py)
before it is posted.

    python scripts/post.py site            # after scripts/pages.py has built site/finding/
    python scripts/post.py site --dry-run  # print what would be posted

Needs BLUESKY_HANDLE and BLUESKY_APP_PASSWORD (an app password, Settings > Privacy and security > App passwords).
Does nothing without them. What was posted is kept in data/posted.json, so nothing is posted twice.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'scripts'))
from src import cases as case_store  # noqa: E402
from pages import PAGE, is_finding, state, statement  # noqa: E402

PDS = 'https://bsky.social/xrpc'
POSTED = BASE / 'data' / 'posted.json'
MAX_CHARS = 300
HOLD_HOURS = 24


def title(c: dict) -> str:
    flag = f" ({c['country']})" if c.get('country') and c['country'] != 'Unknown' else ''
    return f"{c['name']}{flag}" if c.get('kind') != 'no_ais' else 'Unidentified ship'


def text_for(c: dict, ended: bool) -> str:
    body = state(c) if ended else f"{statement(c)}.".replace('Not on AIS. ', 'not on AIS, ', 1)
    t = f"{title(c)}: {body}"
    return t if len(t) <= MAX_CHARS else t[:MAX_CHARS - 1] + '…'


def session(handle: str, password: str) -> tuple:
    r = requests.post(f'{PDS}/com.atproto.server.createSession', json={'identifier': handle, 'password': password}, timeout=30)
    r.raise_for_status()
    j = r.json()
    return j['accessJwt'], j['did']


def post(jwt: str, did: str, text: str, link: str, card_title: str, card_text: str, thumb: Path | None,
         reply_to: dict | None = None) -> dict:
    h = {'Authorization': f'Bearer {jwt}'}
    external = {'uri': link, 'title': card_title, 'description': card_text}
    if thumb and thumb.exists():
        b = requests.post(f'{PDS}/com.atproto.repo.uploadBlob', data=thumb.read_bytes(), timeout=60,
                          headers={**h, 'Content-Type': 'image/png'})
        b.raise_for_status()
        external['thumb'] = b.json()['blob']
    record = {'$type': 'app.bsky.feed.post', 'text': text, 'langs': ['en'],
              'createdAt': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
              'embed': {'$type': 'app.bsky.embed.external', 'external': external}}
    if reply_to:
        record['reply'] = {'root': reply_to, 'parent': reply_to}
    r = requests.post(f'{PDS}/com.atproto.repo.createRecord', headers=h, timeout=60,
                      json={'repo': did, 'collection': 'app.bsky.feed.post', 'record': record})
    r.raise_for_status()
    return {'uri': r.json()['uri'], 'cid': r.json()['cid']}


def main() -> int:
    site = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else BASE / 'site'
    dry = '--dry-run' in sys.argv
    handle, password = os.getenv('BLUESKY_HANDLE'), os.getenv('BLUESKY_APP_PASSWORD')
    if not (handle and password) and not dry:
        print("No BLUESKY_HANDLE / BLUESKY_APP_PASSWORD: skipped.")
        return 0
    posted = json.loads(POSTED.read_text()) if POSTED.exists() else {}
    now = datetime.now(timezone.utc)
    stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    todo = []
    for c in case_store.load():
        ref = c.get('ref')
        if not ref:
            continue
        p = posted.get(ref) or {}
        if p.get('uri') and c['status'] in ('set_aside', 'cleared') and not p.get('set_aside'):
            todo.append((c, 'set_aside'))
            continue
        if not is_finding(c):
            continue
        if not p.get('uri'):
            if not p.get('seen'):
                posted[ref] = {'seen': stamp}           # first seen as a finding: posted after HOLD_HOURS if it stands
                print(f"  {ref}: a finding since now; posted after {HOLD_HOURS} h if it still stands")
            elif (now - datetime.fromisoformat(p['seen'].replace('Z', '+00:00'))).total_seconds() >= HOLD_HOURS * 3600:
                todo.append((c, 'new'))
        elif c['status'] == 'ended' and not p.get('ended'):
            todo.append((c, 'ended'))
    if not todo:
        print("Nothing to post now.")
        if not dry:
            POSTED.write_text(json.dumps(posted, indent=1))
        return 0
    jwt = did = None
    if not dry:
        jwt, did = session(handle, password)
    for c, what in todo:
        ref, link = c['ref'], f"{PAGE}/finding/{c['ref']}.html"
        if what == 'set_aside':
            text = f"{title(c)}: set aside. {(c.get('set_aside') or {}).get('reason', '')}"
            text = text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1] + '…'
        else:
            text = text_for(c, what == 'ended')
        print(f"  {ref}: {text}")
        if dry:
            continue
        reply = {k: posted[ref][k] for k in ('uri', 'cid')} if what != 'new' else None
        card = state(c) if what == 'set_aside' else f"{statement(c)}. {state(c)}"
        try:
            res = post(jwt, did, text, link, f"{ref} · {title(c)}", card,
                       site / 'finding' / f'{ref}.png' if what != 'set_aside' else None, reply_to=reply)
        except Exception as exc:
            print(f"    failed: {exc}")
            continue
        if what == 'new':
            posted[ref] = {**posted.get(ref, {}), **res, 'time': stamp}
        else:
            posted[ref][what] = {**res, 'time': stamp}
    if not dry:
        POSTED.write_text(json.dumps(posted, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
