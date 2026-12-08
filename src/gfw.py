"""Global Fishing Watch API (non-commercial token in GFW_TOKEN, or gfw.token in config.yaml).

Vessel identity across AIS and 40+ public registries: the names and flags a ship has used, and its registered
owners. Terms: non-commercial use, credit Global Fishing Watch.
"""

import os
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
