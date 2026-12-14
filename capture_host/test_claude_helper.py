"""The Claude helper and how the capture flow uses it, no network.

The API client is a fake that returns canned JSON, so these check the
request shape, the parsing, and the flow's decisions: an unclear panel
goes to Claude and posts for review, the cooldown holds, and a new
track name is asked at race start and used when the race posts.

    python test_claude_helper.py
"""

import json
import sys
from concurrent.futures import Future
from types import SimpleNamespace

import numpy as np

import capture_flow
from test_follow import (FRAME, FakeDetector, FakeLapReader, heat)
from capture_flow import CaptureFlow
from mapping import session_maps
from vision.base import PlayerResult, RaceReadResult, VisionError
from vision.claude_helper import ClaudeHelper, load_world_tracks
from vision.track_reader import TrackMatcher

NIGHT = heat(1, "NIGHT", ["Ann", "Ben", "Cal"])
TRACKS = [("mkworld_crown_city", "Crown City"),
          ("mkworld_desert_hills", "Desert Hills")]


# ── fakes ─────────────────────────────────────────────────────
class FakeMessages:
    def __init__(self, answer, stop_reason="end_turn"):
        self.answer = answer
        self.stop_reason = stop_reason
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="thinking", thinking=""),
                     SimpleNamespace(type="text",
                                     text=json.dumps(self.answer))])


def fake_api(answer, stop_reason="end_turn"):
    messages = FakeMessages(answer, stop_reason)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def done(value=None, error=None):
    future = Future()
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(value)
    return future


class FakeHelper:
    read_panels = True
    read_tracks = True

    def __init__(self, read=None, track=None):
        self.read = read
        self.track = track
        self.reads = []
        self.tracks = 0

    def submit_read(self, frame, players=None):
        self.reads.append(players)
        return done(self.read)

    def submit_track(self, image):
        self.tracks += 1
        return done(self.track)


class Recorder:
    def __init__(self):
        self.posts = []

    def post_capture(self, session_id, results, **kw):
        self.posts.append({"places": results["places"], **kw})
        return {"race_id": len(self.posts), "status": "proposed"}


class FlakyReader:
    """Sees a panel but reads it a different way every frame, the
    colour reader's 'not enough agreement' case."""
    cheap = True

    def __init__(self):
        self.n = 0

    def sees_panel(self, frame):
        return True

    def read_results(self, frame):
        self.n += 1
        return RaceReadResult(is_results_screen=True, players=[
            PlayerResult(character="", position=1,
                         player_number=1 + self.n % 3)])


class FakeScanner:
    def __init__(self, crop, image):
        self.crop, self.image = crop, image

    def update(self, frame):
        pass

    def best(self):
        return self.crop

    def best_image(self):
        return self.image

    def reset(self):
        pass


def claude_read(order):
    return RaceReadResult(is_results_screen=True, players=[
        PlayerResult(character="Mario", position=i, player_number=n)
        for i, n in enumerate(order, 1)])


def make_flow(helper, lap_reader=None, scanner=None, matcher=None):
    number_map, character_map = session_maps(NIGHT)
    client = Recorder()
    flow = CaptureFlow(FlakyReader(), client, NIGHT, FakeDetector(),
                       character_map, number_map=number_map,
                       save_captures=False, notify_sound=False,
                       log=lambda *_: None, lap_reader=lap_reader,
                       track_scanner=scanner, track_matcher=matcher,
                       helper=helper)
    return flow, client


def fire_unclear_burst(flow):
    flow.detector.fire = True
    flow.on_frame(FRAME)      # the burst starts and, at 0s, ends unclear
    flow.on_frame(FRAME)      # the Claude answer is picked up


# ── the helper ────────────────────────────────────────────────
def test_helper_reads_a_panel():
    client, messages = fake_api({"is_results_screen": True, "players": [
        {"player_number": 2, "position": 1, "character": "Luigi"},
        {"player_number": 1, "position": 3, "character": " Peach "},
        {"player_number": 4, "position": 2, "character": "Yoshi"}]})
    helper = ClaudeHelper(client=client, model="claude-sonnet-5-5")
    read = helper.read_results(np.zeros((720, 1280, 3), np.uint8),
                               players={1, 2})
    assert read.is_results_screen
    # P4 is not in the session: scenery, dropped.
    assert [(p.player_number, p.position, p.character)
            for p in read.players] == [(2, 1, "Luigi"), (1, 3, "Peach")]
    call = messages.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    content = call["messages"][0]["content"]
    assert content[0]["source"]["media_type"] == "image/jpeg"
    assert "P1 (yellow), P2 (blue)" in content[1]["text"]


def test_helper_rejects_standings_and_refusals():
    client, _ = fake_api({"is_results_screen": False, "players": []})
    read = ClaudeHelper(client=client).read_results(FRAME)
    assert not read.is_results_screen and read.players == []

    client, _ = fake_api({}, stop_reason="refusal")
    try:
        ClaudeHelper(client=client).read_results(FRAME)
    except VisionError:
        pass
    else:
        raise AssertionError("a refusal must raise VisionError")


def test_helper_names_a_track_from_the_list():
    client, messages = fake_api({"track": "Desert Hills"})
    helper = ClaudeHelper(client=client, tracks=TRACKS)
    image = np.zeros((40, 200, 3), np.uint8)
    assert helper.identify_track(image) == ("mkworld_desert_hills",
                                            "Desert Hills")
    schema = messages.calls[0]["output_config"]["format"]["schema"]
    assert schema["properties"]["track"]["enum"] == [
        "Crown City", "Desert Hills", "unknown"]

    client, _ = fake_api({"track": "unknown"})
    assert ClaudeHelper(client=client, tracks=TRACKS) \
        .identify_track(image) is None


def test_world_track_list_loads_from_the_repo():
    tracks = load_world_tracks()
    assert ("mkworld_crown_city", "Crown City") in tracks


# ── the flow ──────────────────────────────────────────────────
def test_unclear_panel_goes_to_claude_and_posts_for_review():
    capture_flow.BURST_SECONDS, saved = 0.0, capture_flow.BURST_SECONDS
    try:
        helper = FakeHelper(read=claude_read((3, 1, 2)))
        flow, client = make_flow(helper)
        fire_unclear_burst(flow)
        assert helper.reads == [{1, 2, 3}]
        assert len(client.posts) == 1
        post = client.posts[0]
        assert post["places"] == {"1st": "Cal", "2nd": "Ann", "3rd": "Ben"}
        assert post["needs_review"] is True
    finally:
        capture_flow.BURST_SECONDS = saved


def test_claude_saying_no_posts_nothing_and_cooldown_holds():
    capture_flow.BURST_SECONDS, saved = 0.0, capture_flow.BURST_SECONDS
    try:
        helper = FakeHelper(read=RaceReadResult(is_results_screen=False))
        flow, client = make_flow(helper)
        fire_unclear_burst(flow)
        fire_unclear_burst(flow)          # inside the cooldown: not asked
        assert len(helper.reads) == 1
        assert client.posts == []
        assert flow._claude_read is None
    finally:
        capture_flow.BURST_SECONDS = saved


def test_claude_errors_do_not_stop_the_watcher():
    capture_flow.BURST_SECONDS, saved = 0.0, capture_flow.BURST_SECONDS
    try:
        helper = FakeHelper()
        helper.submit_read = lambda *a: done(error=VisionError("offline"))
        flow, client = make_flow(helper)
        fire_unclear_burst(flow)
        assert client.posts == [] and flow._claude_read is None
    finally:
        capture_flow.BURST_SECONDS = saved


def test_no_claude_mid_race():
    capture_flow.BURST_SECONDS, saved = 0.0, capture_flow.BURST_SECONDS
    try:
        helper = FakeHelper(read=claude_read((1, 2, 3)))
        laps = FakeLapReader()
        laps.in_race = True
        flow, client = make_flow(helper, lap_reader=laps)
        fire_unclear_burst(flow)
        assert helper.reads == [] and client.posts == []
    finally:
        capture_flow.BURST_SECONDS = saved


def test_new_track_is_asked_at_race_start_and_learned():
    crop = np.full((24, 120), 255, np.uint8)
    image = np.zeros((56, 152, 3), np.uint8)
    helper = FakeHelper(track=("mkworld_crown_city", "Crown City"))
    laps = FakeLapReader()
    matcher = TrackMatcher()
    flow, client = make_flow(helper, lap_reader=laps,
                             scanner=FakeScanner(crop, image),
                             matcher=matcher)
    laps.events = [("race_start", 0, 0.0)]
    flow.on_frame(FRAME)
    assert helper.tracks == 1                 # asked when the race began
    flow._post(claude_read((1, 2, 3)), FRAME)
    post = client.posts[0]
    assert post["track_slug"] == "mkworld_crown_city"
    assert post["track_name"] == "Crown City"
    assert post["track_hint"]                 # crop still sent to learn
    # Matched locally from now on, no second question.
    assert matcher.identify(crop) == ("mkworld_crown_city", "Crown City")
    assert flow._guess_track(crop, image) is None


def test_known_track_never_asks_claude():
    crop = np.full((24, 120), 255, np.uint8)
    helper = FakeHelper(track=("mkworld_crown_city", "Crown City"))
    matcher = TrackMatcher({"mkworld_desert_hills": {
        "name": "Desert Hills", "masks": [crop]}})
    laps = FakeLapReader()
    flow, client = make_flow(helper, lap_reader=laps,
                             scanner=FakeScanner(crop, np.zeros((5, 5, 3))),
                             matcher=matcher)
    laps.events = [("race_start", 0, 0.0)]
    flow.on_frame(FRAME)
    flow._post(claude_read((1, 2, 3)), FRAME)
    assert helper.tracks == 0
    assert client.posts[0]["track_slug"] == "mkworld_desert_hills"


def main():
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {name}: {exc!r}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
