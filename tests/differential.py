"""Compare the whole tool with the oracle on one program, or run a campaign:

    python tests/differential.py --programs 500 --seed 1
"""
from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

import oracle  # noqa: E402

from rehearse.explore import Program, Scenario, systematic  # noqa: E402

STATE = {"MUTEX": "L", "CONDVAR": "W", "SEM": "D", "SEND": "S", "RECEIVE": "R", "REPLY": "REPLY"}


def _wait(state: str, on: str, names: dict[str, str]) -> str:
    """Translate the tool's wording into the oracle's."""
    if state in ("SEND", "RECEIVE", "REPLY"):
        return STATE[state] + names[on.split(":")[-1]]
    offset = int(on.split("+")[1], 16) if "+" in on else 0
    return f"{STATE[state]}{offset // 8}"  # every sync object takes 8 bytes


def ends_of(out) -> tuple[bool, frozenset]:
    """(is this the final state?, what each script thread waits for)"""
    names = {f"ch{i + 1}": str(i) for i in range(4)}
    final = out.kind != "deadlock"
    rows = {t["tid"]: t for t in out.threads if t["tid"] > 1}
    if not final:
        stuck = {s["tid"] for s in out.stuck}
        rows = {k: v for k, v in rows.items() if k in stuck}
    return final, frozenset((k - 2, _wait(t["state"], t["on"], names)) for k, t in rows.items()
                            if t["state"] in STATE)


def compare(exe: str, prog, limit: int = 4000) -> tuple[str, int, bool]:
    """('' or what differs, runs, was every schedule tried?)"""
    sc = Scenario([Program(exe, list(prog))], cpus=(1,))
    got: set = set()
    runs = 0
    odd = ""

    def on_run(out, _how) -> bool:
        nonlocal runs, odd
        runs += 1
        if out.kind in ("limit", "unsupported"):
            odd = f"{out.kind}: {out.detail}"
            return True
        got.add(ends_of(out))
        return False

    done, uncut = systematic(sc, 1, None, on_run, lambda: runs < limit)
    want = oracle.terminals(prog)
    if odd:
        return odd, runs, False
    for final, waits in got:
        if final and waits not in want:
            return f"tool reaches {sorted(waits)}, oracle only {[sorted(w) for w in want]}", runs, done
        if not final and not any(waits <= w for w in want):
            return f"tool calls {sorted(waits)} a deadlock, oracle {[sorted(w) for w in want]}", runs, done
    if done and uncut:
        for w in want:
            if (True, w) not in got and not any(not f and s <= w for f, s in got):
                return f"tool misses {sorted(w)}", runs, done
    return "", runs, done and uncut


def build(out: Path, arch: str = "x86_64") -> str:
    from rehearse.build import compile_c
    out.mkdir(parents=True, exist_ok=True)
    exe = str(out / f"ops-{arch}")
    compile_c([str(HERE / "guest" / "ops.c")], exe, arch)
    return exe


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--programs", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-ops", type=int, default=9)
    ap.add_argument("--limit", type=int, default=4000)
    ap.add_argument("--arch", default="x86_64")
    a = ap.parse_args()
    exe = build(HERE.parent / "out" / "tests", a.arch)
    rng = random.Random(a.seed)
    t0, runs, full, bad, stuck = time.time(), 0, 0, 0, 0
    for i in range(a.programs):
        prog = oracle.generate(rng, a.max_ops)
        diff, n, done = compare(exe, prog, a.limit)
        runs += n
        full += done
        stuck += any(oracle.terminals(prog))
        if diff:
            bad += 1
            print(f"DIFFERENT {prog}: {diff}", flush=True)
    print(f"seed {a.seed} {a.arch}: {a.programs} programs ({stuck} can get stuck), {full} explored "
          f"completely, {runs} schedules, {bad} disagreements, {time.time() - t0:.0f} s")
    return bool(bad)


if __name__ == "__main__":
    raise SystemExit(main())
