from dataclasses import FrozenInstanceError

import pytest

from tunnelholder_gui import commands

_INVOCATIONS = [
    (commands.status(), "status", "status --json", True),
    (commands.check(), "check", "check --json", True),
    (commands.check(("vm", "cluster-vm")), "check", "check vm cluster-vm --json", True),
    (commands.check(no_login=True), "check", "check --no-login --json", True),
    (commands.check("vm", no_login=True), "check", "check vm --no-login --json", True),
    (commands.check(("vm",), True), "check", "check vm --no-login --json", True),
    (commands.doctor(), "doctor", "doctor --json", True),
    (commands.config_check(), "config check", "config check --json", True),
    (commands.config_path(), "config path", "config path --json", True),
    (commands.config_init(), "config init", "config init", False),
    (
        commands.tunnel_up("campus", "vm"),
        "tunnel up",
        "tunnel up campus --on vm --json --no-input",
        False,
    ),
    (
        commands.tunnel_up("campus", "office", replace=True),
        "tunnel up",
        "tunnel up campus --on office --replace --json --no-input",
        False,
    ),
    (
        commands.tunnel_down("campus", "office"),
        "tunnel down",
        "tunnel down campus --on office --json --no-input",
        False,
    ),
    (commands.holder_start("vm"), "holder start", "holder start vm --json", False),
    (commands.holder_update("vm"), "holder update", "holder update vm", False),
    (commands.holder_stop("vm"), "holder stop", "holder stop vm --json", False),
    (
        commands.master_up("cluster-vm"),
        "master up",
        "master up cluster-vm --json --no-input",
        False,
    ),
    (
        commands.master_down("cluster-vm"),
        "master down",
        "master down cluster-vm --json",
        False,
    ),
    (commands.key_lock("alice"), "key lock", "key lock alice --json", False),
]


@pytest.mark.parametrize("invocation,name,argv,read_only", _INVOCATIONS)
def test_command_table(invocation, name, argv, read_only):
    assert invocation.name == name
    assert invocation.gui_argv == tuple(argv.split())
    assert invocation.terminal_argv == tuple(
        argument
        for argument in argv.split()
        if argument not in {"--json", "--no-input"}
    )
    assert invocation.read_only == read_only
    assert invocation.json == ("--json" in argv.split())


@pytest.mark.parametrize(
    "invocation,name,argv",
    [
        (commands.key_unlock("alice"), "key unlock", ("key", "unlock", "alice")),
        (commands.ssh("cluster-vm"), "ssh", ("ssh", "--", "cluster-vm")),
    ],
)
def test_terminal_only(invocation, name, argv):
    assert invocation.name == name
    assert invocation.terminal_argv == argv
    assert invocation.gui_argv is None
    assert not invocation.json
    assert not invocation.read_only


def test_invocation_is_frozen_and_accepts_digits():
    invocation = commands.ssh("cluster-vm2")
    assert invocation.terminal_argv[-1] == "cluster-vm2"
    with pytest.raises(FrozenInstanceError):
        invocation.name = "status"


@pytest.mark.parametrize(
    "bad", ["Vm", "v m", "-vm", "vm;", "vm$", "v'm", 'v"m', "vm\n", ""]
)
def test_names_are_validated_in_every_argument(bad):
    builders = [
        (commands.check, (bad,)),
        (commands.check, (("vm", bad),)),
        (commands.tunnel_up, (bad, "vm")),
        (commands.tunnel_up, ("campus", bad)),
        (commands.tunnel_down, (bad, "vm")),
        (commands.tunnel_down, ("campus", bad)),
        (commands.holder_start, (bad,)),
        (commands.holder_update, (bad,)),
        (commands.holder_stop, (bad,)),
        (commands.master_up, (bad,)),
        (commands.master_down, (bad,)),
        (commands.key_lock, (bad,)),
        (commands.key_unlock, (bad,)),
        (commands.ssh, (bad,)),
    ]
    for build, args in builders:
        with pytest.raises(ValueError, match="Invalid TunnelHolder name"):
            build(*args)
