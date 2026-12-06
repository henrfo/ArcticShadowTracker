#!/usr/bin/env python3
"""
Backtest: run the live pipeline over the last 14 days of AIS history (BarentsWatch keeps
about 14 days) and investigate every silence with radar, as if it had been live.

    1. Every ship heard in Norwegian waters, day by day.
    2. Keep watched ships: sanctioned (IMO via the live feed, or MMSI listed by
       OpenSanctions), Russian, Chinese, shadow-flag tankers.
    3. Same silence detector as the AIS job (detect_anomalies.find_silences).
    4. Same radar check as the radar job (investigate.check) for each silence.

Cases are written to data/cases.json marked 'backtest' and as already notified,
so no GitHub issues are posted for past events.

Limitation: a sanctioned ship that is no longer in the live feed and has no MMSI in
OpenSanctions can't be recognised (AIS history has MMSI, not IMO).
"""

import csv
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / 'scripts'))
sys.path.insert(0, str(BASE / 'scripts' / 'suspicious_activity_detection'))
import detect_anomalies as D   # noqa: E402
import investigate as I        # noqa: E402
from src import barentswatch, cases as case_store, copernicus, infrastructure  # noqa: E402,F401
from src.ais_ship_types import get_ship_type  # noqa: E402
from src.mmsi_country_reference import MMSI_COUNTRY_MAP  # noqa: E402
from src.watchlist import (CHINA_PREFIXES, RUSSIA_PREFIXES, SHADOW_FLAG_PREFIXES,  # noqa: E402
                           load_shadow_fleet, watch_label)

DAYS = 14
ZONE = [[-5, 56], [40, 56], [40, 82], [-5, 82], [-5, 56]]
CACHE = BASE / 'data' / 'backtest_cache'      # git-ignored; avoids re-downloading tracks
MAX_RADAR_IMAGES = 60


def sanctioned_mmsis() -> dict:
    """MMSI -> IMO for sanctioned vessels where OpenSanctions lists an MMSI."""
    text = requests.get('https://data.opensanctions.org/datasets/latest/maritime/maritime.csv', timeout=120).text
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        if r['mmsi'] and r['imo'] and ('sanction' in r['risk'] or 'mare.shadow' in r['risk']):
            for m in r['mmsi'].split(';'):
                out[m.strip()] = r['imo'].replace('IMO', '').strip()
    return out


def main() -> int:
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=DAYS)
    CACHE.mkdir(parents=True, exist_ok=True)
    token = barentswatch.get_token()
    sanctioned = load_shadow_fleet()

    # 1. who was here (6 h windows: whole-day queries over the whole zone time out)
    windows = [(start + timedelta(hours=6 * i), min(start + timedelta(hours=6 * (i + 1)), now))
               for i in range(DAYS * 4 + 1) if start + timedelta(hours=6 * i) < now]

    def heard_in(w, tries=4):
        for attempt in range(tries):
            try:
                return set(map(str, barentswatch.fetch_mmsi_in_area(token, ZONE, D.iso(w[0]), D.iso(w[1]))))
            except requests.HTTPError as exc:
                if attempt == tries - 1:
                    print(f"  giving up on {D.iso(w[0])}: {exc}")
                    return set()
                time.sleep(5 * (attempt + 1))
    with ThreadPoolExecutor(2) as pool:
        heard = set().union(*pool.map(heard_in, windows))
    latest = {str(v['mmsi']): v for v in barentswatch.fetch_latest(token)}
    listed = sanctioned_mmsis()
    print(f"{len(heard)} ships heard in {DAYS} days")

    # 2. candidates (tanker check for shadow flags needs the track, done below)
    def imo_of(m):
        return (latest.get(m) or {}).get('imoNumber') or listed.get(m)
    candidates = [m for m in heard if m[:3] in RUSSIA_PREFIXES | CHINA_PREFIXES | set(SHADOW_FLAG_PREFIXES)
                  or (imo_of(m) and str(imo_of(m)) in sanctioned)]
    print(f"{len(candidates)} candidate ships (sanctioned / Russian / Chinese / shadow-flag)")

    def track(m):
        f = CACHE / f'{m}.json'
        if not f.exists():
            f.write_text(json.dumps(barentswatch.fetch_track(token, m, D.iso(start), D.iso(now))))
        return json.loads(f.read_text())
    with ThreadPoolExecutor(8) as pool:
        tracks = dict(zip(candidates, pool.map(track, candidates)))

    ships, ship_tracks = [], []
    for m, tr in tracks.items():
        if not tr:
            continue
        p = max(tr, key=lambda x: x['msgtime'])
        watch = watch_label(m, imo_of(m), p.get('shipType'), sanctioned)
        if not watch:
            continue
        listing = sanctioned.get(str(imo_of(m))) if watch == 'sanctioned' else None
        ships.append({'mmsi': m, 'name': p.get('name') or (latest.get(m) or {}).get('name') or 'Unknown',
                      'watch': watch, 'country': MMSI_COUNTRY_MAP.get(m[:3], 'Unknown'), 'imo': imo_of(m),
                      'ship_type': get_ship_type(p.get('shipType') or 0), 'ship_type_code': p.get('shipType'),
                      'length_m': (latest.get(m) or {}).get('shipLength'),
                      'destination': (latest.get(m) or {}).get('destination'),
                      'sanction_sources': listing['sources'] if listing else None})
        ship_tracks.append(tr)
    by_watch = {}
    for s in ships:
        by_watch[s['watch']] = by_watch.get(s['watch'], 0) + 1
    print(f"{len(ships)} watched ships with tracks: {by_watch}")

    if '--infra' in sys.argv:            # cable/pipeline behaviour only (dry run unless --save)
        from src import infra_watch
        found = []
        for s, tr in zip(ships, ship_tracks):
            for e in infra_watch.find_events(s, tr):
                found.append(e)
                ctx = e['stopped_after']
                print(f"  {e['start'][5:16]} {e['name'][:18]:18s} {e['watch']:18s} {','.join(e['types']):18s} "
                      f"{e['minutes']:5d} min {e['speed_min']}-{e['speed_max']} kn (before {e['speed_before']}, after {e['speed_after']}) "
                      f"over {', '.join(e['lines'])[:60]} | stopped after: {(ctx or {}).get('near')}")
        if '--save' in sys.argv:
            cases = case_store.load()
            before = {c['id'] for c in cases}
            case_store.update_from_infra(cases, found)
            new = [c for c in cases if c['id'] not in before]
            cop = copernicus.get_token()
            for c in new:
                c['backtest'] = True
                c['notified'] = {'opened': True, 'radar': 0, 'closed': True}
                I.check_infra(c, now, cop, token, 4)
            case_store.save(cases)
            print(f"saved {len(new)} infrastructure cases (backtest, no issues)")
        return 0

    # 3. silences, same rule as live
    coverage = D.build_coverage(list(latest.values()), ship_tracks)
    events = [e for s, tr in zip(ships, ship_tracks) for e in D.find_silences(s, tr, coverage, now)]
    print(f"{len(events)} silences before confirmation")
    events = D.confirm(token, events)
    if '--dry-run' in sys.argv:          # list what would be found; don't touch data/cases.json
        for e in sorted(events, key=lambda e: e['details']['gap_start']):
            d = e['details']
            print(f"  {d['kind']:13s} {d['gap_start'][5:16]} {e['vessel_name'][:20]:20s} {e['watch']:10s} "
                  f"{d['gap_duration_minutes'] / 60:6.1f} h at {d['last_position']['lat']},{d['last_position']['lon']} "
                  f"{d.get('last_speed_kn')} kn | heard nearby: {d['heard_nearby']['ships']} {d['heard_nearby']['positions']}")
        return 0
    cases = []
    case_store.update_from_events(cases, ships, events, now)
    for c in cases:
        c['backtest'] = True
        c['notified'] = {'opened': True, 'radar': 0, 'closed': True}
    print(f"{len(events)} silences -> {len(cases)} cases")

    # 4. radar, same check as live
    cop = copernicus.get_token()
    budget = MAX_RADAR_IMAGES
    for c in sorted(cases, key=lambda c: (c['watch'] != 'sanctioned', c['since'])):
        budget -= I.investigate_case(c, now, cop, token, budget)
        c['notified']['radar'] = len(c['radar'])

    # keep live cases, replace previous backtest cases
    live = [c for c in case_store.load() if not c.get('backtest')]
    case_store.save(live + cases)
    verdicts = {}
    for c in cases:
        for r in c['radar']:
            verdicts[r['verdict']] = verdicts.get(r['verdict'], 0) + 1
    print(f"radar checks: {sum(verdicts.values())} {verdicts}  (budget left {budget})")
    for c in sorted(cases, key=lambda c: c['since']):
        hrs = (case_store.silence_end(c, now) - I.parse(c['since'])).total_seconds() / 3600
        rad = ', '.join(f"{r['time'][5:16]} {r['verdict']}" + (f" ({r['echo']['km_from_expected']} km)" if r['echo'] else '')
                        for r in c['radar']) or 'no radar image in window'
        near = f"{c['near']['km']} km from {c['near']['kind']}" if c.get('near') else ''
        print(f"  {c['since'][5:16]} {c['name'][:20]:20s} {c['watch']:18s} {c['status']:5s} {hrs:5.1f} h  {near:28s} | {rad}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
