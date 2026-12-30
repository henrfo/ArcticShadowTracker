"""Kystdatahuset (Norwegian Coastal Administration): every AIS position in a box and a time window.

One request, no login. Used to subtract the ships on AIS from what the radar sees (scripts/scan.py).
Data from 2026-01-01; positions are the vertices of AIS tracks, so not one per message. Ships the
Coastal Administration marks non-public are left out.
"""

from datetime import datetime, timedelta, timezone

import requests

API = 'https://kystdatahuset.kystverket.no/ws/api'
CHUNK_H = 2          # long windows are slow in one request


def _stamp(t: datetime) -> str:
    return t.strftime('%Y%m%d%H%M')


def positions(bbox: list, start: datetime, end: datetime) -> dict:
    """{mmsi: [(time, lat, lon, speed_kn, course), ...]} oldest first, for every ship heard in bbox."""
    out = {}
    t = start
    while t < end:
        t1 = min(t + timedelta(hours=CHUNK_H), end)
        resp = requests.post(f'{API}/ais/positions/within-bbox-time', timeout=180,
                             json={'bbox': ','.join(str(v) for v in bbox), 'start': _stamp(t), 'end': _stamp(t1),
                                   'minSpeed': -1})          # exclusive lower bound: -1 keeps ships lying still
        resp.raise_for_status()
        body = resp.json()
        if not body.get('success'):
            raise RuntimeError(f"Kystdatahuset: {body.get('msg')}")
        for row in body['data']:        # mmsi, time, lon, lat, course, speed, ...
            when = datetime.fromisoformat(row[1]).replace(tzinfo=timezone.utc)
            out.setdefault(str(row[0]), []).append((when, row[3], row[2], row[5], row[4]))
        t = t1
    for fixes in out.values():
        fixes.sort()
    return out


def static(mmsis, start: datetime, end: datetime) -> dict:
    """{mmsi: [{'name', 'imo', 'length_m', 'type', 'from'}, ...]}, oldest first: what each ship said about itself (AIS messages 5
    and 24) between start and end. Complete months only. Tested 2026-12-30: of 47 ships whose length or IMO number was missing
    from the live feed it had 42, and PRISMA's length (274 m) as in the ship registers."""
    mmsis, end = sorted(map(str, mmsis)), min(end, datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0))
    out = {}
    for i in range(0, len(mmsis), 100):
        resp = requests.get(f'{API}/ais/static-messages', timeout=180, params=[
            ('start', f'{start:%Y-%m-%dT%H:%M:%SZ}'), ('end', f'{end:%Y-%m-%dT%H:%M:%SZ}'), *(('mmsi', m) for m in mmsis[i:i + 100])])
        resp.raise_for_status()
        for r in resp.json().get('data') or []:
            out.setdefault(str(r['mmsi']), []).append({
                'name': ' '.join((r.get('name') or '').split()) or None, 'imo': str(r['imoNumber']) if r.get('imoNumber') else None,
                'length_m': (r.get('dimensionToBow') or 0) + (r.get('dimensionToStern') or 0) or None,
                'type': r.get('shipType'), 'from': r['validFrom'][:10]})
    for rows in out.values():
        rows.sort(key=lambda r: r['from'])
    return out
