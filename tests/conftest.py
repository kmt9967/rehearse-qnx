import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from rehearse.build import compile_c  # noqa: E402
from rehearse.explore import Program, Scenario  # noqa: E402

EXAMPLES = {
    "01_callback_deadlock": ["motor"],
    "02_two_processes": ["map", "navigation", "display"],
    "03_priority_inversion": ["brake"],
    "04_lost_wakeup": ["queue"],
    "05_unblock_pulse": ["valve"],
    "06_unregistered_event": ["battery", "dashboard"],
    "07_lock_over_send": ["cache"],
}


@pytest.fixture(scope="session")
def cc(tmp_path_factory):
    """Compile a C file or C text once per session; returns the path of the program."""
    out, done = tmp_path_factory.mktemp("bin"), {}

    def build(src, arch="x86_64", *flags) -> str:
        key = (str(src), arch, flags)
        if key not in done:
            name = Path(src).stem if isinstance(src, Path) else "prog"
            d = out / str(len(done))
            d.mkdir()
            if not isinstance(src, Path):
                (d / "prog.c").write_text(src)
                src = d / "prog.c"
            compile_c([str(src)], str(d / name), arch, list(flags))
            done[key] = str(d / name)
        return done[key]
    return build


@pytest.fixture(scope="session")
def example(cc):
    def make(name, arch="x86_64", *flags) -> Scenario:
        return Scenario([Program(cc(ROOT / "examples" / name / f"{p}.c", arch, *flags), name=p)
                         for p in EXAMPLES[name]])
    return make
