#!/usr/bin/env python3
"""
One page per watched ship: where its AIS said it was, when it was not heard, and what radar saw at that position.

    python scripts/ships.py site/        # site/ship/<mmsi>.html, index.html, and pages.json (which ships have a page)

Everything comes from the archive (data/archive), the radar checks, cases.json and news.json. The pages show data and
say nothing about what it means. No text is written for a single ship. HOLD_SHIPS (environment, MMSIs separated by commas):
ships that get no page for now.
"""

import gzip
import html
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shapely.geometry import box, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parent.parent))
from pages import IMAGES, utc  # noqa: E402
from src.confirmed import confirmed  # noqa: E402
from src.watchlist import listed, lists, load_shadow_fleet  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / 'data'
EARLIER = DATA / 'archive' / '2026-before-archive.json.gz'
ARCHIVE_FROM = datetime(2026, 12, 16, tzinfo=timezone.utc)
LISTED = load_shadow_fleet()     # {IMO number: its row in the sanctions and shadow-fleet lists}
SILENT_H = 24                    # silences at least this long are listed and break the line on the map
WIDTH = 1000
RESULT = {'confirmed': '{km} km away', 'not_found': 'None', 'unclear': 'Cannot tell', 'no_coverage': 'Outside the image',
          'failed': 'Image not read'}
E_ = html.escape


def when(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace('Z', '+00:00'))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def stamp(t: datetime) -> str:
    return f'{t:%Y-%m-%d %H:%M}'


def place(la: float, lo: float) -> str:
    return f"{abs(la):.2f}{'N' if la >= 0 else 'S'} {abs(lo):.2f}{'E' if lo >= 0 else 'W'}"


def load() -> tuple:
    """({mmsi: {time: (lat, lon)}}, {mmsi: {time: radar check}}). Only positions that count (src/confirmed.py)."""
    heard, checks = {}, {}
    for f in sorted((DATA / 'archive').glob('20*/*.json')):
        d = json.loads(f.read_text())
        for m, s in (d.get('ships') or {}).items():
            mine = heard.setdefault(m, {})
            for p in s['positions']:
                mine[when(f"{f.stem}T{p[0]}:00Z")] = tuple(p[1:])
            for g in s['gaps']:          # both ends of a silence, to the second
                mine.setdefault(when(g[0]), (*g[1], None, None, g[2]))
                if g[3]:
                    mine.setdefault(when(g[3]), (*g[4], None, None, g[5]))
        for r in d.get('radar_checks') or []:
            checks.setdefault(r['mmsi'], {})[r['time']] = r
    for r in json.loads((DATA / 'checks.json').read_text()):
        checks.setdefault(r['mmsi'], {})[r['time']] = r
    for m, s in json.loads((DATA / 'verified.json').read_text()).items():
        for r in s['checks']:
            checks.setdefault(m, {})[r['time']] = {**checks.get(m, {}).get(r['time'], {}), **r}
    for m, rows in json.loads(gzip.decompress(EARLIER.read_bytes())).items():
        for t, la, lo in rows:
            heard.setdefault(m, {})[when(t)] = (la, lo, None, None, 'terra')
    fixes = {m: {p[6]: (p[1], p[2]) for p in confirmed([(t.timestamp() / 60, *v, t) for t, v in mine.items()])} for m, mine in heard.items()}
    return fixes, checks


def stretches(fixes: dict) -> list:
    """The ship's positions cut where it was not heard for SILENT_H hours or more."""
    out = []
    for t in sorted(fixes):
        if not out or t - out[-1][-1][0] >= timedelta(hours=SILENT_H):
            out.append([])
        out[-1].append((t, *fixes[t]))
    return out


LAND = []


def chart(parts: list, checks: list) -> str:
    """The positions on a map fitted to them. Dots: ship on radar at the AIS position; rings: none there."""
    if not LAND:
        LAND.extend(shape(f['geometry']).buffer(0) for f in json.loads((DATA / 'ne_50m_land.geojson').read_text())['features'])
    pts = [(p[1], p[2]) for s in parts for p in s] + [(c['ais']['lat'], c['ais']['lon']) for c in checks]
    la0, la1 = min(p[0] for p in pts), max(p[0] for p in pts)
    lo0, lo1 = min(p[1] for p in pts), max(p[1] for p in pts)
    my = lambda la: math.degrees(math.log(math.tan(math.pi / 4 + math.radians(la) / 2)))
    back = lambda y: math.degrees(2 * math.atan(math.exp(math.radians(y))) - math.pi / 2)
    x0, x1, y0, y1 = lo0, lo1, my(la0), my(la1)
    w = max((x1 - x0) * 1.16, (y1 - y0) * 1.16 / .62, 6)
    h = min(max((y1 - y0) * 1.16, w * .42), w * .62)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    x0, y1, k = cx - w / 2, cy + h / 2, WIDTH / w
    xy = lambda la, lo: (round((lo - x0) * k, 1), round((y1 - my(la)) * k, 1))
    height = round(h * k)
    view = box(x0 - 1, back(y1 - h) - 1, x0 + w + 1, back(y1) + 1)
    s = [f'<svg viewBox="0 0 {WIDTH} {height}" role="img" aria-label="Map of the AIS positions"><rect width="{WIDTH}" height="{height}" fill="#0f1011"/>']
    for g in LAND:
        if g.intersects(view):
            g = g.intersection(view).simplify(w / 1500)
            for p in getattr(g, 'geoms', [g]):
                if p.geom_type == 'Polygon':
                    s.append('<path fill="#25272a" d="M' + 'L'.join('%s %s' % xy(la, lo) for lo, la in p.exterior.coords) + 'Z"/>')
    for a, b in zip(parts, parts[1:]):
        (xa, ya), (xb, yb) = xy(*a[-1][1:]), xy(*b[0][1:])
        s.append(f'<path d="M{xa} {ya}L{xb} {yb}" stroke="#5b5f65" stroke-width="1" stroke-dasharray="2 5" fill="none"/>')
    for p in parts:
        s.append('<path d="M' + 'L'.join('%s %s' % xy(la, lo) for _, la, lo in p) + '" stroke="#a78bfa" stroke-width="1.6" fill="none" stroke-linejoin="round"/>')
    for c in checks:
        x, y = xy(c['ais']['lat'], c['ais']['lon'])
        s.append(f'<circle cx="{x}" cy="{y}" r="{6 if c["verdict"] == "not_found" else 3.5}" fill="{"#0f1011" if c["verdict"] == "not_found" else "#e4e5e6"}" '
                 f'stroke="#e4e5e6" stroke-width="1.6"><title>{E_(utc(c["time"]))}</title></circle>')
    return ''.join(s) + '</svg>'


STYLE = (BASE / 'web' / 'methodology.html').read_text().split('<style>')[1].split('</style>')[0].replace('fonts/', '../fonts/')
EXTRA = '''main{max-width:900px} svg{width:100%;height:auto;display:block;border:1px solid var(--line);border-radius:6px}
.p{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:14px} figure{margin:0} figure div{position:relative}
figure img{width:100%;display:block;border-radius:4px;aspect-ratio:1;object-fit:cover} figure i{position:absolute;left:43%;top:43%;width:14%;height:14%;border:1px solid #cfd1d4;border-radius:50%} figcaption{font-size:13.5px;color:var(--muted);margin-top:8px} figcaption b{display:block;color:var(--fg)}
th button{all:unset;cursor:pointer;white-space:nowrap} th button:hover,th[aria-sort] button{color:var(--fg)} th button:focus-visible{outline:1px solid var(--fg);outline-offset:3px}
th button:after{content:"\\2193";margin-left:5px;visibility:hidden} th[aria-sort] button:after{visibility:visible} th[aria-sort=ascending] button:after{content:"\\2191"}
.t{overflow-x:auto} input{width:100%;padding:10px 12px;background:var(--panel);border:1px solid var(--line);border-radius:4px;color:var(--fg);font:inherit;margin:0 0 14px}
@media(max-width:620px){.p{grid-template-columns:1fr}}'''

# The list of ships: search, and a click on a column sorts by it. Numbers and dates start with the highest, names with A; a second
# click turns it round. Empty cells stay last.
SORT = '''const body=document.querySelector("tbody"),rows=[...body.rows].slice(1),heads=[...body.rows[0].cells];
q.oninput=()=>rows.forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(q.value.toLowerCase()));
const val=(r,i)=>(r.cells[i].querySelector("a")||r.cells[i]).textContent;
heads.forEach((h,i)=>{const b=document.createElement("button");b.textContent=h.textContent;h.replaceChildren(b);
b.onclick=()=>{const text=i<2,was=h.getAttribute("aria-sort"),up=was?was=="descending":text;
heads.forEach(x=>x.removeAttribute("aria-sort"));h.setAttribute("aria-sort",up?"ascending":"descending");
rows.sort((x,y)=>{const a=val(x,i),b=val(y,i);return !a||!b?!a-!b:(up?1:-1)*a.localeCompare(b,"en",{numeric:true})});body.append(...rows)}});'''


def table(head: list, rows: list) -> str:
    return ('<div class="t"><table><tr>' + ''.join(f'<th>{h}</th>' for h in head) + '</tr>'
            + ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows) + '</table></div>')


def shell(title: str, body: str) -> str:
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E_(title)}</title><style>{STYLE}{EXTRA}</style></head><body><header><a href="../">Arctic Shadow Tracker</a><nav><a href="../">Map</a><a href="../kola/">Kola</a><a href="../ship/">Ships</a><a href="../methodology.html">Method</a></nav></header>
<main>{body}</main></body></html>'''


def last(s: dict, k: str):
    return s[k][-1][0] if s.get(k) else None


def record_of(s: dict) -> dict:
    """The ship's row in the lists (src/shadow_fleet.json) by any IMO number it has sent; {} when it is on none."""
    return next((LISTED[str(x[0])] for x in reversed(s.get('imo') or []) if str(x[0]) in LISTED), {})


def lists_link(r: dict, words=lists) -> str:
    return f'<a href="{E_(r["url"])}" rel="noopener">{E_(words(r["sources"]))}</a>' if r else ''


def page(m: str, s: dict, parts: list, checks: list, cases: list, news: list) -> str:
    name = last(s, 'name') or f'MMSI {m}'
    facts = [(last(s, 'ship_type') or '').replace('Not available', 'Type not given').replace(', no additional info', ''), f"{last(s, 'length_m')} m" if last(s, 'length_m') else None,
             f"IMO {last(s, 'imo')}" if last(s, 'imo') else None, f"MMSI {m} ({s.get('flag')})"]
    said = lists_link(record_of(s), listed)
    b = [f"<h1>{E_(name)}</h1><p>{E_('. '.join(str(f) for f in facts if f))}.{' ' + said.replace('>s', '>S', 1).replace('>on', '>On', 1) + '.' if said else ''}</p>"]
    changed = [(k, s[k]) for k in ('name', 'imo') if len(s.get(k) or []) > 1]
    if changed:
        b.append(table(['Broadcast', 'From', 'To'], [[f"{'Name' if k == 'name' else 'IMO'} {E_(str(v[0]))}", v[1], v[2]] for k, vs in changed for v in vs]))
    if checks:
        b.append('<h2>Radar at its AIS position</h2>')
        pics = [c for c in checks if c.get('image')][-6:]
        if pics:
            b.append('<div class="p">' + ''.join(
                f'<figure><div><img loading="lazy" src="{IMAGES}{c["image"]}" alt="Radar image"><i></i></div><figcaption><b>{stamp(when(c["time"]))}</b>'
                f'{"No ship at the AIS position." if c["verdict"] == "not_found" else "Ship on radar: " + RESULT[c["verdict"]].format(km=c.get("km")) + "."}</figcaption></figure>' for c in pics) + '</div>'
                '<p class="note">Centred on the AIS position, 22 km from top to bottom; the circle is about 3 km wide.</p>')
        b.append(table(['Image', 'AIS position', 'Ship on radar', 'Other ships on AIS found in the same image'],
                       [[stamp(when(c['time'])), place(c['ais']['lat'], c['ais']['lon']), RESULT[c['verdict']].format(km=c.get('km')),
                         f"{c['controls']['found']} of {c['controls']['ships']}" if (c.get('controls') or {}).get('ships') else ''] for c in reversed(checks)]))
    if parts:
        b.append('<h2>Where its AIS said it was</h2>' + chart(parts, [c for c in checks if c['verdict'] in ('confirmed', 'not_found')])
                 + f'<p class="note">{stamp(parts[0][0][0])} to {stamp(parts[-1][-1][0])}. Dotted: not heard for {SILENT_H} hours or more. '
                 + ('Dots: ship on radar at the AIS position. Rings: no ship on radar there.' if checks else '') + '</p>')
        b.append('<h2>When it was heard</h2>' + table(['From', 'To', 'Then not heard for'], [
            [f'{stamp(p[0][0])} · {place(*p[0][1:])}', f'{stamp(p[-1][0])} · {place(*p[-1][1:])}',
             f'{(parts[i + 1][0][0] - p[-1][0]).total_seconds() / 86400:.1f} days' if i + 1 < len(parts) else '']
            for i, p in reversed(list(enumerate(parts)))])
            + '<p class="note">Norwegian AIS data. '
            + ('Before 16 December 2026 from land stations only, with no data for November; since then also from satellites. '
               if parts[0][0][0] < ARCHIVE_FROM else '') + 'A ship out of range is not heard. The archive is written three days after each day ends.</p>')
    if cases:
        b.append('<h2>Entries on this site</h2>' + table(['Entry', 'From', 'Status'], [
            [f'<a href="../#case={c["ref"]}">{c["ref"]}</a>', utc(c['since']), c['status'].replace('_', ' ')] for c in cases]))
    if news:
        b.append('<h2>Named in the news</h2>' + table(['Date', 'Outlet'], [
            [n['date'], f'<a href="{E_(u)}" rel="noopener">{E_(n["outlet"])}</a>'] for u, n in news]))
    b.append('<h2>Sources</h2><p class="note">AIS: Norwegian Coastal Administration (BarentsWatch, Kystdatahuset), NLOD. Radar: contains modified Copernicus '
             'Sentinel data from 2026 on. Sanctions lists: OpenSanctions, CC BY-NC 4.0. Times in UTC.</p>')
    return shell(name, ''.join(b))


def main() -> int:
    out = Path(sys.argv[1]) / 'ship'
    out.mkdir(parents=True, exist_ok=True)
    held = set(re.findall(r'\d{9}', os.getenv('HOLD_SHIPS', '')))
    fixes, checks = load()
    record = json.loads((DATA / 'archive' / 'ships.json').read_text())
    cases = [c for c in json.loads((DATA / 'cases.json').read_text())['cases'] if c.get('ref')]
    read = json.loads((DATA / 'news.json').read_text()) if (DATA / 'news.json').exists() else {}
    news, read_at = read.get('articles', {}), read.get('updated')
    for c in cases:                      # a ship with an entry here that is on no watch list
        if c.get('mmsi') and str(c['mmsi']) not in record:
            days = [c['since'][:10], (c.get('end') or c['since'])[:10]]
            record[str(c['mmsi'])] = {'first': days[0], 'last': days[1], 'flag': c.get('country'), 'watch': [[c.get('watch') or 'other', *days]],
                                      **{k: [[c[k], *days]] for k in ('name', 'imo', 'ship_type', 'length_m') if c.get(k)}}
            for x in c.get('satellite_checks') or []:
                checks.setdefault(str(c['mmsi']), {}).setdefault(x['time'], x)
    rows = []
    for m, s in record.items():
        if not isinstance(s, dict) or not s.get('watch') or m in held:
            continue
        parts = stretches(fixes.get(m, {}))
        mine = [c for _, c in sorted(checks.get(m, {}).items()) if c['verdict'] != 'failed']
        named = sorted(((u, n) for u, n in news.items() if m in n['ships']), key=lambda x: x[1]['date'], reverse=True)
        own = [c for c in cases if str(c.get('mmsi')) == m]
        if not (parts or mine or own):                # none of its positions count: nothing to show
            continue
        (out / f'{m}.html').write_text(page(m, s, parts, mine, own, named), encoding='utf-8')
        rows.append((sum(c['verdict'] == 'not_found' for c in mine), last(s, 'name') or m, m, s, len(mine), len(named),
                     max([s['last']] + [c['time'][:10] for c in mine])))
    rows.sort(key=lambda r: (-r[0], r[1]))
    body = ('<h1>Ships</h1><p>Ships on sanctions lists or Ukraine\'s War &amp; Sanctions list, Russian and Chinese ships, and tankers under some other flags, on Norwegian AIS since 4 December 2026. A ship is here when its positions <a href="../methodology.html#positions">fit together</a>.</p><input id="q" placeholder="Name, flag, IMO or MMSI" aria-label="Search">'
            + table(['Ship', 'Flag', 'Lists', 'Last heard', 'Radar checks', 'No ship on radar', 'News'], [
                [f'<a href="{m}.html">{E_(n)}</a><span hidden>{m} {last(s, "imo") or ""}</span>', E_(s.get('flag') or ''), lists_link(record_of(s)), seen, c or '', no or '', w or '']
                for no, n, m, s, c, w, seen in rows])
            + f'<script>{SORT}</script>')
    (out / 'index.html').write_text(shell('Ships', body), encoding='utf-8')
    (out / 'pages.json').write_text(json.dumps({'built': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'news': read_at,
                                                'ships': [r[2] for r in rows]}))
    print(f'{len(rows)} ship pages, {sum(r[0] > 0 for r in rows)} with an image without the ship, {sum(r[5] > 0 for r in rows)} named in the news')
    return 0


if __name__ == '__main__':
    sys.exit(main())
