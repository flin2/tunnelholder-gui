"""Build argument vectors for TunnelHolder and terminal handoffs."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

_NAME = re.compile(r"[a-z][a-z0-9-]*")


@dataclass(frozen=True)
class Invocation:
    name: str
    gui_argv: tuple[str, ...] | None
    terminal_argv: tuple[str, ...]
    read_only: bool
    json: bool


def _name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f"Invalid TunnelHolder name {value!r}")
    return value


def _command(
    name: str,
    *args: str,
    read_only: bool = False,
    json: bool = True,
    no_input: bool = False,
) -> Invocation:
    terminal_argv = (*name.split(), *args)
    gui_argv = terminal_argv
    if json:
        gui_argv += ("--json",)
    if no_input:
        gui_argv += ("--no-input",)
    return Invocation(name, gui_argv, terminal_argv, read_only, json)


def status() -> Invocation:
    return _command("status", read_only=True)


def check(names: Iterable[str] = (), no_login: bool = False) -> Invocation:
    if isinstance(names, str):
        names = (names,)
    args = tuple(_name(name) for name in names)
    if no_login:
        args += ("--no-login",)
    return _command("check", *args, read_only=True)


def doctor() -> Invocation:
    return _command("doctor", read_only=True)


def config_check() -> Invocation:
    return _command("config check", read_only=True)


def config_path() -> Invocation:
    return _command("config path", read_only=True)


def config_init() -> Invocation:
    return _command("config init", json=False)


def tunnel_up(name: str, holder: str, replace: bool = False) -> Invocation:
    args = (_name(name), "--on", _name(holder))
    if replace:
        args += ("--replace",)
    return _command("tunnel up", *args, no_input=True)


def tunnel_down(name: str, holder: str) -> Invocation:
    return _command("tunnel down", _name(name), "--on", _name(holder), no_input=True)


def holder_start(name: str) -> Invocation:
    return _command("holder start", _name(name))


def holder_update(name: str) -> Invocation:
    return _command("holder update", _name(name), json=False)


def holder_stop(name: str) -> Invocation:
    return _command("holder stop", _name(name))


def master_up(alias: str) -> Invocation:
    return _command("master up", _name(alias), no_input=True)


def master_down(alias: str) -> Invocation:
    return _command("master down", _name(alias))


def key_lock(name: str) -> Invocation:
    return _command("key lock", _name(name))


def key_unlock(name: str) -> Invocation:
    return Invocation("key unlock", None, ("key", "unlock", _name(name)), False, False)


def ssh(alias: str) -> Invocation:
    return Invocation("ssh", None, ("ssh", "--", _name(alias)), False, False)
