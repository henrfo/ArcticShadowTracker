#!/usr/bin/env python3
"""
Find watched ships (sanctioned / Russian / Chinese / shadow-flag tankers) that
switched AIS off.

For each watched ship we fetch the last 48 h of positions from BarentsWatch's
historic API and look for silences longer than GAP_HOURS.

The key problem is telling "switched AIS off" apart from "out of range".
BarentsWatch hears ships two ways: coast stations (continuous, ~1 position/min)
and satellite AIS (a fix every few hours far offshore). So a silence only counts
when the ship was last heard by a coast station AND would still have been inside
coast-station coverage an hour later (projected from its speed and course).
Coverage = every grid cell where any ship has been heard by a coast station in
the last 48 h (stations don't move, so this map is stable). A ship that was about
to leave coverage when it went quiet is not flagged.

Writes data/anomalies/anomalies.json.
"""

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from src.confirmed import confirmed  # noqa: E402
from src import archive, barentswatch, cases as case_store, infra_watch, radio, zones
from src.ais_ship_types import get_ship_type
from src.mmsi_country_reference import MMSI_COUNTRY_MAP
from src.watchlist import CHECKED, identity, load_shadow_fleet, shadow_fleet_meta, watch_label

OUT = Path(__file__).parent.parent.parent / 'data' / 'anomalies' / 'anomalies.json'
WATCH_OUT = Path(__file__).parent.parent.parent / 'data' / 'watch.json'   # what the page reads
SEEN = Path(__file__).parent.parent.parent / 'data' / 'seen.json'          # rolling 8 days: who was here (weekly report)
SANCTIONED = {}                        # set in main(); used for identity facts in watch.json
GAP_HOURS = 3
WINDOW_HOURS = 48
# Tracks on the page, as on the old map: last 2 h solid, to 48 h dashed, to 7 days dotted.
# The part older than 48 h is carried over from the last published watch.json, so a normal
# run fetches only 48 h; a ship seen for the first time gets one 7-day fetch.
HISTORY_DAYS = 7
TRACK_STEPS_MIN = ((120, 5), (WINDOW_HOURS * 60, 15), (HISTORY_DAYS * 1440, 120))   # (up to age, one point per)
PREV_WATCH_URL = 'https://henrfo.github.io/ArcticShadowTracker/watch.json'
COAST = {'terra', 'offshore'}          # BarentsWatch streams from coast/offshore stations
# Coverage grid ~5.5 x 4 km at 70°N, 1 h look-ahead. Tuned 2026-12-06 on the 36
# watched ships: caught 13/16 artificially removed silences (the 3 misses were on
# satellite-only reception, where silence proves nothing) with 0 false alarms;
# coarser cells flagged ships that had simply sailed out of range (Skagerrak).
CELL_LAT, CELL_LON = 0.05, 0.1
LOOKAHEAD_HOURS = 1                    # "would it still have been heard an hour later?"

# Confirmation (added after the 14-day backtest): the coverage map above says where ships
# have *ever* been heard, which is too generous at the edges. So every silence must also
# pass this: around where the ship should have been 0.5-1.5 h after it went quiet, were
# other ships heard regularly by Norwegian stations at that same time?
NEARBY_BOX_DEG = 0.06                  # half-size of the box (~7 km each way; 0.12 let border cases through)
NEARBY_MIN_FIXES = 10                  # 'heard regularly' = at least this many positions in that hour
NEARBY_MIN_SHIPS = 2

# Offshore rule (beyond coast-station range): Norwegian satellite AIS hears merchant
# ships ~20 times a day. A merchant ship silent for OFFSHORE_GAP_HOURS inside Norway's
# EEZ / Svalbard zone, while ships around its expected position are still heard, counts.
# Fishing vessels are excluded: much of their offshore AIS is junk (implied 40-58 kn jumps).
OFFSHORE_GAP_HOURS = 12
MERCHANT_TYPES = range(70, 90)          # cargo 70-79, tanker 80-89
MAX_PLAUSIBLE_KN = 30
IMPOSSIBLE_KN = 60            # page tracks: a position that needs more than this to reach the next one is dropped
UNRELIABLE_SHARE = 0.25       # ... and a ship with this share of its positions dropped is marked unreliable
OFFSHORE_BOX_DEG = 0.45                 # ~50 km each way
OFFSHORE_WINDOW_H = (1, 7)              # hours after the last fix to look for other ships
OFFSHORE_MIN_FIXES = 3
TRACK_HOURS = 12                        # a ship must have an established track before going silent:
TRACK_MIN_FIXES = 8                     # >= 8 fixes in the 12 h before, no impossible jumps, valid courses


def parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def cell(lat, lon):
    return (math.floor(lat / CELL_LAT), math.floor(lon / CELL_LON))


def build_coverage(latest: list, tracks: list) -> set:
    """Grid cells where any ship has been heard by a coast station."""
    points = latest + [p for track in tracks for p in track]
    return {cell(p['latitude'], p['longitude']) for p in points
            if p.get('stream') in COAST and p.get('latitude') is not None}


def dead_reckon(lat, lon, speed_kn, course_deg, hours):
    nm = (speed_kn or 0) * hours
    lat2 = lat + nm / 60 * math.cos(math.radians(course_deg or 0))
    lon2 = lon + nm / 60 * math.sin(math.radians(course_deg or 0)) / max(math.cos(math.radians(lat)), 0.01)
    return lat2, lon2


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def went_quiet_inside_coverage(p: dict, coverage: set) -> bool:
    """Last heard by a coast station, and still in coverage an hour later."""
    if p.get('stream') not in COAST:
        return False
    ahead = dead_reckon(p['latitude'], p['longitude'], p.get('speedOverGround'),
                        p.get('courseOverGround'), LOOKAHEAD_HOURS)
    return cell(*ahead) in coverage


def heard_nearby(token: str, mmsi: str, details: dict) -> dict:
    """Other ships heard regularly near the silent ship's expected position in the hour after it went quiet."""
    t0 = parse_time(details['gap_start'])
    last = details['last_position']
    lat, lon = dead_reckon(last['lat'], last['lon'], details.get('last_speed_kn'), details.get('last_course'), 1.0)
    dlat = NEARBY_BOX_DEG
    dlon = dlat / max(math.cos(math.radians(lat)), 0.1)
    box = (lat - dlat, lat + dlat, lon - dlon, lon + dlon)
    a, b = t0 + timedelta(minutes=30), t0 + timedelta(minutes=90)
    ring = [[box[2], box[0]], [box[3], box[0]], [box[3], box[1]], [box[2], box[1]], [box[2], box[0]]]
    others = [m for m in barentswatch.fetch_mmsi_in_area(token, ring, iso(a), iso(b)) if str(m) != str(mmsi)][:15]

    def fixes(m):
        return sum(1 for p in barentswatch.fetch_track(token, m, iso(a), iso(b))
                   if p.get('stream') in COAST and box[0] <= p['latitude'] <= box[1] and box[2] <= p['longitude'] <= box[3])
    with ThreadPoolExecutor(6) as pool:
        counts = sorted(pool.map(fixes, others), reverse=True)
    regular = [c for c in counts if c >= NEARBY_MIN_FIXES]
    return {'ships': len(regular), 'positions': regular[:5], 'from': iso(a), 'to': iso(b)}


def heard_nearby_offshore(token: str, mmsi: str, details: dict) -> dict:
    """Other ships heard (any receiver, incl. satellite) around where this ship should be 3 h
    after its last fix, during hours 1-7 of its silence."""
    t0 = parse_time(details['gap_start'])
    last = details['last_position']
    lat, lon = dead_reckon(last['lat'], last['lon'], details.get('last_speed_kn'), details.get('last_course'), 3.0)
    if not zones.in_norwegian_zones(lat, lon):
        return {'ships': 0, 'positions': [], 'note': 'expected position outside Norwegian zones'}
    dlat = OFFSHORE_BOX_DEG
    dlon = dlat / max(math.cos(math.radians(lat)), 0.1)
    box = (lat - dlat, lat + dlat, lon - dlon, lon + dlon)
    a, b = t0 + timedelta(hours=OFFSHORE_WINDOW_H[0]), t0 + timedelta(hours=OFFSHORE_WINDOW_H[1])
    ring = [[box[2], box[0]], [box[3], box[0]], [box[3], box[1]], [box[2], box[1]], [box[2], box[0]]]
    others = [m for m in barentswatch.fetch_mmsi_in_area(token, ring, iso(a), iso(b)) if str(m) != str(mmsi)][:20]

    def fixes(m):
        return sum(1 for p in barentswatch.fetch_track(token, m, iso(a), iso(b))
                   if box[0] <= p['latitude'] <= box[1] and box[2] <= p['longitude'] <= box[3])
    with ThreadPoolExecutor(6) as pool:
        counts = sorted(pool.map(fixes, others), reverse=True)
    regular = [c for c in counts if c >= OFFSHORE_MIN_FIXES]
    return {'ships': len(regular), 'positions': regular[:5], 'from': iso(a), 'to': iso(b)}


def confirm(token: str, events: list) -> list:
    """Keep only silences inside reliable Norwegian coverage (src/zones.py) where other ships
    around were still being heard at the time (see NEARBY_*)."""
    kept = []
    for e in events:
        if e['details'].get('kind') == 'dark_offshore':
            try:
                e['details']['heard_nearby'] = heard_nearby_offshore(token, e['mmsi'], e['details'])
            except Exception as exc:
                print(f"  could not check coverage for {e['vessel_name']}: {exc}")
                continue
            e['details']['zone'] = 'offshore, inside Norwegian zones (satellite AIS)'
            if e['details']['heard_nearby']['ships'] >= NEARBY_MIN_SHIPS:
                kept.append(e)
            else:
                print(f"  {e['vessel_name']}: offshore silence not confirmed "
                      f"({e['details']['heard_nearby'].get('note') or 'too few other ships heard there'}), skipped")
            continue
        last = e['details']['last_position']
        ok, why = zones.reliable(last['lat'], last['lon'])
        e['details']['zone'] = why
        if not ok:
            print(f"  {e['vessel_name']}: went quiet {why}; may just have left Norwegian range, skipped")
            continue
        try:
            e['details']['heard_nearby'] = heard_nearby(token, e['mmsi'], e['details'])
        except Exception as exc:  # can't confirm -> don't claim
            print(f"  could not check coverage for {e['vessel_name']}: {exc}")
            continue
        if e['details']['heard_nearby']['ships'] >= NEARBY_MIN_SHIPS:
            kept.append(e)
        else:
            print(f"  {e['vessel_name']}: silence not confirmed (no other ships heard regularly there), skipped")
    return kept


def plausible_before(pts: list, i: int) -> bool:
    """An established, physically plausible track in the TRACK_HOURS before fix i.

    The backtest's offshore 'silences' were all junk: one-off sightings, 3-minute jumps of
    1,000 km, courses of 505 degrees. A ship that was never steadily tracked can't go silent."""
    t = parse_time(pts[i]['msgtime'])
    recent = [p for p in pts[:i + 1] if t - parse_time(p['msgtime']) <= timedelta(hours=TRACK_HOURS)]
    if len(recent) < TRACK_MIN_FIXES:
        return False
    if any((p.get('courseOverGround') or 0) > 360 for p in recent):
        return False
    for a, b in zip(recent, recent[1:]):
        h = (parse_time(b['msgtime']) - parse_time(a['msgtime'])).total_seconds() / 3600
        if h > 0 and distance_km(a['latitude'], a['longitude'], b['latitude'], b['longitude']) / 1.852 / h > MAX_PLAUSIBLE_KN:
            return False
    return (pts[i].get('speedOverGround') or 0) <= MAX_PLAUSIBLE_KN


def offshore_candidate(pts: list, i: int, ship: dict) -> bool:
    a = pts[i]
    return ((ship.get('ship_type_code') or 0) in MERCHANT_TYPES
            and zones.in_norwegian_zones(a['latitude'], a['longitude'])
            and plausible_before(pts, i))


def find_silences(ship: dict, track: list, coverage: set, now: datetime) -> list:
    """Return dark events for one ship: past silences (ended) and an ongoing one.

    Coastal rule: > GAP_HOURS while inside coast-station coverage.
    Offshore rule: > OFFSHORE_GAP_HOURS for merchant ships inside Norway's zones.
    Both are confirmed afterwards by confirm() (other ships heard there meanwhile)."""
    pts = sorted(track, key=lambda p: p['msgtime'])
    events = []

    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        hours = (parse_time(b['msgtime']) - parse_time(a['msgtime'])).total_seconds() / 3600
        if hours > GAP_HOURS and went_quiet_inside_coverage(a, coverage):
            events.append(('went_dark', a, b, hours, 'dark_coastal'))
        elif hours > OFFSHORE_GAP_HOURS and offshore_candidate(pts, i, ship):
            events.append(('went_dark', a, b, hours, 'dark_offshore'))

    if pts:
        hours = (now - parse_time(pts[-1]['msgtime'])).total_seconds() / 3600
        if hours > GAP_HOURS and went_quiet_inside_coverage(pts[-1], coverage):
            events.append(('dark_now', pts[-1], None, hours, 'dark_coastal'))
        elif hours > OFFSHORE_GAP_HOURS and offshore_candidate(pts, len(pts) - 1, ship):
            events.append(('dark_now', pts[-1], None, hours, 'dark_offshore'))

    out = []
    for kind, a, b, hours, rule in events:
        sanctioned = ship['watch'] == 'sanctioned'
        if kind == 'dark_now':
            severity = 'critical' if sanctioned else 'high'
        else:
            severity = 'high' if sanctioned else 'medium'
        out.append({
            'mmsi': ship['mmsi'],
            'vessel_name': ship['name'],
            'country': ship['country'],
            'watch': ship['watch'],
            'imo': ship['imo'],
            'sanction_sources': ship['sanction_sources'],
            'destination': ship['destination'],
            'anomaly_type': kind,
            'severity': severity,
            'detected_at': b['msgtime'] if b else iso(now),
            'details': {
                'kind': rule,
                'gap_start': a['msgtime'],
                'gap_end': b['msgtime'] if b else None,
                'gap_duration_minutes': round(hours * 60),
                'last_position': {'lat': round(a['latitude'], 4), 'lon': round(a['longitude'], 4)},
                'last_speed_kn': a.get('speedOverGround'),
                'last_course': a.get('courseOverGround'),
                'reappeared_position': ({'lat': round(b['latitude'], 4), 'lon': round(b['longitude'], 4)}
                                        if b else None),
                'moved_km': (round(distance_km(a['latitude'], a['longitude'], b['latitude'], b['longitude']), 1)
                             if b else None),
            },
        })
    return out


def previous_tracks() -> dict:
    """mmsi -> [(epoch_min, lat, lon)] from the last published watch.json (local copy, else the site)."""
    try:
        prev = json.loads(WATCH_OUT.read_text()) if WATCH_OUT.exists() else requests.get(PREV_WATCH_URL, timeout=30).json()
        t0 = parse_time(prev['updated']).timestamp() // 60
    except Exception as exc:
        print(f"  no previous tracks ({exc}); fetching {HISTORY_DAYS} days")
        return {}
    out = {}
    for s in prev.get('ships', []):
        pts = [(t0 - p[2], p[0], p[1]) for p in (s.get('history') or []) + (s.get('track') or []) if len(p) == 3]
        if pts:
            out[s['mmsi']] = pts
    return out


def clean(fixes: list, older: list) -> tuple:
    """([(epoch_min, lat, lon)] that can be true, number dropped). Dropped: courses over 360 degrees or reported speeds
    over IMPOSSIBLE_KN (corrupt messages), then, from the newest position back, any position that would need more than
    IMPOSSIBLE_KN to reach the next one kept. Seen 2026-12-08: a fishing vessel 'at' 84N and off Lofoten 24 min after
    a position 800 km away, all from satellites, courses of 368 and 468 degrees."""
    ok = [(parse_time(p['msgtime']).timestamp() // 60, p['latitude'], p['longitude']) for p in fixes
          if p.get('latitude') is not None and (p.get('courseOverGround') or 0) <= 360
          and (p.get('speedOverGround') or 0) <= IMPOSSIBLE_KN]
    pts = sorted(ok + older, reverse=True)
    keep = []
    for t, lat, lon in pts:
        if keep:
            h = (keep[-1][0] - t) / 60
            d = distance_km(lat, lon, keep[-1][1], keep[-1][2])
            if d > 5 and (h <= 0 or d / 1.852 / h > IMPOSSIBLE_KN):
                continue
        keep.append((t, lat, lon))
    return sorted(keep), len([p for p in fixes if p.get('latitude') is not None]) + len(older) - len(keep)


def page_track(fixes: list, older: list, now: datetime) -> tuple:
    """(track, history, dropped) for the page, oldest first, as [lat, lon, minutes_ago]: track is the last
    48 h (a point per 5 min for 2 h, then per 15 min), history 48 h to 7 days (a point per 2 h)."""
    now_min = now.timestamp() // 60
    pts, dropped = clean(fixes, older)
    keep, last = [], None
    for t, lat, lon in pts:
        step = next((st for limit, st in TRACK_STEPS_MIN if now_min - t <= limit), None)
        if step is None or (last is not None and t - last < step):
            continue
        keep.append([round(lat, 4), round(lon, 4), int(now_min - t)])
        last = t
    return [p for p in keep if p[2] <= WINDOW_HOURS * 60], [p for p in keep if p[2] > WINDOW_HOURS * 60], dropped


def write_watch(ships: list, tracks: list, anomalies: list, now: datetime, fetched=None, prev=None) -> None:
    """The one file the page reads: watched ships, their tracks, and dark events."""
    by_mmsi = {}
    for a in anomalies:  # newest first; prefer an ongoing silence over a past one
        cur = by_mmsi.get(a['mmsi'])
        if cur is None or (a['anomaly_type'] == 'dark_now' and cur['anomaly_type'] != 'dark_now'):
            by_mmsi[a['mmsi']] = a
    out = []
    for i, (ship, track) in enumerate(zip(ships, tracks)):
        a = by_mmsi.get(ship['mmsi'])
        dark = None
        if a:
            d = a['details']
            dark = {'now': a['anomaly_type'] == 'dark_now', 'hours': round(d['gap_duration_minutes'] / 60, 1),
                    'since': d['gap_start'], 'until': d['gap_end'], 'last': d['last_position'],
                    'reappeared': d['reappeared_position'], 'moved_km': d['moved_km']}
        ident = identity(ship['mmsi'], ship['name'], ship.get('imo'), SANCTIONED, sorted(track, key=lambda p: p['msgtime']))
        cut = (now - timedelta(hours=WINDOW_HOURS)).timestamp() // 60
        older = [p for p in (prev or {}).get(ship['mmsi'], []) if p[0] < cut]
        fixes = fetched[i] if fetched else track
        total = len(fixes) + len(older)
        last = ship.get('last') or {}
        heard = [p for p in fixes if p.get('latitude') is not None]
        sure = {id(p[6]) for p in confirmed([(parse_time(p['msgtime']).timestamp() / 60, p['latitude'], p['longitude'],
                                              p.get('speedOverGround'), p.get('courseOverGround'), p.get('stream'), p) for p in heard])}
        fits = [p for p in heard if id(p) in sure]               # src/confirmed.py
        if heard and not fits:
            older = []
        elif fits and any(p['msgtime'] == last.get('time') and id(p) not in sure for p in heard):     # its newest position does not count
            p = max(fits, key=lambda p: p['msgtime'])
            last = {'lat': round(p['latitude'], 4), 'lon': round(p['longitude'], 4), 'time': p['msgtime'],
                    'speed': p.get('speedOverGround'), 'course': p.get('courseOverGround')}
        line, history, dropped = page_track(fits, older, now)
        dropped = total - (len(fits) + len(older)) + dropped if fits else total
        bad_last = (last.get('course') or 0) > 360 or (last.get('speed') or 0) > IMPOSSIBLE_KN
        quality = ({'dropped': dropped, 'of': total,
                    'unreliable': bad_last or not (line or history) or (dropped >= 2 and dropped / total >= UNRELIABLE_SHARE)}
                   if dropped or bad_last else None)
        out.append({**ship, 'last': last, 'track': line, 'history': history, 'dark': dark, 'identity': ident, 'positions': quality})
    WATCH_OUT.write_text(json.dumps({'updated': iso(now), 'sources': {'ais': iso(now), **shadow_fleet_meta()},
                                     'ships': out}, separators=(',', ':')))
    seen = json.loads(SEEN.read_text()) if SEEN.exists() else {}
    for s in out:
        if (s['positions'] or {}).get('unreliable'):
            seen.pop(s['mmsi'], None)
            continue
        r = seen.setdefault(s['mmsi'], {'first': s['last']['time']})
        r.update(name=s['name'], watch=s['watch'], last=s['last']['time'], known_as=s['identity']['known_as'], imo=s.get('imo'),
                 flag=s['country'], ship_type=s['ship_type'])
    cutoff = iso(now - timedelta(days=8))
    SEEN.write_text(json.dumps({m: r for m, r in seen.items() if r['last'] >= cutoff}, indent=1, ensure_ascii=False))
    return out


def main() -> int:
    now = datetime.now(timezone.utc)
    token = barentswatch.get_token()
    latest = barentswatch.fetch_latest(token)
    try:                                   # not heard where it claims to be (src/radio.py); shadow mode: log and radar queue only
        radio.update(latest, now)
    except Exception as exc:
        print(f"  radio check failed: {exc}")
    sanctioned = load_shadow_fleet()
    global SANCTIONED
    SANCTIONED = sanctioned

    ships = []
    for v in latest:
        mmsi = str(v['mmsi'])
        watch = watch_label(mmsi, v.get('imoNumber'), v.get('shipType'), sanctioned)
        if watch:
            listing = sanctioned.get(str(v.get('imoNumber'))) if watch == 'sanctioned' else None
            ships.append({
                'mmsi': mmsi, 'name': v.get('name') or 'Unknown', 'watch': watch,
                'country': MMSI_COUNTRY_MAP.get(mmsi[:3], 'Unknown'), 'imo': v.get('imoNumber'),
                'ship_type': get_ship_type(v.get('shipType') or 0), 'ship_type_code': v.get('shipType'),
                'length_m': v.get('shipLength'),
                'destination': v.get('destination'),
                'sanction_sources': listing['sources'] if listing else None,
                'sanction_url': listing.get('url') if listing else None,
                'last': {'lat': round(v['latitude'], 4), 'lon': round(v['longitude'], 4),
                         'time': v['msgtime'], 'speed': v.get('speedOverGround'),
                         'course': v.get('courseOverGround')},
            })

    # every other ship heard in the last 2 h, positions only: faint dots on the page's map
    watched = {s['mmsi'] for s in ships}
    others = [[round(v['latitude'], 3), round(v['longitude'], 3)] for v in latest
              if v.get('latitude') is not None and str(v['mmsi']) not in watched and not str(v['mmsi']).startswith('99')
              and now - datetime.fromisoformat(v['msgtime'].replace('Z', '+00:00')) < timedelta(hours=2)]
    (WATCH_OUT.parent / 'others.json').write_text(json.dumps({'updated': iso(now), 'ships': others}, separators=(',', ':')))

    start, end = iso(now - timedelta(hours=WINDOW_HOURS)), iso(now)
    prev = previous_tracks()
    first_seen = iso(now - timedelta(days=HISTORY_DAYS))

    def fetch(ship):   # 7 days the first time a ship is seen (its tail on the map), else 48 h
        try:
            return barentswatch.fetch_track(token, ship['mmsi'], start if ship['mmsi'] in prev else first_seen, end)
        except Exception as exc:  # one failed track shouldn't sink the run
            print(f"  track fetch failed for {ship['name']}: {exc}")
            return []

    with ThreadPoolExecutor(8) as pool:
        fetched = list(pool.map(fetch, ships))
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    tracks = [[p for p in t if parse_time(p['msgtime']) >= cutoff] for t in fetched]   # all checks use 48 h
    coverage = build_coverage(latest, tracks)
    checked = [(s, t) for s, t in zip(ships, tracks) if s['watch'] in CHECKED]   # not Norwegian military/police
    anomalies = [e for ship, track in checked
                 for e in find_silences(ship, track, coverage, now)]
    anomalies = confirm(token, anomalies)
    anomalies.sort(key=lambda a: a['detected_at'], reverse=True)

    severity = {'critical': 0, 'high': 0, 'medium': 0, 'low': 0}
    for a in anomalies:
        severity[a['severity']] += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        'timestamp': iso(now),
        'window_hours': WINDOW_HOURS,
        'vessels_analyzed': len(ships),
        'anomalies_detected': len(anomalies),
        'anomalies': anomalies,
        'statistics': {
            'dark_now': sum(a['anomaly_type'] == 'dark_now' for a in anomalies),
            'went_dark': sum(a['anomaly_type'] == 'went_dark' for a in anomalies),
        },
        'severity_breakdown': severity,
    }, indent=2))

    watched = write_watch(ships, tracks, anomalies, now, fetched, prev)
    try:
        archive.note_ships(ships)          # the long record of names, IMO numbers and dates (data/archive/ships.json)
    except Exception as exc:
        print(f"  ship record not updated: {exc}")

    cases = case_store.load()
    changed = case_store.update_from_events(cases, ships, anomalies, now)
    infra = [e for ship, track in checked for e in infra_watch.find_events(ship, track)]
    changed += case_store.update_from_infra(cases, infra)
    changed += case_store.update_from_identity(cases, [s for s in watched if s['watch'] in CHECKED], now)
    for e in infra:
        print(f"  over infrastructure: {e['name']} {e['start'][5:16]} {e['minutes']} min "
              f"{e['speed_min']}-{e['speed_max']} kn over {', '.join(e['lines'])}")
    case_store.save(cases)
    print(f"Cases: {len(cases)} total, {changed} changes this run")

    print(f"Watched ships: {len(checked)} (+{len(ships) - len(checked)} Norwegian military/police shown)  |  dark events: {len(anomalies)}  -> {OUT.name}, {WATCH_OUT.name}")
    for a in anomalies:
        d = a['details']
        print(f"  {a['anomaly_type']:9s} {a['vessel_name']:22s} ({a['watch']}) "
              f"silent {d['gap_duration_minutes'] / 60:.1f} h from {d['gap_start'][:16]} "
              f"at {d['last_position']['lat']}N {d['last_position']['lon']}E")
    return 0


if __name__ == '__main__':
    sys.exit(main())
