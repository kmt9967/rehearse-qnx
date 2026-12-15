"""The codelab is executed: every `$ rehearse` command on the page runs, and every
line of output shown there must appear.  Numbers are compared loosely."""
import re
import shlex
import shutil

from conftest import ROOT

from rehearse.cli import main


def loose(line: str) -> str:
    return re.sub(r"\d+(\.\d+)?", "#", " ".join(line.split()))


def test_every_command_on_the_page(tmp_path, monkeypatch, capsys):
    page = (ROOT / "docs" / "codelab.md").read_text(encoding="utf-8")
    for f in (ROOT / "examples" / "02_two_processes").iterdir():
        shutil.copy(f, tmp_path)
    monkeypatch.chdir(tmp_path)
    blocks = re.findall(r"(?:<!-- file: (\S+) -->\n)?```(\w+)\n(.*?)```", page, re.S)
    commands = 0
    for target, lang, body in blocks:
        if target:
            (tmp_path / target).write_text(body)
            continue
        if lang != "console" or "$ " not in body:
            continue
        for part in re.split(r"^\$ ", body, flags=re.M)[1:]:
            cmd, _, shown = part.partition("\n")
            words = shlex.split(cmd)
            assert words[0] == "rehearse"
            code = main(words[1:])
            got = capsys.readouterr().out
            lines = {loose(x) for x in got.splitlines()}
            for want in filter(None, map(loose, shown.splitlines())):
                assert any(x.startswith(want) for x in lines), f"{cmd}: no line {want!r} in\n{got}"
            assert code == (1 if "DEADLOCK" in shown else 0), cmd
            commands += 1
    assert commands == 12
