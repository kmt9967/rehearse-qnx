"""Measure Rehearse on its own examples:  python scripts/benchmark.py > docs/benchmark.md

Numbers describe this host computer and this model.  They say nothing about how
fast anything runs on a QNX target.
"""
from __future__ import annotations

import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from rehearse import __version__  # noqa: E402
from rehearse.build import compile_c  # noqa: E402
from rehearse.explore import Fixed, Pct, Program, Random, Scenario, explore, run  # noqa: E402
from rehearse.rules import classify  # noqa: E402

EXAMPLES = {
    "01_callback_deadlock": ["motor"], "02_two_processes": ["map", "navigation", "display"],
    "03_priority_inversion": ["brake"], "04_lost_wakeup": ["queue"],
    "05_unblock_pulse": ["valve"], "06_unregistered_event": ["battery", "dashboard"],
    "07_lock_over_send": ["cache"]}
CAP = 2000


def build(tmp: str, name: str, arch: str, *flags: str) -> Scenario:
    progs = []
    for p in EXAMPLES[name]:
        out = str(Path(tmp) / f"{p}-{arch}{''.join(flags)}")
        compile_c([str(ROOT / "examples" / name / f"{p}.c")], out, arch, list(flags))
        progs.append(Program(out, name=p))
    return Scenario(progs)


def first_hit(sc: Scenario, make) -> int:
    """Runs until a strategy without systematic search fails."""
    for i in range(CAP):
        if run(sc, make(i), sc.cpus[i % len(sc.cpus)]).failed:
            return i + 1
    return CAP


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        print("# Benchmark\n")
        print(f"Written by `scripts/benchmark.py`. Rehearse {__version__}, Python "
              f"{platform.python_version()}, {platform.system()} {platform.release()}, "
              f"{platform.machine()}, one core. Times are wall-clock times on the host "
              "computer; they are not measurements of a QNX target.\n")
        print("## Finding the bug\n")
        print("| Example | Target | Finding | Found in run | Deviations | Time |")
        print("|---|---|---|---:|---:|---:|")
        for name in EXAMPLES:
            for arch in ("x86_64", "aarch64"):
                r = explore(build(tmp, name, arch), runs=CAP)
                f = r.failure
                print(f"| {name} | {arch} | {classify(f).title} | {r.found_at} | "
                      f"{len(f.schedule)} | {r.seconds:.2f} s |")
        print("\n## Does the search order matter?\n")
        print("Runs needed until the first failure, for the three bugs that the ordinary schedule "
              f"hides. Random and PCT: median (worst) over 20 seeds, at most {CAP} runs.\n")
        print("| Example | Repeating the ordinary schedule | Systematic | Random | PCT |")
        print("|---|---|---:|---:|---:|")
        for name in ("01_callback_deadlock", "02_two_processes", "04_lost_wakeup"):
            sc = build(tmp, name, "x86_64")
            same = any(run(sc, Fixed({}), n).failed for n in sc.cpus)
            cells = []
            for make in (lambda s, i: Random(s * 10007 + i), lambda s, i: Pct(s * 10007 + i)):
                hits = [first_hit(sc, lambda i, s=s, m=make: m(s, i)) for s in range(20)]
                cells.append(f"{statistics.median(hits):.0f} ({max(hits)})")
            print(f"| {name} | {'fails' if same else 'never fails'} | "
                  f"{explore(sc, runs=CAP).found_at} | {cells[0]} | {cells[1]} |")
        print("\nOn these small programs a random order meets the bug sooner than the systematic "
              "search. The systematic search is still the default, because it gives what a random "
              "one cannot: a statement of what was covered, and a first failure that already has "
              "few context switches.")
        print("\n## Speed and coverage of the repaired programs\n")
        print("| Example | Schedules | Kernel and libc steps | Schedules per second | Coverage |")
        print("|---|---:|---:|---:|---|")
        for name in EXAMPLES:
            r = explore(build(tmp, name, "x86_64", "-DFIXED"), runs=CAP, seconds=60)
            assert r.failure is None
            cover = "every schedule" if r.complete else ", ".join(
                f"{n} CPU: up to {b} preemptions" for n, b in r.exhausted_bound.items())
            print(f"| {name} | {r.runs} | {r.steps} | {r.runs / r.seconds:.0f} | {cover} |")
        pkg = ROOT / "tests" / "qnx-packages"
        if pkg.is_dir():
            print("\n## A genuine QNX binary\n")
            print("`zstd -T2` from QNX's package repository, five threads, 63 kB of input.\n")
            print("| Target | Schedules | Distinct outputs | Scheduling decisions per run | "
                  "Time per run |\n|---|---:|---:|---:|---:|")
            data = b"QNX message passing copies from client to server. " * 1260
            for arch in ("x86_64", "aarch64"):
                sc = Scenario([Program(str(pkg / arch / "usr/bin/zstd"), ["-T2", "-3", "-c", "-q"])],
                              stdin=data, max_steps=400_000)
                t0, outs, dec = time.perf_counter(), set(), []
                for i in range(100):
                    o = run(sc, [Random(i, .7), Pct(i, 4, 170)][i % 2], 1 + i % 3)
                    assert o.kind == "ok"
                    outs.add(o.output["zstd"])
                    dec.append(len(o.decisions))
                print(f"| {arch} | 100 | {len(outs)} | {statistics.median(dec):.0f} | "
                      f"{(time.perf_counter() - t0) * 10:.0f} ms |")


if __name__ == "__main__":
    main()
