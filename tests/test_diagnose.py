import json

import pytest
from fake_th.script import recorded_call

from tunnelholder_gui.diagnose import doctor_rows, holder_reason, pair_check


def _report(scenario, index=0):
    return json.loads(recorded_call(scenario, index)["stdout"])


def test_passing_check_rows_remain_in_report_order():
    envelope = _report("check-passing", 1)
    pairs = pair_check(envelope)
    assert [row for row, _ in pairs] == envelope["data"]["checks"]
    assert all(problem is None for _, problem in pairs)
    assert holder_reason(envelope, "vm").message == "No problem found."


@pytest.mark.parametrize("missing_config", [True, False])
def test_why_reports_problem_before_any_checks_run(missing_config):
    envelope = _report("status-missing-config")
    envelope["command"] = "check"
    if not missing_config:
        envelope["data"] = {"checks": []}
        envelope["problems"] = [
            {
                "code": "unknown-name",
                "message": "Unknown holder 'office'.",
                "fix": "Check the holder name.",
            }
        ]
    problem = envelope["problems"][0]
    reason = holder_reason(envelope, "office")
    assert reason.row is None
    assert reason.problem == problem
    assert reason.message == problem["message"]
    assert reason.fix == problem["fix"]


def test_why_prefers_target_holder_and_pairs_multiple_failures():
    envelope = _report("check-holder-failure")
    alias, vm = envelope["data"]["checks"]
    (vm_problem,) = envelope["problems"]
    office = {**vm, "subject": "office", "detail": "Could not reach office."}
    office_problem = {
        "code": "holder-unreachable",
        "message": office["detail"],
        "fix": "Check the SSH configuration for office.",
    }
    envelope["data"]["checks"] = [alias, office, vm]
    envelope["problems"] = [office_problem, vm_problem]

    assert pair_check(envelope) == [
        (alias, None),
        (office, office_problem),
        (vm, vm_problem),
    ]
    reason = holder_reason(envelope, "vm")
    assert reason.row == vm
    assert reason.message == vm_problem["message"]
    assert reason.fix == "th holder start vm"


def test_why_preserves_an_earlier_alias_failure_and_its_fix():
    envelope = _report("check-alias-failure")
    alias, skipped = envelope["data"]["checks"]
    (problem,) = envelope["problems"]
    assert pair_check(envelope) == [(alias, problem), (skipped, None)]
    reason = holder_reason(envelope, "vm")
    assert reason.row == alias
    assert reason.problem == problem
    assert reason.fix == "th ssh check"


def test_doctor_advice_stays_under_the_programs_place():
    envelope = _report("doctor-missing-programs")
    client, holder = doctor_rows(envelope)
    assert (client.where, holder.where) == ("client", "vm")
    for place, observed, program_name in zip(
        [client, holder],
        envelope["data"]["places"],
        ["openconnect-sso", "openconnect"],
        strict=True,
    ):
        program = next(p for p in place.programs if p.name == program_name)
        source = next(p for p in observed["programs"] if p["name"] == program_name)
        assert program.failing and not program.found
        assert program.install == source["install"]


@pytest.mark.parametrize(
    ("version", "failing"),
    [("8.9-rc1", True), (None, True), ("8.20-rc1", False), ("8.100", False)],
)
def test_doctor_compares_leading_numeric_version_parts(version, failing):
    envelope = _report("doctor-namespace")
    _, office = envelope["data"]["places"]
    program = next(row for row in office["programs"] if row["name"] == "openconnect")
    assert program["found"] and program["minimum"] == "8.20"
    program["version"] = version
    _, place = doctor_rows(envelope)
    projected = next(row for row in place.programs if row.name == "openconnect")
    assert projected.failing is failing
    assert place.where == "office"
    assert place.namespace == office["namespace"]
