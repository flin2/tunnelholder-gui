import json
import os
import select
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from fake_th.record import _scenario_home
from fake_th.script import load_recording, recorded_call, substitute, validate_recording

_RECORDINGS = Path(__file__).parent / "fake_th" / "recordings"
_SCENARIOS = sorted(path.stem for path in _RECORDINGS.glob("*.json"))
_MINOR = ".".join(load_recording("status-campus-up")["tunnelholder"].split(".")[:2])

# Public report keys from TunnelHolder's tests/test_report_output.py.
_REPORT_FIELDS = {
    "status": {
        "holders": {"name", "kind", "state", "version", "interface"},
        "tunnels": {
            "name",
            "kind",
            "holder",
            "state",
            "expected",
            "interface",
            "since",
            "path",
            "region",
        },
        "routes": {"alias", "destination", "via", "master", "connection", "pid", "age"},
        "keys": {"name", "fingerprint", "agent", "authorized"},
    },
    "check": {"checks": {"group", "subject", "result", "detail"}},
    "doctor": {"places": {"where", "system", "programs"}},
}
_PROGRAM_FIELDS = {
    "name",
    "required",
    "found",
    "version",
    "minimum",
    "known_good",
    "install",
}
_PROBLEM_FIELDS = {"code", "message", "fix"}


def _run(program, argv, *, env=None):
    return subprocess.run(
        [*program, *argv],
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=15,
        check=False,
    )


@contextmanager
def _spawn(program, argv):
    with subprocess.Popen(
        [*program, *argv],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    ) as process:
        try:
            yield process
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=15)


def _stderr_line(process):
    assert select.select([process.stderr], [], [], 15)[0], "no stderr line"
    return process.stderr.readline()


def _step(*argv, stdout="", stderr=(), exit=0, **controls):
    return {
        "argv": list(argv),
        "env": {},
        "stdout": stdout,
        "stderr": list(stderr),
        "exit": exit,
        **controls,
    }


def _reply(scenario, index=0):
    return json.loads(recorded_call(scenario, index)["stdout"])


def test_short_recording_homes_are_private_and_cleaned_up_after_failure(tmp_path):
    with _scenario_home(tmp_path) as first:
        marker = first / "marker"
        marker.touch()
        with pytest.raises(RuntimeError, match="capture failed"):
            with _scenario_home(tmp_path) as second:
                assert first != second
                assert len(os.fsencode(second.name)) == 2
                assert second.stat().st_mode & 0o077 == 0
                raise RuntimeError("capture failed")
        assert not second.exists()
        assert marker.is_file()
    assert not first.exists()


@pytest.mark.parametrize("scenario", _SCENARIOS)
def test_recording_replays(scenario, fake_th):
    recording = load_recording(scenario)
    validate_recording(recording, _MINOR)
    assert recording["scenario"] == scenario
    program, read_log = fake_th(*recording["calls"])

    for call in recording["calls"]:
        argv = [substitute(arg) for arg in call["argv"]]
        env = {
            **os.environ,
            **{key: substitute(value) for key, value in call["env"].items()},
        }
        result = _run(program, argv, env=env)
        assert result.returncode == call["exit"], result.stderr
        assert result.stdout == substitute(
            call["stdout"], json_string="--json" in argv
        ).encode("utf-8", "surrogateescape")
        stderr = "".join(f"{substitute(line)}\n" for line in call["stderr"])
        assert result.stderr == stderr.encode("utf-8", "surrogateescape")
    assert len(read_log()) == len(recording["calls"])


@pytest.mark.parametrize("scenario", _SCENARIOS)
def test_recording_contract_and_paths(scenario):
    text = (_RECORDINGS / f"{scenario}.json").read_text(encoding="utf-8")
    for path in ("/home/", "/Users/", "/tmp/", "/var/", "/private/"):
        assert path not in text
    recording = json.loads(text)
    validate_recording(recording, _MINOR)
    assert text == json.dumps(recording, indent=2, sort_keys=True) + "\n"

    for call in recording["calls"]:
        if "--json" not in call["argv"]:
            continue
        envelope = json.loads(call["stdout"])
        assert all(
            problem.keys() == _PROBLEM_FIELDS for problem in envelope["problems"]
        )
        command = envelope["command"]
        words = command.split()
        assert words == call["argv"][: len(words)]
        data = envelope["data"]
        if not data or command not in _REPORT_FIELDS:
            continue
        expected = _REPORT_FIELDS[command]
        assert data.keys() == expected.keys()
        for field, row_keys in expected.items():
            assert isinstance(data[field], list)
            for row in data[field]:
                if field == "places" and "namespace" in row:
                    assert row.keys() == row_keys | {"namespace"}
                    assert row["namespace"].keys() == {"available", "reason", "detail"}
                else:
                    assert row.keys() == row_keys
                if field == "places":
                    assert all(
                        program.keys() == _PROGRAM_FIELDS for program in row["programs"]
                    )


def test_accepts_the_requested_minor_only():
    recording = load_recording("status-campus-up")
    validate_recording(recording, _MINOR)
    major, minor = map(int, _MINOR.split("."))
    with pytest.raises(ValueError, match="outside minor"):
        validate_recording(recording, f"{major}.{minor + 1}")


@pytest.mark.parametrize("state", ("up", "degraded", "down"))
def test_campus_and_tailscale_status(state):
    data = _reply(f"status-campus-{state}")["data"]
    assert {(row["name"], row["state"]) for row in data["holders"]} == {
        ("vm", "running")
    }
    assert {(row["name"], row["kind"], row["state"]) for row in data["tunnels"]} == {
        ("campus", "anyconnect", state),
        ("lab", "tailscale", "up"),
    }


def test_holder_route_and_key_scenarios():
    for state in ("stopped", "missing", "unreachable"):
        data = _reply(f"status-vm-{state}")["data"]
        assert data["holders"][0]["state"] == state
        assert data["tunnels"][0]["state"] == "unknown"
    unreachable = _reply("status-office-unreachable")["data"]["holders"]
    assert any(
        row["name"] == "office" and row["state"] == "unreachable" for row in unreachable
    )
    lab = _reply("status-tailscale-ssh")["data"]
    assert [(row["name"], row["kind"]) for row in lab["holders"]] == [("lab", "ssh")]
    assert [(row["holder"], row["state"]) for row in lab["tunnels"]] == [("lab", "up")]
    shared = _reply("status-campus-two-holders")["data"]["tunnels"]
    assert {(row["name"], row["holder"], row["state"]) for row in shared} == {
        ("campus", "vm", "up"),
        ("campus", "office", "up"),
    }
    routes = _reply("status-routes")["data"]["routes"]
    assert {(row["alias"], row["connection"]) for row in routes} == {
        ("cluster", "open"),
        ("vm", "closed"),
    }
    assert _reply("status-keys")["data"]["keys"][0]["authorized"] is False
    assert _reply("status-keys", 1)["data"]["keys"][0]["authorized"] is True


def test_missing_and_unavailable_status():
    for scenario, exit_code, problem in (
        ("status-missing-config", 2, "missing-config"),
        ("status-unavailable", 1, "status-unavailable"),
    ):
        call = recorded_call(scenario)
        assert call["exit"] == exit_code
        reply = json.loads(call["stdout"])
        assert [item["code"] for item in reply["problems"]] == [problem]
        assert bool(reply["data"]) is (exit_code == 1)


def test_check_scenarios():
    passing = _reply("check-passing")
    assert passing["ok"]
    assert {row["result"] for row in passing["data"]["checks"]} == {"ok"}
    no_login = recorded_call("check-passing", 1)
    assert no_login["argv"] == ["check", "vm", "--no-login", "--json"]
    rows = json.loads(no_login["stdout"])["data"]["checks"]
    assert any(row["group"] == "logins" and row["result"] == "skipped" for row in rows)
    for scenario, group, code in (
        ("check-holder-failure", "holders", "holder-stopped"),
        ("check-alias-failure", "aliases", "alias-mismatch"),
    ):
        reply = _reply(scenario)
        assert [item["code"] for item in reply["problems"]] == [code]
        failed = [row for row in reply["data"]["checks"] if row["result"] == "fail"]
        assert [(row["group"], row["subject"]) for row in failed] == [(group, "vm")]
        if group == "aliases":
            assert any(
                row["group"] == "holders" and row["result"] == "skipped"
                for row in reply["data"]["checks"]
            )


def test_doctor_scenarios():
    missing = _reply("doctor-missing-programs")
    assert [problem["code"] for problem in missing["problems"]] == [
        "program-missing"
    ] * 2
    assert {
        (place["where"], program["name"])
        for place in missing["data"]["places"]
        for program in place["programs"]
        if not program["found"]
    } == {("client", "openconnect-sso"), ("vm", "openconnect")}
    namespace = _reply("doctor-namespace")
    assert namespace["ok"]
    assert any(
        place["where"] == "office" and place["namespace"]["available"]
        for place in namespace["data"]["places"]
    )


def test_config_scenarios():
    assert _reply("config-check-passing")["ok"] is True
    assert _reply("config-check-failing")["ok"] is False
    assert _reply("config-path-existing")["data"]["exists"] is True
    assert _reply("config-path-missing")["data"]["exists"] is False
    override = recorded_call("config-path-override")
    assert override["env"] == {"TUNNELHOLDER_CONFIG": "{HOME}/config files/config.toml"}
    assert json.loads(override["stdout"])["data"] == {
        "path": override["env"]["TUNNELHOLDER_CONFIG"],
        "exists": True,
    }
    for scenario, exit_code in (("config-init-new", 0), ("config-init-existing", 1)):
        call = recorded_call(scenario)
        assert (call["argv"], call["exit"], call["stdout"]) == (
            ["config", "init"],
            exit_code,
            "",
        )
        assert call["stderr"]


def test_action_scenarios():
    for scenario, argv, data in (
        ("holder-start", ["holder", "start", "vm", "--json"], {"holder": "vm"}),
        ("holder-stop", ["holder", "stop", "vm", "--json"], {"holder": "vm"}),
        (
            "master-down",
            ["master", "down", "cluster", "--json"],
            {"routes": [{"alias": "cluster", "result": "closed"}]},
        ),
        ("key-lock", ["key", "lock", "alice", "--json"], {"key": "alice"}),
    ):
        call = recorded_call(scenario)
        assert (call["argv"], call["exit"]) == (argv, 0), call
        assert json.loads(call["stdout"])["data"] == data
    usage = recorded_call("unknown-option")
    assert usage["exit"] == 2
    assert [problem["code"] for problem in json.loads(usage["stdout"])["problems"]] == [
        "usage"
    ]


def test_unmatched_repeat_and_order(fake_th):
    program, read_log = fake_th(
        _step("status", stdout="first"),
        _step("status", stdout="second"),
        _step("doctor", stdout="again", repeat=True),
    )
    assert _run(program, ["status"]).stdout == b"first"
    assert _run(program, ["status"]).stdout == b"second"
    unmatched = _run(program, ["status"])
    assert (unmatched.returncode, unmatched.stderr) == (
        99,
        b"fake th: no step for ['status']\n",
    )
    for _ in range(3):
        assert _run(program, ["doctor"]).stdout == b"again"
    assert [entry["argv"] for entry in read_log()] == [["status"]] * 3 + [
        ["doctor"]
    ] * 3


def test_concurrent_calls_consume_only_their_matching_steps(fake_th):
    arguments = ["status", "doctor"] * 6
    program, read_log = fake_th(
        *[
            _step(arg, stdout=str(index), delay=0.05)
            for index, arg in enumerate(arguments)
        ]
    )

    def invoke(arg):
        result = _run(program, [arg])
        assert result.returncode == 0, result.stderr
        return int(result.stdout), arg

    with ThreadPoolExecutor(max_workers=8) as pool:
        observed = list(pool.map(invoke, reversed(arguments)))
    assert sorted(observed) == list(enumerate(arguments))
    log = read_log()
    assert len({entry["pid"] for entry in log}) == len(arguments)
    assert sorted(entry["argv"][0] for entry in log) == sorted(arguments)


def test_log_and_placeholder_expansion(fake_th, monkeypatch, tmp_path):
    home = tmp_path / 'alice "files" é'
    path = home / "config files" / "config.toml"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TUNNELHOLDER_CONFIG", str(path))
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "never")
    program, read_log = fake_th(
        _step(
            "config",
            "path",
            "{HOME}",
            "--json",
            stdout='{"path":"{HOME}/config files/config.toml","python":"{PYTHON}"}\n',
            stderr=["configuration at {HOME}"],
        )
    )
    argv = ["config", "path", str(home), "--json"]
    with _spawn(program, argv) as process:
        stdout, stderr = process.communicate(timeout=15)
        assert process.returncode == 0
        assert json.loads(stdout) == {"path": str(path), "python": program[0]}
        assert stderr.decode() == f"configuration at {home}\n"
        assert read_log() == [
            {
                "argv": argv,
                "pid": process.pid,
                "pgid": process.pid,
                "sid": process.pid,
                "tty": False,
                "stdin": "null",
                "config": str(path),
                "askpass": "never",
            }
        ]


def test_delay_and_stderr_interval(fake_th):
    program, _ = fake_th(
        _step(
            "status",
            stdout="done",
            stderr=["one", "two"],
            delay=0.4,
            stderr_interval=0.4,
        )
    )
    start = time.monotonic()
    with _spawn(program, ["status"]) as process:
        assert _stderr_line(process) == b"one\n"
        assert _stderr_line(process) == b"two\n"
        assert time.monotonic() - start >= 0.35
        assert process.communicate(timeout=15) == (b"done", b"")
    assert time.monotonic() - start >= 0.75


def test_wait_signal_logs_term_and_exits(fake_th):
    program, read_log = fake_th(
        _step("status", stdout="unused", stderr=["ready"], wait_signal=True)
    )
    with _spawn(program, ["status"]) as process:
        assert _stderr_line(process) == b"ready\n"
        process.terminate()
        assert process.communicate(timeout=15) == (b"", b"")
        assert process.returncode == 143
        assert read_log()[1:] == [{"pid": process.pid, "signal": signal.SIGTERM}]


def test_both_pipes_outlive_the_process_and_expire(fake_th):
    program, _ = fake_th(_step("status", hold_pipes=1.5))
    with _spawn(program, ["status"]) as process:
        assert process.wait(timeout=15) == 0
        assert not select.select([process.stdout, process.stderr], [], [], 0.1)[0]
        assert process.communicate(timeout=15) == (b"", b"")


def test_group_signal_releases_the_waiting_process_and_held_pipes(fake_th):
    program, read_log = fake_th(
        _step("status", stderr=["ready"], wait_signal=True, hold_pipes=30)
    )
    with _spawn(program, ["status"]) as process:
        assert _stderr_line(process) == b"ready\n"
        os.killpg(process.pid, signal.SIGTERM)
        assert process.communicate(timeout=15) == (b"", b"")
        assert process.returncode == 143
        assert read_log()[1] == {"pid": process.pid, "signal": signal.SIGTERM}
