#!/usr/bin/env python3
"""
One data file per finding, so that anyone can repeat the check: data/evidence/<ref>.json, published at finding/<ref>.json.

It holds the ship's AIS positions from START_DAYS before the first image to the end, each with who received it, every
radar check whatever it showed, the names of the satellite scenes, and how many other ships land stations heard each day.
BarentsWatch keeps AIS for 14 days, so this runs in every radar job and adds the new positions while a finding is open.
Positions of Norwegian military and police ships are given only at the times of the images.

    python scripts/evidence.py            every finding that is open, or ended but not yet complete
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
from pages import EVIDENCE, PAGE, is_finding  # noqa: E402
from src import archive, barentswatch, cases as case_store, kystdatahuset  # noqa: E402
from src.ais_ship_types import get_ship_type  # noqa: E402

START_DAYS = 2
AIS_DAYS = 13
OLD_BOX_DEG = 0.7         # AIS older than that: Kystdatahuset, asked for this far around each image's position


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def iso(t: datetime) -> str:
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def older(mmsi: str, checks: list, start: datetime, end: datetime) -> list:
    """Positions from Kystdatahuset for a time BarentsWatch no longer has, around the image positions. It does not say who
    received them."""
    at = [(parse(c['time']), (c.get('ais') or c.get('ship'))) for c in checks]
    hours = []
    t = start
    while t < end:
        near = min(at, key=lambda a: abs((a[0] - t).total_seconds()))[1]
        hours.append((t, min(t + timedelta(hours=kystdatahuset.CHUNK_H), end), near))
        t += timedelta(hours=kystdatahuset.CHUNK_H)

    def one(h):
        a, b, p = h
        box = [p['lon'] - 3 * OLD_BOX_DEG, p['lat'] - OLD_BOX_DEG, p['lon'] + 3 * OLD_BOX_DEG, p['lat'] + OLD_BOX_DEG]
        for _ in range(3):
            try:
                return kystdatahuset.positions(box, a, b).get(mmsi, [])
            except Exception as exc:
                if 'no position data' in str(exc):         # a time it does not have
                    return []
                err = exc
        print(f"  {a:%m-%d %H:%M}: {err}")
        return []

    with ThreadPoolExecutor(6) as pool:
        rows = [r for part in pool.map(one, hours) for r in part]
    return [[iso(t), round(lat, 5), round(lon, 5), kn, course, None] for t, lat, lon, kn, course in rows]


def norwegian_state(token: str, mmsi: str, track: list, now: datetime) -> bool:
    """Norwegian military or police, by the ship type it broadcasts; a Norwegian ship whose type is unknown counts as one."""
    if mmsi[:3] not in archive.NORWAY_PREFIXES:
        return False
    rows = track or barentswatch.fetch_track(token, mmsi, iso(now - timedelta(days=AIS_DAYS)), iso(now))
    kinds = {p.get('shipType') for p in rows if p.get('shipType')}
    return not kinds or any(archive.left_out({'mmsi': mmsi, 'ship_type': get_ship_type(k)}) for k in kinds)


def build(c: dict, old: dict, token: str, now: datetime) -> dict:
    checks = c.get('satellite_checks') or c.get('checks') or c.get('radar') or []
    mmsi = str(c.get('mmsi') or (c.get('beside') or {}).get('mmsi') or '')
    start = min(parse(x['time']) for x in checks) - timedelta(days=START_DAYS)
    end = min(max(parse(c['ended']['time']), parse(checks[-1]['time'])) + timedelta(days=1), now) if c.get('ended') else now
    ais = old.get('ais') or {'mmsi': mmsi, 'positions': []}
    kept = {p[0]: p for p in ais['positions']}
    t0 = max(start, now - timedelta(days=AIS_DAYS))
    try:
        track = barentswatch.fetch_track(token, mmsi, iso(t0), iso(end)) if t0 < end else []
    except Exception as exc:
        print(f"  {c['ref']}: AIS not read: {exc}")
        track = []
    state = ais.get('left_out') or norwegian_state(token, mmsi, track, now)
    if state:
        ais = {'mmsi': mmsi, 'left_out': 'Norwegian military or police ship: positions only at the times of the images', 'positions': []}
    else:
        if not old and start < t0:
            kept.update({p[0]: p for p in older(mmsi, checks, start, min(t0, end))})
        kept.update({iso(parse(p['msgtime'])): [iso(parse(p['msgtime'])), round(p['latitude'], 5), round(p['longitude'], 5),
                                                 p.get('speedOverGround'), p.get('courseOverGround'), p.get('stream')]
                     for p in track if p.get('latitude') is not None})
        ais = {'mmsi': mmsi, 'fields': ['time', 'lat', 'lon', 'speed_kn', 'course', 'received_by'],
               'positions': [kept[k] for k in sorted(kept)]}
    return {'v': 1, 'ref': c['ref'], 'page': f"{PAGE}/finding/{c['ref']}.html", 'method': f'{PAGE}/methodology.html', 'rules': c.get('rules'),
            'status': c['status'], 'ended': c.get('ended'), 'from': iso(start), 'to': iso(end),
            'sources': {'ais': 'BarentsWatch / Norwegian Coastal Administration, NLOD. Rows without received_by: Kystdatahuset, NLOD',
                        'radar': 'Contains modified Copernicus Sentinel data', 'sea': 'Open-Meteo, CC BY 4.0'},
            'ship': {k: c.get(k) for k in ('name', 'mmsi', 'imo', 'country', 'ship_type', 'length_m')}, 'beside': c.get('beside'),
            'ais_jump': c.get('ais_jump'), 'radar_checks': checks,
            'other_ships_received_near_it_by_day': (c.get('radio') or {}).get('days'), 'ais': ais}


def main() -> int:
    now = datetime.now(timezone.utc)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    token = None
    for c in case_store.load():
        if not (is_finding(c) and c.get('ref')):
            continue
        path = EVIDENCE / f"{c['ref']}.json"
        old = json.loads(path.read_text()) if path.exists() else {}
        if old.get('ended') and c.get('ended') and now > parse(old['to']) and old.get('complete'):
            continue
        token = token or barentswatch.get_token()
        out = build(c, old, token, now)
        out['complete'] = bool(c.get('ended')) and now > parse(c['ended']['time']) + timedelta(days=2)
        enc = lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':'))
        ais = out.pop('ais')
        text = archive.dump_lines(out, deep=('radar_checks',)).rstrip()[:-1].rstrip()
        head = ','.join(f'{enc(k)}:{enc(v)}' for k, v in ais.items() if k != 'positions')
        path.write_text(text + ',\n "ais":{' + head + ',"positions":[\n' + ',\n'.join('  ' + enc(p) for p in ais['positions']) + '\n ]}\n}\n')
        json.loads(path.read_text())
        print(f"{c['ref']}: {len(ais['positions'])} AIS positions, {len(out['radar_checks'])} radar checks")
    return 0


if __name__ == '__main__':
    sys.exit(main())
