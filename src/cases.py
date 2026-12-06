"""Cases: one per time a watched ship goes dark. Stored in data/cases.json (committed).

Lifecycle:  dark  ->  back   (ship transmits again; we know where and when)
                  ->  lost   (silent for LOST_AFTER_DAYS; never heard again in coverage)
Radar checks are appended by scripts/investigate.py; GitHub issues by scripts/notify.py.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import infrastructure

CASES_PATH = Path(__file__).parent.parent / 'data' / 'cases.json'
LOST_AFTER_DAYS = 7


def load() -> list:
    return json.loads(CASES_PATH.read_text())['cases'] if CASES_PATH.exists() else []


def save(cases: list) -> None:
    cases.sort(key=lambda c: c['since'], reverse=True)
    CASES_PATH.write_text(json.dumps({'cases': cases}, indent=1, ensure_ascii=False))


def update_from_events(cases: list, ships: list, events: list, now: datetime) -> int:
    """Open/close cases from detect_anomalies.py events. Returns number of changes."""
    by_id = {c['id']: c for c in cases}
    ship_by_mmsi = {s['mmsi']: s for s in ships}
    changes = 0
    for e in events:
        d = e['details']
        case_id = f"{e['mmsi']}-{d['gap_start'][:16].replace('-', '').replace(':', '')}"
        case = by_id.get(case_id)
        if case is None:
            s = ship_by_mmsi.get(e['mmsi'], {})
            case = {
                'id': case_id, 'mmsi': e['mmsi'], 'imo': s.get('imo'), 'name': e['vessel_name'],
                'watch': e['watch'], 'country': e['country'], 'ship_type': s.get('ship_type'),
                'length_m': s.get('length_m'), 'destination': e.get('destination'),
                'sanction_sources': e.get('sanction_sources'),
                'since': d['gap_start'],
                'last': {**d['last_position'], 'speed': d.get('last_speed_kn'), 'course': d.get('last_course')},
                'near': infrastructure.nearest(d['last_position']['lat'], d['last_position']['lon']),
                'heard_nearby': d.get('heard_nearby'),   # other ships heard there meanwhile = coverage was real
                'zone': d.get('zone'),                   # why this spot counts as reliably covered
                'kind': d.get('kind', 'dark_coastal'),   # dark_coastal / dark_offshore / position_unconfirmed
                'status': 'dark', 'back': None, 'moved_km': None,
                'radar': [], 'issue': None, 'notified': {'opened': False, 'radar': 0, 'closed': False},
            }
            cases.append(case)
            by_id[case_id] = case
            changes += 1
        if e['anomaly_type'] == 'went_dark' and case['status'] != 'back':
            case['status'] = 'back'
            case['back'] = {**d['reappeared_position'], 'time': d['gap_end']}
            case['moved_km'] = d['moved_km']
            changes += 1
    for case in cases:
        since = datetime.fromisoformat(case['since'].replace('Z', '+00:00'))
        if case['status'] == 'dark' and now - since > timedelta(days=LOST_AFTER_DAYS):
            case['status'] = 'lost'
            changes += 1
    return changes


def silence_end(case: dict, now: datetime) -> datetime:
    return datetime.fromisoformat(case['back']['time'].replace('Z', '+00:00')) if case['back'] else now
