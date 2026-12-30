"""The Kola log's rules, on made-up ships (scripts/kola.py)."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT)]
import kola  # noqa: E402
import kola_inside  # noqa: E402
import kola_page  # noqa: E402
import scan  # noqa: E402

H = 60


def sail(*legs):
    """legs: (hour, lon). Positions at 72N."""
    return [(h * H, 72.0, lon, 10, 90, 'terra') for h, lon in legs]


def ways(m, fixes):
    return [(v['in'] and v['in']['t'][8:13], v['out'] and v['out']['t'][8:13]) for v in kola.passages(m, fixes)]


def test_in_and_out_is_one_line():
    assert ways('1', sail((0, 29), (1, 30.5), (2, 31.5), (3, 33), (48, 33), (50, 31.5), (51, 30.5), (52, 29))) == [('16T02', '18T03')]


def test_drifting_over_the_line_counts_once():
    assert ways('1', sail((0, 29), (1, 30.8), (2, 31.2), (3, 30.8), (4, 31.2), (5, 33))) == [('16T04', None)]


def test_out_first_then_in_are_two_lines():
    assert ways('1', sail((0, 33), (2, 29), (40, 29), (42, 33))) == [(None, '16T02'), ('17T18', None)]


def test_long_silence_is_marked():
    v = kola.passages('1', sail((0, 29), (20, 33)))[0]
    assert v['in']['silent_h'] == 20 and [m['mark'] for m in kola.marks({**v, 'looks': []})] == ['silent']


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
             + kola.passages('4', sail((0, 29), (3, 33), (8, 33), (11, 29), (20, 29), (23, 33))))      # turned round, then in
    a = kola.account(lines)
    assert (a['in'], a['out'], a['turned'], a['before'], [v['mmsi'] for v in a['not_out']]) == (3, 2, 1, 1, ['3', '4'])
    assert a['in'] - len(a['not_out']) == a['out'] - a['before'] and abs(a['crossings'][0][2] - 72) < .01


def test_where_a_ship_was_last_heard_is_from_this_stay():
    ins = {'hours': {'1': {'coast': ['2026-12-10T05', '2026-12-17T08', '2026-12-17T21'], 'white_sea': ['2026-12-20T01', '2026-12-28T00']}},
           'calls': [{'mmsi': '1', 'port': 'A', 'from': '2026-12-20T06:00', 'to': '2026-12-20T10:00'}, {'mmsi': '1', 'port': 'B', 'from': '2026-12-01T00:00', 'to': '2026-12-02T00:00'},
                     {'mmsi': '2', 'port': 'C', 'from': '2026-12-20T06:00', 'to': None}]}
    v = {'mmsi': '1', 'in': {'t': '2026-12-17T07:00:00Z'}, 'out': {'t': '2026-12-25T07:00:00Z'}}
    st, calls = kola_page.inside(v, ins)
    assert st == ['white_sea', '2026-12-20T01', '2026-12-20T01'] and [c['port'] for c in calls] == ['A']
    assert kola_page.inside({**v, 'mmsi': '3'}, ins) == (None, [])


def test_the_waters_inside_do_not_overlap():
    a = list(kola_inside.AREAS.values())
    assert not any(p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3] for i, p in enumerate(a) for q in a[i + 1:])


def test_a_ship_seen_off_the_russian_coast_is_never_called_not_on_ais():
    assert not set(scan.COAST_AREAS) & set(kola_page.AREAS) and not set(scan.COAST_AREAS) & set(scan.FAR_AREAS)


def test_the_menu_has_the_same_order_on_every_page():
    import re
    menus = [re.findall(r'>([^<>]+)</a>', re.search(r'<nav>.*?</nav>', (ROOT / f).read_text(), re.S)[0])
             for f in ('web/index.html', 'web/methodology.html', 'scripts/ships.py', 'scripts/pages.py')]
    assert all(m[:4] == ['Map', 'Kola', 'Ships', 'Method'] for m in menus)
