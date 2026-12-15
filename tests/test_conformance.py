import pytest

from rehearse.explore import Fixed, Program, Scenario, run

from conftest import ROOT


@pytest.mark.parametrize("ncpu", [1, 2, 4])
@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_documented_behaviour(cc, arch, ncpu):
    exe = cc(ROOT / "conformance" / "conformance.c", arch)
    out = run(Scenario([Program(exe)]), Fixed({}), ncpu)
    assert out.output["conformance"].decode() == "65 of 65 checks passed\n"
    assert out.exit_codes == {"conformance": 0}
