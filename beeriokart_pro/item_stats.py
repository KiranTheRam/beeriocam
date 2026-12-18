"""Captured item estimates are independent of the race's approval and score."""
from collections import Counter
import json
import time

ERRORS = {
    'recording': 'Recording unavailable',
    'key': 'Claude key missing',
    'layout': 'Unsupported player layout',
    'claude': 'Claude could not review the footage',
    'timeout': 'Watcher timed out',
}


def initial(request, players):
    if not request:
        return ''
    if request == 'queued' and 2 <= len(players) <= 4:
        return json.dumps({'status': 'queued', 'players': players, 'updated': time.time()})
    error = request if request in ('recording', 'key') else 'layout'
    return json.dumps({'status': 'failed', 'error': error})


def load(raw):
    if not raw:
        return {}
    review = json.loads(raw)
    # A laptop can shut down before it sends a result. Show a warning
    # without blocking a late completion from that same capture.
    if review['status'] in ('queued', 'running') and time.time() - review['updated'] > 900:
        return {'status': 'failed', 'error': 'timeout'}
    return review


def transition(review, data):
    """Apply an authenticated watcher update. Retries replace nothing."""
    status = data.get('status')
    current = review.get('status')
    if current == status and status in ('complete', 'failed'):
        return review
    if current not in ('queued', 'running'):
        raise ValueError('This race has no pending item review')
    if status == 'failed' and data.get('error') in ('recording', 'claude'):
        return {'status': 'failed', 'error': data['error']}
    if status == 'running':
        return {**review, 'updated': time.time(), 'status': 'running'}
    if current != 'running' or status != 'complete':
        raise ValueError('Unexpected item review status')

    events = data.get('events')
    if not isinstance(events, list) or len(events) > 1000:
        raise ValueError('Expected a list of item events')
    seen = set()
    for e in events:
        if (not isinstance(e, dict) or set(e) != {'seat', 'item', 'action', 'second'}
                or type(e['seat']) is not int or not 1 <= e['seat'] <= len(review['players'])
                or type(e['second']) not in (int, float) or not 0 <= e['second'] <= 1200
                or e['action'] not in ('used', 'hit', 'rescued')
                or (e['action'] == 'rescued' and e['item'] != 'lakitu')
                or not isinstance(e['item'], str) or not 1 <= len(e['item'].strip()) <= 40):
            raise ValueError('Invalid item event')
        key = (e['seat'], e['item'], e['action'], e['second'])
        if key in seen:
            raise ValueError('Duplicate item event')
        seen.add(key)
    positions = data.get('positions', [])
    if not isinstance(positions, list) or len(positions) > 360:
        raise ValueError('Invalid position samples')
    previous = -1
    for sample in positions:
        if (not isinstance(sample, dict) or set(sample) != {'second', 'ranks'}
                or type(sample['second']) not in (int, float)
                or not (0 <= sample['second'] <= 1200 and sample['second'] > previous)
                or not isinstance(sample['ranks'], list)
                or len(sample['ranks']) != len(review['players'])
                or any(type(rank) is not int or not 0 <= rank <= 24 for rank in sample['ranks'])):
            raise ValueError('Invalid position sample')
        ranks = [n for n in sample['ranks'] if n]
        if len(set(ranks)) != len(ranks):
            raise ValueError('Duplicate position in sample')
        previous = sample['second']
    return {'status': 'complete', 'players': review['players'], 'positions': positions,
            'events': sorted(events, key=lambda e: e['second'])}


def describe(review):
    """A race card shows the observations behind the totals."""
    status = review.get('status')
    if status == 'failed':
        return {'label': ERRORS[review['error']], 'failed': True}
    if status in ('queued', 'running'):
        return {'label': 'Queued' if status == 'queued' else 'Reviewing footage…'}
    if status == 'complete':
        lines = []
        for event in review['events']:
            name = review['players'][event['seat'] - 1]
            action = {'used': 'used', 'hit': 'hit by', 'rescued': 'rescued by'}[event['action']]
            mins, secs = divmod(event['second'], 60)
            lines.append(f"{int(mins)}:{secs:04.1f} · {name} {action} {event['item']}")
        label = (f'{len(lines)} estimated events' if lines else 'No clear events')
        return {'label': label, 'lines': lines}


def dashboard(races):
    """Include pending jobs in status. Only confirmed races award leaders."""
    counts = Counter()
    failures = Counter()
    tallies = {'Items used': Counter(), 'Red shells thrown': Counter(),
               'Red shell hits taken': Counter()}
    for race in races:
        review = load(race['item_review'])
        if not review:
            continue
        status = review['status']
        counts[status] += 1
        if status == 'failed':
            failures[ERRORS[review['error']]] += 1
        if status != 'complete' or race['status'] != 'confirmed':
            continue
        for e in review['events']:
            player = review['players'][e['seat'] - 1]
            used = e['action'] == 'used'
            if used:
                tallies['Items used'][player] += 1
            if e['item'] == 'red shell':
                key = 'Red shells thrown' if used else 'Red shell hits taken'
                tallies[key][player] += 1
    if not counts:
        return None
    leaders = []
    for label, scores in tallies.items():
        if scores:
            high = max(scores.values())
            leaders.append({'label': label, 'count': high, 'players': sorted(
                p for p, score in scores.items() if score == high)})
    return {'counts': counts, 'failures': failures, 'leaders': leaders}
