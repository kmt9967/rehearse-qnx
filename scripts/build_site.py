"""Build the project page:  python scripts/build_site.py OUT_DIR

The figures in it are recorded here, by running the examples, not typed in.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src")]

from rehearse import report  # noqa: E402
from rehearse.build import compile_c  # noqa: E402
from rehearse.explore import Fixed, Program, Scenario, explore, run  # noqa: E402

REPO = "https://github.com/kmt9967/rehearse-qnx"
REPORTS = {
    "two-processes": ("02_two_processes", ["map", "navigation", "display"]),
    "callback": ("01_callback_deadlock", ["motor"]),
    "priority-inversion": ("03_priority_inversion", ["brake"]),
    "lost-wakeup": ("04_lost_wakeup", ["queue"]),
    "unblock-pulse": ("05_unblock_pulse", ["valve"]),
    "lock-over-send": ("07_lock_over_send", ["cache"]),
}


def scenario(tmp: str, folder: str, names: list[str]) -> Scenario:
    progs = []
    for n in names:
        exe = str(Path(tmp) / n)
        compile_c([str(ROOT / "examples" / folder / f"{n}.c")], exe)
        progs.append(Program(exe, name=n))
    return Scenario(progs)


def codelab() -> str:
    import markdown
    text = (ROOT / "docs" / "codelab.md").read_text(encoding="utf-8")
    md = markdown.Markdown(extensions=["fenced_code", "tables", "toc"])
    body = md.convert(re.sub(r"<!-- file: (\S+) -->\n", r"**\1**\n\n", text))

    def colour(m: re.Match) -> str:
        t = m.group(1)
        t = re.sub(r"^(\$)", r'<span class="d">\1</span>', t, flags=re.M)
        t = re.sub(r"\b(DEADLOCK)\b", r'<span class="r">\1</span>', t)
        t = re.sub(r"\b(SEND|REPLY)-blocked", r'<span class="y">\1</span>-blocked', t)
        return '<pre><code class="language-console">' + t + "</code></pre>"

    body = re.sub(r'<pre><code class="language-console">(.*?)</code></pre>', colour, body, flags=re.S)
    body = body.replace("<table>", '<div class="tbl"><table>').replace("</table>", "</table></div>")
    steps = "".join(f'<a href="#{t["id"]}">{html.escape(t["name"])}</a>'
                    for t in md.toc_tokens[0]["children"])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Codelab: find and fix a QNX message-passing deadlock</title>
<meta name="description" content="A 25-minute QNX 8.0 codelab: make a deadlock happen, see why sleep() does not fix it, repair the design.">
<link rel="stylesheet" href="style.css"></head><body><div class="wrap">
<div class="bar"><b><a href="./" style="text-decoration:none">Rehearse</a></b><nav><a href="{REPO}/blob/main/docs/codelab.md">Source</a><a href="{REPO}">GitHub</a></nav></div>
<div class="lab"><aside>{steps}</aside><article>{body}</article></div>
<footer>Apache-2.0. Not affiliated with or endorsed by QNX or BlackBerry.</footer></div>
<script>
const links = [...document.querySelectorAll("aside a")];
const seen = new IntersectionObserver(es => es.forEach(e => {{ if (e.isIntersecting) links.forEach(a => a.classList.toggle("on", a.hash === "#" + e.target.id)); }}), {{rootMargin: "0px 0px -75% 0px"}});
document.querySelectorAll("article h2").forEach(h => seen.observe(h));
</script></body></html>
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--zstd", default="300")
    ap.add_argument("--diff", default="400")
    ap.add_argument("--mutants", default="")
    a = ap.parse_args()
    (a.out / "reports").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for slug, (folder, names) in REPORTS.items():
            sc = scenario(tmp, folder, names)
            rep = explore(sc, runs=2000)
            report.write_report(str(a.out / "reports" / f"{slug}.html"), sc, rep.failure, rep,
                                f"{slug}.json")
            if slug == "two-processes":
                ordinary = run(sc, Fixed({}), 1, trace=True)
                runs = [report.build(sc, o, None, None) for o in (ordinary, rep.failure)]
    keep = ("steps", "arcs", "threads")
    data = json.dumps([{k: r[k] for k in keep} for r in runs], separators=(",", ":"))
    page = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    if not a.mutants:
        page = re.sub(r'<tr><td class="n">/\*N_MUT.*?</tr>', "", page, flags=re.S)
    for mark, value in (("/*RUNS*/null", data), ("/*N_ZSTD*/", a.zstd), ("/*N_DIFF*/", a.diff),
                        ("/*N_MUT*/", a.mutants)):
        page = page.replace(mark, value)
    (a.out / "index.html").write_text(page, encoding="utf-8")
    (a.out / "codelab.html").write_text(codelab(), encoding="utf-8")
    shutil.copy(ROOT / "site" / "style.css", a.out)
    (a.out / ".nojekyll").write_text("")
    for img in (ROOT / "assets").glob("cover.png"):
        shutil.copy(img, a.out)


if __name__ == "__main__":
    main()
