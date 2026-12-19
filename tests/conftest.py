import fcntl
import json
import os
import sys
from itertools import count
from pathlib import Path
from uuid import uuid4

import pytest
from fake_th.script import write_script

os.environ["QT_QPA_PLATFORM"] = "offscreen"


@pytest.fixture(autouse=True)
def isolate_home_and_settings(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings

    xdg_paths = {name: tmp_path for name in os.environ if name.startswith("XDG_")}
    xdg_paths.update(
        XDG_CACHE_HOME=tmp_path / ".cache",
        XDG_CONFIG_HOME=tmp_path / ".config",
        XDG_CONFIG_DIRS=tmp_path / "etc",
        XDG_DATA_HOME=tmp_path / ".local" / "share",
        XDG_DATA_DIRS=tmp_path / "share",
        XDG_RUNTIME_DIR=tmp_path / "runtime",
        XDG_STATE_HOME=tmp_path / ".local" / "state",
    )
    xdg_paths["XDG_RUNTIME_DIR"].mkdir(mode=0o700)

    ini_format = QSettings.Format.IniFormat
    previous_format = QSettings.defaultFormat()
    paths = {QSettings.Scope.UserScope: xdg_paths["XDG_CONFIG_HOME"]}
    # Linux uses XDG_CONFIG_DIRS for the default system-scope fallback.
    if sys.platform == "darwin":
        paths[QSettings.Scope.SystemScope] = xdg_paths["XDG_CONFIG_DIRS"]

    # Query fileName with a unique organization to obtain the current path.
    organization = uuid4().hex
    previous_paths = {
        scope: Path(QSettings(ini_format, scope, organization).fileName()).parent
        for scope in paths
    }

    monkeypatch.setenv("HOME", str(tmp_path))
    for name, path in xdg_paths.items():
        monkeypatch.setenv(name, str(path))
    try:
        QSettings.setDefaultFormat(ini_format)
        for scope, path in paths.items():
            QSettings.setPath(ini_format, scope, str(path))
        yield
    finally:
        for scope, path in previous_paths.items():
            QSettings.setPath(ini_format, scope, str(path))
        QSettings.setDefaultFormat(previous_format)


@pytest.fixture
def fake_th(monkeypatch, tmp_path):
    """Install replay steps and return the program prefix and a log reader."""
    executable = Path(__file__).resolve().parent / "fake_th" / "fake_th.py"
    runs = count()

    def configure(*steps):
        directory = tmp_path / f"fake-th-{next(runs)}"
        directory.mkdir()
        script = directory / "script.json"
        log = directory / "calls.jsonl"
        write_script(script, *steps)
        log.touch()
        monkeypatch.setenv("FAKE_TH_SCRIPT", str(script))
        monkeypatch.setenv("FAKE_TH_LOG", str(log))

        def read_log():
            with log.open(encoding="utf-8") as file:
                fcntl.flock(file, fcntl.LOCK_SH)
                return [json.loads(line) for line in file]

        return [sys.executable, str(executable)], read_log

    return configure
