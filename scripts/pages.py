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
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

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


def statement(c: dict) -> str:
    if c.get('kind') == 'position_unconfirmed':
        no = [x for x in c['satellite_checks'] if x['verdict'] == 'not_found']
        said = silence_words(c.get('radio')).get('statement')
        return (f"No ship at its AIS position in {len(no)} satellite image{'s' if len(no) != 1 else ''}, "
                f"{no[0]['time'][:10]} to {no[-1]['time'][:10]}" + (f". {said}" if said else ''))
    if c.get('kind') == 'no_ais':
        seen = [x for x in c['checks'] if x['result'] == 'beside']
        d = [x['other']['km'] for x in seen]
        return (f"Not on AIS. {nm(min(d))} to {nm(max(d))} from {c['beside']['name']} in {len(seen)} radar images, "
                f"{seen[0]['time'][:10]} to {seen[-1]['time'][:10]}")
    return f"AIS transmission gap from {utc(c['since'])}; a radar image shows a ship without AIS where it should be"


def state(c: dict) -> str:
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


def timeline(c: dict) -> list:
    t = []
    if c.get('kind') == 'position_unconfirmed':
        runs = []
        for x in c['satellite_checks']:
            if runs and runs[-1][0] == x['verdict']:
                runs[-1][1].append(x)
            else:
                runs.append((x['verdict'], [x]))
        for verdict, items in runs:
            what = 'a ship at its AIS position' if verdict == 'confirmed' else f"no ship within {nm(1.5)} of its AIS position"
            t.append((items[0]['time'], f"Satellite image: {what}" if len(items) == 1 else
                      f"{len(items)} satellite images, to {utc(items[-1]['time'])}: {what}"))
        j = c.get('ais_jump')
        if j:
            f = j.get('from') or {}
            before = (f"; before it the ship was making {f['speed']:g} kn on course {round(f['course'])}°"
                      if f.get('speed') is not None and f.get('course') is not None else '')
            t.append((j['time'], f"AIS position {nm(j['km'])} from the one {j['minutes']} min earlier, which would take {j['knots']} kn{before}"))
        t += [tuple(x) for x in silence_words(c.get('radio')).get('timeline', [])]
    elif c.get('kind') == 'no_ais':
        for x in c['checks']:
            if x['result'] == 'beside':
                t.append((x['time'], f"{pos(x['other']['lat'], x['other']['lon'])}, {nm(x['other']['km'])} from {c['beside']['name']}"))
            else:
                t.append((x['time'], f"{c['beside']['name']} alone"))
    else:
        t.append((c['since'], f"Last AIS position {pos(c['last']['lat'], c['last']['lon'])}"))
        for r in c.get('radar', []):
            if r.get('verdict') == 'found':
                t.append((r['time'], f"Satellite image: a ~{r['echo']['length_m']} m ship without AIS, "
                                     f"{nm(r['echo']['km_from_expected'])} from where it should be"))
    if c['status'] == 'ended' and c.get('ended'):
        t.append((c['ended']['time'], f"Ended: {c['ended']['reason']}"))
    return sorted(t)


def identity_html(c: dict) -> str:
    g, e = c.get('gfw') or {}, html.escape
    span = lambda x: f", {x['from']}{'–' + x['to'] if x.get('to') and x['to'] != x['from'] else ''}" if x.get('from') else ''
    out = ''
    if len(g.get('names') or []) > 1:
        out += '<p>Names and flags: ' + ', '.join(f"{e(n['name'])} ({e(n.get('flag') or 'flag unknown')}{span(n)})" for n in g['names']) + '.</p>'
    if g.get('owners'):
        out += '<p>Registered owners: ' + '; '.join(f"{e(o['name'])}{' (' + e(o['flag']) + ')' if o.get('flag') else ''}{span(o)}" for o in g['owners']) + '.</p>'
    if out:
        out += '<p class="note">Identity: <a href="https://globalfishingwatch.org">Global Fishing Watch</a>, from AIS and public registries.</p>'
    return out


def evidence(c: dict) -> str:
    if c.get('kind') != 'position_unconfirmed':
        return ''
    no = [x for x in c['satellite_checks'] if x['verdict'] == 'not_found']
    ctl = [x['controls'] for x in no if (x.get('controls') or {}).get('v') == 2 and x['controls']['ships']]
    waves = [x['sea']['wave_m'] for x in no if (x.get('sea') or {}).get('wave_m') is not None]
    out = []
    if ctl:
        kms = [y['km'] for k in ctl for y in k['list']]
        out.append(f"In {len(ctl)} of the {len(no)} images without it, radar found {sum(k['found'] for k in ctl)} of the "
                   f"{sum(k['ships'] for k in ctl)} nearest other ships of 60 m or more on AIS in the same image "
                   f"({min(kms)}–{max(kms)} km away).")
    if waves:
        out.append(f"Waves {min(waves)}–{max(waves)} m." if min(waves) != max(waves) else f"Waves {waves[0]} m.")
    return ' '.join(out)


def day_spans(days: list) -> str:
    """'2026-12-05 to 2026-12-09' or '2026-12-05, 2026-12-08 to 2026-12-09'."""
    from datetime import timedelta
    out = []
    for d in sorted(days):
        t = datetime.fromisoformat(d)
        if out and t - out[-1][1] == timedelta(days=1):
            out[-1][1] = t
        else:
            out.append([t, t])
    return ', '.join(f'{a:%Y-%m-%d}' + (f' to {b:%Y-%m-%d}' if b > a else '') for a, b in out)


def days_unheard(r: dict, x: dict) -> tuple:
    """Of the days in a silence that were looked at: (days land stations received other ships near it, days they received none)."""
    days = {d: v for d, v in (r.get('days') or {}).items() if x['from'][:10] <= d <= (x['to'] or '9999')[:10]}
    return sorted(d for d, v in days.items() if v['land']), sorted(d for d, v in days.items() if not v['land'])


def silence_words(r: dict) -> dict:
    """The silences of a ship's AIS at land stations (scripts/ais_checks.py) in words, stored in the case as
    radio.words for the front page: a clause for the one-line statement, one for the state, sentences for 'Its own AIS',
    and timeline rows."""
    sil = [x for x in (r or {}).get('silences', []) if x.get('not_heard')]
    if not sil:
        return {}
    lines, rows = [], []
    for x in sil:
        o, n = x['others'], f"{x['satellite']:,}"
        heard = f"while land stations received {o['land']:,} positions from {o['ships']} other ships near the positions it broadcast"
        lines.append(f"Norwegian land stations did not receive its signal from {utc(x['from'])} to {utc(x['to'])}: its {n} "
                     f"positions in that time came only through satellites, {heard}." if x['to'] else
                     f"Norwegian land stations last received its signal {utc(x['from'])}. Since then its {n} positions have "
                     f"come only through satellites, {heard}.")
        with_, without = days_unheard(r, x)
        if without:
            lines[-1] += (f" Those were received on {day_spans(with_)}. On {day_spans(without)} land stations received no other ship "
                          "near it either.")
        rows.append([x['from'], 'Land stations last received its signal; after this only satellites did'])
        if x['to']:
            rows.append([x['to'], f"Land stations received its signal again, at {pos(*x['to_at'])}"])
    last = sil[-1]
    return {'statement': (f"Land stations did not receive its signal from {last['from'][:10]} to {last['to'][:10]}" if last['to'] else
                          f"Land stations have not received its signal since {last['from'][:10]}"),
            'state': f"Land stations received its signal again from {utc(last['to'])}." if last['to'] else '',
            'lines': lines, 'timeline': rows}


def longest_gap(times: list) -> str:
    t = [datetime.fromisoformat(x.replace('Z', '+00:00')) for x in sorted(times)]
    if len(t) < 2:
        return ''
    a, b = max(zip(t, t[1:]), key=lambda p: p[1] - p[0])
    h = (b - a).total_seconds() / 3600
    return f"{h / 24:.1f} days ({utc(a.isoformat())} to {utc(b.isoformat())})" if h >= 48 else f"{h:.0f} hours ({utc(a.isoformat())} to {utc(b.isoformat())})"


def coverage(c: dict) -> list:
    """What the finding's data does not cover: [(label, value)]. Counts and measurements only; nothing is interpreted."""
    if c.get('kind') == 'position_unconfirmed':
        no = [x for x in c['satellite_checks'] if x['verdict'] == 'not_found']
        alone = [x for x in no if not (x.get('controls') or {}).get('ships')]
        rows = [('Images without the ship', str(len(no))),
                ('Of these, images with no other ship to compare with', f"{len(alone)} of {len(no)}"
                 + (f" ({', '.join(utc(x['time']) for x in alone)})" if 0 < len(alone) <= 3 else '')),
                ('Longest time between two images', longest_gap([x['time'] for x in no]))]
        for x in (c.get('radio') or {}).get('silences', []):
            if x.get('not_heard'):
                with_, without = days_unheard(c['radio'], x)
                rows.append(('Days land stations received no other ship near it', f"{len(without)} of {len(with_) + len(without)}"
                             + (f" ({day_spans(without)})" if without else '')))
        rows += [('Where the ship was', 'Not known'), ('Why the AIS position was wrong', 'Not known')]
    elif c.get('kind') == 'no_ais':
        seen = [x for x in c['checks'] if x['result'] == 'beside']
        rows = [('Images checked', f"{len(c['checks'])}, with the ship in {len(seen)}"),
                ('Longest time between two images', longest_gap([x['time'] for x in c['checks']])),
                ('Length measured by radar, image by image', ', '.join(str(x['other']['length_m']) for x in seen) + ' m'),
                ('Whose ship it is', 'Not known')]
    else:
        return []
    path = EVIDENCE / f"{c.get('ref')}.json"
    if path.exists():
        d = json.loads(path.read_text())
        p = d['ais']['positions']
        rows.append(('AIS positions in the data file', f"{utc(p[0][0])} to {utc(p[-1][0])}" if p else 'Only at the times of the images'))
    return [r for r in rows if r[1]]


def own_ais(c: dict) -> list:
    """What the ship's own AIS shows (scripts/ais_checks.py): who still hears it, and whether its track is computed."""
    r, t, out = c.get('radio') or {}, c.get('track') or {}, []
    if r.get('silences') is not None:
        out += silence_words(r).get('lines', [])
    elif r.get('not_heard'):
        o = r['others']
        out.append(f"Norwegian land stations last received its signal {utc(r['last_land'])}. Since then its "
                   f"{r['satellite_since']:,} positions have come only through satellites, while land stations received "
                   f"{o['land']:,} positions from {o['ships']} other ships near the positions it broadcast.")
    if t.get('generated'):
        before = f" (before: {t['before_m']} m)" if t.get('before_m') else ''
        out.append(f"Since {utc(t['from'])[:10]} its positions lie a median {t['jitter_m']} m from the line through their "
                   f"neighbours{before}. GPS positions of ships jitter by 2.6 m or more; a track this smooth is computed.")
    return out


def copernicus_link(lat: float, lon: float, t: str) -> str:
    from datetime import timedelta
    from urllib.parse import quote
    tt = datetime.fromisoformat(t.replace('Z', '+00:00'))
    a = (tt - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    b = (tt + timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    return (f"https://browser.dataspace.copernicus.eu/?zoom=11&lat={lat:.4f}&lng={lon:.4f}&themeId=DEFAULT-THEME"
            f"&datasetId=S1_CDAS_IW_VVVH&fromTime={quote(a)}&toTime={quote(b)}&layerId=IW_VH_DB&dateMode=TIME_RANGE")


def caption(c: dict, x: dict) -> str:
    e = html.escape
    if c.get('kind') == 'position_unconfirmed':
        lat, lon = x['ais']['lat'], x['ais']['lon']
        lines = [f"<b>{utc(x['time'])}</b> · " + ('a ship at its AIS position' if x['verdict'] == 'confirmed'
                                                 else f"no ship within {nm(1.5)} of its AIS position"),
                 f"AIS position {pos(lat, lon)}"]
        k = x.get('controls')
        if k and k.get('v') == 2:
            lines.append(f"Radar found {k['found']} of the {k['ships']} nearest other ships of 60 m or more on AIS in this image: "
                         + ', '.join(f"{e(y['name'])} ({y['km']} km)" for y in k['list']) if k['ships']
                         else 'No other ship of 60 m or more on AIS within 150 km in this image')
    elif c.get('kind') == 'no_ais':
        lat, lon = x['ship']['lat'], x['ship']['lon']
        lines = [f"<b>{utc(x['time'])}</b> · " + (f"a ship not on AIS {nm(x['other']['km'])} from {e(c['beside']['name'])}"
                                                 if x['result'] == 'beside' else f"{e(c['beside']['name'])} alone")]
    else:
        lat, lon = x['expected']['lat'], x['expected']['lon']
        lines = [f"<b>{utc(x['time'])}</b>"]
    if x.get('sea'):
        lines.append(f"Waves {x['sea']['wave_m']} m, wind {x['sea']['wind_ms']} m/s (Open-Meteo)")
    lines.append((f"Scene {e(x['scene'])} · " if x.get('scene') else '') +
                 f"<a href=\"{e(copernicus_link(lat, lon, x['time']))}\">Copernicus Browser</a> · "
                 f"<a href=\"{IMAGES}{e(x['image'])}\">picture</a>")
    return '<br>'.join(lines)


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
  header { display:flex; justify-content:space-between; align-items:center; padding:22px 36px; border-bottom:1px solid var(--line); }
  header a { color:var(--fg); text-decoration:none; font-weight:650; font-size:18px; }
  header nav { display:flex; gap:20px; } header nav a { font-weight:400; font-size:14px; color:var(--muted); }
  main { max-width:900px; margin:0 auto; padding:34px 28px 80px; }
  h1 { font-size:26px; font-weight:650; margin:0; } .ref { color:var(--muted); font-weight:400; font-size:18px; margin-left:8px; }
  .say { font-size:17px; margin:10px 0 2px; } .state, .meta { color:var(--muted); font-size:14px; }
  h2 { font-size:12px; font-weight:600; letter-spacing:.12em; text-transform:uppercase; color:var(--muted); margin:34px 0 10px; padding-bottom:8px; border-bottom:1px solid var(--line); }
  table { border-collapse:collapse; font-size:14px; } td { padding:4px 18px 4px 0; vertical-align:top; color:#cfd1d4; } td:first-child { color:var(--muted); white-space:nowrap; }
  .grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:22px 16px; }
  figure { margin:0; } .pic { display:block; position:relative; aspect-ratio:1; background:#000; overflow:hidden; }
  .pic img { width:100%; height:100%; display:block; } .pic.mid img { position:absolute; width:300%; height:300%; left:-100%; top:-100%; }
  .pic i { position:absolute; left:50%; top:50%; width:40%; height:40%; transform:translate(-50%,-50%); border:1px solid #c9ccd1; border-radius:50%; }
  figcaption { color:#b9bcc1; font-size:12.5px; line-height:1.5; margin-top:6px; overflow-wrap:anywhere; } figcaption b { color:var(--fg); font-weight:600; }
  a { color:var(--fg); } .note { color:var(--muted); font-size:13.5px; }
  footer { border-top:1px solid var(--line); padding:14px 36px; color:var(--muted); font-size:12px; } footer a { color:var(--muted); }
"""


def page(c: dict, has_preview: bool) -> str:
    e = html.escape
    ref, url = c['ref'], f"{PAGE}/finding/{c['ref']}.html"
    desc = f"{statement(c)}. {state(c)}"
    mid = c.get('kind') == 'position_unconfirmed' or bool(c.get('radar'))
    figs = ''.join(f"<figure><a class=\"pic{' mid' if mid else ''}\" href=\"{IMAGES}{e(x['image'])}\">"
                   f"<img src=\"{IMAGES}{e(x['image'])}\" alt=\"Radar image {utc(x['time'])}\" loading=\"lazy\">"
                   f"{'<i></i>' if c.get('kind') == 'position_unconfirmed' else ''}</a>"
                   f"<figcaption>{caption(c, x)}</figcaption></figure>" for x in images(c))
    rows = ''.join(f"<tr><td>{utc(t)}</td><td>{e(text)}</td></tr>" for t, text in timeline(c))
    ids = ' · '.join(b for b in (ref, c.get('mmsi') and f"MMSI {c['mmsi']}", c.get('imo') and f"IMO {c['imo']}") if b)
    beside = f", for {e(c['beside']['name'])}" if c.get('beside') else ''
    preview_tags = (f'<meta property="og:image" content="{PAGE}/finding/{ref}.png">\n<meta name="twitter:card" content="summary_large_image">'
                    if has_preview else '<meta name="twitter:card" content="summary">')
    ev = evidence(c)
    own = own_ais(c)
    links_html = ('<h2>Near other findings</h2>' + ''.join(
        '<p>' + re.sub(r'AST-\d{4}-\d{3}', lambda m: f'<a href="{m[0]}.html">{m[0]}</a>', e(l['text'])) + '</p>'
        for l in c['links'])) if c.get('links') else ''      # written by scripts/ais_checks.py
    own_html = ('<h2>Its own AIS</h2>' + ''.join(f'<p>{e(x)}</p>' for x in own) +
                '<p class="note">From BarentsWatch historic AIS, which records for each message whether a Norwegian land station '
                'or a satellite received it. How these checks work: <a href="../methodology.html">Method</a>.</p>') if own else ''
    data_html = (f'<p><a href="{ref}.json">{ref}.json</a>: AIS positions, every radar check and the names of the satellite images.</p>'
                 if (EVIDENCE / f'{ref}.json').exists() else '')
    gaps = coverage(c)
    gaps_html = ('<h2>Not covered</h2><table>' + ''.join(f'<tr><td>{e(a)}</td><td>{e(b)}</td></tr>' for a, b in gaps) + '</table>') if gaps else ''
    r = c.get('rules') or {}
    rules_html = ('Opened under ' + (f'<a href="../methodology.html#rules">rules version {r["version"]}</a>, ' if r.get('version') else '') +
                  f'<a href="https://github.com/henrfo/ArcticShadowTracker/tree/{e(r["commit"])}">code as it was then</a>.') if r.get('commit') else ''
    years = sorted({x['time'][:4] for x in images(c)}) or [c['since'][:4]]
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(ref)} · {e(c['name'])} · Arctic Shadow Tracker</title>
<meta name="description" content="{e(desc)}">
<meta property="og:title" content="{e(ref)} · {e(c['name'])}">
<meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:type" content="article">
{preview_tags}
<link rel="canonical" href="{url}">
<link rel="icon" href="../favicon.svg" type="image/svg+xml">
<link rel="alternate" type="application/atom+xml" href="../feed.xml" title="Arctic Shadow Tracker: findings">
<style>{STYLE}</style>
</head>
<body>
<header>
  <a href="../">Arctic Shadow Tracker</a>
  <nav><a href="../#case={e(ref)}">Map</a><a href="../kola/">Kola</a><a href="../ship/">Ships</a><a href="../methodology.html">Method</a></nav>
</header>
<main>
<h1>{e(c['name'])}{f' <span class="ref">({e(c["country"])})</span>' if c.get('country') and c['country'] != 'Unknown' else ''}<span class="ref">{e(ref)}</span></h1>
<div class="say">{e(statement(c))}.</div>
<div class="state">{e(state(c))}</div>

<h2>Vessel</h2>
<div>{e(vessel(c))}</div>
<div class="meta">{e(ids)}</div>
{identity_html(c)}

<h2>Timeline (UTC)</h2>
<table>{rows}</table>

{links_html}

{own_html}

{gaps_html}

{'<h2>Data</h2>' + data_html if data_html else ''}

<h2>Radar images{', circle at the AIS position' if c.get('kind') == 'position_unconfirmed' else ''}</h2>
{f'<p>{e(ev)}</p>' if ev else ''}
<div class="grid">{figs}</div>

<h2>Sources</h2>
<div class="note">AIS: BarentsWatch (Norwegian Coastal Administration){beside}, NLOD. Satellite: Copernicus Sentinel-1, contains modified
Copernicus Sentinel data {', '.join(years)}. Sea state: Open-Meteo, CC BY 4.0. How each check works: <a href="../methodology.html">Method</a>.
Data for every finding: <a href="../cases.csv">cases.csv</a> · <a href="../cases.geojson">cases.geojson</a>. {rules_html}</div>
</main>
<footer>Arctic Shadow Tracker · <a href="https://github.com/henrfo/ArcticShadowTracker">Source</a> ·
  <a href="https://github.com/henrfo/ArcticShadowTracker/issues/new">Contact</a> · <a href="../feed.xml">Feed</a> ·
  <a href="https://bsky.app/profile/arcticshadowtrack.bsky.social">Bluesky</a></footer>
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
