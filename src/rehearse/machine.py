"""Runs guest machine code and connects it to the kernel model.

Every function a QNX program imports from ``libc.so`` is a trap.  Code runs on
the CPU engine until it reaches a trap; the matching handler in ``rehearse.libc``
then does the work.  *Visible* calls (IPC, locks, threads, time) are scheduling
points: the thread pauses just before the call so the explorer can decide who
goes next.  Everything between two visible calls is executed atomically.
"""
from __future__ import annotations

import copy
import ctypes
import inspect
import mmap
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from unicorn import UC_HOOK_BLOCK, UC_HOOK_CODE, UC_PROT_ALL, Uc, UcError

from . import kernel as K
from .abi import ABIS, MASK, RegArgs
from .elf import Image, LoadError, is_qnx, load_image

IMAGE_BASE = 0x10_0000_0000
HEAP_BASE = 0x20_0000_0000
STACK_TOP = 0x30_0000_0000
DATA_BASE = 0x40_0000_0000
TRAP_BASE = 0x50_0000_0000
TRAP_SIZE = 0x40000
PAGE = 0x1000
DEFAULT_STACK = 256 * 1024  # Doc (pthread_attr_init): 256 KB for new threads
MAIN_STACK = 512 * 1024
STACK_SLOT = 0x1000000

KCALL_NS = 1000  # nominal cost charged for a kernel call
LIBC_NS = 50
NS_PER_CODE_BYTE = 0.25  # nominal: 4 bytes per instruction, 1 ns each


class GuestFault(Exception):
    pass


class Unsupported(Exception):
    """The guest needs something Rehearse does not model."""


@dataclass
class Call:
    """Yielded by a handler to run a guest function and get its result."""

    fn: int
    args: Sequence[int] = ()


@dataclass
class Api:
    name: str
    sig: str
    ret: str
    visible: bool
    style: str  # "", errno, neg, pos
    fn: Callable
    variadic: bool = False


REGISTRY: dict[str, Api] = {}


def api(names: str, sig: str = "", ret: str = "i", visible: bool = False, style: str = "",
        variadic: bool = False):
    """Register a handler.  ``sig`` letters: i u l p d; ``style`` says how an
    ``Err`` result is reported (errno and -1, negative, or positive value)."""

    def deco(fn):
        for n in names.split():
            st = style
            if style == "errno" and n.endswith("_r") and n[0].isupper():
                st = "neg"
            REGISTRY[n] = Api(n, sig.replace(" ", ""), ret, visible, st, fn, variadic)
        return fn

    return deco


@dataclass
class Frame:
    api: Optional[Api]
    sp: int
    ret: int
    gen: Any = None
    site: int = 0


@dataclass
class ThreadCtx:
    regs: Any = None
    frames: list[Frame] = field(default_factory=list)
    pending: Optional[Frame] = None
    waiting: bool = False  # handler is blocked in the kernel
    errno_ptr: int = 0
    tls: dict[int, int] = field(default_factory=dict)
    stack: tuple[int, int] = (0, 0)
    start: Optional[tuple[int, list[int]]] = None
    computing: bool = False  # used up a time slice between two visible calls


class Cpu:
    """A Unicorn engine with a linked program in it, reusable between runs."""

    def __init__(self, uc: Uc, guest: "Guest"):
        self.uc, self.guest = uc, guest
        self.heap_mapped = HEAP_BASE
        self.stacks: dict[int, tuple[int, int]] = {}
        self.ram: dict[int, tuple[int, int, Any]] = {}  # guest address -> host memory

    def map_ram(self, addr: int, size: int) -> None:
        """Guest memory backed by a host buffer, so that it can be wiped fast."""
        mem = mmap.mmap(-1, size)
        host = ctypes.addressof(ctypes.c_char.from_buffer(mem))
        self.uc.mem_map_ptr(addr, size, UC_PROT_ALL, host)
        self.ram[addr] = (host, size, mem)

    def wipe(self, addr: int, used: int) -> None:
        host, size, _ = self.ram[addr]
        ctypes.memset(host, 0, min(used, size))

    def freeze(self, g: "Guest") -> None:
        self.regs = self.uc.context_save()
        self.image = [(b + s.vaddr, g.read(b + s.vaddr, s.memsz))
                      for b, img in g.bases for s in img.segments if s.flags & 2]
        self.image.append((DATA_BASE, g.read(DATA_BASE, g.data_next - DATA_BASE)))
        self.bases, self.traps, self.trap_of = g.bases, list(g.traps), dict(g.trap_of)
        self.objects, self.data_next = dict(g.objects), g.data_next
        self.libc = copy.deepcopy(g.libc)

    def on_trap(self, uc, addr, size, _):
        self.guest.trap_hit = (addr - TRAP_BASE) >> 4
        uc.emu_stop()

    def on_block(self, uc, addr, size, _):
        g = self.guest
        if addr >= TRAP_BASE:
            return
        if g.used >= g.budget:  # always lets at least one block run
            uc.emu_stop()
            return
        g.used += size * NS_PER_CODE_BYTE


_POOL: dict[tuple, list[Cpu]] = {}


class Guest:
    """One QNX process: an address space plus libc state."""

    def __init__(self, m: "Machine", proc: K.Process, images: list[Image], argv: list[str],
                 env: dict[str, str]):
        self.m, self.k, self.proc = m, m.kernel, proc
        proc.ctx = self
        self.images, self.argv, self.env = images, argv, env
        self.abi = ABIS[images[0].arch]
        self.active: Optional[K.Thread] = None
        self.trap_hit = -1
        self.budget = 0.0
        self.used = 0.0
        self.heap_next = HEAP_BASE
        self.free: dict[int, list[int]] = {}
        self.sizes: dict[int, int] = {}
        self.nstacks = 0
        self.stdout = bytearray()
        # Translated code survives in a warm CPU, which makes the second and every
        # later run of the same program several times faster than the first.
        self.key = (m.precise, *(i.sha256 for i in images))
        pool = _POOL.setdefault(self.key, [])
        self.cpu = pool.pop() if pool else None
        if self.cpu is not None:
            self._adopt(self.cpu)
            return
        self.uc = Uc(self.abi.arch, self.abi.mode)
        self.abi.setup(self.uc)
        self.cpu = Cpu(self.uc, self)
        self.bases: list[tuple[int, Image]] = []
        self.traps: list[str] = []
        self.trap_of: dict[str, int] = {}
        self.objects: dict[str, int] = {}
        self.data_next = DATA_BASE
        self.libc: dict[str, Any] = {}  # per-process state of the libc handlers
        self.uc.mem_map(DATA_BASE, 0x100000)
        self.uc.mem_map(TRAP_BASE, TRAP_SIZE)
        self.uc.mem_write(TRAP_BASE, self.abi.trap_fill * (TRAP_SIZE // 16))
        self.uc.hook_add(UC_HOOK_CODE, self.cpu.on_trap, begin=TRAP_BASE,
                         end=TRAP_BASE + TRAP_SIZE)
        if m.precise:
            self.uc.hook_add(UC_HOOK_BLOCK, self.cpu.on_block)
        for name in ("<thread-return>", "<callback-return>"):
            self._trap(name)
        try:
            self._link()
            self.cpu.freeze(self)
        except (GuestFault, UcError) as e:
            raise LoadError(f"{images[0].path}: cannot be linked, the file looks damaged "
                            f"({e})") from e

    def _adopt(self, cpu: "Cpu") -> None:
        """Take over a pooled CPU whose memory looks as it did after linking."""
        cpu.guest, self.uc = self, cpu.uc
        self.uc.context_restore(cpu.regs)
        for addr, data in cpu.image:
            self.uc.mem_write(addr, data)
        self.bases, self.traps, self.trap_of = cpu.bases, list(cpu.traps), dict(cpu.trap_of)
        self.objects, self.data_next = dict(cpu.objects), cpu.data_next
        self.libc = copy.deepcopy(cpu.libc)

    def close(self) -> None:
        """Wipe what the program wrote and hand the CPU back to the pool."""
        uc, cpu = self.uc, self.cpu
        if cpu is None:
            return
        self.cpu = None
        if self.heap_next > HEAP_BASE:
            if cpu.heap_mapped - HEAP_BASE > 16 << 20:
                return  # large heap: cheaper to start afresh
            for a in cpu.ram:
                if HEAP_BASE <= a < self.heap_next:
                    cpu.wipe(a, self.heap_next - a)
        uc.mem_write(DATA_BASE, bytes(self.data_next - DATA_BASE))
        for i in range(self.nstacks):
            cpu.wipe(*cpu.stacks[i])
        _POOL.setdefault(self.key, []).append(cpu)

    # ------------------------------------------------------------- memory
    def read(self, a: int, n: int) -> bytes:
        if n == 0:
            return b""
        try:
            return bytes(self.uc.mem_read(a, n))
        except UcError as e:
            raise GuestFault(f"invalid read of {n} bytes at {a:#x}") from e

    def write(self, a: int, b: bytes) -> None:
        if not b:
            return
        try:
            self.uc.mem_write(a, bytes(b))
        except UcError as e:
            raise GuestFault(f"invalid write of {len(b)} bytes at {a:#x}") from e

    def readable(self, a: int, n: int) -> bool:
        try:
            self.uc.mem_read(a, max(n, 1))
            return True
        except UcError:
            return False

    def u64(self, a: int) -> int:
        return int.from_bytes(self.read(a, 8), "little")

    def u32(self, a: int) -> int:
        return int.from_bytes(self.read(a, 4), "little")

    def i32(self, a: int) -> int:
        return int.from_bytes(self.read(a, 4), "little", signed=True)

    def w64(self, a: int, v: int) -> None:
        self.write(a, (v & MASK).to_bytes(8, "little"))

    def w32(self, a: int, v: int) -> None:
        self.write(a, (v & 0xFFFFFFFF).to_bytes(4, "little"))

    def cstr(self, a: int, limit: int = 1 << 24) -> bytes:
        if a == 0:
            raise GuestFault("NULL passed where a string was expected")
        out = bytearray()
        while len(out) < limit:
            chunk = PAGE - (a & (PAGE - 1))
            b = self.read(a, chunk)
            i = b.find(0)
            if i >= 0:
                return bytes(out + b[:i])
            out += b
            a += chunk
        return bytes(out[:limit])

    def data(self, size: int, align: int = 16) -> int:
        a = (self.data_next + align - 1) & ~(align - 1)
        self.data_next = a + size
        if self.data_next > DATA_BASE + 0x100000:
            raise Unsupported("static libc data area exhausted")
        return a

    def static_str(self, s: bytes) -> int:
        cache = self.libc.setdefault("strs", {})
        if s not in cache:
            cache[s] = self.data(len(s) + 1, 1)
            self.write(cache[s], s + b"\0")
        return cache[s]

    # --------------------------------------------------------------- heap
    def malloc(self, n: int) -> int:
        size = (max(n, 1) + 31) & ~15
        bucket = self.free.get(size)
        if bucket:
            a = bucket.pop()
        else:
            a = self.heap_next
            self.heap_next += size
            if self.heap_next > HEAP_BASE + self.m.heap_limit:
                self.heap_next -= size
                return 0
            while self.heap_next > self.cpu.heap_mapped:
                step = max(0x100000, (size + 0xFFFFF) & ~0xFFFFF)
                self.cpu.map_ram(self.cpu.heap_mapped, step)
                self.cpu.heap_mapped += step
        self.sizes[a] = (size, n)
        return a

    def mfree(self, a: int) -> None:
        if a == 0:
            return
        s = self.sizes.pop(a, None)
        if s is None:
            self.k.finding("bad-free", "error", self.active,
                           f"free({a:#x}): not a live heap block (double free?)", site=hex(a))
            return
        self.free.setdefault(s[0], []).append(a)

    def map_anon(self, n: int) -> int:
        n = (n + PAGE - 1) & ~(PAGE - 1)
        a = self.malloc(n + PAGE)
        return (a + PAGE - 1) & ~(PAGE - 1) if a else 0

    # ------------------------------------------------------------ linking
    def _trap(self, name: str) -> int:
        if name not in self.trap_of:
            if (len(self.traps) + 1) * 16 > TRAP_SIZE:
                raise LoadError("too many imported functions")
            self.trap_of[name] = TRAP_BASE + 16 * len(self.traps)
            self.traps.append(name)
        return self.trap_of[name]

    def _link(self) -> None:
        base = IMAGE_BASE
        for img in self.images:
            b = base if img.pie else 0
            self.bases.append((b, img))
            mapped: list[tuple[int, int]] = []
            for s in img.segments:
                lo = (b + s.vaddr) & ~(PAGE - 1)
                hi = (b + s.vaddr + s.memsz + PAGE - 1) & ~(PAGE - 1)
                for a, z in mapped:
                    if a <= lo < z:
                        lo = z
                if hi > lo:
                    self.uc.mem_map(lo, hi - lo, UC_PROT_ALL)
                    mapped.append((lo, hi))
                self.write(b + s.vaddr, s.data)
            base += (img.span + 0xFFFFFF) & ~0xFFFFFF
        for b, img in self.bases:
            for r in img.relocs:
                where = b + r.offset
                if r.kind == "relative":
                    self.w64(where, b + r.addend)
                    continue
                if r.kind == "copy":
                    src = self._resolve(r.symbol, "OBJECT", skip=img)
                    self.write(where, self.read(src, r.size or 8))
                    self.objects[r.symbol] = where
                    continue
                kind = img.imports.get(r.symbol, "FUNC" if r.kind == "jump" else "NOTYPE")
                self.w64(where, self._resolve(r.symbol, kind) + (
                    r.addend if r.kind != "jump" else 0))

    def _resolve(self, name: str, kind: str, skip: Optional[Image] = None) -> int:
        from .libc import DATA_OBJECTS
        if name in self.objects:
            return self.objects[name]
        for b, img in self.bases:
            if img is not skip and name in img.exports:
                return b + img.exports[name]
        if name in DATA_OBJECTS and name not in REGISTRY:
            self.objects[name] = DATA_OBJECTS[name](self)
            return self.objects[name]
        if name in ("_ITM_deregisterTMCloneTable", "_ITM_registerTMCloneTable",
                    "__gmon_start__", "_Jv_RegisterClasses"):
            return 0
        if kind == "OBJECT":
            self.objects[name] = self.data(256)
            return self.objects[name]
        return self._trap(name)

    def unsupported_imports(self) -> list[str]:
        return sorted(n for n in self.traps if n not in REGISTRY and n[0] != "<")

    # ------------------------------------------------------------ symbols
    def where(self, addr: int) -> dict:
        for b, img in reversed(self.bases):
            if b <= addr < b + img.span:
                off = addr - b
                line = img.line_at(max(off - 1, 0))
                path, n = line or ("", 0)
                return dict(addr=hex(off), symbol=img.symbol_at(off), path=path,
                            file=re.split(r"[/\\]", path)[-1], line=n)
        return dict(addr=hex(addr), symbol=hex(addr), path="", file="", line=0)

    def inlined(self, addr: int) -> list[dict]:
        for b, img in reversed(self.bases):
            if b <= addr < b + img.span:
                sym = img.symbol_at(addr - b)
                return [dict(path=p, file=re.split(r"[/\\]", p)[-1], line=n, symbol=sym)
                        for p, n in img.inlined_at(addr - b - 1)]
        return []

    def name_of(self, addr: int, kind: str = "") -> str:
        """Human name for a guest object: its global variable, or an address."""
        for b, img in reversed(self.bases):
            if b <= addr < b + img.span:
                n = img.object_at(addr - b)
                return n or f"{kind}@{addr - b:#x}"
        return f"{kind}@{addr & 0xFFFFFFFF:#x}"

    # ------------------------------------------------------------ threads
    def new_stack(self, size: int) -> tuple[int, int]:
        size = (size + PAGE - 1) & ~(PAGE - 1)
        size = min(size, STACK_SLOT - 16 * PAGE)  # the gap below stays unmapped
        i = self.nstacks
        self.nstacks += 1
        top = STACK_TOP - i * STACK_SLOT
        have = self.cpu.stacks.get(i)
        if have is not None and have[1] != size:
            self.uc.mem_unmap(*have)
            have = None
        if have is None:
            self.cpu.map_ram(top - size, size)
            self.cpu.stacks[i] = (top - size, size)
        return top - size, top

    def start_main(self, t: K.Thread) -> None:
        c = t.ctx = ThreadCtx()
        c.stack = self.new_stack(max(MAIN_STACK, self.images[0].stack_size))
        self.activate(t)
        sp = c.stack[1] - 64
        ptrs = []
        for s in self.argv:
            b = os.fsencode(s) + b"\0"
            sp -= len(b)
            self.write(sp, b)
            ptrs.append(sp)
        envs = []
        for k, v in self.env.items():
            b = f"{k}={v}".encode() + b"\0"
            sp -= len(b)
            self.write(sp, b)
            envs.append(sp)
        words = [len(ptrs), *ptrs, 0, *envs, 0, 0, 0]
        sp = (sp - 8 * len(words)) & ~0xF
        self.write(sp, struct.pack(f"<{len(words)}Q", *words))
        self.libc["argv"] = sp + 8
        self.libc["environ"] = sp + 8 * (len(ptrs) + 2)
        if "environ" in self.objects:
            self.w64(self.objects["environ"], self.libc["environ"])
        b, img = self.bases[0]
        self.uc.reg_write(self.abi.SP, sp)
        self.uc.reg_write(self.abi.PC, b + img.entry)
        self.uc.reg_write(self.abi.GP[2], 0)

    def start_thread(self, t: K.Thread, fn: int, args: list[int], stack: int) -> None:
        c = t.ctx = ThreadCtx()
        c.stack = self.new_stack(stack)
        c.start = (fn, args)

    def activate(self, t: K.Thread) -> None:
        if self.active is t:
            return
        if self.active is not None and self.active.ctx and self.active.alive:
            self.active.ctx.regs = self.uc.context_save()
        self.active = t
        c = t.ctx
        if c.regs is not None:
            self.uc.context_restore(c.regs)
        elif c.start is not None:
            fn, args = c.start
            c.start = None
            self.abi.begin_call(self, c.stack[1] - 256, self.trap_of["<thread-return>"], fn, args)

    def errno_ptr(self, t: K.Thread) -> int:
        if not t.ctx.errno_ptr:
            t.ctx.errno_ptr = self.data(8, 8)
        return t.ctx.errno_ptr


@dataclass
class CallInfo:
    """What a handler sees."""

    m: "Machine"
    k: K.Kernel
    t: K.Thread
    g: Guest
    frame: Frame
    api: Api

    def varargs(self) -> RegArgs:
        s = self.api.sig
        return RegArgs(self.g, self.frame.sp, len(s.replace("d", "")), s.count("d"))

    def set_errno(self, e: int) -> None:
        self.g.w32(self.g.errno_ptr(self.t), e)


class Machine:
    """A set of QNX processes sharing one modelled kernel."""

    def __init__(self, ncpu: int = 2, precise: bool = True, trace: bool = True,
                 root: Optional[str] = None, echo: Optional[Callable[[str, bytes], None]] = None,
                 heap_limit: int = 512 << 20, stdin: bytes = b"", libpath: Sequence[str] = ()):
        from . import libc  # noqa: F401  (registers handlers)
        self.kernel = K.Kernel(ncpu, trace)
        self.precise, self.root, self.echo = precise, root, echo
        self.heap_limit, self.stdin, self.libpath = heap_limit, stdin, list(libpath)
        self.guests: list[Guest] = []
        self.unsupported: Optional[str] = None
        self.steps = 0
        self.programs: dict[str, str] = {}  # names usable with spawn()

    # ------------------------------------------------------------ loading
    def add(self, path: str, args: Sequence[str] = (), prio: int = 10, name: str = "",
            env: Optional[dict[str, str]] = None, require_qnx: bool = True) -> Guest:
        img = load_image(path, want_exec=True)
        if require_qnx and not is_qnx(img):
            raise LoadError(
                f"{path} is not a QNX program: no QNX note and its interpreter is "
                f"{img.interp or 'missing'}. Build it with qcc, or with 'rehearse cc'.")
        images, seen = [img], {img.path}
        here = os.path.dirname(img.path)
        dirs = [here, *self.libpath, os.path.join(os.path.dirname(here), "lib")]
        queue = list(img.needed)
        while queue:
            lib = queue.pop(0)
            for d in dirs:
                p = os.path.join(d, lib)
                if os.path.isfile(p) and os.path.abspath(p) not in seen:
                    li = load_image(p)
                    if li.arch != img.arch:
                        raise LoadError(f"{p} is {li.arch}, but {path} is {img.arch}")
                    seen.add(li.path)
                    images.append(li)
                    queue += li.needed
                    break
        pname = name or os.path.splitext(os.path.basename(path))[0]
        proc = self.kernel.spawn(pname, prio)
        g = Guest(self, proc, images, [pname, *args], env or {"PATH": "/usr/bin", "HOME": "/"})
        self.guests.append(g)
        main = proc.threads[0]
        main.name = "main"
        g.start_main(main)
        return g

    def close(self) -> None:
        for g in self.guests:
            g.close()

    # ---------------------------------------------------------- execution
    def step(self, t: K.Thread) -> None:
        """Let ``t`` perform its pending visible call and run on to the next."""
        g: Guest = t.proc.ctx
        self.kernel.current = t
        self.steps += 1
        g.activate(t)
        c: ThreadCtx = t.ctx
        c.computing = False
        try:
            if c.waiting:
                c.waiting = t.relock = False
                value, t.wake_value = t.wake_value, None
                if not self._resume(g, t, value):
                    return
            elif c.pending is not None:
                frame, c.pending = c.pending, None
                self.kernel.advance(t, KCALL_NS)
                if not self._enter(g, t, frame):
                    return
            self._run(g, t)
        except GuestFault as e:
            self._crash(g, t, str(e))

    def _run(self, g: Guest, t: K.Thread) -> None:
        """Execute guest code until the next visible call, block or exit."""
        abi, uc, k = g.abi, g.uc, self.kernel
        while t.alive and not self.unsupported:
            nxt = k.next_deadline()
            g.used, g.trap_hit = 0.0, -1
            base = max(t.vt, k.now) if k.ncpu == 1 else t.vt
            g.budget = min(1e6, max(nxt - base, 1)) if nxt is not None else 1e6
            try:
                uc.emu_start(uc.reg_read(abi.PC), 0)
            except UcError as e:
                pc = uc.reg_read(abi.PC)
                self._crash(g, t, f"{e} at pc {pc:#x}", pc)
                return
            if g.used:
                k.advance(t, int(g.used))
            if g.trap_hit < 0:
                if not self.precise:
                    raise GuestFault("CPU stopped unexpectedly")
                t.ctx.computing = True
                return  # time slice used up: let the scheduler look around
            name = g.traps[g.trap_hit]
            if name == "<thread-return>":
                from .libc.pthread import has_destructors, pthread_exit
                value = uc.reg_read(abi.RET)
                if not has_destructors(t):
                    self._finish_thread(g, t, value)
                    return
                frame = Frame(REGISTRY["pthread_exit"], uc.reg_read(abi.SP), 0)
                frame.gen = pthread_exit(
                    CallInfo(self, k, t, g, frame, frame.api), value)
                t.ctx.frames.append(frame)
                if not self._drive(g, t, frame, None):
                    return
                continue
            if name == "<callback-return>":
                if not self._resume(g, t, uc.reg_read(abi.RET)):
                    return
                continue
            a = REGISTRY.get(name)
            sp, ret = uc.reg_read(abi.SP), abi.return_address(g)
            if a is None:
                w = g.where(ret)
                self.unsupported = (f"{t.proc.name} calls {name}(), which Rehearse does not "
                                    f"model yet (from {w['symbol']})")
                return
            frame = Frame(a, sp, ret, site=ret)
            if a.visible:
                t.ctx.pending = frame
                return
            t.vt += LIBC_NS
            if not self._enter(g, t, frame):
                return

    def _args(self, g: Guest, a: Api, sp: int) -> list:
        out, gi, fi, uc = [], 0, 0, g.uc
        stack = g.abi.stack_args(sp)
        for ch in a.sig:
            if ch == "d":
                out.append(g.abi.fp_read(uc, fi))
                fi += 1
                continue
            if gi < len(g.abi.GP):
                v = uc.reg_read(g.abi.GP[gi])
            else:
                v = g.u64(stack + 8 * (gi - len(g.abi.GP)))
            gi += 1
            if ch == "i":
                v &= 0xFFFFFFFF
                v -= (v >> 31) << 32
            elif ch == "u":
                v &= 0xFFFFFFFF
            elif ch == "l":
                v -= (v >> 63) << 64
            out.append(v)
        return out

    def _enter(self, g: Guest, t: K.Thread, frame: Frame) -> bool:
        a = frame.api
        info = CallInfo(self, self.kernel, t, g, frame, a)
        res = a.fn(info, *self._args(g, a, frame.sp))
        if inspect.isgenerator(res):
            frame.gen = res
            t.ctx.frames.append(frame)
            return self._drive(g, t, frame, None)
        if res is K.BLOCKED:
            t.ctx.frames.append(frame)
            t.ctx.waiting = True
            return False
        return self._leave(g, t, frame, res)

    def _resume(self, g: Guest, t: K.Thread, value: Any) -> bool:
        frame = t.ctx.frames[-1]
        if frame.gen is None:
            t.ctx.frames.pop()
            return self._leave(g, t, frame, value)
        return self._drive(g, t, frame, value)

    def _drive(self, g: Guest, t: K.Thread, frame: Frame, value: Any) -> bool:
        while True:
            try:
                out = frame.gen.send(value)
            except StopIteration as e:
                if frame in t.ctx.frames:
                    t.ctx.frames.remove(frame)
                return self._leave(g, t, frame, e.value)
            if isinstance(out, Call):
                g.abi.begin_call(g, frame.sp - 256, g.trap_of["<callback-return>"],
                                 out.fn, out.args)
                return True
            if out is K.BLOCKED:
                if not t.runnable:
                    t.ctx.waiting = True
                    return False
                out, t.wake_value = t.wake_value, None
            value = out  # an immediate kernel result passed straight back

    def _leave(self, g: Guest, t: K.Thread, frame: Frame, res: Any) -> bool:
        if not t.alive:
            return False
        a, abi, uc = frame.api, g.abi, g.uc
        if a.ret == "jump":  # longjmp: registers were set by the handler
            return True
        if isinstance(res, K.Err):
            e = int(res)
            if a.style == "errno":
                g.w32(g.errno_ptr(t), e)
                res = -1
            elif a.style == "neg":
                res = -e
            elif a.style == "null":
                g.w32(g.errno_ptr(t), e)
                res = 0
            else:
                res = e
        if a.ret == "d":
            abi.fp_write(uc, float(res))
        elif a.ret != "v":
            uc.reg_write(abi.RET, int(res or 0) & MASK)
        abi.do_return(g, frame.sp, frame.ret)
        return True

    def _finish_thread(self, g: Guest, t: K.Thread, value: int) -> None:
        self.kernel.thread_exit(t, value)
        g.active = None if not t.alive else g.active

    def _crash(self, g: Guest, t: K.Thread, why: str, pc: Optional[int] = None) -> None:
        frame = t.ctx.frames[-1] if t.ctx.frames else t.ctx.pending
        if pc is None:
            pc = frame.ret if frame else g.uc.reg_read(g.abi.PC)
        lo, hi = t.ctx.stack
        sp = g.uc.reg_read(g.abi.SP)
        if sp < lo + 64 and sp > lo - 64 * PAGE:
            why = f"stack overflow ({(hi - lo) // 1024} KB stack): {why}"
        w = g.where(pc)
        self.kernel.finding("crash", "error", t, f"{t.label} crashed (SIGSEGV): {why}",
                            site=w["symbol"], where=w)
        self.kernel.process_exit(g.proc, 139)

    def location(self, t: K.Thread) -> Optional[dict]:
        """Source position of the call a thread is blocked in or about to make."""
        c: Optional[ThreadCtx] = t.ctx
        if c is None:
            return None
        frame = c.frames[0] if c.frames else c.pending
        if frame is None or frame.api is None:
            return None
        w = t.proc.ctx.where(frame.ret)
        w["call"] = frame.api.name
        w["via"] = self._callers(t) if len(c.frames) < 2 else []
        return w

    def _callers(self, t: K.Thread, limit: int = 4) -> list[dict]:
        """Call sites above the current function, if it keeps frame pointers."""
        g: Guest = t.proc.ctx
        regs = g.uc if g.active is t else t.ctx.regs
        out = g.inlined(t.ctx.frames[0].ret if t.ctx.frames else t.ctx.pending.ret)
        if regs is None:
            return out
        lo, hi = t.ctx.stack
        fp = regs.reg_read(g.abi.FRAME)
        while lo <= fp <= hi - 16 and fp % 8 == 0 and len(out) < limit:
            up, ret = g.u64(fp), g.u64(fp + 8)
            w = g.where(ret)
            if not w["file"] or w["symbol"].startswith("_start"):
                break
            out += [w, *g.inlined(ret)]
            if up <= fp:
                break
            fp = up
        return out
