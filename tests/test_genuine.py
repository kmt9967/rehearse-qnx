"""Binaries built by QNX, unmodified, from QNX's own package repository.

Fetch them with ``python scripts/fetch_qnx_packages.py``; skipped otherwise.
"""
import random

import pytest

from rehearse.explore import Fixed, Pct, Program, Random, Scenario, run

from conftest import ROOT

PKG = ROOT / "tests" / "qnx-packages"
pytestmark = pytest.mark.skipif(not PKG.is_dir(), reason="QNX packages not downloaded")
ARCHS = ["x86_64", "aarch64"]


def tool(arch, name, args, stdin=b""):
    return Scenario([Program(str(PKG / arch / "usr/bin" / name), args)], stdin=stdin,
                    max_steps=400_000)


def output(sc, strategy=None, ncpu=1):
    o = run(sc, strategy or Fixed({}), ncpu)
    assert o.kind == "ok", o.detail
    assert not o.errors
    return next(iter(o.output.values()))


@pytest.mark.parametrize("arch", ARCHS)
def test_bc_computes_pi_and_big_powers(arch):
    got = output(tool(arch, "bc", ["-l"], b"scale=30\n4*a(1)\n2^200\nquit\n")).split()
    assert got[0].startswith(b"3.1415926535897932384626433832")
    assert int(got[1]) == 2 ** 200


@pytest.mark.parametrize("arch", ARCHS)
def test_lua(arch):
    code = ("local t={} for i=1,200 do t[i]=(i*7919)%1009 end table.sort(t) "
            "print(_VERSION, table.concat(t,',',1,3), string.format('%5.2f', math.pi), "
            "(pcall(error,'x')))")
    want = sorted((i * 7919) % 1009 for i in range(1, 201))[:3]
    assert output(tool(arch, "lua5.4", ["-e", code])).decode() == (
        f"Lua 5.4\t{','.join(map(str, want))}\t 3.14\tfalse\n")


@pytest.mark.parametrize("arch", ARCHS)
def test_threaded_zstd_is_correct_under_every_schedule_tried(arch):
    """zstd -T2 runs four worker threads.  Whatever the schedule, the result must
    decompress to the input (checked by a separate implementation)."""
    zstandard = pytest.importorskip("zstandard")
    rng = random.Random(5)
    data = b"QNX message passing copies from client to server. " * 1200 + rng.randbytes(3000)
    sc = tool(arch, "zstd", ["-T2", "-3", "-c", "-q"], data)
    results, schedules = set(), set()
    for i in range(40):
        o = run(sc, [Random(i, 0.7), Pct(i, 4, 170)][i % 2], 1 + i % 3)
        assert o.kind == "ok" and not o.errors
        assert len(o.threads) == 5
        schedules.add((o.ncpu, tuple(sorted(o.schedule.items()))))
        results.add(o.output["zstd"])
    assert len(schedules) == 40 and len(results) == 1
    assert zstandard.ZstdDecompressor().decompressobj().decompress(results.pop()) == data
