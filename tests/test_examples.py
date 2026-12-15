"""Every example: the bug is found, named correctly and replayable; the fix holds."""
import pytest

from rehearse.explore import Fixed, explore, replay, run
from rehearse.rules import classify

from conftest import EXAMPLES

ARCHS = ["x86_64", "aarch64"]
EXPECT = {  # rule, threads that must be named, does the ordinary schedule pass?
    "01_callback_deadlock": ("deadlock", {"motor/motor", "motor/monitor"}, True),
    "02_two_processes": ("deadlock", {"map/main", "navigation/main"}, True),
    "03_priority_inversion": ("priority-inversion", set(), False),
    "04_lost_wakeup": ("hang", {"queue/consumer"}, True),
    "05_unblock_pulse": ("abandoned-client", {"valve/main"}, False),
    "06_unregistered_event": ("unregistered-event", set(), False),
    "07_lock_over_send": ("deadlock", {"cache/main", "cache/storage"}, False),
}


@pytest.mark.parametrize("arch", ARCHS)
@pytest.mark.parametrize("name", EXAMPLES)
def test_bug_is_found(example, name, arch):
    rule, threads, passes_normally = EXPECT[name]
    sc = example(name, arch)
    assert not run(sc, Fixed({}), 1).failed == passes_normally
    rep = explore(sc, runs=500)
    out = rep.failure
    assert out is not None, "no failure found"
    assert classify(out).id == rule
    assert threads <= set(out.cycle or [s["name"] for s in out.stuck])
    assert (len(out.schedule) == 0) != passes_normally
    again = replay(sc, out.schedule, out.ncpu)
    assert again.signature == out.signature and again.steps == out.steps


@pytest.mark.parametrize("arch", ARCHS)
@pytest.mark.parametrize("name", EXAMPLES)
def test_fix_holds(example, name, arch):
    rep = explore(example(name, arch, "-DFIXED"), runs=60)
    assert rep.failure is None and not rep.unsupported and not rep.limits
    assert rep.baseline.kind in ("ok", "idle")


def test_two_process_failure_points_at_the_real_callers(example):
    out = explore(example("02_two_processes"), runs=500).failure
    via = {s["name"]: s["where"]["via"][0] for s in out.stuck}
    assert via["map/main"]["file"] == "map.c"
    assert via["navigation/main"]["file"] == "navigation.c"
