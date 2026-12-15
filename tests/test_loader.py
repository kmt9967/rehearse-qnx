"""Bad input must end in a clear message, never in a traceback."""
import random
import sys

import pytest

from rehearse.elf import LoadError, load_image
from rehearse.explore import Fixed, Program, Scenario, run

from conftest import ROOT


def test_not_there(tmp_path):
    with pytest.raises(LoadError, match="cannot open"):
        load_image(str(tmp_path / "nothing"))


@pytest.mark.parametrize("data,why", [
    (b"", "not an ELF"), (b"MZ" + bytes(100), "not an ELF"), (b"\x7fELF", "malformed"),
    (b"\x7fELF\x01\x01\x01" + bytes(20), "malformed"),
    (b"\x7fELF\x01\x01\x01" + bytes(60), "EM_NONE is not supported"), (b"#!/bin/sh\necho hi\n", "not an ELF")])
def test_wrong_kind_of_file(tmp_path, data, why):
    p = tmp_path / "f"
    p.write_bytes(data)
    with pytest.raises(LoadError, match=why):
        load_image(str(p))


def test_python_itself_is_refused():
    with pytest.raises(LoadError):
        sc = Scenario([Program(sys.executable)])
        run(sc, Fixed({}), 1)


def test_foreign_elf_is_refused(cc, tmp_path):
    raw = open(cc(ROOT / "examples/01_callback_deadlock/motor.c"), "rb").read()
    p = tmp_path / "linux"
    p.write_bytes(raw.replace(b"ldqnx-64.so.2", b"ld-linux.so.2"))
    with pytest.raises(LoadError, match="QNX"):
        run(Scenario([Program(str(p))]), Fixed({}), 1)


def test_damaged_binaries_never_crash_the_tool(cc, tmp_path):
    raw = open(cc(ROOT / "examples/01_callback_deadlock/motor.c"), "rb").read()
    rng = random.Random(3)
    kinds = set()
    for i in range(150):
        b = bytearray(raw)
        if i % 3 == 0:
            b = b[:rng.randrange(len(b))]
        for _ in range(rng.choice((1, 4, 40))):
            if b:
                b[rng.randrange(min(len(b), 4096 if i % 2 else len(b)))] = rng.randrange(256)
        p = tmp_path / f"m{i}"
        p.write_bytes(b)
        try:
            kinds.add(run(Scenario([Program(str(p))], max_steps=300), Fixed({}), 1).kind)
        except LoadError:
            kinds.add("refused")
    assert "refused" in kinds and "ok" in kinds
