"""Which ships we watch, and why; and what the record says about who they are."""

import json
import math
from datetime import datetime
from pathlib import Path

# MMSI country prefixes of flags typically used by the Russian shadow fleet,
# including fraudulent registries. Only applied to TANKERS, to catch shadow
# tankers not yet on a sanctions list. Mainstream open registries (Panama,
# Liberia, Marshall Islands, Malta, Antigua...) are deliberately left out:
# they cover most of the world's normal merchant fleet.
SHADOW_FLAG_PREFIXES = {
    '619': 'Ivory Coast', '626': 'Gabon', '613': 'Cameroon', '616': 'Comoros',
    '667': 'Sierra Leone', '610': 'Benin', '668': 'Sao Tome and Principe',
    '632': 'Guinea', '629': 'Gambia', '621': 'Djibouti', '671': 'Togo',
    '511': 'Palau', '518': 'Cook Islands', '750': 'Guyana', '655': 'Malawi',
    '669': 'Eswatini', '457': 'Mongolia', '650': 'Mozambique', '461': 'Oman',
    '677': 'Tanzania', '341': 'Saint Kitts and Nevis',
}
RUSSIA_PREFIXES = {'273'}
CHINA_PREFIXES = {'412', '413', '414', '477'}  # 477 = Hong Kong
NORWAY_PREFIXES = {'257', '258', '259'}
STATE_TYPES = {35, 55}            # AIS ship type: military ops, law enforcement
# Categories the checks run on. Norwegian military and police ships are shown for context
# only: going quiet and lingering over cables is part of their job.
CHECKED = {'sanctioned', 'russia', 'china', 'shadow_flag_tanker'}


# Flag registries reported as fraudulent ("false flags": the state has no such registry, or
# disowned it), by MMSI country prefix. Source: Windward knowledge base, IMO GISIS reports (2025-26).
FALSE_FLAG_PREFIXES = {'603': 'Angola', '307': 'Aruba', '610': 'Benin', '306': 'Curacao/Sint Maarten',
                       '669': 'Eswatini', '632': 'Guinea', '750': 'Guyana', '649': 'Mali', '655': 'Malawi',
                       '650': 'Mozambique'}

FLAG_NAMES = {'ag': 'Antigua and Barbuda', 'ae': 'UAE', 'bb': 'Barbados', 'bj': 'Benin', 'bz': 'Belize',
              'ck': 'Cook Islands', 'cm': 'Cameroon', 'cn': 'China', 'cy': 'Cyprus', 'dj': 'Djibouti',
              'ga': 'Gabon', 'gm': 'Gambia', 'gn': 'Guinea', 'gr': 'Greece', 'gw': 'Guinea-Bissau', 'gy': 'Guyana', 'hk': 'Hong Kong',
              'im': 'Isle of Man', 'in': 'India', 'kh': 'Cambodia', 'km': 'Comoros', 'kn': 'Saint Kitts and Nevis',
              'lr': 'Liberia', 'mh': 'Marshall Islands', 'mn': 'Mongolia', 'mt': 'Malta', 'mw': 'Malawi',
              'mz': 'Mozambique', 'om': 'Oman', 'pa': 'Panama', 'pw': 'Palau', 'ru': 'Russia', 'sg': 'Singapore',
              'sl': 'Sierra Leone', 'st': 'Sao Tome and Principe', 'sz': 'Eswatini', 'tg': 'Togo', 'tr': 'Turkey',
              'tz': 'Tanzania', 'vc': 'Saint Vincent', 'vu': 'Vanuatu'}


def imo_valid(imo) -> bool:
    """IMO check digit: digits 1-6 times 7,6,5,4,3,2; the last digit of the sum is digit 7."""
    s = str(imo or '')
    return len(s) == 7 and s.isdigit() and sum(int(d) * w for d, w in zip(s[:6], range(7, 1, -1))) % 10 == int(s[6])


def identity(mmsi: str, name: str, imo, sanctioned: dict, track: list) -> dict:
    """Facts about who the ship claims to be, compared with the record."""
    rec = sanctioned.get(str(imo)) if imo else None
    others = [n for n in (rec or {}).get('names', []) if n.upper() != (name or '').upper()
              and 'IMO' not in n.upper() and '"' not in n and "'" not in n]       # drop record artefacts
    jumps = 0                                           # same MMSI > 50 km apart within 10 min

    def t(p):
        return datetime.fromisoformat(p['msgtime'].replace('Z', '+00:00'))
    for a, b in zip(track, track[1:]):
        dt = (t(b) - t(a)).total_seconds()
        p1, p2 = math.radians(a['latitude']), math.radians(b['latitude'])
        h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b['longitude'] - a['longitude']) / 2) ** 2
        if 0 <= dt <= 600 and 2 * 6371 * math.asin(math.sqrt(h)) > 50:
            jumps += 1
    return {'known_as': others,
            'flags_on_record': [FLAG_NAMES.get(f, f.upper()) for f in (rec or {}).get('flags', [])],
            'imo_valid': imo_valid(imo) if imo else None,
            'false_flag': FALSE_FLAG_PREFIXES.get(str(mmsi)[:3]),
            'position_jumps': jumps}


def is_tanker(ship_type_code) -> bool:
    return 80 <= (ship_type_code or 0) <= 89


def load_shadow_fleet() -> dict:
    """Sanctioned/shadow vessels keyed by IMO (refreshed by src/shadow_fleet_crawler.py)."""
    try:
        with open(Path(__file__).parent / 'shadow_fleet.json', 'r') as f:
            return json.load(f).get('vessels_by_imo', {})
    except Exception as e:
        print(f"Warning: Could not load shadow fleet list: {e}")
        return {}


def shadow_fleet_meta() -> dict:
    """When the sanctions list was last refreshed, and how many vessels it holds."""
    try:
        d = json.loads((Path(__file__).parent / 'shadow_fleet.json').read_text())
        return {'sanctions_list': d.get('updated'), 'sanctions_vessels': d.get('count')}
    except Exception:
        return {}


SANCTIONS = {'us_': 'US', 'eu_': 'EU', 'gb_': 'UK', 'ch_': 'Switzerland', 'ca_': 'Canada', 'un_': 'UN'}


def lists(sources) -> str:
    """Which lists a ship is on, in short: 'US, EU, UK, Ukraine'. The Ukrainian one is the War & Sanctions list, which is published, not a sanction."""
    have = [n for p, n in SANCTIONS.items() if any(s.startswith(p) for s in (sources or '').split(';'))]
    return ', '.join(have + (['Ukraine'] if 'ua_war_sanctions' in (sources or '') else []))


def listed(sources) -> str:
    """The same as a sentence part: 'sanctioned by US, EU; on Ukraine's War & Sanctions list'."""
    have = [n for p, n in SANCTIONS.items() if any(s.startswith(p) for s in (sources or '').split(';'))]
    return '; '.join((['sanctioned by ' + ', '.join(have)] if have else []) + (["on Ukraine's War & Sanctions list"] if 'ua_war_sanctions' in (sources or '') else []))


def watch_label(mmsi: str, imo, ship_type_code, sanctioned: dict):
    """Why we watch this ship, or None. Highest reason wins."""
    if imo and str(imo) in sanctioned:
        return 'sanctioned'
    prefix = str(mmsi)[:3]
    if prefix in RUSSIA_PREFIXES:
        return 'russia'
    if prefix in CHINA_PREFIXES:
        return 'china'
    if prefix in SHADOW_FLAG_PREFIXES and is_tanker(ship_type_code):
        return 'shadow_flag_tanker'
    if prefix in NORWAY_PREFIXES and ship_type_code in STATE_TYPES:
        return 'norway_state'
    return None
