"""The kernel model against an independent one, on random programs."""
import random

import pytest

import differential
import oracle

FIXED = [  # idioms with a known answer, as a check on the oracle itself
    (("L0L1U1U0", "L1L0U0U1"), {frozenset(), frozenset({(0, "L1"), (1, "L0")})}),
    (("S0", "R0A"), {frozenset()}),
    (("S0R1A", "S1R0A"), {frozenset({(0, "S0"), (1, "S1")})}),
    (("L0W10U0", "L0G1U0"), {frozenset(), frozenset({(0, "W1")})}),
    (("D0", "P0"), {frozenset()}),
    (("!0", "R0A"), {frozenset()}),
]


@pytest.mark.parametrize("prog,ends", FIXED)
def test_oracle_knows_textbook_cases(prog, ends):
    assert oracle.terminals(prog) == ends


@pytest.fixture(scope="module", params=["x86_64", "aarch64"])
def ops(request, cc):
    from conftest import ROOT
    return cc(ROOT / "tests" / "guest" / "ops.c", request.param)


@pytest.mark.parametrize("prog,_", FIXED)
def test_textbook_cases_agree(ops, prog, _):
    assert differential.compare(ops, prog) [0] == ""


def test_stolen_wakeup_order_is_explored(ops):
    """The signalled thread may lose the race for the mutex to a third thread."""
    prog = ("L0W10D0U0", "L0G1U0", "L0P0D1U0")
    assert differential.compare(ops, prog)[0] == ""


@pytest.mark.parametrize("seed", range(4))
def test_random_programs_agree(ops, seed):
    rng = random.Random(1000 + seed)
    for _ in range(8):
        prog = oracle.generate(rng, 7)
        diff, _runs, _done = differential.compare(ops, prog, 600)
        assert diff == "", prog
