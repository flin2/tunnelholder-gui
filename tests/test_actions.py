import json
import shlex
import signal
from dataclasses import replace
from threading import Event, current_thread
from types import SimpleNamespace

import pytest
from fake_th.script import recorded_call
from PySide6.QtCore import QTimer

from tunnelholder_gui import commands, handoff
from tunnelholder_gui.actions import Actions, buttons
from tunnelholder_gui.diagnose import holder_reason
from tunnelholder_gui.model import Snapshot
from tunnelholder_gui.poller import Poller
from tunnelholder_gui.runner import Runner

_TIMEOUT = 8000
_LAB_VM = ("tunnel", "lab", "vm")
_CAMPUS_VM = ("tunnel", "campus", "vm")
_CAMPUS_OFFICE = ("tunnel", "campus", "office")
_VM = ("holder", "vm")
_CLUSTER = ("route", "cluster")
_ALICE = ("key", "alice")


def _status(case, index=0):
    envelope = json.loads(recorded_call(case, index)["stdout"])
    return Snapshot.from_envelope(envelope, 0)


@pytest.mark.parametrize(
    ("kind", "holder_kind", "holder_state", "state", "labels", "note"),
    [
        ("anyconnect", "lima", "running", "up", ("Reconnect", "Disconnect"), None),
        ("anyconnect", "ssh", "running", "degraded", ("Reconnect", "Disconnect"), None),
        ("globalprotect", "local", "running", "down", ("Connect",), None),
        ("globalprotect", "ssh", "running", "up", ("Reconnect", "Disconnect"), None),
        ("tailscale", "lima", "running", "up", ("Disconnect",), None),
        ("tailscale", "lima", "running", "degraded", ("Disconnect",), None),
        ("tailscale", "lima", "running", "down", ("Connect",), None),
        ("tailscale", "ssh", "running", "up", (), "managed on the holder"),
        ("tailscale", "local", "running", "down", (), "managed on the holder"),
        ("tailscale", "ssh", "unreachable", "unknown", (), "status unavailable"),
        ("anyconnect", "lima", "running", "unknown", (), "status unavailable"),
        ("anyconnect", "lima", "stopped", "up", (), "status unavailable"),
        ("openvpn", "local", "running", "up", (), "not supported by this version"),
    ],
)
def test_tunnel_controls(kind, holder_kind, holder_state, state, labels, note):
    sample = _status("status-campus-up")
    tunnel = replace(sample.tunnels["campus", "vm"], kind=kind, state=state)
    holder = replace(sample.holders["vm"], kind=holder_kind, state=holder_state)
    snapshot = replace(
        sample, holders={"vm": holder}, tunnels={("campus", "vm"): tunnel}
    )
    controls = buttons(snapshot)[_CAMPUS_VM]
    assert tuple(button.label for button in controls.buttons) == labels
    assert controls.note == note
    assert [button.id for button in controls.buttons if button.emphasized] == (
        ["reconnect"] if state == "degraded" and "Reconnect" in labels else []
    )


def test_holder_route_and_key_controls():
    running = _status("status-campus-up")
    stopped = _status("status-vm-stopped")
    unavailable = _status("status-unavailable")
    assert [button.label for button in buttons(running)[_VM].buttons] == ["Stop"]
    assert [button.label for button in buttons(stopped)[_VM].buttons] == [
        "Start",
        "Why?",
    ]
    office = buttons(unavailable)["holder", "office"]
    assert office.note == "status unavailable"
    assert [button.label for button in office.buttons] == ["Why?"]
    lab = _status("status-tailscale-ssh")
    assert not buttons(lab)["holder", "lab"].buttons

    routes = buttons(_status("status-routes"))
    assert [
        (button.label, button.terminal_only) for button in routes[_CLUSTER].buttons
    ] == [
        ("Close", False),
        ("SSH in terminal", True),
        ("Copy alias", False),
    ]
    assert routes["route", "vm"].buttons[0].label == "Open"

    (unlock,) = buttons(_status("status-keys", 0))[_ALICE].buttons
    (lock,) = buttons(_status("status-keys", 1))[_ALICE].buttons
    assert (unlock.label, unlock.terminal_only) == ("Unlock in terminal", True)
    assert (lock.label, lock.terminal_only) == ("Lock", False)


@pytest.fixture
def system(fake_th, qtbot, tmp_path):
    resources = []

    def make(*steps, terminal=None):
        program, log = fake_th(*steps)
        runner = Runner(program)
        poller = Poller(runner, interval=3600, heartbeat=3600)
        config = tmp_path / "config files" / "config.toml"
        actions = Actions(runner, poller, lambda: config, lambda: terminal)
        resources.append((poller, runner))
        assert not actions.targets_valid()
        with qtbot.waitSignal(poller.polled, timeout=_TIMEOUT) as result:
            poller.request("window opened")
        assert not result.args[1]
        assert actions.targets_valid()
        return SimpleNamespace(
            actions=actions, poller=poller, runner=runner, log=log, config=config
        )

    yield make
    for poller, runner in resources:
        poller.shutdown()
        assert runner.shutdown(grace=5)


def _argv(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


@pytest.mark.parametrize(
    ("state", "button_id", "key", "case", "index", "invocation"),
    [
        (
            "down",
            "up",
            _CAMPUS_VM,
            "tunnel-vm-no-input",
            0,
            commands.tunnel_up("campus", "vm"),
        ),
        (
            "degraded",
            "reconnect",
            _CAMPUS_VM,
            "tunnel-vm-no-input",
            1,
            commands.tunnel_up("campus", "vm", replace=True),
        ),
        (
            "up",
            "down",
            _CAMPUS_VM,
            "tunnel-vm-no-input",
            2,
            commands.tunnel_down("campus", "vm"),
        ),
        ("up", "stop", _VM, "holder-stop", 0, commands.holder_stop("vm")),
    ],
)
def test_exact_action_and_post_action_poll(
    system, qtbot, state, button_id, key, case, index, invocation
):
    before = recorded_call(f"status-campus-{state}")
    after = recorded_call("status-campus-down")
    app = system(before, recorded_call(case, index), after)
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT) as post_action:
        with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
            assert app.actions.run(key, button_id)
            assert app.actions.busy(key)
        assert app.actions.refresh_pending(_CAMPUS_VM)
    assert not app.actions.refresh_pending(_CAMPUS_VM)
    assert not app.actions.busy(key)
    key_reported, button_reported, result, offer = finished.args
    assert (key_reported, button_reported) == (key, button_id)
    assert result.ok and result.invocation == invocation and offer is None
    assert _argv(app.log) == [before["argv"], list(invocation.gui_argv), after["argv"]]
    assert post_action.args[0].tunnels["campus", "vm"].state == "down"
    assert not post_action.args[1]


def _shared_tailscale(state):
    status = recorded_call(f"status-campus-{state}")
    envelope = json.loads(status["stdout"])
    vpn, lab = envelope["data"]["tunnels"]
    vpn["name"] = "cluster"
    lab["state"] = state
    envelope["data"]["tunnels"].append(dict(lab, name="campus"))
    status["stdout"] = json.dumps(envelope)
    return status


def test_disconnect_mutes_only_the_shared_tailscale_daemon(system, qtbot):
    down = recorded_call("tunnel-vm-no-input", 2)
    app = system(_shared_tailscale("up"), down, _shared_tailscale("down"))
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT) as poll:
        with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as done:
            assert app.actions.run(_CAMPUS_VM, "down")
        assert done.args[2].ok
        assert app.actions.refresh_pending(_LAB_VM)
        assert not app.actions.refresh_pending(("tunnel", "cluster", "vm"))
    assert not app.actions.refresh_pending(_LAB_VM)
    assert [change.key for change in poll.args[1]] == [("tunnel", "cluster", "vm")]
    assert _argv(app.log)[1] == down["argv"]


def test_tailscale_retry_mutes_both_names_in_the_burst(system, qtbot, monkeypatch):
    down = recorded_call("tunnel-vm-no-input", 2, wait_signal=True)
    up = _shared_tailscale("up")
    app = system(up, down, up, _shared_tailscale("down"))
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as done:
            assert app.actions.run(_CAMPUS_VM, "down")
            qtbot.waitUntil(lambda: down["argv"] in _argv(app.log), timeout=_TIMEOUT)
            app.actions.cancel(_CAMPUS_VM)
    monkeypatch.setattr(handoff, "launch", lambda command, terminal: None)
    with qtbot.waitSignal(app.actions.handoff_finished, timeout=_TIMEOUT):
        assert app.actions.run_in_terminal(_CAMPUS_VM, "down", offer=done.args[3])
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT) as poll:
        app.poller.request("refresh")
    assert [change.key for change in poll.args[1]] == [("tunnel", "cluster", "vm")]


def test_two_holder_rows_act_independently(system, qtbot):
    status = recorded_call("status-campus-two-holders", repeat=True)
    office = recorded_call("tunnel-office-down-no-input", delay=0.3)
    vm = recorded_call("tunnel-vm-no-input", 1)
    app = system(status, office, vm)
    finished = []
    app.actions.finished.connect(lambda *args: finished.append(args))
    assert app.actions.run(_CAMPUS_OFFICE, "down")
    assert app.actions.busy(_CAMPUS_OFFICE)
    assert not app.actions.busy(_CAMPUS_VM)
    assert app.actions.run(_CAMPUS_OFFICE, "down") is None
    assert app.actions.run(_CAMPUS_VM, "reconnect")
    qtbot.waitUntil(lambda: len(finished) == 2, timeout=_TIMEOUT)
    assert {
        key: result.envelope["data"]["holder"] for key, _, result, _ in finished
    } == {
        _CAMPUS_OFFICE: "office",
        _CAMPUS_VM: "vm",
    }
    assert _argv(app.log).count(office["argv"]) == 1
    assert _argv(app.log).count(vm["argv"]) == 1


def test_state_refresh_does_not_invert_stale_control(system, qtbot):
    app = system(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", repeat=True),
        recorded_call("tunnel-vm-no-input", 0),
    )
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        app.poller.request("window refresh")
    assert app.actions.run(_CAMPUS_VM, "down", generation=0) is None
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as current:
        assert app.actions.run(_CAMPUS_VM, "up", generation=0)
    assert current.args[2].ok


def test_disconnect_waits_for_a_poll_started_after_completion(system, qtbot):
    status = recorded_call("status-campus-up")
    app = system(
        status,
        recorded_call("status-campus-up", delay=0.8),
        recorded_call("tunnel-vm-no-input", 2),
        recorded_call("status-campus-down", repeat=True),
        recorded_call("tunnel-vm-no-input", 0),
    )
    actions = app.actions
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT) as old:
        app.poller.request("refresh")
        qtbot.waitUntil(
            lambda: _argv(app.log).count(status["argv"]) == 2, timeout=_TIMEOUT
        )
        with qtbot.waitSignal(actions.finished, timeout=_TIMEOUT) as done:
            assert actions.run(_CAMPUS_VM, "down")
        assert done.args[2].ok
        assert not actions.busy(_CAMPUS_VM) and not actions.cancellable(_CAMPUS_VM)
        assert actions.run(_CAMPUS_VM, "reconnect", generation=0) is None
        assert actions.refresh_pending(_CAMPUS_VM)
        assert not actions.refresh_pending(_VM)
        assert actions.copy_alias(("route", "vm")) == "vm"
    assert old.args[0].tunnels["campus", "vm"].state == "up"
    assert actions.run(_CAMPUS_VM, "reconnect", generation=0) is None
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        pass
    assert not actions.refresh_pending(_CAMPUS_VM)
    with qtbot.waitSignal(actions.finished, timeout=_TIMEOUT):
        assert actions.run(_CAMPUS_VM, "up", generation=0)


def test_cancelled_reconnect_offer_expires_when_tunnel_goes_down(system, qtbot):
    reconnect = recorded_call("tunnel-vm-no-input", 1, wait_signal=True)
    app = system(
        recorded_call("status-campus-up"),
        reconnect,
        recorded_call("status-campus-down"),
        recorded_call("status-campus-up"),
    )
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
            assert app.actions.run(_CAMPUS_VM, "reconnect")
            qtbot.waitUntil(
                lambda: reconnect["argv"] in _argv(app.log), timeout=_TIMEOUT
            )
            app.actions.cancel(_CAMPUS_VM)
    offer = finished.args[3]
    assert offer is not None
    assert not app.actions.run_in_terminal(_CAMPUS_VM, "reconnect", offer=offer)
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        app.poller.request("refresh")
    assert not app.actions.run_in_terminal(_CAMPUS_VM, "reconnect", offer=offer)


def test_why_preserves_drop_notifications(system, qtbot):
    app = system(
        recorded_call("status-vm-stopped"),
        recorded_call("check-holder-why", wait_signal=True),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", repeat=True),
    )
    assert app.actions.run(_VM, "why")
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
        app.poller.request("refresh")
    with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT) as drop:
        app.poller.request("refresh")
    assert [change.key for change in drop.args[1]] == [_CAMPUS_VM]
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT):
        app.actions.cancel(_VM)


def test_why_checks_the_holder_without_terminal_retry(system, qtbot):
    app = system(
        recorded_call("status-vm-stopped", repeat=True),
        recorded_call("check-holder-why"),
    )
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(_VM, "why")
    key, button_id, result, offer = finished.args
    assert (key, button_id) == (_VM, "why")
    assert not result.ok and offer is None
    reason = holder_reason(result.envelope, "vm")
    assert reason.row["subject"] == "vm"
    assert reason.fix == "th holder start vm"
    assert not app.actions.run_in_terminal(_VM, "why")
    assert ["check", "vm", "--no-login", "--json"] in _argv(app.log)


def test_open_route_and_copy_alias(system, qtbot):
    status = recorded_call("master-up-no-input", 0, repeat=True)
    app = system(status, recorded_call("master-up-no-input", 1))
    assert app.actions.copy_alias(_CLUSTER) == "cluster"
    assert app.actions.run(_CLUSTER, "copy-alias") is None
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(_CLUSTER, "open")
    assert finished.args[2].ok
    assert finished.args[2].envelope["data"]["routes"] == [
        {"alias": "cluster", "result": "opened"}
    ]


def test_master_jump_failure_stays_bound_to_the_open_button(system, qtbot):
    app = system(
        recorded_call("master-up-no-input", repeat=True),
        recorded_call("master-jump-no-input"),
    )
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(_CLUSTER, "open")
    key, button_id, result, offer = finished.args
    assert (key, button_id) == (_CLUSTER, "open")
    assert result.envelope["data"]["routes"] == [
        {"alias": "cluster", "result": "failed"}
    ]
    assert offer.terminal_argv == ("master", "up", "cluster")
    assert not app.actions.run_in_terminal(_CLUSTER, "ssh", offer=offer)
    with qtbot.waitSignal(app.actions.handoff_finished, timeout=_TIMEOUT) as ssh:
        assert app.actions.run_in_terminal(_CLUSTER, "ssh", generation=0)
    assert ssh.args == [_CLUSTER, "ssh", "ssh -- cluster"]


@pytest.mark.parametrize(
    ("status", "index", "key", "button_id", "action"),
    [
        ("status-vm-stopped", 0, _VM, "start", "holder-start"),
        ("status-routes", 0, _CLUSTER, "close", "master-down"),
        ("status-keys", 1, _ALICE, "lock", "key-lock"),
    ],
)
def test_other_mutating_buttons(system, qtbot, status, index, key, button_id, action):
    app = system(recorded_call(status, index, repeat=True), recorded_call(action))
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(key, button_id)
    assert finished.args[2].ok
    assert recorded_call(action)["argv"] in _argv(app.log)


def test_cancel_reaches_running_group(system, qtbot):
    action = recorded_call(
        "tunnel-vm-no-input", stderr=["Signing in to campus"], wait_signal=True
    )
    app = system(recorded_call("status-campus-down", repeat=True), action)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        run = app.actions.run(_CAMPUS_VM, "up")
        assert app.actions.cancellable(_CAMPUS_VM)
        with qtbot.waitSignal(run.stderr_line, timeout=_TIMEOUT):
            pass
        app.actions.cancel(_CAMPUS_VM)
    assert finished.args[2].failure == "cancelled"
    assert not app.actions.cancellable(_CAMPUS_VM)
    assert any(entry.get("signal") == signal.SIGTERM for entry in app.log())


@pytest.mark.parametrize(
    ("failure", "exit_code", "stderr"),
    [
        ("version-unsupported", 0, []),
        ("not-installed", 1, ["No module named tunnelholder"]),
    ],
)
def test_unfixable_action_failure_has_no_terminal_offer(
    system, qtbot, failure, exit_code, stderr
):
    action = recorded_call("tunnel-vm-no-input", exit=exit_code, stderr=stderr)
    envelope = json.loads(action["stdout"])
    envelope["tunnelholder"] = "99.0.0"
    action["stdout"] = json.dumps(envelope)
    app = system(recorded_call("status-campus-down", repeat=True), action)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(_CAMPUS_VM, "up")
    assert finished.args[2].failure == failure
    assert finished.args[3] is None
    assert not app.actions.run_in_terminal(_CAMPUS_VM, "up")


def test_office_failure_offer_survives_validation_and_copies_exact_command(
    system, qtbot
):
    status = recorded_call("tunnel-office-sudo-no-input", repeat=True)
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    validation = recorded_call("config-check-passing")
    app = system(status, failure, validation)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        assert app.actions.run(_CAMPUS_OFFICE, "up")
    key, button_id, result, offer = finished.args
    assert (key, button_id) == (_CAMPUS_OFFICE, "up")
    assert not result.ok and offer is result.invocation
    assert offer.terminal_argv == ("tunnel", "up", "campus", "--on", "office")
    assert not app.actions.run_in_terminal(_CAMPUS_OFFICE, "down", offer=offer)
    with qtbot.waitSignal(
        app.runner.start(commands.config_check()).finished, timeout=_TIMEOUT
    ) as checked:
        pass
    assert checked.args[0].ok and app.poller.generation == 0
    assert app.actions.targets_valid()
    with qtbot.waitSignal(
        app.actions.handoff_finished, timeout=_TIMEOUT
    ) as unavailable:
        assert app.actions.run_in_terminal(_CAMPUS_OFFICE, "up", offer=offer)
    key, button_id, text = unavailable.args
    assert (key, button_id) == (_CAMPUS_OFFICE, "up")
    assert shlex.split(text) == handoff.terminal_command(
        commands.tunnel_up("campus", "office"), app.config
    )


def test_configuration_change_gates_old_poll_offer_and_control(system, qtbot):
    old = recorded_call("tunnel-office-sudo-no-input", delay=0.8)
    fresh = recorded_call("tunnel-office-sudo-no-input", delay=0.15, repeat=True)
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    app = system(
        recorded_call("tunnel-office-sudo-no-input"), old, fresh, failure, failure
    )
    observations = []
    validity = []

    def observe(snapshot, _changes):
        observations.append((snapshot.generation, app.actions.targets_valid()))
        if snapshot.generation == 0:
            assert app.actions.run(_CAMPUS_OFFICE, "up") is None

    app.poller.polled.connect(observe)
    app.actions.targets_changed.connect(validity.append)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as failed:
        assert app.actions.run(_CAMPUS_OFFICE, "up", generation=0)
    offer = failed.args[3]
    qtbot.waitUntil(lambda: _argv(app.log).count(old["argv"]) == 2, timeout=_TIMEOUT)
    app.actions.config_changed()
    assert not app.actions.targets_valid()
    assert not app.actions.run_in_terminal(_CAMPUS_OFFICE, "up", offer=offer)
    assert app.actions.run(_CAMPUS_OFFICE, "up") is None
    qtbot.waitUntil(lambda: len(observations) == 2, timeout=_TIMEOUT)
    assert observations == [(0, False), (1, True)]
    assert validity == [False, True]
    assert not app.actions.run_in_terminal(_CAMPUS_OFFICE, "up", offer=offer)
    assert app.actions.run(_CAMPUS_OFFICE, "up", generation=0) is None
    assert _argv(app.log).count(failure["argv"]) == 1
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as new_failure:
        assert app.actions.run(_CAMPUS_OFFICE, "up", generation=1)
    assert new_failure.args[3] == offer
    assert new_failure.args[3] is not offer
    assert not app.actions.run_in_terminal(_CAMPUS_OFFICE, "up", offer=offer)


def test_queued_save_cancels_action_before_process_start(system, qtbot):
    action = recorded_call("tunnel-vm-no-input", 2)
    app = system(recorded_call("status-campus-up", repeat=True), action)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as finished:
        QTimer.singleShot(0, app.actions.config_changed)
        assert app.actions.run(_CAMPUS_VM, "down")
    assert finished.args[2].failure == "cancelled"
    assert finished.args[3] is None
    assert action["argv"] not in _argv(app.log)


def test_action_finishing_after_config_change_has_no_offer_or_release(
    system, qtbot, monkeypatch
):
    status = recorded_call("tunnel-office-sudo-no-input", repeat=True)
    failure = recorded_call("tunnel-office-sudo-no-input", 1, delay=0.8)
    app = system(status, failure)
    releases = []
    monkeypatch.setattr(app.poller, "release", releases.append)
    with qtbot.waitSignal(app.actions.finished, timeout=_TIMEOUT) as old_action:
        assert app.actions.run(_CAMPUS_OFFICE, "up")
        qtbot.waitUntil(lambda: failure["argv"] in _argv(app.log), timeout=_TIMEOUT)
        with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
            app.actions.config_changed()
    assert app.poller.generation == 1 and app.actions.targets_valid()
    assert not old_action.args[2].ok
    assert old_action.args[3] is None
    assert not releases
    assert not app.actions.busy(_CAMPUS_OFFICE)


@pytest.mark.parametrize("config_changes", [False, True])
def test_unlock_handoff_is_off_thread_and_bursts_only_for_current_target(
    system, qtbot, monkeypatch, config_changes
):
    status = recorded_call("status-keys", repeat=True)
    terminal = handoff.Terminal("Terminal", ("osascript",), ("return",))
    app = system(status, terminal=terminal)
    entered = Event()
    release = Event()
    launches = []
    bursts = []
    completion = []
    controller_thread = current_thread()

    def launch(command, chosen):
        launches.append((command, chosen, current_thread()))
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(handoff, "launch", launch)
    monkeypatch.setattr(app.poller, "burst", lambda *, keys: bursts.append(keys))
    app.actions.handoff_finished.connect(lambda *args: completion.append(args))
    try:
        assert app.actions.run(_ALICE, "unlock") is None
        assert app.actions.run_in_terminal(_ALICE, "unlock")
        qtbot.waitUntil(entered.is_set, timeout=_TIMEOUT)
        assert app.actions.busy(_ALICE)
        assert not app.actions.run_in_terminal(_ALICE, "unlock")
        if config_changes:
            with qtbot.waitSignal(app.poller.polled, timeout=_TIMEOUT):
                app.actions.config_changed()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not app.actions.busy(_ALICE), timeout=_TIMEOUT)
    command, chosen, worker_thread = launches[0]
    assert chosen == terminal and worker_thread is not controller_thread
    assert command == handoff.terminal_command(commands.key_unlock("alice"), app.config)
    assert bursts == ([] if config_changes else [(_ALICE,)])
    assert completion == ([] if config_changes else [(_ALICE, "unlock", None)])
