"""Running a scenario under a chosen schedule, searching for one that fails,
and shrinking a failing schedule to its essential context switches.

A schedule is a sparse map ``{decision number: choice}``.  At every decision the
runnable threads are listed in a fixed order whose entry 0 is "carry on with the
thread that is already running".  An empty map is therefore the most ordinary
schedule there is, and every entry in the map is one deviation from it.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

from . import kernel as K
from .elf import load_image
from .machine import Machine

MS = 1_000_000
BLOCKING_FAILURES = ("deadlock", "hang")


@dataclass
class Program:
    path: str
    args: Sequence[str] = ()
    prio: int = 10
    name: str = ""


@dataclass
class Scenario:
    programs: list[Program]
    cpus: Sequence[int] = (1, 2)
    jitter: bool = False  # let timers expire while threads are still busy
    race_start: bool = False  # start all programs at once
    max_steps: int = 20_000
    max_time_ms: int = 60_000
    inversion_ms: float = 1.0
    root: Optional[str] = None
    stdin: bytes = b""
    libpath: Sequence[str] = ()
    allow_foreign: bool = False


@dataclass
class Step:
    n: int
    thread: str
    call: str
    where: dict
    t0: int
    t1: int
    prio: int
    options: list[str]
    choice: int
    events: tuple[int, int]
    key: str = ""  # pid.tid, stable when a thread is renamed
    states: list[list] = field(default_factory=list)  # every thread after the step


@dataclass
class Outcome:
    kind: str  # ok | idle | deadlock | hang | limit | unsupported
    ncpu: int
    schedule: dict[int, int]
    decisions: list[tuple[int, bool]]  # (number of options, could have continued?)
    steps: int
    now: int
    findings: list[dict]
    stuck: list[dict] = field(default_factory=list)
    cycle: list[str] = field(default_factory=list)
    detail: str = ""
    trace: list[Step] = field(default_factory=list)
    events: list[K.Event] = field(default_factory=list)
    output: dict[str, bytes] = field(default_factory=dict)
    exit_codes: dict[str, Optional[int]] = field(default_factory=dict)
    threads: list[dict] = field(default_factory=list)
    timed: bool = False  # a sleep, timeout or timer decided when something ran
    early: list[tuple[int, str]] = field(default_factory=list)  # (step, thread overtaken)

    @property
    def errors(self) -> list[dict]:
        return [f for f in self.findings if f["severity"] == "error"]

    @property
    def failed(self) -> bool:
        return self.kind in BLOCKING_FAILURES or bool(self.errors)

    @property
    def signature(self) -> tuple:
        """Identifies "the same bug" across schedules."""
        if self.kind in BLOCKING_FAILURES:
            who = self.cycle or [s["name"] for s in self.stuck]
            rows = {s["name"]: s for s in self.stuck}
            return (self.kind, *sorted(f"{n}:{rows[n]['state']}:{rows[n]['on']}" for n in who))
        return tuple(sorted({f"{f['rule']}:{f['key'][2]}" for f in self.errors})[:1]) or (self.kind,)

    @property
    def context_switches(self) -> int:
        return len(self.schedule)


# -------------------------------------------------------------- strategies
class Fixed:
    """Replay a schedule; every decision it does not mention takes choice 0."""

    name = "replay"

    def __init__(self, schedule: dict[int, int]):
        self.schedule = schedule

    def choose(self, n: int, options: list[K.Thread], can_continue: bool) -> int:
        return min(self.schedule.get(n, 0), len(options) - 1)


class Random:
    name = "random"

    def __init__(self, seed: int, stick: float = 0.5):
        self.rng, self.stick = random.Random(seed), stick

    def choose(self, n, options, can_continue):
        if can_continue and self.rng.random() < self.stick:
            return 0
        return self.rng.randrange(len(options))


class Pct:
    """Probabilistic concurrency testing (Burckhardt et al., ASPLOS 2010):
    random thread priorities with a few random points where they change."""

    name = "pct"

    def __init__(self, seed: int, depth: int = 3, horizon: int = 60):
        self.rng = random.Random(seed)
        self.rank: dict = {}
        self.changes = {self.rng.randrange(max(horizon, 1)) for _ in range(depth - 1)}

    def choose(self, n, options, can_continue):
        for t in options:
            self.rank.setdefault(t, self.rng.random() + 1)
        best = max(options, key=lambda t: self.rank[t])
        if n in self.changes:
            self.rank[best] = -n
            best = max(options, key=lambda t: self.rank[t])
        return options.index(best)


# ------------------------------------------------------------------ runner
class _Tick:
    """Pseudo-thread used with ``jitter``: choosing it lets the clock run on."""

    label = "(clock)"
    eff_prio = 0


TICK = _Tick()


def run(sc: Scenario, strategy, ncpu: int, trace: bool = False,
        echo: Optional[Callable[[str, bytes], None]] = None) -> Outcome:
    m = Machine(ncpu=ncpu, precise=True, trace=trace, root=sc.root, echo=echo,
                stdin=sc.stdin, libpath=sc.libpath)
    k = m.kernel
    todo = list(sc.programs)

    def launch() -> None:
        p = todo.pop(0)
        m.add(p.path, p.args, p.prio, p.name, require_qnx=not sc.allow_foreign)

    launch()
    while sc.race_start and todo:
        launch()

    schedule: dict[int, int] = {}
    decisions: list[tuple[int, bool]] = []
    steps: list[Step] = []
    last: Optional[K.Thread] = None  # ran most recently
    front: Optional[K.Thread] = None  # made the most recent visible call
    slices = 0
    timed, early = False, []
    kind, detail = "", ""
    stuck: list[K.Thread] = []
    limit_ns = sc.max_time_ms * MS

    while True:
        if m.unsupported:
            kind, detail = "unsupported", m.unsupported
            break
        k.fire_due()
        if todo and _is_up(k):
            launch()
        cand: list = k.candidates()
        if not cand:
            stuck = k.deadlocked()
            if stuck:
                kind = "deadlock"
                break
            d = k.next_deadline()
            if d is None:
                kind, stuck = _quiescent(k)
                break
            k.now, timed = max(k.now, d), True
            continue
        if m.steps >= sc.max_steps or k.now > limit_ns:
            kind = "limit"
            detail = (f"stopped after {m.steps} kernel calls and "
                      f"{k.now / MS:.1f} ms of virtual time")
            break
        # A thread that is not about to make a visible call (it has just started,
        # was just woken, or is computing) commutes with everything else, so no
        # schedule is lost by letting it run up to its next visible call at once.
        # The exception is a thread back from a condition variable: it competes with
        # others for the mutex, and may find that its wakeup was "stolen".
        local = [t for t in cand if t.ctx.pending is None and not t.relock]
        if local and slices < 20:
            t = last if last in local else local[0]
            choice, options = 0, [t]
            slices = slices + 1 if t is last and t.ctx.computing else 0
        else:
            options = list(cand)
            cont = front in options and not front.yielded and slices < 20
            if front in options:
                options.remove(front)
                options.insert(0 if cont else len(options), front)
            slices = 0
            if sc.jitter and k.next_deadline() is not None:
                options.append(TICK)
            choice = 0
            if len(options) > 1:
                n = len(decisions)
                choice = strategy.choose(n, options, cont)
                decisions.append((len(options), cont))
                if choice:
                    schedule[n] = choice
            t = options[choice]
            if front is not None:
                front.yielded = False
            front = t if t is not TICK else front
        if t is TICK:
            k.now = max(k.now, k.next_deadline())
            early.append((len(steps), options[0].label))
            continue
        ev0, t0 = len(k.events), max(t.vt, k.now) if ncpu == 1 else t.vt
        if trace:
            where = m.location(t) or {}
        m.step(t)
        if trace:
            steps.append(Step(len(steps), t.label, where.get("call", "run"), where, t0,
                              max(t.vt, t0), t.eff_prio, [o.label for o in options], choice,
                              (ev0, len(k.events)), f"{t.proc.pid}.{t.tid}",
                              [[f"{x.proc.pid}.{x.tid}", x.state, k.describe_wait(x), x.eff_prio]
                               for p in k.processes.values() for x in p.threads]))
        last = t
        if t.alive and not t.runnable:
            stuck = k.deadlocked()
            if stuck:
                kind = "deadlock"
                break

    cyc = k.cycle(stuck)
    for (h, low, mid), rec in k.inversions.items():
        if rec["ns"] >= sc.inversion_ms * MS:
            k.finding("priority-inversion", "error", None,
                      f"{h} (priority {rec['h']}) waited for {low} (priority {rec['low']}) while "
                      f"{mid} (priority {rec['m']}) used the CPU for {rec['ns'] / MS:.1f} ms "
                      f"of virtual time; {h} was {rec['state']}-blocked on {rec['on']}",
                      site=f"{h}/{low}/{mid}", ns=rec["ns"], at=rec["at"])
    after = dict(zip(cyc, cyc[1:] + cyc[:1]))
    out = Outcome(
        kind=kind, ncpu=ncpu, schedule=schedule, decisions=decisions, steps=m.steps, now=k.now,
        findings=k.findings, detail=detail, timed=timed, early=early, cycle=[t.label for t in cyc],
        stuck=[_row(m, k, t, after.get(t)) for t in stuck], trace=steps, events=k.events,
        output={g.proc.name: bytes(g.stdout) for g in m.guests},
        exit_codes={p.name: p.exit_code for p in k.processes.values()},
        threads=[dict(name=t.label, pid=p.pid, tid=t.tid, prio=t.base_prio, state=t.state,
                      on=k.describe_wait(t))
                 for p in k.processes.values() for t in p.threads])
    m.close()
    return out


def _is_up(k: K.Kernel) -> bool:
    """Has the program started last come up?

    Start scripts write ``server & waitfor /dev/name/local/server; client``: the
    next program starts once the previous one has published its name.  A program
    without a name counts as up when all of its threads wait, or it has ended.
    """
    p = list(k.processes.values())[-1]
    return any(ch.proc is p for ch in k.names.values()) or not any(
        t.runnable for t in p.threads)


def _row(m: Machine, k: K.Kernel, t: K.Thread, after: Optional[K.Thread]) -> dict:
    b, sure = k.blocker_of(t)
    b = after or b
    return dict(name=t.label, pid=t.proc.pid, tid=t.tid, prio=t.eff_prio, state=t.state,
                on=k.describe_wait(t), blocked_by=b.label if b else "", certain=sure,
                where=m.location(t) or {}, holds=[x.label for x in t.held])


def _quiescent(k: K.Kernel) -> tuple[str, list[K.Thread]]:
    """Nothing can ever run again: is that a finished system or a hang?

    A process that is waiting for messages is a server doing its job.  One whose
    every thread waits on something internal will never finish.
    """
    live = [p for p in k.processes.values() if not p.exited]
    if not live:
        return "ok", []
    bad = [p for p in live
           if not any(t.state in (K.RECEIVE, K.SIGWAIT) for t in p.live_threads())]
    if bad:
        return "hang", [t for p in bad for t in p.live_threads()]
    return "idle", []


# ------------------------------------------------------------------ search
@dataclass
class Report:
    scenario: Scenario
    runs: int = 0
    distinct: int = 0
    seconds: float = 0.0
    steps: int = 0
    failure: Optional[Outcome] = None  # shrunk
    original: Optional[Outcome] = None
    found_at: int = 0
    found_by: str = ""
    failing_runs: int = 0
    shrink_runs: int = 0
    exhausted_bound: dict[int, int] = field(default_factory=dict)  # ncpu -> preemption bound
    timed: bool = False  # time decided the order of something in at least one run
    complete: bool = False  # every schedule of the model was tried
    unsupported: str = ""
    limits: int = 0
    warnings: dict[tuple, dict] = field(default_factory=dict)
    others: dict[tuple, Outcome] = field(default_factory=dict)
    baseline: Optional[Outcome] = None


def _prefixes(decisions, schedule: dict[int, int], fixed: int, bound: Optional[int]):
    """Depth-first successors of a run: change one later decision each."""
    cost = 0
    costs = []
    for n, (_, cont) in enumerate(decisions):
        costs.append(cost)
        cost += 1 if cont and schedule.get(n, 0) else 0
    for n in range(fixed, len(decisions)):
        width, cont = decisions[n]
        if bound is not None and costs[n] + (1 if cont else 0) > bound:
            continue
        head = {i: c for i, c in schedule.items() if i < n}
        for alt in range(schedule.get(n, 0) + 1, width):
            yield {**head, n: alt}, n + 1


def systematic(sc: Scenario, ncpu: int, bound: Optional[int], on_run, budget: Callable[[], bool]
               ) -> tuple[bool, bool]:
    """Every schedule with at most ``bound`` preemptions (CHESS-style).

    Returns (finished, bound_was_never_reached).
    """
    stack: list[tuple[dict[int, int], int]] = [({}, 0)]
    cut = False
    while stack:
        if not budget():
            return False, False
        sched, fixed = stack.pop()
        out = run(sc, Fixed(sched), ncpu)
        if on_run(out, "systematic"):
            return False, False
        every = len(list(_prefixes(out.decisions, out.schedule, fixed, None)))
        succ = list(_prefixes(out.decisions, out.schedule, fixed, bound))
        cut |= every != len(succ)
        stack.extend(reversed(succ))
    return True, not cut


def explore(sc: Scenario, runs: int = 500, seconds: float = 60.0, seed: int = 1,
            keep_going: bool = False, shrink: bool = True,
            progress: Optional[Callable[[Report], None]] = None,
            exhaustive: bool = False) -> Report:
    """Search for a failing schedule.  ``exhaustive`` spends the whole budget on trying
    every schedule instead of sampling the interesting ones first."""
    rep = Report(sc)
    t0 = time.perf_counter()
    seen: set[tuple] = set()
    first_len = 40

    def budget() -> bool:
        return rep.runs < runs and time.perf_counter() - t0 < seconds

    def on_run(out: Outcome, how: str) -> bool:
        """Record a run; True means stop searching."""
        rep.runs += 1
        rep.steps += out.steps
        seen.add((out.ncpu, tuple(sorted(out.schedule.items()))))
        rep.baseline = rep.baseline or out
        rep.timed |= out.timed
        for f in out.findings:
            if f["severity"] != "error":
                rep.warnings.setdefault(f["key"], f)
        if out.kind == "limit":
            rep.limits += 1
        if out.kind == "unsupported":
            rep.unsupported = out.detail
            return True
        if out.failed:
            rep.failing_runs += 1
            rep.others.setdefault(out.signature, out)
            if rep.failure is None:
                rep.failure = rep.original = out
                rep.found_at, rep.found_by = rep.runs, how
            if not keep_going:
                return True
        if progress:
            progress(rep)
        return False

    stop = False
    # 1. the ordinary schedule on each CPU count
    for n in sc.cpus:
        out = run(sc, Fixed({}), n)
        first_len = max(first_len, len(out.decisions))
        stop = on_run(out, "first run")
        if stop:
            break
    # 2. systematic search with a growing preemption bound, half the budget
    half = runs // 2
    finished: dict[int, bool] = {}
    for bound in (None,) if exhaustive else (0, 1, 2, None):
        for n in sc.cpus:
            need = -1 if exhaustive else 2 if bound is None else bound - 1
            if stop or finished.get(n) or (need >= 0 and rep.exhausted_bound.get(n, -1) < need):
                continue
            limit = runs if exhaustive else min(
                runs, rep.runs + max(half // (4 * len(sc.cpus)), 10))
            done, whole = systematic(
                sc, n, bound, on_run, lambda cap=limit: budget() and rep.runs < cap)
            stop = bool(rep.unsupported) or (rep.failure is not None and not keep_going)
            if done and bound is None:
                finished[n] = True
            elif done:
                rep.exhausted_bound[n] = bound
                finished[n] = whole
    rep.complete = bool(finished) and all(finished.get(n) for n in sc.cpus)
    # 3. randomised search with the rest
    i = 0
    while not stop and not rep.complete and budget():
        n = sc.cpus[i % len(sc.cpus)]
        s = seed * 1_000_003 + i
        strat = Pct(s, 3, first_len) if i % 3 else Random(s)
        stop = on_run(run(sc, strat, n), strat.name)
        i += 1
    rep.distinct = len(seen)
    if rep.failure is not None and shrink:
        rep.failure, rep.shrink_runs = minimise(sc, rep.failure)
    if rep.failure is not None:  # re-run once more to record the full trace
        rep.failure = run(sc, Fixed(rep.failure.schedule), rep.failure.ncpu, trace=True)
    rep.seconds = time.perf_counter() - t0
    return rep


def minimise(sc: Scenario, out: Outcome, max_runs: int = 300) -> tuple[Outcome, int]:
    """Delta-debug a failing schedule: drop deviations while the bug stays."""
    best, runs = out, 0
    want = out.signature

    def attempt(sched: dict[int, int], ncpu: int) -> bool:
        nonlocal best, runs
        runs += 1
        o = run(sc, Fixed(sched), ncpu)
        if o.failed and o.signature == want and (
                len(o.schedule), o.steps) <= (len(best.schedule), best.steps):
            changed = (len(o.schedule), o.steps) < (len(best.schedule), best.steps)
            best = o
            return changed
        return False

    chunk = max(len(best.schedule) // 2, 1)
    while best.schedule and runs < max_runs:
        keys = sorted(best.schedule)
        progress = False
        for i in range(0, len(keys), chunk):
            if runs >= max_runs:
                break
            drop = set(keys[i:i + chunk])
            if attempt({a: b for a, b in best.schedule.items() if a not in drop}, best.ncpu):
                progress = True
                break
        if progress:
            chunk = min(chunk, max(len(best.schedule) // 2, 1))
            continue
        if chunk == 1:
            break
        chunk = max(chunk // 2, 1)
    return best, runs


def replay(sc: Scenario, schedule: dict[int, int], ncpu: int, trace: bool = True, echo=None
           ) -> Outcome:
    return run(sc, Fixed(schedule), ncpu, trace=trace, echo=echo)


def check_inputs(programs: Iterable[Program]) -> list[str]:
    """Content hashes, stored in replay files so a stale one is noticed."""
    return [load_image(p.path, want_exec=True).sha256 for p in programs]
