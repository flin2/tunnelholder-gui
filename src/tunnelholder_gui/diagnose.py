"""Project check and doctor envelopes for display."""

import re
from dataclasses import dataclass
from typing import Literal, TypedDict

from .contract import Envelope


class CheckRow(TypedDict):
    group: str
    subject: str
    result: Literal["ok", "fail", "skipped"]
    detail: str


class Problem(TypedDict):
    code: str
    message: str
    fix: str | None


@dataclass(frozen=True)
class Reason:
    message: str
    fix: str | None = None
    row: CheckRow | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class ProgramRow:
    name: str
    required: bool
    found: bool
    version: str | None
    minimum: str | None
    known_good: str | None
    install: str | None
    failing: bool


class Namespace(TypedDict):
    available: bool
    reason: str | None
    detail: str | None


@dataclass(frozen=True)
class PlaceRows:
    where: str
    system: str | None
    programs: tuple[ProgramRow, ...]
    namespace: Namespace | None


def pair_check(envelope: Envelope) -> list[tuple[CheckRow, Problem | None]]:
    """Pair each failing row with its problem in evaluation order."""
    problems = iter(envelope["problems"])
    return [
        (row, next(problems, None) if row["result"] == "fail" else None)
        for row in envelope["data"].get("checks", ())
    ]


def holder_reason(envelope: Envelope, holder: str) -> Reason:
    """Prefer the target holder's failure, then report the first failed check."""
    pairs = pair_check(envelope)
    if not pairs and envelope["problems"]:
        problem = envelope["problems"][0]
        return Reason(problem["message"], problem["fix"], problem=problem)
    fallback = Reason("No problem found.")
    for row, problem in pairs:
        if row["result"] != "fail":
            continue
        reason = Reason(
            problem["message"] if problem else row["detail"],
            problem["fix"] if problem else None,
            row,
            problem,
        )
        if row["group"] == "holders" and row["subject"] == holder:
            return reason
        if fallback.row is None:
            fallback = reason
    return fallback


def _version_parts(version: str) -> tuple[int, ...]:
    numeric = re.match(r"\d+(?:\.\d+)+", version)
    return tuple(map(int, numeric[0].split("."))) if numeric else ()


def _program(row: dict) -> ProgramRow:
    minimum = row["minimum"]
    failing = not row["found"] or (
        minimum is not None
        and _version_parts(row["version"] or "") < _version_parts(minimum)
    )
    return ProgramRow(
        name=row["name"],
        required=row["required"],
        found=row["found"],
        version=row["version"],
        minimum=minimum,
        known_good=row["known_good"],
        install=row["install"],
        failing=failing,
    )


def doctor_rows(envelope: Envelope) -> list[PlaceRows]:
    """Keep each program observation and its install advice under its place."""
    return [
        PlaceRows(
            where=place["where"],
            system=place["system"],
            programs=tuple(_program(row) for row in place["programs"]),
            namespace=place.get("namespace"),
        )
        for place in envelope["data"].get("places", ())
    ]
