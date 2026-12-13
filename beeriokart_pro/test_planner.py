"""Tests for the night planner (pure functions, no app needed).

Run with: python -m pytest test_planner.py -q
"""

import pytest

import planner


def block(label, switch, order, done=False, races=0, pending=0, **extra):
    """A minimal overview session block for run-sheet tests."""
    return {'session_id': ord(label or 'F'), 'label': label, 'switch': switch,
            'order': order, 'done': done, 'race_count': races,
            'races_target': 3, 'pending_count': pending,
            'players': ['a', 'b'], 'player_colors': {}, **extra}


# ── Format ────────────────────────────────────────────────────
def test_group_sizes_cover_every_head_count():
    for n in range(planner.MIN_PLAYERS, planner.MAX_PLAYERS + 1):
        sizes = planner.group_sizes(n)
        assert sum(sizes) == n
        assert max(sizes) <= planner.MAX_PER_SWITCH
        assert max(sizes) - min(sizes) <= 1          # balanced
        assert len(sizes) <= planner.MAX_GROUPS
        if n > 4:
            assert min(sizes) >= 2                   # a group is a race
    assert planner.group_sizes(4) == [4]
    assert planner.group_sizes(5) == [3, 2]
    assert planner.group_sizes(8) == [4, 4]
    assert planner.group_sizes(9) == [3, 3, 3]
    assert planner.group_sizes(13) == [4, 3, 3, 3]
    assert planner.group_sizes(16) == [4, 4, 4, 4]


def test_advancement_fills_the_final():
    assert planner.advance_rule(2) == (2, False)
    assert planner.advance_rule(3) == (1, True)
    assert planner.advance_rule(4) == (1, False)
    assert planner.final_seats([3]) == 3             # final only
    assert planner.final_seats([3, 2]) == 3          # a duel sends one
    assert planner.final_seats([4, 4]) == 4
    assert planner.final_seats([3, 3, 3]) == 4       # winners + wildcard
    assert planner.final_seats([4, 4, 4, 4]) == 4    # winners only
    # Nobody plans a final of one, or of more than a Switch seats.
    for n in range(planner.MIN_PLAYERS, planner.MAX_PLAYERS + 1):
        assert 2 <= planner.final_seats(planner.group_sizes(n)) <= 4


# ── Schedule ──────────────────────────────────────────────────
def test_assign_switches_runs_in_waves():
    assert planner.assign_switches(3, 2) == [(1, 1), (2, 1), (1, 2)]
    assert planner.assign_switches(4, 1) == [(1, 1), (1, 2), (1, 3), (1, 4)]
    assert planner.assign_switches(4, 4) == [(1, 1), (2, 1), (3, 1), (4, 1)]
    # Spare Switches stay unused rather than leaving gaps.
    assert planner.assign_switches(2, 4) == [(1, 1), (2, 1)]


def test_plan_thirteen_players_two_switches_one_capture():
    plan = planner.plan_tournament(13, switches=2, capture=1,
                                   races_per_heat=3)
    assert [g['size'] for g in plan['groups']] == [4, 3, 3, 3]
    assert [(g['label'], g['switch'], g['order']) for g in plan['groups']] \
        == [('A', 1, 1), ('B', 2, 1), ('C', 1, 2), ('D', 2, 2)]
    assert [g['capture'] for g in plan['groups']] == [True, False, True, False]
    assert plan['waves'] == 2
    assert plan['advance'] == {'per_group': 1, 'wildcard': False,
                               'final_seats': 4}
    assert plan['final'] == {'switch': 1, 'capture': True, 'seats': 4}
    assert plan['total_races'] == 15                 # 4 groups + the final
    text = ' '.join(plan['steps'])
    assert 'Group C on Switch 1' in text
    assert 'Switch 1 auto-captures' in text
    assert 'Switch 2 by hand' in text


def test_plan_final_only_and_spare_switches():
    plan = planner.plan_tournament(4, switches=3, capture=0)
    assert plan['final_only'] and plan['groups'] == []
    assert plan['final']['seats'] == 4 and plan['total_races'] == 3
    assert 'by hand' in ' '.join(plan['steps'])

    plan = planner.plan_tournament(8, switches=4, capture=4)
    assert plan['switches_used'] == 2 and plan['waves'] == 1
    assert 'Only 2 of your 4 Switches' in ' '.join(plan['steps'])
    assert 'Every Switch in play auto-captures' in ' '.join(plan['steps'])


@pytest.mark.parametrize('kwargs', [
    {'players': 2}, {'players': 17},
    {'players': 8, 'switches': 0}, {'players': 8, 'switches': 5},
    {'players': 8, 'switches': 2, 'capture': 3},
    {'players': 8, 'races_per_heat': 9},
])
def test_plan_rejects_bad_inputs(kwargs):
    with pytest.raises(planner.PlanError):
        planner.plan_tournament(**kwargs)


# ── Run sheet ─────────────────────────────────────────────────
def test_run_sheet_group_stage_queues():
    groups = [block('A', 1, 1, races=1), block('B', 2, 1), block('C', 1, 2)]
    rs = planner.build_run_sheet('group', groups, None, 2, 1)
    assert rs['action'] == 'play'
    one, two = rs['switches']
    assert one['capture'] and not two['capture']
    assert one['now']['label'] == 'A'
    assert [h['label'] for h in one['next']] == ['C']
    assert two['now']['label'] == 'B' and two['next'] == []
    assert 'Group A on Switch 1' in rs['headline']
    assert 'Up next: Group C on Switch 1' in rs['headline']


def test_run_sheet_advances_and_offers_a_free_switch():
    # B finished first: Switch 2 is free while C still waits behind A.
    groups = [block('A', 1, 1, races=1), block('B', 2, 1, done=True, races=3),
              block('C', 1, 2)]
    rs = planner.build_run_sheet('group', groups, None, 2, 1)
    two = rs['switches'][1]
    assert two['free'] and two['suggest']['label'] == 'C'

    # A finished: C moves to the front of Switch 1 by itself.
    groups[0] = block('A', 1, 1, done=True, races=3)
    rs = planner.build_run_sheet('group', groups, None, 2, 1)
    assert rs['switches'][0]['now']['label'] == 'C'

    # Everything done: time to advance, ties called out.
    groups[2] = block('C', 1, 2, done=True, races=3, tie=True)
    rs = planner.build_run_sheet('group', groups, None, 2, 1)
    assert rs['action'] == 'advance'
    assert 'tie' in rs['headline']


def test_run_sheet_flags_races_waiting_for_review():
    groups = [block('A', 1, 1, races=2, pending=1), block('B', 2, 1)]
    rs = planner.build_run_sheet('group', groups, None, 2, 2)
    assert rs['action'] == 'review'
    assert rs['headline'].startswith('Review')


def test_run_sheet_final_and_complete():
    final = block('', 1, 1, races=1)
    rs = planner.build_run_sheet('final', [], final, 2, 1)
    assert rs['action'] == 'play'
    assert rs['headline'] == 'Grand Final on Switch 1: race 2 of 3.'
    assert rs['switches'][0]['now']['title'] == 'GRAND FINAL'

    final = block('', 1, 1, races=3, done=True)
    assert planner.build_run_sheet('final', [], final, 2, 1)['action'] == 'crown'

    rs = planner.build_run_sheet('complete', [], final, 2, 1, champion='Maya')
    assert rs == {'action': 'done', 'switches': [],
                  'headline': 'Maya is the champion.'}


# ── Capture target ────────────────────────────────────────────
def test_capture_target_walks_the_queue():
    a, b, c = block('A', 1, 1), block('B', 2, 1), block('C', 1, 2)
    target = lambda **kw: planner.capture_target('group', [a, b, c], None, **kw)
    assert target(switch=1) is a
    assert target(switch=2) is b
    assert target(switch=3) is None

    # A race waiting for review counts: the players have moved on.
    a.update(race_count=2, pending_count=1)
    assert target(switch=1) is c
    b.update(race_count=3, done=True)
    assert target(switch=2) is None


def test_capture_target_does_not_drag_a_watcher_back():
    a = block('A', 1, 1, races=2)             # a bad read was discarded
    c = block('C', 1, 2, races=1)             # the next group is mid-heat
    target = lambda cur: planner.capture_target('group', [a, c], None, 1,
                                                current=cur)
    assert target(c['session_id']) is c       # stay with the heat in play
    assert target(None) is a                  # a fresh watcher starts at A
    c.update(race_count=0)
    assert target(c['session_id']) is a       # C not started: go replay A
    c.update(race_count=3)
    assert target(c['session_id']) is a       # C filled: back for the replay


def test_capture_target_final_and_complete():
    final = block('', 1, 1, races=1)
    assert planner.capture_target('final', [], final, 1) is final
    assert planner.capture_target('final', [], final, 2) is None
    final.update(race_count=3)
    assert planner.capture_target('final', [], final, 1) is None
    assert planner.capture_target('complete', [], final, 1) is None


# ── Rotation nights ───────────────────────────────────────────
def test_table_sizes():
    assert planner.table_sizes(10, 2) == ([4, 4], 2)
    assert planner.table_sizes(6, 2) == ([3, 3], 0)
    assert planner.table_sizes(5, 2) == ([3, 2], 0)
    assert planner.table_sizes(4, 3) == ([4], 0)      # one full race
    assert planner.table_sizes(9, 3) == ([3, 3, 3], 0)
    assert planner.table_sizes(2, 1) == ([2], 0)
    with pytest.raises(planner.PlanError):
        planner.table_sizes(1, 2)
    for n in range(2, planner.MAX_ROSTER + 1):
        for switches in range(1, planner.MAX_SWITCHES + 1):
            sizes, bench = planner.table_sizes(n, switches)
            assert sum(sizes) + bench == n
            assert min(sizes) >= 2 and max(sizes) <= 4
            assert len(sizes) <= switches
            assert bench == max(0, n - 4 * switches)


def play(names, switches, rounds):
    """Run a rotation; returns (history, bench count per player)."""
    history, sat = [], {n: 0 for n in names}
    for number in range(rounds):
        rnd = planner.plan_round(names, switches, history, seed=number)
        seated = [p for t in rnd['tables'] for p in t['players']]
        assert sorted(seated + rnd['bench']) == sorted(names)
        assert [t['switch'] for t in rnd['tables']] == \
            list(range(1, len(rnd['tables']) + 1))
        for name in rnd['bench']:
            sat[name] += 1
        history.append(rnd['tables'])
    return history, sat


def test_rotation_shares_the_bench_evenly():
    names = [chr(65 + i) for i in range(10)]
    history, sat = play(names, 2, 10)
    assert set(sat.values()) == {2}                   # 2 of 10 rounds each
    # Nobody sits out twice in a row.
    for before, after in zip(history, history[1:]):
        seated = lambda rnd: {p for t in rnd for p in t['players']}
        assert not (set(names) - seated(before)) & (set(names) - seated(after))

    _, sat = play(names[:9], 2, 9)
    assert set(sat.values()) == {1}


def test_rotation_mixes_the_tables():
    names = [chr(65 + i) for i in range(8)]
    history, _ = play(names, 2, 7)
    met = {}
    for rnd in history:
        for table in rnd:
            for i, a in enumerate(table['players']):
                for b in table['players'][i + 1:]:
                    met[frozenset((a, b))] = met.get(frozenset((a, b)), 0) + 1
    assert len(met) == 28                             # everyone met everyone
    assert max(met.values()) <= 4                     # 7 rounds, 3 would be even


def test_rotation_is_repeatable_and_keeps_seats():
    names = ['Ann', 'Ben', 'Cal', 'Dee', 'Eve', 'Fay']
    first = planner.plan_round(names, 2, [], seed=5)
    assert first == planner.plan_round(names, 2, [], seed=5)
    again = planner.plan_round(names, 2, [first['tables']], seed=6)
    was = {name: (t['switch'], seat) for t in first['tables']
           for seat, name in enumerate(t['players'])}
    for table in again['tables']:
        for seat, name in enumerate(table['players']):
            if was[name][0] == table['switch']:
                assert was[name][1] == seat           # same controller


def test_rotation_newcomer_and_returner_get_in_first():
    names = ['A', 'B', 'C', 'D', 'E']
    history, _ = play(names, 1, 3)
    rnd = planner.plan_round(names + ['New'], 1, history, seed=3)
    assert 'New' in rnd['tables'][0]['players']
    # Someone back from a break has waited longest, but owes nothing:
    # they play this round and then take their turn like everyone else.
    history.append(rnd['tables'])
    later = planner.plan_round(names + ['New'], 1, history, seed=4)
    assert len(later['bench']) == 2


def test_plan_rotation_text_and_limits():
    plan = planner.plan_rotation(10, switches=2, capture=1)
    assert plan['table_sizes'] == [4, 4] and plan['bench'] == 2
    text = ' '.join(plan['steps'])
    assert '8 race each round' in text and '2 sit out' in text
    assert '1 round in every 5' in text
    assert 'average points per race' in text
    assert '1 sits out' in ' '.join(planner.plan_rotation(5, 1)['steps'])
    text = ' '.join(planner.plan_rotation(4, 3, ranking='total')['steps'])
    assert 'Only 1 of your 3 Switches is needed' in text
    assert 'Ranked by total points' in text
    for bad in ({'players': 1}, {'players': 25},
                {'players': 6, 'races_per_round': 0},
                {'players': 6, 'ranking': 'vibes'},
                {'players': 6, 'switches': 2, 'capture': 3}):
        with pytest.raises(planner.PlanError):
            planner.plan_rotation(**bad)


def test_rank_night_by_average_or_total():
    rows = [
        {'player': 'Grinder', 'points': 96, 'wins': 2, 'races': 10},
        {'player': 'Sharp',   'points': 78, 'wins': 4, 'races': 6},
        {'player': 'Lucky',   'points': 15, 'wins': 1, 'races': 1},
        {'player': 'Idle',    'points': 0,  'wins': 0, 'races': 0},
    ]
    by_avg = planner.rank_night(rows, 'average')
    assert [r['player'] for r in by_avg] == ['Sharp', 'Grinder', 'Lucky', 'Idle']
    assert by_avg[0]['avg_points'] == 13.0 and by_avg[0]['rank'] == 1
    # One lucky race does not top the table under average ranking.
    assert by_avg[2]['provisional'] is True and by_avg[0]['provisional'] is False

    by_total = planner.rank_night(rows, 'total')
    assert [r['player'] for r in by_total] == ['Grinder', 'Sharp', 'Lucky', 'Idle']
    assert not any(r['provisional'] for r in by_total)
    assert rows[0].get('rank') is None                # inputs untouched


def test_rotation_sheet_and_capture_target():
    one = block('', 1, 1, races=1)
    two = block('', 2, 1, races=0)
    two['session_id'] = 99
    sheet = lambda **kw: planner.build_rotation_sheet(
        'playing', 3, [one, two], ['Kim', 'Lou'], **kw)
    assert sheet() == {'action': 'play', 'headline':
                       'Round 3 is on. Sitting out: Kim and Lou.'}
    assert planner.rotation_capture_target([one, two], 2) is two
    assert planner.rotation_capture_target([one, two], 3) is None

    one.update(race_count=2, pending_count=1)         # full, one to review
    assert planner.rotation_capture_target([one, two], 1) is None
    assert sheet()['action'] == 'review'
    assert 'Switch 1' in sheet()['headline']

    one.update(race_count=3, pending_count=0, done=True)
    two.update(race_count=3, done=True)
    done = sheet(upcoming={'bench': ['Ann']})
    assert done == {'action': 'next', 'headline':
                    'Round 3 is done. Start round 4. Sitting out next: Ann.'}
    assert planner.build_rotation_sheet('complete', 3, [], [], winner='Ann') \
        == {'action': 'done', 'headline': 'Ann won the night.'}
