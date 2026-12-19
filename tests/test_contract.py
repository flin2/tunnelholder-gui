import json
from pathlib import Path

import pytest
from fake_th.script import load_recording

from tunnelholder_gui.contract import SUPPORTED_MINOR, Refusal, parse

_MAJOR, _MINOR = SUPPORTED_MINOR
_SUPPORTED = f"{_MAJOR}.{_MINOR}"
_SCENARIOS = sorted(
    path.stem for path in (Path(__file__).parent / "fake_th/recordings").glob("*.json")
)


def _envelope(**fields):
    return {
        "tunnelholder": f"{_SUPPORTED}.0",
        "command": "status",
        "ok": True,
        "data": {},
        "problems": [],
        **fields,
    }


@pytest.mark.parametrize("suffix", ["", "a1", "b1", "rc1", ".dev1"])
def test_accepts_supported_release_and_prerelease(suffix):
    envelope = _envelope(tunnelholder=f"{_SUPPORTED}.0{suffix}")
    assert parse(f" \n{json.dumps(envelope)}\n", 0) == envelope


@pytest.mark.parametrize(
    "version",
    [
        f"{_MAJOR}.{_MINOR - 1}.0" if _MINOR else f"{_MAJOR - 1}.99.0",
        f"{_MAJOR}.{_MINOR + 1}.0",
        f"{_MAJOR + 1}.{_MINOR}.0",
        f"{_SUPPORTED}0.0",
        f"{_SUPPORTED}.not-a-version",
    ],
)
def test_version_refusal_names_both_versions_and_fix(version):
    result = parse(json.dumps(_envelope(tunnelholder=version)), 0)
    assert isinstance(result, Refusal)
    assert result.failure == "version-unsupported"
    assert version in result.message
    assert _SUPPORTED in result.message
    assert (
        "Install matching versions of tunnelholder and tunnelholder-gui."
        in result.message
    )


@pytest.mark.parametrize("exit_code", [1, 2])
def test_valid_unsuccessful_envelope_keeps_problems(exit_code):
    envelope = _envelope(
        ok=False,
        problems=[
            {"code": "missing-config", "message": "No configuration.", "fix": None}
        ],
    )
    assert parse(json.dumps(envelope), exit_code) == envelope


@pytest.mark.parametrize("exit_code,ok", [(0, False), (1, True), (0, 1), (2, 0)])
def test_ok_has_to_be_boolean_and_match_exit_status(exit_code, ok):
    result = parse(json.dumps(_envelope(ok=ok)), exit_code)
    assert isinstance(result, Refusal)
    assert result.failure == "bad-envelope"


@pytest.mark.parametrize(
    "envelope",
    [
        [],
        None,
        {},
        _envelope(command=[]),
        _envelope(data=[]),
        _envelope(problems={}),
        _envelope(tunnelholder=2),
        _envelope(unexpected=True),
    ],
)
def test_refuses_wrong_envelope_shape(envelope):
    result = parse(json.dumps(envelope), 0)
    assert isinstance(result, Refusal)
    assert result.failure == "bad-envelope"


@pytest.mark.parametrize(
    "problem",
    [
        "missing-config",
        {"code": "missing-config"},
        {"code": "missing-config", "message": "", "fix": []},
    ],
)
def test_refuses_wrong_problem_shape(problem):
    result = parse(json.dumps(_envelope(ok=False, problems=[problem])), 1)
    assert isinstance(result, Refusal)
    assert result.failure == "bad-envelope"


@pytest.mark.parametrize(
    "output", ["", "Traceback (most recent call last):\n", "{}\n{}", '{"data": NaN}']
)
def test_refuses_missing_or_non_json_output(output):
    result = parse(output, 0)
    assert isinstance(result, Refusal)
    assert result.failure == "no-envelope"


@pytest.mark.parametrize("scenario", _SCENARIOS)
def test_recordings_use_supported_version(scenario):
    recording = load_recording(scenario)
    assert recording["tunnelholder"].split(".")[:2] == list(map(str, SUPPORTED_MINOR))
    for call in recording["calls"]:
        if "--json" in call["argv"]:
            assert parse(call["stdout"], call["exit"]) == json.loads(call["stdout"])
