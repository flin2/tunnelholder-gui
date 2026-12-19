import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from tunnelholder_gui import _upgrade


def managed(tmp_path, manager="uv", backend="pip"):
    root = tmp_path / "venvs" / "tunnelholder-gui"
    root.mkdir(parents=True)
    if manager == "uv":
        (root / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{name = "tunnelholder-gui"}]\n'
        )
    else:
        (root / "pipx_metadata.json").write_text(
            json.dumps(
                {
                    "backend": backend,
                    "main_package": {
                        "package": _upgrade.PACKAGE,
                        "package_or_url": _upgrade.PACKAGE,
                    },
                }
            )
        )
    return root


@pytest.mark.parametrize(
    ("manager", "backend", "option"),
    [
        ("uv", "", None),
        ("pipx", "uv", "--pip-args=--upgrade-package=tunnelholder"),
        ("pipx", "pip", "--pip-args=--upgrade-strategy=eager"),
    ],
)
def test_manager_scoped_to_current_tool(
    tmp_path, monkeypatch, manager, backend, option
):
    prefix = managed(tmp_path, manager, backend)
    assert _upgrade.installer(prefix) == manager
    run = Mock(return_value=True)
    monkeypatch.setattr(_upgrade, "_run", run)
    monkeypatch.setattr(_upgrade, "executable", lambda name: "/bin/" + name)
    assert _upgrade.upgrade("python", prefix, manager, "{}") is None
    install, verify, check = run.call_args_list
    argv, _, env = install.args
    assert argv[0] == "/bin/" + manager
    if option:
        assert argv[-1] == option
        assert env["PIPX_HOME"] == str(tmp_path)
    else:
        assert argv[1:] == ["tool", "upgrade", "tunnelholder-gui"]
        assert env["UV_TOOL_DIR"] == str(prefix.parent)
    assert verify.args[0][:3] == ["python", "-I", "-c"]
    assert check.args[0][-2:] == ["tunnelholder_gui", "--check"]


def test_unknown_or_pinned_installation(tmp_path):
    prefix = managed(tmp_path)
    receipt = prefix / "uv-receipt.toml"
    for contents in [
        "[broken",
        '[tool]\nrequirements = [{name="tunnelholder-gui",specifier="==0.1.1"}]',
    ]:
        receipt.write_text(contents)
        assert _upgrade.installer(prefix) is None
    assert _upgrade.installer(Path("unmanaged")) is None


def test_uv_constraint_keeps_updates_manual(tmp_path):
    prefix = managed(tmp_path)
    receipt = prefix / "uv-receipt.toml"
    with receipt.open("a") as stream:
        stream.write('constraints = [{name="tunnelholder-gui",specifier="==0.1.1"}]\n')
    assert _upgrade.installer(prefix) is None


def test_pipx_pin_blocks_even_a_previously_approved_update(tmp_path, monkeypatch):
    prefix = managed(tmp_path, "pipx")
    assert _upgrade.installer(prefix) == "pipx"
    receipt = prefix / "pipx_metadata.json"
    metadata = json.loads(receipt.read_text())
    metadata["main_package"]["pinned"] = True
    receipt.write_text(json.dumps(metadata))
    assert _upgrade.installer(prefix) is None
    monkeypatch.setattr(_upgrade, "executable", lambda name: "/bin/" + name)
    run = Mock()
    monkeypatch.setattr(_upgrade, "_run", run)
    assert _upgrade.upgrade("python", prefix, "pipx", "{}") == "installer"
    run.assert_not_called()


@pytest.mark.parametrize("step,reason", [(0, "install"), (1, "version"), (2, "check")])
def test_failures_are_distinguished(tmp_path, monkeypatch, step, reason):
    monkeypatch.setattr(_upgrade, "executable", lambda name: "/bin/uv")
    monkeypatch.setattr(_upgrade, "_run", Mock(side_effect=[True] * step + [False]))
    assert _upgrade.upgrade("python", managed(tmp_path), "uv", "{}") == reason


def test_helper_never_starts_on_unapproved_exit(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            _upgrade.__file__,
            "0",
            "missing",
            str(tmp_path),
            "uv",
            "{}",
        ],
        input=b"",
        timeout=10,
    )
    assert result.returncode == 0
