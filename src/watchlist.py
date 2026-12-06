"""Which ships we watch, and why."""

import json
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
    return None
