"""The command line, as a user or a CI job sees it."""
import json
import re

import pytest

from rehearse.cli import main

from conftest import ROOT

MOTOR = ROOT / "examples" / "01_callback_deadlock" / "motor.c"


@pytest.fixture
def motor(cc):
    return cc(MOTOR)


def call(capsys, *args):
    code = main([str(a) for a in args])
    got = capsys.readouterr()
    return code, got.out, got.err


def test_explore_save_replay_report_json(capsys, motor, tmp_path):
    rec, rep, js = tmp_path / "r.json", tmp_path / "r.html", tmp_path / "x.json"
    code, out, _ = call(capsys, "explore", motor, "--save", rec, "--report", rep, "--json", js)
    assert code == 1
    assert "DEADLOCK" in out and "motor.c:49" in out and "motor.c:71" in out
    doc = json.loads(js.read_text())
    assert doc["result"] == "failure" and doc["failure"]["rule"] == "deadlock"
    assert doc["failure"]["cycle"] == ["motor/motor", "motor/monitor"]

    code, out, _ = call(capsys, "replay", rec, "--trace")
    assert code == 1 and "DEADLOCK" in out and "MsgSend" in out
    assert "different failure" not in out

    page = rep.read_text(encoding="utf-8")
    assert "REHEARSE_DATA" not in page
    assert not re.search(r"""(src|href)\s*=\s*["']https?:""", page)  # works offline
    data = json.loads(re.search(r"const D = (.*);\n", page).group(1).replace("<\\/", "</"))
    assert data["failed"] and len(data["cycle"]) == 2
    assert {s["name"] for s in data["stuck"]} == {"motor/main", "motor/motor", "motor/monitor"}


def test_replay_after_the_fix_says_so(capsys, cc, motor, tmp_path):
    rec = tmp_path / "r.json"
    call(capsys, "explore", motor, "--save", rec)
    doc = json.loads(rec.read_text())
    doc["programs"][0]["path"] = cc(MOTOR, "x86_64", "-DFIXED")
    rec.write_text(json.dumps(doc))
    code, out, _ = call(capsys, "replay", rec)
    assert code == 0 and "has changed" in out and "NO FAILURE" in out


def test_clean_program(capsys, cc):
    code, out, _ = call(capsys, "explore", cc(MOTOR, "x86_64", "-DFIXED"), "--runs", 50)
    assert code == 0 and "NO FAILURE" in out and "50 schedules" in out


def test_run_passes_output_and_exit_code(capsys, cc):
    exe = cc('#include <stdio.h>\nint main(int c, char **v) { printf("%d %s\\n", c, v[1]); return 3; }')
    code, out, _ = call(capsys, "run", f'"{exe}" hello' if " " in exe else f"{exe} hello")
    assert code == 3 and out == "2 hello\n"


def test_two_architectures_in_one_system(capsys, cc):
    """A scenario may mix programs built for different targets."""
    d = ROOT / "examples" / "02_two_processes"
    code, out, _ = call(capsys, "explore", cc(d / "map.c", "aarch64"), cc(d / "navigation.c"),
                        cc(d / "display.c", "aarch64"))
    assert code == 1 and "map and navigation wait for each other" in out


def test_scenario_file(capsys, cc, tmp_path):
    d = ROOT / "examples" / "02_two_processes"
    f = tmp_path / "s.toml"
    f.write_text("cpus = [1]\n" + "".join(
        f"[[program]]\npath = '{cc(d / (n + '.c'))}'\nprio = {p}\n"
        for n, p in (("map", 10), ("navigation", 10), ("display", 10))))
    assert call(capsys, "explore", "--scenario", f)[0] == 1
    f.write_text("[[program]]\npath='x'\ncolour=3\n")
    code, _, err = call(capsys, "explore", "--scenario", f)
    assert code == 2 and "colour" in err
    f.write_text("cpus = [1")
    assert call(capsys, "explore", "--scenario", f)[0] == 2


def test_check(capsys, motor):
    code, out, _ = call(capsys, "check", motor)
    assert code == 0 and "ready" in out


def test_unsupported_call_is_not_a_pass(capsys, cc):
    """A function outside the model ends the run with exit status 2 and its name."""
    exe = cc("int fancy_driver_call(int);\nint main(void) { return fancy_driver_call(1); }"
             "\n__asm__(\".weak fancy_driver_call\");")
    code, out, _ = call(capsys, "explore", exe)
    assert code == 2 and "fancy_driver_call" in out and "NO FAILURE" not in out


@pytest.mark.parametrize("args", [
    ["explore"], ["explore", "missing"], ["run", "missing"], ["replay", "missing.json"],
    ["replay", MOTOR], ["check", MOTOR], ["explain", "nonsense"],
    ["explore", "{motor}", "--cpus", "zero"], ["explore", "{motor}", "--cpus", "0"],
    ["explore", "{motor}", "--prio", "motor"], ["explore", "{motor}", "--prio", "motor=999"],
    ["explore", "{motor}", "--prio", "other=5"]])
def test_mistakes_get_a_message(capsys, motor, args):
    code, out, err = call(capsys, *[str(a).replace("{motor}", motor) for a in args])
    assert code == 2 and err.startswith("rehearse: ") and "Traceback" not in err


@pytest.mark.parametrize("change", [
    lambda d: d.pop("programs"), lambda d: d.update(format=99), lambda d: d.update(schedule=[1]),
    lambda d: d.update(schedule={"x": 1}), lambda d: d["programs"][0].pop("sha256")])
def test_damaged_replay_file(capsys, motor, tmp_path, change):
    rec = tmp_path / "r.json"
    call(capsys, "explore", motor, "--save", rec)
    doc = json.loads(rec.read_text())
    change(doc)
    rec.write_text(json.dumps(doc))
    assert call(capsys, "replay", rec)[0] == 2


def test_compile_error_is_shown(capsys, tmp_path):
    bad = tmp_path / "bad.c"
    bad.write_text("int main(void) { return x; }")
    code, out, _ = call(capsys, "cc", bad, "-o", tmp_path / "bad")
    assert code == 1 and "undeclared" in out


def test_every_rule_is_explained(capsys):
    from rehearse.rules import RULES
    for r in RULES:
        code, out, _ = call(capsys, "explain", r)
        assert code == 0 and "https://www.qnx.com/developers/docs/8.0/" in out


def test_every_finding_in_the_code_has_a_rule():
    from rehearse.rules import RULES
    src = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src" / "rehearse").rglob("*.py"))
    used = set(re.findall(r'finding\(\s*"([a-z-]+)",\s*"error"', src))
    assert used and used <= set(RULES)


def test_github_annotations(capsys, motor, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    _, out, _ = call(capsys, "explore", motor)
    assert re.search(r"::error file=.*motor\.c,line=49,title=Rehearse Deadlock::", out)


def test_demo(capsys, tmp_path):
    code, out, _ = call(capsys, "demo", "-o", tmp_path / "d")
    assert code == 0 and "DEADLOCK" in out and (tmp_path / "d" / "report.html").is_file()


def test_packaged_demo_is_the_first_example():
    assert (ROOT / "src/rehearse/demo/motor.c").read_bytes() == MOTOR.read_bytes()


def test_report_page_renders_in_a_browser(tmp_path, cc):
    """Run the page's script in Chrome, when there is one, and read what a person would read."""
    pw = pytest.importorskip("playwright.sync_api")
    from rehearse import report
    from rehearse.explore import Program, Scenario, explore
    folder = ROOT / "examples" / "02_two_processes"
    sc = Scenario([Program(cc(folder / f"{n}.c"), name=n) for n in ("map", "navigation", "display")])
    rep = explore(sc)
    page_file = tmp_path / "r.html"
    report.write_report(str(page_file), sc, rep.failure, rep, None)
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except pw.Error:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        errors = []
        page.on("pageerror", errors.append)
        page.goto(page_file.as_uri())
        text = page.inner_text("body")
        browser.close()
    assert not errors
    assert "called from map.c:25" in text and "called from navigation.c:12" in text
    assert "[object" not in text and "undefined" not in text and "NaN" not in text
