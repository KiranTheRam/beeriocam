"""Ties the stability detector, the results reader, and the Flask client
into one 'look at this frame' operation for the watcher.

With a cheap local reader, a capture is not a single frame: when the
detector fires, every frame for the next fraction of a second is read
and the majority result wins. A half-drawn panel caught mid-animation
loses the vote to the settled frames that follow it.
"""

import base64
import sys
import time
from collections import Counter
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime
from pathlib import Path

import cv2

from mapping import map_results
from poster import RacePoster
from vision import VisionError
from vision.base import prepare_jpeg

SCREENSHOT_DIR = Path(__file__).resolve().parent / "screenshots"

# How long to keep reading frames after the detector fires, and how many
# identical reads the winning result needs. The window is generous
# because the screen often settles while the result bars are still
# sliding in; a hit ends the window early, so the length only costs
# time on screens with no panel at all. The agreement minimum is a hard
# floor: a burst that catches only one or two matching frames is a
# gameplay fluke, never a panel (a real panel's readable phase spans at
# least five frames on measured footage).
BURST_SECONDS = 2.5
MIN_AGREEING_READS = 3

# Between races, a cheap panel check every couple of frames starts a
# burst the moment score bars appear, the stability detector alone
# misses panels drawn over a moving victory drive. Off during a race.
GLIMPSE_EVERY = 2
# After a burst that found nothing readable, hold the glimpse trigger
# off briefly so a lingering look-alike (standings screens, scenery)
# does not chain bursts back to back.
GLIMPSE_COOLDOWN = 2.0

# If a race ended with complete lap data and nothing was posted (a prix
# finale shows only cumulative standings, which order by total points,
# not by this race's finish), post the finish order the lap reader
# timed instead. Always flagged for review.
LAPS_FALLBACK_SECONDS = 12.0

# After a post, no new burst may start until the panel has been off
# screen for this many consecutive checks, an intermission that stays
# readable would otherwise post the same race once per burst. And an
# identical finishing order never posts twice inside the window below;
# real races are minutes apart.
PANEL_CLEAR_CHECKS = 8
DUPLICATE_WINDOW_SECONDS = 30.0
# The hold above can let go while the results are still up (the bars
# re-sort into the standings, the panel blinks out for a beat) and a
# standings order is not the race order, so the duplicate check misses
# it. So after a post nothing fires again until the lap reader sees the
# next race start, or this long has passed (a race takes longer).
POST_LOCKOUT_SECONDS = 90.0

# The Claude helper (optional) is asked to read a panel the colour
# reader saw but could not agree on. At most once per this many
# seconds, so look-alike scenery cannot run up a bill, and never in the
# middle of a race. A race read this way always waits for review.
CLAUDE_COOLDOWN_SECONDS = 20.0
# How long posting a race may wait on Claude for the track name. The
# question is asked at race start, so the answer is normally long in.
TRACK_WAIT_SECONDS = 15.0


def _ordinal(n):
    """Place label for a results dict key; capped at 4 human players."""
    return str(n) + {1: "st", 2: "nd", 3: "rd"}.get(n, "th")


def _beep():
    """A short notification sound so a successful capture is audible
    from the couch. Best-effort; silence is never an error."""
    try:
        if sys.platform == "win32":
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        elif sys.platform == "darwin":
            import subprocess
            subprocess.Popen(
                ["afplay", "/System/Library/Sounds/Glass.aiff"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            _beep_linux()
    except Exception:
        pass


def _beep_linux():
    """Play a desktop sound if the box has one; fall back to the
    terminal bell. Under the dashboard the bell is swallowed by the
    TUI, so a real player is worth trying first."""
    import shutil
    import subprocess
    candidates = [
        ["canberra-gtk-play", "-i", "complete"],
        ["paplay", "/usr/share/sounds/freedesktop/stereo/complete.oga"],
        ["aplay", "-q", "/usr/share/sounds/alsa/Front_Center.wav"],
    ]
    for cmd in candidates:
        if not shutil.which(cmd[0]):
            continue
        target = cmd[-1]
        if target.startswith("/") and not Path(target).exists():
            continue
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return
    print("\a", end="", flush=True)


class CaptureFlow:
    """Decides when to read the screen and posts the result to Flask."""

    def __init__(self, reader, client, session, detector, character_map,
                 number_map=None, save_captures=True, autodetect=True,
                 notify_sound=True, log=print, lap_reader=None,
                 track_scanner=None, track_matcher=None, helper=None,
                 poster=None, record_races=True, record_audio_device=""):
        self.reader = reader
        self.client = client
        self.session = session            # dict: id, name, players;
                                          # None = following, no heat
        self.follower = None              # optional SwitchFollower
        self.detector = detector
        self.character_map = character_map  # {character_lower: person}
        self.number_map = number_map or {}  # {player_number: person}
        self.save_captures = save_captures
        self.autodetect = autodetect
        self.notify_sound = notify_sound
        self.record_races = record_races  # both read by race_recorder.py
        self.record_audio_device = record_audio_device
        self.log = log                    # message sink (terminal or TUI)
        self.status = "watching"          # shown on the preview overlay
        self.last_posted = None           # {"places", "race_id", "at"}
        # Sends races off the frame loop and keeps unsent ones in an
        # outbox. The default posts inline with no outbox file, which
        # is what the tests and one-off tools want.
        self.poster = poster or RacePoster(client, path=None,
                                           background=False)
        # The most recent race, for the dashboard and the undo key:
        # {capture_id, race_id, places, track, via, state, detail, at}
        self.last_race = None
        self._cancelled = set()           # capture ids undone mid-send
        self._burst = None                # in-progress multi-frame read
        self.lap_reader = lap_reader      # optional LapReader
        self.lap_session = None
        if lap_reader is not None:
            from vision.lap_reader import LapSession
            self.lap_session = LapSession()
        self.track_scanner = track_scanner   # optional TrackScanner
        self.track_matcher = track_matcher   # optional TrackMatcher
        self._race_track_crop = None      # tooltip frozen at race start
        self._race_track_image = None     # the same tooltip, in colour
        self.item_reviewer = None
        self.item_clip = None
        self._item_jobs = {}  # capture_id -> recording until the app acknowledges
        self.helper = helper              # optional ClaudeHelper
        self._track_guess = None          # Future: Claude's track name
        self._claude_read = None          # {"future", "frame"} pending
        self._claude_block_until = 0.0
        self._quiet_rejects = 0           # settled screens with no panel
        self._glimpse_tick = 0
        self._glimpse_block_until = 0.0
        self._fallback_deadline = None    # post-from-laps timer
        self._panel_hold = False          # posted; panel still on screen
        self._panel_clear_streak = 0
        self._posted_at = None            # clock of the last post
        self._race_since_post = True      # a race_start came after it
        self._now = None                  # clock of the latest frame

    # ── following a Switch ────────────────────────────────────
    @property
    def session_name(self):
        """What this flow is capturing, for window titles and panels."""
        if self.session is not None:
            return self.session["name"]
        return self._idle_status()

    def _idle_status(self):
        if self.follower is not None:
            return self.follower.idle_status()
        return "no session"

    def can_retarget(self):
        """True between races: nothing is being timed, read, or waiting
        to post, so the roster can change without a race landing in the
        wrong heat. An idle flow has nothing to protect."""
        if self.session is None:
            return True
        if self._burst is not None or self._claude_read is not None:
            return False
        if self.lap_reader is not None and self.lap_reader.in_race:
            return False
        return self._fallback_deadline is None

    def retarget(self, session, number_map, character_map, reader=None):
        """Point the flow at another session and roster, or at nothing
        (session None). Detector state and the post-panel hold carry
        over on purpose: a results panel still on screen from the heat
        that just ended must not post again under the new names."""
        if self.session is not None and (
                session is None or self.session["id"] != session["id"]):
            # A failed lap fallback can leave partial splits and a frozen
            # tooltip behind. They belong to the departing roster.
            if self.lap_session is not None:
                self.lap_session.clear()
            self._race_track_crop = self._race_track_image = self._track_guess = None
            if self.track_scanner is not None:
                self.track_scanner.reset()
            self.last_posted = None
        self.session = session
        self.number_map = number_map or {}
        self.character_map = character_map or {}
        if reader is not None:
            self.reader = reader
        self.status = "watching" if session is not None else self._idle_status()

    def on_frame(self, frame, t=None):
        """Call every frame. Fires a capture when the screen stabilises
        or when score bars appear; tracks lap times in the background.
        `t` defaults to wall clock (injectable for replay tests)."""
        now = time.monotonic() if t is None else t
        self._now = now
        self._drain_posted()
        if self.lap_reader is not None:
            for kind, player, ts in self.lap_reader.update(frame, now):
                if kind == "race_start":
                    self._race_since_post = True
                if kind == "race_start" and self.track_scanner is not None:
                    # The tooltip the players settled on belongs to the
                    # race that is starting right now. A start with no
                    # new tooltip seen (a spurious start between races)
                    # keeps the pending race's crop instead of wiping it.
                    crop = self.track_scanner.best()
                    if crop is not None:
                        image = self.track_scanner.best_image()
                        self._race_track_crop = crop
                        self._race_track_image = image
                        # Ask Claude now if the name is new: the answer
                        # has the whole race to arrive.
                        self._track_guess = self._guess_track(crop, image)
                    self.track_scanner.reset()
                if kind == "race_end":
                    # If nothing posts this race, its lap data will.
                    self._fallback_deadline = now + LAPS_FALLBACK_SECONDS
                line = self.lap_session.feed(kind, player, ts)
                if line:
                    self.log(f"  laps: {line}")
        if self.follower is not None:
            # After the lap reader has had this frame, so a race that
            # ended on it already holds the flow on its own heat.
            self.follower.sync(self)
        if (self.track_scanner is not None
                and not (self.lap_reader is not None
                         and self.lap_reader.in_race)):
            self.track_scanner.update(frame)
        if self.session is None:
            # Following a Switch that has no heat right now. Lap and
            # track tracking above keep running, so a race already
            # under way when a heat arrives is timed from its start,
            # but nothing is read and nothing posts.
            # The previous panel can disappear while this Switch is
            # idle. Otherwise the first panel after a break stays muted.
            if self._panel_hold:
                self._maybe_release_hold(frame)
            if self._fallback_deadline is not None:
                self.lap_session.clear()
                self._race_track_crop = self._race_track_image = self._track_guess = None
                self._fallback_deadline = None
            self.status = self._idle_status()
            return
        if self._claude_read is not None:
            self._poll_claude_read()
            return
        if self._burst is not None:
            self._burst_collect(frame)
            return
        if (self._fallback_deadline is not None
                and now >= self._fallback_deadline):
            self._fallback_deadline = None
            self._post_from_laps(frame)
            return
        if self.autodetect:
            fired = self.detector.update(frame)
            if self._panel_hold:
                # The panel that just posted is (or may still be) on
                # screen; nothing fires until it has visibly left.
                self._maybe_release_hold(frame)
                return
            if self._post_locked(now):
                return
            if not fired:
                fired = self._glimpse(frame, now)
            if fired:
                if getattr(self.reader, "cheap", False):
                    self._burst_start(frame)
                else:
                    self.capture(frame)

    def _post_locked(self, now):
        """True while the race just posted may still be on screen: no
        new race has started since and the lockout has not run out."""
        if self._race_since_post or self._posted_at is None:
            return False
        return now - self._posted_at < POST_LOCKOUT_SECONDS

    def _maybe_release_hold(self, frame):
        """Release the post-panel hold once the panel has stayed off
        screen for a stretch of consecutive checks."""
        self._glimpse_tick += 1
        if self._glimpse_tick % GLIMPSE_EVERY:
            return
        sees = getattr(self.reader, "sees_panel", None)
        if sees is not None and sees(frame):
            self._panel_clear_streak = 0
            return
        self._panel_clear_streak += 1
        if self._panel_clear_streak >= PANEL_CLEAR_CHECKS:
            self._panel_hold = False
            self._panel_clear_streak = 0

    def _glimpse(self, frame, now):
        """Between races, ask the reader directly whether score bars
        are on screen, panels drawn over a moving victory drive never
        settle enough for the stability detector. Cheap, throttled,
        off during a race and while a look-alike is cooling down."""
        if not getattr(self.reader, "cheap", False):
            return False
        sees = getattr(self.reader, "sees_panel", None)
        if sees is None:
            return False
        if (self.lap_reader is not None and self.lap_reader.in_race
                and not self.lap_reader.chips_fading):
            # Mid-race, no need to look for panels, except while the
            # chips fade out, which is exactly when score bars appear.
            return False
        if now < self._glimpse_block_until:
            return False
        self._glimpse_tick += 1
        if self._glimpse_tick % GLIMPSE_EVERY:
            return False
        return bool(sees(frame))

    def _glimpse_hold(self, frame):
        """After a burst that read nothing, pause the glimpse trigger,
        unless bars are visibly on screen right now. An empty burst can
        end a beat before the panel's readable phase; cooling down at
        that moment would sit out the only readable window."""
        sees = getattr(self.reader, "sees_panel", None)
        if sees is not None and sees(frame):
            return
        self._glimpse_block_until = time.monotonic() + GLIMPSE_COOLDOWN

    # ── consensus reading ─────────────────────────────────────
    def _burst_start(self, frame):
        self.status = "reading..."
        self._burst = {"until": time.monotonic() + BURST_SECONDS,
                       "reads": [], "frame": frame}
        self._burst_collect(frame)

    def _burst_collect(self, frame):
        burst = self._burst
        burst["frame"] = frame
        try:
            read = self.reader.read_results(frame)
        except VisionError:
            read = None
        if read is not None and read.is_results_screen:
            key = tuple(sorted(
                (p.player_number, p.position, p.character)
                for p in read.players))
            burst["reads"].append((key, read, frame))
            # Enough agreeing frames settle it, no need to wait out
            # the window.
            votes = Counter(k for k, _, _ in burst["reads"]).most_common(1)
            if votes[0][1] >= MIN_AGREEING_READS:
                self._burst = None
                self._burst_finish(burst)
                return
        if time.monotonic() >= burst["until"]:
            self._burst = None
            self._burst_finish(burst)

    def _burst_finish(self, burst):
        reads = burst["reads"]
        if not reads:
            # Screens settle all the time during a race (calm sky,
            # gliding); a settle with no panel in the whole window is
            # routine. Quiet keeps the event log and disk usable.
            self._quiet_rejects += 1
            if self._quiet_rejects % 25 == 0:
                self.log(f"(screen settled {self._quiet_rejects}x with no "
                         "results panel - still watching)")
            self.status = "watching"
            self.detector.rearm(wait_for_motion=True)
            self._glimpse_hold(burst["frame"])
            return

        winner, votes = Counter(key for key, _, _ in reads).most_common(1)[0]
        if votes < MIN_AGREEING_READS:
            # A hard floor: one or two matching frames in a whole burst
            # is a gameplay fluke, not a panel, a real panel's readable
            # phase spans several consecutive frames. Unless Claude is
            # set up, in which case it gets the last frame and decides.
            if self._ask_claude(reads[-1][2]):
                return
            self.status = "unstable read"
            self.log(f"  results panel read {votes}/{len(reads)} ways - "
                     "not enough agreement, still watching.")
            self.detector.rearm(wait_for_motion=True)
            self._glimpse_hold(burst["frame"])
            return

        read, frame = next((r, f) for key, r, f in reads if key == winner)
        self.log(f"results panel: {votes}/{len(reads)} frames agree.")
        if self.save_captures:
            self._save(frame)
        self._post(read, frame)

    # ── Claude second opinion ─────────────────────────────────
    def _ask_claude(self, frame):
        """Hand an unclear panel to Claude in the background. True if
        asked; the answer is picked up by _poll_claude_read."""
        helper = self.helper
        if helper is None or not helper.read_panels:
            return False
        now = time.monotonic()
        if now < self._claude_block_until:
            return False
        if (self.lap_reader is not None and self.lap_reader.in_race
                and not self.lap_reader.chips_fading):
            return False
        self._claude_block_until = now + CLAUDE_COOLDOWN_SECONDS
        self._claude_read = {
            "future": helper.submit_read(frame, set(self.number_map)),
            "frame": frame}
        self.status = "asking Claude..."
        self.log("  results panel unclear - asking Claude to read it...")
        return True

    def _poll_claude_read(self):
        pending = self._claude_read
        if not pending["future"].done():
            return
        self._claude_read = None
        frame = pending["frame"]
        try:
            read = pending["future"].result()
        except Exception as exc:   # VisionError, or anything unexpected
            read = None
            self.log(f"  Claude could not read it: {exc}")
        if read is None or not read.is_results_screen:
            if read is not None:
                self.log("  Claude: not a single-race result.")
            self.status = "watching"
            self.detector.rearm(wait_for_motion=True)
            self._glimpse_hold(frame)
            return
        order = ", ".join(
            f"{_ordinal(p.position)} P{p.player_number}"
            + (f" ({p.character})" if p.character else "")
            for p in sorted(read.players, key=lambda p: p.position))
        self.log(f"  Claude read the panel: {order}.")
        if self.save_captures:
            self._save(frame)
        self._post(read, frame, needs_review=True, via="Claude")

    def _guess_track(self, crop, image):
        """Future for Claude's reading of a tooltip the template
        library does not know, or None when there is nothing to ask."""
        helper = self.helper
        if helper is None or not helper.read_tracks or image is None:
            return None
        if (self.track_matcher is not None
                and self.track_matcher.identify(crop)):
            return None
        return helper.submit_track(image)

    def _claude_track(self, crop, image, guess):
        """(slug, name) from Claude for an unmatched tooltip, or None."""
        if guess is None:
            guess = self._guess_track(crop, image)
        if guess is None:
            return None
        try:
            found = guess.result(timeout=TRACK_WAIT_SECONDS)
        except FutureTimeout:
            self.log("  Claude took too long on the track name.")
            return None
        except Exception as exc:
            self.log(f"  Claude could not read the track name: {exc}")
            return None
        if not found:
            self.log("  Claude could not make out the track name.")
            return None
        slug, name = found
        if self.track_matcher is not None:
            self.track_matcher.learn(slug, name, crop)
        self.log(f"  track read by Claude: {name}")
        return found

    # ── single-frame path (manual key, cloud backends) ───────────
    def capture(self, frame, manual=False):
        """Read one frame; if it is a results screen, post it."""
        if self.session is None:
            self.log(f"nothing to post to: {self._idle_status()}.")
            return
        self.status = "reading..."
        why = "manual capture" if manual else "stable screen detected"
        self.log(f"{why} - reading the results panel...")
        try:
            read = self.reader.read_results(frame)
        except VisionError as exc:
            self.status = "read failed"
            self.log(f"  vision error: {exc}")
            return

        if self.save_captures:
            self._save(frame)

        if not read.is_results_screen:
            self.status = "not a results screen"
            self.log("  not a results screen - ignoring.")
            self.detector.rearm(wait_for_motion=True)
            return
        self._post(read, frame)

    # ── shared posting ────────────────────────────────────────
    def _post(self, read, frame, needs_review=False, via="colour"):
        if not read.players:
            self.status = "nothing read"
            self.log("  results screen, but no players were read.")
            return

        results, total_times = map_results(read, self.character_map,
                                           self.number_map, log=self.log)
        if not results["places"]:
            self.status = "no players matched"
            self.log("  no rows on screen matched the session's players.")
            return

        # Anyone the lap reader saw racing but never saw finish gets a
        # suggested DQ. A suggestion only: the race waits for review,
        # with a note saying why, and the admin unticks it if wrong.
        review_note = ""
        if self.lap_session is not None:
            no_finish = [self.number_map[n] for n in self.lap_session.no_finish()
                         if n in self.number_map]
            if no_finish:
                results["dqs"] = no_finish
                needs_review = True
                who = ", ".join(no_finish)
                review_note = (f"No finish seen for {who}: suggested DQ. "
                               "Untick it if they did finish.")
                self.log(f"  {review_note}")

        # Attach the lap data gathered during the race, keyed by name.
        lap_times = {}
        if self.lap_session is not None and self.lap_session.start is not None:
            for number, laps in self.lap_session.lap_times().items():
                person = self.number_map.get(number)
                if person and laps:
                    lap_times[person] = laps
            for number, total in self.lap_session.total_times().items():
                person = self.number_map.get(number)
                if person:
                    total_times[person] = total
            self.lap_session.clear()

        # Flag anyone in the session the panel did not show, their row
        # may have been missed, or they sat the race out.
        read_names = {n.strip().lower() for n in results["places"].values()}
        missing = [name for name in self.number_map.values()
                   if name.strip().lower() not in read_names]
        if missing:
            self.log(f"  warning: no row found for {', '.join(missing)} - "
                     "the race posts for review either way.")

        self._send(results, total_times, lap_times, frame,
                   needs_review=needs_review, via=via,
                   review_note=review_note)

    def _post_from_laps(self, frame):
        """No readable results panel appeared in time after the race
        ended (a prix finale shows only cumulative standings, which
        order by total points, not by this race's finish). Preserve
        partial timing for review without guessing anyone's place."""
        if self.lap_session is None:
            return
        totals = {}
        for number, secs in self.lap_session.total_times().items():
            person = self.number_map.get(number)
            if person:
                totals[person] = secs
        if not totals:
            return  # No finish evidence, possibly a false start or pause.
        complete = len(totals) == len(self.number_map)
        order = sorted(totals, key=totals.get) if complete else []
        results = {"places": {_ordinal(i): name
                              for i, name in enumerate(order, 1)},
                   "dqs": [], "penalties": {}}
        lap_times = {}
        for number, laps in self.lap_session.lap_times().items():
            person = self.number_map.get(number)
            if person and laps:
                lap_times[person] = laps
        if complete:
            self.log("no readable results panel - posting the timed order for review.")
        else:
            self.log("incomplete finish times - posting for manual placement.")
        self._send(results, totals, lap_times, frame, needs_review=True,
                   via="lap timing" if complete else "partial timing",
                   review_note="" if complete else
                   "No results screen and only partial timing. Enter the finishing order.")

    def _send(self, results, total_times, lap_times, frame,
              needs_review=False, via="colour", review_note=""):
        """Encode the frame and track crop and hand one race to the
        poster. Returns at once; _drain_posted reports how it went."""
        if needs_review:
            why = {"Claude": "Claude read the results because the colour "
                             "reader could not. Check the order.",
                   "lap timing": "No results screen was read. The order "
                                 "comes from lap timing."}.get(via)
            review_note = " ".join(x for x in (why, review_note) if x)
        if (self.last_posted
                and results["places"] == self.last_posted["places"]
                and (time.monotonic() - self.last_posted["at"]
                     < DUPLICATE_WINDOW_SECONDS)):
            self.status = "duplicate suppressed"
            self.log("  same finishing order again within seconds - "
                     "not posting a duplicate.")
            return
        try:
            frame_b64 = base64.b64encode(prepare_jpeg(frame)).decode("ascii")
        except VisionError:
            frame_b64 = ""

        # The map tooltip seen before the race: identify the track from
        # the learned library if possible, and always send the crop so
        # the app can learn it when the admin confirms.
        track_name = track_slug = None
        track_hint = ""
        crop = self._race_track_crop
        image, guess = self._race_track_image, self._track_guess
        if crop is None and self.track_scanner is not None:
            crop = self.track_scanner.best()
            image, guess = self.track_scanner.best_image(), None
        if crop is not None:
            from vision.track_reader import TrackMatcher
            track_hint = base64.b64encode(
                TrackMatcher.encode(crop)).decode("ascii")
            identified = None
            if self.track_matcher is not None:
                identified = self.track_matcher.identify(crop)
                if identified:
                    self.log(f"  track identified: {identified[1]}")
            if not identified:
                identified = self._claude_track(crop, image, guess)
            if identified:
                track_slug, track_name = identified
            else:
                self.log("  track name captured - set it once on "
                         "review and it will be recognised from "
                         "then on.")

        # An empty time sheet can mean the clock missed the whole race
        # or timing was disabled. Tell the app which, even on an outbox retry.
        if self.lap_session is not None:
            results["expected_laps"] = getattr(self.lap_reader, "final_lap", 0)

        if self.item_reviewer:
            seats = {f"P{n}": name for n, name in self.number_map.items()}
            if not self.helper:
                results["item_review"] = "key"
            elif not self.item_clip or not self.record_races:
                results["item_review"] = "recording"
            elif self.item_clip[2] != seats or len(seats) not in (2, 3, 4):
                results["item_review"] = "layout"
            else:
                results["item_review"] = "queued"

        # Freeze the source alongside the session in the durable outbox.
        # The follower may have changed heats by the time a retry lands.
        source = {}
        if self.follower is not None:
            source = {"tournament_id": self.follower.tournament["id"],
                      "switch": self.follower.switch}
        capture_id = self.poster.submit(
            self.session["id"], results, total_times=total_times,
            lap_times=lap_times, frame_jpeg=frame_b64,
            track_name=track_name, track_slug=track_slug,
            track_hint=track_hint, needs_review=needs_review,
            review_note=review_note, **source)

        if results.get("item_review") == "queued":
            clip, go, players = self.item_clip
            self._item_jobs[capture_id] = (clip, go, len(players))

        # Results came off the screen while the lap chips were hidden:
        # that "pause" was the race ending (a finish banner went unseen).
        if (self.lap_reader is not None
                and getattr(self.lap_reader, "paused", False)):
            self.lap_reader.end_race(time.monotonic())

        self._race_track_crop = None
        self._race_track_image = None
        self._track_guess = None
        if self.track_scanner is not None:
            self.track_scanner.reset()
        self._fallback_deadline = None
        self._panel_hold = True
        self._panel_clear_streak = 0
        self._posted_at = (self._now if self._now is not None
                           else time.monotonic())
        self._race_since_post = False
        if self.lap_session is not None and needs_review:
            self.lap_session.clear()
        self.last_posted = {"places": results["places"], "race_id": None,
                            "at": time.monotonic()}
        self.last_race = {"capture_id": capture_id, "race_id": None,
                          "places": results["places"],
                          "track": track_name, "via": via,
                          "session": self.session["name"],
                          "state": "sending", "detail": "",
                          "at": datetime.now().strftime("%H:%M")}
        if self.notify_sound:
            _beep()
        self.status = "sending race..."
        self._drain_posted()

    # ── what the poster reports back ──────────────────────────
    def _drain_posted(self):
        for kind, capture_id, detail in self.poster.drain():
            last = self.last_race
            mine = last is not None and last["capture_id"] == capture_id
            if kind in ("posted", "rejected"):
                recording = self._item_jobs.pop(capture_id, None)
            if kind == "posted" and capture_id in self._cancelled:
                # Undone while it was on its way: it landed anyway, so
                # take it straight back.
                self._cancelled.discard(capture_id)
                self.poster.undo(capture_id, detail.get("race_id"))
                continue
            if kind == "posted":
                race_id = detail.get("race_id")
                if self.item_reviewer and detail.get("review_items"):
                    self.item_reviewer.submit(race_id, capture_id, recording)
                confirmed = detail.get("status") == "confirmed"
                if mine:
                    last["race_id"] = race_id
                    last["state"] = "confirmed" if confirmed else "proposed"
                    if self.last_posted is not None:
                        self.last_posted["race_id"] = race_id
                    self.status = (f"auto-confirmed race {race_id}"
                                   if confirmed else f"posted race {race_id}")
                if confirmed:
                    self.log(f"  auto-confirmed -> race id {race_id} "
                             "is in the standings.")
                else:
                    self.log(f"  posted -> proposed race id {race_id}. "
                             "Review it in the app.")
                    if detail.get("held_because"):
                        self.log(f"  {detail['held_because']}")
            elif kind == "retrying":
                if mine:
                    last["state"] = "queued"
                    last["detail"] = detail
                    self.status = "app unreachable - race queued"
                self.log(f"  could not post yet: {detail}")
            elif kind == "rejected":
                if mine:
                    last["state"] = "rejected"
                    last["detail"] = detail
                    self.status = "post rejected"
                self.log(f"  the app refused the race: {detail}")
            elif kind == "undone":
                if mine:
                    last["state"] = "undone"
                    self.status = f"race {detail} taken back"
                self.log(f"  race {detail} taken back.")
            elif kind == "undo_failed":
                if mine:
                    last["state"] = last.get("was", last["state"])
                    last["detail"] = detail
                self.log(f"  could not take the race back: {detail}")

    def undo_last(self):
        """Take back the race just posted (the dashboard's u key)."""
        last = self.last_race
        if last is None or last["state"] in ("undone", "undoing",
                                             "rejected"):
            self.log("nothing to undo.")
            return
        # Free the same order to post again, e.g. after a re-capture.
        self.last_posted = None
        self._race_since_post = True
        if self.poster.cancel(last["capture_id"]):
            self._item_jobs.pop(last["capture_id"], None)
            self._cancelled.add(last["capture_id"])
            last["state"] = "undone"
            self.status = "race cancelled before it was sent"
            self.log("race cancelled before it reached the app.")
            return
        if last["race_id"] is None:
            self.log("the race is still being sent - try again in a "
                     "moment.")
            return
        last["was"], last["state"] = last["state"], "undoing"
        self.log(f"taking back race {last['race_id']}...")
        self.poster.undo(last["capture_id"], last["race_id"])
        self._drain_posted()

    def _save(self, frame):
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        path = SCREENSHOT_DIR / f"capture_{self.session['id']}_{stamp}.png"
        cv2.imwrite(str(path), frame)
        self.log(f"  saved frame: {path}")
