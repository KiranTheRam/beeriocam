"""Post-race item estimates. Use real video samples and a fake Claude API."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

import item_review
from flask_client import CaptureClientError
from test_claude_helper import fake_api
from test_follow import FRAME
from test_watcher import FakeApp, make_flow, read
from vision.claude_helper import ClaudeHelper


def test_recorded_frames_only_after_clip_saved(tmp_path, monkeypatch):
    path = tmp_path / "race.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (320, 180))
    assert writer.isOpened()
    for i in range(120):
        writer.write(np.full((180, 320, 3), i, dtype=np.uint8))
    writer.release()

    finished = threading.Event()
    job = threading.Thread(target=lambda: finished.wait(5))
    job.start()
    clip = SimpleNamespace(thread=job, failed=False, path=path)
    event = {"sample": 2, "action": "used", "item": "Red Shells", "player": 1}
    api, calls = fake_api({"readable": True, "events": [event, event]})
    client = Mock()
    reviewer = item_review.ItemReviewer(client, ClaudeHelper(client=api), print)
    monkeypatch.setattr(item_review, "BATCH", 5)
    future = reviewer.submit(23, 'abc', (clip, 1, 2))
    assert not future.done() and not calls.calls
    finished.set()
    future.result(timeout=10)
    assert len(calls.calls) == 2
    for i, call in enumerate(calls.calls):
        blocks = call['messages'][0]['content']
        assert len([b for b in blocks if b['type'] == 'image']) == 5 + i
        assert "P1 left" in blocks[-1]['text']
        assert str(path) not in json.dumps(call)
    running, done = client.post_item_review.call_args_list
    assert running.args == (23, 'abc', 'running')
    assert done.args == (23, 'abc', 'complete')
    assert done.kwargs['events'] == [
        {'second': t, 'seat': 1, 'action': 'used', 'item': 'red shell'}
        for t in (0.5, 3.0)]


@pytest.mark.parametrize('error', ['recording', 'claude', 'undone'])
def test_review_failure_does_not_publish_partial_counts(monkeypatch, error):
    client, helper = Mock(), Mock()
    clip = SimpleNamespace(thread=Mock(), failed=error == 'recording', path='clip.mp4')
    if error == 'undone':
        client.post_item_review.side_effect = CaptureClientError("deleted", 404)
    monkeypatch.setattr(item_review, 'batches', lambda *_: [[(0, {})], [(1, {})]])
    helper.ask_images.side_effect = [
        {'readable': True, 'events': [{'sample': 1, 'action': 'hit', 'item': 'red shell', 'player': 2}]},
        {'readable': False, 'events': []}]
    reviewer = item_review.ItemReviewer(client, helper, print)
    reviewer.submit(14, 'abc', (clip, 0, 2)).result(timeout=3)
    if error != 'claude':
        helper.ask_images.assert_not_called()
    if error != 'undone':
        client.post_item_review.assert_called_with(14, 'abc', 'failed', error=error)
    assert all(c.args[-1] != 'complete' for c in client.post_item_review.call_args_list)


def test_opt_in_and_acknowledgement_freeze_the_recording():
    app = FakeApp()
    app.post_capture = Mock(return_value={'race_id': 52, 'status': 'proposed',
                                          'review_items': True})
    flow = make_flow(app)
    flow._post(read(), FRAME)
    assert 'item_review' not in app.post_capture.call_args.args[1]
    flow = make_flow(app)
    flow.helper = Mock()
    flow.item_reviewer = Mock()
    clip = object()
    flow.item_clip = (clip, 2, {'P1': 'Ann', 'P2': 'Ben'})
    flow._post(read(), FRAME)
    assert app.post_capture.call_args.args[1]['item_review'] == 'queued'
    flow.item_reviewer.submit.assert_called_once_with(
        52, flow.last_race['capture_id'], (clip, 2, 2))
    assert not flow._item_jobs


def test_positions_and_rescues_use_the_existing_frame_batch(monkeypatch):
    batch = [(i / 2, {}) for i in range(9)]
    monkeypatch.setattr(item_review, 'batches', lambda *_: [batch])
    api, calls = fake_api({
        'readable': True,
        'positions': [{'sample': 1, 'ranks': [2, 4, 1]},
                      {'sample': 2, 'ranks': [3, 2, 1]},
                      {'sample': 5, 'ranks': [1, 1, 5]},
                      {'sample': 9, 'ranks': [0, 4, 26]}],
        'events': [{'sample': 4, 'action': 'rescued', 'player': 1, 'item': 'Lakitu'}]})
    events, positions = item_review.read_events(ClaudeHelper(client=api), 'clip', 0, 3)
    assert len(calls.calls) == 1
    assert events == [{'second': 1.5, 'seat': 1, 'action': 'rescued', 'item': 'lakitu'}]
    assert positions == [{'second': 0, 'ranks': [2, 4, 1]},
                         {'second': 2, 'ranks': [0, 0, 5]},
                         {'second': 4, 'ranks': [0, 0, 0]}]


def test_an_unreadable_position_breaks_a_lead_interval(monkeypatch):
    batch = [(i / 2, {}) for i in range(9)]
    monkeypatch.setattr(item_review, 'batches', lambda *_: [batch])
    helper = Mock()
    helper.ask_images.return_value = {
        'readable': True, 'events': [],
        'positions': [{'sample': 1, 'ranks': [1, 3]}, {'sample': 9, 'ranks': [1, 4]}]}
    _, positions = item_review.read_events(helper, 'clip', 0, 2)
    assert positions[1] == {'second': 2, 'ranks': [0, 0]}
