import json

import pytest
from fake_th.script import recorded_call

from tunnelholder_gui import commands
from tunnelholder_gui.model import Change
from tunnelholder_gui.poller import Poller
from tunnelholder_gui.runner import Runner

_CAMPUS = ("tunnel", "campus", "vm")
_DROP = Change("tunnel", _CAMPUS, "up", "down")


@pytest.fixture
def pollers(fake_th, qapp):
    active = []

    def make(*steps, **kwargs):
        program, log = fake_th(*steps)
        runner = Runner(program)
        poller = Poller(runner, **kwargs)
        active.append((poller, runner))
        return poller, runner, log

    yield make
    for poller, runner in active:
        poller.shutdown()
        assert runner.shutdown(grace=5)


def _request(poller, qtbot):
    with qtbot.waitSignal(poller.polled, timeout=5000) as event:
        poller.request("refresh")
    return event.args


def _statuses(log):
    return [call for call in log() if call.get("argv") == ["status", "--json"]]


def test_ticks_are_skipped_while_a_poll_is_running(pollers, qtbot):
    poller, runner, log = pollers(
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("status-campus-up", repeat=True),
        interval=0.045,
    )
    qtbot.waitUntil(lambda: len(_statuses(log)) == 1, timeout=5000)
    for _ in range(3):
        with qtbot.waitSignal(poller._timer.timeout, timeout=5000):
            pass

    assert len(_statuses(log)) == 1
    poller.set_interval(30)
    with qtbot.waitSignal(poller.poll_failed, timeout=5000):
        assert runner.shutdown(grace=5)
    qtbot.wait(75)
    assert len(_statuses(log)) == 1


def test_requests_coalesce_during_a_poll_and_its_result_signal(pollers, qtbot):
    poller, _, log = pollers(
        recorded_call("status-campus-up", delay=0.25),
        recorded_call("status-campus-down"),
    )
    snapshots = []

    def on_polled(snapshot, observed):
        snapshots.append((snapshot, observed))
        if len(snapshots) == 1:
            poller.request("window opened")

    poller.polled.connect(on_polled)
    poller.request("first")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 1, timeout=5000)
    for reason in ("window opened", "action ended", "refresh"):
        poller.request(reason)

    qtbot.waitUntil(lambda: len(snapshots) == 2, timeout=5000)
    assert [change for _, change in snapshots] == [[], [_DROP]]
    qtbot.wait(75)
    assert len(_statuses(log)) == 2


def test_burst_ticks_end_and_apply_the_new_normal_interval(pollers, qtbot):
    poller, _, log = pollers(recorded_call("status-campus-up", repeat=True))
    poller.burst(every=0.05, for_=1.0)
    poller.set_interval(0.6)
    assert poller._timer.interval() == 50

    # A late tick can end the burst before the deadline timer fires.
    qtbot.waitUntil(lambda: not poller._burst_timer.isActive(), timeout=5000)
    assert poller._timer.interval() == 600
    qtbot.waitUntil(lambda: poller._run is None, timeout=5000)
    burst_calls = len(_statuses(log))
    assert burst_calls >= 2
    qtbot.wait(75)
    assert len(_statuses(log)) == burst_calls
    with qtbot.waitSignal(poller.polled, timeout=5000):
        pass
    assert len(_statuses(log)) == burst_calls + 1


def test_heartbeat_wall_clock_jump_wakes_and_polls_once(pollers, qtbot):
    wall = [10_000.0]
    poller, _, log = pollers(
        recorded_call("status-campus-up", repeat=True),
        heartbeat=0.06,
        wall_clock=lambda: wall[0],
    )
    with qtbot.waitSignals([poller.woke, poller.polled], order="strict", timeout=5000):
        wall[0] += 600

    qtbot.wait(150)
    assert len(_statuses(log)) == 1


def test_release_only_consumed_by_a_snapshot_started_after_release(pollers, qtbot):
    poller, _, log = pollers(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-up", delay=0.25),
        recorded_call("status-campus-down"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
    )
    _request(poller, qtbot)
    poller.suppress([_CAMPUS])
    poller.request("refresh before action ends")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 2, timeout=5000)
    with qtbot.waitSignal(poller.polled, timeout=5000):
        poller.release([_CAMPUS])

    snapshot, observed = _request(poller, qtbot)
    assert snapshot.tunnels["campus", "vm"].state == "down"
    assert observed == []
    assert _request(poller, qtbot)[1] == []
    assert _request(poller, qtbot)[1] == [_DROP]


def test_suppression_covers_an_action_started_and_ended_mid_poll(pollers, qtbot):
    poller, _, log = pollers(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", delay=0.25),
    )
    _request(poller, qtbot)
    poller.request("refresh before action starts")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 2, timeout=5000)
    with qtbot.waitSignal(poller.polled, timeout=5000) as event:
        poller.suppress([_CAMPUS])
        poller.release([_CAMPUS])

    assert event.args[0].tunnels["campus", "vm"].state == "down"
    assert event.args[1] == []


def test_overlapping_holder_and_tunnel_suppressions(pollers, qtbot):
    poller, _, _ = pollers(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
    )
    _request(poller, qtbot)
    holder = ("holder", "vm")
    poller.suppress([holder, _CAMPUS])
    poller.suppress([holder])
    poller.release([holder, _CAMPUS])

    assert _request(poller, qtbot)[1] == []
    _request(poller, qtbot)
    assert _request(poller, qtbot)[1] == []
    poller.release([holder])
    _request(poller, qtbot)
    assert _request(poller, qtbot)[1] == [_DROP]


def test_holder_suppression_mutes_the_holder_itself(pollers, qtbot):
    poller, _, _ = pollers(
        recorded_call("status-campus-two-holders"),
        recorded_call("status-unavailable"),
    )
    _request(poller, qtbot)
    holder = ("holder", "office")
    poller.suppress([holder])
    poller.release([holder])

    snapshot, observed = _request(poller, qtbot)
    assert snapshot.holders["office"].state == "unreachable"
    assert observed == []


@pytest.mark.parametrize("overlap", [False, True])
def test_handoff_mutes_late_result_then_expires_independently(pollers, qtbot, overlap):
    poller, _, _ = pollers(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", delay=0.5),
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down"),
    )
    _request(poller, qtbot)
    poller.burst(every=30, for_=0.2, keys=[_CAMPUS])
    if overlap:
        poller.burst(every=30, for_=60, keys=[("key", "alice")])
    snapshot, observed = _request(poller, qtbot)
    assert snapshot.tunnels["campus", "vm"].state == "down"
    assert observed == []
    assert poller._burst_timer.isActive() == overlap
    _request(poller, qtbot)
    assert _request(poller, qtbot)[1] == [_DROP]


def _changed_tunnel_call(holder, *, delay=0):
    step = recorded_call("status-campus-two-holders", delay=delay)
    envelope = json.loads(step["stdout"])
    for row in envelope["data"]["tunnels"]:
        if row["holder"] == holder:
            row["state"] = "down"
    return {**step, "stdout": json.dumps(envelope)}


@pytest.mark.parametrize("active", [None, "action", "handoff"])
def test_changed_config_resets_baseline_and_suppressions(pollers, qtbot, active):
    poller, _, log = pollers(
        recorded_call("status-campus-two-holders"),
        _changed_tunnel_call("office", delay=0.25),
        _changed_tunnel_call("vm"),
        recorded_call("status-campus-two-holders"),
        _changed_tunnel_call("vm"),
    )
    _request(poller, qtbot)
    results = []
    poller.polled.connect(
        lambda snapshot, observed: results.append((snapshot, observed))
    )
    poller.request("refresh")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 2, timeout=5000)
    if active == "action":
        poller.suppress([_CAMPUS])
    elif active == "handoff":
        poller.burst(keys=[_CAMPUS])
    poller.config_changed()
    assert poller.generation == 1
    qtbot.waitUntil(lambda: len(results) == 2, timeout=5000)
    old, fresh = results
    assert old[0].generation == 0
    assert old[0].tunnels["campus", "office"].state == "down"
    assert fresh[0].generation == 1
    assert fresh[0].tunnels["campus", "vm"].state == "down"
    assert old[1] == fresh[1] == []
    assert _request(poller, qtbot)[1] == []
    assert _request(poller, qtbot)[1] == [_DROP]


def test_old_configuration_failure_does_not_replace_fresh_status(pollers, qtbot):
    poller, _, log = pollers(
        recorded_call("status-missing-config", delay=0.25),
        recorded_call("status-campus-up"),
    )
    failures = []
    poller.poll_failed.connect(failures.append)
    poller.request("window opened")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 1, timeout=5000)
    with qtbot.waitSignal(poller.polled, timeout=5000) as event:
        poller.config_changed()

    assert event.args[0].generation == 1
    assert event.args[0].tunnels["campus", "vm"].state == "up"
    assert failures == []


def test_validation_only_does_not_reset_baseline_or_generation(pollers, qtbot):
    poller, runner, log = pollers(
        recorded_call("status-campus-up"),
        recorded_call("status-campus-down", delay=0.25),
        recorded_call("config-check-passing"),
    )
    first, _ = _request(poller, qtbot)
    with qtbot.waitSignal(poller.polled, timeout=5000) as poll_event:
        poller.request("refresh")
        qtbot.waitUntil(lambda: len(_statuses(log)) == 2, timeout=5000)
        check = runner.start(commands.config_check())
        with qtbot.waitSignal(check.finished, timeout=5000) as check_event:
            pass
        assert check_event.args[0].ok
    assert poller.generation == first.generation == poll_event.args[0].generation
    assert poll_event.args[1] == [_DROP]


def test_reports_partial_observations_and_config_problems_separately(pollers, qtbot):
    poller, _, _ = pollers(
        recorded_call("status-campus-two-holders"),
        recorded_call("status-missing-config"),
        recorded_call("status-unavailable"),
    )
    _request(poller, qtbot)
    with qtbot.waitSignal(poller.poll_failed, timeout=5000) as event:
        poller.request("refresh")
    failure = event.args[0]
    assert failure.exit_code == 2
    assert failure.envelope["problems"][0]["code"] == "missing-config"

    snapshot, observed = _request(poller, qtbot)
    assert not snapshot.complete
    assert snapshot.problems[0]["code"] == "status-unavailable"
    assert observed == [
        Change("holder", ("holder", "office"), "running", "unreachable")
    ]


def test_invalid_status_does_not_consume_a_pending_release(pollers, qtbot):
    step = recorded_call("status-campus-down")
    envelope = json.loads(step["stdout"])
    envelope["data"]["tunnels"][0].pop("state")
    poller, _, _ = pollers(
        recorded_call("status-campus-up"),
        {**step, "stdout": json.dumps(envelope)},
        step,
    )
    _request(poller, qtbot)
    poller.suppress([_CAMPUS])
    poller.release([_CAMPUS])

    with qtbot.waitSignal(poller.poll_failed, timeout=5000) as event:
        poller.request("refresh")
    assert event.args[0].failure == "bad-envelope"
    assert "tunnels.state" in event.args[0].message
    snapshot, observed = _request(poller, qtbot)
    assert snapshot.tunnels["campus", "vm"].state == "down"
    assert observed == []


def test_pause_cancels_poll_and_resume_coalesces_a_fresh_poll(pollers, qtbot):
    poller, _, log = pollers(
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("status-campus-up"),
        interval=0.05,
    )
    failures = []
    poller.poll_failed.connect(failures.append)
    poller.request("window opened")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 1, timeout=5000)
    poller.request("refresh")
    poller.pause()
    poller.request("paused refresh")
    qtbot.wait(160)
    assert len(_statuses(log)) == 1
    assert any("signal" in entry for entry in log())

    poller.set_interval(30)
    with qtbot.waitSignal(poller.polled, timeout=5000):
        poller.resume()
        poller.resume()
    assert len(_statuses(log)) == 2
    assert failures == []


def test_shutdown_discards_pending_poll_and_stops_timers(pollers, qtbot):
    poller, runner, log = pollers(
        recorded_call("status-campus-up", wait_signal=True),
        recorded_call("status-campus-up", repeat=True),
        interval=0.06,
        heartbeat=0.05,
    )
    poller.request("window opened")
    qtbot.waitUntil(lambda: len(_statuses(log)) == 1, timeout=5000)
    poller.request("refresh")
    poller.burst(every=0.05, for_=0.2)
    failures = []
    poller.poll_failed.connect(failures.append)
    poller.shutdown()
    assert runner.shutdown(grace=5)
    poller.resume()
    poller.request("after shutdown")
    qtbot.wait(125)

    assert len(_statuses(log)) == 1
    assert failures == []
    assert not poller._timer.isActive()
    assert not poller._heartbeat.isActive()
    assert not poller._burst_timer.isActive()
