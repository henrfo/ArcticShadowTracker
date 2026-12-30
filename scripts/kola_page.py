#!/usr/bin/env python3
"""
The Kola account: ships in, ships out, those not out again, what radar and AIS disagree about, and every passage (scripts/kola.py keeps it).

    python scripts/kola_page.py site/        # site/kola/index.html, marks.json (the same for the front page's map and replay) and kola.csv

Run after scripts/ships.py: a ship's name links to its page when it has one. The page shows data and says nothing about what it
means. No text is written for a single ship.
"""

import csv
import html
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from pages import IMAGES, nm  # noqa: E402
from kola_inside import AREAS as WATERS, OUT as INSIDE, stretches  # noqa: E402
from scan import COAST_AREAS, FAR_AREAS, left_over  # noqa: E402
from ships import LISTED, SORT, lists_link, shell, stamp, table, when  # noqa: E402
from src.watchlist import lists  # noqa: E402

DATA = kola.DATA
MAP_DAYS = 30                          # the marks, the pictures and the days; the list and the sums have everything
AREAS = ('varanger', 'north_cape', *FAR_AREAS)        # the sea scan's areas along the way in and out
MIN_M = 60                             # ships not on AIS: this long at 10 m, or more
WEST_NM = '25 to 30'                     # kola.INSIDE degrees of longitude, from 73.7 to 70.4N
NAMES = {'coast': 'off the Kola coast', 'fjord': 'Kola fjord', 'white_sea': 'White Sea', 'pechora': 'Pechora Sea', 'east': 'east of 60°E'}
E_ = html.escape


def unknown(since: str) -> tuple:
    """Ships on radar that are not on AIS, here or at Global Fishing Watch: [{'t', 'lat', 'lon', 'length_m', 'image'}], and how many wait
    for Global Fishing Watch's answer."""
    out, waiting = [], 0
    for f in sorted((DATA / 'detections').glob('*.json')):
        for p in json.loads(f.read_text())['passes']:
            if p['area'] not in AREAS or p['time'] < since:
                continue
            for o in p['detections']:
                c = o.get('check10') or {}
                if not left_over(o) or not c.get('holds') or (c.get('length_m') or 0) < MIN_M:
                    continue
                if (o.get('gfw') or {}).get('on_ais') is not False:
                    waiting += 1
                elif not any(abs((when(p['time']) - when(x['t'])).total_seconds()) < 600 and abs(o['lat'] - x['lat']) < .01
                             and abs(o['lon'] - x['lon']) < .03 for x in out):          # once, also when two areas overlap
                    out.append({'t': p['time'], 'lat': o['lat'], 'lon': o['lon'], 'length_m': c['length_m'], 'image': c['image'], 'bbox': c['bbox'],
                                'gfw': bool((o.get('gfw') or {}).get('seen')), 'near': {k: o['near_ais'].get(k) for k in ('name', 'mmsi', 'km')} if o.get('near_ais') else None})
    return out, waiting


def seen_inside(since: str) -> list:
    """Ships on satellite radar along the Russian coast: [{'t', 'lat', 'lon', 'length_m', 'image', 'bbox', 'heard'}]. heard: the ships Global
    Fishing Watch heard within about 9 km in the same hour, [] when none, None until it has answered."""
    return [{'t': p['time'], 'lat': o['lat'], 'lon': o['lon'], 'length_m': c['length_m'], 'image': c['image'], 'bbox': c['bbox'],
             'heard': [n or f'MMSI {m}' for m, n in o['gfw']['heard'].items()] if 'heard' in (o.get('gfw') or {}) else None}
            for f in sorted((DATA / 'detections').glob('*.json')) for p in json.loads(f.read_text())['passes'] if p['area'] in COAST_AREAS and p['time'] >= since
            for o in p['detections'] for c in [o.get('check10') or {}] if left_over(o) and c.get('holds') and (c.get('length_m') or 0) >= MIN_M]


def imo(v: dict):
    """Its IMO number: from the list, or the one it sent before (src/archive.py)."""
    return v['imo'] or kola.archive.known_imo(kola.REGISTER, v['mmsi'], v['name'])


def record(v: dict) -> dict:
    """The ship's row in the sanctions and shadow-fleet lists, {} when it is on none."""
    return LISTED.get(str(imo(v)), {})


def statement(lines: list, not_out: list) -> list:
    """Every ship in or out, oldest first, with how many of those that went in are inside after it: [{'t', 'way', 'inside', ...}]. Ships that
    turned round at the line are left out, as in kola.account()."""
    turned = [v for v in lines if v['in'] and v['out'] and when(v['out']['t']) - when(v['in']['t']) < timedelta(hours=kola.TURN_H)]
    n, out = 0, []
    for t, way, v in sorted(((v[k]['t'], k, v) for v in lines if v not in turned for k in ('in', 'out') if v[k]), key=lambda x: x[0]):
        n += 1 if way == 'in' else -1 if v['in'] else 0
        out.append({'t': t, 'way': way, 'inside': n, 'name': v['name'] or f"MMSI {v['mmsi']}", 'mmsi': v['mmsi'], 'length_m': v['length_m']})
    assert n == len(not_out)
    return out


def port(c: dict) -> str:
    n = c['port'] or ''
    return n.title() if n and not n.startswith('RUS-') else f"a quay at {c['lat']:.2f}°N {c['lon']:.2f}°E"


def inside(v: dict, ins: dict) -> tuple:
    """(the last stretch it was heard in during this stay [area, first hour, last hour] or None, its port calls during the stay)"""
    a, b = v['in']['t'] if v['in'] else '', v['out']['t'] if v['out'] else '9'
    st = stretches({k: [h for h in hs if a[:13] <= h <= b[:13]] for k, hs in ins.get('hours', {}).get(v['mmsi'], {}).items()})
    return (st[-1] if st else None), [c for c in ins.get('calls', []) if c['mmsi'] == v['mmsi'] and (c['to'] or '9') >= a[:16] and c['from'] <= b[:16]]


def size(length, about: bool = False) -> str:
    return f" ({'~' if about else ''}{length} m)" if length else ''


def signed(n: int) -> str:
    return f'+{n}' if n > 0 else f'−{-n}' if n < 0 else '0'


def day(t: str) -> str:
    return f'{when(t):%-d %b}'


# ---------- the account ----------
def bars(crossings: list, now: datetime) -> str:
    """Ships in (up) and out (down) per day, each with its number: an SVG for this page and the front page."""
    first = max(kola.START, (now - timedelta(days=MAP_DAYS - 1)).replace(hour=0, minute=0, second=0, microsecond=0))
    days = [f'{first + timedelta(days=i):%Y-%m-%d}' for i in range((now - first).days + 1)]
    n = {d: [0, 0] for d in days}
    for t, way, _ in crossings:
        if t[:10] in n:
            n[t[:10]][way < 0] += 1
    top, slot, left = max(max(v) for v in n.values()) or 1, min(26, 350 / len(days)), 30
    h, mid = 34 / top, 52
    out = [f'<text class="w" x="0" y="{mid - 6}">In</text><text class="w" x="0" y="{mid + 13}">Out</text>']
    for i, (d, (a, b)) in enumerate(n.items()):
        x = left + i * slot
        out.append(f'<g><title>{day(d + "T00:00Z")}: {a} in, {b} out</title><rect class="hit" x="{x:.1f}" y="0" width="{slot:.1f}" height="104"/>'
                   + (f'<rect class="in" x="{x + 2:.1f}" y="{mid - 1 - a * h:.1f}" width="{slot - 4:.1f}" height="{a * h:.1f}"/><text x="{x + slot / 2:.1f}" y="{mid - 5 - a * h:.1f}">{a}</text>' if a else '')
                   + (f'<rect class="out" x="{x + 2:.1f}" y="{mid + 1}" width="{slot - 4:.1f}" height="{b * h:.1f}"/><text x="{x + slot / 2:.1f}" y="{mid + 11 + b * h:.1f}">{b}</text>' if b else '') + '</g>')
    end = left + len(days) * slot
    out.append(f'<line x1="{left}" x2="{end:.1f}" y1="{mid}" y2="{mid}"/><text class="d" x="{left}" y="116">{day(days[0] + "T00:00Z")}</text>'
               f'<text class="d e" x="{end:.1f}" y="116">{day(days[-1] + "T00:00Z")}</text>')
    return f'<svg class="bars" viewBox="0 0 384 118" role="img" aria-label="Ships in and out per day">{"".join(out)}</svg>'


# ---------- the page ----------
BARS = '''.bars text{fill:#8a8e93;font-size:9.5px;text-anchor:middle} .bars .w,.bars .d{text-anchor:start;font-size:10.5px} .bars .e{text-anchor:end} .bars line{stroke:#4a4d52}
.bars .in{fill:#eceef0} .bars .out{fill:#7d8288} .bars .hit{fill:transparent} .bars g:hover .hit{fill:#ffffff10}'''
STYLE = f'''<style>main{{max-width:1300px}} .note{{max-width:900px}} .c{{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:20px 16px}}
.c figcaption b{{color:var(--fg);display:block}} td{{white-space:nowrap}} .sum{{display:flex;gap:14px 44px;flex-wrap:wrap;margin:22px 0 6px}} .sum div{{color:var(--muted);font-size:13.5px;max-width:250px}}
.sum b{{display:block;color:var(--fg);font-size:40px;line-height:1.15;font-weight:600;font-variant-numeric:tabular-nums}} .where{{display:grid;grid-template-columns:auto auto 1fr;gap:7px 16px;max-width:900px}} .where b{{text-align:right;font-variant-numeric:tabular-nums}} .where div{{color:var(--muted)}} .wr{{display:inline-block;white-space:normal;min-width:96px;max-width:124px}} main td,main th{{padding-left:0;padding-right:10px;font-size:13px}} main th button{{padding-left:0;padding-right:0}} svg.bars{{border:0;max-width:640px;margin:18px 0 4px}} {BARS}
@media(max-width:700px){{.where{{grid-template-columns:auto 1fr}} .where div{{grid-column:2}} .c{{grid-template-columns:repeat(2,1fr)}} .sum{{gap:14px 28px}}}}</style>'''


def figure(image: str, title: str, t: str, text: str, ring: bool) -> str:
    pic = f'<div><img loading="lazy" src="{IMAGES}{image}" alt="Satellite radar picture, {stamp(when(t))} UTC">{"<i></i>" if ring else ""}</div>' if image else ''
    return f'<figure>{pic}<figcaption><b>{E_(title)}</b>{stamp(when(t))} UTC. {E_(text)}</figcaption></figure>'


def found(v: dict) -> str:
    """'3 of 4': radar found it at its AIS position in 3 of the 4 images that could tell."""
    sure = [r for r in v['looks'] if r['verdict'] == 'confirmed' or kola.V.counts(r)]
    if sure:
        return f"{sum(r['verdict'] == 'confirmed' for r in sure)} of {len(sure)}"
    return 'under 100 m' if (v['length_m'] or 100) < 100 else 'not heard then' if v.get('heard_under') else 'no image'


def other(k: dict) -> str:
    return f"Its AIS position moved {nm(k['km'])} in {k['minutes']} min"


def crossed(e: dict | None) -> str:
    """The time of a crossing; 'by' when it lies between two positions more than SILENT_H hours apart."""
    return ('by ' if e.get('silent_h') else '') + stamp(when(e['t'])) if e else ''


def main() -> int:
    out = Path(sys.argv[1]) / 'kola'
    out.mkdir(parents=True, exist_ok=True)
    lines, state = kola.lines(), kola.load(kola.STORE / 'state.json', {})
    if not lines:
        print('No Kola log yet.')
        return 1
    since = kola.iso(max(datetime.now(timezone.utc) - timedelta(days=MAP_DAYS), kola.START))
    pages = set(kola.load(out.parent / 'ship' / 'pages.json', {}).get('ships', []))
    misses, noted = {}, []
    for v in lines:
        for k in kola.marks(v):
            if k['t'] >= since:
                x = {**k, 'name': v['name'] or f"MMSI {v['mmsi']}", 'mmsi': v['mmsi'], 'length_m': v['length_m'], 'flag': v['flag']}
                misses.setdefault((v['mmsi'], k['t']), x) if k['mark'] == 'miss' else noted.append(x)
    misses = sorted(misses.values(), key=lambda x: x['t'], reverse=True)
    strangers, waiting = unknown(since)
    strangers.sort(key=lambda x: x['t'], reverse=True)

    answers = {(v['mmsi'], r['time']): r['verdict'] == 'confirmed' for v in lines for r in v['looks'] if r['verdict'] == 'confirmed' or kola.V.counts(r)}
    there = sum(answers.values())
    test = state.get('test')
    tested = (f"Tested: for {day(test['from'] + 'T00:00Z')} to {when(test['to'] + 'T00:00Z'):%-d %B %Y} Global Fishing Watch, with AIS from more satellites, has {test['theirs']} passages. "
              f"{test['ours']} of them ({test['percent']}%) are in this list." if test else
              f"Being tested since {when(kola.TEST[0] + 'T00:00Z'):%-d %B}: from {kola.TEST_FROM:%-d %B} the list is compared with Global Fishing Watch, which has AIS from more satellites.")
    now, acc = datetime.now(timezone.utc), kola.account(lines)
    chart = bars(acc['crossings'], now)
    ins, coast = kola.load(INSIDE, {}), sorted(seen_inside(since), key=lambda x: x['t'], reverse=True)
    last = {id(v): inside(v, ins) for v in lines}
    where = {}                                             # the ships not out again, by where they were last heard
    for v in acc['not_out']:
        s = last[id(v)][0]
        where.setdefault(s[0] if s else None, []).append({'name': v['name'] or f"MMSI {v['mmsi']}", 'mmsi': v['mmsi'], 'length_m': v['length_m'], 't': s and s[2] + ':00Z'})
    there_now = [{'area': a, 'label': NAMES.get(a, 'went in after that'), 'ships': where[a]} for a in (*WATERS, None) if a in where]
    calls = [{**{k: c[k] for k in ('lat', 'lon', 'from', 'to')}, 'port': port(c), 'mmsi': v['mmsi'], 'name': v['name'], 'length_m': v['length_m']} for v in lines for c in last[id(v)][1]]
    b = [STYLE, '<h1>Kola, in and out</h1>',
         f'<p>Cargo ships and tankers in and out past a line that follows the Norwegian-Russian border at sea, {WEST_NM} nm west of it, since {kola.START:%-d %B %Y}. <a href="../#kola">On the map</a></p>',
         f"<div class=\"sum\"><div><b>{acc['in']}</b>in</div>"
         f"<div><b>{acc['out']}</b>out: {acc['out'] - acc['before']} that came in, {acc['before']} that were there before {day(kola.iso(kola.START))}</div>"
         f"<div><b>{len(acc['not_out'])}</b>inside now, of those that went in</div><div><b>{there} of {len(answers)}</b>times satellite radar found the ship where its AIS said it was</div></div>",
         chart, f"<p class=\"note\">Balance since {day(kola.iso(kola.START))}: {signed(acc['in'] - acc['out'])}, in minus out. {acc['turned']} times a ship was out again within {kola.TURN_H} hours. Those are in the list, but not in the numbers above. {tested}"
         + (f" {waiting} ship{'s' if waiting > 1 else ''} on radar but not on AIS wait{'' if waiting > 1 else 's'} for Global Fishing Watch's answer and {'are' if waiting > 1 else 'is'} not shown." if waiting else '') + '</p>']
    if ins:
        b.append(f"<h2>Where the {len(acc['not_out'])} inside were last heard</h2><div class=\"where\">" + ''.join(
            f"<b>{len(w['ships'])}</b><span>{w['label'][0].upper() + w['label'][1:]}</span><div>" + ', '.join(
                E_(s['name']) + (f" {day(s['t'])}" if s['t'] else '') for s in w['ships']) + '</div>' for w in there_now)
            + f"</div><p class=\"note\">AIS from Global Fishing Watch, which has land stations and satellites, up to {stamp(when(ins['to'] + ':00Z'))} UTC.</p>")
    if misses:
        b.append('<h2>On AIS here, no ship on satellite radar</h2><div class="c">' + ''.join(
            figure(m['image'], m['name'] + size(m['length_m']), m['t'], f"{m['flag']} flag. No ship within {nm(kola.V.MATCH_KM)} of its AIS position. In the same image radar found {m['found']} of "
                   f"{m['others']} other ships checked.", True) for m in misses) + '</div><p class="note">Centred on the AIS position, 22 km from top to bottom; the circle is about 3 km wide.</p>')
    if strangers:
        b.append('<h2>Ship on satellite radar, not on AIS</h2><div class="c">' + ''.join(
            figure(s['image'], f"Unknown ship (~{s['length_m']} m)", s['t'], 'Global Fishing Watch has no AIS for it either.', False) for s in strangers)
            + '</div><p class="note">Centred on the ship, 4 km from top to bottom. Radar does not show whose ship it is, and warships need not carry AIS.</p>')
    ships = {v['mmsi']: v for v in lines}.values()
    b.append(f'<h2>Every passage</h2><p>{len(lines)} passages of {len(ships)} ships. {sum(bool(record(v)) for v in ships)} of the ships are on a sanctions list or Ukraine\'s War &amp; Sanctions list.</p>')
    b.append('<input id="q" placeholder="Ship, flag, IMO, MMSI or destination" aria-label="Search the passages">')
    rows = []
    for v in sorted(lines, key=kola.began, reverse=True):
        name = E_(v['name'] or f"MMSI {v['mmsi']}")
        rows.append([(f'<a href="../ship/{v["mmsi"]}.html">{name}</a>' if v['mmsi'] in pages else name) + f'<span hidden> {v["mmsi"]}</span>', E_(v['flag']), imo(v) or '', f'<span class="wr">{lists_link(record(v))}</span>',
                     v['length_m'] or '', crossed(v['in']), crossed(v['out']), found(v),
                     '<span class="wr">' + '. '.join(([f"{NAMES[last[id(v)][0][0]]}, {day(last[id(v)][0][2] + ':00Z')}"] if last[id(v)][0] else []) + [f"{E_(port(c))} {day(c['from'] + 'Z')}" for c in last[id(v)][1]]) + '</span>',
                     '<span class="wr">' + E_(v.get('destination') or '') + '</span>',
                     ''.join(f'<span class="wr">{E_(other(k))}</span>' for k in kola.marks(v) if k['mark'] != 'miss')])
    head = ['Ship', 'Flag', 'IMO', 'Lists', 'Metres', 'In', 'Out', 'By radar', 'Last heard inside', 'Destination', 'Noted']
    if not any(r[-1] for r in rows):
        head, rows = head[:-1], [r[:-1] for r in rows]
    b.append(table(head, rows))
    b.append(f'<p class="note">In: heard west of the line, then east of it. Out: the other way. The open Norwegian AIS stops at the border itself. "by": it crossed between two positions more than {kola.SILENT_H} hours apart, and this is the later one. A ship already east of the line on {kola.START:%-d %B} has no time in. By radar, "3 of 4": radar found the ship at its AIS '
             'position in 3 of the 4 images that could tell, from three days before it went in to three days after it came out. Ships under 100 m are not checked. Destination and length are what the '
             f'ship itself says on AIS. Lists are matched by IMO number, per <a href="https://www.opensanctions.org">OpenSanctions</a>, CC BY-NC 4.0; "Ukraine" is its War &amp; Sanctions list, which is published, not a sanction. <a href="kola.csv">The list as a file</a>. Updated {stamp(when(state["updated"]))} UTC.</p>'
             '<h2>Sources</h2><p class="note">AIS: Norwegian Coastal Administration (BarentsWatch, Kystdatahuset), NLOD. Radar: Sentinel-1, contains modified Copernicus Sentinel data from 2026 on. '
             'Second AIS source: <a href="https://globalfishingwatch.org">Global Fishing Watch</a>. Times in UTC. <a href="../methodology.html#kola">How the list is made</a>.</p>'
             f'<script>{SORT}if(location.hash){{q.value=decodeURIComponent(location.hash.slice(1));q.oninput()}}</script>')
    (out / 'index.html').write_text(shell('Kola, in and out', ''.join(b), 'Kola'), encoding='utf-8')
    (out / 'marks.json').write_text(json.dumps({'updated': state['updated'], 'days': MAP_DAYS, 'since': kola.iso(kola.START), 'line': [[y, round(kola.line(y), 3)] for y in (70.42, 70.773, 71.104, 71.599, 71.928, 72.419, 72.744, 73.069, 73.384, 73.686)], 'inside_nm': WEST_NM, 'answers': len(answers), 'there': there,
                                                **{k: acc[k] for k in ('in', 'out', 'before', 'turned')}, 'crossings': [[t, way, lat, round(kola.line(lat), 3)] for t, way, lat in acc['crossings']], 'not_out': len(acc['not_out']), 'bars': chart, 'latest': statement(lines, acc['not_out'])[:-7:-1],
                                                'inside': {'to': ins['to'] + ':00Z', 'where': there_now, 'calls': calls} if ins else None,
                                                'coast': [{**{k: x for k, x in m.items() if k != 't'}, 'time': m['t']} for m in coast],
                                                'unknown': [{**{k: x for k, x in m.items() if k != 't'}, 'time': m['t']} for m in strangers],
                                                'misses': [{**{k: x for k, x in m.items() if k not in ('t', 'mark')}, 'time': m['t']} for m in misses]}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    with open(out / 'kola.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['name', 'imo', 'mmsi', 'flag', 'lists', 'length_m', 'in_utc', 'out_utc', 'radar_there', 'radar_not_there', 'destination', 'draught_m'])
        for v in lines:
            w.writerow([v['name'], imo(v), v['mmsi'], v['flag'], lists(record(v).get('sources')), v['length_m'], v['in'] and v['in']['t'], v['out'] and v['out']['t'], sum(r['verdict'] == 'confirmed' for r in v['looks']),
                        sum(kola.V.counts(r) for r in v['looks']), v.get('destination'), v.get('draught')])
    print(f'Kola page: {len(lines)} passages, {len(misses)} misses, {len(strangers)} ships not on AIS ({waiting} waiting), {len(coast)} ships seen along the coast, {len(calls)} port calls')
    return 0


if __name__ == '__main__':
    sys.exit(main())
