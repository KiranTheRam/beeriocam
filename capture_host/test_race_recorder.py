"""Automatic race recording: when clips start and stop, that they keep
real time, and what they are called.

No Switch, no card, no app. Clips are really encoded, so without ffmpeg
those tests are skipped.

    python test_race_recorder.py
"""

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import race_recorder as rr

FPS = 30
FRAME = np.full((180, 320, 3), 90, np.uint8)


class Night:
    """A flow whose state the test sets by hand, on a made-up clock."""

    def __init__(self, folder):
        self.said = []
        self.t = time.monotonic()
        self.reader = SimpleNamespace(in_race=False, counting_down=False)
        self.flow = SimpleNamespace(
            lap_reader=self.reader, record_races=True, last_race=None,
            lap_session=SimpleNamespace(start=None),
            session={"name": "Heat 1"}, number_map={1: "Ann", 2: "Ben"})
        self.rec = rr.RaceRecorder(self.said.append, folder=folder)

    def play(self, seconds):
        for _ in range(round(seconds * FPS)):
            self.t += 1 / FPS
            self.rec.update(FRAME, self.t, self.flow)
            clip = self.rec._clip
            while clip and not clip.failed and clip._frames.qsize() > 40:
                time.sleep(0.001)

    def countdown(self):
        self.reader.in_race = self.reader.counting_down = True
        self.play(2)

    def go(self):
        self.reader.counting_down = False
        self.flow.lap_session.start = self.t

    def post(self, race_id, track="Acorn Heights"):
        self.flow.last_race = {"race_id": race_id, "track": track,
                               "places": {"1st": "Ann"}}

    def files(self):
        self.rec.close()
        for clip in self.rec.clips:
            clip.thread.join(30)
        return sorted(p.name for p in self.rec.folder.glob("*"))


def seconds_of(path, stream="v:0"):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "stream=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True).stdout.strip().strip(",")
    return float(out) if out else None


def with_folder(test):
    def run():
        if shutil.which("ffmpeg") is None:
            print(f"skip  {test.__name__}: no ffmpeg")
            return
        with tempfile.TemporaryDirectory() as folder:
            test(Path(folder))
    run.__name__ = test.__name__
    return run


@with_folder
def test_a_race_becomes_one_named_clip(folder):
    night = Night(folder)
    night.play(1)
    assert not night.rec.recording
    night.countdown()
    night.go()
    night.play(5)
    night.reader.in_race = False
    night.play(1)
    night.post(71)
    night.play(rr.TAIL_SECONDS + 1)
    assert not night.rec.recording
    names = night.files()
    assert len(names) == 2, names
    assert all(n.startswith("race-71_acorn-heights_") for n in names), names
    seconds = seconds_of(folder / names[1])
    assert abs(seconds - (2 + 5 + 1 + rr.TAIL_SECONDS)) < 0.1, seconds
    info = json.loads((folder / names[0]).read_text())
    assert abs(info["go_at_seconds"] - 2) < 0.1, info
    assert info["players"] == {"P1": "Ann", "P2": "Ben"}


@with_folder
def test_chips_without_a_race_leave_nothing(folder):
    night = Night(folder)
    night.countdown()
    assert night.rec.recording
    night.reader.in_race = night.reader.counting_down = False
    night.play(0.2)
    assert night.files() == []


@with_folder
def test_unposted_race_is_kept_and_stops_by_itself(folder):
    night = Night(folder)
    night.countdown()
    night.go()
    night.play(2)
    night.reader.in_race = False
    night.play(rr.NO_RESULT_SECONDS + 1)
    assert not night.rec.recording
    assert any(n.startswith("race-unposted_") and n.endswith(".mp4")
               for n in night.files())


@with_folder
def test_result_while_chips_linger_does_not_start_a_second_clip(folder):
    night = Night(folder)
    night.countdown()
    night.go()
    night.play(2)
    night.post(5)
    night.play(rr.TAIL_SECONDS + 3)     # in_race all along
    assert not night.rec.recording
    assert len(night.files()) == 2


@with_folder
def test_next_race_gets_its_own_clip(folder):
    night = Night(folder)
    night.countdown()
    night.go()
    night.play(2)
    night.reader.in_race = False
    night.play(1)
    night.countdown()
    night.go()
    night.play(1)
    assert night.rec.recording
    assert len([n for n in night.files() if n.endswith(".mp4")]) == 2


@with_folder
def test_switched_off_records_nothing(folder):
    night = Night(folder)
    night.flow.record_races = False
    night.countdown()
    night.go()
    night.play(1)
    assert not night.rec.recording and night.files() == []


@with_folder
def test_clip_keeps_real_time_with_frames_missing_or_uneven(folder):
    encoder = rr.find_encoder()[0]
    rng = np.random.default_rng(1)
    clip = rr.Clip(folder, FRAME.shape, 100.0, FPS, lambda: encoder, None,
                   lambda *_: None)
    sent = 0
    for i in range(10 * FPS):
        if 60 <= i < 75 or i % 50 == 7:     # a half-second gap, stray losses
            continue
        while clip._frames.qsize() > 40:
            time.sleep(0.001)
        clip.offer(FRAME, 100.0 + i / FPS + rng.uniform(-0.01, 0.01))
        sent += 1
    clip.finish(dict)
    clip.thread.join(30)
    assert sent < 10 * FPS - 15
    assert abs(seconds_of(clip.path) - 10) < 0.07, seconds_of(clip.path)


@with_folder
def test_sound_is_joined_and_as_long_as_the_picture(folder):
    tone = (["ffmpeg", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
             "sine=r=48000:d=10", "-ac", "2", "-f", "s16le", "-"], 2, 48000)
    start = time.monotonic()
    encoder = rr.find_encoder()[0]
    clip = rr.Clip(folder, FRAME.shape, start, FPS, lambda: encoder, tone,
                   lambda *_: None)
    for i in range(3 * FPS):
        clip.offer(FRAME, start + i / FPS)
        time.sleep(1 / FPS)
    clip.finish(dict)
    clip.thread.join(30)
    picture, sound = seconds_of(clip.path), seconds_of(clip.path, "a:0")
    assert sound and abs(picture - sound) < 0.06, (picture, sound)


@with_folder
def test_quitting_mid_race_still_saves_the_clip(folder):
    """As under the dashboard: the loop is on a daemon thread and the
    program simply ends."""
    script = f"""
import threading, time
from pathlib import Path
import test_race_recorder as t
def loop():
    night = t.Night(Path({str(folder)!r}))
    night.countdown(); night.go(); night.play(3); ready.set(); time.sleep(60)
ready = threading.Event()
threading.Thread(target=loop, daemon=True).start()
assert ready.wait(30)
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=60,
                   cwd=Path(__file__).resolve().parent)
    clips = list(folder.glob("race-unposted_*.mp4"))
    assert len(clips) == 1, sorted(p.name for p in folder.glob("*"))
    assert abs(seconds_of(clips[0]) - 5) < 0.1, seconds_of(clips[0])


@with_folder
def test_recording_trouble_never_reaches_the_capture_loop(folder):
    night = Night(folder)
    with patch.object(rr.shutil, "disk_usage", side_effect=OSError("gone")):
        night.countdown()
    night.go()
    night.play(1)
    assert not night.rec.recording
    assert sum("recording: off" in line for line in night.said) == 1


def test_align_pcm():
    second = bytes(range(1, 5)) * 10        # 10 stereo samples at 10 Hz
    late = rr.align_pcm(second, 0.5, 2, 2, 10)
    assert late == bytes(20) + second + bytes(20)
    early = rr.align_pcm(second, -0.5, 1, 2, 10)
    assert early == second[20:] + bytes(20)
    assert len(rr.align_pcm(second * 9, 0, 2, 2, 10)) == 80


def test_card_audio_is_matched_by_usb_device():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, usb in (("video0", "3-3/3-3:1.0"), ("video2", "3-6/3-6:1.0")):
            (root / "dev" / usb).mkdir(parents=True)
            (root / "sys/class/video4linux" / name).mkdir(parents=True)
            (root / "sys/class/video4linux" / name / "device").symlink_to(
                root / "dev" / usb)
        (root / "dev/3-3/3-3:1.2").mkdir()
        (root / "dev/pci").mkdir()
        for name, dev in (("card0", "pci"), ("card1", "3-3/3-3:1.2")):
            (root / "sys/class/sound" / name).mkdir(parents=True)
            (root / "sys/class/sound" / name / "device").symlink_to(
                root / "dev" / dev)
        (root / "proc/asound/card1").mkdir(parents=True)
        (root / "proc/asound/card1/stream0").write_text(
            "Capture:\n    Format: S16_LE\n    Channels: 1\n"
            "    Rates: 96000\n")
        with patch.object(rr.sys, "platform", "linux"), \
                patch.object(rr.shutil, "which", return_value="/bin/arecord"):
            found = rr._linux_audio(0, root / "sys", root / "proc")
            try:    # the webcam: never fall back to a microphone
                other = rr._linux_audio(2, root / "sys", root / "proc")
            except rr.NoSound:
                other = None
    assert "plughw:1,0" in found[0] and found[1:3] == (2, 48000), found
    assert other is None


def test_sound_device_is_matched_by_name_and_never_guessed():
    mics = ["Microphone (Realtek(R) Audio)", "MacBook Pro Microphone"]
    for video, sound in [
            ("ShadowCast", "Digital Audio Interface (ShadowCast)"),
            ("Genki ShadowCast", "ShadowCast"),
            ("Cam Link 4K", "Digital Audio Interface (Cam Link 4K)"),
            ("USB Video", "Digital Audio Interface (USB Digital Audio)"),
            ("USB3 Video", "Microphone (USB3 Digital Audio)")]:
        assert rr.match_audio(video, mics + [sound]) == sound, video
    assert rr.match_audio("ShadowCast", mics) is None
    assert rr.match_audio("USB Video", mics) is None
    twins = ["Audio (ShadowCast)", "Audio 2 (ShadowCast)"]
    assert rr.match_audio("ShadowCast", twins) is None
    assert rr.match_audio("ShadowCast", twins, "audio 2") == twins[1]


def test_device_listings_are_read():
    new = """[dshow @ 0001] "ShadowCast" (video)
[dshow @ 0001]   Alternative name "@device_pnp_x"
[dshow @ 0001] "Microphone (Realtek(R) Audio)" (audio)
[dshow @ 0001]   Alternative name "@device_cm_y"
[dshow @ 0001] "Digital Audio Interface (ShadowCast)" (audio)"""
    old = """[dshow @ 01] DirectShow video devices
[dshow @ 01]  "ShadowCast"
[dshow @ 01] DirectShow audio devices
[dshow @ 01]  "Digital Audio Interface (ShadowCast)"
[dshow @ 01]     Alternative name "@device_cm_y\""""
    mac = """[AVFoundation indev @ 0x1] AVFoundation video devices:
[AVFoundation indev @ 0x1] [0] ShadowCast
[AVFoundation indev @ 0x1] AVFoundation audio devices:
[AVFoundation indev @ 0x1] [0] MacBook Pro Microphone
[AVFoundation indev @ 0x1] [1] ShadowCast
: Input/output error"""
    card = "Digital Audio Interface (ShadowCast)"
    assert rr._parse_dshow(new) == ["Microphone (Realtek(R) Audio)", card]
    assert rr._parse_dshow(old) == [card]
    assert rr._parse_avfoundation(mac) == ["MacBook Pro Microphone",
                                           "ShadowCast"]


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
