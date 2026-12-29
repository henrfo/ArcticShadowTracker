#!/usr/bin/env python3
"""
News articles that name a watched ship: outlet, date and link, nothing else (no headline, no summary).

    python scripts/news.py            # adds to data/news.json, at most every EVERY_H hours

Reads the outlets' own feeds, opens each article once (where robots.txt allows it, one a second per outlet) and keeps the
link if the text has a ship's IMO number, or its exact name: a name of two words or more near a word for a ship, a name of
one word only straight after it ("the tanker Aurora"), since Admiral, Bering or Sakhalin are usually something else.
"""

import html
import json
import re
import sys
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / 'data' / 'news.json'
AGENT = 'news-link-check/1.0'
FEEDS = {
    'NRK': ['https://www.nrk.no/toppsaker.rss', 'https://www.nrk.no/nordland.rss', 'https://www.nrk.no/tromsogfinnmark/toppsaker.rss'],
    'The Barents Observer': ['https://www.thebarentsobserver.com/?lab_viewport=rss'],
    'High North News': ['https://www.highnorthnews.com/en?lab_viewport=rss'],
    'gCaptain': ['https://gcaptain.com/feed/'],
}
EVERY_H = 3
NEAR = 120               # characters between the ship's name and a word for a ship
SHIP = re.compile(r'\b(tankers?|ships?|vessels?|carriers?|freighters?|bulkers?|trawlers?|icebreakers?|shadow fleet|'
                  r'skip\w*|tankskip\w*|fartøy\w*|lasteskip\w*|trål\w*|isbryter\w*|skyggefl\w*)\b', re.I)


FAILED = []


def get(url: str) -> requests.Response:
    r = requests.get(url, headers={'User-Agent': AGENT}, timeout=20)
    r.raise_for_status()
    return r


def text_of(page: str) -> str:
    """The running text of an article page: its headings and paragraphs, so menus and link lists do not count."""
    page = re.sub(r'(?is)<(script|style|nav|footer|aside)\b.*?</\1>', ' ', page)
    parts = re.findall(r'(?is)<(?:p|h1|h2|figcaption)\b[^>]*>(.*?)</(?:p|h1|h2|figcaption)>', page)
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', ' '.join(parts))).split())


def ships_in(text: str, ships: dict) -> list:
    """MMSIs of the ships named: the name as a proper noun (Aurora or AURORA, not aurora), near a word for a ship."""
    words = [m.start() for m in SHIP.finditer(text)]
    found = []
    for mmsi, (names, imos) in ships.items():
        if any(re.search(rf'\b{i}\b', text) for i in imos):
            found.append(mmsi)
            continue
        for n in names:
            # not as part of a longer name: Admiral in "Admiral Kuznetsov", Cheng He in "Jian Yang Cheng He"
            hits = [m.start() for m in re.finditer(rf'(?<![\w-])(?:{re.escape(n.upper())}|{re.escape(n.title())})(?![\w-])(?! [A-ZÆØÅ])', text)
                    if not (before := re.search(r'([A-ZÆØÅ][\w-]+) $', text[:m.start()][-30:]))
                    or before[1] in ('The', 'And', 'Both') or SHIP.fullmatch(before[1])]
            if (any(abs(h - w) <= NEAR for h in hits for w in words) if ' ' in n else
                    any(re.search(SHIP.pattern + r'\W+(?:\w+\W+)?$', text[max(0, h - 40):h], re.I) for h in hits)):
                found.append(mmsi)
                break
    return found


def outlet(name: str, ships: dict, seen: dict) -> tuple:
    got, read = {}, {}
    items = {}
    for url in FEEDS[name]:
        try:
            for i in ET.fromstring(get(url).content).iter('item'):
                items[(i.findtext('link') or '').strip()] = i.findtext('pubDate')
        except Exception as exc:
            FAILED.append(url)
            print(f'  {name}: feed not read ({exc})')
    rules = {}
    for link, when in items.items():
        if not link or link in seen:
            continue
        root = '/'.join(link.split('/')[:3])
        try:
            if root not in rules:
                rules[root] = urllib.robotparser.RobotFileParser()
                rules[root].parse(get(root + '/robots.txt').text.splitlines())
            if not rules[root].can_fetch(AGENT, link):
                continue
            time.sleep(1)
            text = text_of(get(link).text)
        except Exception:
            continue                         # tried again next run, while it is in the feed
        day = parsedate_to_datetime(when).strftime('%Y-%m-%d')
        read[link] = day
        hit = ships_in(text, ships)
        if hit:
            got[link] = {'outlet': name, 'date': day, 'ships': hit}
    return got, read


def main() -> int:
    record = json.loads((BASE / 'data' / 'archive' / 'ships.json').read_text())
    ships = {m: (sorted({' '.join(x[0].split()) for x in s.get('name', []) if len(x[0].strip()) >= 4}),
                 {str(x[0]) for x in s.get('imo', [])}) for m, s in record.items() if isinstance(s, dict)}
    data = json.loads(OUT.read_text()) if OUT.exists() else {'articles': {}, 'read': {}}
    now = datetime.now(timezone.utc)
    if data.get('updated') and now - datetime.fromisoformat(data['updated'].replace('Z', '+00:00')) < timedelta(hours=EVERY_H):
        print(f"feeds read at {data['updated']}: not yet again")
        return 0
    before = len(data['read'])
    with ThreadPoolExecutor(len(FEEDS)) as pool:
        for got, read in pool.map(lambda n: outlet(n, ships, data['read']), FEEDS):
            data['articles'].update(got)
            data['read'].update(read)
    if FAILED and len(FAILED) == sum(map(len, FEEDS.values())):       # no feed answered: leave the time as it was (scripts/alarm.py)
        return 1
    data['updated'] = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"{len(data['read']) - before} new articles read, {len(data['read'])} in all, {len(data['articles'])} name a watched ship")
    return 0


if __name__ == '__main__':
    sys.exit(main())
