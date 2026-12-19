import json
import signal
from pathlib import Path

import pytest
from fake_th.script import load_recording, recorded_call
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGroupBox,
    QLabel,
    QPushButton,
)
from shiboken6 import isValid

from tunnelholder_gui.ui.diagnose import open_diagnose
from tunnelholder_gui.ui.window import Window

_TIMEOUT = 10000
_PATH = ["config", "path", "--json"]
_CHECK = ["check", "--json"]
_DOCTOR = ["doctor", "--json"]


def _calls(log):
    return [entry["argv"] for entry in log() if "argv" in entry]


def _dialog(window):
    return next(
        dialog
        for dialog in window.findChildren(QDialog, "diagnoseDialog")
        if dialog.isVisible()
    )


def _button(parent, text):
    return next(
        button for button in parent.findChildren(QPushButton) if button.text() == text
    )


def _section(dialog, title):
    return next(
        group for group in dialog.findChildren(QGroupBox) if group.title() == title
    )


def _groups(section):
    return section.findChildren(
        QGroupBox, options=Qt.FindChildOption.FindDirectChildrenOnly
    )


def _texts(parent):
    return [label.text() for label in parent.findChildren(QLabel)]


def _run(qtbot, dialog):
    run = _button(dialog, "Run checks")
    run.click()
    assert not run.isEnabled()
    qtbot.waitUntil(run.isEnabled, timeout=_TIMEOUT)


@pytest.fixture
def launch(qtbot, fake_th, tmp_path):
    windows = []

    def make(*steps, program=None, count=1, existing=False):
        if existing:
            path = tmp_path / ".config/tunnelholder/config.toml"
            path.parent.mkdir(parents=True)
            path.write_text(load_recording("check-holder-failure")["configuration"])
            steps = (
                recorded_call("config-path-existing"),
                recorded_call("status-vm-stopped"),
                *steps,
            )
        else:
            steps = (recorded_call("config-path-missing", repeat=True), *steps)
        prefix, log = fake_th(*steps)
        created = []
        for _ in range(count):
            window = Window(program=program or prefix)
            created.append(window)
            windows.append(window)
            window.show()
            if existing:
                qtbot.waitUntil(window.actions.targets_valid, timeout=_TIMEOUT)
        if program is None:
            qtbot.waitUntil(lambda: _calls(log).count(_PATH) == count, timeout=_TIMEOUT)
        return created, log

    yield make
    for window in windows:
        window.poller.shutdown()
        assert window.runner.shutdown(grace=5)
        if not window._shutdown_complete:
            with qtbot.waitSignal(window.quit_finished, timeout=_TIMEOUT):
                window.request_quit()


@pytest.fixture
def clipboard(qapp):
    clipboard = qapp.clipboard()
    prior = clipboard.text()
    try:
        yield clipboard
    finally:
        clipboard.setText(prior)


def test_check_and_doctor_success_in_record_order(qtbot, launch):
    check = recorded_call("check-passing")
    doctor = recorded_call("doctor-namespace")
    (window,), log = launch(check, doctor)
    menu = next(
        action
        for action in window.findChildren(QAction)
        if action.text() == "Diagnose..."
    )
    menu.trigger()
    dialog = _dialog(window)
    assert _calls(log) == [_PATH]
    qtbot.waitUntil(_button(dialog, "Run checks").hasFocus, timeout=_TIMEOUT)
    _run(qtbot, dialog)

    assert _calls(log) == [_PATH, _CHECK, _DOCTOR]
    log_text = window.log.view.toPlainText()
    assert log_text.index("$ th check --json") < log_text.index("$ th doctor --json")
    assert [
        group.title() for group in dialog.findChildren(QGroupBox) if group.title()
    ] == ["Check", "Doctor"]

    check_section = _section(dialog, "Check")
    assert _texts(check_section)[0] == "Completed"
    expected = json.loads(check["stdout"])["data"]["checks"]
    actual = []
    for group in _groups(check_section):
        heading, *rows = _texts(group)
        actual.extend(
            (heading.lower(), subject, result, detail)
            for subject, result, detail in zip(
                rows[::3], rows[1::3], rows[2::3], strict=True
            )
        )
    assert actual == [
        (row["group"], row["subject"], "Passed", row["detail"]) for row in expected
    ]

    doctor_section = _section(dialog, "Doctor")
    assert _texts(doctor_section)[0] == "Completed"
    client, office = _groups(doctor_section)
    assert client.accessibleName() == "Client • debian"
    assert office.accessibleName() == "Holder office • debian"
    assert _texts(client)[1:9] == [
        "Program",
        "Found",
        "Version",
        "Minimum",
        "ssh",
        "Yes",
        "9.2p1",
        "8.4",
    ]
    assert _texts(office)[-1] == "Namespace available"
    assert [button.text() for button in dialog.findChildren(QPushButton)] == [
        "Run checks",
        "Close",
    ]


def test_failing_and_skipped_rows_keep_their_copy_actions(qtbot, launch, clipboard):
    check = recorded_call("check-alias-failure")
    doctor = recorded_call("doctor-missing-programs")
    (window,), log = launch(check, doctor)
    _button(window, "Diagnose").click()
    dialog = _dialog(window)
    _run(qtbot, dialog)

    check_section = _section(dialog, "Check")
    assert _texts(check_section)[0] == "Failed"
    aliases, holders = _groups(check_section)
    assert aliases.accessibleName() == "Aliases"
    assert _texts(aliases)[1:3] == ["vm", "Failed"]
    _button(aliases, "Copy").click()
    assert clipboard.text() == "th ssh check"
    assert _texts(holders) == ["Holders", "vm", "Skipped", "An earlier group failed."]
    assert holders.findChildren(QPushButton) == []

    doctor_section = _section(dialog, "Doctor")
    assert _texts(doctor_section)[0] == "Failed"
    client, holder, problems = _groups(doctor_section)
    fixes = [problem["fix"] for problem in json.loads(doctor["stdout"])["problems"]]
    for place, group, fix in zip(
        ("client", "vm"), (client, holder), fixes, strict=True
    ):
        assert "No" in _texts(group)
        assert f"On {place}: {fix}" in _texts(group)
        _button(group, "Copy").click()
        assert clipboard.text() == fix
    assert problems.accessibleName() == "Problems"
    for button, fix in zip(problems.findChildren(QPushButton), fixes, strict=True):
        assert button.text() == "Copy"
        button.click()
        assert clipboard.text() == fix
    assert {button.text() for button in dialog.findChildren(QPushButton)} == {
        "Run checks",
        "Copy",
        "Close",
    }
    assert _calls(log) == [_PATH, _CHECK, _DOCTOR]


def test_doctor_holder_named_client(qtbot, launch, clipboard):
    doctor = recorded_call("doctor-missing-programs")
    report = json.loads(doctor["stdout"])
    local, remote = report["data"]["places"]
    remote["where"] = local["where"]
    doctor["stdout"] = json.dumps(report)
    (window,), _ = launch(recorded_call("check-passing"), doctor)
    open_diagnose(window)
    dialog = _dialog(window)
    _run(qtbot, dialog)

    client, holder, problems = _groups(_section(dialog, "Doctor"))
    assert _texts(client)[0] == "Client • debian"
    assert _texts(holder)[0] == "Holder client • alpine"
    assert "On holder client: apk add openconnect" in _texts(holder)
    copy = _button(holder, "Copy")
    assert (
        copy.accessibleName() == "Copy install advice for openconnect on holder client"
    )
    copy.click()
    assert clipboard.text() == "apk add openconnect"
    assert report["problems"][1]["message"] in _texts(problems)


def test_skip_logins_via_keyboard(qtbot, launch):
    check = recorded_call("check-passing", 1, argv=["check", "--no-login", "--json"])
    (window,), log = launch(check, recorded_call("doctor-namespace"))
    open_diagnose(window)
    dialog = _dialog(window)
    skip = dialog.findChild(QCheckBox)
    skip.setFocus()
    qtbot.keyClick(skip, Qt.Key.Key_Space)
    assert skip.isChecked()
    run = _button(dialog, "Run checks")
    run.setFocus()
    qtbot.keyClick(run, Qt.Key.Key_Space)
    qtbot.waitUntil(run.isEnabled, timeout=_TIMEOUT)
    assert _calls(log) == [_PATH, check["argv"], _DOCTOR]
    assert "Disabled by --no-login." in _texts(_section(dialog, "Check"))


def test_report_text_is_literal_and_copy_preserves_whitespace(qtbot, launch, clipboard):
    check = recorded_call("check-holder-failure")
    doctor = recorded_call("doctor-missing-programs")
    check_report = json.loads(check["stdout"])
    doctor_report = json.loads(doctor["stdout"])
    check_detail = "<i>Offline & waiting</i>"
    check_message = "<a href='https://example.edu'>vm</a>"
    check_fix = "  <b>Start vm</b> & retry\n  th holder start vm  "
    install = "  apk add openconnect <package>\n"
    version = "<b>9.2p1</b>"
    problem_message = "<p>Needs help</p>"
    check_report["data"]["checks"][1]["detail"] = check_detail
    check_report["problems"][0].update(message=check_message, fix=check_fix)
    doctor_report["data"]["places"][0]["programs"][0]["version"] = version
    doctor_report["data"]["places"][1]["programs"][1]["install"] = install
    doctor_report["problems"][1]["message"] = problem_message
    check["stdout"] = json.dumps(check_report)
    doctor["stdout"] = json.dumps(doctor_report)

    (window,), log = launch(check, doctor)
    open_diagnose(window)
    dialog = _dialog(window)
    _run(qtbot, dialog)

    for text in (
        check_detail,
        check_message,
        check_fix,
        f"On vm: {install}",
        version,
        problem_message,
    ):
        label = next(
            label for label in dialog.findChildren(QLabel) if label.text() == text
        )
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert (
            not label.textInteractionFlags()
            & Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
    holders = _groups(_section(dialog, "Check"))[1]
    _button(holders, "Copy").click()
    assert clipboard.text() == check_fix
    vm = _groups(_section(dialog, "Doctor"))[1]
    _button(vm, "Copy").click()
    assert clipboard.text() == install
    assert _calls(log) == [_PATH, _CHECK, _DOCTOR]


def test_missing_result_and_empty_result(qtbot, launch):
    stderr = "<b>diagnostic could not run</b>"
    check = recorded_call("check-passing", exit=1, stdout="", stderr=[stderr])
    doctor = recorded_call("doctor-namespace")
    report = json.loads(doctor["stdout"])
    report.update(
        ok=False,
        data={},
        problems=[
            {
                "code": "missing-config",
                "message": "Configuration is missing.",
                "fix": None,
            }
        ],
    )
    doctor.update(stdout=json.dumps(report), exit=2)
    (window,), log = launch(check, doctor)
    open_diagnose(window)
    dialog = _dialog(window)
    _run(qtbot, dialog)

    assert _texts(_section(dialog, "Check")) == [
        "Unavailable",
        "TunnelHolder did not return a JSON result.",
        stderr,
    ]
    assert _texts(_section(dialog, "Doctor")) == [
        "Failed",
        "No doctor places reported.",
        "Problems",
        "Configuration is missing.",
    ]
    assert _calls(log) == [_PATH, _CHECK, _DOCTOR]


def test_launch_failure_reports_both_commands(qtbot, launch, tmp_path):
    (window,), _ = launch(program=[str(tmp_path / "missing")])
    open_diagnose(window)
    dialog = _dialog(window)
    _run(qtbot, dialog)
    for title in ("Check", "Doctor"):
        unavailable, error, *_ = _texts(_section(dialog, title))
        assert unavailable == "Unavailable"
        assert "Could not start TunnelHolder" in error


@pytest.mark.parametrize("command", ["check", "doctor"])
def test_close_and_reopen_during_a_run(qtbot, launch, command):
    check = recorded_call("check-passing")
    doctor = recorded_call("doctor-namespace")
    if command == "check":
        steps = [{**check, "wait_signal": True}, check, doctor]
        expected = [_PATH, _CHECK]
    else:
        steps = [check, {**doctor, "wait_signal": True}, check, doctor]
        expected = [_PATH, _CHECK, _DOCTOR]

    (window,), log = launch(*steps)
    open_diagnose(window)
    old = _dialog(window)
    _button(old, "Run checks").click()
    qtbot.waitUntil(lambda: _calls(log) == expected, timeout=_TIMEOUT)
    pid = next(entry["pid"] for entry in reversed(log()) if "argv" in entry)
    qtbot.keyClick(old, Qt.Key.Key_Escape)
    open_diagnose(window)
    current = _dialog(window)
    assert current is not old
    qtbot.waitUntil(lambda: not isValid(old), timeout=_TIMEOUT)
    qtbot.waitUntil(
        lambda: {"pid": pid, "signal": signal.SIGTERM} in log(), timeout=_TIMEOUT
    )
    assert _texts(_section(current, "Check")) == ["Ready"]
    assert _texts(_section(current, "Doctor")) == ["Ready"]
    _run(qtbot, current)
    assert _calls(log) == [*expected, _CHECK, _DOCTOR]


def test_open_dialog_follows_setup_failure_and_recovery(qtbot, launch):
    (window,), log = launch(
        recorded_call(
            "status-vm-stopped",
            exit=1,
            stdout="",
            stderr=["No module named tunnelholder"],
        ),
        recorded_call("status-vm-stopped"),
        recorded_call("check-holder-failure"),
        recorded_call("doctor-missing-programs"),
        existing=True,
    )
    open_diagnose(window)
    run = _button(_dialog(window), "Run checks")
    with qtbot.waitSignal(window.poller.poll_failed, timeout=_TIMEOUT):
        window.refresh()
    assert not run.isEnabled()
    run.click()
    with qtbot.waitSignal(window.poller.polled, timeout=_TIMEOUT):
        window.refresh()
    assert run.isEnabled()
    assert _CHECK not in _calls(log) and _DOCTOR not in _calls(log)
    _run(qtbot, _dialog(window))
    assert _calls(log)[-2:] == [_CHECK, _DOCTOR]


@pytest.mark.parametrize(
    "save",
    ["before click", "after click", "during check", "during doctor", "after results"],
)
def test_save_invalidates_diagnostics_until_fresh_status(qtbot, launch, save):
    prior = []
    if save in ("during check", "during doctor", "after results"):
        prior.append(
            recorded_call(
                "check-holder-failure", delay=0.6 if save == "during check" else 0
            )
        )
    if save in ("during doctor", "after results"):
        prior.append(
            recorded_call(
                "doctor-missing-programs", delay=0.6 if save == "during doctor" else 0
            )
        )
    (window,), log = launch(
        *prior,
        recorded_call("config-check-passing"),
        recorded_call("tunnel-office-sudo-no-input", delay=0.2),
        recorded_call("check-passing"),
        recorded_call("doctor-namespace"),
        existing=True,
    )
    open_diagnose(window)
    dialog = _dialog(window)
    run = _button(dialog, "Run checks")
    if save != "before click":
        run.click()
    if prior:
        qtbot.waitUntil(lambda: prior[-1]["argv"] in _calls(log), timeout=_TIMEOUT)
    if save == "after results":
        qtbot.waitUntil(run.isEnabled, timeout=_TIMEOUT)
    with qtbot.waitSignal(window.actions.targets_changed, timeout=_TIMEOUT):
        Path(window.config_path).write_text(
            load_recording("doctor-namespace")["configuration"]
        )
        if save == "before click":
            run.click()
    assert not window.actions.targets_valid()
    assert not run.isEnabled()
    run.click()
    qtbot.waitUntil(window.actions.targets_valid, timeout=_TIMEOUT)
    qtbot.waitUntil(run.isEnabled, timeout=_TIMEOUT)
    assert _groups(_section(dialog, "Check")) == []
    assert _groups(_section(dialog, "Doctor")) == []
    _run(qtbot, dialog)
    assert [cmd for cmd in _calls(log) if cmd in (_CHECK, _DOCTOR)] == [
        *(step["argv"] for step in prior),
        _CHECK,
        _DOCTOR,
    ]
    assert "Holder office • debian" in _texts(dialog)


def test_each_window_has_its_own_diagnose_dialog(launch):
    (left, right), log = launch(count=2)
    open_diagnose(left)
    left_dialog = _dialog(left)
    open_diagnose(left)
    open_diagnose(right)
    right_dialog = _dialog(right)
    assert left.findChildren(QDialog, "diagnoseDialog") == [left_dialog]
    assert left_dialog is not right_dialog
    assert not left_dialog.isModal() and not right_dialog.isModal()
    assert _calls(log) == [_PATH, _PATH]
    _button(left_dialog, "Close").click()
    assert right_dialog.isVisible()
