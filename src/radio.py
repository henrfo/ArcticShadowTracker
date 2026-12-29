"""Not heard where it claims to be: every ship in the live AIS feed, every run, no satellite quota.

Each AIS message records the network that received it: Norwegian land stations ('terra'), receivers on offshore
installations ('offshore'), or satellites. Land stations hear ships about 40 to 70 nm away. A ship that claims to be
where land stations hear everyone else, but for hours has been heard only by satellites, is not where it says.
Seen first with JASMINE 8 (AST-2026-005): land stations last heard it at 12:37 UTC on 28 November 2026, while they kept
hearing 40 other ships at the positions it broadcast.

Coverage: a rolling COVER_DAYS-day count, per cell, of ships, and of ships that land stations or offshore receivers
heard there, from the whole feed. A position is covered when, in its cell and the 8 around it (about 60 x 50 km), at
least COVER_SHARE of at least COVER_SHIPS ships were heard by land there. Only positions outside 12 nm and the coastal
baseline count: in fjords, mountains hide ships from land stations (backtest 2026-12-08: four ordinary ships in fjords
near Varanger and Tromso were heard only by satellites for 8 hours to 7 days). Positions on land count neither: a ship at
a quay often reports a position a few metres inland (2026-12-09: the first three live flags were ships at quays in
Varangerfjord, Glomfjord and Bognes, counted as open sea because land lies outside the territorial-waters polygon).

A flag: a class A ship of MIN_LENGTH_M or more, heard only by satellites for STRETCH_H hours or more (STRETCH_N
messages or more), with at least IN_COVER of those positions covered, while land stations hear other ships around its
latest position within LIVE_MIN minutes (so a station outage is not taken for the ship). Radar then checks it
(scripts/verify_watched.py): a flag alone is not a finding. Backtest 2026-12-08, two weeks of history around
Varanger: JASMINE 8 flagged at 19:45 UTC on 28 November, 7 hours after land stations last heard it and about 20 hours
before the first radar image without it; KARMEN was flagged and radar showed it at its AIS position.

State: data/radio.json, published with the site and read back from it, not committed (it changes every run).
"""

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent
STATE = BASE / 'data' / 'radio.json'
STATE_URL = 'https://henrfo.github.io/ArcticShadowTracker/radio.json'
CELL_LAT, CELL_LON = 0.2, 0.5
COVER_DAYS = 7
COVER_SHARE = 0.8
COVER_SHIPS = 20
STRETCH_H = 6
STRETCH_N = 6
IN_COVER = 0.8
MIN_LENGTH_M = 60
KEEP_POSITIONS = 10
LIVE_MIN = 90
FORGET_SHIP_DAYS = 3
KEEP_ENDED_DAYS = 14
LAND = ('terra', 'offshore')


def minutes(iso_time: str) -> int:
    return int(datetime.fromisoformat(iso_time.replace('Z', '+00:00')).timestamp() // 60)


def iso(m: int) -> str:
    return datetime.fromtimestamp(m * 60, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def cell(lat: float, lon: float) -> tuple:
    return math.floor(lat / CELL_LAT), math.floor(lon / CELL_LON)


_INNER = []


def inside_12nm(lat: float, lon: float) -> bool:
    """Inside Norway's territorial waters or its baseline (fjords): the territorial-waters polygon joined with the land, with
    the holes filled. The land is needed: without it Tysfjord, Lyngen and Trondheimsfjorden count as open sea."""
    if not _INNER:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        from shapely.prepared import prep
        from shapely.geometry import box, shape
        from src import radar, zones
        w = zones._data()[0]
        land = [shape(f['geometry']) for f in json.loads(radar.LAND_GEOJSON_PATH.read_text())['features']]
        near = unary_union([g.buffer(0) for g in land]).intersection(box(-12, 56, 36, 82))
        parts = unary_union([w, near])
        filled = [Polygon(q.exterior) for q in getattr(parts, 'geoms', [parts]) if q.intersects(w)]
        _INNER.append(prep(unary_union(filled).difference(near.difference(w))))
    from shapely.geometry import Point
    return _INNER[0].contains(Point(lon, lat))


def open_sea(lat: float, lon: float) -> bool:
    """Outside Norway's territorial and inner waters, and not on land (the sea scan's land mask, src/radar.py)."""
    from src import radar
    return radar.on_water(lat, lon) and not inside_12nm(lat, lon)


def empty() -> dict:
    return {'v': 3, 'cells': {}, 'ships': {}, 'flags': {}, 'ended': {}}


def load() -> dict:
    try:
        state = json.loads(STATE.read_text()) if STATE.exists() else requests.get(STATE_URL, timeout=30).json()
    except Exception:
        return empty()
    if state.get('v') == 2:                    # v3 counts positions on land as not open sea: restart every stretch and flag
        for ship in state['ships'].values():   # under the new rule; the coverage counts stay
            ship[3] = None
        state['flags'], state['v'] = {}, 3
    return state if state.get('v') == 3 else empty()


def covered(state: dict, lat: float, lon: float, now_min: int) -> bool:
    i, j = cell(lat, lon)
    first_day = datetime.fromtimestamp((now_min - COVER_DAYS * 1440) * 60, tz=timezone.utc).strftime('%Y-%m-%d')
    ships = heard = 0
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for day, c in state['cells'].get(f'{i + di}:{j + dj}', {}).items():
                if day >= first_day:
                    ships, heard = ships + c[2], heard + c[3]
    return ships >= COVER_SHIPS and heard >= COVER_SHARE * ships


def process(state: dict, msg: dict, now_min: int) -> None:
    """One message (a row of the live feed, or of a historic track in a backtest)."""
    if msg.get('latitude') is None or msg.get('msgtime') is None:
        return
    m, t = str(msg['mmsi']), minutes(msg['msgtime'])
    ship = state['ships'].setdefault(m, [0, None, None, None, None])     # [last msg, last land msg, cell-day, stretch, cell-day heard]
    if t <= ship[0]:
        return                                                          # the same message as last run
    ship[0] = t
    lat, lon, stream = msg['latitude'], msg['longitude'], msg.get('stream')
    i, j = cell(lat, lon)
    day = iso(t)[:10]
    counts = state['cells'].setdefault(f'{i}:{j}', {}).setdefault(day, [0, 0, 0, 0])   # [land msgs, sat msgs, ships, ships heard by land]
    counts[0 if stream in LAND else 1] += 1
    cd = f'{i}:{j}|{day}'
    if ship[2] != cd:
        counts[2] += 1
        ship[2] = cd
    if stream in LAND and ship[4] != cd:
        counts[3] += 1
        ship[4] = cd
    if stream in LAND:
        live = state.setdefault('live', {})
        live[f'{i}:{j}'] = max(live.get(f'{i}:{j}', [0, ''])[0], t), m
        ship[1] = t
        if ship[3] and m in state['flags']:
            f = state['flags'].pop(m)
            state['ended'][m] = {**f, 'ended': iso(t), 'ended_at': [round(lat, 3), round(lon, 3)]}
        ship[3] = None
        return
    if stream != 'satellite':
        return
    s = ship[3] = ship[3] or [t, 0, 0, t, []]                           # [start, messages, covered, last, positions]
    s[1] += 1
    s[2] += open_sea(lat, lon) and covered(state, lat, lon, now_min)
    s[3] = t
    s[4] = (s[4] + [[round(lat, 4), round(lon, 4), t]])[-KEEP_POSITIONS:]
    class_a = (msg.get('reportClass') or 'A') == 'A'
    others_heard = any(abs(t - v[0]) <= LIVE_MIN and v[1] != m
                       for v in (state.get('live', {}).get(f'{i + di}:{j + dj}') for di in (-1, 0, 1) for dj in (-1, 0, 1)) if v)
    if (s[3] - s[0] >= STRETCH_H * 60 and s[1] >= STRETCH_N and s[2] >= IN_COVER * s[1]
            and (msg.get('shipLength') or 0) >= MIN_LENGTH_M and class_a and others_heard):
        old = state['flags'].get(m) or {}
        state['flags'][m] = {
            'name': (msg.get('name') or '').strip() or m, 'length_m': msg.get('shipLength'), 'ship_type': msg.get('shipType'),
            'flagged': old.get('flagged') or iso(now_min), 'satellite_only_since': iso(s[0]),
            'last_land': iso(ship[1]) if ship[1] else None, 'messages': s[1], 'covered_share': round(s[2] / s[1], 2),
            'last': [round(lat, 4), round(lon, 4), iso(t)], 'positions': s[4]}


def prune(state: dict, now_min: int) -> None:
    first_day = datetime.fromtimestamp((now_min - COVER_DAYS * 1440) * 60, tz=timezone.utc).strftime('%Y-%m-%d')
    for k in list(state['cells']):
        days = {d: v for d, v in state['cells'][k].items() if d >= first_day}
        if days:
            state['cells'][k] = days
        else:
            del state['cells'][k]
    state['ships'] = {m: s for m, s in state['ships'].items() if now_min - s[0] < FORGET_SHIP_DAYS * 1440}
    state['flags'] = {m: f for m, f in state['flags'].items()      # gone when not heard at all for that long, or not at sea
                      if m in state['ships'] and open_sea(*f['last'][:2])}
    state['live'] = {k: v for k, v in state.get('live', {}).items() if now_min - v[0] < 1440}
    state['ended'] = {m: e for m, e in state['ended'].items() if now_min - minutes(e['ended']) < KEEP_ENDED_DAYS * 1440}


def update(latest: list, now: datetime) -> dict:
    """Run on the live feed (scripts/suspicious_activity_detection/detect_anomalies.py). Returns the current flags."""
    now_min = int(now.timestamp() // 60)
    state = load()
    for msg in sorted(latest, key=lambda v: v.get('msgtime') or ''):
        process(state, msg, now_min)
    prune(state, now_min)
    state['updated'] = iso(now_min)
    STATE.write_text(json.dumps(state, separators=(',', ':')))
    covered_cells = sum(1 for k in state['cells'] if covered(state, *[(int(x) + .5) * c for x, c in zip(k.split(':'), (CELL_LAT, CELL_LON))], now_min))
    print(f"  not heard where it claims to be: {len(state['flags'])} flagged now"
          + ''.join(f"\n    {f['name']} ({m}): satellite only since {f['satellite_only_since']}, last land station "
                    f"{f['last_land']}, {f['messages']} messages, {f['covered_share']:.0%} where land stations hear others"
                    for m, f in state['flags'].items())
          + f"\n  coverage: {covered_cells} of {len(state['cells'])} cells covered; {len(state['ships'])} ships followed")
    return state['flags']


def flags() -> dict:
    """Current flags, for the radar job."""
    return load().get('flags', {})
