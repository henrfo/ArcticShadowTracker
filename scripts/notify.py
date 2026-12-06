#!/usr/bin/env python3
"""
Tell the owner about cases: one GitHub issue per case (you get GitHub's email).

    case opened      -> new issue with what, when, where
    radar verdict    -> comment
    ship back / lost -> comment + close

Progress is remembered in each case's 'notified' field, so nothing is sent twice.
Needs the `gh` CLI with GH_TOKEN (GitHub Actions: secrets.GITHUB_TOKEN, issues: write).
Use --dry-run to print instead of posting.
"""

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import cases as case_store

REPO = os.getenv('GITHUB_REPOSITORY', 'henrfo/ArcticShadowTracker')
PAGE = 'https://arcticshadowtracker.eu'
LABELS = {'sanctioned': 'sanctioned / shadow fleet', 'russia': 'Russian', 'china': 'Chinese',
          'shadow_flag_tanker': 'tanker under a shadow-fleet flag'}
DRY = '--dry-run' in sys.argv
SOURCES = {'us_': 'US', 'eu_': 'EU', 'gb_': 'UK', 'ua_': 'Ukraine', 'ch_': 'Switzerland', 'ca_': 'Canada',
           'au_': 'Australia', 'nz_': 'New Zealand', 'jp_': 'Japan', 'fr_': 'France', 'be_': 'Belgium'}


def sources(s: str) -> str:
    names = {n for d in (s or '').split(';') for p, n in SOURCES.items() if d.startswith(p)}
    return ', '.join(sorted(names)) or 'shadow-fleet list'


def when(iso: str) -> str:
    return datetime.fromisoformat(iso.replace('Z', '+00:00')).strftime('%d %b %H:%M UTC')


def place(lat, lon) -> str:
    lat, lon = round(lat, 4), round(lon, 4)
    return f"[{lat:.3f}°N {lon:.3f}°E](https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=9/{lat}/{lon})"


def gh(*args) -> str:
    if DRY:
        print('gh', *args[:2], '|', ' '.join(str(a) for a in args[2:])[:300].replace('\n', ' / '))
        return 'https://github.com/x/y/issues/0'
    return subprocess.run(['gh', *args, '--repo', REPO], check=True, capture_output=True, text=True).stdout.strip()


def duration(minutes: float) -> str:
    return f"{minutes:.0f} min" if minutes < 90 else f"{minutes / 60:.0f} h"


def infra_sentence(c: dict) -> str:
    """Plain description of what the ship did over the cable/pipeline, with its context."""
    lines = ' and '.join(c['lines'])
    parts = []
    if 'slowdown' in c['types'] and c.get('from_kn'):
        parts.append(f"slowed sharply from {c['from_kn']:.0f} kn")
    if c.get('slow_minutes'):
        parts.append(f"spent {duration(c['slow_minutes'])} at {c['speed_min']}-{c['speed_max']} kn directly over {lines}")
    if 'repeated' in c['types'] and c.get('crossings'):
        parts.append(f"crossed {'them' if len(c['lines']) > 1 else 'it'} {c['crossings']} times"
                     + (f" over {duration(c['minutes'])}" if c['minutes'] >= 90 else ''))
    s = ' and '.join(parts)
    stop = c.get('stopped_after') or {}
    in_transit_before = (c.get('speed_before') or 0) >= 7
    in_transit_after = (c.get('speed_after') or 0) >= 7 and not stop
    if in_transit_before and in_transit_after:
        s += f", in the middle of a {c['speed_before']:.0f} kn transit; it then continued at {c['speed_after']:.0f} kn"
    elif stop.get('near'):
        s += f"; it then stopped near {stop['near']}"
    elif in_transit_after:
        s += f"; it then continued at {c['speed_after']:.0f} kn"
    return s


def link(c: dict) -> str:
    return f"{PAGE}/#case={c['id']}"


def opened_text(c: dict) -> tuple:
    if c.get('kind') == 'identity':
        title = f"{c['name']}: identity check failed ({LABELS.get(c['watch'], c['watch'])})"
        body = '\n'.join([f"**{c['name']}** (MMSI {c['mmsi']}, {c['country']} flag):", ''] +
                          [f"- {r}" for r in c['reasons']] + ['', f"Map: {link(c)}"])
        return title, body
    if c.get('kind') == 'over_infrastructure':
        title = f"{c['name']} {'slowed down' if 'slowdown' in c['types'] else 'lingered'} over {c['lines'][0]} ({LABELS.get(c['watch'], c['watch'])})"
        body = '\n'.join([
            f"**{c['name']}** ({c.get('ship_type') or 'ship'}, {c['country']} flag) {infra_sentence(c)}.",
            '',
            f"- When: {when(c['since'])} to {when(c['end'])}",
            f"- Where: {place(c['last']['lat'], c['last']['lon'])}",
            f"- IMO {c.get('imo') or '?'} · MMSI {c['mmsi']}" + (f" · sanctioned/listed by: {sources(c['sanction_sources'])}" if c.get('sanction_sources') else ''),
            '',
            "Ships cross cables and pipelines all the time; lingering or slowing sharply right over one is rare "
            "(about once a week among watched ships). This is a record of behaviour, not a finding of intent.",
            f"Map: {link(c)}",
        ])
        return title, body
    if c.get('kind') == 'position_unconfirmed':
        a, b = c['satellite_checks']
        title = f"{c['name']}: AIS position not confirmed by satellite ({LABELS.get(c['watch'], c['watch'])})"
        body = '\n'.join([
            f"Two Sentinel-1 satellite images covered the position **{c['name']}** was broadcasting, and no ship was there:",
            '',
            f"- {when(a['time'])}: AIS said {place(a['ais']['lat'], a['ais']['lon'])}, nothing ship-sized within 1.5 km",
            f"- {when(b['time'])}: AIS said {place(b['ais']['lat'], b['ais']['lon'])}, nothing ship-sized within 1.5 km",
            '',
            "The broadcast position may be false (spoofing). The same check found every other sanctioned ship within "
            "0.1-0.5 km of its AIS position.",
            f"- IMO {c.get('imo') or '?'} · MMSI {c['mmsi']}",
            f"Map: {link(c)}",
        ])
        return title, body
    title = f"{c['name']} went dark ({LABELS.get(c['watch'], c['watch'])})"
    last = c['last']
    body = '\n'.join([
        f"**{c['name']}** ({c.get('ship_type') or 'ship'}, {c['country']} flag) stopped transmitting AIS at "
        f"**{when(c['since'])}** " + ("while AIS satellites still heard ships around it"
                                       if c.get('kind') == 'dark_offshore' else
                                       "while still in range of Norwegian coast stations")
        + (f": {c['heard_nearby']['ships']} other ships right there were heard in the following hour "
           f"({', '.join(map(str, c['heard_nearby']['positions']))} positions each)." if c.get('heard_nearby') else '.'),
        '',
        f"- Last position: {place(last['lat'], last['lon'])}, {last.get('speed')} kn, course {last.get('course')}°",
        f"- Destination (as broadcast): {c.get('destination') or 'none'}",
        *([f"- Nearest infrastructure: {c['near']['kind']} **{c['near']['name']}**, {c['near']['km']} km away"]
          if c.get('near') and c['near']['km'] <= 50 else []),
        f"- IMO {c.get('imo') or '?'} · MMSI {c['mmsi']}" + (f" · sanctioned/listed by: {sources(c['sanction_sources'])}" if c.get('sanction_sources') else ''),
        '',
        "Satellite images (Sentinel-1 radar, works at night and through cloud) taken during the silence will be checked automatically and reported here.",
        f"Map: {link(c)}",
    ])
    return title, body


def radar_text(c: dict, r: dict) -> str:
    t = when(r['time'])
    others = r.get('other_ships_with_ais', 0)
    if r['verdict'] == 'found' and r['echo']['km_from_expected'] > 5:
        e = r['echo']
        return (f"Satellite image {t}: an unidentified ~{e['length_m']} m object with no AIS {e['km_from_expected']} km from the "
                f"projected position ({place(e['lat'], e['lon'])}). Wide search ({r['radius_km']:.0f} km), so this could "
                f"be another ship; weak evidence on its own.")
    if r['verdict'] == 'found':
        e = r['echo']
        return (f"**Satellite image {t}: a ship is there without AIS.** A ~{e['length_m']} m object, "
                f"{e['km_from_expected']} km from where {c['name']} should be ({place(e['lat'], e['lon'])}). "
                f"{others} other ship{'s were' if others != 1 else ' was'} transmitting in the image and {'are' if others != 1 else 'is'} excluded. "
                f"Likely {c['name']} with its transponder off.")
    if r['verdict'] == 'not_found':
        return (f"Satellite image {t}: nothing ship-sized without AIS within {r['radius_km']:.0f} km of where "
                f"{c['name']} should be ({place(r['expected']['lat'], r['expected']['lon'])}).")
    return f"Satellite image {t}: doesn't cover where {c['name']} should be."


def closed_text(c: dict) -> str:
    if c['status'] == 'cleared':
        return f"Cleared: {c['cleared']['note']} Source: {c['cleared']['by']}."
    if c['status'] == 'back':
        hours = (datetime.fromisoformat(c['back']['time'].replace('Z', '+00:00'))
                 - datetime.fromisoformat(c['since'].replace('Z', '+00:00'))).total_seconds() / 3600
        return (f"Back on AIS at {when(c['back']['time'])} after **{hours:.1f} h** of silence, "
                f"{c['moved_km']} km from where it went quiet ({place(c['back']['lat'], c['back']['lon'])}).")
    return (f"Not heard again by Norwegian stations for {case_store.LOST_AFTER_DAYS} days. Closing: it may have "
            f"stayed dark or left the area; what happened after it left coverage isn't known.")


def main() -> int:
    cases = case_store.load()
    sent = 0
    for c in cases:
        n = c['notified']
        if not n['opened']:
            title, body = opened_text(c)
            c['issue'] = int(gh('issue', 'create', '--title', title, '--body', body).rsplit('/', 1)[-1])
            n['opened'] = True
            sent += 1
        if c.get('issue') is None:      # backtest cases have no issue; nothing to update
            continue
        v = c.get('verification') or {}
        if v.get('danish_ais') == 'not_heard' and not n.get('danish'):
            gh('issue', 'comment', str(c['issue']), '--body', f"Checked against Danish AIS: {v['note']}")
            n['danish'] = True
            sent += 1
        for r in c['radar'][n['radar']:]:
            gh('issue', 'comment', str(c['issue']), '--body', radar_text(c, r))
            sent += 1
        n['radar'] = len(c['radar'])
        if c['status'] in ('back', 'lost', 'cleared') and not n['closed']:
            gh('issue', 'comment', str(c['issue']), '--body', closed_text(c))
            gh('issue', 'close', str(c['issue']))
            n['closed'] = True
            sent += 1
        if not DRY:
            case_store.save(cases)       # after every case, so a failure mid-way doesn't resend
    print(f"{sent} notifications{' (dry run)' if DRY else ''}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
