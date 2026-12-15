"""Startup, memory, strings, maths, processes: the parts of libc that no other
thread can observe, so none of them is a scheduling point unless marked."""
from __future__ import annotations

import datetime as _dt
import math
import struct

from .. import kernel as K
from ..machine import MASK, Call, GuestFault, api
from .timers import CLOCK_REALTIME, NS, clock

# ------------------------------------------------------------ data symbols
XD, UP, SP, PU, LO, DI, CN, BB, XS, XA = 1, 2, 4, 8, 16, 32, 64, 128, 256, 512


def _ctype_bits(ch: int) -> int:
    if not 0 <= ch < 128:
        return 0
    c, b = chr(ch), 0
    if c.isdigit():
        b |= DI
    if c in "0123456789abcdefABCDEF":
        b |= XD
    if "a" <= c <= "z":
        b |= LO
    if "A" <= c <= "Z":
        b |= UP
    if c == " ":
        b |= SP
    if c in "\t\n\v\f\r":
        b |= CN
    elif ch < 32 or ch == 127:
        b |= BB
    if 33 <= ch < 127 and not c.isalnum():
        b |= PU
    return b


def _table(fn):
    def make(g):
        t = g.data(2 * 257 + 2, 16)
        g.write(t, struct.pack("<257h", *(fn(i) for i in range(-1, 256))))
        p = g.data(8, 8)
        g.w64(p, t + 2)
        return p
    return make


def _guard(g):
    p = g.data(8, 8)
    g.w64(p, 0x00A5_5A3C_C35A_7E00)
    return p


DATA_OBJECTS = {
    "_Ctype": _table(_ctype_bits),
    "_Tolotab": _table(lambda c: c + 32 if 65 <= c <= 90 else c),
    "_Touptab": _table(lambda c: c - 32 if 97 <= c <= 122 else c),
    "__stack_chk_guard": _guard,
}


def _global(g, name: str, size: int = 8) -> int:
    if name not in g.objects:
        g.objects[name] = g.data(size, 8)
    return g.objects[name]


# ----------------------------------------------------------------- startup
def _call_array(g, base, arr, reverse=False):
    addr, size = arr
    fns = [g.u64(base + addr + i) for i in range(0, size, 8)] if addr else []
    for fn in reversed(fns) if reverse else fns:
        if fn not in (0, MASK):
            yield Call(fn)


@api("_init_libc", "ipppp", "v")
def init_libc(c, argc, argv, envp, auxv, exitproc):
    """Doc: the runtime linker initialises libraries before the program."""
    g = c.g
    for base, img in reversed(g.bases):
        yield from _call_array(g, base, img.init_array)
    return 0


@api("_init_array _fini_array _preinit_array __cxa_finalize", "p", "v")
def no_op(c, _):
    return 0  # constructors already ran in _init_libc; destructors run in exit


@api("atexit", "p")
def atexit(c, fn):
    c.g.libc.setdefault("atexit", []).append((fn, 0))
    return 0


@api("__cxa_atexit", "ppp")
def cxa_atexit(c, fn, arg, dso):
    c.g.libc.setdefault("atexit", []).append((fn, arg))
    return 0


@api("exit", "i", "v", True)
def exit_(c, code):
    todo = c.g.libc.setdefault("atexit", [])
    while todo:
        fn, arg = todo.pop()
        if fn:
            yield Call(fn, [arg])
    for base, img in c.g.bases:
        yield from _call_array(c.g, base, img.fini_array, True)
    c.k.process_exit(c.t.proc, code & 0xFF)


@api("_exit _Exit quick_exit", "i", "v", True)
def _exit(c, code):
    c.k.process_exit(c.t.proc, code & 0xFF)
    return 0


def _die(c, why: str, rule: str = "abort") -> int:
    w = c.g.where(c.frame.ret)
    c.k.finding(rule, "error", c.t, f"{c.t.label}: {why}", site=w["symbol"], where=w)
    c.k.process_exit(c.t.proc, 134)
    return 0


@api("abort", "", "v", True)
def abort(c):
    return _die(c, "called abort()")


@api("__assert", "ppip", "v", True)
def assert_(c, expr, file, line, func):
    e = c.g.cstr(expr).decode(errors="replace")
    f = c.g.cstr(file).decode(errors="replace") if file else "?"
    return _die(c, f"assertion failed: {e} ({f}:{line})", "assertion")


@api("__stack_chk_fail", "", "v", True)
def stack_chk_fail(c):
    return _die(c, "stack buffer overflow detected (stack protector)", "stack-smash")


@api("__get_errno_ptr", "", "p")
def errno_ptr(c):
    return c.g.errno_ptr(c.t)


# ------------------------------------------------------------------- heap
@api("malloc valloc", "p", "p")
def malloc(c, n):
    return c.g.malloc(n) or K.Err(K.ENOMEM) * 0


@api("calloc", "pp", "p")
def calloc(c, n, size):
    a = c.g.malloc(n * size)
    if a:
        c.g.write(a, bytes(n * size))
    return a


@api("realloc", "pp", "p")
def realloc(c, p, n):
    if p == 0:
        return c.g.malloc(n)
    if n == 0:
        c.g.mfree(p)
        return 0
    old = c.g.sizes.get(p)
    if old is None:
        raise GuestFault(f"realloc({p:#x}): not a live heap block")
    if n <= old[0] - 16 and n >= old[1] // 2:
        c.g.sizes[p] = (old[0], n)
        return p
    a = c.g.malloc(n)
    if a:
        c.g.write(a, c.g.read(p, min(n, old[1])))
        c.g.mfree(p)
    return a


@api("free", "p", "v")
def free(c, p):
    c.g.mfree(p)
    return 0


@api("posix_memalign", "ppp")
def posix_memalign(c, out, align, n):
    a = c.g.malloc(n + align)
    if align > 16:
        b = (a + align - 1) & ~(align - 1)
        c.g.sizes[b] = c.g.sizes.pop(a)
        a = b
    c.g.w64(out, a)
    return 0


@api("aligned_alloc memalign", "pp", "p")
def aligned_alloc(c, align, n):
    a = c.g.malloc(n + align)
    b = (a + align - 1) & ~(align - 1)
    if b != a:
        c.g.sizes[b] = c.g.sizes.pop(a)
    return b


@api("mmap", "ppiiil", "p")
def mmap(c, addr, n, prot, flags, fd, off):
    if fd not in (-1, 0x7FFFFFFF):
        c.m.unsupported = f"{c.t.proc.name}: mmap() of a file or shared memory object"
        return MASK
    a = c.g.map_anon(n)
    if a:
        c.g.write(a, bytes(n))
    return a or MASK


@api("munmap", "pp")
def munmap(c, addr, n):
    return 0


# ---------------------------------------------------------- memory, strings
@api("memcpy memmove", "ppp", "p")
def memcpy(c, d, s, n):
    c.g.write(d, c.g.read(s, n))
    return d


@api("memset", "pip", "p")
def memset(c, d, v, n):
    c.g.write(d, bytes([v & 255]) * n)
    return d


@api("bzero", "pp", "v")
def bzero(c, d, n):
    c.g.write(d, bytes(n))
    return 0


def _cmp(a, b) -> int:
    return (a > b) - (a < b)


@api("memcmp bcmp", "ppp")
def memcmp(c, a, b, n):
    return _cmp(c.g.read(a, n), c.g.read(b, n))


@api("memchr", "pip", "p")
def memchr(c, s, ch, n):
    left, a = n, s  # scan page by page: n may be larger than the mapping
    while left:
        k = min(left, 0x1000 - (a & 0xFFF))
        i = c.g.read(a, k).find(ch & 255)
        if i >= 0:
            return a + i
        a, left = a + k, left - k
    return 0


@api("strlen", "p", "p")
def strlen(c, s):
    return len(c.g.cstr(s))


@api("strnlen", "pp", "p")
def strnlen(c, s, n):
    p = memchr(c, s, 0, n)
    return p - s if p else n


@api("strcmp strcoll", "pp")
def strcmp(c, a, b):
    return _cmp(c.g.cstr(a), c.g.cstr(b))


@api("strncmp", "ppp")
def strncmp(c, a, b, n):
    return _cmp(c.g.cstr(a, n)[:n], c.g.cstr(b, n)[:n]) if n else 0


@api("strcasecmp stricmp", "pp")
def strcasecmp(c, a, b):
    return _cmp(c.g.cstr(a).lower(), c.g.cstr(b).lower())


@api("strncasecmp strnicmp", "ppp")
def strncasecmp(c, a, b, n):
    return _cmp(c.g.cstr(a)[:n].lower(), c.g.cstr(b)[:n].lower())


@api("strcpy", "pp", "p")
def strcpy(c, d, s):
    c.g.write(d, c.g.cstr(s) + b"\0")
    return d


@api("strncpy", "ppp", "p")
def strncpy(c, d, s, n):
    c.g.write(d, c.g.cstr(s)[:n].ljust(n, b"\0"))
    return d


@api("strlcpy", "ppp", "p")
def strlcpy(c, d, s, n):
    b = c.g.cstr(s)
    if n:
        c.g.write(d, b[:n - 1] + b"\0")
    return len(b)


@api("strcat", "pp", "p")
def strcat(c, d, s):
    c.g.write(d + len(c.g.cstr(d)), c.g.cstr(s) + b"\0")
    return d


@api("strncat", "ppp", "p")
def strncat(c, d, s, n):
    c.g.write(d + len(c.g.cstr(d)), c.g.cstr(s)[:n] + b"\0")
    return d


@api("strlcat", "ppp", "p")
def strlcat(c, d, s, n):
    a, b = c.g.cstr(d), c.g.cstr(s)
    if len(a) < n:
        c.g.write(d + len(a), b[:n - len(a) - 1] + b"\0")
    return min(n, len(a)) + len(b)


@api("strchr index", "pi", "p")
def strchr(c, s, ch):
    i = (c.g.cstr(s) + b"\0").find(ch & 255)
    return s + i if i >= 0 else 0


@api("strrchr rindex", "pi", "p")
def strrchr(c, s, ch):
    i = (c.g.cstr(s) + b"\0").rfind(ch & 255)
    return s + i if i >= 0 else 0


@api("strstr", "pp", "p")
def strstr(c, s, t):
    i = c.g.cstr(s).find(c.g.cstr(t))
    return s + i if i >= 0 else 0


def _span(b: bytes, accept: bytes, want: bool) -> int:
    n = 0
    while n < len(b) and (b[n] in accept) == want:
        n += 1
    return n


@api("strspn", "pp", "p")
def strspn(c, s, a):
    return _span(c.g.cstr(s), c.g.cstr(a), True)


@api("strcspn", "pp", "p")
def strcspn(c, s, r):
    return _span(c.g.cstr(s), c.g.cstr(r), False)


@api("strpbrk", "pp", "p")
def strpbrk(c, s, a):
    b = c.g.cstr(s)
    n = _span(b, c.g.cstr(a), False)
    return s + n if n < len(b) else 0


@api("strtok_r", "ppp", "p")
def strtok_r(c, s, delim, save):
    g, d = c.g, c.g.cstr(delim)
    s = s or g.u64(save)
    b = g.cstr(s) if s else b""
    start = _span(b, d, True)
    if start >= len(b):
        g.w64(save, 0)
        return 0
    n = _span(b[start:], d, False)
    end = s + start + n
    if start + n < len(b):
        g.write(end, b"\0")
        g.w64(save, end + 1)
    else:
        g.w64(save, 0)
    return s + start


@api("strtok", "pp", "p")
def strtok(c, s, delim):
    return strtok_r(c, s, delim, _global(c.g, "<strtok>"))


@api("strdup", "p", "p")
def strdup(c, s):
    b = c.g.cstr(s) + b"\0"
    a = c.g.malloc(len(b))
    c.g.write(a, b)
    return a


ERRORS = {
    0: "No error", 1: "Not owner", 2: "No such file or directory", 3: "No such process",
    4: "Interrupted function call", 5: "I/O error", 9: "Bad file descriptor",
    11: "Resource temporarily unavailable", 12: "Not enough memory", 13: "Permission denied",
    14: "Bad address", 16: "Resource busy", 17: "File exists", 22: "Invalid argument",
    45: "Resource deadlock avoided", 48: "Not supported", 89: "Function not implemented",
    240: "Message too long", 260: "Connection timed out",
}


@api("strerror", "i", "p")
def strerror(c, e):
    return c.g.static_str(ERRORS.get(e, f"Unknown error {e}").encode())


@api("strerror_r", "ipp")
def strerror_r(c, e, buf, n):
    c.g.write(buf, ERRORS.get(e, f"Unknown error {e}").encode()[:n - 1] + b"\0")
    return 0


# ------------------------------------------------------------------ ctype
def _is(mask: int):
    return lambda c, ch: _ctype_bits(ch) & mask


for _n, _m in (("isalnum", DI | LO | UP), ("isalpha", LO | UP), ("iscntrl", BB | CN),
               ("isdigit", DI), ("isgraph", DI | LO | PU | UP), ("islower", LO),
               ("isprint", DI | LO | PU | SP | UP), ("ispunct", PU), ("isspace", CN | SP),
               ("isupper", UP), ("isxdigit", XD)):
    api(_n, "i")(_is(_m))
api("tolower", "i")(lambda c, ch: ch + 32 if 65 <= ch <= 90 else ch)
api("toupper", "i")(lambda c, ch: ch - 32 if 97 <= ch <= 122 else ch)


# ---------------------------------------------------------------- numbers
def _parse_int(b: bytes, base: int) -> tuple[int, int, bool]:
    """(value, characters consumed, any digits?)"""
    i = _span(b, b" \t\n\v\f\r", True)
    neg = b[i:i + 1] == b"-"
    if b[i:i + 1] in (b"+", b"-"):
        i += 1
    if base in (0, 16) and b[i:i + 2].lower() == b"0x" and b[i + 2:i + 3].isalnum():
        i, base = i + 2, 16
    elif base == 0:
        base = 8 if b[i:i + 1] == b"0" else 10
    v, start = 0, i
    while i < len(b):
        ch = chr(b[i]).lower()
        d = ord(ch) - 48 if ch.isdigit() else ord(ch) - 87 if "a" <= ch <= "z" else 99
        if d >= base:
            break
        v, i = v * base + d, i + 1
    return (-v if neg else v), i, i > start


def _strto(lo: int, hi: int):
    def handler(c, s, end, base):
        v, n, ok = _parse_int(c.g.cstr(s), base)
        if end:
            c.g.w64(end, s + n if ok else s)
        if not lo <= v <= hi:
            c.set_errno(34)
            v = max(lo, min(hi, v))
        return v
    return handler


api("strtol strtoll strtoimax", "ppi", "l")(_strto(-(1 << 63), (1 << 63) - 1))
api("strtoul strtoull strtoumax", "ppi", "p")(_strto(-(1 << 63), MASK))


@api("atoi", "p")
def atoi(c, s):
    return _parse_int(c.g.cstr(s), 10)[0]


@api("atol atoll", "p", "l")
def atol(c, s):
    return _parse_int(c.g.cstr(s), 10)[0]


def parse_float(b: bytes) -> tuple[float, int]:
    import re
    m = re.match(rb"[ \t\n\v\f\r]*([+-]?)(0[xX]([0-9a-fA-F]*\.?[0-9a-fA-F]*)([pP][+-]?\d+)?"
                 rb"|inf(?:inity)?|nan|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)",
                 b, re.I)
    if not m:
        return 0.0, 0
    t = m.group(0).strip().decode()
    if "0x" in t.lower():
        return float.fromhex(t), m.end()
    return float(t), m.end()


@api("strtod", "pp", "d")
def strtod(c, s, end):
    v, n = parse_float(c.g.cstr(s))
    if end:
        c.g.w64(end, s + n)
    return v


@api("atof", "p", "d")
def atof(c, s):
    return parse_float(c.g.cstr(s))[0]


@api("abs labs llabs", "l", "l")
def abs_(c, v):
    return abs(v)


@api("rand random lrand48", "")
def rand(c):
    s = c.g.libc["seed"] = (c.g.libc.get("seed", 1) * 1103515245 + 12345) & 0x7FFFFFFF
    return s >> 8 & 0x7FFF


@api("srand srandom srand48", "u", "v")
def srand(c, s):
    c.g.libc["seed"] = s
    return 0


@api("qsort", "pppp", "v")
def qsort(c, base, n, size, cmp):
    """Insertion sort through the guest's comparison function."""
    g = c.g
    items = [g.read(base + i * size, size) for i in range(n)]
    tmp = g.malloc(2 * size)
    out: list[bytes] = []
    for it in items:
        lo, hi = 0, len(out)
        while lo < hi:
            mid = (lo + hi) // 2
            g.write(tmp, it)
            g.write(tmp + size, out[mid])
            r = yield Call(cmp, [tmp, tmp + size])
            if r & 0x80000000:
                hi = mid
            else:
                lo = mid + 1
        out.insert(lo, it)
    g.mfree(tmp)
    g.write(base, b"".join(out))


# ------------------------------------------------------------------ maths
def _m(fn, nan=float("nan"), over=float("inf")):
    def handler(c, *a):
        try:
            return fn(*a)
        except ValueError:
            return nan
        except OverflowError:
            return over
        except ZeroDivisionError:
            return nan
    return handler


def _log(f):
    return lambda x: -math.inf if x == 0 else f(x)


def _round_to(f):
    return lambda x: x if math.isinf(x) or math.isnan(x) else math.copysign(float(f(x)), x)


for _n, _f in dict(
        sin=math.sin, cos=math.cos, tan=math.tan, asin=math.asin, acos=math.acos,
        atan=math.atan, sinh=math.sinh, cosh=math.cosh, tanh=math.tanh, asinh=math.asinh,
        acosh=math.acosh, atanh=math.atanh, exp=math.exp, sqrt=math.sqrt, fabs=math.fabs,
        log=_log(math.log), log2=_log(math.log2), log10=_log(math.log10),
        floor=_round_to(math.floor), ceil=_round_to(math.ceil), trunc=_round_to(math.trunc),
        rint=_round_to(round), round=_round_to(lambda x: math.floor(abs(x) + .5))).items():
    api(_n, "d", "d")(_m(_f))
for _n, _f in dict(atan2=math.atan2, fmod=math.fmod, pow=math.pow, hypot=math.hypot,
                   fmin=min, fmax=max).items():
    api(_n, "dd", "d")(_m(_f))


@api("ldexp scalbn", "di", "d")
def ldexp(c, x, e):
    return _m(math.ldexp)(c, x, e)


@api("frexp", "dp", "d")
def frexp(c, x, p):
    if math.isinf(x) or math.isnan(x):
        return x
    m, e = math.frexp(x)
    c.g.w32(p, e)
    return m


@api("modf", "dp", "d")
def modf(c, x, p):
    f, i = math.modf(x)
    c.g.write(p, struct.pack("<d", i))
    return f


@api("__isinf", "d")
def isinf(c, x):
    return int(math.isinf(x))


# ------------------------------------------------------------ setjmp, misc
@api("_setjmp setjmp __sigsetjmp sigsetjmp", "p")
def setjmp(c, buf):
    abi, uc = c.g.abi, c.g.uc
    c.g.libc.setdefault("jmp", {})[buf] = (
        [uc.reg_read(r) for r in abi.SAVED], c.frame.sp, c.frame.ret)
    return 0


@api("_longjmp longjmp siglongjmp", "pi", "jump")
def longjmp(c, buf, val):
    saved = c.g.libc.get("jmp", {}).get(buf)
    if saved is None:
        raise GuestFault("longjmp with a buffer that setjmp never filled")
    regs, sp, ret = saved
    abi, uc = c.g.abi, c.g.uc
    for r, v in zip(abi.SAVED, regs):
        uc.reg_write(r, v)
    uc.reg_write(abi.RET, val or 1)
    abi.do_return(c.g, sp, ret)
    c.t.ctx.frames[:] = [f for f in c.t.ctx.frames if f.sp > sp]
    return 0


@api("getenv", "p", "p")
def getenv(c, name):
    v = c.g.env.get(c.g.cstr(name).decode(errors="replace"))
    return c.g.static_str(v.encode()) if v is not None else 0


@api("setlocale", "ip", "p")
def setlocale(c, cat, loc):
    ok = not loc or c.g.cstr(loc) in (b"", b"C", b"POSIX")
    return c.g.static_str(b"C") if ok else 0


@api("localeconv", "", "p")
def localeconv(c):
    g = c.g
    if "lconv" not in g.libc:
        p = g.libc["lconv"] = g.data(256)
        empty, dot = g.static_str(b""), g.static_str(b".")
        # Doc (lconv) / published bindings: seven strings, mon_decimal_point third
        g.write(p, struct.pack("<7Q", *[empty] * 7) + b"\x7f" * 24 +
                struct.pack("<3Q", dot, empty, empty))
    return g.libc["lconv"]


@api("sysconf", "i", "l")
def sysconf(c, n):
    return {11: 0x1000}.get(n, -1)


@api("getpid", "")
def getpid(c):
    return c.t.proc.pid


@api("getppid", "")
def getppid(c):
    return 1


@api("getuid geteuid getgid getegid", "")
def getuid(c):
    return 0


@api("getopt", "ipp", "i")
def getopt(c, argc, argv, optstring):
    return _getopt(c, argc, argv, optstring, 0, 0)


@api("getopt_long", "ipppp", "i")
def getopt_long(c, argc, argv, optstring, longopts, idx):
    return _getopt(c, argc, argv, optstring, longopts, idx)


def _getopt(c, argc, argv, optstring, longopts, idxp):
    g = c.g
    optind, optarg = _global(g, "optind"), _global(g, "optarg")
    st = g.libc.setdefault("getopt", {"pos": 0, "init": False})
    if not st["init"]:
        g.w32(optind, max(g.u32(optind), 1))
        st["init"] = True
    i = g.u32(optind)
    if i >= argc:
        return -1
    arg, opts = g.cstr(g.u64(argv + 8 * i)), g.cstr(optstring)
    if st["pos"] == 0:
        if arg == b"--":
            g.w32(optind, i + 1)
            return -1
        if len(arg) < 2 or arg[:1] != b"-":
            return -1
        if arg[:2] == b"--" and longopts:
            name, _, val = arg[2:].partition(b"=")
            n = 0
            while g.u64(longopts + 32 * n):
                nm, has, flag, v = struct.unpack("<Qi4xQi4x", g.read(longopts + 32 * n, 32))
                if g.cstr(nm) == name:
                    g.w32(optind, i + 1)
                    if has and val:
                        g.w64(optarg, g.static_str(val))
                    elif has == 1:
                        g.w64(optarg, g.u64(argv + 8 * (i + 1)))
                        g.w32(optind, i + 2)
                    if flag:
                        g.w32(flag, v)
                        return 0
                    return v
                n += 1
            g.w32(optind, i + 1)
            return ord("?")
        st["pos"] = 1
    ch = arg[st["pos"]]
    st["pos"] += 1
    k = opts.find(ch)
    last = st["pos"] >= len(arg)
    if k >= 0 and opts[k + 1:k + 2] == b":":
        if not last:
            g.w64(optarg, g.u64(argv + 8 * i) + st["pos"])
            i += 1
        else:
            g.w64(optarg, g.u64(argv + 8 * (i + 1)))
            i += 2
        st["pos"] = 0
    elif last:
        st["pos"], i = 0, i + 1
    g.w32(optind, i)
    return ch if k >= 0 else ord("?")


# -------------------------------------------------------- signals, processes
@api("sigemptyset sigfillset", "p")
def sigemptyset(c, s):
    c.g.w64(s, 0)
    return 0


@api("sigaddset sigdelset", "pi")
def sigaddset(c, s, n):
    return 0


@api("sigprocmask pthread_sigmask", "ipp")
def sigprocmask(c, how, new, old):
    if old:
        c.g.w64(old, 0)
    return 0


@api("signal", "ip", "p")
def signal_(c, n, fn):
    h = c.g.libc.setdefault("signals", {})
    old, h[n] = h.get(n, 0), fn
    return old


@api("sigaction", "ipp")
def sigaction(c, n, new, old):
    h = c.g.libc.setdefault("signals", {})
    if old:
        c.g.write(old, struct.pack("<Q", h.get(n, 0)) + bytes(16))
    if new:
        h[n] = c.g.u64(new)
    return 0


@api("raise", "i", "i", True)
def raise_(c, n):
    fn = c.g.libc.get("signals", {}).get(n, 0)
    if fn > 1:
        yield Call(fn, [n])
    elif fn == 0:
        c.k.process_exit(c.t.proc, 128 + n)
    return 0


@api("kill SignalKill", "ii", "i", True, "errno")
def kill(c, pid, n):
    p = c.k.processes.get(pid)
    if p is None or p.exited:
        return K.Err(K.ESRCH)
    if n == 0:
        return 0
    if p.ctx.libc.get("signals", {}).get(n, 0) > 1:
        c.m.unsupported = f"signal {n} sent to a handler in {p.name}: asynchronous signals"
        return 0
    c.k.process_exit(p, 128 + n)
    return 0


@api("pause sigsuspend sigwaitinfo sigwait", "p", "i", True, "errno")
def pause(c, _):
    return c.k._block(c.t, K.SIGWAIT, None)


@api("waitpid", "ipi", "i", True, "errno")
def waitpid(c, pid, status, opts):
    r = yield c.k.waitpid(c.t, pid)
    if isinstance(r, K.Err):
        return r
    if status:
        c.g.w32(status, (r.exit_code or 0) << 8)
    return r.pid


# ------------------------------------------------------------ calendar time
def _wr_tm(g, p: int, secs: int) -> int:
    d = _dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=secs)
    tt = d.timetuple()
    g.write(p, struct.pack("<9i4xqQ", tt.tm_sec, tt.tm_min, tt.tm_hour, tt.tm_mday, tt.tm_mon - 1,
                           tt.tm_year - 1900, (tt.tm_wday + 1) % 7, tt.tm_yday - 1, 0, 0,
                           g.static_str(b"UTC")))
    return p


def _rd_tm(g, p: int) -> _dt.datetime:
    s, mi, h, d, mo, y = struct.unpack("<6i", g.read(p, 24))
    y, mo = y + 1900 + mo // 12, mo % 12
    return _dt.datetime(y, mo + 1, 1) + _dt.timedelta(days=d - 1, hours=h, minutes=mi, seconds=s)


@api("gmtime_r localtime_r", "pp", "p")
def gmtime_r(c, t, out):
    return _wr_tm(c.g, out, struct.unpack("<q", c.g.read(t, 8))[0])


@api("gmtime localtime", "p", "p")
def gmtime(c, t):
    return gmtime_r(c, t, _global(c.g, "<tm>", 64))


@api("mktime timegm", "p", "l")
def mktime(c, p):
    s = int((_rd_tm(c.g, p) - _dt.datetime(1970, 1, 1)).total_seconds())
    _wr_tm(c.g, p, s)
    return s


@api("difftime", "ll", "d")
def difftime(c, a, b):
    return float(a - b)


@api("strftime", "pppp", "p")
def strftime(c, out, n, fmt, tm):
    d, f = _rd_tm(c.g, tm), c.g.cstr(fmt).decode(errors="replace")
    f = f.replace("%e", f"{d.day:2d}").replace("%Z", "UTC").replace("%z", "+0000")
    b = d.strftime(f).encode()
    if len(b) >= n:
        return 0
    c.g.write(out, b + b"\0")
    return len(b)


@api("getrusage", "ip")
def getrusage(c, who, out):
    us = c.t.cpu_ns // 1000
    c.g.write(out, struct.pack("<qi4x", us // 1_000_000, us % 1_000_000) + bytes(128))
    return 0


@api("_uptime", "", "l")
def uptime(c):
    return clock(c, CLOCK_REALTIME) // NS
