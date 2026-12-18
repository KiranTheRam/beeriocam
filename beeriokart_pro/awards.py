"""Tournament awards. Only the caller's confirmed races enter the show."""
from collections import Counter, defaultdict
import math
import os

import item_stats


ITEMS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         'static', 'img', 'items')


def item_image(slug):
    """URL of the item's art when fetch_images.py got it, else ''
    (the card falls back to its emoji)."""
    if slug and os.path.exists(os.path.join(ITEMS_DIR, f'{slug}.png')):
        return f'/static/img/items/{slug}.png'
    return ''


def tournament_awards(races, players):
    names = {name.strip().lower(): name for name in players}
    scores = defaultdict(Counter)
    splits = defaultdict(list)

    def player(name):
        return names.get(name.strip().lower(), name.strip())

    for race in sorted(races, key=lambda r: r['id']):
        results = race['results']
        dq = {player(p) for p in results.get('dqs', [])}
        finishes = {player(p): pos for pos, p in race['finishes'] if p and pos}
        for p, place in finishes.items():
            if p not in dq:
                scores['races'][p] += 1
                if place == 1:
                    scores['wins'][p] += 1
        for name, amount in results.get('drink_deductions', {}).items():
            if amount:
                scores['drinks'][player(name)] += 1

        # Compare the same course and lap count. A missing split could
        # otherwise make a race look artificially fast or slow.
        expected = results.get('timing', {}).get('laps')
        for name, laps in race['lap_times'].items():
            if (race['track'] and laps and (not expected or len(laps) == expected)
                    and all(type(t) in (int, float) and 0 < t < math.inf for t in laps)):
                splits[player(name), race['track'], len(laps)].append(sum(laps))

        review = item_stats.load(race['item_review'])
        if review.get('status') != 'complete':
            continue
        seats = [player(p) for p in review['players']]
        for event in review['events']:
            p = seats[event['seat'] - 1]
            action = event['action']
            scores[action, event['item']][p] += 1
            if action == 'hit':
                scores['hits'][p] += 1

        # Count only intervals bracketed by two readable first places.
        # Don't carry the lead through a gap, menu or finish screen.
        last = None
        for frame in review.get('positions', []):
            for i, rank in enumerate(frame['ranks']):
                p = seats[i]
                if rank == 1 and last and last['ranks'][i] == 1:
                    seconds = frame['second'] - last['second']
                    if 0 < seconds <= 4:
                        scores['lead'][p] += seconds
                if p in finishes and p not in dq:
                    scores['gain'][p] = max(scores['gain'][p], rank - finishes[p])
            last = frame

    for (p, _, _), times in splits.items():
        if times[-1] > times[0]:
            change = round(100 * (times[-1] / times[0] - 1), 1)
            scores['slower'][p] = max(scores['slower'][p], change)
    for p, seconds in scores['lead'].items():
        scores['lead'][p] = round(seconds, 1)

    awards = []

    def award(key, icon, title, detail, estimate=True, item=None):
        high = max(scores[key].values(), default=0)
        if high > 0:
            winners = sorted((p for p, n in scores[key].items() if n == high), key=str.lower)
            awards.append(dict(icon=icon, title=title, players=winners, estimate=estimate,
                               image=item_image(item),
                               detail=detail.format(n=high, s='' if high == 1 else 's')))

    award('hits', '🎯', 'Public Enemy #1', '{n} item hit{s} taken', item='item_box')
    award(('used', 'red shell'), '🔴', 'Red Shell Dealer', '{n} red shell{s} thrown', item='red_shell')
    award(('hit', 'red shell'), '🧲', 'Shell Magnet', '{n} red shell hit{s} taken', item='triple_red_shell')
    award(('used', 'banana'), '🍌', 'Banana Bandit', '{n} banana{s} dropped', item='banana')
    award(('used', 'mushroom'), '🚀', 'Speed Junkie', '{n} mushroom{s} used', item='mushroom')
    award(('used', 'star'), '⭐', 'Golden Child', '{n} star{s} activated', item='star')
    award(('hit', 'blue shell'), '🐢', 'Blue Shell Victim', '{n} blue shell hit{s} taken', item='spiny_shell')
    award(('rescued', 'lakitu'), '🪂', 'Frequent Flyer', '{n} Lakitu rescue{s}', item='lakitu')
    award('drinks', '🍺', 'Unfinished Business', '{n} unfinished beer{s}', False)
    award('slower', '📉', 'Downward Spiral', '{n}% slower on a repeat course', False)
    award('gain', '📈', 'Comeback Kid', '{n} place{s} recovered by the finish', item='bullet_bill')
    award('lead', '🏁', 'Front Runner', '{n:g} second{s} in first', item='coin')
    award('wins', '🏆', 'Most Wins', '{n} race win{s}', False)
    if not scores['wins']:
        award('races', '🏁', 'Road Warrior', '{n} race{s} finished', False)
    return awards
