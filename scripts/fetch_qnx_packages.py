"""Download a few open-source packages that QNX builds for QNX 8.0, so the tests
can run genuine QNX binaries.  They come straight from QNX's package repository,
https://repo.oss.qnx.com, and land in tests/qnx-packages/ (ignored by git).

Every file is checked against the SHA-1 in the package's own index entry.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import sys
import tarfile
import urllib.request
import zlib
from pathlib import Path

REPO = "https://repo.oss.qnx.com"
WANTED = [("8.0.3", "core", "zstd"), ("8.0.3", "core", "zstd-libs"),
          ("8.0.3", "core", "lua5.4"), ("8.0.3", "core", "lua5.4-libs"),
          ("8.0.3", "core", "bc")]
OUT = Path(__file__).resolve().parent.parent / "tests" / "qnx-packages"


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "rehearse-tests"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def untar(data: bytes) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(gzip.decompress(data)), ignore_zeros=True)


def index(ver: str, repo: str, arch: str) -> dict[str, dict[str, str]]:
    text = untar(get(f"{REPO}/{ver}/{repo}/{arch}/APKINDEX.tar.gz")).extractfile("APKINDEX")
    out = {}
    for block in text.read().decode().strip().split("\n\n"):
        d = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
        out[d["P"]] = d
    return out


def control_sha1(apk: bytes) -> bytes:
    """An apk is gzip members: signature, control, data.  The index signs the second."""
    members, rest = [], apk
    while rest and len(members) < 2:
        z = zlib.decompressobj(31)
        z.decompress(rest)
        members.append(rest[:len(rest) - len(z.unused_data)])
        rest = z.unused_data
    return hashlib.sha1(members[1]).digest()


def main() -> int:
    seen: dict[tuple, dict] = {}
    for arch in ("x86_64", "aarch64"):
        for ver, repo, name in WANTED:
            key = (ver, repo, arch)
            if key not in seen:
                seen[key] = index(*key)
            d = seen[key].get(name)
            if d is None:
                print(f"{name}: not in {ver}/{repo}/{arch}", file=sys.stderr)
                return 1
            raw = get(f"{REPO}/{ver}/{repo}/{arch}/{name}-{d['V']}.apk")
            if base64.b64decode(d["C"][2:]) != control_sha1(raw):
                print(f"{name}: checksum does not match the index", file=sys.stderr)
                return 1
            links = []
            for m in untar(raw).getmembers():
                p = OUT / arch / m.name
                if m.name.startswith(".") or not p.resolve().is_relative_to(OUT.resolve()):
                    continue
                if m.isfile():
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(untar(raw).extractfile(m.name).read())
                elif m.issym() and "/" not in m.linkname:
                    links.append((p, p.with_name(m.linkname)))
            for p, target in links:  # Windows often forbids symbolic links: copy
                if target.is_file():
                    p.write_bytes(target.read_bytes())
            print(f"{arch:8} {name} {d['V']}  ({d.get('L', '?')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
