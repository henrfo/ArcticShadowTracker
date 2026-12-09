#!/usr/bin/env python3
"""
Two checks on a ship's own AIS, for each open position finding (radar shows no ship at its AIS position), and one
across findings.

1. Radio range. Each AIS message records the network that received it: Norwegian land stations or satellites.
   Land stations hear ships about 40 to 70 nm away. If they stop receiving a ship while they keep receiving other
   ships at the positions it broadcasts, the transmitter is not where its messages say. This also answers GPS
   jamming: jamming corrupts the position a ship reports, not how far its signal reaches. Each such silence (over
   SILENCE_H hours) is kept with its start and end, so it stays on the record when land stations hear the ship again
   (JASMINE 8: silent from 28 Nov 12:37 UTC, heard by land stations again from 9 Dec 02:01 UTC).
2. Generated track. GPS positions jitter by metres. Measured as the median distance of each position from the line
   through its two neighbours. Tested 5-8 Dec 2026 on 75 ships from the live feed: ordinary ships 2.6 m or more,
   even slow ones; AIS buoys on fishing nets 0.7-1.1 m. Below 0.5 m over 50 or more positions, the track is
   computed, not measured.
3. Near other findings. When radar sees a ship of one open finding within LINK_KM of where another finding's ship was
   last at a true position, within LINK_DAYS after, both findings say so. If that other ship still transmits, the
   radio check is run at the image: if land stations received ships around the spot in the LINK_HOURS either side
   and not that ship, while satellites did, its transmitter was not on the ship radar saw. When radar measured the ship
   it saw and the other ship's length is known, both lengths are given.

    python scripts/ais_checks.py

Stored in each case as 'radio', 'track' and 'links', with the sentences shown on the page. BarentsWatch keeps tracks for 14 days, so past days keep their stored
result.
"""

import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'scripts'))
from src import barentswatch, cases as case_store  # noqa: E402
from pages import is_finding, nm, silence_words, utc  # noqa: E402

KEEP_DAYS = 13                 # BarentsWatch keeps 14 days of tracks
RING_LAT = 0.3                 # other ships within about 33 km of the claimed position
OTHERS_PER_DAY = 12
JITTER_MAX_M = 0.5
JITTER_MIN_N = 50
MIN_SPEED_KN = 0.3
MAX_GAP_S = 3600
HEARD_MIN = 100                # land-station positions of other ships needed to say the area is covered
HEARD_MIN_SHIPS = 3
SILENCE_H = 24                 # land stations received nothing from the ship this long, while satellites did
LAND_STREAMS = ('terra', 'offshore')
LINK_KM = 30                   # a radar sighting this close to where another finding's ship was last at a true position
LINK_DAYS = 14                 # ... and at most this long after it
LINK_HOURS = 1                 # radio check at a sighting: messages this many hours either side of the image
LINK_LAND_MIN = 20             # land-station positions of other ships near the spot needed to call it covered


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def jitter(track: list) -> tuple:
    """(median metres off the line through the neighbours, number of positions measured)."""
    t = sorted(track, key=lambda p: p['msgtime'])
    out = []
    for a, b, c in zip(t, t[1:], t[2:]):
        if min(a.get('speedOverGround') or 0, b.get('speedOverGround') or 0, c.get('speedOverGround') or 0) < MIN_SPEED_KN:
            continue
        ta, tb, tc = (ts(x['msgtime']).timestamp() for x in (a, b, c))
        if tc - ta > 2 * MAX_GAP_S or tb == ta or tc == tb:
            continue
        k = math.cos(math.radians(b['latitude']))
        xy = lambda p: np.array([p['longitude'] * 111_320 * k, p['latitude'] * 111_320])
        A, B, C = xy(a), xy(b), xy(c)
        out.append(float(np.linalg.norm(B - (A + (tb - ta) / (tc - ta) * (C - A)))))
    return (round(float(np.median(out)), 2) if out else None), len(out)


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a = (math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
         * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(a))


def others_heard(bw: str, mmsi: str, start: str, end: str, lat: float, lon: float) -> dict:
    """Land-station and satellite positions of other ships near (lat, lon) between two UTC times."""
    dl = RING_LAT / max(math.cos(math.radians(lat)), 0.1)
    ring = [[lon - dl, lat - RING_LAT], [lon + dl, lat - RING_LAT], [lon + dl, lat + RING_LAT], [lon - dl, lat + RING_LAT],
            [lon - dl, lat - RING_LAT]]
    ships = [str(m) for m in barentswatch.fetch_mmsi_in_area(bw, ring, start, end) if str(m) != mmsi][:OTHERS_PER_DAY]
    land = sat = 0
    heard = []
    for m in ships:
        near = [p for p in barentswatch.fetch_track(bw, m, start, end)
                if abs(p['latitude'] - lat) < RING_LAT and abs(p['longitude'] - lon) < dl]
        n_land = sum(p.get('stream') == 'terra' for p in near)
        land += n_land
        sat += sum(p.get('stream') == 'satellite' for p in near)
        if n_land:
            heard.append(m)
    return {'lat': round(lat, 3), 'lon': round(lon, 3), 'land': land, 'satellite': sat, 'heard': heard}


def silences(track: list, now: datetime) -> list:
    """Stretches of more than SILENCE_H hours in which land stations received nothing from the ship while satellites
    did: [{'from': last land message, 'to': next land message or None, 'to_at', 'satellite': messages in between}]."""
    out, land, sat = [], None, 0
    for p in track:
        if p.get('stream') in LAND_STREAMS:
            if land and sat and ts(p['msgtime']) - ts(land) > timedelta(hours=SILENCE_H):
                out.append({'from': land, 'to': p['msgtime'][:19] + 'Z', 'to_at': [round(p['latitude'], 4), round(p['longitude'], 4)],
                            'satellite': sat})
            land, sat = p['msgtime'][:19] + 'Z', 0
        elif p.get('stream') == 'satellite':
            sat += 1
    if land and sat and now - ts(land) > timedelta(hours=SILENCE_H):
        out.append({'from': land, 'to': None, 'to_at': None, 'satellite': sat})
    return out


def keep_silences(r: dict, track: list, now: datetime) -> None:
    """Merge the silences in this track with those stored (older ones fall out of the 14-day history), count the other
    ships land stations received near the ship's positions in each (r['days']), and put them in words (scripts/pages.py)."""
    got = {x['from']: x for x in r.get('silences', [])}
    found = silences(track, now)
    for x in found:
        got[x['from']] = x
    first_land = next((p for p in track if p.get('stream') in LAND_STREAMS), None)
    for x in got.values():               # still open, but began before this track: ended by the first land message in it
        if x['to'] is None and x['from'] not in {f['from'] for f in found} and first_land and first_land['msgtime'] > x['from']:
            x['to'], x['to_at'] = first_land['msgtime'][:19] + 'Z', [round(first_land['latitude'], 4), round(first_land['longitude'], 4)]
    for x in got.values():
        days = [v for d, v in r['days'].items() if x['from'][:10] <= d <= (x['to'] or iso(now))[:10]]
        x['others'] = {'land': sum(v['land'] for v in days), 'ships': len({m for v in days for m in v.get('heard', [])})}
        x['not_heard'] = x['others']['land'] >= HEARD_MIN and x['others']['ships'] >= HEARD_MIN_SHIPS
    r['silences'] = sorted(got.values(), key=lambda x: x['from'])
    r['words'] = silence_words(r)


def check(bw: str, c: dict, now: datetime) -> None:
    since = ts(c['since'])
    jump = ts(c['ais_jump']['time']) if c.get('ais_jump') else None
    start = min(since, jump) if jump and since - jump < timedelta(days=3) else since
    t0 = max(start - timedelta(days=2), now - timedelta(days=KEEP_DAYS))
    track = sorted(barentswatch.fetch_track(bw, c['mmsi'], iso(t0), iso(now)), key=lambda p: p['msgtime'])
    if not track:
        return

    # 1. radio range
    land = [p for p in track if p.get('stream') == 'terra']
    r = c.get('radio') or {'days': {}}
    if land:
        r['last_land'] = land[-1]['msgtime'][:19] + 'Z'
    last = ts(r['last_land']) if r.get('last_land') else t0
    after = [p for p in track if ts(p['msgtime']) > last]
    r['satellite_since'] = sum(p.get('stream') == 'satellite' for p in after)
    day = (last + timedelta(days=1)).date()
    while day <= now.date():
        d = day.isoformat()
        mine = [p for p in after if p['msgtime'].startswith(d)]
        if mine and (d not in r['days'] or d >= (now - timedelta(days=1)).date().isoformat()):
            try:
                r['days'][d] = others_heard(bw, c['mmsi'], f'{d}T00:00:00Z', f'{d}T23:59:59Z', float(np.median([p['latitude'] for p in mine])),
                                            float(np.median([p['longitude'] for p in mine])))
            except Exception as exc:
                print(f"  {c['name']} {d}: {exc}")
        day += timedelta(days=1)
    days = r['days'].values()
    r['others'] = {'land': sum(x['land'] for x in days), 'satellite': sum(x['satellite'] for x in days),
                   'ships': len({m for x in days for m in x.get('heard', [])})}
    r['not_heard'] = bool(r.get('last_land') and now - ts(r['last_land']) > timedelta(hours=24)
                          and r['others']['land'] >= HEARD_MIN and r['others']['ships'] >= HEARD_MIN_SHIPS)
    keep_silences(r, track, now)
    r['checked'] = iso(now)
    c['radio'] = r

    # 2. generated track: positions since the finding began
    j, n = jitter([p for p in track if ts(p['msgtime']) >= since])
    jb, nb = jitter([p for p in track if ts(p['msgtime']) < start])
    if j is not None:
        c['track'] = {'jitter_m': j, 'n': n, 'from': c['since'], 'before_m': jb if nb >= JITTER_MIN_N else None,
                      'generated': j < JITTER_MAX_M and n >= JITTER_MIN_N and (c.get('length_m') or 0) >= 60,
                      'checked': iso(now)}


def last_true(c: dict) -> tuple:
    """Where an open finding's ship was last at a true position, and how to say it."""
    j = c.get('ais_jump') or {}
    if c.get('kind') == 'position_unconfirmed' and j.get('from'):
        return j['from'], 'was last on its own track, before its AIS position jumped'
    if c.get('kind') not in ('position_unconfirmed', 'no_ais', 'identity') and c.get('mmsi'):
        return {**c['last'], 'time': c['since']}, 'went quiet on AIS'
    return None, None


def sightings(c: dict) -> list:
    """Radar images of the ship of a finding: (time, lat, lon, length in m or None)."""
    if c.get('kind') == 'no_ais':
        return [(x['time'], x['other']['lat'], x['other']['lon'], x['other'].get('length_m'))
                for x in c.get('checks', []) if x['result'] == 'beside']
    return [(r['time'], r['echo']['lat'], r['echo']['lon'], r['echo'].get('length_m')) for r in c.get('radar', [])
            if r.get('verdict') == 'found' and (r.get('echo') or {}).get('lat') is not None]


def radar_length(c: dict) -> list | None:
    """[shortest, longest] that radar measured the ship of a finding at, over its images."""
    if c.get('radar_length_m'):
        return c['radar_length_m']
    lengths = sorted(x[3] for x in sightings(c) if x[3])
    return [lengths[0], lengths[-1]] if lengths else None


def size_words(measured: list | None, length: int | None, seen: str, other: str) -> str:
    if not measured or not length:
        return ''
    m = f"{measured[0]} m" if measured[0] == measured[1] else f"{measured[0]} to {measured[1]} m"
    return f" Radar measured {seen} at {m}; {other} is {length} m long."


def seen_as(c: dict) -> str:
    if c.get('kind') == 'no_ais' and c.get('beside'):
        return f"the ship not on AIS beside {c['beside']['name']} ({c['ref']})"
    return f"{c['name']} without AIS ({c['ref']})"


def link_radio(bw: str, a: dict, t: str, lat: float, lon: float) -> dict:
    """Who received ship a, and other ships around (lat, lon), in the LINK_HOURS either side of t."""
    w0, w1 = iso(ts(t) - timedelta(hours=LINK_HOURS)), iso(ts(t) + timedelta(hours=LINK_HOURS))
    own = barentswatch.fetch_track(bw, a['mmsi'], w0, w1)
    o = others_heard(bw, a['mmsi'], w0, w1, lat, lon)
    return {'own_land': sum(p.get('stream') in ('terra', 'offshore') for p in own),
            'own_satellite': sum(p.get('stream') == 'satellite' for p in own), 'land': o['land'], 'ships': len(o['heard'])}


def radio_words(r: dict, who: str, ship: str) -> str:
    if not r or not r['own_satellite']:
        return ''
    span = f"In the {2 * LINK_HOURS} hours around that image"
    if not r['own_land'] and r['land'] >= LINK_LAND_MIN and r['ships'] >= HEARD_MIN_SHIPS:
        return (f" {span}, land stations received {r['land']:,} positions from {r['ships']} ships near there and none from "
                f"{who}, whose {r['own_satellite']:,} positions came through satellites: its transmitter was not on {ship}.")
    return (f" {span}, land stations received {r['own_land']:,} positions from {who} and {r['land']:,} from "
            f"{r['ships']} other ships near there.")


def links(bw: str, cases: list, now: datetime) -> int:
    """Rebuild 'links' on every open finding. Radio results are kept: BarentsWatch keeps tracks for 14 days only."""
    open_ = [c for c in cases if c.get('ref') and is_finding(c)]
    old = {l['key']: l.get('radio') for c in open_ for l in c.get('links', []) if l.get('key')}
    new = {c['ref']: [] for c in open_}
    for a in open_:
        place, how = last_true(a)
        if not place:
            continue
        for b in open_:
            if b is a or (b.get('mmsi') and b.get('mmsi') == a.get('mmsi')):
                continue
            near = [(km(place['lat'], place['lon'], lat, lon), t, lat, lon) for t, lat, lon, _ in sightings(b)
                    if timedelta(0) < ts(t) - ts(place['time']) <= timedelta(days=LINK_DAYS)]
            near = [x for x in near if x[0] <= LINK_KM]
            if not near:
                continue
            d, t, lat, lon = min(near)
            key = f"{a['ref']}|{b['ref']}|{t}"
            r = old.get(key)
            if r is None and a.get('kind') == 'position_unconfirmed' and a.get('mmsi') and now - ts(t) < timedelta(days=KEEP_DAYS):
                try:
                    r = link_radio(bw, a, t, lat, lon)
                except Exception as exc:
                    print(f"  link {key}: {exc}")
            when = utc(place['time'])[:10]
            where = {'place': {'lat': place['lat'], 'lon': place['lon'], 'time': place['time']},   # for the map: a line between
                     'at': {'lat': lat, 'lon': lon}}                                          # the two places
            new[b['ref']].append({'key': key, 'ref': a['ref'], 'time': t, 'km': round(d, 1), 'radio': r, **where, 'text':
                f"{utc(t)}: {nm(d)} from where {a['name']} ({a['ref']}) {how}, on {when}."
                + size_words(radar_length(b), a.get('length_m'), 'this ship', a['name'])
                + radio_words(r, a['name'], 'this ship')})
            new[a['ref']].append({'key': key, 'ref': b['ref'], 'time': t, 'km': round(d, 1), 'radio': r, **where, 'text':
                f"{utc(t)}: radar saw {seen_as(b)} {nm(d)} from where this ship {how}, on {when}."
                + size_words(radar_length(b), a.get('length_m'), 'that ship', 'this ship')
                + radio_words(r, 'this ship', 'that ship')})
    for c in open_:
        if new[c['ref']]:
            c['links'] = sorted(new[c['ref']], key=lambda l: l['time'])
        else:
            c.pop('links', None)
    for c in open_:
        for l in c.get('links', []):
            print(f"  {c['ref']}: {l['text']}")
    return sum(len(v) for v in new.values()) // 2


def main() -> int:
    now = datetime.now(timezone.utc)
    cases = case_store.load()
    bw = barentswatch.get_token()
    done = 0
    for c in cases:
        if c.get('kind') != 'position_unconfirmed' or c.get('status') == 'ended' or not is_finding(c) or not c.get('mmsi'):
            continue
        try:
            check(bw, c, now)
        except Exception as exc:
            print(f"  {c['name']}: {exc}")
            continue
        r, t = c.get('radio') or {}, c.get('track') or {}
        print(f"  {c.get('ref')} {c['name']}: land stations last {r.get('last_land')}, satellite only since: "
              f"{r.get('satellite_since')}; others near its positions: {r.get('others')} -> not heard: {r.get('not_heard')}; "
              f"track jitter {t.get('jitter_m')} m over {t.get('n')} (before {t.get('before_m')}) -> generated: {t.get('generated')}")
        done += 1
    try:
        n = links(bw, cases, now)
    except Exception as exc:
        print(f"  links: {exc}")
        n = 0
    case_store.save(cases)
    print(f"{done} position findings checked; {n} links between findings")
    return 0


if __name__ == '__main__':
    sys.exit(main())
