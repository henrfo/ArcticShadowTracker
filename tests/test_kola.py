"""The Kola log's rules, on made-up ships (scripts/kola.py)."""
import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT)]
import kola  # noqa: E402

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
