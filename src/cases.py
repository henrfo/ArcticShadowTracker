"""Cases, stored in data/cases.json (committed): findings, identity errors, and AIS gaps that radar should look at.

An AIS gap alone is not an entry: it gets no number and is not on the site until radar has seen the ship there without AIS (waiting()).
Ships going slowly near cables and pipelines were entries until rules version 6 (set_aside_slow()).

Lifecycle:  dark  ->  back   (ship transmits again; we know where and when)
                  ->  lost   (silent for LOST_AFTER_DAYS; never heard again in coverage)
Radar checks are appended by scripts/investigate.py; GitHub issues by scripts/notify.py.
"""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src import infra_watch, infrastructure

CASES_PATH = Path(__file__).parent.parent / 'data' / 'cases.json'
LOST_AFTER_DAYS = 7
RULES_VERSION = 6         # raise by one whenever a rule or threshold that opens or ends an entry changes, and add the
                          # change to 'Rule versions' in web/methodology.html


def load() -> list:
    return json.loads(CASES_PATH.read_text())['cases'] if CASES_PATH.exists() else []


def rules_now() -> dict:
    """The rules an entry is opened under: their version, and the commit holding the exact code."""
    try:
        commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).parent, capture_output=True, text=True,
                                check=True).stdout.strip()
    except Exception:
        commit = None
    return {'version': RULES_VERSION, 'commit': commit}


def waiting(c: dict) -> bool:
    """An AIS gap that radar has not confirmed: a reason to look, kept out of the numbers, the log and the downloads."""
    return (c.get('kind') or 'dark_coastal') in ('dark_coastal', 'dark_offshore') and not c.get('ref') and not any(
        r.get('verdict') == 'found' and (r.get('echo') or {}).get('km_from_expected', 99) <= 5 for r in c.get('radar', []))


def set_aside_slow(cases: list, now: datetime) -> int:
    """Rules version 6: going slowly near a cable or pipeline, or crossing it often, is no longer an entry."""
    old = [c for c in cases if c.get('kind') == 'over_infrastructure' and c['status'] == 'noted']
    for c in old:
        c['status'] = 'set_aside'
        c['set_aside'] = {'by': 'rules', 'time': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'reason':
                          'Going slowly near a cable or pipeline shows nothing by itself. Such entries are no longer made.'}
    return len(old)


def assign_refs(cases: list) -> None:
    """Case numbers AST-<year>-<NNN>, given once in the order cases are saved (by time within a batch)."""
    top = {}
    for c in cases:
        for ref in [c.get('ref'), *c.get('merged_refs', [])]:      # a merged number is never given out again
            if not ref:
                continue
            _, y, n = ref.split('-')
            top[y] = max(top.get(y, 0), int(n))
    for c in sorted((c for c in cases if not c.get('ref') and not waiting(c)), key=lambda c: c['since']):
        y = c['since'][:4]
        top[y] = top.get(y, 0) + 1
        c['ref'] = f"AST-{y}-{top[y]:03d}"
        c['rules'] = rules_now()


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


INFRA_FIELDS = ('types', 'lines', 'line_kinds', 'minutes', 'slow_minutes', 'speed_min', 'speed_max', 'from_kn',
                'crossings', 'nav_status', 'track', 'speed_before', 'speed_after', 'stopped_after')


def _time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def _infra_case(cases: list, e: dict):
    """The entry this event already has: same ship, overlapping or within MERGE_H hours (the detector's own rule for one
    event). Not its start time: the detector sees 48 h, so an old event's start moves forward on every run."""
    gap = timedelta(hours=infra_watch.MERGE_H)
    same = [c for c in cases if c.get('kind') == 'over_infrastructure' and c['mmsi'] == e['mmsi']
            and _time(e['start']) <= _time(c['end']) + gap and _time(e['end']) >= _time(c['since']) - gap]
    return min(same, key=lambda c: c['since'], default=None)


def _later_part(case: dict, e: dict) -> dict:
    """Fields of an entry whose beginning the detector no longer sees: what is stored stays, what came after is added."""
    if e['end'] <= case['end']:
        return {}
    end = _time(case['end'])
    spans = [(max(_time(a), end), _time(b)) for a, b in e['slow_spans'] if _time(b) > end]
    return {
        'end': e['end'], 'minutes': round((_time(e['end']) - _time(case['since'])).total_seconds() / 60),
        'slow_minutes': case['slow_minutes'] + infra_watch.union_minutes(spans),
        **{k: sorted({*case[k], *e[k]}) for k in ('types', 'lines', 'line_kinds', 'nav_status')},
        'speed_min': min(case['speed_min'], e['speed_min']), 'speed_max': max(case['speed_max'], e['speed_max']),
        'from_kn': case['from_kn'] or e['from_kn'], 'crossings': max(case['crossings'] or 0, e['crossings'] or 0) or None,
        'track': case['track'] + [p for p, t in zip(e['track'], e['track_times']) if _time(t) > end],
        'speed_after': e['speed_after'], 'stopped_after': e['stopped_after'],
    }


def merge_infra(cases: list) -> int:
    """Fold an entry that lies wholly inside another of the same ship into it. The one that began first keeps its number;
    the other's number is kept in 'merged_refs', so old links still open it."""
    infra = sorted((c for c in cases if c.get('kind') == 'over_infrastructure'), key=lambda c: (c['since'], c.get('ref') or ''))
    gone = []
    for i, c in enumerate(infra):
        if any(c is g for g in gone):
            continue
        for d in infra[i + 1:]:
            if d['mmsi'] != c['mmsi'] or d['end'] > c['end'] or d['status'] != 'noted' or d.get('issue') or any(d is g for g in gone):
                continue
            c['merged_refs'] = sorted({*c.get('merged_refs', []), *d.get('merged_refs', []), *([d['ref']] if d.get('ref') else [])})
            have = {x['time'] for x in c['satellite_checks']}
            c['satellite_checks'] += [x for x in d['satellite_checks'] if x['time'] not in have]
            gone.append(d)
    cases[:] = [c for c in cases if not any(c is g for g in gone)]
    return len(gone)


def drop_sparse(cases: list) -> int:
    """Set aside entries for repeated crossings that rest on positions too far apart in time to show any crossing
    (infra_watch.CROSS_GAP_MIN, added in rules version 2). A stored track under 60 points holds every position there was."""
    n = 0
    for c in cases:
        points = len(c.get('track') or [])
        if (c.get('kind') == 'over_infrastructure' and c['status'] == 'noted' and c['types'] == ['repeated'] and points < 60
                and c['minutes'] / max(points - 1, 1) > infra_watch.CROSS_GAP_MIN):
            c['status'] = 'set_aside'
            c['set_aside'] = {'by': 'rules', 'reason': f"It rested on {points} AIS positions in {round(c['minutes'] / 60)} hours, "
                                                       "too few to show that the ship crossed the line."}
            n += 1
    return n


def remeasure(cases: list) -> int:
    """Test entries from before rules version 3 against the cables' mapped routes. Until then the cable lines were
    TeleGeography's, which are stylised and tens of km from the cable. Uses the positions stored with the entry; what they
    cannot show is dropped from it, and an entry left with nothing is set aside."""
    n = 0
    for c in cases:
        if c.get('lines_measured') or not c.get('rules') or (c['rules'].get('version') or 0) >= 3 or not c.get('near'):
            continue
        c['lines_measured'] = 3
        c['near'] = infrastructure.nearest(c['last']['lat'], c['last']['lon'])
        n += 1
        if c.get('kind') != 'over_infrastructure' or c['status'] != 'noted' or 'subsea cable' not in c['line_kinds']:
            continue
        near = [infra_watch.nearest_line(*p, infra_watch.DROP_NEAR_KM) for p in c['track']]
        step = c['minutes'] / max(len(c['track']) - 1, 1)
        types, lines = set(), set()
        if 'repeated' in c['types']:
            (kind, name), times = infra_watch.most_crossed(c['track'], step)
            if times >= infra_watch.REPEAT_N:
                types, lines = {'repeated'}, {(kind, name)}
                c['crossings'] = times
        else:                            # every stored position is one where the ship was slow
            close = [x for x in near if x and x[3] <= infra_watch.NEAR_KM]
            if 'slow' in c['types'] and len(close) * step >= infra_watch.SLOW_MIN:
                types.add('slow')
            if 'slowdown' in c['types'] and near[0]:
                types.add('slowdown')
            lines = {(x[1], x[2]) for x in near if x} if types else set()
        if types:
            c.update(types=sorted(types), lines=sorted(name for _, name in lines), line_kinds=sorted({k for k, _ in lines}))
            if types == {'repeated'}:
                c['slow_minutes'] = 0
            continue
        c['status'] = 'set_aside'
        c['set_aside'] = {'by': 'rules', 'reason': 'It was measured against a stylised map line. ' + (
            "On the cable's mapped route the ship neither slowed down nor crossed it repeatedly." if any(near) else
            "No cable with a mapped route lies within 2 km of the ship's track.")}
    return n


def update_from_infra(cases: list, events: list) -> int:
    """Cases of kind 'over_infrastructure' from src/infra_watch.py events, one per event."""
    changes = 0
    for e in events:
        fields = {k: e[k] for k in INFRA_FIELDS}
        case = _infra_case(cases, e)
        if case:
            new = {**fields, 'end': e['end']} if e['start'] <= case['since'] else _later_part(case, e)
            if e['start'] < case['since']:
                new.update(since=e['start'], last={**e['position'], 'speed': e['speed_min'], 'course': None},
                           near=infrastructure.nearest(e['position']['lat'], e['position']['lon']))
            if any(case.get(k) != v for k, v in new.items()):
                case.update(new)
                changes += 1
            continue
        cases.append({
            'id': f"{e['mmsi']}-infra-{e['start'][:16].replace('-', '').replace(':', '')}",
            'kind': 'over_infrastructure', 'mmsi': e['mmsi'], 'imo': e.get('imo'), 'name': e['name'],
            'watch': e['watch'], 'country': e['country'], 'ship_type': e.get('ship_type'), 'length_m': e.get('length_m'),
            'destination': e.get('destination'), 'sanction_sources': e.get('sanction_sources'),
            'since': e['start'], 'end': e['end'], 'last': {**e['position'], 'speed': e['speed_min'], 'course': None},
            'near': infrastructure.nearest(e['position']['lat'], e['position']['lon']),
            'status': 'noted', 'back': None, 'moved_km': None, 'heard_nearby': None, 'zone': None,
            'radar': [], 'satellite_checks': [], 'issue': None,
            'notified': {'opened': False, 'radar': 0, 'closed': False}, **fields})
        changes += 1
    return changes + merge_infra(cases) + drop_sparse(cases) + remeasure(cases)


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
