"""Records every race to its own video, by itself, with the game sound.

A clip starts when the lap chips appear (about two seconds before GO!)
and stops a few seconds after the race's result is handed over, so the
results panel is on it. Files land in recordings/, named after the race:

    race-71_acorn-heights_20261216-221447.mp4
    race-71_acorn-heights_20261216-221447.json   when GO! was, who raced

The frame loop only ever hands over a reference to each frame. Encoding,
sound and file work happen on the clip's own thread, and any trouble
there costs the recording, never the race capture.

Clips run in real time: each frame goes where its timestamp says, a gap
is filled by repeating the last frame, so a clip stays in step with
facecams filmed alongside.

Runs on Linux, Windows and macOS with the system's ffmpeg or the one
from requirements.txt. Sound comes from the capture card itself, never
from a microphone. `python watch.py --check-recording` tells whether a
laptop is up to it.
"""

import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from capture_flow import LAPS_FALLBACK_SECONDS

RECORDINGS_DIR = Path(__file__).resolve().parent / "recordings"
# Kept rolling after the result is in, so the panel is on the clip.
TAIL_SECONDS = 6.0
# No result by this long after the race ended: there will not be one.
NO_RESULT_SECONDS = LAPS_FALLBACK_SECONDS + 5.0
# Nothing runs this long; a clip that does has lost track of its race.
MAX_SECONDS = 20 * 60
# Below this much free disk, races are not recorded.
MIN_FREE_BYTES = 5 * 1024 ** 3
# Frames waiting for the encoder (6 MB each at 1080p). Beyond this they
# are dropped and the gap is filled by repeating a frame.
MAX_QUEUED = 60
# Tried in order; the first that works here and is fast enough is used.
# What is there differs: Fedora's ffmpeg has no libx264, for one.
ENCODERS = [
    ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"],
    ["-c:v", "libopenh264", "-b:v", "12M"],
    ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20"],
    ["-c:v", "mpeg4", "-q:v", "3"],
]
if sys.platform == "darwin":
    ENCODERS.insert(0, ["-c:v", "h264_videotoolbox", "-b:v", "12M"])
elif sys.platform == "win32":
    ENCODERS.insert(2, ["-c:v", "h264_mf", "-b:v", "12M"])
# Times real time at 1080p30 an encoder must manage, to leave the rest
# of the laptop for the race capture.
FAST_ENOUGH = 2.0

# Our helper programs must not get the terminal's ctrl-C (a clip is to be
# saved then, not cut off) nor flash a console window on Windows.
if sys.platform == "win32":
    _DETACHED = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                 | subprocess.CREATE_NO_WINDOW}
else:
    _DETACHED = {"start_new_session": True}


def find_ffmpeg():
    """The system's ffmpeg, else the one the imageio-ffmpeg package
    brings along, else None."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _ffmpeg(*args):
    return [find_ffmpeg() or "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-y", *args]


def find_encoder():
    """(ffmpeg arguments, times real time) of the encoder to use on this
    machine: the first fast enough, else the fastest. None without a
    working one."""
    if find_ffmpeg() is None:
        return None
    best = None
    for encoder in ENCODERS:
        start = time.perf_counter()
        try:
            done = subprocess.run(
                _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=2",
                        "-pix_fmt", "yuv420p", *encoder, "-f", "null", "-"),
                stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                **_DETACHED)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode != 0:
            continue
        speed = 2 / (time.perf_counter() - start)
        if best is None or speed > best[1]:
            best = (encoder, speed)
        if speed >= FAST_ENOUGH:
            return encoder, speed
    return best


# ── the capture card's sound ──────────────────────────────────
class NoSound(Exception):
    """Why there is no sound to record, for the log."""


def find_card_audio(video_index, video_name="", wanted=""):
    """How to record the capture card's sound: (command, channels, rate,
    device name). Raises NoSound rather than ever settling for something
    that may be a microphone. `wanted` (record_audio_device in
    config.json) names the device outright."""
    if sys.platform.startswith("linux"):
        return _linux_audio(video_index)
    if sys.platform == "win32":
        source, names = "dshow", _parse_dshow(_list_audio("dshow", "dummy"))
    elif sys.platform == "darwin":
        source, names = "avfoundation", _parse_avfoundation(
            _list_audio("avfoundation", ""))
    else:
        raise NoSound("not supported on this system")
    name = match_audio(video_name, names, wanted)
    if name is None:
        raise NoSound(
            "could not tell which sound device is the capture card's. Put "
            'its name in config.json as "record_audio_device". Found: '
            + (", ".join(names) or "none"))
    device = (f"audio={name}" if source == "dshow"
              else f":{names.index(name)}")
    extra = ["-audio_buffer_size", "50"] if source == "dshow" else []
    return (_ffmpeg("-f", source, *extra, "-i", device, "-ac", "2",
                    "-ar", "48000", "-f", "s16le", "-flush_packets", "1",
                    "pipe:1"), 2, 48000, name)


def _list_audio(source, device):
    """ffmpeg's device listing. It always exits with an error."""
    try:
        return subprocess.run(
            [find_ffmpeg() or "ffmpeg", "-hide_banner", "-f", source,
             "-list_devices", "true", "-i", device],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
            **_DETACHED).stderr.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _parse_dshow(text):
    """Sound device names, from both the current listing ('"X" (audio)')
    and the older one with a heading per kind."""
    names, heading = [], ""
    for line in text.splitlines():
        if "DirectShow" in line and "devices" in line:
            heading = "audio" if "audio" in line else "video"
        found = re.search(r'"([^"]+)"(?: \((\w+)\))?\s*$', line)
        if found and "Alternative name" not in line:
            if (found.group(2) or heading) == "audio":
                names.append(found.group(1))
    return names


def _parse_avfoundation(text):
    """Sound device names; a name's position is its device number."""
    names, audio = [], False
    for line in text.splitlines():
        if "AVFoundation" in line and "devices:" in line:
            audio = "audio" in line
            continue
        found = re.search(r"\] \[\d+\] (.+?)\s*$", line)
        if found and audio:
            names.append(found.group(1))
    return names


# Words that say nothing about which device it is.
_COMMON = {"usb", "usb2", "usb3", "video", "audio", "device", "camera", "hd",
           "digital", "interface", "microphone", "mic", "input", "capture",
           "card", "game", "hdmi", "the", "live", "stream"}
# What no-name sticks call their sound, when the names share nothing.
_STICK_SOUND = re.compile(
    r"usb ?\d?(\.\d)? ?digital audio|hdmi|capture", re.I)


def match_audio(video_name, names, wanted=""):
    """The sound device that belongs to a capture card, by name, or None
    unless exactly one fits."""
    if wanted:
        fits = [n for n in names if wanted.lower() in n.lower()]
        return fits[0] if len(fits) == 1 or wanted in fits else None

    def words(text):
        return {w for w in re.findall(r"[a-z0-9]+", text.lower())
                if len(w) > 1 and not w.isdigit()} - _COMMON

    scores = {n: len(words(video_name) & words(n)) for n in names}
    top = max(scores.values(), default=0)
    fits = ([n for n in names if scores[n] == top] if top
            else [n for n in names if _STICK_SOUND.search(n)])
    return fits[0] if len(fits) == 1 else None


def _linux_audio(video_index, sys_root="/sys", proc_root="/proc"):
    """The sound card on the same USB device as /dev/videoN."""
    if shutil.which("arecord") is None:
        raise NoSound("that needs arecord (package alsa-utils)")
    try:
        video = (Path(sys_root) / "class/video4linux" / f"video{video_index}"
                 / "device").resolve(strict=True)
        for card in sorted((Path(sys_root) / "class/sound").glob("card*")):
            if not re.fullmatch(r"card\d+", card.name):
                continue
            if (card / "device").resolve().parent != video.parent:
                continue
            number = card.name[4:]
            info = (Path(proc_root) / "asound" / card.name
                    / "stream0").read_text()
            info = info[info.index("Capture:"):]
            channels = int(re.search(r"Channels: (\d+)", info).group(1))
            rates = [int(r) for r in re.findall(
                r"\d+", re.search(r"Rates: (.+)", info).group(1))]
            rate = 48000 if 48000 in rates else rates[-1]
            command = ["arecord", "-q", "-D", f"plughw:{number},0",
                       "-f", "S16_LE", "-c", str(channels), "-r", str(rate),
                       "-F", "20000", "-B", "500000", "-t", "raw"]
            if (channels, rate) == (1, 96000):
                # These MacroSilicon sticks call their 48 kHz stereo
                # "96 kHz mono"; the bytes are the same. Were one truly
                # mono, reading it as stereo still plays right.
                channels, rate = 2, 48000
            return command, channels, rate, f"card {number}"
    except (OSError, ValueError, AttributeError, IndexError) as exc:
        raise NoSound(f"could not read the card's sound device ({exc})")
    raise NoSound("the capture card has no sound device")


def check(video_index, video_name, wanted="", say=print):
    """Can this machine record races? For `watch.py --check-recording`.
    True when picture and sound are both fine."""
    say(f"ffmpeg:   {find_ffmpeg() or 'not found'}")
    found = find_encoder()
    if found is None:
        say("video:    NO - no working ffmpeg. Run: pip install -r "
            "requirements.txt")
        return False
    encoder, speed = found
    good = speed >= 1.3
    say(f"video:    {'ok' if good else 'TOO SLOW'} - {encoder[1]}, "
        f"{speed:.1f}x the speed needed for 1080p30")
    free = shutil.disk_usage(RECORDINGS_DIR.parent).free
    good = good and free > MIN_FREE_BYTES
    say(f"disk:     {free / 1e9:.0f} GB free, about "
        f"{free / 5e9:.0f} hours of racing")
    try:
        command, channels, rate, name = find_card_audio(
            video_index, video_name, wanted)
    except NoSound as exc:
        say(f"sound:    NO - {exc}")
        return False
    say(f"sound:    listening to {name} for 4 seconds ...")
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            **_DETACHED)
    timer = threading.Timer(4, proc.terminate)
    timer.start()
    data, errors = proc.communicate()
    timer.cancel()
    heard = np.frombuffer(data[:len(data) // 2 * 2], np.int16)
    if len(heard) < channels * rate:
        why = errors.decode("utf-8", "replace").strip().splitlines()
        say("sound:    NO - nothing came in. "
            + (why[-1] if why else "Is another program using it?"))
        return False
    peak = int(np.abs(heard.astype(np.int32)).max())
    if peak < 50:
        say("sound:    device works, but it is SILENT. Make sure the game "
            "is making noise, then check again.")
        return False
    say(f"sound:    ok, loudest {100 * peak / 32768:.0f}%")
    return good


def align_pcm(data, offset, seconds, channels, rate):
    """16-bit sound that began `offset` seconds after the video, cut and
    padded with silence to cover exactly the video's `seconds`."""
    width = 2 * channels
    shift = round(offset * rate) * width
    data = bytes(shift) + data if shift >= 0 else data[-shift:]
    want = round(seconds * rate) * width
    return data[:want] + bytes(max(0, want - len(data)))


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


class Clip:
    """One recording, encoded on its own thread."""

    _stems = set()      # names used since the watcher started

    def __init__(self, folder, shape, t0, fps, encoder, audio, log):
        self.folder = Path(folder)
        self.height, self.width = shape[:2]
        self.shape = shape
        self.t0 = t0
        self.fps = fps
        self.log = log
        self.began = datetime.now() - timedelta(
            seconds=min(1.0, max(0.0, time.monotonic() - t0)))
        self.stem = self.began.strftime("%Y%m%d-%H%M%S")
        if self.stem in self._stems:    # two clips within one second
            self.stem += f"-{len(self._stems)}"
        self._stems.add(self.stem)
        self.failed = False
        self.dropped = 0
        self.path = None            # the finished file
        self._encoder = encoder     # callable: may still be probing
        self._audio = audio
        self._frames = queue.Queue(maxsize=MAX_QUEUED)
        self._ending = False
        self._discard = False
        self._details = None
        self._written = 0
        self._audio_proc = None
        self._audio_t0 = None
        # Not a daemon: quitting the watcher waits for the clip to be
        # saved instead of cutting it off. Said outright, because under
        # the dashboard this is created on a daemon thread and would
        # inherit that.
        self.thread = threading.Thread(target=self._run, daemon=False,
                                       name="race-recorder")
        self.thread.start()

    # ── frame-loop side, all instant ──────────────────────────
    def offer(self, frame, t):
        if self.failed or self._ending or frame.shape != self.shape:
            return
        try:
            self._frames.put_nowait((frame, t))
        except queue.Full:
            self.dropped += 1

    def finish(self, details):
        """Stop and save. `details()` is called once the file is ready,
        by when the app has usually answered with the race's id."""
        self._details = details
        self._ending = True

    def discard(self):
        self._discard = True
        self._ending = True

    # ── clip thread ───────────────────────────────────────────
    def _file(self, suffix):
        return self.folder / f".{self.stem}{suffix}"

    def _run(self):
        try:
            self._record()
        except Exception as exc:    # never let a clip take capture down
            self.failed = True
            self._stop_audio()
            self.log(f"recording: stopped, {exc}")

    def _record(self):
        encoder = self._encoder()
        if encoder is None:
            self.failed = True
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        video = self._file(".mkv")  # still playable if cut off mid-race
        errors = self._file(".log")
        self._start_audio()
        with open(errors, "wb") as err:
            proc = subprocess.Popen(
                _ffmpeg("-f", "rawvideo", "-pix_fmt", "yuv420p",
                        "-s", f"{self.width}x{self.height}",
                        "-r", f"{self.fps:g}", "-i", "pipe:0",
                        *encoder, "-g", str(round(self.fps * 2)),
                        str(video)),
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
                **_DETACHED)
        try:
            self._feed(proc.stdin)
            proc.stdin.close()
            code = proc.wait(timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            code = proc.wait()
        self._stop_audio()
        if code != 0:
            why = errors.read_text(errors="replace").strip().splitlines()
            raise RuntimeError(why[-1] if why else "ffmpeg failed")
        if self._discard:
            for suffix in (".mkv", ".log", ".pcm"):
                self._file(suffix).unlink(missing_ok=True)
            return
        self._save(video)

    def _feed(self, pipe):
        """Write frames at a constant rate, each where its timestamp
        says. The slack keeps ordinary jitter from dropping one frame
        and doubling the next."""
        last = None
        while True:
            try:
                frame, t = self._frames.get(timeout=0.2)
            except queue.Empty:
                if self._ending or not threading.main_thread().is_alive():
                    return
                continue
            ahead = (t - self.t0) * self.fps - self._written
            if ahead <= -0.9:
                continue
            data = cv2.cvtColor(frame, cv2.COLOR_BGR2YUV_I420).data
            while ahead >= 0.9:
                pipe.write(last if last is not None else data)
                self._written += 1
                ahead -= 1
            pipe.write(data)
            self._written += 1
            last = data

    def _start_audio(self):
        if self._audio is None:
            return
        try:
            self._audio_proc = subprocess.Popen(
                self._audio[0], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                **_DETACHED)
        except OSError:
            return
        self._audio_thread = threading.Thread(target=self._read_audio,
                                              daemon=True)
        self._audio_thread.start()

    def _read_audio(self):
        _, channels, rate = self._audio[:3]
        per_second = 2 * channels * rate
        total = chunks = 0
        with open(self._file(".pcm"), "wb") as out:
            while True:
                data = self._audio_proc.stdout.read1(65536)
                if not data:
                    return
                now = time.monotonic()
                total += len(data)
                chunks += 1
                if chunks <= 100:
                    # When the sound began, from the promptest delivery.
                    start = now - total / per_second
                    if self._audio_t0 is None or start < self._audio_t0:
                        self._audio_t0 = start
                out.write(data)

    def _stop_audio(self):
        if self._audio_proc is None:
            return
        self._audio_proc.terminate()
        try:
            self._audio_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._audio_proc.kill()
            self._audio_proc.wait()
        self._audio_thread.join(timeout=3)
        self._audio_proc = None

    def _save(self, video):
        """Join picture and sound under the race's name."""
        seconds = self._written / self.fps
        sound = None
        if self._audio_t0 is not None:
            _, channels, rate = self._audio[:3]
            sound = align_pcm(self._file(".pcm").read_bytes(),
                              self._audio_t0 - self.t0, seconds,
                              channels, rate)
        command = _ffmpeg("-i", str(video))
        if sound:
            command += ["-f", "s16le", "-ac", str(channels), "-ar", str(rate),
                        "-i", "pipe:0", "-c:a", "aac", "-b:a", "192k"]
        joined = self._file(".mp4")
        done = subprocess.run(
            command + ["-c:v", "copy", "-movflags", "+faststart",
                       str(joined)],
            input=sound or b"", capture_output=True, timeout=300,
            **_DETACHED)
        details = self._details() if self._details else {}
        race_id = details.get("race_id")
        switch = details.get("switch")
        parts = [f"race-{race_id}" if race_id else "race-unposted",
                 f"switch-{switch}" if switch else "",
                 _slug(details.get("track")), self.stem]
        path = self.folder / ("_".join(p for p in parts if p) + ".mp4")
        if done.returncode != 0:
            # Keep what there is: the picture alone, as recorded.
            path = path.with_suffix(".mkv")
            video.rename(path)
            joined.unlink(missing_ok=True)
        else:
            joined.rename(path)
            video.unlink(missing_ok=True)
            self._file(".pcm").unlink(missing_ok=True)
        self._file(".log").unlink(missing_ok=True)
        path.with_suffix(".json").write_text(json.dumps({
            "started_at": self.began.isoformat(timespec="milliseconds"),
            "seconds": round(seconds, 3),
            **details}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        self.path = path
        note = ""
        if done.returncode != 0:
            note = " - could not add the sound"
        elif not sound:
            note = " - without sound"
        elif not any(sound):
            note = " - the card sent only silence"
        if self.dropped:
            note += f" - {self.dropped} frame(s) skipped"
        self.log(f"recording: saved {path.name} ({seconds:.0f}s){note}")


class RaceRecorder:
    """Watches the capture flow and records each race it sees."""

    def __init__(self, log, video_index=None, fps=30.0,
                 folder=RECORDINGS_DIR, video_name="", audio_device=""):
        self.log = log
        self.folder = Path(folder)
        self.fps = min(60.0, max(10.0, fps or 30.0))
        self.audio = None
        self._source = (video_index, video_name, audio_device)
        self.clips = []             # still being saved
        self._clip = None
        self._spent = False         # this race's clip is already done
        self._broken = False
        self._encoder = None
        self._probe = threading.Thread(target=self._prepare, daemon=True)
        self._probe.start()

    def _prepare(self):
        """Find out, off the frame loop, what this machine can do."""
        found = find_encoder()
        if found is None:
            self.log("recording: races are not recorded, that needs ffmpeg "
                     "(pip install -r requirements.txt).")
            return
        encoder, speed = found
        if speed < 1.3:
            self.log("recording: this machine may be too slow to record "
                     "smoothly.")
        sound = "no sound"
        if self._source[0] is not None:
            try:
                self.audio = find_card_audio(*self._source)
                sound = f"sound from {self.audio[3]}"
            except Exception as exc:
                self.log(f"recording: no sound, {exc}")
        self._encoder = encoder
        self.log(f"recording: ready ({encoder[1]}, {sound})")

    def _get_encoder(self):
        self._probe.join()
        return self._encoder

    @property
    def recording(self):
        return self._clip is not None and not self._clip.failed

    def review_clip(self):
        """Freeze the clip and seats before a results post can switch heats."""
        if self.recording and self._go is not None and self._race is None:
            return self._clip, self._go, self._players

    def update(self, frame, t, flow):
        """Call with every frame, after the flow has seen it. Never
        raises: the race capture matters more than its video."""
        if self._broken:
            return
        try:
            self._update(frame, t, flow)
        except Exception as exc:
            self._broken = True
            if self._clip is not None:
                self._clip.finish(dict)     # keep what there is
                self._clip = None
            self.log(f"recording: off until the watcher restarts, {exc}")

    def _update(self, frame, t, flow):
        reader = flow.lap_reader
        if reader is None:
            return
        if not reader.in_race:
            self._spent = False
        if self._clip is None:
            if (not reader.in_race or self._spent
                    or not flow.record_races):
                return
            self._start(frame, t, flow)
            if self._clip is None:
                return
        self._clip.offer(frame, t)

        if not flow.record_races:
            self._finish()
            return
        if self._go is None:
            if not reader.in_race:
                self._clip.discard()    # chips, but never a race
                self._clip = None
                return
            if not reader.counting_down:
                start = flow.lap_session.start
                self._go = max(0.0, (t if start is None else start)
                               - self._clip.t0)
                self.log("recording: race under way")
            return
        if not reader.in_race:
            self._over = True
        elif self._over:
            # The next race is up before this one's clip ran out.
            self._finish()
            self._spent = False
            return
        last = flow.last_race
        if self._race is None and last is not None and last is not self._before:
            self._race = last
            self._stop_at = t + TAIL_SECONDS
        elif self._stop_at is None and self._over:
            self._stop_at = t + NO_RESULT_SECONDS
        if ((self._stop_at is not None and t >= self._stop_at)
                or t - self._clip.t0 > MAX_SECONDS):
            self._finish()

    def close(self):
        """The watcher is quitting: save what is being recorded."""
        if self._clip is not None:
            if self._go is None:
                self._clip.discard()
                self._clip = None
            else:
                self._finish()

    def _start(self, frame, t, flow):
        self._spent = True
        self._go = None             # seconds into the clip
        self._over = False
        self._race = None           # flow.last_race, once it is this one
        self._before = flow.last_race
        self._stop_at = None
        self.clips = [c for c in self.clips if c.thread.is_alive()]
        if not self._probe.is_alive() and self._encoder is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.folder).free < MIN_FREE_BYTES:
            self.log("recording: skipping this race, the disk is almost "
                     "full.")
            return
        self._session = flow.session["name"] if flow.session else None
        follower = getattr(flow, "follower", None)
        self._switch = follower.switch if follower else None
        self._players = {f"P{n}": name
                         for n, name in sorted(flow.number_map.items())}
        self._clip = Clip(self.folder, frame.shape, t, self.fps,
                          self._get_encoder, self.audio, self.log)
        self.clips.append(self._clip)

    def _finish(self):
        race, go = self._race, self._go
        session, players = self._session, self._players
        switch = self._switch

        def details():
            last = race or {}
            return {"go_at_seconds": None if go is None else round(go, 3),
                    "race_id": last.get("race_id"),
                    "track": last.get("track"),
                    "switch": switch,
                    "session": session, "players": players,
                    "places": last.get("places")}

        self._clip.finish(details)
        self._clip = None
