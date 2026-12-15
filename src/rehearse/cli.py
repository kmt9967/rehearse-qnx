"""The ``rehearse`` command."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import textwrap
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .elf import LoadError, is_qnx, load_image
from .explore import Fixed, Outcome, Program, Report, Scenario, check_inputs, explore, replay, run
from .rules import RULES, classify, headline

REPLAY_FORMAT = 1
OK, FOUND, USAGE, INCONCLUSIVE = 0, 1, 2, 3


class Usage(Exception):
    """A mistake in the command line or an input file."""


# ---------------------------------------------------------------- terminal
class Term:
    def __init__(self, stream=None):
        self.out = stream or sys.stdout
        enc = (getattr(self.out, "encoding", "") or "").lower()
        self.utf = "utf" in enc
        self.color = (self.out.isatty() or bool(os.environ.get("FORCE_COLOR"))) and not (
            os.environ.get("NO_COLOR"))
        if self.color and os.name == "nt":
            os.system("")  # switches the console to ANSI processing

    def c(self, code: str, s: object) -> str:
        return f"\x1b[{code}m{s}\x1b[0m" if self.color else str(s)

    def bold(self, s): return self.c("1", s)
    def dim(self, s): return self.c("2", s)
    def red(self, s): return self.c("1;31", s)
    def green(self, s): return self.c("1;32", s)
    def yellow(self, s): return self.c("33", s)
    def cyan(self, s): return self.c("36", s)

    def p(self, s: object = "") -> None:
        s = str(s)
        if not self.utf:
            s = s.encode("ascii", "replace").decode()
        print(s, file=self.out)

    def para(self, s: str, indent: str = "  ") -> None:
        self.p(textwrap.fill(s, 86, initial_indent=indent, subsequent_indent=indent))


def place(where: dict) -> str:
    if where.get("file"):
        return f"{where['file']}:{where['line']}"
    return where.get("symbol", "")


# ------------------------------------------------------------------ inputs
def parse_program(spec: str) -> Program:
    """``path`` or ``"path arg arg"``; quoted as one shell word."""
    if os.path.isfile(spec):
        return Program(spec)
    words = [w.strip("'\"") for w in shlex.split(spec, posix=os.name != "nt")]
    if not words:
        raise Usage("empty program name")
    return Program(words[0], words[1:])


def _toml(path: str) -> dict:
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except OSError as e:
        raise Usage(f"cannot read scenario {path}: {e.strerror}") from e
    except tomllib.TOMLDecodeError as e:
        raise Usage(f"{path}: {e}") from e


def load_scenario(path: str) -> Scenario:
    data = _toml(path)
    base = Path(path).resolve().parent
    known = {"program", "cpus", "jitter", "race_start", "max_steps", "max_time_ms", "root",
             "inversion_ms"}
    if set(data) - known:
        raise Usage(f"{path}: unknown setting {sorted(set(data) - known)[0]!r}; "
                    f"known: {', '.join(sorted(known))}")
    progs = []
    for i, p in enumerate(data.get("program", []), 1):
        if "path" not in p:
            raise Usage(f"{path}: program {i} has no path")
        extra = set(p) - {"path", "args", "prio", "name"}
        if extra:
            raise Usage(f"{path}: program {i}: unknown setting {sorted(extra)[0]!r}")
        progs.append(Program(str(base / p["path"]), p.get("args", []), p.get("prio", 10),
                             p.get("name", "")))
    if not progs:
        raise Usage(f"{path}: needs at least one [[program]]")
    sc = Scenario(progs)
    for k in known - {"program"}:
        if k in data:
            setattr(sc, k, data[k])
    if sc.root:
        sc.root = str(base / sc.root)
    return sc


def scenario_from(a: argparse.Namespace) -> Scenario:
    if getattr(a, "scenario", None):
        sc = load_scenario(a.scenario)
        sc.programs += [parse_program(s) for s in a.programs]
    elif a.programs:
        sc = Scenario([parse_program(s) for s in a.programs])
    else:
        raise Usage("name at least one program, or use --scenario FILE")
    for item in a.prio or []:
        name, _, value = item.partition("=")
        hit = [p for p in sc.programs if name in (p.name, Path(p.path).stem)]
        if not hit or not value.isdigit():
            raise Usage(f"--prio {item}: expected NAME=PRIORITY with a program from this run")
        for p in hit:
            p.prio = int(value)
    if a.cpus:
        try:
            sc.cpus = tuple(int(x) for x in a.cpus.split(","))
        except ValueError as e:
            raise Usage(f"--cpus {a.cpus}: expected numbers such as 1,2") from e
    if any(not 1 <= n <= 64 for n in sc.cpus) or not sc.cpus:
        raise Usage("--cpus: between 1 and 64")
    if any(not 1 <= p.prio <= 255 for p in sc.programs):
        raise Usage("priorities go from 1 to 255")
    for flag in ("jitter", "race_start"):
        if getattr(a, flag, False):
            setattr(sc, flag, True)
    if getattr(a, "max_steps", None):
        sc.max_steps = a.max_steps
    sc.root = getattr(a, "root", None) or sc.root
    sc.libpath = tuple(a.libpath or ())
    sc.allow_foreign = a.allow_foreign
    for p in sc.programs:
        load_image(p.path, want_exec=True)  # fail early, with a useful message
    return sc


# ------------------------------------------------------------ replay files
def save_replay(path: str, sc: Scenario, out: Outcome) -> None:
    base = Path(path).resolve().parent

    def rel(p: str) -> str:
        try:
            return Path(os.path.relpath(p, base)).as_posix()
        except ValueError:  # different drive on Windows
            return str(p)

    doc = dict(
        format=REPLAY_FORMAT, tool=f"rehearse {__version__}",
        programs=[dict(path=rel(p.path), args=list(p.args), prio=p.prio, name=p.name, sha256=h)
                  for p, h in zip(sc.programs, check_inputs(sc.programs))],
        cpus=out.ncpu, jitter=sc.jitter, race_start=sc.race_start, max_steps=sc.max_steps,
        schedule={str(k): v for k, v in sorted(out.schedule.items())},
        expect=list(out.signature), headline=headline(out))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def load_replay(path: str) -> tuple[Scenario, dict, list[str]]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise Usage(f"cannot read {path}: {e.strerror}") from e
    except ValueError as e:
        raise Usage(f"{path} is not a replay file: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != REPLAY_FORMAT:
        raise Usage(f"{path}: not a replay file of format {REPLAY_FORMAT}")
    try:
        base = Path(path).resolve().parent
        progs = [Program(str(base / p["path"]), p["args"], p["prio"], p["name"])
                 for p in doc["programs"]]
        sc = Scenario(progs, cpus=(int(doc["cpus"]),), jitter=doc["jitter"],
                      race_start=doc["race_start"], max_steps=doc["max_steps"])
        doc["schedule"] = {int(k): int(v) for k, v in doc["schedule"].items()}
        stale = [p.path for p, h, d in zip(progs, check_inputs(progs), doc["programs"])
                 if h != d["sha256"]]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise Usage(f"{path}: damaged replay file ({type(e).__name__}: {e})") from e
    return sc, doc, stale


# ---------------------------------------------------------------- printing
def show_failure(tm: Term, out: Outcome) -> None:
    rule = classify(out)
    tm.p()
    tm.p(f"{tm.red(rule.title.upper())}  {tm.bold(headline(out))}")
    tm.p()
    rows = {s["name"]: s for s in out.stuck}
    order = out.cycle + [n for n in rows if n not in out.cycle]
    for n in order:
        s = rows[n]
        mark = tm.red(">") if n in out.cycle else " "
        on = f" on {s['on']}" if s["on"] else ""
        by = f", needs {tm.bold(s['blocked_by'])}" if s["blocked_by"] else ""
        tm.p(f"  {mark} {tm.bold(n):<{34 if tm.color else 26}} {tm.yellow(s['state'])}-blocked"
             f"{on}{by}")
        w = s["where"]
        if w:
            via = "".join(f", called from {place(v)}" for v in w.get("via", [])[:1])
            tm.p(f"      {tm.dim('in ' + w.get('call', '?') + '()  ')}{tm.cyan(place(w))}"
                 f"{tm.dim(via)}")
    for f in out.errors:
        if f["text"] != headline(out):
            tm.para(f"{f['rule']}: {f['text']}")
        w = f["data"].get("where")
        if w and place(w):
            tm.p(f"      {tm.cyan(place(w))}")
    tm.p()
    n = out.context_switches
    if n == 0:
        tm.p(f"  Schedule: the ordinary one, on {_cpu(out.ncpu)}. It fails every time.")
    else:
        tm.p(f"  Schedule: {n} deviation{'s' * (n > 1)} from the ordinary one, on "
             f"{_cpu(out.ncpu)}:")
        rows = [(n, f"{tm.bold('a timer expires')} before {who} goes on")
                for n, who in out.early]
        rows += [(s.n, f"{tm.bold(s.thread)} gets to {s.call}() {tm.cyan(place(s.where))} "
                 f"before {s.options[0]} goes on") for s in out.trace if s.choice]
        for n, text in sorted(rows):
            tm.p(f"    step {n}: {text}")
    tm.p()
    tm.p(f"  {tm.bold('Why')}")
    tm.para(rule.meaning, "    ")
    tm.p(f"  {tm.bold('Fix')}")
    tm.para(rule.fix, "    ")
    tm.p(f"  {tm.dim(rule.doc)}")


def _cpu(n: int) -> str:
    return "1 CPU" if n == 1 else f"{n} CPUs"


def coverage(rep: Report) -> str:
    if rep.complete:
        return "every schedule of the model was tried"
    if rep.exhausted_bound:
        parts = [f"{_cpu(n)}: all with up to {b} preemption{'s' * (b != 1)}"
                 for n, b in sorted(rep.exhausted_bound.items())]
        return "systematic part covered " + "; ".join(parts)
    return "systematic part did not finish a bound"


def show_report(tm: Term, rep: Report) -> None:
    rate = rep.runs / rep.seconds if rep.seconds else 0
    if rep.unsupported:
        tm.p(f"{tm.yellow('NOT SUPPORTED')}  {rep.unsupported}")
        return
    if rep.failure:
        show_failure(tm, rep.failure)
        tm.p()
        tm.p(tm.dim(f"  Found in run {rep.found_at} ({rep.found_by} search); "
                    f"{rep.shrink_runs} more to shrink it; {rep.seconds:.1f} s in all."))
        if len(rep.others) > 1:
            tm.p(tm.dim(f"  {len(rep.others)} different failures, {rep.failing_runs} of "
                        f"{rep.runs} runs failed."))
    else:
        tm.p(f"{tm.green('NO FAILURE')}  {rep.runs} schedules, {rep.steps} kernel and libc "
             f"steps, {rep.seconds:.1f} s ({rate:.0f} schedules/s)")
        tm.p(f"  Coverage: {coverage(rep)}.")
        if rep.limits:
            tm.p(tm.yellow(f"  {rep.limits} runs hit the step or time limit and say nothing "
                           "about what comes after it."))
        if rep.timed and not rep.scenario.jitter:
            tm.p("  Some threads only run in this order because of a sleep or a timeout. Add")
            tm.p(f"  {tm.bold('--jitter')} to find out what happens when the others are slower "
                 "than that.")
        base = rep.baseline
        if base and base.kind == "idle":
            tm.p("  At the end every remaining process waits for messages, as servers do.")
    for f in list(rep.warnings.values())[:8]:
        tm.p(f"  {tm.yellow('note')} {f['text']}")


def to_json(sc: Scenario, rep: Report) -> dict:
    f = rep.failure
    doc = dict(tool=f"rehearse {__version__}", programs=[Path(p.path).name for p in sc.programs],
               result="unsupported" if rep.unsupported else "failure" if f else "no-failure",
               runs=rep.runs, steps=rep.steps, seconds=round(rep.seconds, 3),
               complete=rep.complete, preemption_bound=rep.exhausted_bound,
               depends_on_time=rep.timed, runs_at_limit=rep.limits, unsupported=rep.unsupported,
               notes=[w["text"] for w in rep.warnings.values()])
    if f:
        rule = classify(f)
        doc["failure"] = dict(
            rule=rule.id, title=rule.title, headline=headline(f), cpus=f.ncpu,
            found_in_run=rep.found_at, schedule={str(k): v for k, v in f.schedule.items()},
            cycle=f.cycle, blocked=f.stuck, doc=rule.doc,
            findings=[dict(rule=x["rule"], text=x["text"]) for x in f.errors])
    return doc


def annotate(out: Outcome) -> None:
    """GitHub Actions: mark the blocked source lines in the pull request."""
    text = headline(out).replace("%", "%25").replace("\n", "%0A")
    spots = [s["where"] for s in out.stuck if not out.cycle or s["name"] in out.cycle]
    spots += [f["data"].get("where") or {} for f in out.errors]
    for w in spots:
        if w.get("file"):
            src = w.get("path") or w["file"]
            try:
                src = os.path.relpath(src)
            except ValueError:
                pass
            print(f"::error file={Path(src).as_posix()},line={w['line']},"
                  f"title=Rehearse {classify(out).title}::{text}")


# ---------------------------------------------------------------- commands
def cmd_run(a, tm: Term) -> int:
    sc = scenario_from(a)
    if a.stdin:
        sc.stdin = Path(a.stdin).read_bytes()
    sc.max_steps = a.max_steps or 1_000_000

    def echo(name: str, data: bytes) -> None:
        sys.stdout.write(data.decode("utf-8", "replace"))
        sys.stdout.flush()

    out = run(sc, Fixed({}), sc.cpus[0], trace=True, echo=echo)
    if out.kind == "unsupported":
        tm.p(f"{tm.yellow('NOT SUPPORTED')}  {out.detail}")
        return USAGE
    if out.failed:
        show_failure(tm, out)
        return FOUND
    if out.kind == "limit":
        tm.p(tm.yellow(out.detail))
        return INCONCLUSIVE
    codes = [c for c in out.exit_codes.values() if c]
    return codes[0] if codes else OK


def cmd_explore(a, tm: Term) -> int:
    sc = scenario_from(a)
    live = tm.color and not a.quiet

    def progress(rep: Report) -> None:
        if live and rep.runs % 25 == 0:
            print(f"\r\x1b[K  {rep.runs} schedules tried", end="", file=sys.stderr, flush=True)

    if not a.quiet:
        names = ", ".join(p.name or Path(p.path).stem for p in sc.programs)
        tm.p(tm.dim(f"rehearse {__version__}: {names} on a model of the QNX 8.0 kernel, "
                    f"{' and '.join(_cpu(n) for n in sc.cpus)}"))
    runs = a.runs or (1_000_000 if a.exhaustive else 2000)
    seconds = a.seconds or (600 if a.exhaustive else 60)
    rep = explore(sc, runs, seconds, a.seed, a.keep_going, not a.no_shrink, progress,
                  a.exhaustive)
    if live:
        print("\r\x1b[K", end="", file=sys.stderr)
    show_report(tm, rep)
    if a.json:
        text = json.dumps(to_json(sc, rep), indent=2)
        if a.json == "-":
            print(text)
        else:
            Path(a.json).write_text(text + "\n", encoding="utf-8")
    out = rep.failure
    if out:
        if a.save:
            save_replay(a.save, sc, out)
            tm.p(f"  Replay: rehearse replay {a.save}")
        if os.environ.get("GITHUB_ACTIONS"):
            annotate(out)
    if a.report:
        from .report import write_report
        target = out or run(sc, Fixed({}), sc.cpus[0], trace=True)
        write_report(a.report, sc, target, rep, a.save)
        tm.p(f"  Report: {a.report}")
    if rep.unsupported:
        return USAGE
    if out:
        return FOUND
    return INCONCLUSIVE if rep.limits == rep.runs else OK


def cmd_replay(a, tm: Term) -> int:
    sc, doc, stale = load_replay(a.file)
    for p in stale:
        tm.p(tm.yellow(f"note: {Path(p).name} has changed since this schedule was recorded"))
    out = replay(sc, doc["schedule"], sc.cpus[0])
    if out.kind == "unsupported":
        tm.p(f"{tm.yellow('NOT SUPPORTED')}  {out.detail}")
        return USAGE
    if a.report:
        from .report import write_report
        write_report(a.report, sc, out, None, a.file)
        tm.p(f"  Report: {a.report}")
    if a.trace:
        for s in out.trace:
            if s.call != "run":
                tm.p(f"{s.n:4} {s.t0 / 1000:10.1f} us  {s.thread:<24} {s.call:<22} "
                     f"{place(s.where)}")
    if not out.failed:
        tm.p(f"{tm.green('NO FAILURE')}  this schedule now finishes normally")
        return OK
    show_failure(tm, out)
    if list(out.signature) != doc["expect"]:
        tm.p(tm.yellow("  This is a different failure from the recorded one: "
                       f"{doc.get('headline', '')}"))
    return FOUND


def cmd_check(a, tm: Term) -> int:
    """Can this program be rehearsed?  Looks only at the file."""
    from . import libc  # noqa: F401
    from .libc import DATA_OBJECTS
    from .machine import REGISTRY
    bad = 0
    for path in a.files:
        img = load_image(path)
        qnx = is_qnx(img)
        tm.p(f"{tm.bold(path)}")
        tm.p(f"  {'QNX' if qnx else tm.red('not QNX')} {img.arch} "
             f"{'executable' if img.interp else 'shared library'}, "
             f"{'position-independent' if img.pie else 'fixed address'}")
        fns = {n: t for n, t in img.imports.items() if t != "OBJECT"}
        here = Path(path).resolve().parent
        libs = [load_image(str(d / n)) for n in img.needed
                for d in (here, here.parent / "lib") if (d / n).is_file()]
        known = {e for i in libs for e in i.exports}
        weak = {"_ITM_deregisterTMCloneTable", "_ITM_registerTMCloneTable", "__gmon_start__"}
        miss = sorted(n for n in fns
                      if n not in REGISTRY and n not in DATA_OBJECTS and n not in known | weak)
        vis = sorted(n for n in fns if n in REGISTRY and REGISTRY[n].visible)
        tm.p(f"  imports {len(fns)} functions; {len(vis)} are scheduling points"
             + (f": {', '.join(vis[:12])}{' ...' * (len(vis) > 12)}" if vis else ""))
        if miss:
            tm.para(f"not modelled yet: {', '.join(miss)}")
            tm.p("  (only a problem if the program reaches one of them)")
        else:
            tm.p(f"  {tm.green('ready')}: everything it imports is modelled")
        bad |= bool(miss) or not qnx
    return FOUND if bad else OK


def cmd_cc(a, tm: Term) -> int:
    from .build import BuildError, compile_c
    try:
        used = compile_c(a.sources, a.output, a.arch, [f"-D{d}" for d in a.define or []],
                         a.bundled)
    except BuildError as e:
        tm.p(tm.red("error") + f"  {e}")
        return FOUND
    how = ("QNX SDP compiler (qcc)" if used == "qcc" else
           "bundled compiler: for rehearsal only, use qcc for a target")
    tm.p(f"{a.output}  {tm.dim(f'[{a.arch}, {how}]')}")
    return OK


def cmd_explain(a, tm: Term) -> int:
    if not a.rule:
        for r in RULES.values():
            tm.p(f"  {r.id:<26}{r.title}")
        return OK
    r = RULES.get(a.rule)
    if r is None:
        raise Usage(f"no rule {a.rule!r}; run 'rehearse explain' for the list")
    tm.p(tm.bold(r.title))
    tm.para(r.meaning)
    tm.p()
    tm.para(r.fix)
    tm.p()
    tm.p(f"  {r.doc}")
    return OK


def cmd_demo(a, tm: Term) -> int:
    from .build import compile_c
    src = Path(__file__).with_name("demo") / "motor.c"
    out = Path(a.output)
    out.mkdir(parents=True, exist_ok=True)
    exe, rep = str(out / "motor"), str(out / "report.html")
    tm.p(tm.dim(f"$ rehearse cc {src.name} -o {exe}"))
    compile_c([str(src)], exe)
    tm.p(tm.dim(f"$ rehearse explore {exe} --report {rep}"))
    args = build_parser().parse_args(
        ["explore", exe, "--report", rep, "--save", str(out / "deadlock.json")])
    return OK if cmd_explore(args, tm) == FOUND else FOUND


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="rehearse", description="Run a compiled QNX 8.0 program through every schedule the "
        "kernel could pick, on your own computer, and replay the one that fails.",
        epilog="Exit status: 0 nothing found, 1 failure found, 2 usage or unsupported, "
        "3 inconclusive.")
    ap.add_argument("--version", action="version", version=f"rehearse {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def common(p, programs=True):
        p.add_argument("programs", nargs="*" if programs else "?", metavar="PROGRAM",
                       help='an executable, or "executable arg ..." in quotes; several are '
                       "started in order, each once the one before it is up")
        p.add_argument("--cpus", metavar="N[,N]", help="CPU counts to model (default 1,2)")
        p.add_argument("--prio", action="append", metavar="NAME=N", help="starting priority")
        p.add_argument("--libpath", action="append", metavar="DIR",
                       help="where to find shared libraries")
        p.add_argument("--root", metavar="DIR", help="files the program may read")
        p.add_argument("--max-steps", type=int, metavar="N")
        p.add_argument("--allow-foreign", action="store_true", help=argparse.SUPPRESS)

    p = sub.add_parser("run", help="run once with the ordinary schedule")
    common(p)
    p.add_argument("--stdin", metavar="FILE")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("explore", help="search for a schedule that fails")
    common(p)
    p.add_argument("--scenario", metavar="FILE.toml", help="programs and settings from a file")
    p.add_argument("--runs", type=int, help="schedules to try (default 2000)")
    p.add_argument("--seconds", type=float, help="time limit (default 60, exhaustive 600)")
    p.add_argument("--exhaustive", action="store_true",
                   help="try every schedule; practical for small systems")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--jitter", action="store_true",
                   help="let timeouts and sleeps expire while threads are still busy")
    p.add_argument("--race-start", action="store_true", help="start all programs at once")
    p.add_argument("--keep-going", action="store_true", help="do not stop at the first failure")
    p.add_argument("--no-shrink", action="store_true", help="keep the schedule as found")
    p.add_argument("--report", metavar="FILE.html", help="write a visual report")
    p.add_argument("--save", metavar="FILE.json", help="write a replay file")
    p.add_argument("--json", metavar="FILE", help="machine-readable result, - for stdout")
    p.add_argument("-q", "--quiet", action="store_true")
    p.set_defaults(fn=cmd_explore)

    p = sub.add_parser("replay", help="repeat a recorded schedule exactly")
    p.add_argument("file", metavar="FILE.json")
    p.add_argument("--report", metavar="FILE.html")
    p.add_argument("--trace", action="store_true", help="print every kernel call")
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("check", help="can this program be rehearsed?")
    p.add_argument("files", nargs="+", metavar="FILE")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("cc", help="compile C, with qcc or the bundled compiler")
    p.add_argument("sources", nargs="+", metavar="FILE.c")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--arch", choices=["x86_64", "aarch64"], default="x86_64")
    p.add_argument("-D", dest="define", action="append", metavar="NAME[=VALUE]")
    p.add_argument("--bundled", action="store_true", help="ignore qcc even if it is installed")
    p.set_defaults(fn=cmd_cc)

    p = sub.add_parser("explain", help="what a finding means and how to fix it")
    p.add_argument("rule", nargs="?")
    p.set_defaults(fn=cmd_explain)

    p = sub.add_parser("demo", help="build and explore a small deadlock")
    p.add_argument("-o", "--output", default="rehearse-demo", metavar="DIR")
    p.set_defaults(fn=cmd_demo)
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(errors="replace")
    a = build_parser().parse_args(argv)
    tm = Term()
    try:
        return a.fn(a, tm)
    except (Usage, LoadError) as e:
        print(f"rehearse: {e}", file=sys.stderr)
        return USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
