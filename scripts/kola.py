#!/usr/bin/env python3
"""
The Kola log: every cargo ship and tanker that sails in or out past a line along the Norwegian-Russian border, and whether radar saw it where its AIS said it was.

    python scripts/kola.py            # the radar job; does nothing when the last run is less than EVERY_H old
    python scripts/kola.py --now      # whatever the time
    python scripts/kola.py --test     # is the list complete? Once, when Global Fishing Watch has the test week (needs GFW_TOKEN)

Which ships: AIS type cargo or tanker (70-89), 50 m or more, or of unknown length. Ships that state no useful type (0-29, 90-99)
count from 100 m or when the length is unknown: the first version lost the 250 m tanker APEKS (type 99) without this. Norwegian
military, police and coast guard ships are never in it; a ship with a Norwegian number and no useful type needs an IMO number.

A passage. In: heard west of the line, then east of it (line(), side()), between 69.5N and 74.5N. Out: the other way. The time is the
last crossing of the line, so a ship drifting back and forth over it counts once. Only positions that count are used (src/confirmed.py).

Radar. Every Sentinel-1 image over the ship's own AIS position (13-37E), from 3 days before it goes in to 3 days after it comes out,
with the position rule and the measurement of scripts/verify_watched.py. Three answers: there, not there, cannot tell. Ships known to
be under 100 m are not judged. A check the site already made is used as it is.

Marks, the only thing the maps show of it (scripts/kola_page.py):
    miss     radar found no ship at its AIS position, and did find other ships in the same image (verify_watched.counts)
    jump     two positions in a row no ship could sail between (verify_watched.position_jump)
No mark is given a reason, and not being heard is not a mark: it only makes the time of a crossing less exact ('silent_h'). Ships on radar without AIS come from the sea scan (scripts/scan.py).

Kept: data/kola/<month>.json (one line per passage, in the month it began), data/kola/ships.json (names, lengths and what each ship
said of draught and destination), data/kola/state.json. The feed keeps 14 days, so every run looks at those again and completes or
adds lines; a line older than that stays as it is.
"""

import json
import sys
import time
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shapely.geometry import Point, shape

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))
import verify_watched as V  # noqa: E402
from src import archive, barentswatch, copernicus, gfw, kystdatahuset, radar  # noqa: E402
from scan import inside_12nm  # noqa: E402
from src.ais_ship_types import get_ship_type  # noqa: E402
from src.confirmed import confirmed  # noqa: E402
from src.mmsi_country_reference import MMSI_COUNTRY_MAP  # noqa: E402
from src.watchlist import NORWAY_PREFIXES, STATE_TYPES  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / 'data'
STORE = DATA / 'kola'
START = datetime(2026, 12, 16, tzinfo=timezone.utc)       # the first day of the list
EVERY_H = 5.5
FEED = timedelta(days=13, hours=20)                       # the feed keeps 14 days
# The line follows the Norwegian-Russian border at sea (lat, lon; from web/layers.json), INSIDE degrees of longitude west of it: the open AIS
# stops at the border itself. Counted from WEST degrees west of the line to EAST degrees east of it. Until 30 December 2026 it was 31E.
BORDER = [(70.144, 31.586), (70.275, 32.073), (70.773, 32.678), (71.104, 33.098), (71.599, 33.756), (71.928, 34.214), (72.419, 34.931),
          (72.744, 35.431), (73.069, 35.95), (73.384, 36.476), (73.686, 37.0), (75.195, 37.0)]
INSIDE, WEST, EAST, SOUTH, NORTH = 1.5, 1.0, 0.5, 69.5, 74.5
NEAR = [[28, SOUTH], [37, SOUTH], [37, NORTH], [28, NORTH], [28, SOUTH]]      # ships heard here are looked at
LOOK = (69, 74.5, 14, 37)                                 # radar checks inside this: south, north, west, east
SILENT_H = 12
AROUND = timedelta(days=3)                                # radar checks this long before and after a passage
DONE = timedelta(days=4)                                  # a line is finished this long after its last radar check could be
LATE = timedelta(days=2)                                  # messages from satellites can reach the feed late
JOBS = 8
TEST = ('2026-12-30', '2027-01-06', 95)                   # the test week (end exclusive) and its pass mark, set on 30 December
LATS = [70.4, 71, 71.5, 72, 72.5, 73, 73.5, 74, 74.5]
TEST_FROM = datetime(2027, 1, 11, tzinfo=timezone.utc)    # Global Fishing Watch is about five days behind

iso, parse = V.iso, V.parse
REGISTER = archive.load(archive.SHIPS, {})


def load(path: Path, empty):
    return json.loads(path.read_text()) if path.exists() else empty


def save(path: Path, x) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(x, ensure_ascii=False, separators=(',', ':')))


def lines() -> list:
    """Every passage so far, oldest first."""
    return sorted((v for f in STORE.glob('20*.json') for v in json.loads(f.read_text())['lines']), key=began)


def save_lines(all_lines: list) -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    months = {}
    for v in sorted(all_lines, key=lambda v: (began(v), v['mmsi'])):
        months.setdefault(began(v)[:7], []).append(v)
    for m, rows in months.items():                        # one passage per line of text, so a change shows as that line
        (STORE / f'{m}.json').write_text('{"lines":[\n' + ',\n'.join(
            json.dumps(v, ensure_ascii=False, separators=(',', ':')) for v in rows) + '\n]}\n')


def began(v: dict) -> str:
    return (v['in'] or v['out'])['t']


def retry(f, *a):
    for wait in (2, 5, 10, None):
        try:
            return f(*a)
        except Exception:
            if wait is None:
                raise
            time.sleep(wait)


# ---------- ships ----------
def counted(m: str, name: str, kind: int, length, imo, said: list) -> bool:
    """Is this a ship for the list? `said`: what it has said about itself earlier (kystdatahuset.static)."""
    name = (name or '').upper()
    if len(m) != 9 or m[0] not in '234567' or 'BUOY' in name or 'BOUY' in name:
        return False
    if m[:3] in NORWAY_PREFIXES and (name.startswith('KV ') or any((r['type'] or 0) in STATE_TYPES for r in said)
                                     or archive.norwegian_state({'mmsi': m, 'ship_type': get_ship_type(kind)})):
        return False
    if 70 <= kind <= 89:
        return length >= 50 if length else m[:3] not in NORWAY_PREFIXES
    if kind < 30 or 90 <= kind <= 99:
        return (not length or length >= 100) and (bool(imo) or m[:3] not in NORWAY_PREFIXES)
    return False


def details(m: str, live: dict, track: list, said: list, before: dict) -> dict:
    """Name, IMO number, type and length: the live feed first, then the ship's own earlier messages under the same name."""
    name = live.get('name') or next((p['name'] for p in reversed(track) if p.get('name')), None) or before.get('name') or (said[-1]['name'] if said else None)
    name = ' '.join(name.split()) if name else None
    own = [r for r in said if (r['name'] or '').upper() == (name or '').upper()]
    earlier = lambda k: next((r[k] for r in reversed(own) if r[k]), None)
    return {'name': name, 'imo': str(live.get('imoNumber') or before.get('imo') or earlier('imo') or archive.known_imo(REGISTER, m, name) or '') or None,
            'type': live.get('shipType') or next((p['shipType'] for p in reversed(track) if p.get('shipType')), None) or before.get('type') or earlier('type') or 0,
            'length_m': live.get('shipLength') or before.get('length_m') or earlier('length_m')}


def note_said(ship: dict, live: dict) -> None:
    """Keep each change of draught, destination or name."""
    now = {'draught': live['draught'] / 10 if live.get('draught') else None, 'destination': live.get('destination'), 'name': live.get('name')}
    said = ship.setdefault('said', [])
    if any(now.values()) and (not said or {k: said[-1].get(k) for k in now} != now):
        said.append({'t': iso(parse(live.get('msgtimeStatic') or live['msgtime'])), **now})


# ---------- passages ----------
def line(lat: float) -> float:
    """The longitude of the line at this latitude."""
    i = min(max(bisect_right([p[0] for p in BORDER], lat), 1), len(BORDER) - 1)
    (a, x), (b, y) = BORDER[i - 1], BORDER[i]
    return x + (min(max(lat, BORDER[0][0]), b) - a) / (b - a) * (y - x) - INSIDE


def side(lat: float, lon: float) -> str | None:
    """W or E of the line, None close to it. Norwegian territorial waters are west: ships to the Varanger fjord pass close to the border."""
    x = lon - line(lat)
    if x < -WEST or (lat < 71 and lon > 29 and inside_12nm(lat, lon)):
        return 'W'
    return 'E' if x > EAST else None


def passages(m: str, fixes: list) -> list:
    """fixes: positions that count, (minutes, lat, lon, ...). [{'mmsi', 'in': {'t', 'heard_before'[, 'silent_h']} | None, 'out': ...}]"""
    out, was, last, cross, v, shore = [], None, None, None, None, False      # shore: it came west into Norwegian territorial waters, not past the line
    for a, b in zip([None] + fixes, fixes):
        if not SOUTH <= b[1] <= NORTH and b[2] > 28:
            continue
        if a and (x := a[2] - line(a[1])) * (y := b[2] - line(b[1])) < 0:
            cross = (b[0], a[0], a[1] + x / (x - y) * (b[1] - a[1]))
        s = side(b[1], b[2])
        if not s:
            continue
        if was and s != was:
            if s == 'E' and shore and not cross:              # and back east the same way: it never passed the line
                if v:
                    v['out'] = None
                    if not v['in']:
                        out.remove(v)
                        v = None
                was, last, shore = s, b, False
                continue
            shore = s == 'W' and not cross and inside_12nm(b[1], b[2])
            after, before, lat = cross or (b[0], last[0], b[1])
            e = {'t': stamp(after), 'heard_before': stamp(before), 'lat': round(lat, 3)}
            if (after - before) / 60 > SILENT_H:
                e['silent_h'] = round((after - before) / 60, 1)
            if s == 'E':
                v = {'mmsi': m, 'in': e, 'out': None}
                out.append(v)
            elif v and not v['out']:
                v['out'] = e
            else:
                v = {'mmsi': m, 'in': None, 'out': e}
                out.append(v)
        elif not was:
            shore = s == 'W' and b[2] > line(b[1])
        elif cross:
            shore = False
        was, last, cross = s, b, None                     # an earlier drift over the line is not the next passage
    return out


def minutes(t: str) -> float:
    return (parse(t) - START).total_seconds() / 60


def stamp(x: float) -> str:
    return iso(START + timedelta(minutes=x))


def merge(old: list, new: list) -> list:
    """The lines so far with what this run found. The same crossing keeps its line; an 'out' completes the ship's open 'in'."""
    slack = timedelta(hours=1)                            # the same crossing: the two spans 'last heard before .. crossed' overlap
    near = lambda a, b: bool(a and b) and parse(a['heard_before']) <= parse(b['t']) + slack and parse(b['heard_before']) <= parse(a['t']) + slack
    all_ = list(old)
    for v in new:
        mine = [x for x in old if x['mmsi'] == v['mmsi']]
        x = next((x for x in mine if near(x['in'], v['in']) or near(x['out'], v['out'])), None)
        if x is None and not v['in']:
            x = next((x for x in reversed(mine) if x['in'] and not x['out'] and x['in']['t'] < v['out']['t']), None)
        if x is None:
            all_.append(v)
            continue
        for k in ('in', 'out', 'jump'):
            x[k] = x.get(k) or v.get(k)
            if k != 'jump' and x[k] and v[k]:
                x[k].setdefault('lat', v[k]['lat'])
    return sorted(all_, key=began)


def window(v: dict, now: datetime) -> tuple:
    """When radar checks belong to this passage. Without an 'in' (it went in before the list began) from 14 days before 'out'."""
    a = parse(v['in']['t']) - AROUND if v['in'] else parse(v['out']['t']) - timedelta(days=14)
    return a, parse(v['out']['t']) + AROUND if v['out'] else now


# ---------- radar ----------
def scenes(cop: str, since: datetime, now: datetime) -> list:
    """[(time, footprint, id)] of the images with the VH channel over the area, oldest first."""
    t, parts = since, []
    while t < now:
        parts.append((t, min(t + timedelta(hours=12), now)))
        t += timedelta(hours=12)
    with ThreadPoolExecutor(JOBS) as pool:
        found = pool.map(lambda p: retry(copernicus.find_scenes, cop, [13, 69, 37.5, 74.6], iso(p[0]), iso(p[1])), parts)
        rows = {s['id']: s for part in found for s in part if 'VH' in (s['polarizations'] or [])}
    return sorted(((parse(s['time']), shape(s['geometry']), s['id']) for s in rows.values()), key=lambda s: s[0])


def already() -> dict:
    """{(mmsi, time to the minute): check} the site has made of any ship."""
    out = {}
    for f in sorted((DATA / 'archive').glob('20*/*.json'))[-20:]:
        for r in json.loads(f.read_text()).get('radar_checks') or []:
            out[(str(r['mmsi']), r['time'][:16])] = r
    for r in load(DATA / 'checks.json', []):
        out[(str(r['mmsi']), r['time'][:16])] = r
    for m, s in load(DATA / 'verified.json', {}).items():
        out.update({(m, r['time'][:16]): r for r in s['checks']})
    return out


def look_all(todo: list, tracks: dict, ships: dict, cop: str, bw: str, now: datetime) -> tuple:
    """Radar checks for each unfinished line in `todo`, into v['looks']. Returns (measured now, failed)."""
    sky, known, jobs = scenes(cop, max(START - AROUND, now - FEED), now), already(), {}
    south, north, west, east = LOOK
    for v in todo:
        m, (a, b) = v['mmsi'], window(v, now)
        pts = [{'msgtime': r[0], 'latitude': r[1], 'longitude': r[2], 'speedOverGround': r[3]} for r in tracks[m]]
        at = [parse(r[0]) for r in tracks[m]]
        have = [parse(r['time']) for r in v['looks']]
        v['heard_under'] = v.get('heard_under', False)
        for t, area, scene in sky:
            if not a <= t <= b or any(abs((t - u).total_seconds()) < 90 for u in have):
                continue
            part = lambda h: slice(bisect_left(at, t - timedelta(hours=h)), bisect_right(at, t + timedelta(hours=h)))
            pos = V.ais_position(bw, m, t, pts[part(1.1)])
            if pos is None:                                # radar passed, but it was not heard close enough in time
                w = tracks[m][part(6)]
                v['heard_under'] = v['heard_under'] or bool(w and area.contains(Point(w[0][2], w[0][1])))
                continue
            if not (west <= pos[1] <= east and south <= pos[0] <= north) or not area.contains(Point(pos[1], pos[0])) or not V.far_from_land(*pos):
                continue
            have.append(t)
            k = known.get((m, iso(t)[:16]))
            if k and k['verdict'] == 'confirmed':
                v['looks'].append({'time': iso(t), 'ais': k['ais'], 'verdict': 'confirmed', 'km': k.get('km')})
            else:
                jobs.setdefault((m, iso(t)), (t, pos, scene, []))[3].append(v)      # one ship's two passages can share an image
    print(f'        {len(sky)} radar images, {len(jobs)} checks to measure', flush=True)
    if jobs:
        V.lengths(bw)

    def one(item):
        (m, _), (t, pos, scene, _) = item
        try:
            return V.look(cop, {'mmsi': m, 'name': ships[m]['name']}, t, *pos, False, bw, scene)
        except Exception as exc:
            return str(exc)[:160]

    failed = 0
    with ThreadPoolExecutor(JOBS) as pool:
        for item, r in zip(jobs.items(), pool.map(one, jobs.items())):
            if isinstance(r, str):
                failed += 1
                print(f'  {item[0]}: {r}')
                continue
            for v in item[1][3]:
                v['looks'].append(r if r['verdict'] == 'not_found' else {k: r[k] for k in ('time', 'ais', 'verdict', 'km') if k in r})
    return len(jobs), failed


# ---------- a run ----------
def run() -> int:
    now, clock = datetime.now(timezone.utc), time.monotonic()
    took = lambda what: print(f'  {time.monotonic() - clock:4.0f} s  {what}', flush=True)
    state = load(STORE / 'state.json', {})
    if '--now' not in sys.argv and state.get('updated') and now - parse(state['updated']) < timedelta(hours=EVERY_H):
        print(f"Last run {state['updated']}: nothing to do.")
        return 0
    first, bw = max(START, now - FEED), barentswatch.get_token()
    ships, old = load(STORE / 'ships.json', {}), lines()
    live = {str(x['mmsi']): x for x in retry(barentswatch.fetch_latest, bw)}

    # Ships heard near the gate since the last run (the first time: in all 14 days) and those whose line is not finished.
    # Those that state another kind of ship are taken away before any track is read.
    days, t = [], max(first, parse(state['updated']) - LATE) if state.get('updated') else first
    while t < now:
        days.append((iso(t), iso(min(t + timedelta(days=1), now))))
        t += timedelta(days=1)
    with ThreadPoolExecutor(4) as pool:
        near = {str(m) for part in pool.map(lambda d: retry(barentswatch.fetch_mmsi_in_area, bw, NEAR, *d), days) for m in part}
    took(f'{len(near)} ships heard near the gate')
    kind = lambda m: (live.get(m) or {}).get('shipType') or (ships.get(m) or {}).get('type') or 0
    near = sorted(m for m in near | {v['mmsi'] for v in old if not v.get('done')} if not 30 <= kind(m) < 70)
    try:
        said = kystdatahuset.static(near, now - timedelta(days=365), now)
    except Exception as exc:
        print(f'  earlier details not read: {exc}')
        said = {}

    def track(m):
        rows = [p for p in retry(barentswatch.fetch_track, bw, m, iso(first), iso(now)) if p.get('latitude') is not None]
        return m, sorted(rows, key=lambda p: p['msgtime'])

    tracks, new = {}, []
    with ThreadPoolExecutor(JOBS) as pool:
        for m, rows in pool.map(track, near):
            d = details(m, live.get(m) or {}, rows, said.get(m) or [], ships.get(m) or {})
            if not rows or not counted(m, d['name'], d['type'], d['length_m'], d['imo'], said.get(m) or []):
                continue
            tracks[m] = [(p['msgtime'][:19] + 'Z', p['latitude'], p['longitude'], p.get('speedOverGround'), p.get('courseOverGround'), p.get('stream')) for p in rows]
            fixes = confirmed([(minutes(p[0]), *p[1:]) for p in tracks[m]])
            found = passages(m, fixes)
            if found or m in ships:
                ships[m] = {**ships.get(m, {}), **{k: v for k, v in d.items() if v}}
                note_said(ships[m], live.get(m) or {})
            for v in found:
                a, b = window(v, now)
                jump = V.position_jump([{'msgtime': stamp(p[0]), 'latitude': p[1], 'longitude': p[2], 'speedOverGround': p[3], 'courseOverGround': p[4]}
                                        for p in fixes], a, b)
                v.update(looks=[], jump=jump)
            new += found
    took(f'{len(near)} tracks read, {len(tracks)} of cargo ships and tankers, {len(new)} passages in the last 14 days')

    all_ = merge(old, new)
    todo = []
    for v in all_:
        if v.get('done'):
            continue
        d = ships[v['mmsi']]
        v.update({k: d.get(k) for k in ('name', 'imo', 'type', 'length_m')}, flag=MMSI_COUNTRY_MAP.get(v['mmsi'][:3], 'Unknown'))
        said_ = [x for x in d.get('said', []) if x['t'] <= iso(window(v, now)[1] + timedelta(days=1))]
        if said_ and said_[-1]['t'] >= iso(window(v, now)[0]):
            v.update(draught=said_[-1]['draught'], destination=said_[-1]['destination'])
        if v['mmsi'] in tracks and (v['length_m'] or 100) >= V.BIG_M:
            todo.append(v)
    STORE.mkdir(parents=True, exist_ok=True)
    measured, failed = look_all(todo, tracks, ships, copernicus.get_token(), bw, now)
    took('radar checks done')
    for v in all_:
        v['looks'].sort(key=lambda r: r['time'])
        if not failed and v['out'] and now - window(v, now)[1] > DONE:
            v['done'] = True

    save_lines(all_)
    save(STORE / 'ships.json', ships)
    save(STORE / 'state.json', {**state, 'updated': iso(now), 'since': iso(START)})
    units, month = load(DATA / 'units.json', {}), f'{now:%Y-%m}'          # the month's satellite quota, shared with the other steps
    units[month] = round(units.get(month, 0) + V.SPENT[0], 1)
    (DATA / 'units.json').write_text(json.dumps(units, indent=1))
    answers = [r['verdict'] for v in all_ for r in v['looks']]
    print(f"{len(all_)} passages of {len({v['mmsi'] for v in all_})} ships since {START:%-d %B}; {measured} radar checks now, {failed} failed, "
          f"{V.SPENT[0]:.1f} satellite units; there {answers.count('confirmed')}, not there {answers.count('not_found')}, cannot tell "
          f"{len(answers) - answers.count('confirmed') - answers.count('not_found')}")
    for v in all_:
        for k in marks(v):
            print(f"  {k['mark']}: {v['name']} ({v['mmsi']}) {k['t'][:16]}")
    return 1 if failed and failed == measured else 0


def account(all_lines: list) -> dict:
    """Every time a ship went in or out, however short the stay, and those that went in and have not come out again.
    in = out again + not out; out = out again + there before the list began."""
    crossings = sorted([(v[k]['t'], 1 if k == 'in' else -1, v[k].get('lat', 72)) for v in all_lines for k in ('in', 'out') if v[k]])
    return {'in': sum(c[1] == 1 for c in crossings), 'out': sum(c[1] == -1 for c in crossings), 'not_out': [v for v in all_lines if v['in'] and not v['out']],
            'before': sum(not v['in'] for v in all_lines), 'crossings': crossings}


def marks(v: dict) -> list:
    """What is marked about a passage: [{'mark', 't', 'lat', 'lon', ...}]."""
    out = [{'mark': 'miss', 't': r['time'], **r['ais'], 'image': r.get('image'), 'bbox': r.get('bbox'), 'scene': r.get('scene'),
            'found': r['controls']['found'], 'others': r['controls']['ships']} for r in v['looks'] if V.counts(r)]
    j = v.get('jump')
    return out + ([{'mark': 'jump', 't': j['time'], 'lat': j['lat'], 'lon': j['lon'], 'km': j['km'], 'minutes': j['minutes']}] if j else [])


# ---------- is the list complete? ----------
def test() -> int:
    """Of the cargo ships and tankers Global Fishing Watch heard on both sides of the gate within a day of each other in the test
    week, how many are in the list? Kept in state.json with those that are not. The pass mark was set before the week."""
    from gfw_hours import report
    state, now = load(STORE / 'state.json', {}), datetime.now(timezone.utc)
    if state.get('test') or now < TEST_FROM:
        return 0
    if not gfw.token():
        print('No GFW_TOKEN: no test.')
        return 0
    heard = {}
    strip = lambda w, e: [[line(y) + w, y] for y in LATS] + [[line(y) + e, y] for y in LATS[::-1]] + [[line(LATS[0]) + w, LATS[0]]]
    for where, area in (('W', strip(-WEST - 1.5, -WEST)), ('E', strip(INSIDE, INSIDE + 1.5))):      # E: past the border, so not a ship to the Varanger fjord
        for r in report(area, *TEST[:2]):
            m = str(r.get('mmsi') or r.get('ssvid'))
            x = heard.setdefault(m, {'name': r.get('shipName'), 'kinds': {r.get('vesselType'), r.get('geartype')}, 'at': []})
            x['at'].append((parse(r['date'][:13].replace(' ', 'T') + ':00:00Z'), where))
    ships, ours = load(STORE / 'ships.json', {}), {}
    for v in lines():
        for k in ('in', 'out'):
            if v[k]:
                ours.setdefault(v['mmsi'], []).append((k, parse(v[k]['t'])))
    theirs, missing, day = 0, [], timedelta(days=1)
    for m, x in heard.items():
        if not ({str(k).upper() for k in x['kinds']} & {'CARGO', 'TANKER', 'BUNKER'} or 70 <= (ships.get(m) or {}).get('type', 0) <= 89):
            continue
        at = sorted(x['at'])
        for (t0, a), (t1, b) in zip(at, at[1:]):
            if a == b or t1 - t0 > day:
                continue
            theirs += 1
            way, mid = 'in' if b == 'E' else 'out', t0 + (t1 - t0) / 2
            if not any(k == way and abs(t - mid) <= day for k, t in ours.get(m, [])):
                missing.append({'name': x['name'], 'mmsi': m, 'way': way, 't': iso(mid)})
    if not theirs:
        print('Global Fishing Watch has no passage in the test week: not counted.')
        return 1
    state['test'] = {'from': TEST[0], 'to': '2027-01-05', 'asked': iso(now), 'theirs': theirs, 'ours': theirs - len(missing),
                     'percent': round(100 * (theirs - len(missing)) / theirs), 'mark': TEST[2], 'missing': missing}
    save(STORE / 'state.json', state)
    print('Test week:', state['test'])
    return 0


if __name__ == '__main__':
    sys.exit(test() if '--test' in sys.argv else run())
