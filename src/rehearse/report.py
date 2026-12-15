"""The self-contained HTML report: one file, no network access, no scripts from
elsewhere.  This module only prepares data; ``report.html`` draws it."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from . import __version__
from .explore import Outcome, Report, Scenario
from .rules import classify, headline

CONTEXT = 3  # source lines shown around a blocked call


def _excerpt(where: dict) -> list[list]:
    """Source lines around a call, if the file is still where the compiler saw it."""
    path, line = where.get("path"), where.get("line", 0)
    if not path or not line or not Path(path).is_file():
        return []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    lo, hi = max(line - CONTEXT, 1), min(line + CONTEXT, len(lines))
    return [[n, lines[n - 1]] for n in range(lo, hi + 1)]


def _culprit(where: dict) -> dict:
    """The line to show: the caller, when the call sits in a small shared helper."""
    via = where.get("via", [])
    return via[0] if via and where.get("file", "").endswith(".h") else where


def _place(where: dict) -> dict:
    return dict(via=[dict(file=v["file"], line=v["line"], symbol=v["symbol"])
                     for v in where.get("via", [])],
                file=where.get("file", ""), line=where.get("line", 0),
                symbol=where.get("symbol", ""), call=where.get("call", ""))


def _steps(out: Outcome) -> tuple[list[dict], list[dict], list[dict]]:
    """Visible steps, the messages that travel between lanes, and early timers."""
    early = [dict(n=n, over=who) for n, who in out.early]
    steps: list[dict] = []
    arcs: dict[int, dict] = {}
    for s in out.trace:
        events = out.events[s.events[0]:s.events[1]]
        shown = [e for e in events if e.kind not in ("ready", "block")]
        if s.call == "run" and not shown and not s.choice:
            if steps:
                steps[-1]["states"] = s.states
            continue
        i = len(steps)
        for x in early:
            if x["n"] <= s.n and "i" not in x:
                x["i"] = i
        for e in events:
            seq = e.data.get("seq")
            if e.kind == "send":
                arcs[seq] = dict(kind="msg", a=s.key, i=i)
            elif e.kind == "pulse":
                arcs[seq] = dict(kind="pulse", a=e.data.get("sender", ""), i=i)
            elif e.kind in ("receive", "pulse-recv") and seq in arcs:
                arcs[seq].update(b=e.data["key"], j=i)
            elif e.kind == "reply" and seq in arcs:
                arcs[seq]["k"] = i
        steps.append(dict(
            n=s.n, t=s.t0, thread=s.key, name=s.thread, prio=s.prio, forced=bool(s.choice),
            instead=s.options[0] if s.choice else "", options=s.options, **_place(s.where),
            effects=[dict(who=e.thread, kind=e.kind, text=e.text) for e in shown],
            states=s.states))
        if steps[-1]["call"] in ("", "run"):
            steps[-1]["call"] = "continues"
    return steps, list(arcs.values()), [x for x in early if "i" in x]


def build(sc: Scenario, out: Outcome, rep: Optional[Report], replay: Optional[str]) -> dict:
    steps, arcs, early = _steps(out)
    rule = classify(out) if out.failed else None
    key = {t["name"]: f"{t['pid']}.{t['tid']}" for t in out.threads}
    doc = dict(
        version=__version__, programs=[p.name or Path(p.path).stem for p in sc.programs],
        failed=out.failed, kind=out.kind, cpus=out.ncpu, time=out.now,
        headline=headline(out) if out.failed else "No failure in this schedule",
        rule=dict(id=rule.id, title=rule.title, meaning=rule.meaning, fix=rule.fix, doc=rule.doc)
        if rule else None,
        threads=[dict(key=f"{t['pid']}.{t['tid']}", **t) for t in out.threads],
        steps=steps, arcs=arcs, early=early, switches=out.context_switches,
        cycle=[key[n] for n in out.cycle],
        stuck=[dict(key=key[s["name"]], name=s["name"], state=s["state"], on=s["on"],
                    by=s["blocked_by"], byKey=key.get(s["blocked_by"], ""), prio=s["prio"],
                    holds=s["holds"], source=_excerpt(_culprit(s["where"])),
                    hit=_culprit(s["where"]).get("line", 0), **_place(s["where"]))
               for s in out.stuck],
        findings=[dict(rule=f["rule"], severity=f["severity"], text=f["text"],
                       source=_excerpt(f["data"].get("where") or {}),
                       **_place(f["data"].get("where") or {})) for f in out.findings],
        output={k: v.decode("utf-8", "replace") for k, v in out.output.items()},
        exits=out.exit_codes, replay=Path(replay).name if replay else "")
    if rep:
        doc["search"] = dict(runs=rep.runs, steps=rep.steps, seconds=round(rep.seconds, 2),
                             foundAt=rep.found_at, foundBy=rep.found_by, shrink=rep.shrink_runs,
                             before=rep.original.context_switches if rep.original else 0,
                             complete=rep.complete, bounds=rep.exhausted_bound,
                             limits=rep.limits)
    return doc


def render(doc: dict) -> str:
    page = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    data = json.dumps(doc, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\!--")
    return page.replace("/*REHEARSE_DATA*/null", data, 1)


def write_report(path: str, sc: Scenario, out: Outcome, rep: Optional[Report] = None,
                 replay: Optional[str] = None) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(render(build(sc, out, rep, replay)), encoding="utf-8")
