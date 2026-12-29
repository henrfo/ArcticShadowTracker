#!/usr/bin/env python3
"""
Tell the owner about findings: one GitHub issue per finding (you get GitHub's email).
A finding is radar contradicting AIS: no ship at the AIS position, a ship that is not on AIS, or a radar image of a
ship during its AIS gap. Other cases (log entries on the page) get no issue.

    case opened      -> new issue with what, when, where
    radar verdict    -> comment
    ship back / lost -> comment + close

Progress is remembered in each case's 'notified' field, so nothing is sent twice.

Corrections, two ways: the owner replies to GitHub's email about a finding with 'not a finding: <reason>' (the reply
becomes the owner's comment), or closes the issue with the label 'not a finding'. The case is set aside with that
reason (shown on the page; a Bluesky post about it gets a reply, scripts/post.py).
Needs the `gh` CLI with GH_TOKEN (GitHub Actions: secrets.GITHUB_TOKEN, issues: write).
Use --dry-run to print instead of posting.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import cases as case_store
from src.formats import nm, pos, utc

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


when = utc


def place(lat, lon) -> str:
    lat, lon = round(lat, 4), round(lon, 4)
    return f"[{pos(lat, lon)}](https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=9/{lat}/{lon})"


def gh(*args) -> str:
    if DRY:
        print('gh', *args[:2], '|', ' '.join(str(a) for a in args[2:])[:300].replace('\n', ' / '))
        return 'https://github.com/x/y/issues/0'
    return subprocess.run(['gh', *args, '--repo', REPO], check=True, capture_output=True, text=True).stdout.strip()


def gh_read(*args) -> str:
    """A read-only gh call: runs in a dry run too."""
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
        parts.append(f"spent {duration(c['slow_minutes'])} at {c['speed_min']}-{c['speed_max']} kn within {nm(2 if 'slowdown' in c['types'] else 1)} of {lines}")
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


def finding(c: dict) -> bool:
    if c['status'] in ('cleared', 'set_aside'):
        return False
    if c.get('kind') in ('position_unconfirmed', 'no_ais'):
        return True
    return any(r.get('verdict') == 'found' and (r.get('echo') or {}).get('km_from_expected', 99) <= 5 for r in c.get('radar', []))


def link(c: dict) -> str:
    return f"{PAGE}/#case={c.get('ref') or c['id']}"


def title(c: dict, what: str) -> str:
    label = f" ({LABELS[c['watch']]})" if c['watch'] in LABELS else ''
    return f"{c.get('ref', '')} · {what}: {c['name']}{label}".lstrip(' ·')


def opened_text(c: dict) -> tuple:
    if c.get('kind') == 'identity':
        t = title(c, 'Identity discrepancy')
        body = '\n'.join([f"**{c['name']}** (MMSI {c['mmsi']}, {c['country']} flag):", ''] +
                          [f"- {r}" for r in c['reasons']] + ['', f"Map: {link(c)}"])
        return t, body
    if c.get('kind') == 'over_infrastructure':
        t = title(c, f"{'Slowed down near' if 'slowdown' in c['types'] else 'Slow near' if 'slow' in c['types'] else 'Crossed'} {c['lines'][0]}")
        body = '\n'.join([
            f"**{c['name']}** ({c.get('ship_type') or 'ship'}, {c['country']} flag) {infra_sentence(c)}.",
            '',
            f"- When: {when(c['since'])} to {when(c['end'])}",
            f"- Where: {place(c['last']['lat'], c['last']['lon'])}",
            f"- IMO {c.get('imo') or '?'} · MMSI {c['mmsi']}" + (f" · sanctioned/listed by: {sources(c['sanction_sources'])}" if c.get('sanction_sources') else ''),
            '',
            "Ships cross cables and pipelines all the time; lying slow or slowing sharply near one is rare "
            "(about once a week among watched ships). This is a record of behaviour, not a finding of intent.",
            f"Map: {link(c)}",
        ])
        return t, body
    if c.get('kind') == 'no_ais':
        seen = [x for x in c['checks'] if x['result'] == 'beside']
        by = c['beside']['name']
        size = (f" Radar length about {c['radar_length_m'][0]} to {c['radar_length_m'][1]} m." if c.get('radar_length_m') else '')
        t = f"{c.get('ref', '')} · Ship not on AIS beside {by}".lstrip(' ·')
        body = '\n'.join([
            f"Sentinel-1 radar shows a ship that is not on AIS {nm(min(x['other']['km'] for x in seen))} to "
            f"{nm(max(x['other']['km'] for x in seen))} from **{by}** in {len(seen)} images, {when(seen[0]['time'])} to {when(seen[-1]['time'])}.{size}",
            '',
            *[f"- {when(x['time'])}: {place(x['other']['lat'], x['other']['lon'])}, {nm(x['other']['km'])} from {by}" for x in seen],
            '',
            "Radar does not show whose ship it is.",
            f"Map: {link(c)}",
        ])
        return t, body
    if c.get('kind') == 'position_unconfirmed':
        checks = c['satellite_checks']
        no = [x for x in checks if x['verdict'] == 'not_found']
        seen = [x for x in checks if x['verdict'] == 'confirmed']
        j = c.get('ais_jump')
        t = title(c, 'No ship at the AIS position')
        body = '\n'.join([
            f"Sentinel-1 radar shows no ship at the position **{c['name']}** broadcast, in {len(no)} "
            f"image{'s' if len(no) != 1 else ''} from {when(no[0]['time'])} to {when(no[-1]['time'])}.",
            '',
            *([f"- Before that, {len(seen)} image{'s' if len(seen) != 1 else ''} with a ship at its AIS position, "
               f"the last at {when(seen[-1]['time'])}"] if seen else []),
            *([f"- {when(j['time'])}: AIS position {nm(j['km'])} from the one {j['minutes']} min earlier, which would take {j['knots']} kn"] if j else []),
            f"- Latest image: {when(no[-1]['time'])}, AIS position {place(no[-1]['ais']['lat'], no[-1]['ais']['lon'])}, "
            f"no ship-sized object within {nm(1.5)}",
            f"- {c.get('ship_type') or 'Ship'}, {c['country']} flag · IMO {c.get('imo') or 'not given'} · MMSI {c['mmsi']}",
            '',
            "Radar shows where a ship is not. It does not show where this one is.",
            f"Map: {link(c)}",
        ])
        return t, body
    t = title(c, 'AIS transmission gap')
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
        *([f"- Nearest infrastructure: {c['near']['kind']} **{c['near']['name']}**, {nm(c['near']['km'])} away"]
          if c.get('near') and c['near']['km'] <= 50 else []),
        f"- IMO {c.get('imo') or '?'} · MMSI {c['mmsi']}" + (f" · sanctioned/listed by: {sources(c['sanction_sources'])}" if c.get('sanction_sources') else ''),
        '',
        "Satellite images (Sentinel-1 radar, works at night and through cloud) taken during the gap will be checked automatically and reported here.",
        f"Map: {link(c)}",
    ])
    return t, body


def radar_text(c: dict, r: dict) -> str:
    t = when(r['time'])
    others = r.get('other_ships_with_ais', 0)
    if r['verdict'] == 'found' and r['echo']['km_from_expected'] > 5:
        e = r['echo']
        return (f"Satellite image {t}: an unidentified ~{e['length_m']} m object with no AIS {nm(e['km_from_expected'])} from the "
                f"projected position ({place(e['lat'], e['lon'])}). Wide search ({nm(r['radius_km'])}), so this could "
                f"be another ship; weak evidence on its own.")
    if r['verdict'] == 'found':
        e = r['echo']
        return (f"**Satellite image {t}: a ship is there without AIS.** A ~{e['length_m']} m object, "
                f"{nm(e['km_from_expected'])} from where {c['name']} should be ({place(e['lat'], e['lon'])}). "
                f"{others} other ship{'s were' if others != 1 else ' was'} transmitting in the image and {'are' if others != 1 else 'is'} excluded. "
                f"Likely {c['name']} with its transponder off.")
    if r['verdict'] == 'not_found':
        return (f"Satellite image {t}: nothing ship-sized without AIS within {nm(r['radius_km'])} of where "
                f"{c['name']} should be ({place(r['expected']['lat'], r['expected']['lon'])}).")
    return f"Satellite image {t}: doesn't cover where {c['name']} should be."


def closed_text(c: dict) -> str:
    if c['status'] == 'ended':
        return f"Ended {when(c['ended']['time'])}: {c['ended']['reason']}."
    if c['status'] == 'cleared':
        return f"Cleared: {c['cleared']['note']} Source: {c['cleared']['by']}."
    if c['status'] == 'back':
        hours = (datetime.fromisoformat(c['back']['time'].replace('Z', '+00:00'))
                 - datetime.fromisoformat(c['since'].replace('Z', '+00:00'))).total_seconds() / 3600
        return (f"Back on AIS at {when(c['back']['time'])} after a **{hours:.1f} h** transmission gap, "
                f"{nm(c['moved_km'])} from its last position ({place(c['back']['lat'], c['back']['lon'])}).")
    return (f"Not heard again by Norwegian stations for {case_store.LOST_AFTER_DAYS} days. Closing: it may have "
            f"kept AIS off or left the area; what happened after it left coverage isn't known.")


CORRECTION_LABEL = 'not a finding'
BOTS = ('github-actions', 'github-actions[bot]', 'app/github-actions')


def corrections(cases: list) -> int:
    """Issues closed with the label CORRECTION_LABEL set their case aside, the owner's last comment as the reason. So a
    finding can be retracted from GitHub (the phone app too) without touching code or data."""
    try:
        issues = json.loads(gh_read('issue', 'list', '--state', 'closed', '--label', CORRECTION_LABEL, '--limit', '100',
                               '--json', 'number,comments') or '[]')
    except Exception as exc:
        print(f"  corrections not read: {exc}")
        return 0
    by_number = {i['number']: i for i in issues}
    done = 0
    for c in cases:
        i = by_number.get(c.get('issue'))
        if not i or c['status'] in ('set_aside', 'cleared'):
            continue
        said = [x['body'].strip() for x in i.get('comments') or [] if (x.get('author') or {}).get('login') not in BOTS and x.get('body')]
        c['status'] = 'set_aside'
        reason = re.sub(r'^\s*set aside\s*[:.]?\s*', '', said[-1], flags=re.I) if said else ''
        c['set_aside'] = {'reason': (reason or 'Retracted by the owner.')[:500], 'by': 'owner', 'issue': i['number'],
                          'time': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        c['notified']['closed'] = True
        print(f"  {c.get('ref')} set aside from issue #{i['number']}: {c['set_aside']['reason']}")
        done += 1
    return done


REPLY_KEY = re.compile(r'^\s*not a finding\b\s*[:.\-–]*\s*(.*)', re.I | re.S)


def reply_reason(body: str) -> str | None:
    """The reason if a comment says 'not a finding: <reason>' (first lines only; an email reply's quoted text is cut)."""
    m = REPLY_KEY.match(body or '')
    if not m:
        return None
    lines = []
    for line in m.group(1).splitlines():
        if line.startswith('>') or re.match(r'^\s*On .+wrote:\s*$', line) or line.strip() == '--':
            break
        lines.append(line.strip())
    return ' '.join(x for x in lines if x).strip() or 'Retracted by the owner.'


def replies(cases: list) -> int:
    """An owner comment 'not a finding: <reason>' on an open finding issue (a reply to GitHub's email is such a comment)
    sets the case aside with that reason, then labels and closes the issue. Comments by anyone else are ignored."""
    owner = REPO.split('/')[0].lower()
    try:
        issues = json.loads(gh_read('issue', 'list', '--state', 'open', '--limit', '100', '--json', 'number,comments') or '[]')
    except Exception as exc:
        print(f"  replies not read: {exc}")
        return 0
    by_number = {i['number']: i for i in issues}
    done = 0
    for c in cases:
        i = by_number.get(c.get('issue'))
        if not i or c['status'] in ('set_aside', 'cleared'):
            continue
        said = [reply_reason(x['body']) for x in i.get('comments') or [] if ((x.get('author') or {}).get('login') or '').lower() == owner]
        said = [x for x in said if x]
        if not said:
            continue
        reason = said[-1][:500]
        c['status'] = 'set_aside'
        c['set_aside'] = {'reason': reason, 'by': 'owner', 'issue': i['number'],
                          'time': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        c['notified']['closed'] = True
        gh('issue', 'edit', str(i['number']), '--add-label', CORRECTION_LABEL)
        gh('issue', 'comment', str(i['number']), '--body', f"Set aside: {reason}")
        gh('issue', 'close', str(i['number']))
        print(f"  {c.get('ref')} set aside by the owner's reply on #{i['number']}: {reason}")
        done += 1
    return done


def main() -> int:
    cases = case_store.load()
    sent = 0
    if (corrections(cases) + replies(cases)) and not DRY:
        case_store.save(cases)
    for c in cases:
        n = c['notified']
        if not n['opened'] and not finding(c):
            continue                    # a log entry; it gets an issue only if radar later makes it a finding
        if not n['opened']:
            heading, body = opened_text(c)
            body += ('\n\n---\nNot a finding? Reply to this email with `not a finding: <one line why>`. '
                     'It is set aside with that reason within 15 minutes, and not posted on Bluesky.')
            c['issue'] = int(gh('issue', 'create', '--title', heading, '--body', body).rsplit('/', 1)[-1])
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
        if c['status'] in ('back', 'lost', 'cleared', 'ended') and not n['closed']:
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
