import errno
import os
import pty
import select
import signal
import subprocess
import sys
import time
from contextlib import suppress

import pytest
from fake_th.script import recorded_call

_SCRIPT = """
import os, sys
from PySide6.QtCore import QCoreApplication, QTimer
from tunnelholder_gui import commands
from tunnelholder_gui.runner import Runner

fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
os.close(fd)
app = QCoreApplication([])
runner = Runner(sys.argv[2:], force_launcher=sys.argv[1] == "True")
results = []
run = runner.start(commands.status())
run.finished.connect(results.append)
run.finished.connect(app.quit)
QTimer.singleShot(8000, app.quit)
try:
    app.exec()
    assert len(results) == 1 and results[0].ok, results
finally:
    runner.shutdown(grace=3)
"""


def _wait_child(pid, fd):
    deadline = time.monotonic() + 15
    output = bytearray()
    while time.monotonic() < deadline:
        if select.select([fd], [], [], 0.05)[0]:
            try:
                output.extend(os.read(fd, 4096))
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
        reaped, status = os.waitpid(pid, os.WNOHANG)
        if reaped:
            return status, output.decode("utf-8", errors="replace")
    raise TimeoutError(output.decode("utf-8", errors="replace"))


def _run_with_pty(args):
    argv = [sys.executable, "-c", _SCRIPT, *args]
    pid, terminal = pty.fork()
    if pid == 0:
        try:
            os.execv(sys.executable, argv)
        finally:
            os._exit(127)

    status = None
    try:
        status, output = _wait_child(pid, terminal)
        assert os.waitstatus_to_exitcode(status) == 0, output
    finally:
        os.close(terminal)
        if status is None:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


@pytest.mark.parametrize("force_launcher", [False, True], ids=["qt", "launcher"])
def test_background_th_cannot_open_the_gui_controlling_terminal(
    fake_th, force_launcher
):
    program, read_log = fake_th(recorded_call("status-campus-up"))
    # A fresh interpreter keeps the PTY fork outside the pytest worker's threads.
    subprocess.run(
        [sys.executable, __file__, str(force_launcher), *program],
        check=True,
        timeout=20,
    )
    [call] = read_log()
    assert call["tty"] is False
    assert call["stdin"] == "null"
    assert call["sid"] == call["pgid"] == call["pid"]


if __name__ == "__main__":
    _run_with_pty(sys.argv[1:])
