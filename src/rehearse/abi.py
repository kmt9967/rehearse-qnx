"""Calling conventions: how C arguments reach a libc or kernel call.

QNX 8.0 uses the System V AMD64 psABI on x86_64 and AAPCS64 on AArch64.
"""
from __future__ import annotations

import struct

from unicorn import UC_ARCH_ARM64, UC_ARCH_X86, UC_MODE_64, UC_MODE_ARM
from unicorn import arm64_const as A
from unicorn import x86_const as X

MASK = (1 << 64) - 1


def f64(bits: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", bits & MASK))[0]


def bits64(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0]


class X86:
    name, arch, mode = "x86_64", UC_ARCH_X86, UC_MODE_64
    PC, SP, RET = X.UC_X86_REG_RIP, X.UC_X86_REG_RSP, X.UC_X86_REG_RAX
    FRAME = X.UC_X86_REG_RBP
    GP = [X.UC_X86_REG_RDI, X.UC_X86_REG_RSI, X.UC_X86_REG_RDX,
          X.UC_X86_REG_RCX, X.UC_X86_REG_R8, X.UC_X86_REG_R9]
    FP = [getattr(X, f"UC_X86_REG_XMM{i}") for i in range(8)]
    SAVED = [X.UC_X86_REG_RBX, X.UC_X86_REG_RBP, X.UC_X86_REG_R12,
             X.UC_X86_REG_R13, X.UC_X86_REG_R14, X.UC_X86_REG_R15]
    trap_fill = b"\x90" * 16

    @staticmethod
    def setup(uc) -> None:
        pass

    @staticmethod
    def return_address(g) -> int:
        return g.u64(g.uc.reg_read(X.UC_X86_REG_RSP))

    @classmethod
    def do_return(cls, g, sp: int, ret: int) -> None:
        g.uc.reg_write(cls.SP, sp + 8)
        g.uc.reg_write(cls.PC, ret)

    @classmethod
    def begin_call(cls, g, sp: int, ret: int, fn: int, args) -> None:
        sp = (sp & ~0xF) - 8
        g.write(sp, struct.pack("<Q", ret))
        g.uc.reg_write(cls.SP, sp)
        for r, a in zip(cls.GP, args):
            g.uc.reg_write(r, a & MASK)
        g.uc.reg_write(cls.PC, fn)

    @staticmethod
    def stack_args(sp: int) -> int:
        return sp + 8

    @classmethod
    def fp_read(cls, uc, i: int) -> float:
        return f64(uc.reg_read(cls.FP[i]) & MASK)

    @classmethod
    def fp_write(cls, uc, v: float) -> None:
        uc.reg_write(cls.FP[0], bits64(v))

    @staticmethod
    def va_list(g, ptr: int) -> "VaList":
        gp, fp, over, save = struct.unpack("<IIQQ", g.read(ptr, 24))
        ints = [save + o for o in range(gp, 48, 8)]
        flts = [save + o for o in range(fp, 176, 16)]
        return VaList(g, ints, flts, over)


class Arm64:
    name, arch, mode = "aarch64", UC_ARCH_ARM64, UC_MODE_ARM
    PC, SP, RET, LR = A.UC_ARM64_REG_PC, A.UC_ARM64_REG_SP, A.UC_ARM64_REG_X0, A.UC_ARM64_REG_LR
    FRAME = A.UC_ARM64_REG_X29
    GP = [getattr(A, f"UC_ARM64_REG_X{i}") for i in range(8)]
    FP = [getattr(A, f"UC_ARM64_REG_D{i}") for i in range(8)]
    SAVED = [getattr(A, f"UC_ARM64_REG_X{i}") for i in range(19, 30)] + [
        getattr(A, f"UC_ARM64_REG_D{i}") for i in range(8, 16)]
    trap_fill = b"\x1f\x20\x03\xd5" * 4

    @staticmethod
    def setup(uc) -> None:
        uc.reg_write(A.UC_ARM64_REG_CPACR_EL1, 3 << 20)  # enable FP/SIMD

    @classmethod
    def return_address(cls, g) -> int:
        return g.uc.reg_read(cls.LR)

    @classmethod
    def do_return(cls, g, sp: int, ret: int) -> None:
        g.uc.reg_write(cls.SP, sp)
        g.uc.reg_write(cls.PC, ret)

    @classmethod
    def begin_call(cls, g, sp: int, ret: int, fn: int, args) -> None:
        g.uc.reg_write(cls.SP, sp & ~0xF)
        g.uc.reg_write(cls.LR, ret)
        for r, a in zip(cls.GP, args):
            g.uc.reg_write(r, a & MASK)
        g.uc.reg_write(cls.PC, fn)

    @staticmethod
    def stack_args(sp: int) -> int:
        return sp

    @classmethod
    def fp_read(cls, uc, i: int) -> float:
        return f64(uc.reg_read(cls.FP[i]))

    @classmethod
    def fp_write(cls, uc, v: float) -> None:
        uc.reg_write(cls.FP[0], bits64(v))

    @staticmethod
    def va_list(g, ptr: int) -> "VaList":
        stack, gr, vr, goff, voff = struct.unpack("<QQQii", g.read(ptr, 32))
        ints = [gr + o for o in range(goff, 0, 8)] if goff < 0 else []
        flts = [vr + o for o in range(voff, 0, 16)] if voff < 0 else []
        return VaList(g, ints, flts, stack)


ABIS = {"x86_64": X86, "aarch64": Arm64}


class VaList:
    """Sequential access to variadic arguments stored in guest memory."""

    def __init__(self, g, ints: list[int], floats: list[int], overflow: int):
        self.g, self.ints, self.floats, self.over = g, list(ints), list(floats), overflow

    def int(self) -> int:
        if self.ints:
            return self.g.u64(self.ints.pop(0))
        v = self.g.u64(self.over)
        self.over += 8
        return v

    def float(self) -> float:
        if self.floats:
            return f64(self.g.u64(self.floats.pop(0)))
        v = f64(self.g.u64(self.over))
        self.over += 8
        return v

    def long_double(self) -> float:
        self.over = (self.over + 15) & ~15
        raw = self.g.read(self.over, 16)
        self.over += 16
        return _x87(raw) if self.g.abi is X86 else _quad(raw)


class RegArgs(VaList):
    """Variadic arguments of the call currently being serviced."""

    def __init__(self, g, sp: int, ngp: int, nfp: int):
        super().__init__(g, [], [], g.abi.stack_args(sp))
        uc = g.uc
        self.iv = [uc.reg_read(r) for r in g.abi.GP[ngp:]]
        self.fv = [g.abi.fp_read(uc, i) for i in range(nfp, 8)]

    def int(self) -> int:
        return self.iv.pop(0) if self.iv else super().int()

    def float(self) -> float:
        return self.fv.pop(0) if self.fv else super().float()


def _x87(raw: bytes) -> float:
    mant, se = struct.unpack("<QH", raw[:10])
    sign, exp = -1.0 if se >> 15 else 1.0, se & 0x7FFF
    if exp == 0x7FFF:
        return sign * float("inf") if mant << 1 & MASK == 0 else float("nan")
    try:
        return sign * mant * 2.0 ** (exp - 16383 - 63)
    except OverflowError:
        return sign * float("inf")


def _quad(raw: bytes) -> float:
    v = int.from_bytes(raw, "little")
    sign, exp, frac = -1.0 if v >> 127 else 1.0, v >> 112 & 0x7FFF, v & ((1 << 112) - 1)
    if exp == 0x7FFF:
        return float("nan") if frac else sign * float("inf")
    if exp == 0:
        return sign * 0.0
    try:
        return sign * (1 + frac / (1 << 112)) * 2.0 ** (exp - 16383)
    except OverflowError:
        return sign * float("inf")
