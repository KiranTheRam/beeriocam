"""Two synthetic HDMI feeds through OpenCV, the HTTP client and the app.

Run from the repository root with pytest and both requirements files installed.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

import numpy as np
import pytest
from werkzeug.serving import make_server


def panel(order):
    """Stack coloured player rows with two white score columns per row."""
    colors = {1: (0, 210, 255), 2: (255, 100, 0), 3: (0, 0, 255), 4: (130, 255, 0)}
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    for i, seat in enumerate(order):
        y = 100 + 21 * i
        frame[y:y+18, 190:450] = colors[seat]
        for x in (350, 420):
            frame[y+4:y+13, x:x+10] = 255
    return frame


@pytest.mark.parametrize('final_setup', [{}, {'switch': 2, 'final_races': 3}])
def test_parallel_feeds_through_grand_final(tmp_path, monkeypatch, final_setup):
    root = Path(__file__).resolve().parent
    for directory in ('beeriokart_pro', 'capture_host'):
        monkeypatch.syspath_prepend(str(root / directory))

    import app
    from capture_flow import (CaptureFlow, GLIMPSE_EVERY, PANEL_CLEAR_CHECKS,
                              POST_LOCKOUT_SECONDS)
    from detector import ScreenStabilityDetector
    from flask_client import FlaskClient
    from follow import SwitchFollower
    from vision.color_reader import ColorReader
    from vision.track_reader import TrackMatcher

    monkeypatch.setattr(app, 'DB_PATH', str(tmp_path / 'cup.db'))
    monkeypatch.setattr(app, 'CAPTURES_DIR', str(tmp_path / 'frames'))
    monkeypatch.setattr(app, 'TRACK_TEMPLATES_DIR', str(tmp_path / 'tracks'))
    monkeypatch.setattr(app, 'CAPTURE_TOKEN_ENV', 'test-token')
    monkeypatch.setattr(app, 'CF_ACCESS_TEAM_DOMAIN', '')
    monkeypatch.setattr(app, 'AUTH_DEV_EMAIL', 'operator@example.org')
    monkeypatch.setattr(app, 'ADMIN_EMAILS', {app.AUTH_DEV_EMAIL})
    monkeypatch.setattr(app, '_watcher_seen', {})
    app.init_db()
    app.set_setting('auto_confirm', '1')
    admin = app.app.test_client()
    tid = admin.post('/tournaments', json={
        'name': 'Cup', 'switches': 2, 'capture_switches': 2, 'races_per_heat': 2,
        'groups': [[f'{letter}{i}' for i in range(1, 5)] for letter in 'ABCD']
    }).get_json()['id']

    server = make_server('127.0.0.1', 0, app.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # The synthetic feed has only the results panel. Supply a known
    # course-select tooltip so these races qualify for auto-confirm.
    tooltip = np.full((24, 120), 255, np.uint8)

    def watcher(number):
        client = FlaskClient(f'http://127.0.0.1:{server.server_port}', 'test-token')
        tournament = client.list_targets()[0]
        flow = CaptureFlow(ColorReader(), client, None, ScreenStabilityDetector(),
                           {}, save_captures=False, notify_sound=False)
        flow.track_matcher = TrackMatcher({'mkworld_crown_city': {
            'name': 'Crown City', 'masks': [tooltip]}})
        flow.follower = SwitchFollower(client, tournament, number,
                                       reader_factory=lambda m: ColorReader(players=m))
        flow.follower.beat()
        assert flow.follower.sync(flow)
        return flow

    def race(flow, order):
        # A race elapses between results panels on a feed without lap timing.
        now = (flow._posted_at or 0) + POST_LOCKOUT_SECONDS + 1
        flow._race_track_crop = tooltip
        frame = panel(order)
        for _ in range(8):
            flow.on_frame(frame, t=now)
        assert flow.last_race['state'] == 'confirmed'
        flow.follower.beat()
        # The old results panel lingers during the roster handoff.
        for _ in range(8):
            flow.on_frame(frame, t=now)
        blank = np.zeros_like(frame)
        for _ in range(GLIMPSE_EVERY * PANEL_CLEAR_CHECKS + 2):
            flow.on_frame(blank, t=now)
        return flow.last_race['places']['1st']

    try:
        one, two = watcher(1), watcher(2)
        with ThreadPoolExecutor(max_workers=2) as workers:
            for left, right in [('A', 'B'), ('C', 'D')]:
                for x, y in [('1234', '4321'), ('2134', '3421')]:
                    first = workers.submit(race, one, list(map(int, x)))
                    second = workers.submit(race, two, list(map(int, y)))
                    assert (first.result(), second.result()) == (left + x[0], right + y[0])
        assert one.session is two.session is None
        overview = admin.get('/dashboard/data').get_json()['tournament']
        assert overview['run_sheet']['action'] == 'advance'
        assert [len(g['races']) for g in overview['groups']] == [2, 2, 2, 2]
        assert overview['last_race']['track'] == 'Crown City'
        assert len(list((tmp_path / 'frames').glob('*.jpg'))) == 8
        assert admin.post(f'/tournaments/{tid}/advance', json={
            'players': ['A1', 'B4', 'C1', 'D4'], **final_setup}).get_json()['success']
        for flow in (one, two):
            flow.follower.beat()
            flow.follower.sync(flow)
        active, idle = (two, one) if final_setup.get('switch') == 2 else (one, two)
        assert idle.session is None
        assert active.session['title'] == 'GRAND FINAL'
        count = final_setup.get('final_races', 2)
        assert active.session['races_target'] == count
        for order in [[4, 3, 2, 1], [4, 1, 2, 3], [4, 2, 3, 1]][:count]:
            assert race(active, order) == 'D4'
        assert active.session is None
        assert admin.post(f'/tournaments/{tid}/complete', json={}).get_json()['success']
        overview = admin.get('/dashboard/data').get_json()['tournament']
        assert overview['champion'] == 'D4' and overview['races_done'] == 8 + count
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_saved_recording_to_dashboard(tmp_path, monkeypatch):
    """Real recording, HTTP and SQLite with scripted item observations."""
    import shutil
    if not shutil.which('ffmpeg'):
        pytest.skip('requires ffmpeg')
    root = Path(__file__).resolve().parent
    for directory in ('beeriokart_pro', 'capture_host'):
        monkeypatch.syspath_prepend(str(root / directory))
    import app
    from flask_client import FlaskClient
    from item_review import ItemReviewer
    from race_recorder import TAIL_SECONDS
    from test_claude_helper import fake_api
    from test_follow import heat, make_flow, FRAME
    from test_race_recorder import Night
    from vision.claude_helper import ClaudeHelper

    monkeypatch.setattr(app, 'DB_PATH', str(tmp_path / 'cup.db'))
    monkeypatch.setattr(app, 'CAPTURES_DIR', str(tmp_path / 'frames'))
    monkeypatch.setattr(app, 'TRACK_TEMPLATES_DIR', str(tmp_path / 'tracks'))
    monkeypatch.setattr(app, 'CAPTURE_TOKEN_ENV', 'test-token')
    monkeypatch.setattr(app, 'CF_ACCESS_TEAM_DOMAIN', '')
    monkeypatch.setattr(app, 'AUTH_DEV_EMAIL', 'operator@example.org')
    monkeypatch.setattr(app, 'ADMIN_EMAILS', {app.AUTH_DEV_EMAIL})
    app.init_db()
    admin = app.app.test_client()
    sid = admin.post('/sessions', json={
        'name': 'Heat 1', 'players': [{'name': 'Ann'}, {'name': 'Ben'}]}).get_json()['id']
    server = make_server('127.0.0.1', 0, app.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    api, messages = fake_api({'readable': True, 'events': [
        {'sample': 2, 'player': 2, 'action': 'used', 'item': 'red shell'}]})
    client = FlaskClient(f'http://127.0.0.1:{server.server_port}', 'test-token')
    helper = ClaudeHelper(client=api)
    reviewer = ItemReviewer(client, helper, print)
    night = Night(tmp_path)
    try:
        flow, _ = make_flow(heat(sid, 'Heat 1', ['Ann', 'Ben']), client)
        flow.item_reviewer, flow.helper = reviewer, helper
        night.countdown()
        night.go()
        night.play(4)
        night.reader.in_race = False
        night.play(1)
        flow.item_clip = night.rec.review_clip()
        flow._send({'places': {'1st': 'Ben', '2nd': 'Ann'}}, {}, {}, FRAME)
        assert not messages.calls
        night.flow.last_race = flow.last_race
        night.play(TAIL_SECONDS + 1)
        assert not night.rec.recording
        reviewer.pool.shutdown()
        assert len(messages.calls) == 1
        assert 'Ben used red shell' in admin.get(f'/sessions/{sid}').get_data(as_text=True)
    finally:
        night.rec.close()
        reviewer.pool.shutdown()
        server.shutdown()
        thread.join()
        server.server_close()
