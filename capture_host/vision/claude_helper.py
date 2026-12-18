"""Claude as a second opinion for the two things OpenCV cannot settle.

The colour reader and the tooltip matcher stay in charge: they are
free, local and fast. Claude is only asked when they give up:

1. Unclear results panel. A burst ended with readable frames that did
   not agree (scenery in a player's colour, a panel caught while it
   animated). The clearest frame goes to Claude, which reads the whole
   panel. Without this the race is simply dropped.
2. Unknown track name. The map tooltip did not match any learned
   template. Claude reads the name off the tooltip, picking from the
   Mario Kart World track list, so the race posts with its track set
   the very first time. The crop is then learned, as before, when the
   admin confirms the race.

Calls run on a small worker pool and return futures, so the frame loop
never waits on the network. Answers use structured outputs, so the
JSON always has the expected shape.
"""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2

from .base import PlayerResult, RaceReadResult, VisionError, prepare_jpeg

DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_EFFORT = "low"
# Re-run a declined request on another model where the API can. A
# Mario Kart screenshot should never be declined, this is insurance.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

TRACKS_JSON = (Path(__file__).resolve().parents[2]
               / "beeriokart_pro" / "static" / "tracks.json")
UNKNOWN_TRACK = "unknown"

COLOURS = {1: "yellow", 2: "blue", 3: "red", 4: "green"}

RESULTS_PROMPT = """\
This is a frame from Mario Kart World in local multiplayer, captured \
from the console's HDMI output.

After a race the game shows a results panel: one row per racer, sorted \
by finishing position. Each human player's row is a wide, brightly \
coloured bar in that player's fixed colour: P1 yellow, P2 blue, P3 red, \
P4 green. CPU racers' rows are dark grey and are not wanted.

Two panels look alike, and only the first counts:
  1. The SINGLE-RACE RESULT. Each row shows the position number, the \
character, the points just earned ("+N") and the running total.
  2. The TOTAL STANDINGS (or the end-of-prix congratulations). Rows \
carry an up arrow, down arrow or dash at the far left and show only a \
total, no "+N" column.

Decide:
  - No results panel at all (racing, a menu, a loading screen, a \
partly drawn panel): is_results_screen false, players empty.
  - Total standings or congratulations: is_results_screen false, \
players empty.
  - Single-race result: is_results_screen true, and list every \
coloured (human) row.

For each coloured row give player_number from its colour (yellow 1, \
blue 2, red 3, green 4), position (the number at the left of the row, \
1 to 24) and the character name shown. Players in this session: {players}. \
A colour belonging to nobody in the session is scenery, not a row."""

RESULTS_SCHEMA = {
    "type": "object",
    "properties": {
        "is_results_screen": {"type": "boolean"},
        "players": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "player_number": {"type": "integer",
                                      "enum": [1, 2, 3, 4]},
                    "position": {"type": "integer"},
                    "character": {"type": "string"},
                },
                "required": ["player_number", "position", "character"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["is_results_screen", "players"],
    "additionalProperties": False,
}

TRACK_PROMPT = """\
This is a crop of the course-select map in Mario Kart World: a track \
name in white text on a black tooltip. Which track is it? Answer with \
the exact name from the allowed list, or "{unknown}" if the text is \
not legible or not one of them."""


def load_world_tracks(path=TRACKS_JSON):
    """[(slug, name), ...] for Mario Kart World, from the app's track
    list in this repo. Empty when the file is not there."""
    try:
        games = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    for game in games:
        if game.get("game_id") == "mkworld":
            return [(t["slug"], t["name"]) for t in game.get("tracks", [])]
    return []


def helper_from_config(config, log=print):
    """A ClaudeHelper when config.json has a model.claude.api_key, else
    None. Never raises: Claude is an extra, the watcher runs without."""
    section = (config.get("model") or {}).get("claude") or {}
    key = (section.get("api_key") or "").strip()
    if not key or key.startswith("REPLACE"):
        return None
    try:
        helper = ClaudeHelper(
            api_key=key,
            model=section.get("model", DEFAULT_MODEL),
            effort=section.get("effort", DEFAULT_EFFORT),
            tracks=load_world_tracks(),
            read_panels=section.get("read_unclear_panels", True),
            read_tracks=section.get("read_track_names", True))
    except VisionError as exc:
        log(f"Claude helper off: {exc}")
        return None
    log(f"Claude helper on ({helper.model}).")
    if helper.read_tracks and not helper.tracks:
        log(f"  no track list at {TRACKS_JSON}, track names stay "
            "template-only.")
    return helper


class ClaudeHelper:
    def __init__(self, api_key=None, model=DEFAULT_MODEL,
                 effort=DEFAULT_EFFORT, tracks=None, read_panels=True,
                 read_tracks=True, client=None):
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise VisionError(
                    "the anthropic package is not installed. Activate the "
                    "venv and run: pip install -r requirements.txt") from exc
            client = anthropic.Anthropic(api_key=api_key, timeout=60.0)
        self.client = client
        self.model = model
        self.effort = effort
        self.tracks = list(tracks or [])
        self.read_panels = read_panels
        self.read_tracks = read_tracks and bool(self.tracks)
        self._pool = ThreadPoolExecutor(max_workers=2,
                                        thread_name_prefix="claude")

    # ── background submission ─────────────────────────────────
    def submit_read(self, frame, players=None):
        """Future resolving to a RaceReadResult (or raising
        VisionError)."""
        return self._pool.submit(self.read_results, frame.copy(), players)

    def submit_track(self, image):
        """Future resolving to (slug, name) or None."""
        return self._pool.submit(self.identify_track, image.copy())

    # ── the calls ─────────────────────────────────────────────
    def read_results(self, frame, players=None):
        numbers = sorted(players or COLOURS)
        listed = ", ".join(f"P{n} ({COLOURS[n]})" for n in numbers
                           if n in COLOURS)
        data = self._ask(
            image_block(prepare_jpeg(frame), "image/jpeg"),
            RESULTS_PROMPT.format(players=listed or "unknown"),
            RESULTS_SCHEMA)
        found = []
        for row in data.get("players") or []:
            number, position = row["player_number"], row["position"]
            if players and number not in players:
                continue
            if not 1 <= position <= 24:
                raise VisionError(f"Claude read position {position}")
            found.append(PlayerResult(character=row["character"].strip(),
                                      position=position,
                                      player_number=number))
        is_results = bool(data.get("is_results_screen")) and bool(found)
        return RaceReadResult(is_results_screen=is_results,
                              players=found if is_results else [],
                              raw_response=json.dumps(data))

    def identify_track(self, image):
        if not self.tracks:
            return None
        names = [name for _, name in self.tracks]
        schema = {
            "type": "object",
            "properties": {
                "track": {"type": "string",
                          "enum": names + [UNKNOWN_TRACK]},
            },
            "required": ["track"],
            "additionalProperties": False,
        }
        ok, png = cv2.imencode(".png", image)
        if not ok:
            raise VisionError("could not encode the tooltip crop")
        data = self._ask(image_block(png.tobytes(), "image/png"),
                         TRACK_PROMPT.format(unknown=UNKNOWN_TRACK), schema)
        name = data.get("track")
        for slug, track_name in self.tracks:
            if track_name == name:
                return slug, track_name
        return None

    def _ask(self, image, prompt, schema):
        return self.ask_images([image], prompt, schema)

    def ask_images(self, blocks, prompt, schema):
        import anthropic
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=4096,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={"effort": self.effort,
                               "format": {"type": "json_schema",
                                          "schema": schema}},
                messages=[{"role": "user",
                           "content": [*blocks, {"type": "text", "text": prompt}]}],
            )
        except anthropic.APIConnectionError as exc:
            raise VisionError(f"could not reach Claude: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise VisionError(
                f"Claude request failed ({exc.status_code}): "
                f"{exc.message}") from exc
        if response.stop_reason == "refusal":
            raise VisionError("Claude declined to read the frame")
        if response.stop_reason == "max_tokens":
            raise VisionError("Claude ran out of tokens before answering")
        text = next((b.text for b in response.content if b.type == "text"),
                    "")
        try:
            return json.loads(text)
        except ValueError as exc:
            raise VisionError(f"Claude returned bad JSON: {text[:200]}") \
                from exc


def image_block(data, media_type):
    return {"type": "image",
            "source": {"type": "base64", "media_type": media_type,
                       "data": base64.standard_b64encode(data)
                       .decode("ascii")}}
