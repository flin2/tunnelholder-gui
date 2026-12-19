"""Status snapshots and explicit row changes."""

from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Any, Literal, TypeVar, get_args, get_origin

from .contract import Envelope

HolderKey = tuple[Literal["holder"], str]
TunnelKey = tuple[Literal["tunnel"], str, str]
RouteKey = tuple[Literal["route"], str]
KeyKey = tuple[Literal["key"], str]
RowKey = HolderKey | TunnelKey | RouteKey | KeyKey
HolderState = Literal["running", "stopped", "missing", "unreachable", "mismatch"]
TunnelState = Literal["up", "degraded", "down", "unknown"]
OverallState = Literal[
    "mismatch", "degraded", "holder-unreachable", "not-all-up", "all-up", "no-tunnels"
]


@dataclass(frozen=True)
class Holder:
    name: str
    kind: str
    state: HolderState
    version: str | None

    @property
    def key(self) -> HolderKey:
        return ("holder", self.name)


@dataclass(frozen=True)
class Tunnel:
    name: str
    kind: str
    holder: str
    state: TunnelState
    since: str | None

    @property
    def key(self) -> TunnelKey:
        return ("tunnel", self.name, self.holder)


@dataclass(frozen=True)
class Route:
    alias: str
    destination: str | None
    via: str
    connection: Literal["open", "closed"]
    age: int | None
    pid: int | None = None

    @property
    def key(self) -> RouteKey:
        return ("route", self.alias)


@dataclass(frozen=True)
class Key:
    name: str
    authorized: bool

    @property
    def key(self) -> KeyKey:
        return ("key", self.name)


class NoObservation(ValueError):
    """A valid status envelope containing only a failure report."""


@dataclass(frozen=True)
class Snapshot:
    holders: Mapping[str, Holder]
    tunnels: Mapping[tuple[str, str], Tunnel]
    routes: Mapping[str, Route]
    keys: Mapping[str, Key]
    version: str
    taken_at: float
    complete: bool
    problems: list[dict[str, Any]]
    generation: int

    @classmethod
    def from_envelope(
        cls, envelope: Envelope, taken_at: float, generation: int = 0
    ) -> "Snapshot":
        """Project a status envelope already validated by the runner."""
        if envelope["command"] != "status":
            raise ValueError("The result is for a command other than status.")
        complete = envelope["ok"]
        problems = envelope["problems"]
        if not complete and not any(
            p["code"] == "status-unavailable" for p in problems
        ):
            raise NoObservation("The status result contains no observation.")

        data = envelope["data"]
        return cls(
            holders=_index(data, "holders", Holder, lambda row: row.name),
            tunnels=_index(data, "tunnels", Tunnel, lambda row: (row.name, row.holder)),
            routes=_index(data, "routes", Route, lambda row: row.alias),
            keys=_index(data, "keys", Key, lambda row: row.name),
            version=envelope["tunnelholder"],
            taken_at=taken_at,
            complete=complete,
            problems=[problem.copy() for problem in problems],
            generation=generation,
        )


_Row = TypeVar("_Row", Holder, Tunnel, Route, Key)
_Identity = TypeVar("_Identity", str, tuple[str, str])


def _index(
    data: dict,
    group: str,
    row_type: type[_Row],
    identity: Callable[[_Row], _Identity],
) -> Mapping[_Identity, _Row]:
    rows = data.get(group)
    if not isinstance(rows, list):
        raise ValueError(f"Expected a list of {group}.")
    result = {}
    row_fields = fields(row_type)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"Expected an object in {group}.")
        values = {}
        for field in row_fields:
            value = row.get(field.name, field.default)
            if not _matches(value, field.type):
                raise ValueError(f"Invalid or missing {group}.{field.name}.")
            values[field.name] = value
        item = row_type(**values)
        index = identity(item)
        if index in result:
            raise ValueError(f"Duplicate row in {group}.")
        result[index] = item
    return MappingProxyType(result)


def _matches(value: object, annotation: Any) -> bool:
    if get_origin(annotation) is Literal:
        return value in get_args(annotation)
    # Exact JSON types keep a boolean from being accepted as an integer.
    return type(value) in (get_args(annotation) or (annotation,))


@dataclass(frozen=True)
class Change:
    kind: Literal["tunnel", "holder"]
    key: TunnelKey | HolderKey
    old: str
    new: str


def changes(
    before: Snapshot | None, after: Snapshot, suppressed: Set[RowKey] = frozenset()
) -> list[Change]:
    if before is None or before.generation != after.generation:
        return []

    result = []
    for identity, row in after.tunnels.items():
        old = before.tunnels.get(identity)
        if (
            row.key not in suppressed
            and old is not None
            and old.state == "up"
            and row.state in ("degraded", "down")
        ):
            result.append(Change("tunnel", row.key, old.state, row.state))
    for identity, row in after.holders.items():
        old = before.holders.get(identity)
        if (
            row.key not in suppressed
            and old is not None
            and old.state == "running"
            and row.state == "unreachable"
        ):
            result.append(Change("holder", row.key, old.state, row.state))
    return result


@dataclass(frozen=True)
class Overall:
    state: OverallState
    busy: bool


def overall(snapshot: Snapshot | None, busy: bool) -> Overall:
    if snapshot is None:
        return Overall("no-tunnels", busy)
    if any(row.state == "mismatch" for row in snapshot.holders.values()):
        return Overall("mismatch", busy)
    if any(row.state == "degraded" for row in snapshot.tunnels.values()):
        return Overall("degraded", busy)
    if any(row.state == "unreachable" for row in snapshot.holders.values()):
        return Overall("holder-unreachable", busy)
    if any(row.state != "up" for row in snapshot.tunnels.values()):
        return Overall("not-all-up", busy)
    return Overall("all-up" if snapshot.tunnels else "no-tunnels", busy)
