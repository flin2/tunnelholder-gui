import errno
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from fake_th.script import recorded_call
from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QToolButton,
    QWidget,
)

from tunnelholder_gui import commands, handoff
from tunnelholder_gui.actions import buttons
from tunnelholder_gui.ui.window import Window

from .confirmation import (
    confirm_button,
    confirm_disconnect,
    connection_prompt,
    hold_poll_result,
)

_TIMEOUT = 10000
_OFFICE = ("tunnel", "campus", "office")
_VM = ("tunnel", "campus", "vm")


def _calls(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


def _button(parent, text):
    return next(
        button
        for button in parent.findChildren(QPushButton)
        if button.text() == text and button.isEnabled()
    )


def _row(window, key):
    row = window.findChild(QWidget, "row:" + ":".join(key))
    assert row is not None
    return row


def _control(row, action):
    return next(
        button
        for button in row.findChildren(QPushButton)
        if button.property("rowControl") == action and not button.isHidden()
    )


def _text(parent):
    return "\n".join(label.text() for label in parent.findChildren(QLabel))


@pytest.fixture
def start(qtbot, fake_th, tmp_path):
    opened = []

    def make(*steps):
        config = tmp_path / ".config/tunnelholder/config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.touch()
        program, log = fake_th(recorded_call("config-path-existing"), *steps)
        window = Window(program=program)
        opened.append(window)
        window.show()
        return window, log

    yield make
    for window in opened:
        window.poller.shutdown()
        assert window.runner.shutdown(grace=5)
        if not window._shutdown_complete:
            with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                window.request_quit()


_STATUS = sorted(
    path.stem
    for path in (Path(__file__).resolve().parents[1] / "fake_th/recordings").glob(
        "status-*.json"
    )
    if path.stem != "status-missing-config"
)


@pytest.mark.parametrize(
    ("scenario", "index"),
    [(name, 0) for name in _STATUS] + [("status-keys", 1)],
)
def test_status_recordings_match_core_controls(start, qtbot, scenario, index):
    window, _ = start(recorded_call(scenario, index))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    snapshot = window.latest_snapshot
    assert snapshot is not None
    for key, expected in buttons(snapshot).items():
        row = _row(window, key)
        controls = [
            item
            for item in row.findChildren(QPushButton)
            if item.property("rowControl")
        ]
        assert [(item.property("rowControl"), item.text()) for item in controls] == [
            (item.id, "" if item.id == "why" else item.label)
            for item in sorted(expected.buttons, key=lambda item: item.id != "why")
        ]
        assert all(item.isEnabled() for item in controls)
        assert row.findChild(QLabel, "state").text()
        if expected.note:
            assert expected.note in _text(row).lower()
    assert not any(
        field.echoMode()
        in (QLineEdit.EchoMode.Password, QLineEdit.EchoMode.PasswordEchoOnEdit)
        for field in window.findChildren(QLineEdit)
    )


def test_disconnect_targets_office_and_both_runs_survive_grouping(start, qtbot):
    office_call = recorded_call(
        "tunnel-office-down-no-input",
        wait_signal=True,
        stderr=["Waiting for office"],
    )
    vm_call = recorded_call("tunnel-vm-no-input", 1, wait_signal=True)
    window, log = start(
        recorded_call("status-campus-two-holders", repeat=True),
        office_call,
        vm_call,
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    office, vm = _row(window, _OFFICE), _row(window, _VM)
    _control(office, "down").click()
    assert office.property("selected")
    prompt = connection_prompt(qtbot, window)
    window.findChild(QWidget, "group:holder:office").findChild(QToolButton).click()
    assert office.isHidden()
    _control(vm, "down").click()
    assert connection_prompt(qtbot, window) is prompt
    assert office.isVisible() and office.property("selected")
    assert not vm.property("selected")
    confirm_disconnect(qtbot, window)
    qtbot.waitUntil(lambda: office_call["argv"] in _calls(log), timeout=_TIMEOUT)
    assert window.actions.busy(_OFFICE) and not window.actions.busy(_VM)
    assert _control(vm, "down").isEnabled()
    _control(vm, "reconnect").click()
    assert vm.property("selected") and not office.property("selected")
    qtbot.waitUntil(lambda: vm_call["argv"] in _calls(log), timeout=_TIMEOUT)
    assert window.actions.busy(_OFFICE) and window.actions.busy(_VM)
    assert "Waiting for office" in window.log.view.toPlainText()
    _button(window, "List").click()
    assert _row(window, _OFFICE) is office
    assert _control(office, "cancel").isEnabled()
    _button(window, "Holder").click()
    assert _control(vm, "cancel").isEnabled()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
        _control(office, "cancel").click()
    assert finished.args[0] == _OFFICE
    assert finished.args[2].failure == "cancelled"
    assert window.actions.busy(_VM)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _control(vm, "cancel").click()
    assert office_call["argv"] == [
        "tunnel",
        "down",
        "campus",
        "--on",
        "office",
        "--json",
        "--no-input",
    ]


@pytest.mark.parametrize("decline", ["return", "escape", "close", "keep"])
def test_declining_disconnect_does_not_dispatch(start, qtbot, decline):
    status = recorded_call("status-campus-two-holders")
    window, log = start(status)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    _control(_row(window, _OFFICE), "down").click()
    prompt = connection_prompt(qtbot, window)
    assert prompt.text() == 'Disconnect "campus" on "office"?'
    assert prompt.textFormat() == Qt.TextFormat.PlainText
    assert prompt.defaultButton() is prompt.escapeButton()
    assert prompt.defaultButton().text() == "Keep connected"
    assert not prompt.isModal()
    _control(_row(window, _VM), "down").click()
    assert connection_prompt(qtbot, window) is prompt
    assert _row(window, _OFFICE).property("selected")
    assert not _row(window, _VM).property("selected")

    with qtbot.waitSignal(prompt.finished, timeout=_TIMEOUT):
        if decline == "return":
            qtbot.keyClick(prompt, Qt.Key.Key_Return)
        elif decline == "escape":
            qtbot.keyClick(prompt, Qt.Key.Key_Escape)
        elif decline == "close":
            prompt.close()
        else:
            prompt.defaultButton().click()

    assert not prompt.isVisible()
    assert not window.actions.busy(_OFFICE) and not window.actions.busy(_VM)
    assert _calls(log)[1:] == [status["argv"]]


def test_disconnect_reveals_pending_ssh_close(start, qtbot):
    status = _mixed_status()
    envelope = json.loads(status["stdout"])
    envelope["data"]["tunnels"][0]["state"] = "up"
    status["stdout"] = json.dumps(envelope)
    window, log = start(status)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, "Connections").click()
    cluster = _row(window, ("route", "cluster"))
    _control(cluster, "close").click()
    prompt = connection_prompt(qtbot, window, "closeConnectionPrompt")
    _button(window, "Tunnels").click()
    vm = _row(window, _VM)
    _control(vm, "down").click()
    assert connection_prompt(qtbot, window, "closeConnectionPrompt") is prompt
    assert cluster.isVisible() and cluster.property("selected")
    assert not vm.property("selected")
    prompt.reject()
    assert _calls(log)[1:] == [status["argv"]]


@pytest.mark.parametrize("change", ["restart", "remove", "holder", "failed-poll"])
def test_poll_retires_stale_disconnect(start, qtbot, change):
    initial = recorded_call("status-campus-two-holders")
    envelope = json.loads(initial["stdout"])
    data = envelope["data"]
    office = next(t for t in data["tunnels"] if t["holder"] == "office")
    if change == "restart":
        office["since"] = "2026-12-18T08:00:00+00:00"
    elif change == "remove":
        data["tunnels"].remove(office)
    elif change == "holder":
        next(h for h in data["holders"] if h["name"] == "office")["kind"] = "local"
    refreshed = (
        recorded_call("status-missing-config")
        if change == "failed-poll"
        else {**initial, "stdout": json.dumps(envelope)}
    )
    window, log = start(initial, refreshed)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _control(_row(window, _OFFICE), "down").click()
    prompt = connection_prompt(qtbot, window)
    confirm = confirm_button(prompt)
    with qtbot.waitSignal(prompt.finished, timeout=_TIMEOUT):
        window.poller.request("timer")

    assert not prompt.isVisible()
    confirm.click()
    assert not window.actions.busy(_OFFICE)
    assert _calls(log)[1:] == [initial["argv"], refreshed["argv"]]


def _failed_action(success):
    envelope = json.loads(success["stdout"])
    envelope.update(
        ok=False,
        data={},
        problems=[{"code": "holder-action", "message": "Sudo failed.", "fix": None}],
    )
    return {
        **success,
        "exit": 1,
        "stdout": json.dumps(envelope),
        "stderr": ["Sudo failed."],
    }


@pytest.mark.parametrize(
    ("status", "command", "key", "operation", "prompt_name"),
    [
        (
            "status-campus-two-holders",
            "tunnel-office-down-no-input",
            _OFFICE,
            "down",
            "disconnectPrompt",
        ),
        (
            "status-routes",
            "master-down",
            ("route", "cluster"),
            "close",
            "closeConnectionPrompt",
        ),
    ],
)
def test_timeout_blocks_connection_action_and_retry(
    start, qtbot, status, command, key, operation, prompt_name
):
    failed = _failed_action(recorded_call(command))
    window, log = start(
        recorded_call(status),
        failed,
        recorded_call(status),
        recorded_call(status, wait_signal=True),
        recorded_call(status),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = _row(window, key)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _control(row, operation).click()
        confirm_button(connection_prompt(qtbot, window, prompt_name)).click()
    retry = _button(row, "Run in terminal")
    retry.click()
    prompt = connection_prompt(qtbot, window, prompt_name)
    window.runner._runner._read_timeout = 1.5
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        window.poller.request("timer")
    assert not prompt.isVisible()
    assert not retry.isEnabled()
    assert not _control(row, operation).isEnabled()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.poller.request("timer")
    assert retry.isEnabled() and _control(row, operation).isEnabled()
    assert _calls(log).count(failed["argv"]) == 1


@pytest.mark.parametrize("retry", ["terminal", "refresh"])
@pytest.mark.parametrize("kind", ["tunnel", "route"])
def test_terminal_retry_requires_its_own_confirmation(
    start, qtbot, monkeypatch, retry, kind
):
    if kind == "tunnel":
        key, operation = _OFFICE, "down"
        status, command = "status-campus-two-holders", "tunnel-office-down-no-input"
        prompt_name = "disconnectPrompt"
        question = 'Disconnect "campus" on "office"?'
    else:
        key, operation = ("route", "cluster"), "close"
        status, command = "status-routes", "master-down"
        prompt_name = "closeConnectionPrompt"
        question = 'Close the shared SSH connection "cluster"?'
    action = recorded_call(command)
    failed = _failed_action(action)
    terminal_argv = action["argv"][: action["argv"].index("--json")]
    window, log = start(
        recorded_call(status, repeat=True), failed, {**action, "argv": terminal_argv}
    )
    handoffs = []

    def launch(command, _terminal):
        env = {**os.environ, "TUNNELHOLDER_CONFIG": command[1].split("=", 1)[1]}
        replay = subprocess.run(
            [*window.runner._runner._program, *command[-len(terminal_argv) :]],
            env=env,
            capture_output=True,
            timeout=5,
            check=False,
        )
        handoffs.append((command, replay.returncode))

    monkeypatch.setattr(handoff, "launch", launch)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    if kind == "route":
        _button(window, "Connections").click()
    row = _row(window, key)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            _control(row, operation).click()
            confirm_button(connection_prompt(qtbot, window, prompt_name)).click()

    button = _button(row, "Run in terminal")
    button.click()
    prompt = connection_prompt(qtbot, window, prompt_name)
    assert prompt.text().splitlines()[0] == question
    prompt.escapeButton().click()
    assert button.isEnabled() and "Action failed" in _text(row)
    assert not handoffs

    button.click()
    prompt = connection_prompt(qtbot, window, prompt_name)
    confirm = confirm_button(prompt)
    if retry == "terminal":
        with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
            confirm.click()
        [(command, exit_code)] = handoffs
        assert command[-len(terminal_argv) :] == terminal_argv and exit_code == 0
        assert any(
            entry.get("argv") == terminal_argv and entry["config"] == window.config_path
            for entry in log()
        )
    else:
        with qtbot.waitSignal(prompt.finished, timeout=_TIMEOUT):
            _button(window, "Refresh").click()
        confirm.click()
        assert not handoffs and terminal_argv not in _calls(log)

    assert not any(
        button.text() == "Run in terminal" and button.isEnabled()
        for button in row.findChildren(QPushButton)
    )
    assert "Action failed" not in [
        label.text() for label in row.findChildren(QLabel) if label.isVisible()
    ]
    assert _calls(log).count(action["argv"]) == 1
    assert "Sudo failed." in window.log.view.toPlainText()


@pytest.mark.parametrize("next_action", ["disconnect", "check"])
def test_next_action_clears_failure_preserving_why_and_configuration(
    start, qtbot, next_action
):
    status = recorded_call("status-campus-two-holders", repeat=True)
    envelope = json.loads(status["stdout"])
    next(h for h in envelope["data"]["holders"] if h["name"] == "vm")["state"] = (
        "stopped"
    )
    status["stdout"] = json.dumps(envelope)
    down = recorded_call("tunnel-office-down-no-input")
    window, log = start(
        status,
        _failed_action(down),
        down,
        recorded_call("check-holder-why"),
        recorded_call("config-check-failing", repeat=True),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.check_configuration()
    qtbot.waitUntil(
        lambda: "Configuration check failed" in _text(window), timeout=_TIMEOUT
    )
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _control(_row(window, ("holder", "vm")), "why").click()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            _control(_row(window, _OFFICE), "down").click()
            confirm_disconnect(qtbot, window)

    row = _row(window, _OFFICE)
    retry = _button(row, "Run in terminal")
    assert "Action failed" in _text(row)
    assert "Why vm?" in _text(_row(window, ("holder", "vm")))
    if next_action == "disconnect":
        _control(row, "down").click()
        assert retry.isEnabled()
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            confirm_disconnect(qtbot, window)
        assert _calls(log).count(down["argv"]) == 2
    else:
        window.check_configuration()
        assert not retry.isEnabled()
        qtbot.waitUntil(lambda: not window._checking_config, timeout=_TIMEOUT)
    assert "Configuration check failed" in _text(window)
    assert not any(
        button.text() == "Run in terminal" and button.isEnabled()
        for button in row.findChildren(QPushButton)
    )
    assert "Why vm?" in _text(_row(window, ("holder", "vm")))


@pytest.mark.parametrize("available", [True, False])
def test_terminal_offer_passes_exact_holder_and_config(
    start, qtbot, monkeypatch, available
):
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    window, _ = start(
        recorded_call("tunnel-office-sudo-no-input", repeat=True),
        failure,
        recorded_call("config-check-passing"),
    )
    handed_off = []
    offers = []
    run_in_terminal = window.actions.run_in_terminal

    def record_offer(key, button_id, *, generation, offer):
        offers.append((key, button_id, generation, offer))
        return run_in_terminal(key, button_id, generation=generation, offer=offer)

    monkeypatch.setattr(window.actions, "run_in_terminal", record_offer)

    def launch(command, _terminal):
        handed_off.append(command)
        if not available:
            raise handoff.HandoffUnavailable("env 'example <b>&' th --on office")

    monkeypatch.setattr(handoff, "launch", launch)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = _row(window, _OFFICE)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as failed:
        _control(row, "up").click()
    assert "Sudo failed." in _text(row)
    with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
        _button(row, "Run in terminal").click()
    assert offers[0][:3] == (_OFFICE, "up", 0)
    assert offers[0][3] is failed.args[3]
    assert len(handed_off) == 1
    command = handed_off[0]
    assert command[0:2] == ["env", f"TUNNELHOLDER_CONFIG={window.config_path}"]
    assert command[-5:] == ["tunnel", "up", "campus", "--on", "office"]
    if not available:
        assert "env 'example <b>&' th --on office" in _text(row)
        _button(row, "Copy").click()
        assert QApplication.clipboard().text() == "env 'example <b>&' th --on office"
        with qtbot.waitSignal(window.actions.targets_changed, timeout=_TIMEOUT):
            Path(window.config_path).write_text("# redirected office", encoding="utf-8")
        assert not row.findChild(QWidget, "notice").isVisible()


def test_lima_tun_failure_shows_the_cli_fix_without_running_it(
    start, qtbot, monkeypatch
):
    copied = []
    monkeypatch.setattr("tunnelholder_gui.ui.window._copy", copied.append)
    scenario = "tunnel-vm-tun-unavailable"
    connect = recorded_call(scenario, 1)
    [problem] = json.loads(connect["stdout"])["problems"]
    assert problem["code"] == "holder-tun"
    assert "th holder provision vm" in problem["fix"]
    window, log = start(recorded_call(scenario, repeat=True), connect)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = _row(window, _VM)
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _control(row, "up").click()
    assert problem["message"] in _text(row)
    assert problem["fix"] in _text(row)
    _button(row, "Copy").click()
    assert copied == [problem["fix"]]
    assert [args for args in _calls(log) if args[0] not in ("config", "status")] == [
        connect["argv"]
    ]


@pytest.mark.parametrize("late", [False, True], ids=["displayed", "in-flight"])
def test_save_retires_fixes_for_the_previous_holder(start, qtbot, late):
    scenario = "tunnel-vm-tun-unavailable"
    connect = recorded_call(scenario, 1, delay=0.8 if late else 0)
    [problem] = json.loads(connect["stdout"])["problems"]
    fresh = recorded_call(scenario, repeat=True)
    envelope = json.loads(fresh["stdout"])
    envelope["data"]["holders"][0]["kind"] = "ssh"
    fresh["stdout"] = json.dumps(envelope)
    window, log = start(
        recorded_call(scenario),
        connect,
        *([] if late else [recorded_call(scenario)]),
        fresh,
        recorded_call("config-check-passing", repeat=True),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = _row(window, _VM)
    _control(row, "up").click()
    qtbot.waitUntil(lambda: connect["argv"] in _calls(log), timeout=_TIMEOUT)
    if late:
        assert window.actions.busy(_VM)
    else:
        qtbot.waitUntil(lambda: not window.actions.busy(_VM), timeout=_TIMEOUT)
        assert problem["fix"] in _text(row)
        assert _button(row, "Run in terminal").isVisible()
    Path(window.config_path).write_text("[holder.vm]\nkind = 'ssh'\n", encoding="utf-8")
    qtbot.waitUntil(
        lambda: (
            window.latest_snapshot.holders["vm"].kind == "ssh"
            and not window.actions.busy(_VM)
        ),
        timeout=_TIMEOUT,
    )
    visible = [label.text() for label in row.findChildren(QLabel) if label.isVisible()]
    assert "Action from the previous configuration failed" in visible
    assert problem["message"] in visible
    assert problem["fix"] not in visible
    assert not any(
        button.isVisible() and button.text() in ("Copy", "Run in terminal")
        for button in row.findChildren(QPushButton)
    )
    qtbot.waitUntil(lambda: not window._checking_config, timeout=_TIMEOUT)


def test_why_shows_holder_reason_and_copy_only_fix(start, qtbot):
    window, log = start(
        recorded_call("status-vm-stopped", repeat=True),
        recorded_call("check-holder-why"),
        recorded_call("config-check-passing"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, "Holders").click()
    row = _row(window, ("holder", "vm"))
    header = window.findChild(QWidget, "group:holder:vm")
    for container in (row, header):
        check = _control(container, "why")
        assert not check.text() and not check.icon().isNull()
        assert "vm" in check.accessibleName() and "no login" in check.toolTip()
        assert [
            b
            for b in container.findChildren(QPushButton, "rowInfo")
            if not b.isHidden()
        ] == [check]
    check = _control(row, "why")
    check.setFocus()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        qtbot.keyClick(check, Qt.Key.Key_Space)
    assert "Lima holder 'vm' is stopped." in _text(row)
    _button(row, "Copy").click()
    assert QApplication.clipboard().text() == "th holder start vm"
    assert ["check", "vm", "--no-login", "--json"] in _calls(log)
    with qtbot.waitSignal(window.actions.targets_changed, timeout=_TIMEOUT):
        Path(window.config_path).write_text("# changed holder", encoding="utf-8")
    assert not row.findChild(QWidget, "notice").isVisible()


def test_save_cancels_queued_holder_check(start, qtbot):
    check = recorded_call("check-holder-why")
    window, log = start(
        recorded_call("status-vm-stopped"),
        check,
        recorded_call("status-tailscale-ssh", repeat=True),
        recorded_call("config-check-passing"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, "Holders").click()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
        _control(_row(window, ("holder", "vm")), "why").click()
        Path(window.config_path).write_text(
            "[holder.vm]\nkind = 'ssh'\nssh = 'alice@vm'\n", encoding="utf-8"
        )
    assert check["argv"] not in _calls(log)


def test_late_why_does_not_describe_a_replaced_holder(start, qtbot):
    check = recorded_call("check-holder-why", delay=0.8)
    fresh = recorded_call("status-tailscale-ssh", repeat=True)
    envelope = json.loads(fresh["stdout"])
    envelope["data"]["holders"][0]["name"] = "vm"
    envelope["data"]["tunnels"][0]["holder"] = "vm"
    fresh["stdout"] = json.dumps(envelope)
    window, log = start(
        recorded_call("status-vm-stopped"),
        check,
        fresh,
        recorded_call("config-check-passing"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, "Holders").click()
    row = _row(window, ("holder", "vm"))
    _control(row, "why").click()
    qtbot.waitUntil(lambda: check["argv"] in _calls(log), timeout=_TIMEOUT)
    # Simulate a result arriving before the watcher reports the save.
    with (
        QSignalBlocker(window._watcher),
        qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT),
    ):
        Path(window.config_path).write_text(
            "[holder.vm]\nkind = 'ssh'\nssh = 'alice@vm'\n", encoding="utf-8"
        )
    qtbot.waitUntil(
        lambda: window.latest_snapshot.holders["vm"].kind == "ssh", timeout=_TIMEOUT
    )
    assert not row.findChild(QWidget, "notice").isVisible()


def test_open_without_a_shared_connection_explains_result(start, qtbot, monkeypatch):
    action = recorded_call("master-up-no-input", 1)
    envelope = json.loads(action["stdout"])
    outcome = "no shared connection configured"
    envelope["data"]["routes"][0]["result"] = outcome
    action["stdout"] = json.dumps(envelope)
    window, _ = start(recorded_call("master-up-no-input", repeat=True), action)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, "Connections").click()
    row = _row(window, ("route", "cluster"))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _control(row, "open").click()
    assert outcome in _text(row).lower()
    assert not row.findChild(QWidget, "notice").property("error")
    assert all(b.text() != "Run in terminal" for b in row.findChildren(QPushButton))
    monkeypatch.setattr(handoff, "launch", lambda _argv, _terminal: None)
    with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
        _control(row, "ssh").click()
    assert outcome in _text(row).lower()


@pytest.mark.parametrize(
    ("kind", "button_id", "status", "index", "command", "page"),
    [
        ("holder", "start", "status-vm-stopped", 0, "holder-start", "Holders"),
        ("holder", "stop", "status-campus-up", 0, "holder-stop", "Holders"),
        ("route", "close", "status-routes", 0, "master-down", "Connections"),
        ("route", "open", "master-up-no-input", 0, "master-up-no-input", "Connections"),
        ("key", "lock", "status-keys", 1, "key-lock", "Keys"),
    ],
)
def test_other_cli_buttons(start, qtbot, kind, button_id, status, index, command, page):
    action = recorded_call(command, int(button_id == "open"))
    window, log = start(recorded_call(status, index, repeat=True), action)
    key = (kind, {"holder": "vm", "route": "cluster", "key": "alice"}[kind])
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _button(window, page).click()
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as result:
        _control(_row(window, key), button_id).click()
        if button_id == "close":
            confirm_button(
                connection_prompt(qtbot, window, "closeConnectionPrompt")
            ).click()
    assert result.args[2].ok and action["argv"] in _calls(log)


@pytest.mark.parametrize("change", ["age", "pid", "decreased age", "via", "closed"])
def test_close_ssh_confirmation_tracks_the_shared_connection(start, qtbot, change):
    initial = recorded_call("status-routes")
    envelope = json.loads(initial["stdout"])
    route = next(r for r in envelope["data"]["routes"] if r["alias"] == "cluster")
    if change == "decreased age":
        route.pop("pid")
        initial["stdout"] = json.dumps(envelope)
        route["age"] -= 5
    elif change == "pid":
        route["pid"] += 1
    elif change == "via":
        route["via"] = "office"
    elif change == "closed":
        route.update(connection="closed", pid=None, age=None)
    else:
        route["age"] += 5
    next_status = {**initial, "stdout": json.dumps(envelope), "repeat": True}
    close = recorded_call("master-down")
    window, log = start(initial, next_status, close)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    _button(window, "Connections").click()
    control = _control(_row(window, ("route", "cluster")), "close")
    control.click()
    prompt = connection_prompt(qtbot, window, "closeConnectionPrompt")
    assert prompt.text().splitlines() == [
        'Close the shared SSH connection "cluster"?',
        'Destination "cluster" · Direct connection',
    ]
    assert prompt.textFormat() == Qt.TextFormat.PlainText
    assert prompt.defaultButton() is prompt.escapeButton()
    qtbot.keyClick(prompt, Qt.Key.Key_Return)
    assert not prompt.isVisible() and close["argv"] not in _calls(log)

    control.click()
    prompt = connection_prompt(qtbot, window, "closeConnectionPrompt")
    confirm = confirm_button(prompt)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.poller.request("timer")
    if change == "age":
        assert prompt.isVisible()
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as finished:
            qtbot.keyClick(confirm, Qt.Key.Key_Space)
        assert finished.args[:2] == [("route", "cluster"), "close"]
        assert _calls(log).count(close["argv"]) == 1
    else:
        assert not any(
            dialog.isVisible()
            for dialog in window.findChildren(QMessageBox, "closeConnectionPrompt")
        )
        assert close["argv"] not in _calls(log)


@pytest.mark.parametrize("retry", [False, True])
def test_alias_and_unlock_terminal_controls(start, qtbot, monkeypatch, retry):
    window, _ = start(recorded_call("status-keys"))
    commands = []

    def launch(argv, _terminal):
        first = argv not in commands
        commands.append(argv)
        if retry and first:
            raise handoff.HandoffUnavailable("Copy this command")

    monkeypatch.setattr(handoff, "launch", launch)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    def use_terminal(row, action):
        with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
            _control(row, action).click()
        notice = row.findChild(QWidget, "notice")
        if retry:
            assert notice.isVisible() and "Could not open a terminal" in _text(row)
            with qtbot.waitSignal(window.actions.handoff_finished, timeout=_TIMEOUT):
                _control(row, action).click()
            assert commands[-2] == commands[-1]
        assert notice.isHidden()
        return commands[-1]

    _button(window, "Connections").click()
    route = _row(window, ("route", "cluster"))
    _control(route, "copy-alias").click()
    assert QApplication.clipboard().text() == "cluster"
    assert use_terminal(route, "ssh") == ["ssh", "--", "cluster"]
    _button(window, "Keys").click()
    unlock = use_terminal(_row(window, ("key", "alice")), "unlock")
    assert unlock[-3:] == ["key", "unlock", "alice"]


def _mixed_status():
    status = recorded_call("status-campus-down")
    envelope = json.loads(status["stdout"])
    for case, field in (("status-routes", "routes"), ("status-keys", "keys")):
        other = json.loads(recorded_call(case)["stdout"])
        envelope["data"][field] = other["data"][field]
    envelope["data"]["tunnels"][1]["state"] = "up"
    status["stdout"] = json.dumps(envelope)
    return status


@pytest.mark.parametrize(
    ("width", "height", "font_size"),
    [
        (660, 435, None),
        (760, 510, None),
        (940, 654, None),
        (1160, 770, None),
        (660, 435, 13),
    ],
)
def test_shared_status_geometry_log_and_focus(
    start, qtbot, qapp, request, width, height, font_size
):
    if font_size is not None:
        original_font = qapp.font()
        request.addfinalizer(lambda: qapp.setFont(original_font))
        font = qapp.font()
        font.setPointSize(font_size)
        qapp.setFont(font)
    status = _mixed_status()
    envelope = json.loads(status["stdout"])
    envelope["data"]["holders"].append(
        {"name": "office", "kind": "ssh", "state": "unreachable", "version": None}
    )
    status["stdout"] = json.dumps(envelope)
    window, _ = start(status)
    window.resize(width, height)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    icon_columns = []

    def check_info(row):
        assert row.isVisible()
        [info] = [
            button
            for button in row.findChildren(QPushButton, "rowInfo")
            if button.isVisible()
        ]
        center = info.mapTo(window, info.rect().center())
        for name in ("stateIcon", "state", "rowTitle"):
            widget = row.findChild(QWidget, name)
            assert (
                abs(center.y() - widget.mapTo(window, widget.rect().center()).y()) <= 1
            )
        mark = row.findChild(QWidget, "stateIcon")
        icon_columns.append((center.x(), mark.mapTo(window, mark.rect().center()).x()))
        assert (
            mark.mapTo(window, QPoint()).x()
            - info.mapTo(window, QPoint(info.width(), 0)).x()
            >= 10
        )
        return info

    points = []
    for page, name in [
        ("Tunnels", "group:holder:vm"),
        ("Holders", "row:holder:vm"),
        ("Connections", "row:route:vm"),
        ("Keys", "row:key:alice"),
    ]:
        _button(window, page).click()
        QApplication.processEvents()
        row = window.findChild(QWidget, name)
        icon = row.findChild(QWidget, "stateIcon")
        points.append(icon.mapTo(window, QPoint()))
        if page != "Keys":
            check_info(row)
        else:
            assert not any(
                button.isVisible()
                for button in row.findChildren(QPushButton, "rowInfo")
            )
        if page == "Holders":
            unavailable = _row(window, ("holder", "office"))
            assert check_info(unavailable) is _control(unavailable, "why")
        if page == "Connections":
            check_info(_row(window, ("route", "cluster")))
        else:
            assert 36 <= row.height() <= 42
    assert len(set((point.x(), point.y()) for point in points)) == 1

    _button(window, "Tunnels").click()
    lab = ("tunnel", "lab", "vm")
    for view in ("Holder", "List"):
        if view == "List":
            _button(window, view).click()
        QApplication.processEvents()
        for key in (_VM, lab):
            check_info(_row(window, key))
    assert len(set(icon_columns)) == 1, icon_columns
    _button(window, "Holder").click()

    connect = _control(_row(window, _VM), "up")
    disconnect = _control(_row(window, lab), "down")
    assert connect.size() == disconnect.size()
    assert disconnect.width() >= disconnect.fontMetrics().horizontalAdvance(
        "Disconnect"
    )
    assert window.size().toTuple() == (width, height)

    geometry = window.geometry()
    history = window.log.view.toPlainText()
    for dismiss in ("Hide log", "× Close", "Escape"):
        _button(window, "Log").click()
        assert window.log.isVisible()
        assert window.log.view.hasFocus()
        assert window.geometry() == geometry
        if dismiss == "Escape":
            qtbot.keyClick(window.log.view, Qt.Key.Key_Escape)
        else:
            _button(window, dismiss).click()
        assert window.log.isHidden()
        assert _button(window, "Log").hasFocus()
        assert window.log.view.toPlainText() == history
        assert window.geometry() == geometry


def test_stable_key_and_focus_after_reordering(start, qtbot):
    initial = recorded_call("status-campus-two-holders")
    reordered = dict(initial)
    envelope = json.loads(initial["stdout"])
    envelope["data"]["holders"].reverse()
    envelope["data"]["tunnels"].reverse()
    reordered["stdout"] = json.dumps(envelope)
    down = recorded_call("tunnel-office-down-no-input")
    window, log = start(initial, reordered, down, reordered)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    office = _row(window, _OFFICE)
    button = _control(office, "down")
    button.setFocus()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    assert button.hasFocus()
    assert button is _control(_row(window, _OFFICE), "down")
    with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT) as result:
        button.click()
        confirm_disconnect(qtbot, window)
    assert result.args[0] == _OFFICE and down["argv"] in _calls(log)


def test_switch_to_holders_clears_group_selection(start, qtbot):
    window, _ = start(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    header = window.findChild(QWidget, "group:holder:vm")
    holder = _row(window, ("holder", "vm"))
    qtbot.mouseClick(header.findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert header.property("selected")
    _button(window, "Holders").click()
    assert window.focusWidget() is _button(window, "Holders")
    assert window._selected is None
    assert not holder.property("selected")
    assert not header.property("selected")
    _button(window, "Tunnels").click()
    window.focus_row(("holder", "vm"))
    assert window.focusWidget() is holder
    assert holder.isVisible() and holder.property("selected")


def test_show_requests_poll_and_focus_row_reveals_collapsed_group(start, qtbot):
    status = recorded_call("status-campus-up", repeat=True)
    envelope = json.loads(status["stdout"])
    tunnel = envelope["data"]["tunnels"][0]
    envelope["data"]["tunnels"] = [dict(tunnel, name=f"lab{i}") for i in range(8)]
    status["stdout"] = json.dumps(envelope)
    window, log = start(status)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    window.set_close_hides(True)
    window.close()
    assert window.isHidden()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.show()
    assert _calls(log).count(status["argv"]) == 2
    window.resize(760, 510)
    header = window.findChild(QWidget, "group:holder:vm")
    child = _row(window, ("tunnel", "lab0", "vm"))
    child.findChild(QPushButton, "rowInfo").click()
    qtbot.keyClick(QApplication.activePopupWidget().focusWidget(), Qt.Key.Key_Escape)
    assert child.property("selected")
    qtbot.mouseClick(header.findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert header.property("selected") and not child.property("selected")
    last = ("tunnel", "lab7", "vm")
    row = _row(window, last)
    assert row.isHidden()
    QApplication.processEvents()
    _button(window, "Keys").click()
    QApplication.processEvents()
    window.focus_row(last)
    assert window.focusWidget() is row
    assert row.isVisible() and row.property("selected")
    assert not header.property("selected")
    viewport = window._pages["tunnel"].scroll.viewport()
    QApplication.processEvents()
    assert viewport.rect().contains(row.mapTo(viewport, QPoint()))
    assert viewport.rect().contains(row.mapTo(viewport, row.rect().bottomLeft()))
    window.focus_row(("tunnel", "lab", "office"))
    assert not row.property("selected")


def test_focus_row_restores_minimized_window(start, qtbot):
    window, _ = start(recorded_call("status-campus-up", repeat=True))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    geometry = window.geometry()
    window.showMinimized()
    window.focus_row(_VM)
    assert not window.isMinimized() and window.geometry() == geometry
    window.showMaximized()
    window.showMinimized()
    window.focus_row(None)
    assert not window.isMinimized() and window.isMaximized()


def test_quit_waits_for_cleanup_and_keep_running(start, qtbot, monkeypatch):
    window, log = start(
        recorded_call("status-campus-down", repeat=True),
        recorded_call("tunnel-vm-no-input", wait_signal=True),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    _control(_row(window, _VM), "up").click()
    qtbot.waitUntil(lambda: len(_calls(log)) == 3, timeout=_TIMEOUT)
    window.request_quit()
    dialog = window.findChild(QMessageBox)
    _button(dialog, "Keep running").click()
    assert window.isVisible() and window.actions.busy(_VM)
    shutdown = window.runner.shutdown
    attempts = []

    def delayed(grace):
        attempts.append(grace)
        if len(attempts) == 1:
            assert window.isVisible()
            return False
        return shutdown(grace=grace)

    monkeypatch.setattr(window.runner, "shutdown", delayed)
    window.request_quit()
    dialog = next(box for box in window.findChildren(QMessageBox) if box.isVisible())
    with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
        _button(dialog, "Cancel it and quit").click()
    assert attempts[0] == 0 and len(attempts) >= 2
    assert window.isHidden()


@pytest.mark.parametrize("deny_poll", [True, False], ids=["poller", "runner"])
@pytest.mark.parametrize("terminal", [False, True], ids=["redirected", "terminal"])
def test_quit_keeps_waiting_after_signal_denied(
    start, qtbot, monkeypatch, terminal, deny_poll
):
    window, log = start(
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("config-check-passing", wait_signal=True),
    )
    qtbot.waitUntil(lambda: len(_calls(log)) == 2, timeout=_TIMEOUT)
    poll = window.poller._run
    check = window.runner.start(commands.config_check())
    qtbot.waitUntil(lambda: len(_calls(log)) == 3, timeout=_TIMEOUT)
    denied, other = (poll, check) if deny_poll else (check, poll)
    pid = denied.pid
    attempts = []
    results = []
    quits = []
    denied.finished.connect(results.append)
    window.quit_finished.connect(lambda: quits.append((denied.pid, other.pid)))
    killpg = os.killpg

    def deny_group(group, sig):
        if group == pid:
            attempts.append(sig)
            raise PermissionError(errno.EPERM, "Operation not permitted")
        killpg(group, sig)

    stderr = io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(os, "killpg", deny_group)
        patch.setattr(sys, "stderr", stderr)
        patch.setattr(stderr, "isatty", lambda: terminal)
        try:
            window.request_quit()
            qtbot.waitUntil(lambda: other.pid == 0 and bool(attempts), timeout=_TIMEOUT)
            if terminal:
                assert "Operation not permitted" in stderr.getvalue()
            else:
                assert not stderr.getvalue()
            assert "Operation not permitted" in window.log.view.toPlainText()
            assert window.isVisible() and denied.pid == pid > 1
            assert not quits and not results
            window.request_quit()
        finally:
            if denied.pid:
                os.kill(denied.pid, signal.SIGINT)
        qtbot.waitUntil(lambda: bool(quits), timeout=_TIMEOUT)

    assert attempts == [signal.SIGTERM]
    assert len(results) == 1 and results[0].failure == "cancelled"
    assert window.isHidden() and quits == [(0, 0)]


def test_log_escape_dismisses_the_popup_before_the_pane(start, qtbot):
    window, _ = start(recorded_call("status-campus-up"))
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    qtbot.keyClick(window, Qt.Key.Key_L, modifier=Qt.KeyboardModifier.ControlModifier)
    assert window.log.isVisible()
    menu_button = window.findChild(QToolButton, "windowMenu")
    menu = menu_button.menu()
    opened = []

    def escape_menu():
        opened.append(menu.isVisible())
        if menu.isVisible():
            qtbot.keyClick(menu, Qt.Key.Key_Escape)

    menu_button.setFocus()
    QTimer.singleShot(100, menu, escape_menu)
    qtbot.keyClick(menu_button, Qt.Key.Key_Space)
    qtbot.waitUntil(lambda: bool(opened), timeout=_TIMEOUT)
    assert opened == [True]
    assert not menu.isVisible() and window.log.isVisible()
    # Closing a popup offscreen can leave Qt without a focused window.
    with qtbot.waitActive(window, timeout=_TIMEOUT):
        window.activateWindow()
    qtbot.keyClick(window.focusWidget(), Qt.Key.Key_Escape)
    assert window.log.isHidden()


def test_successful_action_waits_for_post_action_poll(start, qtbot):
    old = recorded_call("status-campus-up")
    fresh = recorded_call("status-campus-down")
    action = recorded_call("tunnel-vm-no-input", 2)
    window, log = start(recorded_call("status-campus-up"), old, fresh, action)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    row = _row(window, _VM)
    window.refresh()
    with hold_poll_result(qtbot, window.poller):
        assert _calls(log).count(old["argv"]) == 2
        with qtbot.waitSignal(window.actions.finished, timeout=_TIMEOUT):
            _control(row, "down").click()
            confirm_disconnect(qtbot, window)
        assert window.actions.refresh_pending(_VM)
        assert not _control(row, "reconnect").isEnabled()
    assert not _control(row, "down").isEnabled()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    assert not window.actions.refresh_pending(_VM)
    assert _control(row, "up").isEnabled()
    assert _calls(log)[1:] == [old["argv"], old["argv"], action["argv"], fresh["argv"]]


def test_failure_remains_dismissible_when_target_leaves_status(start, qtbot):
    failure = recorded_call("tunnel-office-sudo-no-input", 1)
    window, _ = start(
        recorded_call("tunnel-office-sudo-no-input"),
        failure,
        recorded_call("status-campus-up"),
    )
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    office = _row(window, _OFFICE)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        _control(office, "up").click()
    assert office.isVisible()
    assert "No current status" in _text(office) and "Sudo failed." in _text(office)
    assert not any(
        button.text() == "Run in terminal" and button.isVisible()
        for button in office.findChildren(QPushButton)
    )
    _button(office, "Dismiss").click()
    assert office.isHidden()


@pytest.mark.parametrize("larger_font", [False, True])
def test_compact_rows_keep_names_and_information_usable(start, qtbot, larger_font):
    status = _mixed_status()
    envelope = json.loads(status["stdout"])
    data = envelope["data"]
    long_alias = "lab-" + "Équipe-campus-" * 9
    data["tunnels"][1]["name"] = long_alias
    data["tunnels"][1]["since"] = "2026-12-18T06:13:47.681749+00:00"
    route = next(row for row in data["routes"] if row["alias"] == "cluster")
    route["destination"] = "<b>campus & lab</b>"
    route["via"] = "office"
    status["stdout"] = json.dumps(envelope)
    window, log = start(status)
    if larger_font:
        font = window.font()
        font.setPointSize(16)
        window.setFont(font)
    window.resize(660, 435)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass

    row = _row(window, ("tunnel", long_alias, "vm"))
    alias = row.findChild(QLabel, "rowTitle")
    info = row.findChild(QPushButton, "rowInfo")
    assert alias.text() != long_alias and long_alias in alias.toolTip()
    assert long_alias in info.accessibleName()
    assert "Type: " in info.toolTip() and "Holder: vm" in info.toolTip()
    assert (
        alias.mapTo(row, QPoint(alias.width(), 0)).x() < info.mapTo(row, QPoint()).x()
    )
    info.setFocus()
    qtbot.keyClick(info, Qt.Key.Key_Space)
    assert row.property("selected")
    popup = QApplication.activePopupWidget()
    detail = popup.findChild(QTextEdit).toPlainText()
    assert long_alias in detail and "Connected since: 2026-12-" in detail
    assert ".681749" not in detail
    qtbot.keyClick(popup.focusWidget(), Qt.Key.Key_Escape)
    assert not popup.isVisible() and info.hasFocus()

    _button(window, "Connections").click()
    cluster = _row(window, ("route", "cluster"))
    assert cluster.findChild(QLabel, "rowTitle").text() == "cluster"
    assert "<b>campus" not in _text(cluster)
    route_info = cluster.findChild(QPushButton, "rowInfo")
    assert window.focusWidget() is _button(window, "Connections")
    assert window._selected is None
    assert "&lt;b&gt;campus &amp; lab&lt;/b&gt;" in route_info.toolTip()
    qtbot.mouseClick(route_info, Qt.MouseButton.LeftButton)
    assert cluster.property("selected") and not row.property("selected")
    popup = QApplication.activePopupWidget()
    detail = popup.findChild(QTextEdit).toPlainText()
    assert "Destination: <b>campus & lab</b>" in detail and "Via: office" in detail
    qtbot.keyClick(popup.focusWidget(), Qt.Key.Key_Escape)
    assert not popup.isVisible()
    _button(window, "Tunnels").click()
    _button(window, "Connections").click()
    assert not cluster.property("selected")
    assert window.focusWidget() is _button(window, "Connections")
    assert _calls(log) == [["config", "path", "--json"], ["status", "--json"]]
    assert window.size().toTuple() == (660, 435)


def test_view_switch_click_drag_keyboard_and_selection(start, qtbot):
    window, log = start(recorded_call("status-campus-two-holders"))
    window.resize(660, 435)
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        pass
    by_holder = _button(window, "Holder")
    flat = _button(window, "List")
    menu = window.findChild(QToolButton, "windowMenu")
    assert menu.font().pointSizeF() > _button(window, "Refresh").font().pointSizeF()
    assert menu.menu().font().pointSizeF() >= 15
    assert 28 <= by_holder.height() <= 35
    assert by_holder.width() == flat.width()
    assert by_holder.isChecked() and not flat.isChecked()
    office = _row(window, _OFFICE)
    before = office.geometry()
    window.focus_row(_OFFICE)
    assert (
        office.geometry() == before
        and office.hasFocus()
        and office.property("selected")
    )
    qtbot.mouseClick(flat, Qt.MouseButton.LeftButton)
    assert flat.isChecked()
    for key in (_OFFICE, _VM):
        row = _row(window, key)
        assert row.findChild(QLabel, "rowTitle").text() == "campus"
        assert f"· {key[2]}" in _text(row)
    assert office.property("selected")
    assert window.findChild(QWidget, "group:holder:office").isHidden()

    flat.setFocus()
    qtbot.keyClick(flat, Qt.Key.Key_Left)
    assert by_holder.isChecked() and by_holder.hasFocus()
    assert not window.findChild(QWidget, "group:holder:office").isHidden()
    end = QPoint(by_holder.width() + flat.width() // 2, by_holder.height() // 2)
    qtbot.mousePress(
        by_holder, Qt.MouseButton.LeftButton, pos=by_holder.rect().center()
    )
    qtbot.mouseMove(by_holder, pos=end)
    qtbot.mouseRelease(by_holder, Qt.MouseButton.LeftButton, pos=end)
    assert flat.isChecked() and flat.hasFocus()
    assert office.property("selected") and office is _row(window, _OFFICE)
    assert _calls(log) == [["config", "path", "--json"], ["status", "--json"]]
