"""The watcher's staying-power: outbox, undo, reconnect, dashboard.

No Switch, no app, no network: a fake app client that can be told to
be unreachable, a fake capture device that can be unplugged, and the
dashboard rendered headless.

    python test_watcher.py
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

import watch
from capture_flow import CaptureFlow
from flask_client import CaptureClientError
from mapping import session_maps
from poster import RacePoster
from test_follow import FRAME, FakeDetector, heat
from vision.base import PlayerResult, RaceReadResult

NIGHT = heat(1, "NIGHT", ["Ann", "Ben"])
PLACES = {"1st": "Ann", "2nd": "Ben"}


class FakeApp:
    """The app's capture API. `down` makes it unreachable, `refuse`
    makes it answer 404; capture ids are remembered like the real one."""

    def __init__(self):
        self.down = False
        self.refuse = False
        self.races = {}        # race_id -> places
        self.by_capture = {}   # capture_id -> race_id
        self.calls = 0

    def post_capture(self, session_id, results, capture_id=None, **_):
        self.calls += 1
        if self.down:
            raise CaptureClientError("connection refused")
        if self.refuse:
            raise CaptureClientError("HTTP 404: Session not found",
                                     status=404)
        if capture_id in self.by_capture:
            return {"race_id": self.by_capture[capture_id],
                    "status": "proposed", "duplicate": True}
        race_id = len(self.races) + 1
        self.races[race_id] = results["places"]
        self.by_capture[capture_id] = race_id
        return {"race_id": race_id, "status": "proposed"}

    def undo_race(self, race_id):
        if self.down:
            raise CaptureClientError("connection refused")
        del self.races[race_id]


def read(order=(1, 2)):
    return RaceReadResult(is_results_screen=True, players=[
        PlayerResult(character="", position=i, player_number=n)
        for i, n in enumerate(order, 1)])


def make_flow(app, poster=None):
    number_map, character_map = session_maps(NIGHT)
    return CaptureFlow(None, app, NIGHT, FakeDetector(), character_map,
                       number_map=number_map, save_captures=False,
                       notify_sound=False, log=lambda *_: None,
                       poster=poster)


# ── outbox ────────────────────────────────────────────────────
def test_unreachable_app_keeps_the_race_and_sends_it_later():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "outbox.json"
        app = FakeApp()
        app.down = True
        poster = RacePoster(app, path=path, background=False)
        flow = make_flow(app, poster)
        flow._post(read(), FRAME)
        assert flow.last_race["state"] == "queued"
        assert poster.pending == 1 and path.exists()

        # The watcher restarts: the outbox file brings the race back.
        app.down = False
        again = RacePoster(app, path=path, background=False)
        assert again.pending == 1
        again.work_once()
        assert app.races == {1: PLACES}
        assert again.pending == 0 and not path.exists()


def test_retry_after_lost_reply_does_not_duplicate():
    app = FakeApp()
    poster = RacePoster(app, path=None, background=False)
    capture_id = poster.submit(1, {"places": PLACES})
    # The app got it but the reply was lost: same id sent again.
    poster.outbox.append({"capture_id": capture_id, "session_id": 1,
                          "results": {"places": PLACES}, "fields": {},
                          "tries": 1, "next_try": 0.0})
    poster.work_once()
    assert len(app.races) == 1
    kinds = [kind for kind, _, _ in poster.drain()]
    assert kinds == ["posted", "posted"]


def test_refused_race_is_dropped_not_retried_forever():
    app = FakeApp()
    app.refuse = True
    poster = RacePoster(app, path=None, background=False)
    flow = make_flow(app, poster)
    flow._post(read(), FRAME)
    assert flow.last_race["state"] == "rejected"
    assert poster.outbox == []
    poster.work_once(now=10_000)
    assert app.calls == 1


def test_background_poster_does_not_block():
    app = FakeApp()
    poster = RacePoster(app, path=None, background=True)
    flow = make_flow(app, poster)
    flow._post(read(), FRAME)
    assert flow.last_race["state"] == "sending"     # returned at once
    for _ in range(100):
        flow.on_frame(FRAME)
        if flow.last_race["state"] == "proposed":
            break
        asyncio.run(asyncio.sleep(0.02))
    assert flow.last_race["state"] == "proposed"
    assert flow.last_race["race_id"] == 1
    poster.stop()


# ── undo ──────────────────────────────────────────────────────
def test_undo_takes_the_race_back():
    app = FakeApp()
    flow = make_flow(app)
    flow._post(read(), FRAME)
    assert app.races == {1: PLACES}
    flow.undo_last()
    assert app.races == {}
    assert flow.last_race["state"] == "undone"
    flow.undo_last()                      # nothing left to undo
    assert flow.last_race["state"] == "undone"


def test_undo_of_a_queued_race_cancels_it():
    app = FakeApp()
    app.down = True
    flow = make_flow(app)
    flow._post(read(), FRAME)
    flow.undo_last()
    assert flow.last_race["state"] == "undone"
    app.down = False
    flow.poster.work_once(now=10_000)
    assert app.races == {}               # never sent


def test_undo_failure_restores_the_state():
    app = FakeApp()
    flow = make_flow(app)
    flow._post(read(), FRAME)
    app.down = True
    flow.undo_last()
    assert flow.last_race["state"] == "proposed"
    assert app.races == {1: PLACES}


def test_undo_frees_the_same_order_to_post_again():
    app = FakeApp()
    flow = make_flow(app)
    flow._post(read(), FRAME)
    flow.undo_last()
    flow._panel_hold = False
    flow._post(read(), FRAME)            # same order, within seconds
    assert list(app.races.values()) == [PLACES]


# ── suggested DQ ──────────────────────────────────────────────
def test_no_finish_suggests_a_dq_and_forces_review():
    from vision.lap_reader import LapSession
    app = FakeApp()
    sent = []
    app.post_capture_orig = app.post_capture

    def capture(session_id, results, **kw):
        sent.append((results, kw))
        return app.post_capture_orig(session_id, results, **kw)
    app.post_capture = capture
    flow = make_flow(app)
    flow.lap_session = LapSession()
    for event in [("race_start", 0, 0.0), ("lap", 1, 30.0), ("lap", 2, 31.0),
                  ("lap", 1, 60.0), ("finish", 1, 90.0), ("race_end", 0, 95.0)]:
        flow.lap_session.feed(*event)
    flow._post(read(), FRAME)
    results, kw = sent[0]
    assert results["dqs"] == ["Ben"]
    assert kw["needs_review"] is True
    assert "Ben" in kw["review_note"]


def test_nobody_finished_suggests_nothing():
    from vision.lap_reader import LapSession
    session = LapSession()
    for event in [("race_start", 0, 0.0), ("lap", 1, 30.0), ("lap", 2, 31.0),
                  ("race_end", 0, 95.0)]:
        session.feed(*event)
    assert session.no_finish() == []


# ── reconnect ─────────────────────────────────────────────────
class FakeCap:
    """Delivers `frames` good frames, then nothing until reopened."""

    def __init__(self, frames):
        self.frames = frames

    def read(self):
        if self.frames > 0:
            self.frames -= 1
            return True, FRAME
        return False, None

    def release(self):
        pass


class FakeLink:
    def __init__(self, ui, outages):
        self.cap = FakeCap(5)
        self.ui = ui
        self.outages = outages     # failed reopen attempts before success
        self.reopens = 0
        self.recovered = False

    def read(self):
        if self.recovered and self.cap.frames == 0:
            self.ui.stop.set()     # recovered and played on: done
        return self.cap.read()

    def reopen(self):
        self.reopens += 1
        if self.reopens <= self.outages:
            return False
        self.cap = FakeCap(5)
        self.recovered = True
        return True


def test_switch_outboxes_survive_independent_restarts():
    from follow import SwitchFollower
    from poster import outbox_path

    app = FakeApp()
    app.down = True
    tournament = {"id": 7}
    with tempfile.TemporaryDirectory() as tmp, patch(
            "poster.OUTBOX_PATH", Path(tmp) / "outbox.json"):
        paths = []
        for n in (1, 2):
            follow = {"tournament": tournament, "switch": n}
            path = outbox_path(None, follow)
            paths.append(path)
            flow = make_flow(app, RacePoster(app, path, background=False))
            flow.session = dict(NIGHT, id=10 + n)
            flow.follower = SwitchFollower(app, tournament, n, target=flow.session)
            flow._post(read(), FRAME)
            assert flow.poster.pending == 1
            assert outbox_path(flow.session, follow) == path
        assert paths[0] != paths[1]
        app.down = False
        for n in (2, 1):
            again = RacePoster(app, paths[n - 1], background=False)
            entry, = again.outbox
            assert entry["session_id"] == 10 + n
            assert entry["fields"]["switch"] == n
            assert entry["fields"]["tournament_id"] == 7
            again.work_once()
            assert not again.path.exists()
        assert len(app.races) == 2


def test_stale_heat_is_saved_for_review():
    app = FakeApp()
    with tempfile.TemporaryDirectory() as tmp, patch.object(
            app, "post_capture", side_effect=CaptureClientError("moved", status=409)):
        path = Path(tmp) / "outbox-t1-switch1.json"
        poster = RacePoster(app, path, background=False)
        key = poster.submit(42, {"places": PLACES}, tournament_id=1, switch=1)
        assert not poster.outbox and not path.exists()
        conflict, = Path(tmp).glob("*-conflict-*.json")
        saved = json.loads(conflict.read_text())
        assert saved["results"]["places"] == PLACES and saved["capture_id"] == key
        assert conflict.name in poster.drain()[0][2]


def test_identical_devices_never_fall_back_to_the_other_feed():
    devices = ["Webcam", "ShadowCast", "ShadowCast"]
    args = watch.build_parser().parse_args([])
    try:
        watch.resolve_device(args, devices)
    except watch.WatcherError as exc:
        assert "--device" in str(exc)
    else:
        raise AssertionError("automatically selected one of two identical devices")
    args.device = 1
    assert watch.resolve_device(args, devices) == (1, "ShadowCast")
    link = watch.DeviceLink(FakeCap(0), 1, devices[1], 0, 1920, 1080, 30,
                           devices=devices)
    with patch.object(watch, "list_devices", side_effect=[devices[:2], devices]), \
            patch.object(watch, "open_capture", return_value=FakeCap(5)) as opened:
        assert not link.reopen()  # the surviving stick may now be at index 1
        opened.assert_not_called()
        assert link.reopen()
        opened.assert_called_once_with(1, 0, 1920, 1080, 30)


def test_lost_device_reconnects_instead_of_quitting():
    ui = watch.UILink()
    ui.show_preview = False
    link = FakeLink(ui, outages=2)
    saved = watch.RECONNECT_EVERY
    watch.RECONNECT_EVERY = 0.01
    try:
        watch.run_preview(link, "fake", False, ui=ui)
    finally:
        watch.RECONNECT_EVERY = saved
    assert link.reopens == 3
    said = [msg for _, msg in ui.events]
    assert any("reconnecting" in m for m in said)
    assert any("Capture device back" in m for m in said)


# ── dashboard ─────────────────────────────────────────────────
def test_dashboard_shows_the_last_race_and_undoes_it():
    from textual.app import App
    from tui import DashboardScreen

    app_api = FakeApp()
    flow = make_flow(app_api)
    flow.detector.stable_fraction = 0.55
    flow.detector.stable_seconds = 1.0
    flow._post(read((2, 1)), FRAME)
    ui = watch.UILink()

    class Host(App):
        def on_mount(self):
            self.flow, self.ui = flow, ui
            self.device_name = "fake"
            self.config_path = Path("unused.json")
            self.push_screen(DashboardScreen())

    async def drive():
        host = Host()
        async with host.run_test() as pilot:
            await pilot.pause()
            panel = str(host.screen.query_one("#lastrace").render())
            assert "waiting for review" in panel, panel
            assert "1st Ben" in panel and "2nd Ann" in panel, panel
            await pilot.press("u")
            assert ui.request_undo is True

    asyncio.run(drive())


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


def test_auto_picks_any_capture_card_over_a_webcam():
    args = watch.build_parser().parse_args([])
    cases = [
        (["FaceTime HD Camera", "Elgato HD60 X"], 1),
        (["Integrated Webcam", "Cam Link 4K"], 1),
        (["AVerMedia Live Gamer MINI", "Logitech BRIO"], 0),
        (["HD Pro Webcam C920", "USB Video"], 1),
        # A no-name stick: the only device that is not a known webcam.
        (["FaceTime HD Camera", "USB2.0 PC CAMERA"], 1),
        (["OBS Virtual Camera", "Genki ShadowCast"], 1),
        # A Linux laptop: metadata nodes leave gaps in the numbering.
        (["ACER QHD User Facing: ACER QHD", None,
          "Guermok USB3 Video: Guermok USB"], 2),
    ]
    for devices, want in cases:
        assert watch.resolve_device(args, devices) == (want, devices[want]), devices


def test_two_capture_cards_need_a_device_index():
    args = watch.build_parser().parse_args([])
    try:
        watch.resolve_device(args, ["Elgato HD60 X", "USB Video"])
    except watch.WatcherError as exc:
        assert "--device" in str(exc)
    else:
        raise AssertionError("picked one of two capture cards on its own")


def test_only_webcams_falls_back_to_the_first():
    args = watch.build_parser().parse_args([])
    devices = ["FaceTime HD Camera", "OBS Virtual Camera"]
    assert watch.resolve_device(args, devices) == (0, devices[0])
    # A lone laptop camera is a webcam, not a no-name capture stick.
    assert watch._is_webcam("ACER QHD User Facing: ACER QHD")


def test_timing_on_reports_expected_laps_even_when_clock_missed_the_race():
    from test_follow import FakeLapReader, make_flow as flow_with_reader

    for enabled in (True, False):
        app = FakeApp()
        laps = FakeLapReader()
        laps.final_lap = 5
        flow, _ = flow_with_reader(NIGHT, app, laps if enabled else None)
        with patch.object(app, 'post_capture', wraps=app.post_capture) as post:
            flow._post(read(), FRAME)
            results = post.call_args.args[1]
            assert results.get('expected_laps') == (5 if enabled else None)


def test_partial_finish_without_results_panel_still_goes_to_review():
    from test_follow import FakeLapReader, make_flow as flow_with_reader
    app = FakeApp()
    laps = FakeLapReader()
    laps.final_lap = 3
    flow, _ = flow_with_reader(NIGHT, app, laps)
    with patch.object(app, 'post_capture', wraps=app.post_capture) as post:
        flow._post_from_laps(FRAME)
        assert not post.called
        for event in [('race_start', 0, 0), ('lap', 1, 20), ('lap', 2, 25),
                      ('lap', 1, 40), ('finish', 1, 60), ('race_end', 0, 70)]:
            flow.lap_session.feed(*event)
        flow._post_from_laps(FRAME)
        post.assert_called_once()
        assert post.call_args.args[1]['places'] == {}  # no invented ranking
        assert post.call_args.kwargs['needs_review']
        assert post.call_args.kwargs['total_times'] == {'Ann': 60}
        assert post.call_args.kwargs['lap_times']['Ben'] == [25]


if __name__ == "__main__":
    sys.exit(main())
