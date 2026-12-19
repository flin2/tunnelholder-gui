"""Run TunnelHolder in the Qt event loop with a separate process group."""

import errno
import math
import os
import signal
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, Signal

from . import contract
from .commands import Invocation

_LAUNCHER_PREFIX = "TunnelHolder GUI launcher: "
_LAUNCHER_EXIT = 125
_LAUNCHER = f"""
import os, sys
try:
    os.setsid()
    os.execv(sys.argv[1], sys.argv[1:])
except OSError as error:
    print({_LAUNCHER_PREFIX!r} + str(error), file=sys.stderr)
    sys.exit({_LAUNCHER_EXIT})
"""
_StopReason = Literal["cancelled", "timeout"]
_Failure = Literal[
    "start-failed",
    "not-installed",
    "no-envelope",
    "bad-envelope",
    "version-unsupported",
    "cancelled",
    "timeout",
]
_STOP_MESSAGES = {
    "cancelled": "The TunnelHolder command was cancelled.",
    "timeout": "The TunnelHolder command timed out.",
}


@dataclass(frozen=True)
class Result:
    invocation: Invocation
    exit_code: int | None
    envelope: contract.Envelope | None
    stdout: str
    stderr: list[str]
    failure: _Failure | None
    message: str

    @property
    def ok(self) -> bool:
        return self.failure is None and self.exit_code == 0


class Run(QObject):
    stderr_line = Signal(str)
    finished = Signal(object)

    def __init__(
        self,
        owner: "Runner",
        invocation: Invocation,
        argv: Sequence[str],
    ) -> None:
        super().__init__(owner)
        self._invocation = invocation
        self._launcher = owner._launcher
        self._begun = False
        self._done = False
        self._stop_reason: _StopReason | None = None
        self._stderr: list[str] = []
        self._pending_stderr = b""

        self._process = QProcess(self)
        self._process.setProcessChannelMode(
            QProcess.ProcessChannelMode.SeparateChannels
        )
        self._process.setStandardInputFile(QProcess.nullDevice())
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("SSH_ASKPASS_REQUIRE", "never")
        environment.insert("PYTHONSAFEPATH", "1")
        self._process.setProcessEnvironment(environment)

        if self._launcher:
            argv = (sys.executable, "-c", _LAUNCHER, *argv)
        else:
            self._process.setUnixProcessParameters(owner._session_flag)
        self._process.setProgram(argv[0])
        self._process.setArguments(list(argv[1:]))
        self._process.started.connect(self._started)
        self._process.readyReadStandardError.connect(self._read_stderr)
        self._process.errorOccurred.connect(self._process_error)
        self._process.finished.connect(self._exited)

        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.setTimerType(Qt.TimerType.PreciseTimer)
        self._deadline.setInterval(math.ceil(owner._read_timeout * 1000))
        self._deadline.timeout.connect(self._timed_out)

    @property
    def pid(self) -> int:
        return self._process.processId()

    def cancel(self) -> None:
        self._stop("cancelled")

    def _start(self) -> None:
        if self._done:
            return
        if self._stop_reason is not None:
            self._complete(None)
            return
        self._begun = True
        if self._invocation.read_only:
            self._deadline.start()
        self._process.start()

    def _started(self) -> None:
        if self._stop_reason is not None:
            self._signal_group()

    def _timed_out(self) -> None:
        self._stop("timeout")

    def _stop(self, reason: _StopReason) -> None:
        if self._done or self._stop_reason is not None:
            return
        self._stop_reason = reason
        if self._process.state() == QProcess.ProcessState.Running:
            self._signal_group()

    def _signal_group(self) -> None:
        pid = self.pid
        if pid <= 1:
            return
        try:
            self._terminate_group(pid)
        except PermissionError as error:
            # macOS can report EPERM for a group containing only zombies.
            if error.errno != errno.EPERM or not self._process.waitForFinished(0):
                raise

    @staticmethod
    def _terminate_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            # A newly started launcher can still be between exec and setsid.
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
            # Cover a setsid that raced with the first group signal.
            with suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGTERM)

    def _wait(self, deadline: float) -> None:
        if self._done:
            return
        if not self._begun:
            self._complete(None)
            return
        milliseconds = max(0, math.ceil((deadline - time.monotonic()) * 1000))
        self._process.waitForFinished(milliseconds)

    def _read_stderr(self, *, final: bool = False) -> None:
        self._pending_stderr += bytes(self._process.readAllStandardError())
        while b"\n" in self._pending_stderr:
            line, _, self._pending_stderr = self._pending_stderr.partition(b"\n")
            self._emit_line(line.removesuffix(b"\r"))
        if final and self._pending_stderr:
            line, self._pending_stderr = self._pending_stderr, b""
            self._emit_line(line)

    def _emit_line(self, line: bytes) -> None:
        text = line.decode("utf-8", errors="replace")
        self._stderr.append(text)
        self.stderr_line.emit(text)

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._complete(None, self._process.errorString())

    def _exited(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self._complete(exit_code)

    def _complete(self, exit_code: int | None, start_error: str | None = None) -> None:
        if self._done:
            return
        self._done = True
        self._deadline.stop()
        stdout = ""
        if self._begun:
            stdout = bytes(self._process.readAllStandardOutput()).decode(
                "utf-8", errors="replace"
            )
            self._read_stderr(final=True)
        result = self._result(exit_code, stdout, start_error)
        owner = self.parent()
        owner._runs.discard(self)
        self.finished.emit(result)
        # Keep QProcess alive until its signal returns, even if nobody kept the Run.
        QTimer.singleShot(0, self, lambda: self.setParent(None))

    def _result(
        self, exit_code: int | None, stdout: str, start_error: str | None
    ) -> Result:
        envelope = None
        failure: _Failure | None = self._stop_reason
        if self._launcher and exit_code == _LAUNCHER_EXIT:
            for line in self._stderr:
                if line.startswith(_LAUNCHER_PREFIX):
                    start_error = line.removeprefix(_LAUNCHER_PREFIX)
                    exit_code = None
                    break

        if failure is not None:
            message = _STOP_MESSAGES[failure]
        elif exit_code is None:
            failure = "start-failed"
            message = (
                f"Could not start TunnelHolder ({start_error})."
                if start_error
                else "Could not start TunnelHolder."
            )
        elif any("No module named tunnelholder" in line for line in self._stderr):
            failure = "not-installed"
            message = "Install tunnelholder in the GUI's Python environment."
        elif self._invocation.json:
            parsed = contract.parse(stdout, exit_code)
            if isinstance(parsed, contract.Refusal):
                failure, message = parsed.failure, parsed.message
            else:
                envelope = parsed
                message = _outcome(exit_code, envelope)
        else:
            message = _outcome(exit_code)

        return Result(
            self._invocation,
            exit_code,
            envelope,
            "" if self._invocation.json else stdout,
            self._stderr,
            failure,
            message,
        )


def _outcome(exit_code: int, envelope: contract.Envelope | None = None) -> str:
    if exit_code == 0:
        return "The TunnelHolder command completed."
    if envelope and envelope["problems"]:
        problem = envelope["problems"][0]
        if problem["fix"]:
            return f"{problem['message']} {problem['fix']}"
        return problem["message"]
    return f"The TunnelHolder command exited with status {exit_code}."


class Runner(QObject):
    def __init__(
        self,
        program: Sequence[str] = (sys.executable, "-m", "tunnelholder"),
        parent: QObject | None = None,
        *,
        force_launcher: bool = False,
        read_timeout: float = 180.0,
    ) -> None:
        super().__init__(parent)
        self._program = tuple(program)
        if not self._program or not self._program[0]:
            raise ValueError("Runner needs a program to start.")
        self._read_timeout = read_timeout
        self._session_flag = getattr(
            getattr(QProcess, "UnixProcessFlag", None), "CreateNewSession", None
        )
        self._launcher = (
            force_launcher
            or self._session_flag is None
            or not hasattr(QProcess, "setUnixProcessParameters")
        )
        self._runs: set[Run] = set()

    def start(self, invocation: Invocation) -> Run:
        if invocation.gui_argv is None:
            raise ValueError(f"{invocation.name} can only run in a terminal.")
        run = Run(self, invocation, self._program + invocation.gui_argv)
        self._runs.add(run)
        QTimer.singleShot(0, run, run._start)
        return run

    def shutdown(self, grace: float = 30.0) -> bool:
        """Cancel active runs and report whether they finished in time."""
        deadline = time.monotonic() + grace
        runs = tuple(self._runs)
        for run in runs:
            run.cancel()
        for run in runs:
            run._wait(deadline)
        return not self._runs
