"""Properties of the search itself."""
import pytest

from rehearse.explore import (
    Fixed,
    Pct,
    Program,
    Random,
    Scenario,
    explore,
    minimise,
    run,
    systematic,
)

from conftest import ROOT

COUNTER = """
#include <pthread.h>
#include <stdio.h>
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static void *w(void *a) { for (int i = 0; i < STEPS; i++) { pthread_mutex_lock(&m); pthread_mutex_unlock(&m); } return 0; }
int main(void) { pthread_t a, b; pthread_create(&a, 0, w, 0); pthread_create(&b, 0, w, 0);
  pthread_join(a, 0); pthread_join(b, 0); return 0; }
"""
STOLEN = """
#include <pthread.h>
#include <assert.h>
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int items;
static void *consumer(void *a) {
  pthread_mutex_lock(&m);
  WAIT (items == 0) pthread_cond_wait(&cv, &m);
  items--; assert(items >= 0);
  pthread_mutex_unlock(&m); return 0; }
int main(void) { pthread_t t[2];
  pthread_create(&t[0], 0, consumer, 0); pthread_create(&t[1], 0, consumer, 0);
  for (int i = 0; i < 2; i++) {
    pthread_mutex_lock(&m); items++; pthread_cond_signal(&cv); pthread_mutex_unlock(&m); }
  pthread_join(t[0], 0); pthread_join(t[1], 0); return 0; }
"""


def digest(o):
    return (o.kind, o.schedule, o.steps, o.now, o.output, o.exit_codes, o.decisions,
            [(s.thread, s.call, s.t0, s.choice) for s in o.trace])


@pytest.mark.parametrize("make", [lambda s: Random(s), lambda s: Pct(s)])
def test_same_seed_same_run(example, make):
    sc = example("01_callback_deadlock")
    for seed in range(12):
        a, b = (run(sc, make(seed), 2, trace=True) for _ in range(2))
        assert digest(a) == digest(b)


def test_recorded_schedule_replays_any_random_run(example):
    sc = example("02_two_processes")
    for seed in range(25):
        a = run(sc, Random(seed), 1 + seed % 3, trace=True)
        assert digest(run(sc, Fixed(a.schedule), a.ncpu, trace=True)) == digest(a)


def test_whole_search_is_reproducible(example):
    a, b = (explore(example("04_lost_wakeup"), runs=200, seed=7) for _ in range(2))
    assert (a.runs, a.steps, a.failure.schedule) == (b.runs, b.steps, b.failure.schedule)


def test_small_program_is_covered_completely(cc):
    sc = Scenario([Program(cc(COUNTER.replace("STEPS", "1")))], cpus=(1,))
    rep = explore(sc, runs=20_000)
    assert rep.complete and rep.failure is None


def test_preemption_bounds_are_nested(cc):
    sc = Scenario([Program(cc(COUNTER.replace("STEPS", "2")))])
    seen = []
    for bound in (0, 1, 2, None):
        got = set()
        done, _ = systematic(sc, 1, bound, lambda o, _h: got.add(tuple(o.schedule.items())),
                             lambda: True)
        assert done
        seen.append(got)
    assert all(a < b for a, b in zip(seen, seen[1:]))


def test_stolen_wakeup_needs_while(cc):
    bad = explore(Scenario([Program(cc(STOLEN.replace("WAIT", "if")))]), runs=3000)
    assert bad.failure and bad.failure.errors[0]["rule"] == "assertion"
    good = explore(Scenario([Program(cc(STOLEN.replace("WAIT", "while")))]), runs=800)
    assert good.failure is None


def test_shrunk_schedule_is_minimal(example):
    """Removing any single deviation from the result makes the failure go away."""
    sc = example("01_callback_deadlock")
    for seed in range(40):
        o = run(sc, Random(seed, 0.2), 1)
        if o.failed and len(o.schedule) > 2:
            break
    small, _ = minimise(sc, o)
    assert small.signature == o.signature and len(small.schedule) <= len(o.schedule)
    for k in small.schedule:
        less = {a: b for a, b in small.schedule.items() if a != k}
        assert run(sc, Fixed(less), 1).signature != o.signature


def test_step_limit_is_reported_not_hidden(cc):
    sc = Scenario([Program(cc("#include <sched.h>\nint main(void){for(;;)sched_yield();}"))],
                  max_steps=200)
    rep = explore(sc, runs=3)
    assert rep.limits == rep.runs and rep.failure is None and not rep.complete


def test_memory_is_clean_between_runs(cc):
    """Pooled CPUs must not leak globals, heap or stack from one run to the next."""
    exe = cc(r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int data = 5, bss;
int main(void) {
  char *h = calloc(1, 200000); int dirty = 0;
  for (int i = 0; i < 200000; i++) dirty |= h[i];
  volatile char s[4096]; int st = 0; for (int i = 0; i < 4096; i++) st |= s[i];
  printf("%d %d %d %d\n", data, bss, dirty, st != 0);
  memset(h, 0x55, 200000); memset((void *)s, 0x55, sizeof s); data = 9; bss = 9; return 0; }""")
    sc = Scenario([Program(exe)])
    outs = {run(sc, Fixed({}), 1).output["prog"] for _ in range(5)}
    assert outs == {b"5 0 0 0\n"}


def test_lock_order_bug_between_three_threads(cc):
    exe = cc(ROOT / "tests" / "guest" / "ops.c")
    rep = explore(Scenario([Program(exe, ["L0L1U1U0", "L1L2U2U1", "L2L0U0U2"])]), runs=4000)
    assert rep.failure.kind == "deadlock" and len(rep.failure.cycle) == 3
