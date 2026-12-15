"""Break the kernel model on purpose and count how often the tests notice.

    python scripts/mutation_test.py --count 100 --jobs 8 --seed 1

Each mutant is one small change (a flipped comparison, a dropped statement, a
different constant, ...) in a private copy of the repository.  Survivors are
printed so a person can judge whether they matter.
"""
from __future__ import annotations

import argparse
import ast
import copy
import random
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["kernel.py", "libc/ipc.py", "libc/pthread.py", "libc/timers.py", "explore.py"]
TESTS = ["tests/test_conformance.py", "tests/test_examples.py", "tests/test_explore.py",
         "tests/test_oracle.py", "tests/test_cli.py", "tests/test_kernel.py"]
SWAP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE,
        ast.GtE: ast.Gt, ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn,
        ast.NotIn: ast.In, ast.Add: ast.Sub, ast.Sub: ast.Add, ast.And: ast.Or, ast.Or: ast.And,
        ast.BitAnd: ast.BitOr, ast.BitOr: ast.BitAnd}
SKIP_CALLS = {"log", "finding"}  # wording and tracing, not behaviour


def sites(tree: ast.AST):
    """(description, function that applies the change to a node) for every site."""
    out = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Compare) and type(node.ops[0]) in SWAP:
            new = SWAP[type(node.ops[0])]
            out.append((line, f"{type(node.ops[0]).__name__} -> {new.__name__}",
                        lambda n, new=new: n.ops.__setitem__(0, new())))
        elif isinstance(node, (ast.BoolOp, ast.BinOp)) and type(node.op) in SWAP:
            if isinstance(node, ast.BinOp) and isinstance(node.left, (ast.JoinedStr, ast.Constant)):
                continue
            new = SWAP[type(node.op)]
            out.append((line, f"{type(node.op).__name__} -> {new.__name__}",
                        lambda n, new=new: setattr(n, "op", new())))
        elif isinstance(node, ast.If):
            out.append((line, "if -> if not", lambda n: setattr(
                n, "test", ast.UnaryOp(ast.Not(), n.test))))
        elif isinstance(node, ast.Constant) and type(node.value) is bool:
            out.append((line, f"{node.value} -> {not node.value}",
                        lambda n: setattr(n, "value", not n.value)))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            f = node.value.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name not in SKIP_CALLS:
                out.append((line, f"drop {name}()",
                            lambda n: setattr(n, "value", ast.Constant(None))))
        if out and len(out[-1]) == 3:
            out[-1] = (*out[-1], node)
    return out


def make(rel: str, rng: random.Random) -> tuple[str, str]:
    src = (ROOT / "src" / "rehearse" / rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    line, what, apply, node = rng.choice(sites(tree))
    before = src.splitlines()[line - 1].strip()
    apply(node)
    return ast.unparse(ast.fix_missing_locations(copy.copy(tree))), f"{rel}:{line} {what}: {before}"


def trial(job) -> tuple[str, str]:
    rel, text, label = job
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        box = Path(tmp) / "r"
        shutil.copytree(ROOT, box, ignore=shutil.ignore_patterns(
            ".git", "out", "qnx-packages", "__pycache__", ".pytest_cache", "docs"))
        (box / "src" / "rehearse" / rel).write_text(text, encoding="utf-8")
        tests = [t for t in TESTS if (box / t).exists()]
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", *tests], cwd=box,
                               capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            return "timeout", label
        return ("survived" if r.returncode == 0 else "killed"), label


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=100)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    weights = [len((ROOT / "src" / "rehearse" / t).read_text(encoding="utf-8")) for t in TARGETS]
    jobs, seen = [], set()
    while len(jobs) < a.count:
        rel = rng.choices(TARGETS, weights)[0]
        text, label = make(rel, rng)
        if label not in seen:
            seen.add(label)
            jobs.append((rel, text, label))
    tally: dict[str, int] = {}
    with ThreadPoolExecutor(a.jobs) as ex:
        for verdict, label in ex.map(trial, jobs):
            tally[verdict] = tally.get(verdict, 0) + 1
            if verdict == "survived":
                print(f"survived  {label}", flush=True)
    caught = tally.get("killed", 0) + tally.get("timeout", 0)
    print(f"{caught} of {a.count} mutants caught ({tally})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
