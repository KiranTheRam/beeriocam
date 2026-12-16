"""Posts races to the app off the frame loop, and never loses one.

Every race gets an id of its own (capture_id) and goes into an outbox
file before the first attempt. A worker thread sends it; if the app
cannot be reached, the race stays in the outbox and is retried with a
growing wait, across watcher restarts too. The app answers a repeat of
a capture_id with the race it already has, so a retry after a lost
reply never posts twice.

The frame loop only ever touches two calls: submit() to hand a race
over, and drain() to collect what happened since, both instant.
"""

import json
import queue
import threading
import time
import uuid
from pathlib import Path

from flask_client import CaptureClientError

OUTBOX_PATH = Path(__file__).resolve().parent / "outbox.json"
# Waits between attempts at an unreachable app, in seconds; the last
# one repeats.
RETRY_WAITS = (5, 10, 20, 30, 60)


def outbox_path(session, follow):
    """One durable queue per watcher, stable across heat and USB changes."""
    if follow is not None:
        key = f"t{follow['tournament']['id']}-switch{follow['switch']}"
    else:
        key = f"session{session['id']}"
    path = OUTBOX_PATH.with_name(f"outbox-{key}.json")
    # Claim the pre-upgrade queue once even if two watchers start at once.
    # Each legacy entry already contains its original destination session.
    if not path.exists() and OUTBOX_PATH.exists():
        try:
            OUTBOX_PATH.rename(path)
        except FileNotFoundError:
            pass
    return path


class RacePoster:
    def __init__(self, client, path=OUTBOX_PATH, background=True):
        self.client = client
        self.path = Path(path) if path else None
        self.background = background
        self._lock = threading.Lock()
        self._results = queue.Queue()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.outbox = self._load()     # [{"capture_id", "payload", ...}]
        self._undo = []                # race ids to take back
        if background:
            threading.Thread(target=self._run, daemon=True,
                             name="race-poster").start()
            if self.outbox:
                self._wake.set()

    # ── frame-loop side ───────────────────────────────────────
    @property
    def pending(self):
        """Races that failed at least once and wait for a retry (a race
        on its first send does not count)."""
        with self._lock:
            return sum(1 for e in self.outbox if e["tries"])

    def submit(self, session_id, results, **fields):
        """Queue a race. Returns its capture_id."""
        capture_id = uuid.uuid4().hex
        entry = {"capture_id": capture_id, "session_id": session_id,
                 "results": results, "fields": fields,
                 "tries": 0, "next_try": 0.0}
        with self._lock:
            self.outbox.append(entry)
            self._save()
        self._kick()
        return capture_id

    def cancel(self, capture_id):
        """Drop a race that has not reached the app yet. True if it was
        still waiting."""
        with self._lock:
            before = len(self.outbox)
            self.outbox = [e for e in self.outbox
                           if e["capture_id"] != capture_id]
            dropped = len(self.outbox) != before
            if dropped:
                self._save()
        return dropped

    def undo(self, capture_id, race_id):
        """Take back a race the app already has."""
        with self._lock:
            self._undo.append((capture_id, race_id))
        self._kick()

    def drain(self):
        """Everything that happened since the last call: a list of
        (kind, capture_id, detail) with kind one of posted, retrying,
        rejected, undone, undo_failed."""
        out = []
        while True:
            try:
                out.append(self._results.get_nowait())
            except queue.Empty:
                return out

    def stop(self):
        self._stop.set()
        self._wake.set()

    # ── worker side ───────────────────────────────────────────
    def _kick(self):
        if self.background:
            self._wake.set()
        else:
            self.work_once()

    def _run(self):
        while not self._stop.is_set():
            wait = self.work_once()
            self._wake.wait(timeout=wait)
            self._wake.clear()

    def work_once(self, now=None):
        """Send whatever is due. Returns how long until the next retry
        is due (for the worker's sleep)."""
        while True:
            with self._lock:
                job = self._undo.pop(0) if self._undo else None
            if job is None:
                break
            self._do_undo(*job)

        now = time.monotonic() if now is None else now
        with self._lock:
            due = [e for e in self.outbox if e["next_try"] <= now]
        for entry in due:
            self._attempt(entry)

        with self._lock:
            waits = [e["next_try"] - time.monotonic() for e in self.outbox]
        return max(1.0, min(waits)) if waits else None

    def _attempt(self, entry):
        try:
            resp = self.client.post_capture(
                entry["session_id"], entry["results"],
                capture_id=entry["capture_id"], **entry["fields"])
        except CaptureClientError as exc:
            status = getattr(exc, "status", None)
            if status is not None and 400 <= status < 500:
                # The app understood and said no (session deleted, bad
                # data): retrying would only say no again.
                detail = str(exc)
                if status == 409 and self.path:
                    # A heat was moved or filled while offline. Preserve
                    # the frame, order and splits for manual recovery.
                    saved = self.path.with_name(
                        f"{self.path.stem}-conflict-{entry['capture_id']}.json")
                    saved.write_text(json.dumps(entry), encoding="utf-8")
                    detail += f" Saved for review in {saved.name}"
                self._finish(entry)
                self._results.put(("rejected", entry["capture_id"], detail))
                return
            with self._lock:
                entry["tries"] += 1
                wait = RETRY_WAITS[min(entry["tries"], len(RETRY_WAITS)) - 1]
                entry["next_try"] = time.monotonic() + wait
                self._save()
            self._results.put(("retrying", entry["capture_id"],
                               f"{exc} - trying again in {wait}s"))
            return
        self._finish(entry)
        self._results.put(("posted", entry["capture_id"], resp))

    def _finish(self, entry):
        with self._lock:
            self.outbox = [e for e in self.outbox
                           if e["capture_id"] != entry["capture_id"]]
            self._save()

    def _do_undo(self, capture_id, race_id):
        try:
            self.client.undo_race(race_id)
        except CaptureClientError as exc:
            self._results.put(("undo_failed", capture_id, str(exc)))
            return
        self._results.put(("undone", capture_id, race_id))

    # ── the outbox file ───────────────────────────────────────
    def _load(self):
        if self.path is None or not self.path.exists():
            return []
        try:
            entries = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        for entry in entries:
            entry["next_try"] = 0.0
            entry["tries"] = max(1, entry.get("tries", 0))
        return entries

    def _save(self):
        """Called with the lock held."""
        if self.path is None:
            return
        if not self.outbox:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.outbox), encoding="utf-8")
        tmp.replace(self.path)
