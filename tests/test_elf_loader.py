"""Regression tests for core/elf_loader.py.

RND-18 / A1: load_elf() used to extract only the .data section and silently
drop every other initialized, allocated section — most importantly .rodata,
which holds const lookup tables. Firmware that indexed one read whatever DMEM
already contained instead of the table, which surfaces as a wrong decode in
the code under test rather than as the loader gap it actually is. Nothing
gone unnoticed for as long as every firmware under test happened to have no
lookup tables to expose it.

These tests build a small synthetic PRU ELF32 object by hand (section headers
only — load_elf never reads program headers) so the defect and its fix can be
demonstrated without depending on a real toolchain or a specific firmware
image.
"""

import os
import shutil
import struct

import pytest

from core.elf_loader import load_elf, EM_TI_PRU, SHT_NOBITS
from simulator import Simulator

SHT_PROGBITS = 1
SHT_STRTAB = 3
# Defined locally rather than imported from core.elf_loader: that constant is
# part of the fix itself, and importing it would turn "fix reverted" into an
# ImportError instead of the assertion failure the revert should produce.
SHF_ALLOC = 0x2


def _build_pru_elf(sections):
    """Build a minimal, valid ELF32-LE PRU object file.

    *sections* is a list of (name, sh_type, sh_flags, addr, data) tuples for
    the sections beyond the mandatory NULL section and the shstrtab this
    helper adds itself. Program headers are omitted entirely: load_elf() only
    ever reads the section header table.
    """
    HEADER_SIZE = 52
    SHDR_SIZE = 40

    # Build .shstrtab up front so every section can record its name offset.
    shstrtab = b"\x00"
    name_offsets = {}
    for name, *_rest in sections:
        name_offsets[name] = len(shstrtab)
        shstrtab += name.encode("ascii") + b"\x00"
    shstrtab_name_off = len(shstrtab)
    shstrtab += b".shstrtab\x00"

    all_sections = [("", 0, 0, 0, 0, b"")]  # NULL section
    for name, sh_type, sh_flags, addr, data in sections:
        all_sections.append((name, sh_type, sh_flags, addr, name_offsets[name], data))
    all_sections.append((".shstrtab", SHT_STRTAB, 0, 0, shstrtab_name_off, shstrtab))
    shstrndx = len(all_sections) - 1

    # Lay out section payloads immediately after the ELF header.
    body = b""
    offsets = []
    cursor = HEADER_SIZE
    for _name, sh_type, _flags, _addr, _name_off, data in all_sections:
        if sh_type == SHT_NOBITS:
            offsets.append(cursor)
            continue
        offsets.append(cursor)
        body += data
        cursor += len(data)

    shoff = HEADER_SIZE + len(body)

    shdrs = b""
    for (name, sh_type, sh_flags, addr, name_off, data), off in zip(all_sections, offsets):
        size = len(data)
        shdrs += struct.pack(
            "<IIIIIIIIII",
            name_off,      # sh_name
            sh_type,       # sh_type
            sh_flags,      # sh_flags
            addr,          # sh_addr
            off,           # sh_offset
            size,          # sh_size
            0,             # sh_link
            0,             # sh_info
            1,             # sh_addralign
            0,             # sh_entsize
        )

    e_ident = b"\x7fELF" + bytes([1, 1, 1]) + b"\x00" * 9
    header = e_ident
    header += struct.pack("<HH", 2, EM_TI_PRU)          # e_type, e_machine
    header += struct.pack("<I", 1)                       # e_version
    header += struct.pack("<I", 0)                       # e_entry
    header += struct.pack("<I", 0)                       # e_phoff (unused)
    header += struct.pack("<I", shoff)                    # e_shoff
    header += struct.pack("<I", 0)                       # e_flags
    header += struct.pack("<H", HEADER_SIZE)              # e_ehsize
    header += struct.pack("<HH", 0, 0)                    # e_phentsize, e_phnum
    header += struct.pack("<HHH", SHDR_SIZE, len(all_sections), shstrndx)
    assert len(header) == HEADER_SIZE

    return header + body + shdrs


RODATA_TABLE = bytes(range(16)) * 4  # 64 bytes, distinctive non-zero pattern
DATA_BYTES = b"\xAA\xBB\xCC\xDD"


def _elf_with_rodata():
    text = struct.pack("<I", 0x00000000)  # single NOP-ish word, content irrelevant
    return _build_pru_elf([
        (".text", SHT_PROGBITS, SHF_ALLOC | 0x4, 0x0000, text),
        (".data", SHT_PROGBITS, SHF_ALLOC | 0x2, 0x0100, DATA_BYTES),
        (".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE),
    ])


def test_rodata_section_is_loaded():
    """The defect: load_elf() must not silently drop .rodata.

    Reverting the fix (restricting the loader to `.data` only) makes this
    fail with `AssertionError: assert [] == [...]` because data_sections
    comes back empty for the .rodata entry — see the commit message for the
    exact repro command and captured failure.
    """
    image = load_elf(_elf_with_rodata())
    sections_by_addr = dict(image.data_sections)
    assert 0x0200 in sections_by_addr, (
        f"expected a .rodata section loaded at 0x200, got addrs "
        f"{[hex(a) for a in sections_by_addr]}"
    )
    assert sections_by_addr[0x0200] == RODATA_TABLE


def test_data_section_still_loaded_via_legacy_fields():
    """The .data-only fields must keep working for existing callers."""
    image = load_elf(_elf_with_rodata())
    assert image.data_addr == 0x0100
    assert image.data_bytes == DATA_BYTES


def test_data_sections_covers_every_allocated_initialized_section():
    """General claim: ALL initialized+allocated non-text sections load, not
    a hardcoded allowlist of section names."""
    text = struct.pack("<I", 0)
    elf = _build_pru_elf([
        (".text", SHT_PROGBITS, SHF_ALLOC | 0x4, 0x0000, text),
        (".data", SHT_PROGBITS, SHF_ALLOC | 0x2, 0x0100, DATA_BYTES),
        (".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE),
        (".cinit", SHT_PROGBITS, SHF_ALLOC, 0x0300, b"\x01\x02\x03\x04"),
        # Not allocated: must NOT appear (e.g. debug/comment sections).
        (".comment", SHT_PROGBITS, 0, 0x0000, b"unallocated"),
        # NOBITS (.bss-like): has no file payload and must NOT appear.
        (".bss", SHT_NOBITS, SHF_ALLOC | 0x2, 0x0400, b""),
    ])
    image = load_elf(elf)
    addrs = sorted(a for a, _ in image.data_sections)
    assert addrs == [0x0100, 0x0200, 0x0300]


def test_text_sections_excluded_from_data_sections():
    text = struct.pack("<I", 0)
    elf = _build_pru_elf([
        (".text", SHT_PROGBITS, SHF_ALLOC | 0x4, 0x0000, text),
        (".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE),
    ])
    image = load_elf(elf)
    addrs = [a for a, _ in image.data_sections]
    assert 0x0000 not in addrs


# ---------------------------------------------------------------------------
# Simulator.load_elf: where the sections end up in memory
# ---------------------------------------------------------------------------

HALT_WORD = struct.pack("<I", 0x2A000000)  # halt; the code is not what is tested


CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")


def _sim():
    return Simulator(os.path.join(CONFIG_DIR, "memory_am243x.cfg"))


def _mem(sim, addr, length):
    return sim.memory.read(addr, length)[0]


def _data_elf(*sections):
    return _build_pru_elf([(".text", SHT_PROGBITS, SHF_ALLOC | 0x4, 0, HALT_WORD), *sections])


@pytest.mark.parametrize("core,own,other", [
    ("pru0", 0x0000, 0x2000), ("rtu0", 0x0000, 0x2000),
    ("pru1", 0x2000, 0x0000), ("rtu1", 0x2000, 0x0000),
])
def test_sections_go_to_the_data_ram_the_core_sees_at_zero(core, own, other):
    sim = _sim()
    elf = _data_elf((".data", SHT_PROGBITS, SHF_ALLOC | 0x1, 0x0100, DATA_BYTES),
                    (".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE),
                    (".cinit", SHT_PROGBITS, SHF_ALLOC, 0x0300, b"\x01\x02\x03\x04"))
    assert sim.load_elf(core, elf) == []
    assert _mem(sim, own + 0x100, 4) == DATA_BYTES
    assert _mem(sim, own + 0x200, 64) == RODATA_TABLE
    assert _mem(sim, own + 0x300, 4) == b"\x01\x02\x03\x04"
    assert _mem(sim, other, 0x2000) == bytes(0x2000)


def test_pru1_firmware_reads_its_own_table():
    """What the firmware sees: lbbo from the linked address returns the table."""
    sim = _sim()
    assert sim.load_elf("pru1", _data_elf((".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE))) == []
    assert sim.load("pru1", "ldi r1, 0x200\nlbbo &r2, r1, 4, 4\nhalt") == []
    sim.step("pru1", 2)
    assert sim.cores["pru1"].registers.regs[2] == struct.unpack("<I", RODATA_TABLE[4:8])[0]


def test_loading_pru1_leaves_pru0_data_alone():
    sim = _sim()
    table = (".data", SHT_PROGBITS, SHF_ALLOC | 0x1, 0x0100)
    assert sim.load_elf("pru0", _data_elf((*table, b"PRU0"))) == []
    assert sim.load_elf("pru1", _data_elf((*table, b"PRU1"))) == []
    assert _mem(sim, 0x0100, 4) == b"PRU0"
    assert _mem(sim, 0x2100, 4) == b"PRU1"


@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_section_in_the_other_data_ram_and_shared_ram(core):
    sim = _sim()
    shared = next(r.base_addr for r in sim.memory.regions if r.name == "ICSS_SHARED")
    assert sim.load_elf(core, _data_elf(
        (".peer", SHT_PROGBITS, SHF_ALLOC, 0x2010, b"peer"),
        (".shared", SHT_PROGBITS, SHF_ALLOC, shared + 0x20, b"shrd"))) == []
    assert _mem(sim, 0x2010 if core == "pru0" else 0x0010, 4) == b"peer"
    assert _mem(sim, shared + 0x20, 4) == b"shrd"


@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_section_across_both_data_rams_is_split(core):
    sim = _sim()
    assert sim.load_elf(core, _data_elf((".rodata", SHT_PROGBITS, SHF_ALLOC, 0x1FFC, b"lastnext"))) == []
    last, first = (0x1FFC, 0x2000) if core == "pru0" else (0x3FFC, 0x0000)
    assert _mem(sim, last, 4) == b"last"
    assert _mem(sim, first, 4) == b"next"


def test_unmapped_section_is_reported_and_nothing_is_written():
    sim = _sim()
    assert sim.load("pru0", "ldi r0, 1\nhalt") == []
    errors = sim.load_elf("pru0", _data_elf(
        (".data", SHT_PROGBITS, SHF_ALLOC | 0x1, 0x0100, DATA_BYTES),
        (".far", SHT_PROGBITS, SHF_ALLOC, 0xF0000000, b"lost")))
    assert len(errors) == 1 and "0xF0000000" in errors[0]
    assert _mem(sim, 0x0100, 4) == bytes(4)
    assert len(sim.cores["pru0"].instructions) == 2


@pytest.mark.parametrize("mode", ["", "icssg_only_blocks = strict\n"])
def test_section_in_a_block_the_device_does_not_have_is_reported(tmp_path, mode):
    """AM263x has no memory at 0x4000: the section must not be dropped, nor the load half done."""
    with open(os.path.join(CONFIG_DIR, "memory_am263x.cfg"), encoding="utf-8") as f:
        text = f.read()
    for name in os.listdir(CONFIG_DIR):
        if name.startswith("constants"):
            shutil.copy(os.path.join(CONFIG_DIR, name), tmp_path)
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text.replace("[device]\n", "[device]\n" + mode, 1), encoding="utf-8")
    sim = Simulator(str(cfg))
    errors = sim.load_elf("pru0", _data_elf(
        (".data", SHT_PROGBITS, SHF_ALLOC | 0x1, 0x0100, DATA_BYTES),
        (".far", SHT_PROGBITS, SHF_ALLOC, 0x3FFC, b"lastlost")))
    assert len(errors) == 1 and "0x00004000" in errors[0]
    assert _mem(sim, 0x0100, 4) == bytes(4)
    assert _mem(sim, 0x3FFC, 4) == bytes(4)


def _sim_with_regions(tmp_path, regions):
    text = "[device]\ntarget = AM243x\n"
    for name, base, size in regions:
        text += (f"[{name}]\nbase = 0x{base:X}\nsize = 0x{size:X}\n"
                 "read_latency = 2\nwrite_latency = 1\njitter = 0\n")
    (tmp_path / "memory.cfg").write_text(text, encoding="utf-8")
    return Simulator(str(tmp_path / "memory.cfg"))


def test_split_follows_the_address_mapping_not_only_the_region_size(tmp_path):
    sim = _sim_with_regions(tmp_path, [("DRAM0", 0, 0x2000), ("DRAM1", 0x2000, 0x3000)])
    assert sim.load_elf("pru1", _data_elf((".rodata", SHT_PROGBITS, SHF_ALLOC, 0x1FFC, b"lastnext"))) == []
    assert _mem(sim, 0x3FFC, 4) == b"last"
    assert _mem(sim, 0x0000, 4) == b"next"


def test_section_that_runs_into_a_nested_region_is_split(tmp_path):
    sim = _sim_with_regions(tmp_path, [("DRAM0", 0, 0x2000), ("DRAM1", 0x2000, 0x2000),
                                       ("BIG", 0x70000000, 0x1000), ("INNER", 0x70000100, 0x100)])
    assert sim.load_elf("pru0", _data_elf((".far", SHT_PROGBITS, SHF_ALLOC, 0x700000FC, b"outrinnr"))) == []
    assert _mem(sim, 0x700000FC, 4) == b"outr"
    assert _mem(sim, 0x70000100, 4) == b"innr"


def test_truncated_data_section_is_reported_and_nothing_is_written():
    sim = _sim()
    elf = bytearray(_data_elf((".data", SHT_PROGBITS, SHF_ALLOC | 0x1, 0x0100, DATA_BYTES),
                              (".rodata", SHT_PROGBITS, SHF_ALLOC, 0x0200, RODATA_TABLE)))
    shoff, shentsize = struct.unpack_from("<I", elf, 32)[0], struct.unpack_from("<H", elf, 46)[0]
    for i in range(struct.unpack_from("<H", elf, 48)[0]):
        if struct.unpack_from("<I", elf, shoff + i * shentsize + 12)[0] == 0x0200:
            struct.pack_into("<I", elf, shoff + i * shentsize + 20, len(elf))
    errors = sim.load_elf("pru0", bytes(elf))
    assert len(errors) == 1 and ".rodata" in errors[0]
    assert _mem(sim, 0x0100, 4) == bytes(4)


def test_executable_section_with_another_name_is_not_data():
    sim = _sim()
    assert sim.load_elf("pru0", _data_elf(
        ("fastcode", SHT_PROGBITS, SHF_ALLOC | 0x4, 0x0040, b"CODE"))) == []
    assert _mem(sim, 0x0040, 4) == bytes(4)
