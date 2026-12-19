from pathlib import Path

import pytest
from fake_th.script import load_recording, recorded_call

from tunnelholder_gui import contract
from tunnelholder_gui.model import (
    Change,
    NoObservation,
    Overall,
    Snapshot,
    changes,
    overall,
)

_RECORDINGS = Path(__file__).with_name("fake_th") / "recordings"
_CAMPUS = ("tunnel", "campus", "vm")


def _accepted(call):
    envelope = contract.parse(call["stdout"], call["exit"])
    assert not isinstance(envelope, contract.Refusal)
    return envelope


def _envelope(state):
    return _accepted(recorded_call(f"status-{state}"))


def _snapshot(state, **kwargs):
    return Snapshot.from_envelope(_envelope(state), taken_at=100, **kwargs)


@pytest.mark.parametrize(
    "scenario", sorted(path.stem for path in _RECORDINGS.glob("status-*.json"))
)
def test_status_recordings(scenario):
    for call in load_recording(scenario)["calls"]:
        envelope = _accepted(call)
        if call["exit"] == 2:
            with pytest.raises(NoObservation):
                Snapshot.from_envelope(envelope, taken_at=123)
            assert envelope["problems"][0]["code"] == "missing-config"
            continue

        snapshot = Snapshot.from_envelope(envelope, taken_at=123, generation=7)
        assert snapshot.version == envelope["tunnelholder"]
        assert snapshot.taken_at == 123
        assert snapshot.generation == 7
        assert snapshot.complete is (call["exit"] == 0)
        assert snapshot.problems == envelope["problems"]
        data = envelope["data"]
        assert list(snapshot.holders) == [row["name"] for row in data["holders"]]
        assert list(snapshot.tunnels) == [
            (row["name"], row["holder"]) for row in data["tunnels"]
        ]
        assert list(snapshot.routes) == [row["alias"] for row in data["routes"]]
        assert list(snapshot.keys) == [row["name"] for row in data["keys"]]


def test_two_holders_keep_the_same_tunnel_name_separate():
    envelope = _envelope("campus-two-holders")
    before = Snapshot.from_envelope(envelope, taken_at=100)
    second = envelope["data"]["tunnels"][1]
    second["state"] = "down"
    after = Snapshot.from_envelope(envelope, taken_at=101)
    vm_row = after.tunnels["campus", "vm"]
    office_row = after.tunnels["campus", "office"]

    assert vm_row.key == ("tunnel", "campus", "vm")
    assert office_row.key == ("tunnel", "campus", "office")
    assert vm_row.state == "up"
    assert before.tunnels["campus", "office"].state == "up"
    assert changes(before, after, {_CAMPUS}) == [
        Change("tunnel", office_row.key, "up", "down")
    ]
    assert changes(before, after, {office_row.key}) == []


def test_projects_only_displayed_fields_and_accepts_unknown_tunnel_kind():
    envelope = _envelope("campus-up")
    data = envelope["data"]
    data["extra"] = {"future": 1}
    data["holders"][0].pop("interface")
    tunnel = data["tunnels"][0]
    tunnel["kind"] = "openvpn"
    tunnel["extra"] = True
    for unused in ("expected", "interface", "path", "region"):
        tunnel.pop(unused)
    data["routes"][0].pop("pid")

    snapshot = Snapshot.from_envelope(envelope, taken_at=100)
    assert snapshot.tunnels["campus", "vm"].kind == "openvpn"
    assert snapshot.tunnels["campus", "vm"].since == tunnel["since"]
    assert snapshot.holders["vm"].key == ("holder", "vm")
    assert snapshot.routes["vm"].key == ("route", "vm")
    assert snapshot.routes["vm"].destination is None
    assert snapshot.routes["vm"].pid is None


@pytest.mark.parametrize(
    "group,field", [("holders", "version"), ("tunnels", "since"), ("routes", "age")]
)
def test_missing_used_nullable_field_is_invalid(group, field):
    envelope = _envelope("campus-up")
    envelope["data"][group][0].pop(field)
    with pytest.raises(ValueError, match=rf"{group}\.{field}"):
        Snapshot.from_envelope(envelope, taken_at=100)


def test_missing_collection_is_invalid():
    envelope = _envelope("campus-up")
    envelope["data"].pop("keys")
    with pytest.raises(ValueError, match="list of keys"):
        Snapshot.from_envelope(envelope, taken_at=100)


def test_open_route_records_its_master_pid():
    snapshot = Snapshot.from_envelope(_envelope("routes"), taken_at=100)
    assert snapshot.routes["cluster"].pid == 1200


@pytest.mark.parametrize("field", ["age", "pid"])
def test_boolean_is_not_a_route_integer(field):
    envelope = _envelope("routes")
    envelope["data"]["routes"][1][field] = True
    with pytest.raises(ValueError, match=rf"routes\.{field}"):
        Snapshot.from_envelope(envelope, taken_at=100)


def test_duplicate_row_identity_is_invalid():
    envelope = _envelope("campus-up")
    tunnels = envelope["data"]["tunnels"]
    tunnels.append(tunnels[0])
    with pytest.raises(ValueError, match="Duplicate row in tunnels"):
        Snapshot.from_envelope(envelope, taken_at=100)


def test_envelope_must_be_for_status():
    with pytest.raises(ValueError, match="other than status"):
        Snapshot.from_envelope(
            _accepted(recorded_call("config-check-passing")), taken_at=100
        )


@pytest.mark.parametrize("state", ["degraded", "down"])
def test_explicit_tunnel_drops(state):
    before, after = _snapshot("campus-up"), _snapshot(f"campus-{state}")
    assert changes(before, after) == [Change("tunnel", _CAMPUS, "up", state)]
    assert changes(before, after, {_CAMPUS}) == []
    assert changes(None, after) == []


@pytest.mark.parametrize(
    "before,after",
    [("vm-stopped", "campus-down"), ("campus-down", "campus-up")],
)
def test_non_notifying_tunnel_transitions(before, after):
    assert changes(_snapshot(before), _snapshot(after)) == []


def test_running_to_unreachable_is_reported_even_in_incomplete_snapshot():
    before = _snapshot("campus-two-holders")
    after = _snapshot("unavailable")
    key = ("holder", "office")
    assert not after.complete
    assert changes(before, after) == [Change("holder", key, "running", "unreachable")]
    assert changes(before, after, {key}) == []


def test_appearing_and_disappearing_tunnel_do_not_notify():
    envelope = _envelope("campus-up")
    before = Snapshot.from_envelope(envelope, taken_at=100)
    envelope["data"]["tunnels"].pop(0)
    fewer = Snapshot.from_envelope(envelope, taken_at=101)
    assert fewer.holders == before.holders
    assert _CAMPUS[1:] not in fewer.tunnels
    assert changes(before, fewer) == []
    assert changes(fewer, before) == []


def test_changes_do_not_cross_configuration_generations():
    before = _snapshot("campus-up", generation=1)
    after = _snapshot("campus-down", generation=2)
    assert changes(before, after) == []


@pytest.mark.parametrize(
    "scenario,state",
    [
        ("campus-up", "all-up"),
        ("campus-degraded", "degraded"),
        ("campus-down", "not-all-up"),
        ("vm-stopped", "not-all-up"),
        ("office-unreachable", "holder-unreachable"),
        ("unavailable", "holder-unreachable"),
        ("keys", "no-tunnels"),
        ("routes", "no-tunnels"),
    ],
)
def test_overall_state_and_independent_busy_flag(scenario, state):
    snapshot = _snapshot(scenario)
    assert overall(snapshot, busy=False) == Overall(state, False)
    assert overall(snapshot, busy=True) == Overall(state, True)


def test_mismatch_takes_priority_over_tunnel_state():
    envelope = _envelope("campus-down")
    envelope["data"]["holders"][0]["state"] = "mismatch"
    snapshot = Snapshot.from_envelope(envelope, taken_at=100)
    assert overall(snapshot, busy=False) == Overall("mismatch", False)
    assert changes(_snapshot("campus-down"), snapshot) == []


def test_offline_holder_does_not_mask_degraded_tunnel():
    envelope = _envelope("campus-degraded")
    envelope["data"]["holders"].extend(
        _envelope("office-unreachable")["data"]["holders"][-1:]
    )
    snapshot = Snapshot.from_envelope(envelope, taken_at=100)
    assert overall(snapshot, busy=False) == Overall("degraded", False)
