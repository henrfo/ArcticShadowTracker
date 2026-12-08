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


def assign_refs(cases: list) -> None:
    """Case numbers AST-<year>-<NNN>, given once in the order cases are saved (by time within a batch)."""
    top = {}
    for c in cases:
        if c.get('ref'):
            _, y, n = c['ref'].split('-')
            top[y] = max(top.get(y, 0), int(n))
    for c in sorted((c for c in cases if not c.get('ref')), key=lambda c: c['since']):
        y = c['since'][:4]
        top[y] = top.get(y, 0) + 1
        c['ref'] = f"AST-{y}-{top[y]:03d}"


def save(cases: list) -> None:
    assign_refs(cases)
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
        gap = case.get('kind', 'dark_coastal') in ('dark_coastal', 'dark_offshore')     # only an AIS gap can be 'lost'
        if gap and case['status'] == 'dark' and now - since > timedelta(days=LOST_AFTER_DAYS):
            case['status'] = 'lost'
            changes += 1
    return changes


def update_from_infra(cases: list, events: list) -> int:
    """Cases of kind 'over_infrastructure' from src/infra_watch.py events."""
    by_id = {c['id']: c for c in cases}
    changes = 0
    for e in events:
        case_id = f"{e['mmsi']}-infra-{e['start'][:16].replace('-', '').replace(':', '')}"
        fields = {k: e[k] for k in ('types', 'lines', 'line_kinds', 'minutes', 'slow_minutes', 'speed_min', 'speed_max', 'from_kn',
                                    'crossings', 'nav_status', 'track', 'speed_before', 'speed_after', 'stopped_after')}
        if case_id in by_id:
            if any(by_id[case_id].get(k) != v for k, v in fields.items()):
                by_id[case_id].update(fields, end=e['end'])
                changes += 1
            continue
        case = {'id': case_id, 'kind': 'over_infrastructure', 'mmsi': e['mmsi'], 'imo': e.get('imo'), 'name': e['name'],
                'watch': e['watch'], 'country': e['country'], 'ship_type': e.get('ship_type'), 'length_m': e.get('length_m'),
                'destination': e.get('destination'), 'sanction_sources': e.get('sanction_sources'),
                'since': e['start'], 'end': e['end'], 'last': {**e['position'], 'speed': e['speed_min'], 'course': None},
                'near': infrastructure.nearest(e['position']['lat'], e['position']['lon']),
                'status': 'noted', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
                'radar': [], 'satellite_checks': [], 'issue': None,
                'notified': {'opened': False, 'radar': 0, 'closed': False}, **fields}
        cases.append(case)
        by_id[case_id] = case
        changes += 1
    return changes


def update_from_identity(cases: list, ships: list, now: datetime) -> int:
    """Identity cases (rare): invalid IMO on a watched ship, or a sanctioned ship in two places at once."""
    by_id = {c['id']: c for c in cases}
    changes = 0
    for s in ships:
        if (s.get('positions') or {}).get('unreliable'):
            continue                     # corrupt AIS (impossible courses, speeds, places): its IMO field is no evidence either
        i = s.get('identity') or {}
        reasons = []
        if i.get('imo_valid') is False:
            reasons.append(f"broadcasts IMO {s.get('imo')}, which fails the IMO check digit (not a real IMO number)")
        if s['watch'] == 'sanctioned' and (i.get('position_jumps') or 0) >= 2:
            reasons.append(f"its MMSI was reported in two places more than 50 km apart within 10 minutes "
                           f"{i['position_jumps']} times in 48 h (identity shared or cloned)")
        if not reasons:
            continue
        case_id = f"{s['mmsi']}-identity-{now:%Y%m%d}"
        if any(c['id'].startswith(f"{s['mmsi']}-identity-") and c.get('reasons') == reasons for c in cases):
            continue
        cases.append({'id': case_id, 'kind': 'identity', 'mmsi': s['mmsi'], 'imo': s.get('imo'), 'name': s['name'],
                      'watch': s['watch'], 'country': s['country'], 'ship_type': s.get('ship_type'),
                      'length_m': s.get('length_m'), 'destination': s.get('destination'),
                      'sanction_sources': s.get('sanction_sources'), 'since': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                      'last': {'lat': s['last']['lat'], 'lon': s['last']['lon'], 'speed': s['last'].get('speed'),
                               'course': s['last'].get('course')},
                      'near': None, 'reasons': reasons, 'identity': i, 'status': 'noted', 'back': None,
                      'moved_km': None, 'heard_nearby': None, 'zone': None, 'radar': [], 'issue': None,
                      'notified': {'opened': False, 'radar': 0, 'closed': False}})
        changes += 1
    return changes


def silence_end(case: dict, now: datetime) -> datetime:
    return datetime.fromisoformat(case['back']['time'].replace('Z', '+00:00')) if case['back'] else now
