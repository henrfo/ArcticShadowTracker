"""The long record: what the jobs keep for good, because the sources do not (BarentsWatch deletes AIS after 14 days).

    data/archive/ships.json              every watched ship: each name, IMO number, type, length and category it has had,
                                         with the first and last date (the AIS job, every run)
    data/archive/<year>/<date>.json      one file per UTC day, written once (scripts/archive.py)
    data/checks.json                     every radar position check waiting for its day's file, failed ones too

Norwegian military and police ships are never written here. What the fields mean: data/archive/README.md.
"""

import json
from pathlib import Path

from src.ais_ship_types import get_ship_type
from src.watchlist import NORWAY_PREFIXES, STATE_TYPES

DATA = Path(__file__).resolve().parent.parent / 'data'
ARCHIVE = DATA / 'archive'
SHIPS = ARCHIVE / 'ships.json'
CHECKS = DATA / 'checks.json'
STATE_NAMES = {get_ship_type(c) for c in STATE_TYPES}
KEPT = ('name', 'imo', 'ship_type', 'length_m', 'watch')      # the flag follows from the MMSI: a new flag is a new MMSI
CHECK_FIELDS = ('time', 'ais', 'verdict', 'km', 'scene', 'sea', 'controls', 'image')


def left_out(ship: dict) -> bool:
    """Norwegian military or police."""
    return ship.get('watch') == 'norway_state' or (str(ship.get('mmsi'))[:3] in NORWAY_PREFIXES
                                                   and ship.get('ship_type') in STATE_NAMES)


def load(path: Path, empty):
    return json.loads(path.read_text()) if path.exists() else empty


def dump_lines(obj: dict, deep: tuple = ()) -> str:
    """JSON with one line per entry (and per ship under the keys in `deep`), so a day can be read and compared as text."""
    enc = lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':'))
    out = []
    for k, v in obj.items():
        if k in deep and v:
            rows = [f'  {enc(a)}:{enc(b)}' for a, b in v.items()] if isinstance(v, dict) else [f'  {enc(x)}' for x in v]
            a, b = '{}' if isinstance(v, dict) else '[]'
            out.append(f' {enc(k)}:{a}\n' + ',\n'.join(rows) + f'\n {b}')
        else:
            out.append(f' {enc(k)}:{enc(v)}')
    return '{\n' + ',\n'.join(out) + '\n}\n'


def note_ship(reg: dict, ship: dict, day: str) -> None:
    """One ship as broadcast on `day`: a value seen before gets a new last date, a new value a new line."""
    r = reg.setdefault(str(ship['mmsi']), {'first': day, 'last': day, 'flag': ship.get('country')})
    r['first'], r['last'] = min(r['first'], day), max(r['last'], day)
    for k in KEPT:
        v = ship.get(k)
        if v in (None, '', 0, 'Unknown'):
            continue
        v = ' '.join(str(v).split()) if k in ('name', 'imo') else v
        row = next((x for x in r.setdefault(k, []) if x[0] == v), None)
        if row:
            row[1], row[2] = min(row[1], day), max(row[2], day)
        else:
            r[k].append([v, day, day])


def known_imo(reg: dict, mmsi, name=None):
    """The IMO number this ship sent last, for a message that lacks it (many from satellites do); None if it has a new name since."""
    r = reg.get(str(mmsi)) or {}
    last = lambda k: max(r.get(k) or [[None, '', '']], key=lambda x: x[2])[0]
    return last('imo') if not name or ' '.join(str(name).split()) == last('name') else None


def note_ships(ships: list) -> None:
    """Called by the AIS job with every watched ship on AIS now."""
    reg = load(SHIPS, {})
    before = json.dumps(reg, sort_keys=True)
    for s in ships:
        if not left_out(s):
            note_ship(reg, s, s['last']['time'][:10])
    if json.dumps(reg, sort_keys=True) != before:
        save_ships(reg)


def save_ships(reg: dict) -> None:
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    SHIPS.write_text(dump_lines({m: reg[m] for m in sorted(reg)}))


def note_check(ship: dict, result: dict) -> None:
    """One radar position check, whatever came of it. The same image tried again replaces the earlier try."""
    if left_out(ship):
        return
    rows = load(CHECKS, [])
    row = {'mmsi': str(ship['mmsi']), 'name': ship.get('name'), **{k: result[k] for k in CHECK_FIELDS if k in result}}
    if 'controls' in row:
        row['controls'] = {k: row['controls'][k] for k in ('ships', 'found')}
    old = next((x for x in rows if (x['mmsi'], x['time']) == (row['mmsi'], row['time'])), None)
    if old and old.get('archived'):
        return
    save_checks([x for x in rows if x is not old] + [row])


def save_checks(rows: list) -> None:
    rows.sort(key=lambda x: (x['time'], x['mmsi']))
    CHECKS.write_text('[\n' + ',\n'.join(json.dumps(x, ensure_ascii=False, separators=(',', ':')) for x in rows) + '\n]\n')
