"""Play the first available step matching the supplied arguments."""

import fcntl
import json
import os
import runpy
import signal
import stat
import sys
import time
from pathlib import Path

# Safe-path Python children do not add this script's directory to sys.path.
substitute = runpy.run_path(str(Path(__file__).with_name("script.py")))["substitute"]

_WAIT_SIGNALS = {signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM}


def _has_tty():
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    os.close(fd)
    return True


def _stdin_kind():
    try:
        entry = os.fstat(0)
    except OSError:
        return "closed"
    if stat.S_ISCHR(entry.st_mode) and entry.st_rdev == os.stat(os.devnull).st_rdev:
        return "null"
    if os.isatty(0):
        return "tty"
    if stat.S_ISFIFO(entry.st_mode):
        return "pipe"
    if stat.S_ISREG(entry.st_mode):
        return "file"
    if stat.S_ISSOCK(entry.st_mode):
        return "socket"
    return "other"


def _log(file, entry):
    file.write(json.dumps(entry) + "\n")
    file.flush()


def _select(steps, argv, log):
    state = log.with_suffix(log.suffix + ".state")
    with log.open("a", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        consumed = (
            json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
        )
        step = None
        for index, candidate in enumerate(steps):
            if (
                index in consumed
                or [substitute(arg) for arg in candidate["argv"]] != argv
            ):
                continue
            if not candidate.get("repeat"):
                pending = state.with_suffix(state.suffix + ".new")
                pending.write_text(json.dumps([*consumed, index]), encoding="utf-8")
                pending.replace(state)
            step = candidate
            break
        if step and step.get("wait_signal"):
            # Block before publishing the PID so an immediate signal is still received.
            signal.pthread_sigmask(signal.SIG_BLOCK, _WAIT_SIGNALS)
        if step and (seconds := step.get("hold_pipes")):
            _hold_pipes(seconds, file.fileno())
        _log(
            file,
            {
                "argv": argv,
                "pid": os.getpid(),
                "pgid": os.getpgrp(),
                "sid": os.getsid(0),
                "tty": _has_tty(),
                "stdin": _stdin_kind(),
                "config": os.environ.get("TUNNELHOLDER_CONFIG"),
                "askpass": os.environ.get("SSH_ASKPASS_REQUIRE"),
            },
        )
        return step


def _hold_pipes(seconds, log_fd):
    # The child starts its timer when the parent exits and the pipe closes.
    read_end, write_end = os.pipe()
    if os.fork() == 0:
        try:
            os.close(log_fd)
            os.close(write_end)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, _WAIT_SIGNALS)
            os.read(read_end, 1)
            os.close(read_end)
            time.sleep(seconds)
        finally:
            os._exit(0)
    os.close(read_end)


def main(argv):
    script = Path(os.environ["FAKE_TH_SCRIPT"])
    log = Path(os.environ["FAKE_TH_LOG"])
    steps = json.loads(script.read_text(encoding="utf-8"))["steps"]
    step = _select(steps, argv, log)
    if step is None:
        print(f"fake th: no step for {argv!r}", file=sys.stderr)
        return 99

    for index, line in enumerate(step["stderr"]):
        if index:
            time.sleep(step.get("stderr_interval", 0))
        sys.stderr.buffer.write(
            (substitute(line) + "\n").encode("utf-8", "surrogateescape")
        )
        sys.stderr.buffer.flush()
    if step.get("wait_signal"):
        received = signal.sigwait(_WAIT_SIGNALS)
        with log.open("a", encoding="utf-8") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            _log(file, {"pid": os.getpid(), "signal": received})
        return 128 + received

    time.sleep(step.get("delay", 0))
    stdout = substitute(step["stdout"], json_string="--json" in argv)
    sys.stdout.buffer.write(stdout.encode("utf-8", "surrogateescape"))
    sys.stdout.buffer.flush()
    return step["exit"]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
