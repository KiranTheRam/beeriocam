"""`python watch.py --claude-key`, no network.

    python test_claude_key.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import anthropic
import httpx2 as httpx

import claude_key

KEY = "sk-ant-api03-test"


def run(path, value=None, typed=KEY, problem=None):
    said = []
    code = claude_key.run(path, value, ask=lambda _: typed,
                          say=said.append, check=lambda k: problem)
    return code, " ".join(said)


def test_saves_a_good_key_and_keeps_the_rest():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps({
            "flask": {"base_url": "http://x", "capture_token": "t"},
            "model": {"backend": "color",
                      "claude": {"model": "claude-opus-5-5"}}}))
        code, said = run(path)
        assert code == 0, said
        data = json.loads(path.read_text())
        assert data["model"]["claude"] == {"model": "claude-opus-5-5",
                                           "api_key": KEY}
        assert data["flask"]["capture_token"] == "t"
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o600


def test_works_before_config_exists():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        assert run(path)[0] == 0
        assert json.loads(path.read_text())["model"]["claude"]["api_key"] \
            == KEY


def test_bad_keys_change_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        assert run(path, typed="")[0] == 1
        assert run(path, typed="hello")[0] == 1
        code, said = run(path, problem="Anthropic did not accept that key.")
        assert code == 1 and "did not accept" in said
        assert not path.exists()


def test_off_removes_it():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        run(path)
        code, said = run(path, "off")
        assert code == 0 and "removed" in said
        assert "claude" not in json.loads(path.read_text())["model"]
        assert "No Claude key" in run(path, "off")[1]


def _client_raising(exc):
    class Models:
        def list(self, **_):
            if exc:
                raise exc
    return lambda key: type("C", (), {"models": Models()})()


def _status_error(cls, code):
    req = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    return cls("nope", response=httpx.Response(code, request=req), body=None)


def test_check_key_explains_failures():
    assert claude_key.check_key(KEY, _client_raising(None)) is None
    bad = _status_error(anthropic.AuthenticationError, 401)
    assert "did not accept" in claude_key.check_key(KEY, _client_raising(bad))
    req = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    offline = anthropic.APIConnectionError(request=req)
    assert "internet" in claude_key.check_key(KEY, _client_raising(offline))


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
