"""Optional post-race item estimates. All decoding and I/O run off capture."""
import math
import time
from concurrent.futures import ThreadPoolExecutor

import cv2

from flask_client import CaptureClientError
from vision.base import VisionError
from vision.claude_helper import image_block

# Bound both the cost per recording and the number of pictures in memory.
MAX_SAMPLES = 360
BATCH = 45
LAYOUTS = {
    2: "P1 left half, P2 right half",
    3: "P1 top left, P2 top right, P3 bottom left, ignore bottom right",
    4: "P1 top left, P2 top right, P3 bottom left, P4 bottom right",
}
ITEM_NAMES = {
    "red shells": "red shell", "triple red shells": "red shell",
    "triple red shell": "red shell", "spiny shell": "blue shell",
    "super star": "star", "triple mushroom": "mushroom",
    "triple mushrooms": "mushroom", "triple banana": "banana",
    "triple bananas": "banana",
}
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "readable": {"type": "boolean"},
        "events": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "sample": {"type": "integer"},
                "player": {"type": "integer", "enum": [1, 2, 3, 4]},
                "action": {"type": "string", "enum": ["used", "hit", "rescued"]},
                "item": {"type": "string"},
            },
            "required": ["sample", "player", "action", "item"],
        }},
        "positions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "sample": {"type": "integer"},
                "ranks": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["sample", "ranks"],
        }},
    },
    "required": ["readable", "events", "positions"],
}

PROMPT = """These are chronological samples of a Mario Kart World race.
The controller layout is {layout}. Track each human's own viewport.
Report only clear, distinct events, once at the first sample showing them.
Use 'used' for activating an item or throwing a projectile. Use 'hit' for
being struck by an item (the player is the victim). Give a short lowercase
item name, e.g. 'red shell', 'green shell', 'banana', 'mushroom', 'star'.
Use 'blue shell' for a spiny shell. Count releases from triples separately.
Use 'banana' for a banana dropped behind a kart and 'banana throw' for
a forward throw.
Use 'rescued' with item 'lakitu' once per visible recovery by Lakitu.
For each sample marked RANKS, read the large race position in each human
viewport. Return one positions entry with ranks in controller order,
e.g. [4, 12, 0, 1] for four humans. Use 0 for unreadable, finished or
not racing. Never infer positions from player numbers or the minimap.
Never count holding, collecting, dragging, incoming warnings, blocked shells, or
spinning without visible cause. Do not infer a hit from a throw or guess
the attacker. Ignore CPU views, replays, menus, and results screens.
Skip ambiguous events. A previous sample marked context is for comparison
only. If this batch only shows the end-of-race screen, return readable
true with no events. Return readable false for unreadable gameplay."""


def batches(path, go):
    """Sample the whole race at up to 2 Hz, skipping countdown and tail."""
    from race_recorder import TAIL_SECONDS
    video = cv2.VideoCapture(str(path))
    try:
        fps = video.get(cv2.CAP_PROP_FPS)
        if not video.isOpened() or not 0 < fps < math.inf:
            raise ValueError("cannot read clip")
        start = round(go * fps)
        end = int(video.get(cv2.CAP_PROP_FRAME_COUNT) - TAIL_SECONDS * fps)
        step = max(1, math.ceil(fps / 2), math.ceil((end - start) / MAX_SAMPLES))
        if end - start < fps:
            raise ValueError("clip too short")
        batch = []
        for index in range(end):
            if not video.grab():
                raise ValueError("recording cut short")
            if index < start or (index - start) % step:
                continue
            ok, frame = video.retrieve()
            if not ok:
                raise ValueError("bad video frame")
            if frame.shape[1] > 768:
                frame = cv2.resize(frame, (768, round(768 * frame.shape[0] / frame.shape[1])),
                                   interpolation=cv2.INTER_AREA)
            ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
            if not ok:
                raise ValueError("could not encode frame")
            batch.append((round((index - start) / fps, 2),
                          image_block(jpg.tobytes(), "image/jpeg")))
            if len(batch) == BATCH:
                yield batch
                batch = []
        if batch:
            yield batch
    finally:
        video.release()


def read_events(helper, path, go, seats):
    previous = None
    events, positions = [], []
    for batch in batches(path, go):
        blocks = []
        if previous:
            blocks.extend([{"type": "text", "text": "Context only"}, previous])
        for i, (_, image) in enumerate(batch, 1):
            label = f"Sample {i}" + (" RANKS" if i % 4 == 1 else "")
            blocks.extend([{"type": "text", "text": label}, image])
        previous = batch[-1][1]
        data = helper.ask_images(blocks, PROMPT.format(layout=LAYOUTS[seats]), SCHEMA)
        if not data.get("readable"):
            raise VisionError("unreadable gameplay")
        # Drop ambiguous rank readings independently of item recognition.
        readings = {}
        for snapshot in data.get("positions", []):
            sample, ranks = snapshot["sample"], snapshot["ranks"]
            if (1 <= sample <= len(batch) and sample % 4 == 1 and len(ranks) == seats
                    and all(0 <= n <= 24 for n in ranks)):
                readings[sample] = [n if ranks.count(n) == 1 else 0 for n in ranks]
        # An omitted sample breaks the interval too. Otherwise a missed
        # reading between two leads would award four seconds in first.
        for i in range(1, len(batch) + 1, 4):
            positions.append({"second": batch[i - 1][0],
                              "ranks": readings.get(i, [0] * seats)})
        for event in data["events"]:
            sample, number = event["sample"], event["player"]
            if not (1 <= number <= seats and 1 <= sample <= len(batch)):
                raise VisionError("unknown controller or sample")
            item = " ".join(event["item"].lower().replace("_", " ").split())
            item = "lakitu" if event["action"] == "rescued" else ITEM_NAMES.get(item, item)
            if not item or len(item) > 40 or event["action"] not in ("used", "hit", "rescued"):
                raise VisionError("invalid item event")
            row = {"second": batch[sample - 1][0], "seat": number,
                   "action": event["action"], "item": item}
            if row not in events:
                events.append(row)
    return events, positions


class ItemReviewer:
    """A dedicated worker keeps item batches out of the live Claude pool."""

    def __init__(self, client, helper, log):
        self.client, self.helper, self.log = client, helper, log
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="items")

    def submit(self, race_id, capture_id, recording):
        return self.pool.submit(self._run, race_id, capture_id, recording)

    def _run(self, race_id, capture_id, recording):
        def report(status, **fields):
            for attempt in range(3):
                try:
                    return self.client.post_item_review(race_id, capture_id, status, **fields)
                except CaptureClientError as exc:
                    if attempt == 2 or (exc.status and 400 <= exc.status < 500):
                        raise
                    time.sleep(2 ** attempt)

        try:
            if not recording:
                report("failed", error="recording")
                return
            clip, go, seats = recording
            clip.thread.join(timeout=360)
            if clip.failed or not clip.path:
                report("failed", error="recording")
                return
            # A discarded/undone race fails this check before any paid calls.
            report("running")
            try:
                events, positions = read_events(self.helper, clip.path, go, seats)
            except (ValueError, cv2.error):
                report("failed", error="recording")
            except Exception as exc:
                self.log(f"Item review for race {race_id} failed ({type(exc).__name__}).")
                report("failed", error="claude")
            else:
                report("complete", events=events, positions=positions)
                self.log(f"Item review for race {race_id}: {len(events)} events.")
        except CaptureClientError as exc:
            self.log(f"Could not update item review for race {race_id} ({exc.status}).")
