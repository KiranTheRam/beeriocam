"""`python watch.py --claude-key`: set up the optional Claude helper.

Asks for the Anthropic API key with the typing hidden, checks it with
a free request (listing models costs no credit), and saves it into
config.json under model.claude. `--claude-key off` removes it again.
No file editing, and a mistyped or dead key is caught here instead of
on race night.
"""

import getpass
import json
import os
from pathlib import Path

CONSOLE_URL = "https://console.anthropic.com/settings/keys"


def _read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON ({exc}); fix it or "
                         "delete it and run the watcher again.") from exc


def _write(path, data):
    path = Path(path)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    # It holds secrets: readable by this user only (no-op on Windows).
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def check_key(key, client_factory=None):
    """None if the key works, else a sentence saying what is wrong."""
    try:
        import anthropic
    except ImportError:
        return ("the anthropic package is not installed; run "
                "python watch.py once so it installs, then try again.")
    make = client_factory or (lambda k: anthropic.Anthropic(api_key=k,
                                                           timeout=20.0))
    try:
        make(key).models.list(limit=1)
    except anthropic.AuthenticationError:
        return "Anthropic did not accept that key. Copy it again from " \
               f"{CONSOLE_URL}"
    except anthropic.PermissionDeniedError:
        return "that key is not allowed to use the API."
    except anthropic.APIConnectionError:
        return "could not reach Anthropic; check the internet connection."
    except anthropic.APIStatusError as exc:
        return f"Anthropic answered with an error ({exc.status_code})."
    return None


def run(path, value=None, ask=getpass.getpass, say=print, check=check_key):
    """The whole command. `value` is "off" to remove the key; anything
    else (or nothing) prompts for one. Returns an exit code."""
    data = _read(path)
    model = data.setdefault("model", {})

    if value == "off":
        if model.pop("claude", None) is None:
            say("No Claude key was set.")
            return 0
        _write(path, data)
        say("Claude key removed. The watcher runs fully local again.")
        return 0

    say("Paste your Anthropic API key (it starts with sk-ant-).")
    say(f"Make one at {CONSOLE_URL}")
    key = (ask("Key (hidden): ") or "").strip()
    if not key:
        say("No key entered, nothing changed.")
        return 1
    if not key.startswith("sk-ant-"):
        say("That does not look like an Anthropic key (they start with "
            "sk-ant-). Nothing changed.")
        return 1

    say("Checking the key...")
    problem = check(key)
    if problem:
        say(f"Not saved: {problem}")
        return 1

    section = model.setdefault("claude", {})
    section["api_key"] = key
    _write(path, data)
    say(f"Key works and is saved in {Path(path).name}. Restart the "
        "watcher and it will say 'Claude helper on'.")
    say("Tip: set a monthly spending limit on the Anthropic console so a "
        "leaked key can never run up a bill.")
    return 0
