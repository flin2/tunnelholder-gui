"""Compose replay scripts and validate captured CLI output."""

import json
import os
import re
import sys
from pathlib import Path

_RECORDINGS = Path(__file__).resolve().parent / "recordings"
_RECORDING_FIELDS = {
    "format",
    "scenario",
    "description",
    "tunnelholder",
    "configuration",
    "calls",
}
_CALL_FIELDS = {"argv", "env", "exit", "stdout", "stderr"}
_ENVELOPE_FIELDS = {"tunnelholder", "command", "ok", "data", "problems"}
_MINOR = re.compile(r"[0-9]+\.[0-9]+")
_VERSION = re.compile(
    r"([0-9]+\.[0-9]+)\.[0-9]+(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?"
    r"(?:\.dev[0-9]+)?(?:\+[a-zA-Z0-9]+(?:[.\-][a-zA-Z0-9]+)*)?"
)
_PLACEHOLDER = re.compile(r"\{(?:HOME|PYTHON)\}")


def load_recording(scenario):
    """Read a recorded scenario by its file stem."""
    return json.loads((_RECORDINGS / f"{scenario}.json").read_text(encoding="utf-8"))


def recorded_call(scenario, index=0, **controls):
    """Build one script step with optional replay controls."""
    return {**load_recording(scenario)["calls"][index], **controls}


def write_script(path, *steps):
    path.write_text(json.dumps({"steps": steps}) + "\n", encoding="utf-8")


def substitute(text, *, json_string=False):
    def replace(match):
        value = os.environ["HOME"] if match[0] == "{HOME}" else sys.executable
        return json.dumps(value)[1:-1] if json_string else value

    return _PLACEHOLDER.sub(replace, text)


def _version_minor(version):
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    return match[1] if match else None


def validate_recording(recording, minor):
    """Raise ValueError if the recording's format or the expected minor differs."""
    if not _MINOR.fullmatch(minor):
        raise ValueError("expected minor must be MAJOR.MINOR")
    if (
        not isinstance(recording, dict)
        or recording.keys() != _RECORDING_FIELDS
        or type(recording["format"]) is not int
        or recording["format"] != 1
        or not all(
            isinstance(recording[key], str)
            for key in ("scenario", "description", "configuration")
        )
        or not isinstance(recording["calls"], list)
        or not recording["calls"]
    ):
        raise ValueError("invalid recording format")
    version = recording["tunnelholder"]
    if _version_minor(version) != minor:
        raise ValueError(f"recording version {version!r} is outside minor {minor}")

    for call in recording["calls"]:
        _validate_call(call, version)


def _string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_call(call, version):
    if (
        not isinstance(call, dict)
        or call.keys() != _CALL_FIELDS
        or not _string_list(call["argv"])
        or not call["argv"]
        or not isinstance(call["env"], dict)
        or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in call["env"].items()
        )
        or type(call["exit"]) is not int
        or not isinstance(call["stdout"], str)
        or not _string_list(call["stderr"])
    ):
        raise ValueError("invalid recorded call")
    if "--json" not in call["argv"]:
        return
    envelope = json.loads(call["stdout"])
    if (
        not isinstance(envelope, dict)
        or envelope.keys() != _ENVELOPE_FIELDS
        or envelope["tunnelholder"] != version
        or envelope["ok"] is not (call["exit"] == 0)
        or not isinstance(envelope["command"], str)
        or not isinstance(envelope["data"], dict)
        or not isinstance(envelope["problems"], list)
    ):
        raise ValueError(f"invalid envelope for {call['argv']!r}")
