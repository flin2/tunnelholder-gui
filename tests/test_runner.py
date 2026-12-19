import errno
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress

import pytest
from fake_th.script import recorded_call, substitute

from tunnelholder_gui import commands
from tunnelholder_gui import runner as runner_module
from tunnelholder_gui.runner import Runner


def _group_members(pgid):
    output = subprocess.check_output(["ps", "-A", "-o", "pid=,pgid=,stat="], text=True)
    return {
        int(pid)
        for pid, group, state in (line.split() for line in output.splitlines())
        if int(group) == pgid and not state.startswith("Z")
    }


@pytest.fixture
def runners():
    active = []

    def make(*args, **kwargs):
        runner = Runner(*args, **kwargs)
        active.append(runner)
        return runner

    yield make
    for runner in active:
        assert runner.shutdown(grace=5)


def _result(run, qtbot, timeout=5000):
    with qtbot.waitSignal(run.finished, timeout=timeout) as event:
        pass
    return event.args[0]


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_status_envelope_and_non_interactive_environment(
    fake_th, runners, qtbot, monkeypatch, tmp_path, force_launcher
):
    step = recorded_call("status-campus-up")
    program, read_log = fake_th(step)
    config = str(tmp_path / "config files" / "config.toml")
    monkeypatch.setenv("TUNNELHOLDER_CONFIG", config)
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "force")
    runner = runners(program, force_launcher=force_launcher)
    result = _result(runner.start(commands.status()), qtbot)

    assert result.ok
    assert result.exit_code == 0
    assert result.stdout == ""
    assert result.envelope == json.loads(step["stdout"])
    [call] = read_log()
    assert call == {
        "argv": step["argv"],
        "pid": call["pid"],
        "pgid": call["pid"],
        "sid": call["pid"],
        "tty": False,
        "stdin": "null",
        "config": config,
        "askpass": "never",
    }
    assert os.environ["SSH_ASKPASS_REQUIRE"] == "force"


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_child_omits_working_directory(runners, qtbot, force_launcher, monkeypatch):
    monkeypatch.setenv("PYTHONSAFEPATH", "")
    program = [sys.executable, "-c", "import sys; print(sys.flags.safe_path)"]
    runner = runners(program, force_launcher=force_launcher)
    result = _result(runner.start(commands.config_init()), qtbot)
    assert result.ok and result.stdout.strip() == "True"
    assert os.environ["PYTHONSAFEPATH"] == ""


def test_stderr_lines_arrive_before_finish(fake_th, runners, qtbot):
    step = recorded_call(
        "status-campus-up",
        stderr=["Open https://example.edu", "lab \udcff"],
        stderr_interval=0.5,
        delay=0.5,
    )
    program, _ = fake_th(step)
    run = runners(program).start(commands.status())
    events = []
    run.stderr_line.connect(events.append)
    run.finished.connect(events.append)

    qtbot.waitUntil(lambda: len(events) >= 1, timeout=5000)
    assert events == ["Open https://example.edu"]
    qtbot.waitUntil(lambda: len(events) >= 2, timeout=5000)
    assert events == ["Open https://example.edu", "lab \ufffd"]
    qtbot.waitUntil(lambda: len(events) == 3, timeout=5000)
    assert events[2].ok
    assert events[2].stderr == events[:2]


def test_stderr_decodes_split_bytes_and_flushes_final_line(runners, qtbot):
    script = (
        r"import os, time; os.write(2, b'\xc3'); time.sleep(.15); os.write(2, b'\xa9')"
    )
    run = runners([sys.executable, "-c", script]).start(commands.config_init())
    lines = []
    run.stderr_line.connect(lines.append)
    result = _result(run, qtbot)
    assert result.ok
    assert result.stderr == lines == ["é"]


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_finishes_while_child_holds_both_pipes(fake_th, runners, qtbot, force_launcher):
    step = recorded_call("holder-start", hold_pipes=20)
    program, read_log = fake_th(step)
    runner = runners(program, force_launcher=force_launcher)
    try:
        result = _result(runner.start(commands.holder_start("vm")), qtbot, timeout=2000)
        assert result.ok
        [call] = read_log()
        assert _group_members(call["pid"])
    finally:
        runner.shutdown(grace=5)
        for call in read_log():
            if "pgid" in call and call["pid"] == call["pgid"]:
                with suppress(ProcessLookupError):
                    os.killpg(call["pgid"], signal.SIGTERM)
                qtbot.waitUntil(
                    lambda pgid=call["pgid"]: not _group_members(pgid), timeout=5000
                )


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_cancel_reaches_group_and_leaves_another_run_alive(
    fake_th, runners, qtbot, force_launcher
):
    program, read_log = fake_th(
        recorded_call(
            "status-campus-up", stderr=["lab"], wait_signal=True, hold_pipes=20
        ),
        recorded_call("doctor-namespace", stderr=["office"], wait_signal=True),
    )
    runner = runners(program, force_launcher=force_launcher)
    target = runner.start(commands.status())
    other = runner.start(commands.doctor())
    try:
        qtbot.waitUntil(lambda: len(read_log()) == 2, timeout=5000)
        target_pid, other_pid = target.pid, other.pid
        assert {target_pid, other_pid} == {call["pid"] for call in read_log()}
        assert target_pid in _group_members(target_pid)
        assert len(_group_members(target_pid)) == 2

        with qtbot.waitSignal(target.finished, timeout=5000) as event:
            target.cancel()
        result = event.args[0]
        assert result.failure == "cancelled"
        assert result.exit_code == 128 + signal.SIGTERM
        assert not result.ok
        assert not result.envelope
        qtbot.waitUntil(lambda: not _group_members(target_pid), timeout=5000)
        assert _group_members(other_pid) == {other_pid}
        assert read_log()[2:] == [{"pid": target_pid, "signal": signal.SIGTERM}]
    finally:
        runner.shutdown(grace=5)
        for call in read_log():
            if (
                "pgid" in call
                and call["pid"] == call["pgid"]
                and _group_members(call["pgid"])
            ):
                with suppress(ProcessLookupError):
                    os.killpg(call["pgid"], signal.SIGTERM)


def test_cancel_before_process_starts(fake_th, runners, qtbot, qtlog):
    program, read_log = fake_th(recorded_call("status-campus-up"))
    run = runners(program).start(commands.status())
    with qtbot.waitSignal(run.finished, timeout=5000) as event:
        run.cancel()
    assert event.args[0].failure == "cancelled"
    assert event.args[0].exit_code is None
    assert run.pid == 0
    assert read_log() == []
    assert not any("QIODevice::read" in r.message for r in qtlog.records)


def test_cancel_during_launcher_start_signals_only_the_child(
    fake_th, runners, qtbot, monkeypatch
):
    program, read_log = fake_th(recorded_call("status-campus-up"))
    script = (
        """
import sys, time
print("ready", file=sys.stderr, flush=True)
time.sleep(20)
"""
        + runner_module._LAUNCHER
    )
    monkeypatch.setattr(runner_module, "_LAUNCHER", script)
    run = runners(program, force_launcher=True).start(commands.status())
    with qtbot.waitSignal(run.stderr_line, timeout=5000):
        pass
    pid = run.pid
    assert pid > 1 and os.getpgid(pid) == os.getpgrp()
    with qtbot.waitSignal(run.finished, timeout=5000) as event:
        run.cancel()
    assert event.args[0].failure == "cancelled"
    assert event.args[0].exit_code is not None
    assert read_log() == []


def test_read_only_command_times_out(fake_th, runners, qtbot):
    program, read_log = fake_th(recorded_call("status-campus-up", wait_signal=True))
    run = runners(program, read_timeout=1.5).start(commands.status())
    result = _result(run, qtbot)
    assert result.failure == "timeout"
    assert result.exit_code == 128 + signal.SIGTERM
    assert read_log()[1:] == [{"pid": read_log()[0]["pid"], "signal": signal.SIGTERM}]


def test_action_has_no_timeout(fake_th, runners, qtbot):
    program, _ = fake_th(recorded_call("holder-start", delay=0.3))
    result = _result(
        runners(program, read_timeout=0.05).start(commands.holder_start("vm")), qtbot
    )
    assert result.ok


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_start_failure_delivered_after_return(runners, qtbot, tmp_path, force_launcher):
    missing = str(tmp_path / "missing")
    run = runners([missing], force_launcher=force_launcher).start(commands.status())
    result = _result(run, qtbot)
    assert result.failure == "start-failed"
    assert result.exit_code is None
    assert result.message
    assert not result.ok


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_start_failure_without_retaining_run(tmp_path, force_launcher):
    script = f"""
from PySide6.QtCore import QCoreApplication
from tunnelholder_gui import commands
from tunnelholder_gui.runner import Runner

app = QCoreApplication([])
runner = Runner(["./missing"], force_launcher={force_launcher})

def done(result):
    print(result.failure, flush=True)
    app.quit()

runner.start(commands.status()).finished.connect(done)
app.exec()
"""
    output = subprocess.check_output(
        [sys.executable, "-c", script], cwd=tmp_path, text=True, timeout=15
    )
    assert output.strip() == "start-failed"


def test_missing_module_has_install_message(fake_th, runners, qtbot):
    step = recorded_call(
        "status-campus-up",
        stdout="",
        stderr=["python: No module named tunnelholder"],
        exit=1,
    )
    program, _ = fake_th(step)
    result = _result(runners(program).start(commands.status()), qtbot)
    assert result.failure == "not-installed"
    assert not result.ok
    assert "Install tunnelholder" in result.message


def test_valid_nonzero_result_keeps_envelope_and_problem(fake_th, runners, qtbot):
    step = recorded_call("status-unavailable")
    program, _ = fake_th(step)
    result = _result(runners(program).start(commands.status()), qtbot)
    assert result.failure is None
    assert not result.ok
    assert result.exit_code == 1
    assert result.envelope == json.loads(step["stdout"])
    assert result.envelope["problems"][0]["message"] in result.message


@pytest.mark.parametrize(
    "stdout,failure", [("Traceback", "no-envelope"), ("{}", "bad-envelope")]
)
def test_refused_result_omits_envelope(fake_th, runners, qtbot, stdout, failure):
    program, _ = fake_th(recorded_call("status-campus-up", stdout=stdout))
    result = _result(runners(program).start(commands.status()), qtbot)
    assert result.failure == failure
    assert not result.ok
    assert result.envelope is None


@pytest.mark.parametrize("scenario", ["config-init-new", "config-init-existing"])
def test_config_init_returns_text_and_exit_status(fake_th, runners, qtbot, scenario):
    step = recorded_call(scenario, stdout="configuration at {HOME}\n")
    program, _ = fake_th(step)
    result = _result(runners(program).start(commands.config_init()), qtbot)
    assert result.envelope is None
    assert result.failure is None
    assert result.ok is (step["exit"] == 0)
    assert result.exit_code == step["exit"]
    assert result.stdout == substitute(step["stdout"])
    assert result.stderr == [substitute(line) for line in step["stderr"]]


def test_terminal_only_invocations_are_never_started(runners):
    runner = runners()
    for invocation in (commands.key_unlock("alice"), commands.ssh("cluster-vm")):
        with pytest.raises(ValueError, match="only run in a terminal"):
            runner.start(invocation)


def test_shutdown_reaps_all_running_commands(fake_th, runners, qtbot):
    program, read_log = fake_th(
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("doctor-namespace", wait_signal=True),
    )
    runner = runners(program)
    runs = [
        runner.start(invocation)
        for invocation in (commands.status(), commands.doctor())
    ]
    results = []
    for run in runs:
        run.finished.connect(results.append)
    qtbot.waitUntil(lambda: len(read_log()) == 2, timeout=5000)
    pids = {run.pid for run in runs}
    assert runner.shutdown(grace=5)
    assert len(results) == 2
    assert all(result.failure == "cancelled" for result in results)
    assert all(run.pid == 0 for run in runs)
    assert all(not _group_members(pid) for pid in pids)
    assert {
        entry["pid"] for entry in read_log() if entry.get("signal") == signal.SIGTERM
    } == pids


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_shutdown_after_child_exit_before_qt_finishes(
    fake_th, runners, qapp, monkeypatch, force_launcher
):
    program, read_log = fake_th(recorded_call("config-check-passing"))
    runner = runners(program, force_launcher=force_launcher)
    run = runner.start(commands.config_check())
    results = []
    run.finished.connect(results.append)

    # Let the command exit without dispatching Qt's finished event.
    qapp.processEvents()
    assert run._process.waitForStarted(5000)
    pid = run.pid
    deadline = time.monotonic() + 5
    while not read_log() or _group_members(pid):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert pid == read_log()[0]["pgid"] and not results

    def deny(pgid, sig):
        assert pgid == pid and sig == signal.SIGTERM
        raise PermissionError(errno.EPERM, "Operation not permitted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "killpg", deny)
        assert runner.shutdown(grace=0)
    qapp.processEvents()
    [result] = results
    assert result.failure == "cancelled" and result.exit_code == 0
    assert run.pid == 0


def test_shutdown_with_start_pending(fake_th, runners, qtbot, qtlog):
    program, read_log = fake_th(recorded_call("status-campus-up"))
    runner = runners(program)
    run = runner.start(commands.status())
    results = []
    run.finished.connect(results.append)
    assert runner.shutdown(grace=5)
    qtbot.wait(20)
    assert len(results) == 1
    assert results[0].failure == "cancelled"
    assert results[0].exit_code is None
    assert read_log() == []
    assert not any("QIODevice::read" in r.message for r in qtlog.records)


def test_shutdown_returns_after_grace_when_command_needs_more_time(runners, qtbot):
    script = """
import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("ready", flush=True, file=sys.stderr)
time.sleep(1.5)
"""
    runner = runners([sys.executable, "-c", script])
    run = runner.start(commands.config_init())
    with qtbot.waitSignal(run.stderr_line, timeout=5000):
        pass
    with qtbot.waitSignal(run.finished, timeout=5000) as event:
        start = time.monotonic()
        assert not runner.shutdown(grace=0.05)
        assert time.monotonic() - start < 0.75
    assert event.args[0].failure == "cancelled"
    assert runner.shutdown(grace=0)


def test_runner_modules_import_qtcore_only():
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from tunnelholder_gui import commands, contract, runner; "
                "assert 'PySide6.QtCore' in sys.modules; "
                "assert 'PySide6.QtGui' not in sys.modules; "
                "assert 'PySide6.QtWidgets' not in sys.modules"
            ),
        ],
        check=True,
        timeout=15,
    )
