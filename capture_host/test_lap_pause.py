"""Pausing mid-race: the lap clock stops, nothing resets.

Frames are drawn from the reader's own templates (lap chips with a
digit, the FINISH! banner) on a blank 1080p screen, so this runs with no
footage.

    python test_lap_pause.py
"""

import sys

import cv2
import numpy as np

from vision import lap_reader as lr
from vision.lap_reader import LapReader, LapSession

W, H = 1920, 1080
# Flag top-left per player: bottom-outer corner of quadrants 1 and 2.
CHIPS = {1: (100, 460), 2: (1700, 460)}
FPS = 30


def frame(laps=None, finish=()):
    """laps {player: digit} draws chips; None draws no chips (paused
    or race over). finish: players whose quadrant shows FINISH!."""
    reader = _templates
    img = np.zeros((H, W), np.uint8)
    for player, digit in (laps or {}).items():
        x, y = CHIPS[player]
        img[y:y + 24, x:x + 24] = reader.flag
        dx, dy = lr._DIGIT_OFFSET
        mask = reader.digits[digit]
        img[y + dy:y + dy + mask.shape[0],
            x + dx:x + dx + mask.shape[1]] = mask.astype(np.uint8) * 255
    for player in finish:
        banner = cv2.resize(reader.finish, None, fx=2, fy=2,
                            interpolation=cv2.INTER_NEAREST)
        col = (player - 1) % 2
        x0 = col * W // 2 + 200
        img[150:150 + banner.shape[0], x0:x0 + banner.shape[1]] = banner
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


_templates = LapReader()


class Clock:
    def __init__(self):
        self.t = 0.0


def play(reader, session, clock, img, seconds, log):
    for _ in range(int(seconds * FPS)):
        for event in reader.update(img, clock.t):
            log.append(event[0])
            session.feed(*event)
        clock.t += 1 / FPS


def race(pause_at_lap=None, pause_seconds=0.0):
    reader, session, clock, log = LapReader(), LapSession(), Clock(), []
    play(reader, session, clock, frame(), 1, log)
    for lap in (1, 2, 3):
        laps = {1: lap, 2: lap}
        play(reader, session, clock, frame(laps), 15, log)
        if lap == pause_at_lap:
            play(reader, session, clock, frame(), pause_seconds, log)
            play(reader, session, clock, frame(laps), 15, log)
        else:
            play(reader, session, clock, frame(laps), 15, log)
    play(reader, session, clock, frame({1: 3, 2: 3}, finish=(1, 2)), 1, log)
    play(reader, session, clock, frame(), 2, log)
    return reader, session, log


def test_plain_race_laps_are_even():
    reader, session, log = race()
    laps = session.lap_times()
    assert set(laps) == {1, 2}, laps
    for player, times in laps.items():
        assert len(times) == 3, times
        # Laps 2 and 3 are 30 s of screen time each.
        assert all(abs(t - 30) < 1 for t in times[1:]), times
    assert log.count("race_end") == 1 and "paused" not in log


def test_pause_is_left_out_of_the_lap():
    _, plain, _ = race()
    reader, session, log = race(pause_at_lap=1, pause_seconds=45)
    assert log.count("race_start") == 1, log     # no restart on resume
    assert "paused" in log and "resumed" in log
    assert log.count("race_end") == 1
    for player in (1, 2):
        a, b = plain.lap_times()[player], session.lap_times()[player]
        # Same laps as the race with no pause: the 45 s are gone.
        assert all(abs(x - y) < 0.5 for x, y in zip(a, b)), (a, b)
        assert abs(plain.total_times()[player]
                   - session.total_times()[player]) < 0.5


def test_pause_in_the_last_lap():
    _, plain, _ = race()
    _, session, log = race(pause_at_lap=3, pause_seconds=20)
    assert log.count("race_start") == 1
    for player in (1, 2):
        a, b = plain.lap_times()[player], session.lap_times()[player]
        assert abs(a[2] - b[2]) < 0.5, (a, b)


def test_new_race_after_missed_finish_is_not_a_resume():
    """No finish banner seen, chips vanish (looks like a pause), then a
    new race starts at lap 1: the old race ends, the new one starts."""
    reader, session, clock, log = LapReader(), LapSession(), Clock(), []
    play(reader, session, clock, frame(), 1, log)
    for lap in (1, 2, 3):
        play(reader, session, clock, frame({1: lap, 2: lap}), 10, log)
    play(reader, session, clock, frame(), 5, log)
    assert reader.paused
    play(reader, session, clock, frame({1: 1, 2: 1}), 5, log)
    assert log[:2] == ["race_start", "lap"] or "race_start" in log
    assert log.count("race_end") == 1 and log.count("race_start") == 2, log


def test_results_post_ends_a_paused_race():
    reader, session, clock, log = LapReader(), LapSession(), Clock(), []
    play(reader, session, clock, frame(), 1, log)
    play(reader, session, clock, frame({1: 3, 2: 3}), 5, log)
    play(reader, session, clock, frame(), 2, log)
    assert reader.paused and reader.chips_fading
    assert [e[0] for e in reader.end_race(clock.t)] == ["race_end"]
    assert not reader.in_race and not reader.paused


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
