"""Loading QNX 8.0 ELF executables and shared objects.

Only the container is interpreted here: segments, relocations, symbols, the
QNX note and DWARF line numbers.  Nothing is executed.
"""
from __future__ import annotations

import bisect
import hashlib
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection

QNX_INTERP = ("/usr/lib/ldqnx-64.so.2", "ldqnx-64.so.2")
PAGE = 0x1000

# relocation type -> meaning, per machine (System V psABI supplements)
_RELOCS = {
    "EM_X86_64": {1: "abs", 5: "copy", 6: "got", 7: "jump", 8: "relative"},
    "EM_AARCH64": {257: "abs", 1024: "copy", 1025: "got", 1026: "jump", 1027: "relative"},
}
ARCH = {"EM_X86_64": "x86_64", "EM_AARCH64": "aarch64"}


class LoadError(Exception):
    """The file cannot be rehearsed, with a reason a developer can act on."""


@dataclass
class Segment:
    vaddr: int
    memsz: int
    data: bytes
    flags: int


@dataclass
class Reloc:
    offset: int
    kind: str
    symbol: str
    addend: int
    size: int = 0


@dataclass
class Image:
    path: str
    arch: str
    entry: int
    pie: bool
    segments: list[Segment]
    relocs: list[Reloc]
    exports: dict[str, int]
    needed: list[str]
    interp: str
    qnx_note: bool
    stack_size: int
    init_array: tuple[int, int]
    fini_array: tuple[int, int]
    init: int
    sha256: str
    imports: dict[str, str] = field(default_factory=dict)  # name -> FUNC/OBJECT/NOTYPE
    functions: list[tuple[int, int, str]] = field(default_factory=list)
    objects: list[tuple[int, int, str]] = field(default_factory=list)

    @property
    def span(self) -> int:
        return max(s.vaddr + s.memsz for s in self.segments)

    def symbol_at(self, off: int) -> str:
        i = bisect.bisect_right(self.functions, (off, 1 << 62, "")) - 1
        if i >= 0:
            start, size, name = self.functions[i]
            if off < start + max(size, 1) or size == 0:
                return f"{name}+{off - start:#x}" if off != start else name
        return f"{os.path.basename(self.path)}+{off:#x}"

    def object_at(self, off: int) -> str:
        """Name of the global variable covering ``off``, or an empty string."""
        i = bisect.bisect_right(self.objects, (off, 1 << 62, "")) - 1
        if i < 0:
            return ""
        start, size, name = self.objects[i]
        if off >= start + size:
            return ""
        return name if off == start else f"{name}+{off - start:#x}"

    def line_at(self, off: int) -> Optional[tuple[str, int]]:
        table, _ = _debug_info(self.path, self.sha256)
        i = bisect.bisect_right(table, (off, "\U0010ffff", 1 << 30)) - 1
        if i < 0 or table[i][2] == 0:
            return None
        return table[i][1], table[i][2]

    def inlined_at(self, off: int) -> list[tuple[str, int]]:
        """Call sites of the inlined functions that cover ``off``, innermost first."""
        _, calls = _debug_info(self.path, self.sha256)
        hit = sorted((hi - lo, file, line) for lo, hi, file, line in calls if lo <= off < hi)
        return [(file, line) for _, file, line in hit]


def _absolute(*parts: str) -> list[str]:
    """Join path parts, dropping whatever an absolute part makes irrelevant."""
    out: list[str] = []
    for p in parts:
        if p.startswith(("/", "\\")) or p[1:2] == ":":
            out = []
        if p:
            out.append(p.rstrip("/\\") or "/")
    return out


MAX_IMAGE = 1 << 30  # bytes of one segment; larger means a damaged header


@lru_cache(maxsize=32)
def _debug_info(path: str, _sha: str) -> tuple[list, list]:
    """From DWARF: sorted (address, file, line), where line 0 marks the end of a
    sequence, and (low, high, file, line) of every inlined call."""
    out: list[tuple[int, str, int]] = []
    calls: list[tuple[int, int, str, int]] = []
    try:
        return _read_dwarf(path, out, calls)
    except Exception:  # damaged or unknown debug data only costs us line numbers
        return sorted(out), calls


def _read_dwarf(path: str, out: list, calls: list) -> tuple[list, list]:
    with open(path, "rb") as fh:
        elf = ELFFile(fh)
        if not elf.has_dwarf_info():
            return out, calls
        dw = elf.get_dwarf_info()
        for cu in dw.iter_CUs():
            lp = dw.line_program_for_CU(cu)
            if lp is None:
                continue
            files = lp["file_entry"]
            dirs = [d if isinstance(d, bytes) else d.dir_name for d in lp["include_directory"]]
            v5 = lp["version"] >= 5
            base = 0 if v5 else 1
            comp = cu.get_top_DIE().attributes.get("DW_AT_comp_dir")
            root = comp.value.decode(errors="replace") if comp else ""
            names = []
            for f in files:
                i = f.dir_index if v5 else f.dir_index - 1
                d = dirs[i].decode(errors="replace") if 0 <= i < len(dirs) else ""
                names.append("/".join(
                    x for x in _absolute(root, d, f.name.decode(errors="replace"))))
            for e in lp.get_entries():
                st = e.state
                if st is None:
                    continue
                if st.end_sequence:
                    out.append((st.address, "", 0))
                    continue
                idx = st.file - base
                if 0 <= idx < len(files):
                    out.append((st.address, names[idx], st.line))
            for die in cu.iter_DIEs():
                at = die.attributes
                if die.tag == "DW_TAG_inlined_subroutine" and "DW_AT_call_line" in at:
                    idx = at["DW_AT_call_file"].value - base if "DW_AT_call_file" in at else -1
                    if 0 <= idx < len(names):
                        calls += [(lo, hi, names[idx], at["DW_AT_call_line"].value)
                                  for lo, hi in _ranges(dw, cu, die)]
    out.sort()
    return out, calls


def _ranges(dw, cu, die) -> list[tuple[int, int]]:
    at = die.attributes
    if "DW_AT_low_pc" in at and "DW_AT_high_pc" in at:
        lo, hi = at["DW_AT_low_pc"].value, at["DW_AT_high_pc"]
        return [(lo, hi.value if hi.form == "DW_FORM_addr" else lo + hi.value)]
    if "DW_AT_ranges" not in at or dw.range_lists() is None:
        return []
    top = cu.get_top_DIE().attributes.get("DW_AT_low_pc")
    base = top.value if top else 0
    out = []
    for e in dw.range_lists().get_range_list_at_offset(at["DW_AT_ranges"].value, cu):
        if type(e).__name__ == "BaseAddressEntry":
            base = e.base_address
        else:
            add = 0 if getattr(e, "is_absolute", False) else base
            out.append((e.begin_offset + add, e.end_offset + add))
    return out


def load_image(path: str, want_exec: bool = False) -> Image:
    path = os.path.abspath(path)
    try:
        st = os.stat(path)
    except OSError as e:
        raise LoadError(f"cannot open {path}: {e.strerror}") from e
    img = _load_cached(path, st.st_mtime_ns, st.st_size)
    if want_exec and not img.entry:
        raise LoadError(f"{path} is a shared library, not an executable")
    return img


@lru_cache(maxsize=64)
def _load_cached(path: str, _mtime: int, _size: int) -> Image:
    with open(path, "rb") as fh:
        raw = fh.read()
        fh.seek(0)
        if raw[:4] != b"\x7fELF":
            raise LoadError(f"{path} is not an ELF file")
        try:
            return _parse(path, raw, ELFFile(fh))
        except LoadError:
            raise
        except Exception as e:  # pyelftools trusts sizes and offsets in the file
            raise LoadError(f"{path}: malformed ELF ({type(e).__name__}: {e})") from e


def _parse(path: str, raw: bytes, elf: ELFFile) -> Image:
    machine = elf["e_machine"]
    if machine not in ARCH or elf.elfclass != 64:
        raise LoadError(f"{path}: {machine} is not supported "
                        "(QNX 8.0 targets x86_64 and AArch64 only)")
    if elf["e_type"] not in ("ET_DYN", "ET_EXEC"):
        raise LoadError(f"{path}: {elf['e_type']} is not a linked program; link it first")
    segments, interp, note, stack = [], "", False, 0
    for s in elf.iter_segments():
        t = s["p_type"]
        if t == "PT_LOAD":
            if s["p_offset"] + s["p_filesz"] > len(raw) or s["p_memsz"] > MAX_IMAGE or (
                    s["p_vaddr"] > 1 << 47) or s["p_filesz"] > s["p_memsz"]:
                raise LoadError(f"{path}: malformed ELF (segment outside the file)")
            segments.append(Segment(s["p_vaddr"], s["p_memsz"], s.data(), s["p_flags"]))
        elif t == "PT_INTERP":
            interp = s.get_interp_name()
        elif t == "PT_GNU_STACK":
            stack = s["p_memsz"]
        elif t == "PT_NOTE":
            for n in s.iter_notes():
                note |= n["n_name"] == "QNX"
        elif t == "PT_TLS" and s["p_memsz"]:
            raise LoadError(f"{path}: ELF thread-local storage is not supported yet")
    if not segments:
        raise LoadError(f"{path}: no loadable segments")
    dyn = elf.get_section_by_name(".dynamic")
    needed, tags = [], {}
    if dyn is not None:
        for t in dyn.iter_tags():
            if t.entry.d_tag == "DT_NEEDED":
                needed.append(t.needed)
            else:
                tags[t.entry.d_tag] = t.entry.d_val
    kinds = _RELOCS[machine]
    relocs, imports = [], {}
    for sec in elf.iter_sections():
        if not isinstance(sec, RelocationSection) or not sec["sh_flags"] & 2:
            continue
        symtab = elf.get_section(sec["sh_link"]) if sec["sh_link"] else None
        for r in sec.iter_relocations():
            kind = kinds.get(r["r_info_type"])
            if kind is None:
                raise LoadError(f"{path}: relocation type {r['r_info_type']} is not supported")
            name, size = "", 0
            if r["r_info_sym"] and symtab is not None:
                sym = symtab.get_symbol(r["r_info_sym"])
                name, size = sym.name, sym["st_size"]
                if sym["st_shndx"] == "SHN_UNDEF":
                    typ = sym["st_info"]["type"].replace("STT_", "")
                    if kind == "jump":
                        typ = "FUNC"
                    if imports.get(name) != "FUNC":
                        imports[name] = typ
            relocs.append(Reloc(r["r_offset"], kind, name, r["r_addend"], size))
    exports, funcs, objs = {}, [], []
    for secname in (".dynsym", ".symtab"):
        sec = elf.get_section_by_name(secname)
        if sec is None:
            continue
        for sym in sec.iter_symbols():
            if sym["st_shndx"] == "SHN_UNDEF" or not sym.name:
                continue
            if secname == ".dynsym" and sym["st_info"]["bind"] != "STB_LOCAL":
                exports[sym.name] = sym["st_value"]
            if sym["st_info"]["type"] == "STT_FUNC":
                funcs.append((sym["st_value"], sym["st_size"], sym.name))
            elif sym["st_info"]["type"] == "STT_OBJECT" and sym["st_size"]:
                objs.append((sym["st_value"], sym["st_size"], sym.name))
    return Image(
        path=path, arch=ARCH[machine], entry=elf["e_entry"], pie=elf["e_type"] == "ET_DYN",
        segments=segments, relocs=relocs, exports=exports, needed=needed, interp=interp,
        qnx_note=note, stack_size=stack,
        init_array=(tags.get("DT_INIT_ARRAY", 0), tags.get("DT_INIT_ARRAYSZ", 0)),
        fini_array=(tags.get("DT_FINI_ARRAY", 0), tags.get("DT_FINI_ARRAYSZ", 0)),
        init=tags.get("DT_INIT", 0), sha256=hashlib.sha256(raw).hexdigest(),
        imports=imports, functions=sorted(set(funcs)), objects=sorted(set(objs)))


def is_qnx(img: Image) -> bool:
    return img.qnx_note or img.interp in QNX_INTERP
