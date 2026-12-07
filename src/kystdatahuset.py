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
