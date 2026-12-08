#!/usr/bin/env python3
"""
Two checks on a ship's own AIS, for each open position finding (radar shows no ship at its AIS position).

1. Radio range. Each AIS message records the network that received it: Norwegian land stations or satellites.
   Land stations hear ships about 40 to 70 nm away. If they stop receiving a ship while they keep receiving other
   ships at the positions it broadcasts, the transmitter is not where its messages say. This also answers GPS
   jamming: jamming corrupts the position a ship reports, not how far its signal reaches.
2. Generated track. GPS positions jitter by metres. Measured as the median distance of each position from the line
   through its two neighbours. Tested 5-8 Dec 2026 on 75 ships from the live feed: ordinary ships 2.6 m or more,
   even slow ones; AIS buoys on fishing nets 0.7-1.1 m. Below 0.5 m over 50 or more positions, the track is
   computed, not measured.

    python scripts/ais_checks.py

Stored in each case as 'radio' and 'track'. BarentsWatch keeps tracks for 14 days, so past days keep their stored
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
from pages import is_finding  # noqa: E402

KEEP_DAYS = 13                 # BarentsWatch keeps 14 days of tracks
RING_LAT = 0.3                 # other ships within about 33 km of the claimed position
OTHERS_PER_DAY = 12
JITTER_MAX_M = 0.5
JITTER_MIN_N = 50
MIN_SPEED_KN = 0.3
MAX_GAP_S = 3600
HEARD_MIN = 100                # land-station positions of other ships needed to say the area is covered
HEARD_MIN_SHIPS = 3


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


def others_heard(bw: str, mmsi: str, day: str, lat: float, lon: float) -> dict:
    """Land-station and satellite positions of other ships near (lat, lon) on one day."""
    dl = RING_LAT / max(math.cos(math.radians(lat)), 0.1)
    ring = [[lon - dl, lat - RING_LAT], [lon + dl, lat - RING_LAT], [lon + dl, lat + RING_LAT], [lon - dl, lat + RING_LAT],
            [lon - dl, lat - RING_LAT]]
    start, end = f'{day}T00:00:00Z', f'{day}T23:59:59Z'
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
                r['days'][d] = others_heard(bw, c['mmsi'], d, float(np.median([p['latitude'] for p in mine])),
                                            float(np.median([p['longitude'] for p in mine])))
            except Exception as exc:
                print(f"  {c['name']} {d}: {exc}")
        day += timedelta(days=1)
    days = r['days'].values()
    r['others'] = {'land': sum(x['land'] for x in days), 'satellite': sum(x['satellite'] for x in days),
                   'ships': len({m for x in days for m in x.get('heard', [])})}
    r['not_heard'] = bool(r.get('last_land') and now - ts(r['last_land']) > timedelta(hours=24)
                          and r['others']['land'] >= HEARD_MIN and r['others']['ships'] >= HEARD_MIN_SHIPS)
    r['checked'] = iso(now)
    c['radio'] = r

    # 2. generated track: positions since the finding began
    j, n = jitter([p for p in track if ts(p['msgtime']) >= since])
    jb, nb = jitter([p for p in track if ts(p['msgtime']) < start])
    if j is not None:
        c['track'] = {'jitter_m': j, 'n': n, 'from': c['since'], 'before_m': jb if nb >= JITTER_MIN_N else None,
                      'generated': j < JITTER_MAX_M and n >= JITTER_MIN_N and (c.get('length_m') or 0) >= 60,
                      'checked': iso(now)}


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
    case_store.save(cases)
    print(f"{done} position findings checked")
    return 0


if __name__ == '__main__':
    sys.exit(main())
