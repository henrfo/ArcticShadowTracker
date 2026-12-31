"""The Kola log's rules, on made-up ships (scripts/kola.py)."""
import copy
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT)]
import kola  # noqa: E402
import kola_inside  # noqa: E402
import kola_page  # noqa: E402
import kola_tracks  # noqa: E402
import scan  # noqa: E402

H = 60


def sail(*legs):
    """legs: (hour, lon) where the line is at 31. Positions at 72N."""
    return [(h * H, 72.0, lon - 31 + kola.line(72.0), 10, 90, 'terra') for h, lon in legs]


def ways(m, fixes):
    return [(v['in'] and v['in']['t'][8:13], v['out'] and v['out']['t'][8:13]) for v in kola.passages(m, fixes)]


def test_in_and_out_is_one_line():
    assert ways('1', sail((0, 29), (1, 30.5), (2, 31.5), (3, 33), (48, 33), (50, 31.5), (51, 30.5), (52, 29))) == [('16T02', '18T03')]


def test_drifting_over_the_line_counts_once():
    assert ways('1', sail((0, 29), (1, 30.8), (2, 31.2), (3, 30.8), (4, 31.2), (5, 33))) == [('16T04', None)]


def test_out_first_then_in_are_two_lines():
    assert ways('1', sail((0, 33), (2, 29), (40, 29), (42, 33))) == [(None, '16T02'), ('17T18', None)]


def test_a_long_gap_is_kept_with_the_crossing_but_not_marked():
    v = kola.passages('1', sail((0, 29), (20, 33)))[0]
    assert v['in']['silent_h'] == 20 and kola.marks({**v, 'looks': []}) == []


def test_a_second_run_changes_nothing_and_an_out_completes_the_line():
    fixes = sail((0, 29), (3, 33), (12, 33), (15, 29), (24, 29), (27, 33))
    first = kola.passages('1', fixes)
    again = kola.merge(copy.deepcopy(first), kola.passages('1', fixes))
    assert again == [{**v, 'jump': None} for v in first] and len(again) == 2
    later = kola.merge(again, kola.passages('1', sail((26, 33), (60, 33), (63, 29))))       # the feed no longer has the way in
    assert len(later) == 2 and later[1]['in'] == first[1]['in'] and later[1]['out']


def test_a_late_message_moves_the_same_crossing():
    old = kola.passages('1', sail((0, 29), (20, 33)))
    new = kola.merge(old, kola.passages('1', sail((0, 29), (5, 30.9), (6, 31.1), (20, 33))))
    assert len(new) == 1


def test_who_is_counted():
    ok = lambda m, name, kind, length, imo=None, said=(): kola.counted(m, name, kind, length, imo, list(said))
    assert ok('667001243', 'PRISMA', 80, 274) and ok('273999999', 'APEKS', 99, 250) and ok('352001498', 'X', 70, None)
    assert not ok('273999999', 'SMALL', 70, 40) and not ok('273999999', 'TRAWLER', 30, 120) and not ok('273999999', 'X', 0, 60)
    assert ok('257520000', 'SILVER DANIA', 9, None, '8808604') and not ok('257520001', 'NO NAME', 0, 134)
    assert not ok('257000000', 'KV BJORNOYA', 0, 137, '9900001') and not ok('257000001', 'FRIGATE', 0, 134, '9900002', [{'type': 35}])
    assert not ok('259000000', 'X', 35, 134, '9900003') and not ok('257000002', 'BUOY 7', 99, None, '1')


def test_the_account_adds_up():
    lines = (kola.passages('1', sail((0, 29), (3, 33), (60, 33), (63, 29)))             # in, and out again
             + kola.passages('2', sail((0, 33), (3, 29)))                                 # was there before
             + kola.passages('3', sail((0, 29), (3, 33)))                                 # in, not out
             + kola.passages('4', sail((0, 29), (3, 33), (8, 33), (11, 29), (20, 29), (23, 33))))      # in and out in hours, then in
    a = kola.account(lines)
    assert (a['in'], a['out'], a['before'], [v['mmsi'] for v in a['not_out']]) == (4, 3, 1, ['3', '4'])
    assert a['in'] - len(a['not_out']) == a['out'] - a['before'] and abs(a['crossings'][0][2] - 72) < .01


def test_norwegian_waters_and_back_is_not_a_passage():
    at = lambda *legs: [(h * H, la, lo, 10, 90, 'terra') for h, la, lo in legs]
    out_, back = [(0, 70.8, 32.5), (2, 70.52, 31.9), (3, 70.45, 31.2)], [(5, 70.52, 31.9), (7, 70.8, 32.5)]      # off Vardoe, east of the line all the way
    assert kola.inside_12nm(70.45, 31.2) and not kola.inside_12nm(70.52, 31.9) and all(lo > kola.line(la) for _, la, lo in out_)
    assert kola.passages('1', at(*out_, *back)) == [] == kola.passages('1', at(out_[-1], *back))
    stay, = kola.passages('1', at((-3, 71.5, 29), (-1, 71.5, 33.5), *out_, *back))
    assert stay['in'] and stay['out'] is None
    went, = kola.passages('1', at(*out_, (5, 70.6, 29.5), (6, 71.3, 28)))              # on along the coast: it came out once
    assert went['out'] and went['in'] is None
    first, second = kola.passages('1', at(*out_, (5, 70.6, 29.5), (6, 71.3, 28), (50, 71.3, 28), (51, 70.6, 29.5), (53, 70.45, 31.2), (55, 70.8, 32.5)))      # and in again the same way
    assert first['out'] and second['in'] and not second['out']


def test_a_ship_past_the_border_is_drawn_from_what_was_heard_there():
    v = {'mmsi': '1', 'name': 'A', 'imo': None, 'flag': 'Panama', 'length_m': 100, 'type': 70, 'in': {'t': '2026-12-17T07:00:00Z', 'lat': 72}, 'out': None}
    gone = {**v, 'mmsi': '2', 'name': 'B', 'out': {'t': '2026-12-18T07:00:00Z', 'lat': 71}}
    a, b = kola_page.past_the_border([v, gone], {'1': [['2026-12-10T00', 69, 33], ['2026-12-17T21', 69.3, 33.5]], '3': [['2026-12-17T21', 69, 33]]}, '2026-12-16T00:00:00Z')
    assert (a['inside'], b['inside'], a['watch'], a['ship_type']) == (True, False, 'kola', 'Cargo') and a['stays'][0][1] is None and len(b['points']) == 2
    assert a['points'] == [[a['stays'][0][0], 72, round(kola.line(72), 3)], [a['stays'][0][0] + 14 * 60 + 30, 69.3, 33.5]]
    calls = [{'mmsi': '1', 'lat': 69, 'lon': 33, 'from': '2026-12-20T06:00', 'to': '2026-12-20T10:00'}, {'mmsi': '1', 'lat': 65, 'lon': 40, 'from': '2026-12-25T06:00', 'to': None}]
    assert kola_tracks.in_port('1', '2026-12-20T08', calls) == (69, 33) and not kola_tracks.in_port('1', '2026-12-20T12', calls) and not kola_tracks.in_port('1', '2026-12-25T08', calls)


def test_a_position_past_the_border_is_the_middle_of_where_the_ship_was_heard():
    at = {('1', 'h'): [(33.05, 68.98)], ('2', 'h'): [(40.5, 64.75), (40.5, 64.9)], ('3', 'h'): [(32.4, 67.13)]}
    box = [31.0, 63.5, 44.5, 69.32]

    def ask(b, mine):
        return {x for x in mine if any(b[0] <= lo < b[2] and b[1] <= la < b[3] for lo, la in at[x])}
    got = kola_tracks.split(box, set(at), ask, time.time() + 9)
    assert set(got) == set(at) and all(abs(la - sum(p[1] for p in at[x]) / len(at[x])) < .06 and abs(lo - at[x][0][0]) < .15 for x, (la, lo) in got.items())
    assert kola_tracks.split(box, set(at), ask, time.time() - 1) == {} == kola_tracks.split(box, set(at), lambda b, mine: None, time.time() + 9)      # no time, or no answer: asked again next time


def test_the_waters_inside_do_not_overlap():
    a = list(kola_inside.AREAS.values())
    assert not any(p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3] for i, p in enumerate(a) for q in a[i + 1:])


def test_a_ship_seen_off_the_russian_coast_is_never_called_not_on_ais():
    assert not set(scan.COAST_AREAS) & set(kola_page.AREAS) and not set(scan.COAST_AREAS) & set(scan.FAR_AREAS)


def test_the_menu_is_the_same_on_every_page_with_the_page_you_are_on_marked():
    import re
    import pages
    from src import menu
    front, about, kola_ = (ROOT / 'web/index.html').read_text(), (ROOT / 'web/about.html').read_text(), kola_page.shell('X', '')
    one = pages.page(dict(FOUND))
    assert menu.nav('Map') in front and menu.nav('About') in about and menu.nav('Kola', '../') in kola_ and menu.nav('', '../') in one
    assert all(t.count('<nav>') == 1 and menu.CSS in t for t in (front, about, kola_, one))
    names = [re.sub('<[^>]+>', ' ', menu.nav(*x)).split() for x in (('Map',), ('Kola', '../'), ('', '../'))]
    assert names[0] == names[1] == names[2] == ['Map', 'Kola', 'About']
    assert [menu.nav(x).count('aria-current') for x in ('Map', 'Kola', '')] == [1, 1, 0]


CHECK = lambda t, verdict, **k: {'time': t, 'verdict': verdict, 'ais': {'lat': 71.5, 'lon': 33.6}, 'image': f'{t[:10]}.png', **k}
FOUND = {'kind': 'position_unconfirmed', 'status': 'seen', 'mmsi': '1', 'name': 'A SHIP', 'country': 'Panama', 'length_m': 200, 'ship_type': 'Tanker', 'since': '2026-12-27T04:21:19Z',
         'satellite_checks': [CHECK('2026-12-27T04:21:19Z', 'not_found', controls={'v': 2, 'ships': 3, 'found': 2})]}


def test_a_ship_page_says_what_was_seen_and_nothing_else():
    import re
    import pages, ships
    t = pages.page(dict(FOUND))
    words = re.sub('<[^>]+>', ' ', t.split('<main>')[1])
    assert 'No ship at its AIS position in 1 satellite image, 2026-12-27.' in words and 'Other ships found: 2 of 3.' in words and len(words.split()) < 110
    day = lambda n, v: CHECK(f'2026-12-{n:02d}T04:00:00Z', v)
    row = [day(18, 'confirmed'), day(19, 'confirmed'), day(20, 'not_found'), day(21, 'unclear'), day(22, 'confirmed'), day(23, 'confirmed')]
    assert [c['time'][8:10] for c in ships.shown(row)] == ['19', '20', '22'] and ships.shown(row[:2]) == []


def test_the_public_text_stays_short():
    import re
    about = (ROOT / 'web/about.html').read_text().split('<main>')[1].split('<h2>Data')[0]
    assert len(re.sub('<[^>]+>', ' ', about).split()) <= 260


def test_the_line_follows_the_border():
    assert abs(kola.line(71.599) - (33.756 - kola.INSIDE)) < 1e-6 and kola.line(70.5) < kola.line(71.5) < kola.line(73)
    assert kola.side(71.6, 33.7) == 'E' and kola.side(71.6, 30.5) == 'W' and kola.side(71.6, 32.3) is None


def test_a_ship_to_the_varanger_fjord_is_not_on_its_way_in():
    assert kola.side(70.37, 31.4) == 'W'                   # off Vardo, less than 1 degree from the border
    assert kola.side(70.6, 32.1) == 'E'                    # further out, on the way to Murmansk


def test_not_being_heard_is_never_a_mark_and_only_makes_the_time_less_exact():
    e = {'t': '2026-12-17T07:00:00Z', 'heard_before': '2026-12-10T07:00:00Z', 'silent_h': 168.0}
    assert kola.marks({'looks': [], 'in': e, 'out': None}) == []
    assert kola_page.crossed(e) == 'by 17 Dec 2026 07:00' and kola_page.crossed({'t': e['t']}) == '17 Dec 2026 07:00' and kola_page.crossed(None) == ''


def test_a_list_is_named_for_what_it_is():
    from src.watchlist import listed, lists
    assert listed('ua_war_sanctions') == "on Ukraine's War & Sanctions list" and lists('ua_war_sanctions') == 'Ukraine'
    assert listed('eu_fsf;ua_war_sanctions;us_ofac_sdn') == "sanctioned by US, EU; on Ukraine's War & Sanctions list" and listed(None) == ''


def test_a_message_without_the_imo_number_does_not_take_a_ship_off_the_list():
    from src import archive
    reg = {'273278070': {'name': [['OLD', '2026-01-01', '2026-02-01'], ['APEKS', '2026-03-01', '2026-12-29']], 'imo': [['9274616', '2026-03-01', '2026-12-20']]}}
    assert archive.known_imo(reg, 273278070, 'APEKS') == archive.known_imo(reg, '273278070') == '9274616'
    assert archive.known_imo(reg, '273278070', 'SOMETHING ELSE') is None and archive.known_imo(reg, '1', 'APEKS') is None


def test_no_page_calls_a_ship_shadow_fleet_for_its_flag():
    for f in ('web/index.html', 'scripts/ships.py', 'scripts/pages.py', 'scripts/kola_page.py', 'scripts/notify.py', 'web/about.html', 'RULES.md'):
        t = (ROOT / f).read_text().lower()
        assert 'shadow-flag' not in t and 'used by the shadow fleet' not in t and 'shadow-fleet flag' not in t and 'may have kept' not in t, f


def test_a_gap_or_a_slow_ship_alone_is_never_a_public_entry():
    from datetime import datetime, timezone
    from src import cases as C
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    gap = {'id': 'g', 'kind': 'dark_coastal', 'status': 'dark', 'since': '2026-12-30T00:00:00Z', 'radar': []}
    seen = {**gap, 'id': 's', 'radar': [{'verdict': 'found', 'echo': {'km_from_expected': 2}}]}
    slow = {'id': 'i', 'kind': 'over_infrastructure', 'status': 'noted', 'ref': 'AST-2026-019', 'since': '2026-12-28T00:00:00Z', 'radar': []}
    ended = {'id': 'j', 'kind': 'position_unconfirmed', 'status': 'ended', 'ref': 'AST-2026-005', 'since': '2026-11-29T00:00:00Z', 'radar': []}
    rows = [gap, seen, slow, ended]
    assert C.set_aside_slow(rows, now) == 1 and C.set_aside_slow(rows, now) == 0
    assert slow['status'] == 'set_aside' and slow['ref'] == 'AST-2026-019' and ended['status'] == 'ended'
    C.assign_refs(rows)
    assert 'ref' not in gap and seen['ref'] == 'AST-2026-020' and [C.waiting(c) for c in rows] == [True, False, False, False]


def test_closing_the_left_panel_does_not_touch_the_phone_layout():
    css = (ROOT / 'web/index.html').read_text().split('</style>')[0]
    assert css.count('main.collapsed {') == 1 and '@media (min-width:801px) { main.collapsed {' in css


def test_the_statement_has_every_trip_and_ends_at_the_number_inside():
    v = lambda m, i, o: {'mmsi': m, 'name': m, 'length_m': 200, 'in': i and {'t': i}, 'out': o and {'t': o}}
    rows = [v('a', None, '2026-12-17T00:00:00Z'), v('b', '2026-12-16T10:00:00Z', '2026-12-20T10:00:00Z'), v('c', '2026-12-18T00:00:00Z', None),
            v('d', '2026-12-19T00:00:00Z', '2026-12-19T06:00:00Z')]
    s = kola_page.statement(rows, kola.account(rows)['not_out'])
    assert [(x['mmsi'], x['way'], x['inside']) for x in s] == [('b', 'in', 1), ('a', 'out', 1), ('c', 'in', 2), ('d', 'in', 3), ('d', 'out', 2), ('b', 'out', 1)] and [x['mmsi'] for x in s if x.get('before')] == ['a']


def test_every_ship_on_ais_goes_in_the_archive():
    import tempfile
    from pathlib import Path
    from src import archive
    keep = archive.ARCHIVE, archive.SHIPS
    with tempfile.TemporaryDirectory() as d:
        archive.ARCHIVE, archive.SHIPS = Path(d), Path(d) / 'ships.json'
        try:
            archive.note_ships([{'mmsi': '257000001', 'name': 'A', 'watch': 'norway_state', 'country': 'Norway', 'last': {'time': '2026-12-31T10:00:00Z'}},
                                {'mmsi': '273000001', 'name': 'B', 'watch': 'russia', 'country': 'Russia', 'last': {'time': '2026-12-31T10:00:00Z'}}])
            assert set(archive.load(archive.SHIPS, {})) == {'257000001', '273000001'}
        finally:
            archive.ARCHIVE, archive.SHIPS = keep


def test_one_record_per_ship_through_new_names_flags_and_radio_numbers():
    v = lambda m, name, number, i, o: {'mmsi': m, 'name': name, 'imo': number, 'length_m': 200, 'in': i and {'t': i}, 'out': o and {'t': o}}
    rows = kola_page.records([v('273000001', 'NEW  NAME', '9299678', '2026-12-17T00:00:00Z', None), v('613000001', 'OLD', '9299678', '2024-05-01T00:00:00Z', '2024-05-09T00:00:00Z'),
                              v('273000001', 'NEW-NAME', '9299678', None, '2026-12-20T00:00:00Z'), v('257000009', 'X', '1234568', '2025-01-01T00:00:00Z', None)])
    ship, other = rows
    assert ship['imo'] == '9299678' and ship['mmsi'] == ['613000001', '273000001'] and ship['n'] == 4 and ship['last'][1] == 'out'
    assert [(a[0], a[1], len(a[2])) for a in ship['as']] == [('OLD', 'Cameroon', 1), ('NEW  NAME', 'Russia', 1)]      # the way it writes a name is not a new name
    assert other['imo'] is None and other['mmsi'] == ['257000009']                                                  # not a real IMO number
    assert 'before: OLD' in kola_page.ship_row(ship) and 'before' not in kola_page.ship_row(other)
    row = kola_page.ship_row(ship, {'273000001': {'2026-12-18T04:21:00Z': 'a.png'}, '1': {'2026-12-18T04:21:00Z': 'b.png'}})
    assert row.count('no ship at its AIS position') == 1 and row.index('18 Dec 2026 04:21') < row.index('MMSI 613000001') and 'a.png' in row
