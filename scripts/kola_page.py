#!/usr/bin/env python3
"""
The Kola account: how many ships went in and out, and every ship with its passages (scripts/kola.py keeps the list; what is older
than that comes from scripts/kola_before.py).

    python scripts/kola_page.py site/        # site/kola/index.html, marks.json (the same for the front page's map and replay) and kola.csv

The page shows data and says nothing about what it means. No text is written for a single ship.
"""

import csv
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from kola_tracks import OUT as TRACKS  # noqa: E402
from scan import COAST_AREAS, FAR_AREAS, left_over  # noqa: E402
from src import menu  # noqa: E402
from src.ais_ship_types import get_ship_type  # noqa: E402
from src.mmsi_country_reference import MMSI_COUNTRY_MAP  # noqa: E402
from src.watchlist import lists, load_shadow_fleet, watch_label  # noqa: E402

DATA = kola.DATA
BEFORE = kola.STORE / 'before.json'        # scripts/kola_before.py
MAP_DAYS = 30                          # ships on radar and tracks past the border; the pictures without a ship, the list and the sums stay
PICTURES = 'https://raw.githubusercontent.com/henrfo/ArcticShadowTracker/radar-images/'
AREAS = ('varanger', 'north_cape', *FAR_AREAS)        # the sea scan's areas along the way in and out
MIN_M = 60                             # ships not on AIS: this long at 10 m, or more
WEST_NM = '25 to 30'                     # kola.INSIDE degrees of longitude, from 73.7 to 70.4N
LISTED = load_shadow_fleet()             # {IMO number: its row in the sanctions and shadow-fleet lists}
E_ = html.escape


def when(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace('Z', '+00:00'))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def stamp(t: datetime) -> str:
    return f'{t:%Y-%m-%d %H:%M}'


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
    """Every ship in or out, oldest first, with how many of those that went in are inside after it: [{'t', 'way', 'inside', ...}].
    before: it came out and was there before the list began, so the number inside stays."""
    n, out = 0, []
    for t, way, v in sorted(((v[k]['t'], k, v) for v in lines for k in ('in', 'out') if v[k]), key=lambda x: x[0]):
        n += 1 if way == 'in' else -1 if v['in'] else 0
        out.append({'t': t, 'way': way, 'inside': n, 'name': v['name'] or f"MMSI {v['mmsi']}", 'mmsi': v['mmsi'], 'length_m': v['length_m'],
                    **({'before': True} if way == 'out' and not v['in'] else {})})
    assert n == len(not_out)
    return out


def minute(t: str) -> int:
    return int(when(t).timestamp() // 60)


def past_the_border(lines: list, tracks: dict, since: str) -> list:
    """Each ship as the front page draws every ship, with where it was heard past the line: [{'mmsi', 'watch', ..., 'inside', 'stays': [[in, out],
    ...], 'points': [[minute, lat, lon], ...]}]. The points are the hours it was heard, placed at the half hour, and where it crossed the line."""
    out = {}
    for v in lines:                                        # oldest first, so that the latest passage says whether it is inside
        r = record(v)
        s = out.setdefault(v['mmsi'], {'mmsi': v['mmsi'], 'stays': [], 'points': [[minute(h + ':30Z'), la, lo] for h, la, lo in tracks.get(v['mmsi'], []) if h >= since[:13]]})
        s.update(name=v['name'] or f"MMSI {v['mmsi']}", imo=imo(v), country=v['flag'], length_m=v['length_m'], ship_type=get_ship_type(v.get('type')), inside=bool(v['in'] and not v['out']),
                 watch=watch_label(v['mmsi'], imo(v), v.get('type'), LISTED) or 'kola', sanction_sources=r.get('sources'), sanction_url=r.get('url'))
        s['stays'].append([v[k] and minute(v[k]['t']) for k in ('in', 'out')])
        s['points'] += [[minute(v[k]['t']), v[k]['lat'], round(kola.line(v[k]['lat']), 3)] for k in ('in', 'out') if v[k] and v[k].get('lat') and v[k]['t'] >= since]
    for s in out.values():
        s['points'].sort()
    return [s for s in out.values() if s['points']]


def day(t: str) -> str:
    return f'{when(t):%-d %b}'


# ---------- one record per ship ----------
def valid(number) -> bool:
    """A real IMO number: its last digit is a check digit."""
    s = str(number or '')
    return bool(re.fullmatch(r'\d{7}', s)) and sum(int(c) * w for c, w in zip(s, range(7, 1, -1))) % 10 == int(s[6])


def records(lines: list) -> list:
    """Every ship since the first day, by IMO number, which follows the hull through new names, flags and radio numbers: [{'imo', 'mmsi': [...],
    'length_m', 'n': passages, 'as': [[name, flag, [[in, out], ...], [mmsi, ...]], ...]}], the latest passage first. A new entry in 'as' each time it
    sent another name (spaces and signs aside) or flag than on the passage before."""
    events = sorted(((v[k]['t'], k, v[k], v) for v in lines for k in ('in', 'out') if v[k]), key=lambda x: x[:2])
    numbers = {}
    for *_, v in events:
        if valid(imo(v)):
            numbers.setdefault(v['mmsi'], set()).add(str(imo(v)))
    ships = {}
    for t, way, e, v in events:
        own = numbers.get(v['mmsi'], set())
        number = str(imo(v)) if valid(imo(v)) else next(iter(own)) if len(own) == 1 else None
        s = ships.setdefault(number or v['mmsi'], {'imo': number, 'mmsi': [], 'length_m': None, 'n': 0, 'as': []})
        s['mmsi'] += [v['mmsi']] if v['mmsi'] not in s['mmsi'] else []
        s['length_m'], s['n'], s['last'] = v['length_m'] or s['length_m'], s['n'] + 1, (t, way, e)
        was = s['as'][-1] if s['as'] else None
        name, flag = v['name'] or (was[0] if was else None), MMSI_COUNTRY_MAP.get(v['mmsi'][:3]) or ''
        if was and not was[0]:                              # it had sent no name so far
            was[0] = name
        plain = lambda n: re.sub(r'\W', '', (n or '').upper())
        if not was or plain(name) != plain(was[0]) or flag != was[1]:
            s['as'].append([name, flag, [], []])
        s['as'][-1][3] += [v['mmsi']] if v['mmsi'] not in s['as'][-1][3] else []
        trips = s['as'][-1][2]
        if way == 'out' and trips and not trips[-1][1]:
            trips[-1][1] = e
        else:
            trips.append([e, None] if way == 'in' else [None, e])
    return sorted(ships.values(), key=lambda s: s['last'][0], reverse=True)


# ---------- the page ----------
def crossed(e: dict | None) -> str:
    """The time of a crossing; 'by' when it lies between two positions more than SILENT_H hours apart."""
    return ('by ' if e.get('silent_h') else '') + f"{when(e['t']):%-d %b %Y %H:%M}" if e else ''


def empty_pictures(misses: list) -> dict:
    """Every picture without a ship at its AIS position, from this list and from the findings: {MMSI: {time: picture}}."""
    out = {}
    for x in misses:
        out.setdefault(x['mmsi'], {})[x['t']] = x['image']
    for c in kola.load(DATA / 'cases.json', {'cases': []})['cases']:
        if c.get('kind') == 'position_unconfirmed' and c['status'] not in ('set_aside', 'cleared'):
            out.setdefault(str(c['mmsi']), {}).update({k['time']: k.get('image') for k in c['satellite_checks'] if k['verdict'] == 'not_found'})
    return out


def ship_row(s: dict, empty: dict = {}) -> str:
    """A ship and its latest passage; opened, every passage and every picture without it, under the name and flag it sent then."""
    called = lambda a: f'{E_(a[0] or "No name")}{f" <i>({E_(a[1])})</i>" if a[1] else ""}'
    r, (_, way, e) = LISTED.get(s['imo'] or '', {}), s['last']
    radio = lambda a: [f'MMSI {m}' for m in a[3]]
    numbers = ' · '.join([f"IMO {s['imo']}"] * bool(s['imo']) + (radio(s['as'][0]) if len(s['as']) == 1 else []) + [f"{s['length_m']} m"] * bool(s['length_m']))
    rows = [[((o or i)['t'], f'<tr><td>{crossed(i)}</td><td>{crossed(o)}</td></tr>') for i, o in a[2]] for a in s['as']]
    for m in s['mmsi']:
        for t, image in empty.get(m, {}).items():
            says = f'<a href="{PICTURES}{E_(image)}" target="_blank" rel="noopener">no ship at its AIS position</a>' if image else 'no ship at its AIS position'
            own = [k for k, a in enumerate(s['as']) if m in a[3]]
            began = [k for k in own if (s['as'][k][2][0][0] or s['as'][k][2][0][1])['t'] <= t]      # the name it had then
            rows[(began or own)[-1 if began else 0]].append((t, f'<tr><td colspan="2" class="no">{crossed({"t": t})} · {says}</td></tr>'))
    trips = ''.join((f'<tr><td colspan="2"><b>{called(a)}</b> <i>{' · '.join(radio(a))}</i></td></tr>' if len(s['as']) > 1 else '')
                    + ''.join(h for _, h in sorted(r, reverse=True)) for a, r in zip(reversed(s['as']), reversed(rows)))
    before = list(dict.fromkeys(called(a) if a[0] != s['as'][-1][0] else E_(a[1] or 'no flag') for a in s['as'][:-1]))      # the name only when it was another
    return (f'<tr{" class=ch" if len(s["as"]) > 1 else ""}><td><details><summary><b>{called(s["as"][-1])}</b>{f"<small>before: {", ".join(before)}</small>" if before else ""}</summary>'
            f'<small>{numbers}</small><table><tr><th>In</th><th>Out</th></tr>{trips}</table></details></td>'
            f'<td>{f"""<a href="{E_(r["url"])}" rel="noopener">{E_(lists(r["sources"]))}</a>""" if r else ""}</td><td class="n">{s["n"]}</td><td>{way} {crossed(e)[:-6]}</td></tr>')


STYLE = (Path(__file__).resolve().parent.parent / 'web' / 'about.html').read_text().split('<style>')[1].split('</style>')[0].replace('fonts/', '../fonts/') + '''
main{max-width:900px} .acc{border-collapse:collapse;margin:22px 0 6px;font-size:17px} .acc td{padding:5px 0;font-variant-numeric:tabular-nums} .acc td+td{text-align:right;padding-left:48px;color:var(--fg)}
.acc th{text-align:left;font-weight:500;color:var(--muted);font-size:14px;padding:0 0 4px} .acc .t td{border-top:1px solid var(--muted);color:var(--fg);font-weight:600} input{width:100%;padding:10px 12px;background:var(--panel);border:1px solid var(--line);border-radius:4px;color:var(--fg);font:inherit;margin:22px 0 10px}
.all{width:100%;border-collapse:collapse;font-size:14px} .all th{text-align:left;font-weight:500;color:var(--muted);font-size:13px} .all th,.all td{padding:8px 16px 8px 0;border-bottom:1px solid var(--line);vertical-align:top;color:#cfd1d4}
.all b{font-weight:500} .all i{font-style:normal;font-weight:400;color:var(--muted)} .all small{display:block;font-size:13px;color:var(--muted)} .all .n{text-align:right;font-variant-numeric:tabular-nums;padding-right:28px} .all tr>td:last-child{white-space:nowrap;font-variant-numeric:tabular-nums;padding-right:0}
.all summary{cursor:pointer;list-style:none} .all summary::-webkit-details-marker{display:none} .all summary:hover b{color:var(--fg)} .all table{border-collapse:collapse;margin:8px 0 6px} .all table th,.all table td{border:0;padding:2px 26px 2px 0;font-size:13px;white-space:nowrap} .all table td[colspan]{padding-top:10px;white-space:normal} .all table td.no{padding-top:2px;color:var(--fg)}
main .ck{display:flex;gap:8px;align-items:center;margin:0 0 14px;cursor:pointer} main .ck input{width:auto;margin:0} #more{display:block;margin:16px 0 0;padding:0;background:none;border:0;color:var(--link,#8ab4f8);font:inherit;cursor:pointer} #more[hidden]{display:none}
@media(max-width:640px){main{padding:28px 16px 60px} .all>tbody>tr>*:nth-child(3){display:none} .all th,.all td{padding-right:10px} .all{font-size:13px} .all>tbody>tr>td:nth-child(2){font-size:12px} .all table{margin-right:-180px} .all table td,.all table th{padding-right:16px}}'''
FIND = '''const rows=[...document.querySelectorAll(".all>tbody>tr")].slice(1);let all=0;const show=()=>{const s=q.value.trim().toLowerCase(),hit=rows.filter(r=>(!ch.checked||r.className)&&r.textContent.toLowerCase().includes(s));
rows.forEach(r=>r.hidden=1);hit.slice(0,all?1e9:50).forEach(r=>r.hidden=0);more.hidden=all||hit.length<=50;more.textContent="Show all "+hit.length.toLocaleString("en");return hit};
q.oninput=ch.onchange=()=>{all=0;show()};more.onclick=()=>{all=1;show()};if(location.hash)q.value=decodeURIComponent(location.hash.slice(1));const hit=show();if(q.value&&hit.length==1)hit[0].querySelector("details").open=1'''


def shell(title: str, body: str, on: str = 'Kola') -> str:
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E_(title)} · Arctic Shadow Tracker</title><link rel="icon" href="../favicon.svg" type="image/svg+xml"><style>{STYLE}</style></head><body>{menu.top(on)}
<main>{body}</main></body></html>'''


def same_check(misses: list) -> None:
    """A picture the 100 m check (scripts/verify_watched.py) has also read: its count of other ships, so that every page says the same."""
    checks = {(r['mmsi'], r['time']): r.get('controls') or {} for r in kola.load(DATA / 'checks.json', [])}
    for x in misses:
        k = checks.get((x['mmsi'], x['t'])) or {}
        if k.get('ships'):
            x['found'], x['others'] = k['found'], k['ships']


def main() -> int:
    out = Path(sys.argv[1]) / 'kola'
    out.mkdir(parents=True, exist_ok=True)
    lines, state = kola.lines(), kola.load(kola.STORE / 'state.json', {})
    if not lines:
        print('No Kola log yet.')
        return 1
    since = kola.iso(max(datetime.now(timezone.utc) - timedelta(days=MAP_DAYS), kola.START))
    misses = {}
    for v in lines:
        for k in kola.marks(v):
            if k['mark'] == 'miss':
                misses.setdefault((v['mmsi'], k['t']), {**k, 'name': v['name'] or f"MMSI {v['mmsi']}", 'mmsi': v['mmsi'], 'length_m': v['length_m'], 'flag': v['flag']})
    misses = sorted(misses.values(), key=lambda x: x['t'], reverse=True)
    same_check(misses)
    strangers, waiting = unknown(since)
    strangers.sort(key=lambda x: x['t'], reverse=True)
    answers = {(v['mmsi'], r['time']): r['verdict'] == 'confirmed' for v in lines for r in v['looks'] if r['verdict'] == 'confirmed' or kola.V.counts(r)}
    there, acc, test = sum(answers.values()), kola.account(lines), state.get('test')
    rows = statement(lines, acc['not_out'])[::-1]
    coast = sorted((x for x in seen_inside(since) if x['heard'] == []), key=lambda x: x['t'], reverse=True)      # as on the rest of the map: not those with a ship on AIS there, nor those still waiting for the answer
    ships = past_the_border(lines, kola.load(TRACKS, {}), since)

    first = day(kola.iso(kola.START))
    tested = (f"Tested against Global Fishing Watch, which has AIS from more satellites, for {day(test['from'] + 'T00:00Z')} to {when(test['to'] + 'T00:00Z'):%-d %B %Y}: {test['ours']} of their {test['theirs']} passages "
              f"({test['percent']}%) are in this list. The aim was {kola.TEST[2]}%." if test else
              f"From {kola.TEST_FROM:%-d %B} the list is compared with Global Fishing Watch's for {when(kola.TEST[0] + 'T00:00Z'):%-d %B} to {when(kola.TEST[1] + 'T00:00Z') - timedelta(days=1):%-d %B}. The aim is {kola.TEST[2]}% of their passages.")
    before = kola.load(BEFORE, {'lines': []})['lines']
    fleet, empty = records(before + lines), empty_pictures(misses)
    b = [f"<h1>Kola in and out</h1><p>Cargo ships and tankers past a line along the Norwegian-Russian border at sea, since {when(kola.began((before + lines)[0])):%-d %B %Y}.</p>",
         f"<table class=\"acc\"><tr><th colspan=\"2\">Since {kola.START:%-d %B %Y}</th></tr><tr><td>Went in</td><td>{acc['in']}</td></tr><tr><td>Came out again</td><td>−{acc['out'] - acc['before']}</td></tr>"
         f"<tr class=\"t\"><td>Still inside</td><td>{len(acc['not_out'])}</td></tr></table>"
         f"<p class=\"note\">Another {acc['before']} came out that were there before {first}.</p>"
         f"<p>Satellite radar looked for these ships {len(answers)} times. {there} times the ship was where its AIS said it was.{f' The other {len(answers) - there} are <a href="../#kola">on the map</a>.' if len(answers) - there == len(misses) > 0 else ''}</p>",
         f"<h2>{len(fleet):,} ships since {when(kola.began((before + lines)[0])):%Y}</h2><p>Name and flag are what the ship sent at the time. Click a ship to see every time it went in or out.</p>",
         '<input id="q" placeholder="Ship, earlier name, flag, IMO or MMSI" aria-label="Search"><label class="ck"><input type="checkbox" id="ch"> Only ships that changed name or flag</label>',
         '<table class="all"><tr><th>Ship</th><th>Lists</th><th class="n">Passages</th><th>Latest</th></tr>', *(ship_row(s, empty) for s in fleet)]
    b.append(f'</table><button id="more" hidden></button><p class="note" style="margin-top:18px">"by": not heard crossing, only on the other side by then. '
             f'Before {first} some passages are missing: that data has few ships heard by satellite, and nothing from November 2026.</p>'
             f'<p class="note">Lists: sanctions lists, per <a href="https://www.opensanctions.org">OpenSanctions</a>. "Ukraine" is its War &amp; Sanctions list, which is not a sanction. {tested}</p>'
             f'<p class="note"><a href="kola.csv">The list as a file</a>. Times in UTC. Updated {stamp(when(state["updated"]))}.</p><script>{FIND}</script>')
    (out / 'index.html').write_text(shell('Kola in and out', ''.join(b)), encoding='utf-8')
    (out / 'marks.json').write_text(json.dumps({'updated': state['updated'], 'days': MAP_DAYS, 'since': kola.iso(kola.START), 'line': [[y, round(kola.line(y), 3)] for y in (70.42, 70.773, 71.104, 71.599, 71.928, 72.419, 72.744, 73.069, 73.384, 73.686)], 'inside_nm': WEST_NM, 'answers': len(answers), 'there': there,
                                                **{k: acc[k] for k in ('in', 'out', 'before')}, 'crossings': [[t, way, lat, round(kola.line(lat), 3)] for t, way, lat in acc['crossings']], 'not_out': len(acc['not_out']), 'latest': rows[:6],
                                                'ships': ships,
                                                'coast': [{**{k: x for k, x in m.items() if k != 't'}, 'time': m['t']} for m in coast],
                                                'unknown': [{**{k: x for k, x in m.items() if k != 't'}, 'time': m['t']} for m in strangers],
                                                'misses': [{**{k: x for k, x in m.items() if k not in ('t', 'mark')}, 'time': m['t']} for m in misses]}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    with open(out / 'kola.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['name', 'imo', 'mmsi', 'flag', 'lists', 'length_m', 'in_utc', 'out_utc', 'radar_there', 'radar_not_there', 'destination', 'draught_m'])
        for v in before + lines:
            looks = v.get('looks', [])
            w.writerow([v['name'], imo(v), v['mmsi'], MMSI_COUNTRY_MAP.get(v['mmsi'][:3]), lists(record(v).get('sources')), v['length_m'], v['in'] and v['in']['t'], v['out'] and v['out']['t'], sum(r['verdict'] == 'confirmed' for r in looks),
                        sum(kola.V.counts(r) for r in looks), v.get('destination'), v.get('draught')])
    print(f'Kola page: {len(lines)} passages, {len(misses)} misses, {len(strangers)} ships not on AIS ({waiting} waiting), {len(coast)} ships seen along the coast with none heard on AIS near them, {sum(len(x['points']) for x in ships)} positions past the line')
    return 0


if __name__ == '__main__':
    sys.exit(main())
