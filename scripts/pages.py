#!/usr/bin/env python3
"""
One page per finding, its link-preview image, and a feed of findings, for the published site.

    python scripts/pages.py site/     # site/finding/<ref>.html, site/finding/<ref>.png, site/feed.xml

Run by the AIS job when it builds the site, so the pages follow cases.json every 15 minutes. A finding is radar
contradicting AIS (as on the page): no ship at the AIS position, a ship that is not on AIS, or a radar image of a
ship during its AIS gap. Radar pictures are read from the radar-images branch.
"""

import html
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

sys.path.append(str(Path(__file__).resolve().parent.parent))
from src import menu  # noqa: E402

BASE = Path(__file__).resolve().parent.parent
EVIDENCE = Path(__file__).resolve().parent.parent / 'data' / 'evidence'
PAGE = 'https://arcticshadowtracker.eu'
IMAGES = 'https://raw.githubusercontent.com/henrfo/ArcticShadowTracker/radar-images/'
FONTS = ['/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/System/Library/Fonts/Supplemental/Arial.ttf',
         '/Library/Fonts/Arial.ttf']
FONTS_BOLD = ['/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', '/System/Library/Fonts/Supplemental/Arial Bold.ttf']


# ---------- the same words as on the page ----------
def utc(t: str) -> str:
    return t[:16].replace('T', ' ') + ' UTC'


def nm(km: float) -> str:
    v = km / 1.852
    return f"{v:.1f} nm" if v < 10 else f"{v:.0f} nm"


def pos(lat: float, lon: float) -> str:
    def part(v, w, h):
        a = abs(v); d = int(a); m = round((a - d) * 60, 1)
        if m >= 60:
            d, m = d + 1, 0.0
        return f"{d:0{w}d}°{m:04.1f}′{h[v < 0]}"
    return f"{part(lat, 2, 'NS')} {part(lon, 3, 'EW')}"


def is_finding(c: dict) -> bool:
    if c['status'] in ('cleared', 'set_aside'):
        return False
    if c.get('kind') in ('position_unconfirmed', 'no_ais'):
        return True
    return any(r.get('verdict') == 'found' and (r.get('echo') or {}).get('km_from_expected', 99) <= 5 for r in c.get('radar', []))


def images(c: dict) -> list:
    return [x for x in c.get('satellite_checks', []) + c.get('checks', []) + c.get('radar', []) if x.get('image')]


def latest(c: dict) -> str:
    return max(x['time'] for x in c.get('satellite_checks', []) + c.get('checks', []) + c.get('radar', []) or [c])


def span(xs: list) -> str:
    a, b = xs[0]['time'][:10], xs[-1]['time'][:10]
    return a if a == b else f'{a} to {b}'


def statement(c: dict) -> str:
    if c.get('kind') == 'position_unconfirmed':
        no = [x for x in c['satellite_checks'] if x['verdict'] == 'not_found']
        said = silence_words(c.get('radio')).get('statement')
        return (f"No ship at its AIS position in {len(no)} satellite image{'s' if len(no) != 1 else ''}, "
                f"{span(no)}" + (f". {said}" if said else ''))
    if c.get('kind') == 'no_ais':
        seen = [x for x in c['checks'] if x['result'] == 'beside']
        d = [x['other']['km'] for x in seen]
        return (f"Not on AIS. {nm(min(d))} to {nm(max(d))} from {c['beside']['name']} in {len(seen)} radar images, "
                f"{span(seen)}")
    return f"AIS transmission gap from {utc(c['since'])}; a radar image shows a ship without AIS where it should be"


def state(c: dict) -> str:
    if not c.get('ref'):
        return ''
    if c['status'] == 'set_aside' and c.get('set_aside'):
        return f"Set aside: {c['set_aside']['reason']}"
    if c['status'] == 'ended' and c.get('ended'):
        return f"Ended {utc(c['ended']['time'])}: {c['ended']['reason']}."
    if c.get('kind') == 'no_ais':
        seen = [x for x in c['checks'] if x['result'] == 'beside'][-1]
        last = c['checks'][-1]
        if last['result'] != 'beside':
            return (f"Ongoing. Last seen beside {c['beside']['name']} {utc(seen['time'])}; "
                    f"not there in the latest image, {utc(last['time'])}.")
        return f"Ongoing. Latest radar image {utc(last['time'])}."
    if c.get('kind') == 'position_unconfirmed':
        again = silence_words(c.get('radio')).get('state')
        return f"Ongoing. Latest radar image {utc(latest(c))}: still no ship at its AIS position." + (f" {again}" if again else '')
    return f"Ongoing. Latest radar image {utc(latest(c))}."


def vessel(c: dict) -> str:
    if c.get('kind') == 'no_ais':
        return 'Not on AIS. Radar does not show whose ship it is.'
    t = (c.get('ship_type') or 'Ship').split(',')[0]
    bits = [f"{t}, {c.get('country')} flag"]
    if c.get('length_m'):
        bits.append(f"{c['length_m']} m")
    return '; '.join(bits) + '.'


def silence_words(r: dict) -> dict:
    """The last silence of a ship's AIS at land stations (scripts/ais_checks.py), in words: a clause for the statement, one for the state."""
    last = ([x for x in (r or {}).get('silences', []) if x.get('not_heard')] or [None])[-1]
    if not last:
        return {}
    return {'statement': (f"Land stations did not receive its signal from {last['from'][:10]} to {last['to'][:10]}" if last['to'] else
                          f"Land stations have not received its signal since {last['from'][:10]}"),
            'state': f"Land stations received its signal again from {utc(last['to'])}." if last['to'] else ''}


def copernicus_link(lat: float, lon: float, t: str) -> str:
    from datetime import timedelta
    from urllib.parse import quote
    tt = datetime.fromisoformat(t.replace('Z', '+00:00'))
    a = (tt - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    b = (tt + timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    return (f"https://browser.dataspace.copernicus.eu/?zoom=11&lat={lat:.4f}&lng={lon:.4f}&themeId=DEFAULT-THEME"
            f"&datasetId=S1_CDAS_IW_VVVH&fromTime={quote(a)}&toTime={quote(b)}&layerId=IW_VH_DB&dateMode=TIME_RANGE")


def caption(c: dict, x: dict) -> str:
    e, k = html.escape, x.get('controls') or {}
    if c.get('kind') == 'position_unconfirmed':
        lat, lon = x['ais']['lat'], x['ais']['lon']
        lines = ['Ship at its AIS position.' if x['verdict'] == 'confirmed' else 'No ship at its AIS position.']
        if x['verdict'] == 'not_found':
            lines.append(f"Other ships found: {k['found']} of {k['ships']}." if k.get('ships') else 'No other ship to compare with.')
    elif c.get('kind') == 'no_ais':
        lat, lon = x['ship']['lat'], x['ship']['lon']
        lines = [f"{nm(x['other']['km'])} from {e(c['beside']['name'])}." if x['result'] == 'beside' else f"{e(c['beside']['name'])} alone."]
    else:
        lat, lon = x['expected']['lat'], x['expected']['lon']
        lines = []
    t = datetime.fromisoformat(x['time'].replace('Z', '+00:00'))
    return '<br>'.join([f'<b>{t:%-d %b %H:%M}</b> · <a href="{e(copernicus_link(lat, lon, x["time"]))}">Copernicus</a>', *lines])


# ---------- link-preview image ----------
def font(size: int, bold: bool = False):
    for f in (FONTS_BOLD if bold else []) + FONTS:
        if Path(f).exists():
            return ImageFont.truetype(f, size)
    return ImageFont.load_default(size=size)


def fetch(name: str) -> Image.Image | None:
    local = BASE / 'data' / 'radar_png' / name
    try:
        if local.exists():
            return Image.open(local).convert('L')
        r = requests.get(IMAGES + name, timeout=30)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert('L')
    except Exception:
        return None


def preview(c: dict, path: Path) -> bool:
    """1200 x 630: name, statement, and the six newest radar pictures (the middle of each, circle at the AIS position)."""
    W, H, n = 1200, 630, 6
    img = Image.new('RGB', (W, H), (18, 19, 20))
    d = ImageDraw.Draw(img)
    flag = f" ({c['country']})" if c.get('country') and c['country'] != 'Unknown' else ''
    d.text((56, 48), f"{c['name']}{flag}  ·  {c['ref']}", font=font(46, True), fill=(228, 229, 230))
    words, lines, cur = statement(c).split(), [], ''
    for w in words:                                        # wrap the statement to two lines
        if d.textlength(cur + ' ' + w, font=font(30)) > W - 112 and cur:
            lines.append(cur); cur = w
        else:
            cur = (cur + ' ' + w).strip()
    lines.append(cur)
    for i, l in enumerate(lines[:2]):
        d.text((56, 122 + i * 40), l, font=font(30), fill=(200, 202, 205))
    shots = images(c)[-n:]
    if c.get('kind') == 'position_unconfirmed':                 # the last image with the ship, then the newest without
        imgs = [x for x in c['satellite_checks'] if x.get('image')]
        seen = [x for x in imgs if x['verdict'] == 'confirmed'][-1:]
        shots = seen + [x for x in imgs if x['verdict'] == 'not_found'][-(n - len(seen)):]
    side, gap = 172, 12
    x0 = (W - (len(shots) * side + (len(shots) - 1) * gap)) // 2 if shots else 56
    got = 0
    for i, x in enumerate(shots):
        im = fetch(x['image'])
        if im is None:
            continue
        w, h = im.size
        if c.get('kind') == 'position_unconfirmed' or c.get('radar'):
            im = im.crop((w // 3, h // 3, 2 * w // 3, 2 * h // 3))
        im = im.resize((side, side), Image.LANCZOS).convert('RGB')
        px = x0 + i * (side + gap)
        img.paste(im, (px, 290))
        if c.get('kind') == 'position_unconfirmed':
            r = side * 0.2
            d.ellipse([px + side / 2 - r, 290 + side / 2 - r, px + side / 2 + r, 290 + side / 2 + r], outline=(201, 204, 209), width=2)
        d.text((px, 290 + side + 10), x['time'][5:16].replace('T', ' '), font=font(20), fill=(138, 142, 147))
        got += 1
    d.text((56, H - 64), 'Arctic Shadow Tracker  ·  Sentinel-1 radar against AIS', font=font(22), fill=(138, 142, 147))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)
    return got > 0


# ---------- page and feed ----------
STYLE = """
  @font-face { font-family:'Inter'; src:url(../fonts/inter-latin-wght.woff2) format('woff2'); font-weight:100 900; font-display:swap; }
  :root { --bg:#121314; --fg:#e4e5e6; --muted:#8a8e93; --line:#25272a; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.6 Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; -webkit-font-smoothing:antialiased; }
  main { max-width:900px; margin:0 auto; padding:34px 28px 80px; }
  h1 { font-size:26px; font-weight:650; margin:0; } .ref { color:var(--muted); font-weight:400; font-size:18px; margin-left:8px; }
  .say { font-size:17px; margin:10px 0 2px; } .state { color:var(--muted); font-size:14px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:22px 16px; margin:26px 0 30px; }
  figure { margin:0; } .pic { display:block; position:relative; aspect-ratio:1; background:#000; overflow:hidden; }
  .pic img { width:100%; height:100%; display:block; } .pic.mid img { position:absolute; width:300%; height:300%; left:-100%; top:-100%; filter:brightness(1.7); }
  .pic i { position:absolute; left:50%; top:50%; width:40%; height:40%; transform:translate(-50%,-50%); border:1px solid #c9ccd1; border-radius:50%; }
  figcaption { color:#b9bcc1; font-size:12.5px; line-height:1.5; margin-top:6px; overflow-wrap:anywhere; } figcaption b { color:var(--fg); font-weight:600; }
  a { color:var(--fg); } .note { color:var(--muted); font-size:13.5px; }
""" + menu.CSS


def page(c: dict, has_preview: bool = False, news: list = ()) -> str:
    """What was seen, the pictures, and where the data is. c: a finding, or a ship radar did not find (scripts/ships.py), which has no ref."""
    e = html.escape
    ref = c.get('ref')
    path = f'finding/{ref}' if ref else f"ship/{c['mmsi']}"
    url, title = f'{PAGE}/{path}.html', ' · '.join(x for x in (ref, c['name']) if x)
    desc = '. '.join(x.rstrip('.') for x in (statement(c), state(c)) if x) + '.'
    mid = c.get('kind') == 'position_unconfirmed' or bool(c.get('radar'))
    figs = ''.join(f"<figure><a class=\"pic{' mid' if mid else ''}\" href=\"{IMAGES}{e(x['image'])}\">"
                   f"<img src=\"{IMAGES}{e(x['image'])}\" alt=\"Radar picture {utc(x['time'])}\" loading=\"lazy\">"
                   f"{'<i></i>' if c.get('kind') == 'position_unconfirmed' else ''}</a>"
                   f"<figcaption>{caption(c, x)}</figcaption></figure>" for x in images(c))
    ids = ' · '.join(e(b) for b in (vessel(c).rstrip('.') if c.get('mmsi') else '', c.get('mmsi') and f"MMSI {c['mmsi']}", c.get('imo') and f"IMO {c['imo']}", ref) if b)
    data = (f'<a href="{ref}.json">Data file</a>: AIS positions and every radar check.' if ref and (EVIDENCE / f'{ref}.json').exists() else
            'Data: <a href="../kola/kola.csv">kola.csv</a> and the <a href="https://github.com/henrfo/ArcticShadowTracker/tree/main/data/archive">archive</a>.' if not ref else '')
    named = ' In the news: ' + ', '.join(f'<a href="{e(u)}" rel="noopener">{e(n["outlet"])}, {n["date"]}</a>' for u, n in news) + '.' if news else ''
    years = sorted({x['time'][:4] for x in images(c)}) or [c['since'][:4]]
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · Arctic Shadow Tracker</title>
<meta name="description" content="{e(desc)}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:type" content="article">
{f'<meta property="og:image" content="{PAGE}/{path}.png">' if has_preview else ''}
<meta name="twitter:card" content="{'summary_large_image' if has_preview else 'summary'}">
<link rel="canonical" href="{url}">
<link rel="icon" href="../favicon.svg" type="image/svg+xml">
<link rel="alternate" type="application/atom+xml" href="../feed.xml" title="Arctic Shadow Tracker: findings">
<style>{STYLE}</style>
</head>
<body>
{menu.top()}
<main>
<h1>{e(c['name'])}{f' <span class="ref">({e(c["country"])})</span>' if c.get('country') and c['country'] != 'Unknown' else ''}</h1>
<div class="say">{e(statement(c))}.</div>
<div class="state">{e(state(c))} <a href="../#{f'case={e(ref)}' if ref else f"ship={c['mmsi']}"}">Show it on the map</a></div>
<div class="grid">{figs}</div>
<div class="note">{ids}{'.<br>' if ids else ''}{data}{named}<br>AIS: Norwegian Coastal Administration (BarentsWatch), NLOD. Radar: Sentinel-1, contains modified Copernicus Sentinel data {', '.join(years)}.
<a href="../about.html">How it is checked</a>.</div>
</main>
</body>
</html>
"""


def feed(findings: list, now: str) -> str:
    e = html.escape
    entries = ''
    for c in findings:
        url = f"{PAGE}/finding/{c['ref']}.html"
        updated = max([latest(c)] + ([c['ended']['time']] if c.get('ended') else []))
        entries += f"""  <entry>
    <id>tag:arcticshadowtracker.eu,2026:{e(c['ref'])}</id>
    <title>{e(c['ref'])} · {e(c['name'])}: {e(statement(c))}</title>
    <link href="{url}"/>
    <updated>{updated}</updated>
    <published>{c['since'][:19]}Z</published>
    <summary>{e(statement(c))}. {e(state(c))}</summary>
  </entry>
"""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>{PAGE}/feed.xml</id>
  <title>Arctic Shadow Tracker: findings</title>
  <subtitle>Sentinel-1 radar against AIS in Norwegian and Barents waters</subtitle>
  <link href="{PAGE}/"/>
  <link rel="self" href="{PAGE}/feed.xml"/>
  <author><name>Arctic Shadow Tracker</name></author>
  <updated>{now}</updated>
{entries}</feed>
"""


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else BASE / 'site')
    cases = json.loads((BASE / 'data' / 'cases.json').read_text())['cases']
    findings = sorted((c for c in cases if is_finding(c) and c.get('ref')), key=latest, reverse=True)
    retracted = [c for c in cases if c.get('ref') and c['status'] == 'set_aside' and (c.get('set_aside') or {}).get('by') == 'owner'
                 and c.get('kind') in ('position_unconfirmed', 'no_ais')]       # set aside after it was a finding: its link stays
    (out / 'finding').mkdir(parents=True, exist_ok=True)
    for c in findings + retracted:
        ok = preview(c, out / 'finding' / f"{c['ref']}.png")
        (out / 'finding' / f"{c['ref']}.html").write_text(page(c, ok), encoding='utf-8')
        if (EVIDENCE / f"{c['ref']}.json").exists():
            (out / 'finding' / f"{c['ref']}.json").write_text((EVIDENCE / f"{c['ref']}.json").read_text())
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    (out / 'feed.xml').write_text(feed(findings, now), encoding='utf-8')
    print(f"{len(findings)} finding pages and feed.xml in {out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
