"""Validate TunnelHolder's JSON envelope before the GUI consumes it."""

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

SUPPORTED_MINOR = (0, 4)

Envelope = dict[str, Any]
_ENVELOPE_KEYS = {"tunnelholder", "command", "ok", "data", "problems"}
_PROBLEM_KEYS = {"code", "message", "fix"}
_VERSION = re.compile(
    r"([0-9]+\.[0-9]+)(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?(?:\+[a-zA-Z0-9]+(?:[.\-][a-zA-Z0-9]+)*)?"
)


@dataclass(frozen=True)
class Refusal:
    failure: Literal["no-envelope", "bad-envelope", "version-unsupported"]
    message: str


def _valid_problem(problem: object) -> bool:
    return (
        isinstance(problem, dict)
        and problem.keys() == _PROBLEM_KEYS
        and isinstance(problem["code"], str)
        and isinstance(problem["message"], str)
        and (problem["fix"] is None or isinstance(problem["fix"], str))
    )


def _invalid_constant(constant: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {constant}")


def parse(stdout_text: str, exit_code: int) -> Envelope | Refusal:
    try:
        envelope = json.loads(stdout_text, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return Refusal("no-envelope", "TunnelHolder did not return a JSON result.")

    if (
        not isinstance(envelope, dict)
        or envelope.keys() != _ENVELOPE_KEYS
        or not isinstance(envelope["tunnelholder"], str)
        or not isinstance(envelope["command"], str)
        or envelope["ok"] is not (exit_code == 0)
        or not isinstance(envelope["data"], dict)
        or not isinstance(envelope["problems"], list)
        or not all(_valid_problem(problem) for problem in envelope["problems"])
        or (envelope["ok"] and envelope["problems"])
    ):
        return Refusal("bad-envelope", "TunnelHolder returned an invalid JSON result.")

    version = envelope["tunnelholder"]
    supported = ".".join(map(str, SUPPORTED_MINOR))
    match = _VERSION.fullmatch(version)
    if not match or match[1] != supported:
        return Refusal(
            "version-unsupported",
            f"TunnelHolder reported version {version!r}. "
            f"This GUI supports {supported}.x. "
            "Install matching versions of tunnelholder and tunnelholder-gui.",
        )
    return envelope
