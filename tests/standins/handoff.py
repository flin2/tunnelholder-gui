"""Record each handoff program and replay its ordinary command execution."""

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path


def _is_null(descriptor):
    file = os.fstat(descriptor)
    return stat.S_ISCHR(file.st_mode) and file.st_rdev == os.stat(os.devnull).st_rdev


def main():
    program, *argv = sys.argv[1:]
    log = Path(os.environ["HANDOFF_LOG_DIR"]) / f"{program}.json"
    temporary = log.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {
                "argv": argv,
                "config": os.environ.get("TUNNELHOLDER_CONFIG"),
                "askpass": os.environ.get("SSH_ASKPASS_REQUIRE"),
                "safe_path": sys.flags.safe_path,
                "pid": os.getpid(),
                "sid": os.getsid(0),
                "pgid": os.getpgrp(),
                "null_stdio": [_is_null(fd) for fd in (0, 1, 2)],
            }
        ),
        encoding="utf-8",
    )
    temporary.replace(log)

    if program in {"interpreter", "ssh"}:
        return 0
    if program == "linger":
        # A failure after startup must not lead to a second launch.
        time.sleep(1.5)
        return 1
    if program == "osascript":
        mode = os.environ.get("HANDOFF_OSASCRIPT_MODE")
        if mode == "fail":
            return 2
        if mode == "wait":
            time.sleep(30)
            return 0
        command = ["sh", "-c", argv[-1]]
    else:
        command = argv[argv.index("sh") :]

    # Simulate pressing Enter in the terminal after the command completes.
    return subprocess.run(command, input=b"\n", check=False, timeout=5).returncode


if __name__ == "__main__":
    raise SystemExit(main())
