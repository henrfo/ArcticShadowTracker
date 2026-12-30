#!/usr/bin/env python3
"""
The Kola page: what radar and AIS disagree about on a map, and every passage in a list (scripts/kola.py keeps it).

    python scripts/kola_page.py site/        # site/kola/index.html, marks.json (for the front page's map) and kola.csv

Run after scripts/ships.py: a ship's name links to its page when it has one. The page shows data and says nothing about what it
means. No text is written for a single ship.
"""

import csv
import html
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shapely.geometry import box, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kola  # noqa: E402
from pages import IMAGES, nm  # noqa: E402
from scan import FAR_AREAS, left_over  # noqa: E402
from ships import LAND, SORT, shell, stamp, table, when  # noqa: E402

DATA = kola.DATA
MAP_DAYS = 30                          # the map and the pictures; the list has everything
AREAS = ('varanger', 'north_cape', *FAR_AREAS)        # the sea scan's areas along the way in and out
MIN_M = 60                             # ships not on AIS: this long at 10 m, or more
VIEW = (20.5, 37.5, 69.35, 72.75)      # west, east, south, north; wider when a mark lies outside
WIDTH = 1060
PLACES = (('NORWAY', 69.62, 24.2), ('RUSSIA', 69.44, 31.2), ('North Cape', 70.93, 25.2), ('Vardø', 70.33, 30.2))
KEY = (('miss', 'On AIS here, no ship on satellite radar'), ('unknown', 'Ship on satellite radar, not on AIS'))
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
                    out.append({'t': p['time'], 'lat': o['lat'], 'lon': o['lon'], 'length_m': c['length_m'], 'image': c['image']})
    return out, waiting


def size(length, about: bool = False) -> str:
    return f" ({'~' if about else ''}{length} m)" if length else ''


def day(t: str) -> str:
    return f'{when(t):%-d %b}'


# ---------- the map ----------
def draw(marks: list) -> str:
    """marks: [{'kind': 'miss' | 'unknown' | 'other', 'lat', 'lon', 'name', 'when'}]. Rings and dots, each with its name beside it; no label
    covers a mark, the key or another label. Marks of one kind on the same spot are drawn once, with the names under each other."""
    west, east, south, north = VIEW
    if marks:
        west, east = min(west, min(m['lon'] for m in marks) - 1), max(east, max(m['lon'] for m in marks) + 1)
        south, north = min(south, min(m['lat'] for m in marks) - .3), max(north, max(m['lat'] for m in marks) + .3)
    k = math.cos(math.radians((south + north) / 2))
    s = WIDTH / ((east - west) * k)
    height = round((north - south) * s)
    xy = lambda la, lo: ((lo - west) * k * s, (north - la) * s)
    if not LAND:
        LAND.extend(shape(f['geometry']).buffer(0) for f in json.loads((DATA / 'ne_50m_land.geojson').read_text())['features'])
    out, view = [], box(west - 1, south - 1, east + 1, north + 1)
    for g in LAND:
        if g.intersects(view):
            g = g.intersection(view)
            out += ['<path class="land" d="M' + 'L'.join('%.1f %.1f' % xy(la, lo) for lo, la in p.exterior.coords) + 'Z"/>'
                    for p in getattr(g, 'geoms', [g]) if p.geom_type == 'Polygon']
    x = xy(0, kola.GATE)[0]
    out.append(f'<line class="gate" x1="{x:.0f}" x2="{x:.0f}" y1="0" y2="{xy(70.42, 0)[1]:.0f}"/><text class="q" x="{x + 8:.0f}" y="20">{kola.GATE}°E</text>')
    for name, la, lo in PLACES:
        if west < lo < east and south < la < north:
            out.append('<text class="q place" x="%.0f" y="%.0f">%s</text>' % (*xy(la, lo), name))
    spots = []
    for m in marks:
        x, y = xy(m['lat'], m['lon'])
        same = next((g for g in spots if g[2] == m['kind'] and math.hypot(g[0] - x, g[1] - y) < 13), None)
        if same:
            same[3].append((m['name'], m['when']))
        else:
            spots.append([x, y, m['kind'], [(m['name'], m['when'])]])
    taken = [(x - 13, y - 13, x + 13, y + 13) for x, y, _, _ in spots] + [(0, 0, 332, 66)]
    for x, y, kind, names in sorted(spots, key=lambda g: -g[0]):
        w, h = max(7.9 * len(a) + 6.9 * len(b) + 14 for a, b in names), 19 * len(names)
        spot = None
        for dy in (0, -20, 20, -32, 32, -46, 46, -64, 64, -84, 84, -110, 110):
            for left in (False, True):
                q = (x - 14 - w, y + dy - h / 2, x - 14, y + dy + h / 2) if left else (x + 14, y + dy - h / 2, x + 14 + w, y + dy + h / 2)
                if q[0] > 4 and q[2] < WIDTH - 4 and q[1] > 4 and q[3] < height - 4 and not any(
                        q[0] < u[2] and u[0] < q[2] and q[1] < u[3] and u[1] < q[3] for u in taken):
                    spot = (q, dy, left)
                    break
            if spot:
                break
        if spot:
            q, dy, left = spot
            taken.append(q)
            if dy:
                out.append(f'<line class="lead" x1="{x + (-6 if left else 6):.1f}" y1="{y + (6 if dy > 0 else -6):.1f}" x2="{x + (-13 if left else 13):.1f}" y2="{y + dy:.1f}"/>')
            for n, (a, b) in enumerate(names):
                out.append(f'<text x="{q[2] - 2 if left else q[0] + 1:.1f}" y="{q[1] + 14 + 19 * n:.1f}"{" text-anchor=end" if left else ""}>{E_(a)}<tspan class="q" dx="7">{E_(b)}</tspan></text>')
        out.append(sign(kind, x, y) + f'<title>{E_(", ".join(" ".join(n) for n in names))}</title></g>')
    legend = ''.join(sign(kind, 24, 22 + 23 * i) + f'</g><text x="42" y="{27 + 23 * i}">{t}</text>' for i, (kind, t) in enumerate(KEY))
    return (f'<svg class="map" viewBox="0 0 {WIDTH} {height}" role="img" aria-label="Map of the marks listed below">{"".join(out)}'
            f'<g class="key"><rect class="back" x="8" y="6" width="316" height="56" rx="5"/>{legend}</g></svg>')


def sign(kind: str, x: float, y: float) -> str:
    """A ring where a ship should have been, a filled mark where there was one."""
    if kind == 'unknown':
        return f'<g><rect class="unknown" x="{x - 5:.1f}" y="{y - 5:.1f}" width="10" height="10" transform="rotate(45 {x:.1f} {y:.1f})"/>'
    return f'<g><circle class="{kind}" cx="{x:.1f}" cy="{y:.1f}" r="7"/>'


# ---------- the page ----------
STYLE = '''<style>main{max-width:1240px} .map{background:#0f1011} .map text{fill:#e4e5e6;font-size:14px;paint-order:stroke;stroke:#0f1011;stroke-width:4px;stroke-linejoin:round}
.map .q{fill:#8a8e93} .land{fill:#25272a} .place{font-size:11px !important;letter-spacing:.06em} .gate{stroke:#5b5f65;stroke-dasharray:3 6} .lead{stroke:#8a8e93} circle.miss,circle.other{fill:#0f1011;fill-opacity:.6;stroke:#eceef0;stroke-width:2} circle.other{stroke-dasharray:2 3}
.unknown{fill:#eceef0} .key .back{fill:#18191b;stroke:#25272a} .key text{stroke:none} .c{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:20px 16px}
.c figcaption b{color:var(--fg);display:block} td{white-space:nowrap} .big{color:var(--fg);font-size:16px} .note{max-width:900px}
.keys{display:none} .keys svg{width:14px;height:14px;display:inline-block;border:0;vertical-align:-2px;margin-right:8px}
@media(max-width:700px){.keys{display:block} .key{display:none} .scroll{overflow-x:auto} .scroll .map{width:820px;max-width:none} .c{grid-template-columns:repeat(2,1fr)}}</style>'''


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
    return f"Not heard for {k['hours']:.0f} h on the way past" if k['mark'] == 'silent' else f"Its AIS position moved {nm(k['km'])} in {k['minutes']} min"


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
    there, no = sum(answers.values()), len(answers) - sum(answers.values())
    test = state.get('test')
    tested = (f"Tested: for {day(test['from'] + 'T00:00Z')} to {when(test['to'] + 'T00:00Z'):%-d %B %Y} Global Fishing Watch, with AIS from more satellites, has {test['theirs']} passages. "
              f"{test['ours']} of them ({test['percent']}%) are in this list." if test else
              f"Being tested since {when(kola.TEST[0] + 'T00:00Z'):%-d %B}: from {kola.TEST_FROM:%-d %B} the list is compared with Global Fishing Watch, which has AIS from more satellites.")
    b = [STYLE, '<h1>Kola, in and out</h1>',
         f'<p>Every cargo ship and tanker in or out past {kola.GATE}°E, off the Kola coast, since {kola.START:%-d %B %Y}, and whether satellite radar found it where its AIS said it was.</p>',
         f"<p class=\"big\">{len(lines)} passages, {len({v['mmsi'] for v in lines})} ships. Satellite radar checked {len(answers)} times: the ship was there {there} times, and not there {no} times.</p>",
         f'<p class="note">{tested}</p>',
         '<p class="keys note">' + '<br>'.join(f'<svg viewBox="0 0 20 20">{sign(k, 10, 10)}</g></svg>{t}' for k, t in KEY) + '</p><div class="scroll">' + draw([{'kind': 'miss', 'lat': m['lat'], 'lon': m['lon'], 'name': m['name'] + size(m['length_m']), 'when': day(m['t'])} for m in misses]
                                       + [{'kind': 'unknown', 'lat': s['lat'], 'lon': s['lon'], 'name': f"~{s['length_m']} m", 'when': day(s['t'])} for s in strangers]
                                       + [{'kind': 'other', 'lat': k['lat'], 'lon': k['lon'], 'name': k['name'] + size(k['length_m']), 'when': day(k['t'])} for k in noted if 'lat' in k]) + '</div>',
         f'<p class="note">The last {MAP_DAYS} days. Lengths marked ~ are measured in the picture.'
         + (f" {waiting} more ship{'s' if waiting > 1 else ''} not on AIS here {'wait' if waiting > 1 else 'waits'} for Global Fishing Watch's answer, about five days after the image, and {'are' if waiting > 1 else 'is'} not shown." if waiting else '') + '</p>']
    if misses:
        b.append('<h2>On AIS here, no ship on satellite radar</h2><div class="c">' + ''.join(
            figure(m['image'], m['name'] + size(m['length_m']), m['t'], f"{m['flag']} flag. No ship within {nm(kola.V.MATCH_KM)} of its AIS position. In the same image radar found {m['found']} of "
                   f"{m['others']} other ships checked.", True) for m in misses) + '</div><p class="note">Centred on the AIS position, 22 km from top to bottom; the circle is about 3 km wide.</p>')
    if strangers:
        b.append('<h2>Ship on satellite radar, not on AIS</h2><div class="c">' + ''.join(
            figure(s['image'], f"Unknown ship (~{s['length_m']} m)", s['t'], 'Global Fishing Watch has no AIS for it either.', False) for s in strangers)
            + '</div><p class="note">Centred on the ship, 4 km from top to bottom. Radar does not show whose ship it is, and warships need not carry AIS.</p>')
    b.append('<h2>Every passage</h2><input id="q" placeholder="Ship, flag, IMO, MMSI or destination" aria-label="Search the passages">')
    rows = []
    for v in sorted(lines, key=kola.began, reverse=True):
        name = E_(v['name'] or f"MMSI {v['mmsi']}")
        rows.append([(f'<a href="../ship/{v["mmsi"]}.html">{name}</a>' if v['mmsi'] in pages else name) + f'<span hidden> {v["mmsi"]}</span>', E_(v['flag']), v['imo'] or '',
                     v['length_m'] or '', stamp(when(v['in']['t'])) if v['in'] else '', stamp(when(v['out']['t'])) if v['out'] else '', found(v),
                     E_(v.get('destination') or ''), v.get('draught') or '', E_('. '.join(other(k) for k in kola.marks(v) if k['mark'] != 'miss'))])
    head = ['Ship', 'Flag', 'IMO', 'Length m', 'In', 'Out', 'Found by radar', 'Destination it gave', 'Draught m', 'Noted']
    if not any(r[-1] for r in rows):
        head, rows = head[:-1], [r[:-1] for r in rows]
    b.append(table(head, rows))
    b.append(f'<p class="note">In: heard west of {kola.WEST}°E, then east of {kola.EAST}°E. Out: the other way. A ship that sails back and forth has a line for each time. A ship already east of {kola.GATE}°E on {kola.START:%-d %B} has no time in. "3 of 4": radar found the ship at its AIS '
             'position in 3 of the 4 images that could tell, from three days before it went in to three days after it came out. Ships under 100 m are not checked. Destination, draught and length are what the '
             f'ship itself says on AIS. <a href="kola.csv">The list as a file</a>. Updated {stamp(when(state["updated"]))} UTC.</p>'
             '<h2>Sources</h2><p class="note">AIS: Norwegian Coastal Administration (BarentsWatch, Kystdatahuset), NLOD. Radar: Sentinel-1, contains modified Copernicus Sentinel data from 2026 on. '
             'Second AIS source: <a href="https://globalfishingwatch.org">Global Fishing Watch</a>. Times in UTC. <a href="../methodology.html#kola">How the list is made</a>.</p>'
             f'<script>{SORT}if(location.hash){{q.value=decodeURIComponent(location.hash.slice(1));q.oninput()}}const w=document.querySelector(".scroll");w.scrollLeft=w.scrollWidth</script>')
    (out / 'index.html').write_text(shell('Kola, in and out', ''.join(b)), encoding='utf-8')
    (out / 'marks.json').write_text(json.dumps({'updated': state['updated'], 'days': MAP_DAYS, 'passages': len(lines), 'answers': len(answers), 'there': there,
                                                'misses': [{**{k: x for k, x in m.items() if k not in ('t', 'mark')}, 'time': m['t']} for m in misses]}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    with open(out / 'kola.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['name', 'imo', 'mmsi', 'flag', 'length_m', 'in_utc', 'out_utc', 'radar_there', 'radar_not_there', 'destination', 'draught_m'])
        for v in lines:
            w.writerow([v['name'], v['imo'], v['mmsi'], v['flag'], v['length_m'], v['in'] and v['in']['t'], v['out'] and v['out']['t'], sum(r['verdict'] == 'confirmed' for r in v['looks']),
                        sum(kola.V.counts(r) for r in v['looks']), v.get('destination'), v.get('draught')])
    print(f'Kola page: {len(lines)} passages, {len(misses)} misses, {len(strangers)} ships not on AIS ({waiting} waiting)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
