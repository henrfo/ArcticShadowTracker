"""Global Fishing Watch API (non-commercial token in GFW_TOKEN, or gfw.token in config.yaml).

Vessel identity across AIS and 40+ public registries: the names and flags a ship has used, and its registered
owners. Terms: non-commercial use, credit Global Fishing Watch.
"""

import os
import time
from datetime import date, timedelta
from pathlib import Path

import requests
import yaml

API = 'https://gateway.api.globalfishingwatch.org/v3'
BASE = Path(__file__).resolve().parent.parent


def token() -> str | None:
    if os.getenv('GFW_TOKEN'):
        return os.getenv('GFW_TOKEN')
    cfg = BASE / 'config.yaml'
    if cfg.exists():
        return (yaml.safe_load(cfg.read_text()).get('gfw') or {}).get('token')
    return None


def _year(t: str | None) -> str | None:
    return t[:4] if t else None


def identity(tok: str, imo=None, mmsi=None) -> dict | None:
    """{'names': [{'name', 'flag', 'from', 'to', 'source'}], 'owners': [{'name', 'flag', 'from', 'to'}]} or None."""
    query = str(imo) if imo and str(imo).isdigit() and len(str(imo)) == 7 else str(mmsi)
    resp = requests.get(f'{API}/vessels/search', timeout=60, headers={'Authorization': f'Bearer {tok}'},
                        params={'query': query, 'datasets[0]': 'public-global-vessel-identity:latest',
                                'includes[0]': 'OWNERSHIP', 'includes[1]': 'MATCH_CRITERIA', 'limit': 10})
    resp.raise_for_status()
    entries = resp.json().get('entries', [])

    def ours(e):
        recs = (e.get('registryInfo') or []) + (e.get('selfReportedInfo') or [])
        return any((imo and str(r.get('imo') or '') == str(imo)) or (mmsi and str(r.get('ssvid') or '') == str(mmsi)) for r in recs)

    entries = [e for e in entries if ours(e)]
    if not entries:
        return None
    names = {}
    for e in entries:
        for src, recs in (('registry', e.get('registryInfo') or []), ('AIS', e.get('selfReportedInfo') or [])):
            for r in recs:
                if not r.get('shipname'):
                    continue
                key = (r['shipname'].strip().upper(), r.get('flag'))
                y0, y1 = _year(r.get('transmissionDateFrom')), _year(r.get('transmissionDateTo'))
                cur = names.setdefault(key, {'name': key[0], 'flag': key[1], 'from': y0, 'to': y1, 'source': src})
                cur['from'] = min(filter(None, [cur['from'], y0]), default=None)
                cur['to'] = max(filter(None, [cur['to'], y1]), default=None)
                if src == 'registry':
                    cur['source'] = 'registry'
    owners = {}
    for e in entries:
        for o in e.get('registryOwners') or []:
            name = (o.get('name') or '').strip()
            if not name:
                continue
            key = (name.upper(), o.get('flag'))
            y0, y1 = _year(o.get('dateFrom') or o.get('transmissionDateFrom')), _year(o.get('dateTo') or o.get('transmissionDateTo'))
            cur = owners.setdefault(key, {'name': name, 'flag': o.get('flag'), 'from': y0, 'to': y1})
            cur['from'] = min(filter(None, [cur['from'], y0]), default=None)
            cur['to'] = max(filter(None, [cur['to'], y1]), default=None)
    order = lambda x: (x['from'] or '9999', x['name'])
    return {'names': sorted(names.values(), key=order), 'owners': sorted(owners.values(), key=order)}


def _polygon(bbox: list) -> dict:
    x0, y0, x1, y1 = bbox
    return {'type': 'Polygon', 'coordinates': [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def presence(tok: str, bbox: list, start: str, end: str) -> list:
    """Ships broadcasting AIS inside bbox, per day (Global Fishing Watch AIS presence, one position per ship per hour,
    available up to about 96 hours ago). Rows as the API gives them: vessel id, mmsi, shipName, flag, vessel type,
    date, hours. end is exclusive (YYYY-MM-DD)."""
    fc = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': _polygon(bbox)}]}
    resp = requests.post(f'{API}/4wings/report', timeout=180,
                         headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'},
                         params={'datasets[0]': 'public-global-presence:latest', 'date-range': f'{start},{end}',
                                 'group-by': 'VESSEL_ID', 'temporal-resolution': 'DAILY',
                                 'spatial-aggregation': 'true', 'format': 'JSON'},      # per ship only for the whole area
                         json={'geojson': fc})
    if resp.status_code == 422 or resp.status_code == 400:      # the docs show the geojson both as object and as string
        resp = requests.post(resp.request.url, timeout=180, data=None,
                             headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'},
                             json={'geojson': __import__('json').dumps(fc)})
    resp.raise_for_status()
    out = []
    for e in resp.json().get('entries', []):
        for rows in (e.values() if isinstance(e, dict) else [e]):
            out += rows if isinstance(rows, list) else [rows]
    return out


def port_visits(tok: str, bbox: list, start: str, end: str) -> list:
    """Port visits Global Fishing Watch derived from AIS inside bbox (end exclusive, YYYY-MM-DD)."""
    out, offset = [], 0
    while True:
        resp = requests.post(f'{API}/events', timeout=60, params={'offset': offset, 'limit': 100},
                             headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'},
                             json={'datasets': ['public-global-port-visits-events:latest'], 'startDate': start,
                                   'endDate': end, 'geometry': _polygon(bbox)})
        resp.raise_for_status()
        j = resp.json()
        out += j.get('entries', [])
        if not j.get('entries') or len(out) >= (j.get('total') or 0) or j.get('nextOffset') is None:
            return out
        offset = j['nextOffset']


def radar_detections(tok: str, bbox: list, day: str, matched: bool) -> list:
    """Global Fishing Watch's own Sentinel-1 ship detections inside bbox on one UTC day (YYYY-MM-DD), those they could match
    to AIS or those they could not; available about five days after the image. [{'time', 'lat', 'lon', 'mmsi', 'name'}]"""
    after = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    params = {'datasets[0]': 'public-global-sar-presence:latest', 'date-range': f'{day},{after}', 'spatial-resolution': 'HIGH',
              'temporal-resolution': 'HOURLY', 'filters[0]': f"matched='{str(matched).lower()}'", 'format': 'JSON'}
    if matched:
        params['group-by'] = 'VESSEL_ID'
    for wait in (0, 10, 30):                           # one report at a time: 429 while the last one is still running
        time.sleep(wait)
        resp = requests.post(f'{API}/4wings/report', timeout=120, params=params, json={'geojson': _polygon(bbox)},
                             headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'})
        if resp.status_code != 429:
            break
    resp.raise_for_status()
    return [{'time': r['date'], 'lat': r['lat'], 'lon': r['lon'], 'mmsi': r.get('mmsi') or r.get('ssvid'), 'name': r.get('shipName')}
            for e in resp.json().get('entries') or [] for rows in e.values() for r in rows or []]
