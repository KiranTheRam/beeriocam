"""Night planner: "how many players, how many Switches" in, a format and
a schedule out. Two kinds of night: a tournament (groups, then a Grand
Final) and a casual rotation (no bracket, everyone keeps racing).

Pure functions, no Flask and no database, so the rules live in one
place: the new-tournament modal previews a plan through /api/plan, the
app uses the same functions to seat groups on Switches, pick who
advances, and build the live run sheet on the tournament page.

The rules:

- A Switch seats at most four (split-screen, and the capture colours
  stop at P4), so players split into the fewest balanced groups of 4
  or fewer. Up to four players skip the group stage entirely.
- Who reaches the Grand Final depends on the group count: two groups
  send their top two, three send their winners plus the best
  runner-up, four send their winners.
- Switch count never changes the format, only the schedule: groups
  play one per Switch, in waves. Switches with capture are numbered
  first. The host picks the final Switch when advancing.

A rotation has no format to pick, only rounds to seat:

- Each round fills the Switches with tables of 2 to 4. When there are
  more players than seats, whoever has waited longest gets in first,
  so sitting out is shared evenly.
- Tables are redrawn every round to avoid repeating match-ups, and
  anyone staying on a Switch keeps their seat (and their controller).
- The night's table ranks by average points per race or by total
  points, the admin's choice.
"""

import random
from itertools import combinations, permutations
from math import ceil, gcd

MAX_PER_SWITCH = 4
MIN_PLAYERS = 3
MAX_PLAYERS = 16
MAX_GROUPS = 4
MAX_SWITCHES = 4
MAX_ROSTER = 24          # a rotation's player list, bench included
RANKINGS = ('average', 'total')


class PlanError(ValueError):
    """The inputs cannot make a tournament."""


def _plural(n, word):
    return f'{n} {word}' if n == 1 else f'{n} {word}s'


def _join(parts):
    """['a', 'b', 'c'] -> 'a, b and c'."""
    parts = list(parts)
    if len(parts) <= 1:
        return ''.join(parts)
    return ', '.join(parts[:-1]) + ' and ' + parts[-1]


# ── Format ────────────────────────────────────────────────────
def group_sizes(players):
    """Balanced group sizes, larger groups first: 13 -> [4, 3, 3, 3].
    Four players or fewer are a single group, which is the final."""
    if players <= MAX_PER_SWITCH:
        return [players]
    count = ceil(players / MAX_PER_SWITCH)
    base, extra = divmod(players, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


def advance_rule(n_groups):
    """(seats per group, wildcard) for a group stage of this size. The
    wildcard is one extra seat for the best runner-up."""
    if n_groups <= 2:
        return 2, False
    if n_groups == 3:
        return 1, True
    return 1, False


def advance_slots(n_groups, group_size):
    """Seats one group sends to the final. A group never advances
    whole, so a 2-player head-to-head sends only its winner."""
    per_group, _ = advance_rule(n_groups)
    return min(per_group, max(1, group_size - 1))


def final_seats(sizes):
    """How many players the Grand Final seats for these group sizes."""
    if not sizes:
        return 0
    if len(sizes) == 1:
        return sizes[0]
    _, wildcard = advance_rule(len(sizes))
    seats = sum(advance_slots(len(sizes), size) for size in sizes)
    return min(MAX_PER_SWITCH, seats + (1 if wildcard else 0))


# ── Schedule ──────────────────────────────────────────────────
def assign_switches(n_heats, switches):
    """Seat heats on Switches in play order, one per Switch per wave:
    [(switch, order)], both 1-based, `order` being the heat's place in
    that Switch's queue. Extra Switches beyond the heat count go
    unused; later waves fill from Switch 1, where capture lives."""
    used = max(1, min(switches, n_heats))
    return [(i % used + 1, i // used + 1) for i in range(n_heats)]


def _check(players, switches, capture, races_per_heat):
    if not MIN_PLAYERS <= players <= MAX_PLAYERS:
        raise PlanError(
            f'A tournament needs {MIN_PLAYERS}-{MAX_PLAYERS} players')
    if not 1 <= switches <= MAX_SWITCHES:
        raise PlanError(f'Switches must be 1-{MAX_SWITCHES}')
    if not 0 <= capture <= switches:
        raise PlanError('Capture cannot exceed the number of Switches')
    if not 2 <= races_per_heat <= 6:
        raise PlanError('Races per heat must be 2-6')


def plan_tournament(players, switches=1, capture=0, races_per_heat=3,
                    final_races=None):
    """The full plan for a night, as a JSON-ready dict. `steps` is the
    plain-language version, in the order things happen."""
    _check(players, switches, capture, races_per_heat)
    if final_races is None:
        final_races = races_per_heat
    if not 2 <= final_races <= 6:
        raise PlanError('Grand Final races must be 2-6')
    sizes = group_sizes(players)
    final_only = len(sizes) == 1
    final = {'switch': 1, 'capture': capture >= 1,
             'seats': final_seats(sizes)}

    if final_only:
        steps = [
            f'{players} players fit on one Switch: straight to a Grand '
            f'Final of {_plural(final_races, "race")}, no group stage.',
            'Play it on Switch 1.',
            _capture_step(1, capture),
        ]
        return {
            'players': players, 'switches': switches, 'switches_used': 1,
            'capture': capture, 'races_per_heat': races_per_heat,
            'final_races': final_races,
            'final_only': True, 'groups': [], 'waves': 0,
            'advance': {'per_group': 0, 'wildcard': False,
                        'final_seats': final['seats']},
            'final': final, 'total_races': final_races, 'steps': steps,
        }

    per_group, wildcard = advance_rule(len(sizes))
    seating = assign_switches(len(sizes), switches)
    used = min(switches, len(sizes))
    groups = [{
        'label': chr(ord('A') + i), 'size': size,
        'switch': switch, 'order': order, 'capture': switch <= capture,
        'advance': advance_slots(len(sizes), size),
    } for i, (size, (switch, order)) in enumerate(zip(sizes, seating))]
    waves = max(g['order'] for g in groups)

    shape = (f'of {sizes[0]}' if len(set(sizes)) == 1
             else f'({", ".join(str(s) for s in sizes)})')
    steps = [f'{players} players: {len(sizes)} groups {shape}, '
             f'{_plural(races_per_heat, "race")} each.']
    for wave in range(1, waves + 1):
        seated = [f'Group {g["label"]} on Switch {g["switch"]}'
                  for g in groups if g['order'] == wave]
        lead = 'Start with' if wave == 1 else 'Then'
        if waves == 1:
            lead = 'All at once:' if len(seated) > 1 else 'Play'
        steps.append(f'{lead} {_join(seated)}.')
    if switches > used:
        steps.append(f'Only {used} of your {switches} Switches are needed.')

    seats = final['seats']
    if wildcard:
        who = 'Group winners plus the best runner-up'
    elif per_group >= 2:
        short = [g['label'] for g in groups if g['advance'] < per_group]
        who = 'The top 2 of each group'
        if short:
            who += (f' (only the winner of Group {_join(short)})')
    else:
        who = 'Group winners'
    steps.append(f'{who} reach a {seats}-player Grand Final of {final_races} races. '
                 'Choose the Switch when advancing.')
    steps.append(_capture_step(used, capture))

    return {
        'players': players, 'switches': switches, 'switches_used': used,
        'capture': capture, 'races_per_heat': races_per_heat, 'final_races': final_races,
        'final_only': False, 'groups': groups, 'waves': waves,
        'advance': {'per_group': per_group, 'wildcard': wildcard,
                    'final_seats': seats},
        'final': final,
        'total_races': len(sizes) * races_per_heat + final_races,
        'steps': steps,
    }


def _capture_step(used, capture):
    """Which of the Switches in play record themselves."""
    covered = min(capture, used)
    if covered <= 0:
        return 'No capture tonight: enter every race by hand.'
    if covered >= used:
        return ('Every Switch in play auto-captures.' if used > 1
                else 'Switch 1 auto-captures.')
    auto = _join(f'Switch {n}' for n in range(1, covered + 1))
    manual = _join(f'Switch {n}' for n in range(covered + 1, used + 1))
    return (f'{auto} auto-capture{"s" if covered == 1 else ""}. '
            f'Enter races on {manual} by hand.')


# ── Live run sheet ────────────────────────────────────────────
def _heat(block, title):
    """One heat as the run sheet shows it."""
    pending = block.get('pending_count', 0)
    return {
        'session_id':    block['session_id'],
        'title':         title,
        'label':         block.get('label', ''),
        'players':       block.get('players', []),
        'player_colors': block.get('player_colors', {}),
        'race_count':    block.get('race_count', 0),
        'races_target':  block.get('races_target', 0),
        'done':          bool(block.get('done')),
        'pending_count': pending,
        'watcher':       bool(block.get('watcher')),
        'started':       bool(block.get('race_count', 0) or pending),
    }


def build_run_sheet(status, groups, final, switches, capture, champion=''):
    """What is on each Switch right now and what comes next, plus one
    headline saying what to do. Recomputed from the live standings on
    every render, so it advances by itself as heats finish.

    `groups` and `final` are the tournament overview's session blocks
    (each with switch, order, done, race_count, ...). Returns
    {action, headline, switches: [{num, capture, now, next, free,
    suggest}]}; action is play / review / advance / crown / done.
    """
    if status == 'complete':
        return {'action': 'done', 'switches': [],
                'headline': (f'{champion} is the champion.' if champion
                             else 'The tournament is over.')}

    if status == 'final' and final:
        num = final.get('switch') or 1
        heat = _heat(final, 'GRAND FINAL')
        card = {'num': num, 'capture': num <= capture, 'now': heat,
                'next': [], 'free': False, 'suggest': None}
        if heat['done']:
            action, headline = 'crown', ('The Grand Final is done. '
                                         'Crown the champion.')
        elif (heat['pending_count']
              and heat['race_count'] + heat['pending_count']
              >= heat['races_target']):
            action = 'review'
            headline = (f'Review {_plural(heat["pending_count"], "race")} '
                        'to finish the Grand Final.')
        else:
            action = 'play'
            race = min(_raced(heat) + 1, heat['races_target'])
            headline = (f'Grand Final on Switch {num}: race {race} of '
                        f'{heat["races_target"]}.')
        return {'action': action, 'headline': headline, 'switches': [card]}

    # Group stage: each Switch works through its own queue.
    count = max([switches] + [g.get('switch') or 1 for g in groups])
    cards = []
    for num in range(1, count + 1):
        queue = [g for g in groups if (g.get('switch') or 1) == num]
        current = next((g['session_id'] for g in queue if g.get('watcher')), None)
        left = [_heat(g, f'GROUP {g["label"]}')
                for g in _play_queue(queue, current)]
        review = [_heat(g, f'GROUP {g["label"]}') for g in queue
                  if _full(g) and not g.get('done')]
        cards.append({'num': num, 'capture': num <= capture,
                      'now': left[0] if left else None, 'next': left[1:],
                      'review': review,
                      'free': not left, 'suggest': None,
                      'assigned': bool(queue)})

    # A free Switch next to a queue is wasted time: offer it the first
    # heat still waiting its turn elsewhere.
    waiting = [h for c in cards for h in c['next'] if not h['started']]
    for card in cards:
        if card['free'] and waiting:
            card['suggest'] = waiting.pop(0)
    # Switches that never had a heat and have nothing to offer are noise.
    cards = [c for c in cards if c.pop('assigned') or c['suggest']]

    if groups and all(g.get('done') for g in groups):
        headline = 'Every group is done. Advance to the Grand Final.'
        if any(g.get('tie') for g in groups):
            headline += ' A tie at the cut line needs your call.'
        return {'action': 'advance', 'headline': headline, 'switches': cards}

    playing = [f'{c["now"]["title"].title()} on Switch {c["num"]}'
               for c in cards if c['now']]
    headline = f'Now playing: {_join(playing)}.' if playing else ''
    upcoming = [f'{h["title"].title()} on Switch {c["num"]}'
                for c in cards for h in c['next'][:1]]
    if upcoming:
        headline += f' Up next: {_join(upcoming)}.'
    stuck = [h for c in cards for h in c['review']]
    action = 'play'
    if stuck:
        action = 'review'
        headline = (f'Review the captured races in '
                    f'{_join(h["title"].title() for h in stuck)}. '
                    + headline).strip()
    return {'action': action, 'headline': headline, 'switches': cards}


# ── Capture target ────────────────────────────────────────────
def _raced(block):
    """Races run in a heat so far, counting ones waiting for review."""
    return block.get('race_count', 0) + block.get('pending_count', 0)


def _full(block):
    """Every race of the heat has been run. Captured races still
    waiting for review count: the players have moved on even if the
    admin has not confirmed yet."""
    return _raced(block) >= block.get('races_target', 0)


def _play_queue(groups, current):
    """The watcher and both displays must agree on who takes the seats."""
    left = sorted((g for g in groups if not _full(g)),
                  key=lambda g: (g.get('order') or 0, g.get('label', '')))
    for i, heat in enumerate(left):
        if heat.get('session_id') == current and _raced(heat):
            left.insert(0, left.pop(i))
            break
    return left


def capture_target(status, groups, final, switch, current=None):
    """The heat a watcher on `switch` should be posting to right now,
    or None when there is nothing for it to capture.

    It is the first heat in that Switch's queue with races left to
    run. `current` is the session id the watcher is on: a heat it has
    already started is kept until it fills, so discarding a bad read
    from an earlier heat (which reopens it) cannot drag the watcher
    back while the next group is mid-heat.
    """
    if status == 'complete':
        return None
    if status == 'final':
        if (final and (final.get('switch') or 1) == switch
                and not _full(final)):
            return final
        return None
    left = _play_queue((g for g in groups if (g.get('switch') or 1) == switch),
                       current)
    return left[0] if left else None


# ── Rotation nights ───────────────────────────────────────────
def table_sizes(players, switches):
    """([table sizes], how many sit out) for one rotation round: the
    fewest balanced tables that seat everyone who fits. 10 players on
    2 Switches -> ([4, 4], 2); 6 on 2 -> ([3, 3], 0)."""
    seats = min(players, MAX_PER_SWITCH * switches)
    if seats < 2:
        raise PlanError('A round needs at least 2 players')
    count = min(switches, ceil(seats / MAX_PER_SWITCH))
    base, extra = divmod(seats, count)
    return ([base + (1 if i < extra else 0) for i in range(count)],
            players - seats)


def plan_round(players, switches, history=(), seed=0):
    """Seat one rotation round.

    `players` are the active names in roster order; `history` is the
    rounds played so far, oldest first, each a list of tables
    {switch, players} (seat order). Returns {tables: [{switch,
    players}], bench: [names]}. The same inputs and seed always give
    the same round, so the page can show a round before it starts.
    """
    players = list(players)
    sizes, benched = table_sizes(len(players), switches)

    last, games, pairs = {}, {}, {}
    for index, tables in enumerate(history):
        for table in tables:
            names = table.get('players') or []
            for name in names:
                last[name] = index
                games[name] = games.get(name, 0) + 1
            for a, b in combinations(names, 2):
                key = frozenset((a, b))
                pairs[key] = pairs.get(key, 0) + 1

    # Longest wait first; among equals, whoever has raced least.
    order = {name: i for i, name in enumerate(players)}
    queue = sorted(players, key=lambda n: (last.get(n, -1),
                                           games.get(n, 0), order[n]))
    seated = queue[:len(players) - benched]
    bench = sorted(queue[len(seated):], key=order.get)

    # Split the seated players into tables that repeat as few past
    # match-ups as possible. A seeded shuffle search: small enough to
    # run on every page load, good enough for a living room.
    rng = random.Random(seed)
    best_cost, best = None, None
    for _ in range(300 if len(sizes) > 1 else 1):
        pool = seated[:]
        rng.shuffle(pool)
        tables, at = [], 0
        for size in sizes:
            tables.append(pool[at:at + size])
            at += size
        cost = sum(pairs.get(frozenset(pair), 0) ** 2
                   for table in tables for pair in combinations(table, 2))
        if best_cost is None or cost < best_cost:
            best_cost, best = cost, tables
        if cost == 0:
            break

    # Which table goes on which Switch: bigger tables on the lower
    # (capture) Switches, and otherwise move as few people as possible.
    previous = {}
    if history:
        for table in history[-1]:
            for seat, name in enumerate(table.get('players') or []):
                previous[name] = (table.get('switch'), seat)

    def staying(arrangement):
        return sum(1 for switch, table in enumerate(arrangement, 1)
                   for name in table if previous.get(name, (0,))[0] == switch)

    arrangements = [list(a) for a in permutations(best)
                    if [len(t) for t in a] == sizes]
    best = max(arrangements, key=staying)

    out = []
    for switch, table in enumerate(best, 1):
        # Anyone staying on this Switch keeps their seat, so their
        # controller (and their colour) stays with them.
        seats = [None] * len(table)
        movers = []
        for name in table:
            was_switch, was_seat = previous.get(name, (0, 0))
            if (was_switch == switch and was_seat < len(seats)
                    and seats[was_seat] is None):
                seats[was_seat] = name
            else:
                movers.append(name)
        for i, name in enumerate(seats):
            if name is None:
                seats[i] = movers.pop(0)
        out.append({'switch': switch, 'players': seats})
    return {'tables': out, 'bench': bench}


def plan_rotation(players, switches=1, capture=0, races_per_round=2,
                  ranking='average'):
    """The plan for a casual night, as a JSON-ready dict with the same
    plain-language `steps` a tournament plan has."""
    if not 2 <= players <= MAX_ROSTER:
        raise PlanError(f'A casual night needs 2-{MAX_ROSTER} players')
    if not 1 <= switches <= MAX_SWITCHES:
        raise PlanError(f'Switches must be 1-{MAX_SWITCHES}')
    if not 0 <= capture <= switches:
        raise PlanError('Capture cannot exceed the number of Switches')
    if not 1 <= races_per_round <= 6:
        raise PlanError('Races per round must be 1-6')
    if ranking not in RANKINGS:
        raise PlanError('Ranking must be average or total')

    sizes, benched = table_sizes(players, switches)
    used = len(sizes)
    mixed = ' and '.join(str(n) for n in sorted(set(sizes), reverse=True))
    shape = f'of {sizes[0]}' if len(set(sizes)) == 1 else f'of {mixed}'
    where = ('one table' if used == 1
             else f'{used} tables {shape}, one per Switch')
    if benched:
        consoles = '1 Switch' if used == 1 else f'{used} Switches'
        steps = [f'{players} players, {consoles}: '
                 f'{players - benched} race each round ({where}) and '
                 f'{benched} {"sits" if benched == 1 else "sit"} out.']
        every = gcd(benched, players)
        steps.append('Whoever has waited longest gets in first: everyone '
                     f'sits out {_plural(benched // every, "round")} in '
                     f'every {players // every}.')
    else:
        steps = [f'{players} players: everyone races every round '
                 f'({where}).']
    reshuffle = ('Tables are redrawn every round so you race different '
                 'people. ' if used > 1 or benched else '')
    steps.append(f'{reshuffle}{_plural(races_per_round, "race")} per round, '
                 'then start the next one. Players can join or take a '
                 'break between rounds.')
    if switches > used:
        steps.append(f'Only {used} of your {switches} Switches '
                     f'{"is" if used == 1 else "are"} needed.')
    steps.append(_capture_step(used, capture))
    if ranking == 'average':
        steps.append('Ranked by average points per race, so sitting out '
                     'a round costs nothing.')
    else:
        steps.append('Ranked by total points.')
    return {
        'kind': 'rotation', 'players': players, 'switches': switches,
        'switches_used': used, 'capture': capture,
        'races_per_round': races_per_round, 'ranking': ranking,
        'table_sizes': sizes, 'bench': benched, 'steps': steps,
        'races_per_cycle': used * races_per_round,
    }


def rank_night(rows, ranking='average'):
    """A night's leaderboard from standings rows ({player, points,
    wins, races, ...}). Adds avg_points and rank, and sorts by the
    chosen ranking: average points per race, or total points.

    Under average ranking one lucky race would top the table, so a
    player with fewer than half the races of the busiest player is
    listed below the rest and flagged provisional until they catch up.
    """
    most = max((r.get('races', 0) for r in rows), default=0)
    out = []
    for row in rows:
        races = row.get('races', 0)
        entry = dict(row)
        entry['avg_points'] = (round(row.get('points', 0) / races, 2)
                               if races else 0.0)
        entry['provisional'] = bool(ranking == 'average' and races * 2 < most)
        out.append(entry)
    if ranking == 'average':
        out.sort(key=lambda r: (r['provisional'], -r['avg_points'],
                                -r.get('wins', 0), -r.get('points', 0)))
    else:
        out.sort(key=lambda r: (-r.get('points', 0), -r.get('wins', 0),
                                -r['avg_points']))
    for rank, entry in enumerate(out, 1):
        entry['rank'] = rank
    return out


def rotation_capture_target(tables, switch):
    """The table a watcher on `switch` should capture this round, or
    None once it has run all its races (waiting for the next round)."""
    for table in tables:
        if (table.get('switch') or 1) == switch and not _full(table):
            return table
    return None


def build_rotation_sheet(status, round_num, tables, bench, upcoming=None,
                         winner=''):
    """One line saying where a casual night stands and what to do:
    {action, headline}; action is play / review / next / done."""
    if status == 'complete':
        return {'action': 'done',
                'headline': (f'{winner} won the night.' if winner
                             else 'The night is over.')}
    stuck = [t for t in tables
             if not t.get('done') and t.get('pending_count') and _full(t)]
    if stuck:
        where = _join(f'Switch {t.get("switch")}' for t in stuck)
        return {'action': 'review',
                'headline': f'Review the captured races on {where} to '
                            f'finish round {round_num}.'}
    if tables and all(t.get('done') for t in tables):
        headline = f'Round {round_num} is done. Start round {round_num + 1}.'
        sitting = (upcoming or {}).get('bench') or []
        if sitting:
            headline += f' Sitting out next: {_join(sitting)}.'
        return {'action': 'next', 'headline': headline}
    headline = f'Round {round_num} is on.'
    if bench:
        headline += f' Sitting out: {_join(bench)}.'
    return {'action': 'play', 'headline': headline}
