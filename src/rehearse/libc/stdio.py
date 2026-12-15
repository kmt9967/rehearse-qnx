"""Files, descriptors and formatted I/O.

Programs see an in-memory file system.  With ``--root DIR`` files below DIR can
be read; nothing a program writes ever reaches the host's disk.
"""
from __future__ import annotations

import math
import os
import struct
from dataclasses import dataclass, field

from .. import kernel as K
from ..abi import VaList
from ..machine import MASK, api
from .std import ERRORS, parse_float, _parse_int, _span

EOF = -1
O_WRONLY, O_RDWR, O_APPEND, O_CREAT, O_EXCL, O_TRUNC = 1, 2, 0o10, 0o400, 0o2000, 0o1000


@dataclass
class File:
    name: str
    data: bytearray = field(default_factory=bytearray)
    pos: int = 0
    read: bool = True
    write: bool = False
    append: bool = False
    std: int = -1  # 0 stdin, 1 stdout, 2 stderr
    eof: bool = False
    err: bool = False


# ------------------------------------------------------------ file system
def _files(g) -> dict[int, File]:
    fds = g.libc.get("fds")
    if fds is None:
        fds = g.libc["fds"] = {0: File("<stdin>", bytearray(g.m.stdin), std=0),
                               1: File("<stdout>", read=False, write=True, std=1),
                               2: File("<stderr>", read=False, write=True, std=2)}
    return fds


def _lookup(m, path: str):
    """Contents of ``path``, or None.  Host access is confined to ``root``."""
    fs = m.__dict__.setdefault("fs", {})
    if path in fs:
        return fs[path]
    if path == "/dev/null":
        return bytearray()
    if m.root:
        base = os.path.realpath(m.root)
        host = os.path.realpath(os.path.join(base, path.lstrip("/")))
        if os.path.commonpath([base, host]) == base and os.path.isfile(host):
            with open(host, "rb") as fh:
                return bytearray(fh.read())
    return None


def _open(g, path: str, read: bool, write: bool, create=False, trunc=False, append=False):
    fs = g.m.__dict__.setdefault("fs", {})
    data = _lookup(g.m, path)
    if data is None and not create:
        return K.Err(K.ENOENT)
    if data is None or trunc:
        data = bytearray()
    if write and path != "/dev/null":
        fs[path] = data
    f = File(path, data, len(data) if append else 0, read, write, append)
    fds = _files(g)
    fd = next(i for i in range(3, 4096) if i not in fds and i not in g.proc.connections)
    fds[fd] = f
    return fd


def _write(c, f: File, b: bytes) -> int:
    if f.std > 0:
        c.g.stdout += b
        if c.m.echo:
            c.m.echo(c.t.proc.name, b)
        text = b.decode(errors="replace")
        if text.strip():
            c.k.log(c.t, "print", text.rstrip("\n"), stream=f.std)
        return len(b)
    if not f.write:
        f.err = True
        return EOF
    if f.append:
        f.pos = len(f.data)
    f.data[f.pos:f.pos + len(b)] = b
    f.pos += len(b)
    return len(b)


def _read(f: File, n: int) -> bytes:
    b = bytes(f.data[f.pos:f.pos + n])
    f.pos += len(b)
    if len(b) < n:
        f.eof = True
    return b


# ----------------------------------------------------------- printf engine
def _flt(conv: str, prec: int, x: float, alt: bool) -> str:
    if math.isinf(x) or math.isnan(x):
        s = "inf" if math.isinf(x) else "nan"
        s = ("-" if x < 0 else "") + s
        return s.upper() if conv.isupper() else s
    if conv in "aA":
        s = x.hex()
        m, _, e = s.partition("p")
        if "." in m:
            m = m.rstrip("0").rstrip(".")
        s = f"{m}p{e}"
        return s.upper() if conv == "A" else s
    return f"%{'#' if alt else ''}.{6 if prec < 0 else prec}{conv}" % x


def vformat(g, fmt: bytes, args: VaList) -> bytes:
    out, i = bytearray(), 0
    while True:
        j = fmt.find(b"%", i)
        if j < 0:
            return bytes(out + fmt[i:])
        out += fmt[i:j]
        i = j + 1
        flags = ""
        while i < len(fmt) and chr(fmt[i]) in "-+ #0'":
            flags += chr(fmt[i])
            i += 1

        def number():
            nonlocal i
            if fmt[i:i + 1] == b"*":
                i += 1
                v = args.int() & 0xFFFFFFFF
                return v - ((v >> 31) << 32)
            s = i
            while fmt[i:i + 1].isdigit():
                i += 1
            return int(fmt[s:i] or b"0")

        width = number()
        if width < 0:
            flags, width = flags + "-", -width
        prec = -1
        if fmt[i:i + 1] == b".":
            i += 1
            prec = number()
        size = ""
        while i < len(fmt) and chr(fmt[i]) in "hljztLq":
            size += chr(fmt[i])
            i += 1
        if i >= len(fmt):
            return bytes(out)
        conv = chr(fmt[i])
        i += 1
        if conv == "%":
            out += b"%"
            continue
        sign = body = ""
        if conv in "diuxXocp":
            v = args.int()
            bits = {"": 32, "h": 16, "hh": 8}.get(size, 64)
            if conv == "c":
                raw = bytes([v & 255])
                out += raw.ljust(width) if "-" in flags else raw.rjust(width)
                continue
            if conv == "p":
                v, bits, conv = v, 64, "x"
            v &= (1 << bits) - 1
            if conv in "di":
                v -= (v >> (bits - 1)) << bits
                sign = "-" if v < 0 else "+" if "+" in flags else " " if " " in flags else ""
                v = abs(v)
            body = {"x": f"{v:x}", "X": f"{v:X}", "o": f"{v:o}"}.get(conv, str(v))
            if prec == 0 and v == 0:
                body = ""
            body = body.rjust(prec, "0") if prec > 0 else body
            if "#" in flags and v:
                if conv in "xX":
                    sign = "0" + conv
                elif conv == "o" and body[0] != "0":
                    body = "0" + body
            zero = prec < 0
        elif conv in "fFeEgGaA":
            x = args.long_double() if "L" in size else args.float()
            body = _flt(conv, prec, x, "#" in flags)
            if body[0] == "-":
                sign, body = "-", body[1:]
            else:
                sign = "+" if "+" in flags else " " if " " in flags else ""
            zero = math.isfinite(x)
        elif conv == "s":
            p = args.int()
            b = b"(null)" if p == 0 else _bounded(g, p, prec) if prec >= 0 else g.cstr(p)
            out += b.ljust(width) if "-" in flags else b.rjust(width)
            continue
        elif conv == "n":
            g.w32(args.int(), len(out))
            continue
        else:
            out += b"%" + conv.encode()
            continue
        pad = width - len(sign) - len(body)
        if "-" in flags:
            s = sign + body + " " * pad
        elif "0" in flags and zero:
            s = sign + "0" * pad + body
        else:
            s = " " * pad + sign + body
        out += s.encode()


def _bounded(g, p: int, n: int) -> bytes:
    """At most ``n`` bytes of a string that may lack a terminator."""
    out = bytearray()
    while len(out) < n:
        b = g.read(p + len(out), min(n - len(out), 0x1000 - ((p + len(out)) & 0xFFF)))
        if 0 in b:
            return bytes(out + b[:b.index(0)])
        out += b
    return bytes(out)


def _put_n(g, buf: int, n: int, b: bytes) -> int:
    if n:
        g.write(buf, b[:n - 1] + b"\0")
    return len(b)


# ----------------------------------------------------------------- FILE *
def _stdfile(i: int):
    def make(g):
        a = g.data(256)
        g.libc.setdefault("FILE", {})[a] = i
        return a
    return make


from .std import DATA_OBJECTS  # noqa: E402

DATA_OBJECTS.update(_Stdin=_stdfile(0), _Stdout=_stdfile(1), _Stderr=_stdfile(2))


def _f(c, fp: int) -> File:
    from ..machine import GuestFault
    fd = c.g.libc.get("FILE", {}).get(fp)
    f = _files(c.g).get(fd) if fd is not None else None
    if f is None:
        raise GuestFault(f"stdio call on an invalid FILE * ({fp:#x})")
    return f


def _new_fp(g, fd: int) -> int:
    a = g.malloc(256)
    g.libc.setdefault("FILE", {})[a] = fd
    return a


@api("printf", "p", variadic=True)
def printf(c, fmt):
    return _write(c, _files(c.g)[1], vformat(c.g, c.g.cstr(fmt), c.varargs()))


@api("fprintf", "pp", variadic=True)
def fprintf(c, fp, fmt):
    return _write(c, _f(c, fp), vformat(c.g, c.g.cstr(fmt), c.varargs()))


@api("dprintf", "ip", variadic=True)
def dprintf(c, fd, fmt):
    return _write(c, _files(c.g)[fd], vformat(c.g, c.g.cstr(fmt), c.varargs()))


@api("snprintf", "ppp", variadic=True)
def snprintf(c, buf, n, fmt):
    return _put_n(c.g, buf, n, vformat(c.g, c.g.cstr(fmt), c.varargs()))


@api("sprintf", "pp", variadic=True)
def sprintf(c, buf, fmt):
    return _put_n(c.g, buf, 1 << 30, vformat(c.g, c.g.cstr(fmt), c.varargs()))


@api("vprintf", "pp")
def vprintf(c, fmt, ap):
    return _write(c, _files(c.g)[1], vformat(c.g, c.g.cstr(fmt), c.g.abi.va_list(c.g, ap)))


@api("vfprintf", "ppp")
def vfprintf(c, fp, fmt, ap):
    return _write(c, _f(c, fp), vformat(c.g, c.g.cstr(fmt), c.g.abi.va_list(c.g, ap)))


@api("vsnprintf", "pppp")
def vsnprintf(c, buf, n, fmt, ap):
    return _put_n(c.g, buf, n, vformat(c.g, c.g.cstr(fmt), c.g.abi.va_list(c.g, ap)))


@api("vsprintf", "ppp")
def vsprintf(c, buf, fmt, ap):
    return vsnprintf(c, buf, 1 << 30, fmt, ap)


@api("slogf", "iip", variadic=True)
def slogf(c, code, sev, fmt):
    text = vformat(c.g, c.g.cstr(fmt), c.varargs())
    c.k.log(c.t, "print", text.decode(errors="replace"), stream=3)
    return len(text)


@api("puts", "p")
def puts(c, s):
    return _write(c, _files(c.g)[1], c.g.cstr(s) + b"\n")


@api("fputs", "pp")
def fputs(c, s, fp):
    return _write(c, _f(c, fp), c.g.cstr(s))


@api("putchar", "i")
def putchar(c, ch):
    _write(c, _files(c.g)[1], bytes([ch & 255]))
    return ch & 255


@api("fputc putc putc_unlocked", "ip")
def fputc(c, ch, fp):
    return ch & 255 if _write(c, _f(c, fp), bytes([ch & 255])) != EOF else EOF


@api("perror", "p", "v")
def perror(c, s):
    e = ERRORS.get(c.g.i32(c.g.errno_ptr(c.t)), "Unknown error")
    pre = c.g.cstr(s) + b": " if s else b""
    _write(c, _files(c.g)[2], pre + e.encode() + b"\n")
    return 0


@api("fwrite", "pppp", "p")
def fwrite(c, p, size, n, fp):
    r = _write(c, _f(c, fp), c.g.read(p, size * n))
    return n if r >= 0 else 0


@api("fread", "pppp", "p")
def fread(c, p, size, n, fp):
    b = _read(_f(c, fp), size * n)
    c.g.write(p, b)
    return len(b) // size if size else 0


@api("fgetc getc getc_unlocked", "p")
def fgetc(c, fp):
    b = _read(_f(c, fp), 1)
    return b[0] if b else EOF


@api("getchar", "")
def getchar(c):
    b = _read(_files(c.g)[0], 1)
    return b[0] if b else EOF


@api("ungetc", "ip")
def ungetc(c, ch, fp):
    f = _f(c, fp)
    if ch == EOF:
        return EOF
    if f.pos and f.data[f.pos - 1] == ch & 255:
        f.pos -= 1
    else:
        f.data[f.pos:f.pos] = bytes([ch & 255])
    f.eof = False
    return ch & 255


def _line(f: File, limit: int) -> bytes:
    e = f.data.find(b"\n", f.pos)
    end = len(f.data) if e < 0 else e + 1
    b = bytes(f.data[f.pos:min(end, f.pos + limit)])
    f.pos += len(b)
    if e < 0 and f.pos >= len(f.data):
        f.eof = True
    return b


@api("fgets", "pip", "p")
def fgets(c, buf, n, fp):
    b = _line(_f(c, fp), max(n - 1, 0))
    if not b:
        return 0
    c.g.write(buf, b + b"\0")
    return buf


@api("fopen", "pp", "p", style="null")
def fopen(c, path, mode):
    m = c.g.cstr(mode).decode()
    w = m[0] != "r"
    fd = _open(c.g, c.g.cstr(path).decode(errors="replace"), not w or "+" in m, w or "+" in m,
               w, m[0] == "w", m[0] == "a")
    return fd if isinstance(fd, K.Err) else _new_fp(c.g, fd)


@api("fdopen", "ip", "p")
def fdopen(c, fd, mode):
    return _new_fp(c.g, fd)


@api("freopen", "ppp", "p", style="null")
def freopen(c, path, mode, fp):
    if not path:
        return fp
    m = c.g.cstr(mode).decode()
    fd = _open(c.g, c.g.cstr(path).decode(), m[0] == "r", m[0] != "r", m[0] != "r", m[0] == "w")
    if isinstance(fd, K.Err):
        return fd
    c.g.libc["FILE"][fp] = fd
    return fp


@api("tmpfile", "", "p")
def tmpfile(c):
    fds = _files(c.g)
    fd = max(fds) + 1
    fds[fd] = File("<tmp>", write=True)
    return _new_fp(c.g, fd)


@api("fclose", "p")
def fclose(c, fp):
    _f(c, fp)
    fd = c.g.libc["FILE"].pop(fp)
    if fd > 2:
        _files(c.g).pop(fd, None)
        c.g.mfree(fp)
    return 0


@api("fflush setbuf flockfile funlockfile", "p")
def fflush(c, fp):
    return 0


@api("setvbuf", "ppip")
def setvbuf(c, fp, buf, mode, n):
    return 0


@api("feof", "p")
def feof(c, fp):
    return int(_f(c, fp).eof)


@api("ferror", "p")
def ferror(c, fp):
    return int(_f(c, fp).err)


@api("clearerr", "p", "v")
def clearerr(c, fp):
    f = _f(c, fp)
    f.eof = f.err = False
    return 0


@api("fileno", "p")
def fileno(c, fp):
    _f(c, fp)
    return c.g.libc["FILE"][fp]


def _seek(f: File, off: int, whence: int) -> int:
    pos = off + (0 if whence == 0 else f.pos if whence == 1 else len(f.data))
    if pos < 0:
        return EOF
    f.pos, f.eof = pos, False
    return pos


@api("fseek fseeko", "pli")
def fseek(c, fp, off, whence):
    return 0 if _seek(_f(c, fp), off, whence) >= 0 else EOF


@api("ftell ftello", "p", "l")
def ftell(c, fp):
    return _f(c, fp).pos


@api("rewind", "p", "v")
def rewind(c, fp):
    _seek(_f(c, fp), 0, 0)
    return 0


# ------------------------------------------------------------ descriptors
@api("open", "pi", style="errno", variadic=True)
def open_(c, path, flags):
    acc = flags & 3
    return _open(c.g, c.g.cstr(path).decode(errors="replace"), acc != O_WRONLY, acc != 0,
                 bool(flags & O_CREAT), bool(flags & O_TRUNC), bool(flags & O_APPEND))


@api("read", "ipp", "l", style="errno")
def read(c, fd, buf, n):
    f = _files(c.g).get(fd)
    if f is None or not f.read:
        return K.Err(K.EBADF)
    b = _read(f, n)
    c.g.write(buf, b)
    return len(b)


@api("write", "ipp", "l", style="errno")
def write(c, fd, buf, n):
    f = _files(c.g).get(fd)
    if f is None or not f.write:
        return K.Err(K.EBADF)
    return _write(c, f, c.g.read(buf, n))


@api("close", "i", style="errno")
def close(c, fd):
    if _files(c.g).pop(fd, None) is not None:
        return 0
    if fd in c.t.proc.connections:
        return c.k.connect_detach(c.t, fd)
    return K.Err(K.EBADF)


@api("lseek", "ili", "l", style="errno")
def lseek(c, fd, off, whence):
    f = _files(c.g).get(fd)
    return _seek(f, off, whence) if f else K.Err(K.EBADF)


@api("ftruncate", "il", style="errno")
def ftruncate(c, fd, n):
    f = _files(c.g).get(fd)
    if f is None:
        return K.Err(K.EBADF)
    del f.data[n:]
    f.data += bytes(n - len(f.data))
    return 0


@api("isatty", "i")
def isatty(c, fd):
    return 0


def _stat(g, out: int, size: int, ino: int) -> int:
    # struct stat of the published 8.0 bindings
    g.write(out, struct.pack("<qqIIII3I4xIIiiIQ6q", ino, size, 1, 0, 0, 0, 0, 0, 0,
                             0o100644, 1, 512, 8, 4096, (size + 511) // 512, *[0] * 6)[:136])
    return 0


@api("stat lstat", "pp", style="errno")
def stat(c, path, out):
    data = _lookup(c.m, c.g.cstr(path).decode(errors="replace"))
    if data is None:
        return K.Err(K.ENOENT)
    return _stat(c.g, out, len(data), path & 0xFFFF)


@api("fstat", "ip", style="errno")
def fstat(c, fd, out):
    f = _files(c.g).get(fd)
    return _stat(c.g, out, len(f.data), fd + 1) if f else K.Err(K.EBADF)


@api("access", "pi", style="errno")
def access(c, path, mode):
    data = _lookup(c.m, c.g.cstr(path).decode(errors="replace"))
    return 0 if data is not None else K.Err(K.ENOENT)


@api("unlink remove", "p", style="errno")
def unlink(c, path):
    fs = c.m.__dict__.setdefault("fs", {})
    return 0 if fs.pop(c.g.cstr(path).decode(), None) is not None else K.Err(K.ENOENT)


@api("rename", "pp", style="errno")
def rename(c, a, b):
    fs = c.m.__dict__.setdefault("fs", {})
    src = fs.pop(c.g.cstr(a).decode(), None)
    if src is None:
        return K.Err(K.ENOENT)
    fs[c.g.cstr(b).decode()] = src
    return 0


@api("getcwd", "pp", "p")
def getcwd(c, buf, n):
    c.g.write(buf, b"/\0")
    return buf


@api("dlopen dlsym popen", "pp", "p")
def dlopen(c, a, b):
    return 0


@api("dlerror", "", "p")
def dlerror(c):
    return c.g.static_str(b"dynamic loading is not modelled")


@api("system", "p")
def system(c, cmd):
    return 0 if cmd == 0 else -1


# ------------------------------------------------- readline (line input only)
@api("readline", "p", "p")
def readline(c, prompt):
    b = _line(_files(c.g)[0], 1 << 20)
    if not b:
        return 0
    b = b.rstrip(b"\n") + b"\0"
    a = c.g.malloc(len(b))
    c.g.write(a, b)
    return a


@api("add_history stifle_history unstifle_history using_history rl_bind_key read_history "
     "write_history", "p")
def history(c, _):
    return 0


# ------------------------------------------------------------------ scanf
def _scan(g, b: bytes, fmt: bytes, args: VaList) -> int:
    i = n = 0
    f = 0
    while f < len(fmt):
        ch = fmt[f:f + 1]
        if ch.isspace():
            i += _span(b[i:], b" \t\r\n\v\f", True)
            f += 1
            continue
        if ch != b"%":
            if b[i:i + 1] != ch:
                return n
            i, f = i + 1, f + 1
            continue
        f += 1
        skip = fmt[f:f + 1] == b"*"
        f += skip
        w = f
        while fmt[f:f + 1].isdigit():
            f += 1
        width = int(fmt[w:f] or b"0") or 1 << 30
        size = b""
        while fmt[f:f + 1] in (b"h", b"l", b"z", b"j", b"t", b"L"):
            size += fmt[f:f + 1]
            f += 1
        conv = chr(fmt[f])
        f += 1
        if conv not in "c%n[":
            i += _span(b[i:], b" \t\r\n\v\f", True)
        if conv == "n":
            g.w32(args.int(), i)
            continue
        if i >= len(b):
            return n if n else EOF
        rest = b[i:i + width]
        if conv in "dixXuop":
            base = {"d": 10, "u": 10, "i": 0, "o": 8}.get(conv, 16)
            v, used, ok = _parse_int(rest, base)
            if not ok:
                return n
            if not skip:
                nb = {b"": 4, b"h": 2, b"hh": 1}.get(size, 8) if conv != "p" else 8
                g.write(args.int(), (v & MASK).to_bytes(8, "little")[:nb])
        elif conv in "fFeEgGaA":
            x, used = parse_float(rest)
            if not used:
                return n
            if not skip:
                g.write(args.int(), struct.pack("<d" if size else "<f", x))
        elif conv in "sc":
            used = _span(rest, b" \t\r\n\v\f", False) if conv == "s" else min(
                len(rest), 1 if width == 1 << 30 else width)
            if not skip:
                g.write(args.int(), rest[:used] + (b"\0" if conv == "s" else b""))
        else:
            return n
        i += used
        n += not skip
    return n


@api("sscanf", "pp", variadic=True)
def sscanf(c, s, fmt):
    return _scan(c.g, c.g.cstr(s), c.g.cstr(fmt), c.varargs())


@api("vsscanf", "ppp")
def vsscanf(c, s, fmt, ap):
    return _scan(c.g, c.g.cstr(s), c.g.cstr(fmt), c.g.abi.va_list(c.g, ap))
