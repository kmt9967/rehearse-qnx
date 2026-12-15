"""``rehearse cc``: compile C for QNX 8.0.

With the QNX SDP installed this is simply ``qcc``.  Without it, the bundled
Clang (from the ``ziglang`` wheel) plus the clean-room headers in ``sdk/``
produce an executable with the same ABI, startup contract and imports.  Such a
*rehearsal build* runs under Rehearse; to run on a target, build with ``qcc``.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence

SDK = Path(__file__).with_name("sdk")
QCC_VARIANT = {"x86_64": "gcc_ntox86_64", "aarch64": "gcc_ntoaarch64le"}
CXX = {".cc", ".cpp", ".cxx", ".C"}


class BuildError(Exception):
    pass


def find_qcc() -> str | None:
    return shutil.which("qcc") if os.environ.get("QNX_TARGET") else None


def _zig() -> list[str]:
    try:
        import ziglang  # noqa: F401
    except ImportError as e:
        raise BuildError("no compiler: install the QNX SDP (qcc), or run "
                         "'pip install rehearse-qnx[cc]' for the bundled one") from e
    return [sys.executable, "-m", "ziglang"]


def _run(cmd: list[str], what: str) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if r.returncode:
        raise BuildError(f"{what} failed:\n{(r.stderr or r.stdout).strip()}")
    return r.stderr


def _cache() -> Path:
    base = os.environ.get("REHEARSE_CACHE") or os.path.join(tempfile.gettempdir(), "rehearse-cc")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _stub_libc(arch: str) -> Path:
    """A libc.so.6 that only has names in it, for the linker to resolve."""
    from . import libc  # noqa: F401
    from .libc import DATA_OBJECTS
    from .machine import REGISTRY
    funcs = sorted(n for n in REGISTRY if n not in DATA_OBJECTS)
    data = sorted([*DATA_OBJECTS, "optarg", "optind"])
    text = "".join(f".globl {n}\n.type {n}, %function\n{n}:\n" for n in funcs)
    text = ".text\n" + text + "ret\n.data\n" + "".join(
        f".globl {n}\n.type {n}, %object\n.size {n}, 256\n{n}: .zero 256\n" for n in data)
    tag = hashlib.sha256((arch + text).encode()).hexdigest()[:12]
    out = _cache() / f"{arch}-{tag}" / "libc.so.6"
    if not out.exists():
        out.parent.mkdir(exist_ok=True)
        src = out.with_name("stub.s")
        src.write_text(text.replace("%", "@") if arch == "x86_64" else text)
        tmp = out.with_suffix(f".{os.getpid()}")
        _run([*_zig(), "cc", "-target", f"{arch}-linux-none", "-shared", "-nostdlib",
              "-Wl,-soname,libc.so.6", str(src), "-o", str(tmp)], "building the libc stub")
        os.replace(tmp, out)
    return out


def compile_c(sources: Sequence[str], out: str, arch: str = "x86_64",
              flags: Sequence[str] = (), force_bundled: bool = False) -> str:
    """Compile and link; returns which toolchain was used."""
    for s in sources:
        if not os.path.isfile(s):
            raise BuildError(f"no such source file: {s}")
    Path(out).resolve().parent.mkdir(parents=True, exist_ok=True)
    qcc = None if force_bundled else find_qcc()
    if qcc:
        _run([qcc, f"-V{QCC_VARIANT[arch]}", "-g", "-O1", *flags, *sources, "-o", out], "qcc")
        return "qcc"
    if any(Path(s).suffix in CXX for s in sources):
        raise BuildError("C++ needs the QNX SDP: the bundled headers cover C only")
    err = _run([
        *_zig(), "cc", "-target", f"{arch}-linux-none", "-nostdlibinc",
        "-isystem", str(SDK / "include"), "-U__linux__", "-U__linux", "-Ulinux", "-U__gnu_linux__",
        "-D__QNX__=800", "-D__QNXNTO__=1", "-D_QNX_SOURCE=1",
        "-g", "-O1", "-fno-omit-frame-pointer", "-fno-sanitize=all", "-fno-stack-protector",
        "-fno-builtin", "-fPIE", "-Wall",
        "-UNDEBUG",  # zig defines NDEBUG when optimising, which would drop every assert()
        *flags,
        str(SDK / "crt0.S"), *sources, str(_stub_libc(arch)),
        "-nostdlib", "-pie", "-Wl,-dynamic-linker,/usr/lib/ldqnx-64.so.2",
        "-o", out], "compilation")
    if err.strip():
        print(err.strip(), file=sys.stderr)
    return "bundled"
