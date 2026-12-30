"""AM335x PRU-ICSS target profile.

Silicon: a BeagleBone Black (AM335x, PRU-ICSS at 200 MHz), Linux remoteproc,
firmware built with clpru -v3. Every sequence ran 3 times on PRU0 (and on PRU1
where marked) with identical words each time. The CTRL sequences are the same
ones measured on an AM62x for tests/test_pru_ctrl_counter_enable.py and gave
the same words on both devices.

Constant table: TI PRU Software Support Package, AM335x_PRU.cmd.
"""

from pathlib import Path

import pytest

from core.device_capabilities import get_device_capabilities
from core.pru_core import PRUCore
from mem.constant_table import ConstantTable
from mem.memory_bus import MemoryBus
from pru_io.io_port import IOPort
from simulator import Simulator
from xfr.xfr_bus import XFRBus

ROOT = Path(__file__).resolve().parents[1]
AM335X = str(ROOT / "config" / "memory_am335x.cfg")
AM62X = str(ROOT / "config" / "memory_am62x.cfg")
CTRL = {"pru0": 0x22000, "pru1": 0x24000}


def _sim(core, body, config=AM335X):
    """Run *body* with r28 = own CTRL, r29 = 0 and the counter on."""
    sim = Simulator(config)
    lines = [f"ldi32 r28, {CTRL[core]}", "ldi r29, 0",
             "lbbo &r27, r28, 0, 4", "set r27, r27, 3", "sbbo &r27, r28, 0, 4",
             *body, "halt"]
    assert sim.load(core, "\n".join(lines)) == []
    sim.step(core, 20_000)
    return sim


def _run(core, body, results, config=AM335X):
    sim = _sim(core, body, config)
    assert sim.cores[core].fault is None
    assert sim.cores[core].halted
    return [sim.registers(core)[r] for r in results]


def _read(reg):
    return f"lbbo &r{reg}, r28, 12, 4"


def _delta(access, setup=(), config=AM335X):
    """CYCLE read, *access*, CYCLE read: the delta includes one 4-cycle read.
    The reads land in r20/r21, clear of the r2-r17 the accesses load."""
    before, after = _run("pru0", [*setup, _read(20), *access, _read(21)], [20, 21], config)
    return after - before


# ---- profile -------------------------------------------------------------

def test_am335x_capabilities():
    caps = get_device_capabilities("AM335x")
    assert caps.core_version == "V3"
    assert caps.broadside_ids == frozenset({0, 10, 11, 12, 14})
    assert not (caps.rtu or caps.tx_pru or caps.icssg_pwm)
    assert set(Simulator(AM335X).cores) == {"pru0", "pru1"}


# AM335x_PRU.cmd CREGISTER assignments; C10, C11 and C22 are the same on both
# cores (no per-core entries as on ICSSG/ICSS-M).
@pytest.mark.parametrize("core", ["pru0", "pru1"])
@pytest.mark.parametrize("entry,address", [
    (0, 0x00020000), (3, 0x00030000), (4, 0x00026000), (7, 0x00028000),
    (10, 0x48318000), (11, 0x48022000), (21, 0x00032400), (22, 0x480C8000),
    (1, 0x48040000), (9, 0x4A100000), (14, 0x481CC000), (23, 0x480CA000),
])
def test_am335x_constant_table(core, entry, address):
    sim = Simulator(AM335X)
    assert sim.cores[core].constant_table.resolve(entry) == address


def test_am335x_syscfg_read_modify_write_through_c4():
    body = ["lbco &r2, c4, 4, 4", "set r2, r2, 4", "sbco &r2, c4, 4, 4",
            "lbco &r3, c4, 4, 4", "clr r5, r3, 4", "sbco &r5, c4, 4, 4",
            "lbco &r4, c4, 4, 4"]
    r3, r4 = _run("pru0", body, [3, 4])
    assert r3 & 0x10 and not r4 & 0x10


# C29-C31 on AM335x: TPCC, L3 OCMC and DDR bases (BeagleBone Black: an LBCO
# through each returned the words an LBBO from base | pointer << 8 returned).
@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_am335x_c29_c31_bases(core):
    sim = Simulator(AM335X)
    sim.ctrl_write(core, 2, 0x00120100)          # CTPPR0: C28 0x0100, C29 0x0012
    sim.ctrl_write(core, 3, 0x00803000)          # CTPPR1: C30 0x3000, C31 0x0080
    table = sim.cores[core].constant_table
    assert [table.resolve(n) for n in (28, 29, 30, 31)] == [
        0x10000, 0x49001200, 0x40300000, 0x80008000]


def test_am335x_lbco_c31_reaches_ddr():
    body = ["ldi32 r24, 0x80008000", "ldi32 r2, 0x5EED1234", "sbbo &r2, r24, 0, 4",
            "ldi32 r2, 0x00803000", "sbbo &r2, r28, 0x2C, 4",
            "lbco &r3, c31, 0, 4"]
    assert _run("pru0", body, [3]) == [0x5EED1234]


@pytest.mark.parametrize("entry,address", [(29, 0x49000000), (30, 0x40300000)])
def test_am335x_c29_c30_point_off_chip(entry, address):
    sim = _sim("pru0", ["ldi32 r2, 0x00003000", "sbbo &r2, r28, 0x2C, 4",
                        f"lbco &r3, c{entry}, 0, 4"])
    assert sim.cores["pru0"].fault["address"] == address


@pytest.mark.parametrize("address", [
    0x2E000,   # IEP: AM335x layout differs from the modelled ICSSG/ICS-M IEP
    0x26044,   # past PIN_MX: the ICS-M sigma-delta block is not on AM335x
    0x260E0,   # ICS-M Peripheral Interface
    0x04000,   # ICSSG RTU_PRU0 IRAM: not mapped (holes were not measured)
    0x44E07000,  # GPIO0: L4 targets are not modelled
])
def test_am335x_unmodelled_blocks_fault(address):
    sim = _sim("pru0", [f"ldi32 r24, {address}", "lbbo &r2, r24, 0, 4"])
    assert sim.cores["pru0"].fault is not None
    assert sim.cores["pru0"].fault["address"] == address



# The plain CFG storage stops short of the GPCFG and IEPCLK models, so a burst
# that would run from it into one of them is refused instead of reading stale
# storage; each register on its own still works. Bus reads, so this model
# check is not one of the silicon cases.
@pytest.mark.parametrize("address,length,refused", [
    (0x26004, 8, True),    # SYSCFG into GPCFG0
    (0x2602C, 8, True),    # plain storage into IEPCLK
    (0x26004, 4, False),   # SYSCFG
    (0x26008, 8, False),   # GPCFG0 and GPCFG1
    (0x26030, 4, False),   # IEPCLK
    (0x26030, 8, True),    # IEPCLK into SPP
    (0x26034, 8, True),    # SPP into plain storage
    (0x26034, 4, False),   # SPP
])
def test_am335x_cfg_burst_into_register_model_is_refused(address, length, refused):
    sim = Simulator(AM335X)
    if refused:
        with pytest.raises(ValueError):
            sim.memory.read(address, length)
    else:
        sim.memory.read(address, length)

# ---- CTRL: identical to the AM62x words -------------------------------------

@pytest.mark.parametrize("middle,delta", [
    ([], 4),
    (["lbbo &r26, r29, 0x10, 4"], 7),
])
def test_am335x_cycle_read_cost(middle, delta):
    assert _delta(middle) == delta


@pytest.mark.parametrize("middle,delta", [
    (["sbbo &r26, r28, 8, 4"], 7),
    (["sbbo &r26, r28, 8, 4"] * 2, 10),
    (["sbbo &r26, r28, 8, 4"] * 3, 13),
    (["sbbo &r26, r28, 8, 4", "nop", "sbbo &r26, r28, 8, 4"], 11),
    (["sbbo &r26, r25, 0, 4"], 6),
    (["sbbo &r26, r25, 0, 4", "sbbo &r26, r25, 4, 4"], 8),
])
def test_am335x_store_cost(middle, delta):
    assert _delta(middle, ["lbbo &r26, r28, 8, 4", "ldi r25, 0x100"]) == delta


def test_am335x_cycle_write_clears_then_counter_enable_holds_and_resumes():
    body = [
        "ldi32 r27, 0x1000", "sbbo &r27, r28, 12, 4", _read(2),
        *["nop"] * 20, _read(3),
        "lbbo &r27, r28, 0, 4", "clr r27, r27, 3", "sbbo &r27, r28, 0, 4",
        _read(4), *["nop"] * 20, _read(5),
        "set r27, r27, 3", "sbbo &r27, r28, 0, 4", *["nop"] * 20, _read(6),
    ]
    assert _run("pru0", body, [2, 3, 4, 5, 6]) == [2, 26, 36, 36, 58]


@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_am335x_gate_edges_and_partial_writes(core):
    body = [
        "lbbo &r26, r28, 0, 4", "clr r26, r26, 3", "set r27, r26, 3",
        "sbbo &r26, r28, 0, 4", "ldi r20, 0x55", "sbbo &r20, r28, 13, 1",
        _read(2), "sbbo &r27, r28, 0, 4", _read(3),
        *["nop"] * 15, "sbbo &r20, r28, 12, 1", _read(4),
        "sbbo &r26, r28, 0, 4", "sbbo &r27, r28, 0, 4", "nop", "nop", "nop",
        _read(5),
        "sbbo &r27, r28, 0, 4", "sbbo &r26, r28, 0, 4", "nop", "nop", "nop",
        _read(6), _read(7),
    ]
    assert _run(core, body, [2, 3, 4, 5, 6, 7]) == [0, 2, 2, 12, 20, 20]


# CTBIR0 and CTPPR0 (constant-table overlay): the same words as on AM62x.
# r4..r7 hold CTBIR0, CTBIR1, CTPPR0, CTPPR1, so each store writes back the
# register's own value.
@pytest.mark.parametrize("middle,delta", [
    (["sbbo &r6, r28, 0x28, 4"], 7),
    (["sbbo &r6, r28, 0x28, 4"] * 2, 10),
    (["sbbo &r4, r28, 0x20, 4"], 7),
    (["lbbo &r8, r28, 0x28, 4"], 8),
], ids=["ctppr0-store", "ctppr0-store-x2", "ctbir0-store", "ctppr0-read"])
def test_am335x_constant_table_register_cost(middle, delta):
    assert _delta(middle, ["lbbo &r4, r28, 0x20, 16"]) == delta


# CTRL bursts: each word after the first adds 2 cycles, loads and stores
# alike (PRU0, 3 runs; the same words as on AM62x). Stores write back r4..r7.
@pytest.mark.parametrize("access,cost", [
    ("lbbo &r8, r28, 0x20, 4", 4), ("lbbo &r8, r28, 0x20, 8", 6),
    ("lbbo &r8, r28, 0x20, 12", 8), ("lbbo &r8, r28, 0x20, 16", 10),
    ("lbbo &r8, r28, 0, 8", 6), ("lbbo &r8, r28, 0, 16", 10),
    ("lbbo &r8, r28, 0, 32", 18), ("lbbo &r8.w0, r28, 0x0c, 2", 4),
    ("sbbo &r6, r28, 0x28, 4", 3), ("sbbo &r6, r28, 0x28, 8", 5),
    ("sbbo &r5, r28, 0x24, 12", 7), ("sbbo &r4, r28, 0x20, 16", 9),
])
def test_am335x_ctrl_burst_cost(access, cost):
    assert _delta([access], ["lbbo &r4, r28, 0x20, 16"]) - 4 == cost


# A burst reads its words 2 cycles apart: CYCLE as word k of a load (r8 + k)
# reads 4 (the r2 CYCLE read) + 2k after r2. PRU0, 3 runs.
@pytest.mark.parametrize("access,word", [
    ("lbbo &r8, r28, 0x0c, 4", 0), ("lbbo &r8, r28, 0x08, 8", 1),
    ("lbbo &r8, r28, 0x04, 12", 2), ("lbbo &r8, r28, 0, 16", 3),
    ("lbbo &r8, r28, 0, 32", 3),
])
def test_am335x_ctrl_burst_samples_cycle_per_word(access, word):
    r2, cycle = _run("pru0", ["lbbo &r4, r28, 0x20, 16", _read(2), access, _read(3)],
                     [2, 8 + word])
    assert cycle - r2 == 4 + 2 * word


# ---- memory costs (delta = access cost + the 4-cycle CYCLE read) ------------

@pytest.mark.parametrize("access,delta", [
    ("lbbo &r2, r24, 0, 4", 7), ("lbbo &r2, r24, 0, 16", 10),
    ("lbbo &r2, r24, 0, 32", 14), ("lbbo &r2, r24, 0, 64", 22),
    ("sbbo &r2, r24, 0, 32", 13),
])
@pytest.mark.parametrize("base", [0x100, 0x2100, 0x10000],
                         ids=["own-dram", "other-dram", "shared"])
def test_am335x_local_ram_costs(access, delta, base):
    if base == 0x2100 and access.startswith(("sbbo", "lbbo &r2, r24, 0, 16",
                                             "lbbo &r2, r24, 0, 64")):
        pytest.skip("not measured for the other core's data RAM")
    assert _delta([access], [f"ldi32 r24, {base}"]) == delta


def test_am335x_cfg_costs():
    assert _delta(["lbco &r2, c4, 4, 4"]) == 7
    assert _delta(["sbco &r2, c4, 4, 4"], ["lbco &r2, c4, 4, 4"]) == 6


# An isolated DDR read, the first of the run (an idle board): the commonest
# cost in 10 runs per size; see memory_am335x.cfg for the spread and for
# back-to-back reads, which the model does not reproduce.
@pytest.mark.parametrize("size,delta", [(4, 52), (32, 59), (64, 67)])
def test_am335x_ddr_read_isolated(size, delta):
    setup = ["lbco &r26, c4, 4, 4", "clr r26, r26, 4", "sbco &r26, c4, 4, 4",
             "ldi32 r24, 0x80000000"]
    assert _delta([f"lbbo &r2, r24, 0, {size}"], setup) == delta


# A misaligned store spanning two words: no extra cycle on AM335x, one on
# AM62x (measured on both; the AM62x preset carries AM261x's penalty).
_MISALIGNED = ["sbbo &r2, r24, 0, 4", "sbbo &r2, r24, 0, 8", "sbbo &r2, r24, 2, 8",
               "sbbo &r2, r24, 1, 4", "sbbo &r2, r24, 1, 2", "sbbo &r2, r23, 2, 8",
               "sbbo &r2, r23, 0, 8", "lbbo &r2, r24, 2, 8"]


@pytest.mark.parametrize("config,words", [
    (AM335X, [6, 7, 8, 7, 6, 8, 7, 9]),
    (AM62X, [6, 7, 9, 8, 6, 9, 7, 9]),
], ids=["am335x", "am62x"])
def test_misaligned_store_cost(config, words):
    setup = ["ldi r24, 0x100", "ldi32 r23, 0x10000"]
    assert [_delta([access], setup, config) for access in _MISALIGNED] == words


# ---- accelerators -----------------------------------------------------------

def test_am335x_mac_multiply():
    body = ["ldi r25, 0", "xout 0, &r25, 1", "ldi r28, 1234", "ldi r29, 5678",
            "nop", "nop", "xin 0, &r26, 4"]
    assert _run("pru0", body, [26]) == [1234 * 5678]


@pytest.mark.parametrize("bank", [10, 11, 12])
def test_am335x_scratchpad_banks(bank):
    body = [f"ldi32 r2, {0x5A5A0000 | bank}", f"xout {bank}, &r2, 4",
            "ldi r2, 0", f"xin {bank}, &r2, 4"]
    assert _run("pru0", body, [2]) == [0x5A5A0000 | bank]


# SPP bit 1 (XFR_SHIFT_EN) set from firmware shifts scratchpad transfers by
# R0[4:0] registers; clearing it goes back to unshifted slots. Measured with
# probes/scratchpad.asm, which restores SPP; this program leaves the bit set
# on a board, so the host write that resets SPP keeps it out of the silicon
# set.
def test_am335x_spp_xfr_shift_en_from_firmware():
    sim = Simulator(AM335X)
    sim.memory.write(0x26034, bytes(4))
    body = ["ldi r2, 2", "sbco &r2, c4, 0x34, 4",          # XFR_SHIFT_EN on
            "lbco &r3, c4, 0x34, 4",
            "ldi r0, 4", "ldi32 r5, 0xA5A55A5A", "xout 10, &r5, 4",   # slot 9
            "ldi r2, 0", "sbco &r2, c4, 0x34, 4",          # off again
            "lbco &r4, c4, 0x34, 4",
            "xin 10, &r9, 4", "xin 10, &r5, 4", "halt"]
    assert sim.load("pru0", "\n".join(body)) == []
    sim.step("pru0", 1_000)
    assert sim.cores["pru0"].halted and sim.cores["pru0"].fault is None
    regs = sim.registers("pru0")
    assert (regs[3], regs[4]) == (2, 0)
    assert regs[9] == 0xA5A55A5A        # landed in slot 5 + 4
    assert regs[5] == 0                 # slot 5 itself untouched
    assert sim.xfr.xfr_shift_en is False


def test_am335x_has_no_crc_and_id_1_reads_zero():
    body = ["ldi32 r2, 0x12345678", "xout 1, &r2, 4",
            "ldi32 r2, 0xDEADBEEF", "xin 1, &r2, 4"]
    sim = _sim("pru0", body)
    assert sim.cores["pru0"].fault is None
    assert sim.registers("pru0")[2] == 0
    assert 1 in sim.cores["pru0"].unsupported_xfr


def test_am335x_commented_target_selects_its_constants(tmp_path):
    """An inline comment on the target line must not change the constant
    table: the file and the C29-C31 bases follow the same target as the cores."""
    import re
    import shutil
    text = (ROOT / "config" / "memory_am335x.cfg").read_text()
    text, n = re.subn(r"(?m)^target\s*=\s*AM335x\s*$", "target = AM335x  # board profile", text)
    assert n == 1
    (tmp_path / "memory_am335x.cfg").write_text(text)
    shutil.copy(ROOT / "config" / "constants_am335x.cfg", tmp_path)
    stock, commented = Simulator(AM335X), Simulator(str(tmp_path / "memory_am335x.cfg"))
    assert commented.target == "AM335x"
    for core in ("pru0", "pru1"):
        for sim in (stock, commented):
            sim.ctrl_write(core, 2, 0x00120100)
            sim.ctrl_write(core, 3, 0x00803000)
        want = [stock.cores[core].constant_table.resolve(n) for n in range(32)]
        assert [commented.cores[core].constant_table.resolve(n) for n in range(32)] == want
        assert want[29:] == [0x49001200, 0x40300000, 0x80008000]


# AM335x has no sigma-delta or Peripheral Interface: a GPCFG mux value of 1
# or 3 and R30 bit 25 must leave R31 reading GPI, and the dashboard on GPIO.
# On AM62x the same writes select those models (the control). Host-side
# writes, so this model check is not one of the silicon cases.
@pytest.mark.parametrize("mux", [1, 3])
@pytest.mark.parametrize("config,gpi", [(AM335X, True), (AM62X, False)],
                         ids=["am335x", "am62x"])
def test_am335x_r31_stays_gpio_without_sd_or_perif(config, gpi, mux):
    from core.peripheral_view import io_mode
    sim = Simulator(config)
    port = sim.cores["pru0"].io_port
    port.set_gpi_pin(3, True)
    sim.memory.write(0x26008, (mux << 26).to_bytes(4, "little"))
    port.write_r30(1 << 25)
    assert (port.read_r31() == 1 << 3) == gpi
    assert (io_mode(sim, "pru0") == "gpio") == gpi


# AM335x CTBIR block indexes are four bits: a BeagleBone Black read index 0x08
# and 0x18 through C24 at the same address (0x800 + offset), index 0x10 at
# offset 0, and C25 index 0x10 at 0x2000 (probes/ctbir_index.asm). The other
# targets keep the model's eight bits (the control; not checked here).
@pytest.mark.parametrize("config,c24,c25", [
    (AM335X, [0x800, 0x000, 0x800], 0x2000),
    (AM62X, [0x800, 0x1000, 0x1800], 0x3000),
], ids=["am335x", "am62x"])
def test_ctbir_block_index_width(config, c24, c25):
    sim = Simulator(config)
    table = sim.cores["pru0"].constant_table
    got = []
    for index in (0x08, 0x10, 0x18):
        sim.ctrl_write("pru0", 0, index | index << 16)
        got.append(table.resolve(24))
        if index == 0x10:
            assert table.resolve(25) == c25
    assert got == c24


# A core built without a table gets its target's C24-C31 rules, and a table
# passed in is kept as it is.
@pytest.mark.parametrize("target,want", [
    ("AM335x", [0x000, 0x2800, 0x49001200, 0x40300000, 0x80008000]),
    ("am62x", [0x1000, 0x3800, 0xD0001200, 0xE0300000, 0xF0008000]),
])
def test_bare_core_uses_its_targets_constant_table(target, want):
    core = PRUCore("PRU0", MemoryBus(), XFRBus(), IOPort(), target=target)
    for reg, value in ((0, 0x00180010), (2, 0x00120100), (3, 0x00803000)):
        core.constant_table.write_ctrl(reg, value)
    assert [core.constant_table.resolve(n) for n in (24, 25, 29, 30, 31)] == want
    own = ConstantTable()
    assert PRUCore("PRU0", MemoryBus(), XFRBus(), IOPort(), own,
                   target=target).constant_table is own


# The same through LBCO. CTBIR0 and the RAM words are written from the host,
# so this is not a silicon case; probes/ctbir_index.asm ran it on the board.
def test_am335x_lbco_c24_uses_four_index_bits():
    sim = Simulator(AM335X)
    sim.memory.write(0x0080, (0x11111111).to_bytes(4, "little"))
    sim.memory.write(0x1080, (0x22222222).to_bytes(4, "little"))
    sim.ctrl_write("pru0", 0, 0x10)
    assert sim.load("pru0", "lbco &r3, c24, 0x80, 4\nhalt") == []
    sim.step("pru0", 10)
    assert sim.registers("pru0")[3] == 0x11111111


# A preset copied without its constants file never takes another target's
# table: with only a constants_am243x.cfg beside it, AM335x gets the empty
# table (as a config with no constants file always has), not AM243x's C1.
def test_am335x_preset_copied_alone_does_not_take_am243x_constants(tmp_path):
    cfg = tmp_path / "memory_am335x.cfg"
    cfg.write_text(Path(AM335X).read_text())
    (tmp_path / "constants_am243x.cfg").write_text(
        (ROOT / "config" / "constants_am243x.cfg").read_text())
    sim = Simulator(str(cfg))
    assert sim.cores["pru0"].constant_table.resolve(1) == 0


def test_mcp_peripherals_report_no_iep_timer_on_am335x():
    # The IEP registers are unmapped on AM335x, so the MCP tool reports no
    # timer state; the IEP clock, which IEPCLK still selects, is reported.
    from mcp_server.server import PRUSimulatorMCP
    iep = PRUSimulatorMCP(config_path=AM335X).pru_peripherals()["iep"]
    assert iep["registers"] is False
    assert iep["count"] is iep["global_cfg"] is iep["compare"] is iep["capture"] is None
    assert iep["clock_mhz"] > 0
    other = PRUSimulatorMCP(config_path=str(ROOT / "config" / "memory_am62x.cfg"))
    assert other.pru_peripherals()["iep"]["registers"] is True
    assert len(other.pru_peripherals()["iep"]["compare"]) > 0


# XCHG on a scratchpad bank returns the slot's old value and leaves the slot
# as it was (BeagleBone Black, probes/scratchpad.asm, 3 runs): it acts as XIN.
# AM243x keeps the swap.
@pytest.mark.parametrize("bank", [10, 11, 12])
def test_am335x_scratchpad_xchg_reads_without_writing(bank):
    body = ["ldi32 r2, 0x11111111", f"xout {bank}, &r2, 4",
            "ldi32 r2, 0x22222222", f"xchg {bank}, &r2, 4", "mov r10, r2",
            "ldi r2, 0", f"xin {bank}, &r2, 4", "mov r11, r2"]
    assert _run("pru0", body, [10, 11]) == [0x11111111, 0x11111111]


def test_scratchpad_xchg_still_swaps_on_am243x():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    body = ["ldi32 r2, 0x11111111", "xout 10, &r2, 4",
            "ldi32 r2, 0x22222222", "xchg 10, &r2, 4", "mov r10, r2",
            "ldi r2, 0", "xin 10, &r2, 4", "halt"]
    assert sim.load("pru0", "\n".join(body)) == []
    sim.step("pru0", 100)
    regs = sim.registers("pru0")
    assert (regs[10], regs[2]) == (0x11111111, 0x22222222)


# With the scratchpad shift on, the read-only XCHG keeps the operand's start
# byte like XIN does (#144's mapping). Slot k holds bytes k, k+0x40, k+0x80,
# k+0xC0; R0 = 4, so r5 maps to slot 9 and r25 to slot 29, wrapping to slot 0.
_SPAD_PATTERN = b"".join(bytes((k, k + 0x40, k + 0x80, k + 0xC0)) for k in range(30))


@pytest.mark.parametrize("op,words", [
    ("xchg 10, &r5.b1, 1", [0x44334911, 0x88776655]),
    ("xchg 10, &r25.b2, 4", [0xDD9D2211, 0x88774000]),
])
def test_am335x_shifted_xchg_keeps_the_start_byte(op, words):
    first = 25 if "r25" in op else 5
    sim = Simulator(AM335X)
    sim.xfr.xout(10, 0, _SPAD_PATTERN)
    sim.xfr.xfr_shift_en = True
    body = ["ldi r0, 4", f"ldi32 r{first}, 0x44332211",
            f"ldi32 r{first + 1}, 0x88776655", op, "halt"]
    assert sim.load("pru0", "\n".join(body)) == []
    sim.step("pru0", 100)
    assert sim.cores["pru0"].halted and sim.cores["pru0"].fault is None
    regs = sim.registers("pru0")
    assert [regs[first], regs[first + 1]] == words
    assert sim.xfr.xin(10, 0, 120) == _SPAD_PATTERN
