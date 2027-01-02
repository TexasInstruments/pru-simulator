"""Tests for TX_PRU0 and TX_PRU1 cores on ICSSG targets (AM243x/AM64x)."""

from __future__ import annotations

import copy
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.pru_core import PRUCore, UnsupportedXFRError
from mcp_server.server import PRUSimulatorMCP
from mem.memory_bus import MemoryBus
from mem.regions import MemoryRegion
from pru_io.device_model import PUSH_PULL, DeviceModel
from pru_io.io_port import IOPort
from simulator import Simulator
from tools import headless_runner
from ui import server as srv
from xfr.xfr_bus import IPC_SPAD, SPAD_BANK0, SPAD_BANK1, SPAD_BANK2, XFRBus


class _DummyDevice(DeviceModel):
    name = "dummy"
    nets = {0: PUSH_PULL}

    def tick(self, cycle, bus):
        return 0, 0


def _run_until_halt(sim: Simulator, core: str, max_steps: int = 500) -> None:
    pru = sim.cores[core]
    for _ in range(max_steps):
        if pru.halted or pru.pc >= len(pru.instructions):
            break
        pru.step()
    assert pru.fault is None
    assert pru.halted


# ---------------------------------------------------------------------------
# 1. Core instantiation & target gating
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["AM243x", "AM64x"])
def test_icssg_instantiates_all_six_cores(sim_config, target):
    sim = Simulator(sim_config(target=target))
    assert set(sim.cores) == {"pru0", "rtu0", "pru1", "rtu1", "tx_pru0", "tx_pru1"}
    for name in ("tx_pru0", "tx_pru1"):
        core = sim.cores[name]
        assert core.name == name.upper()
        assert core.dram_swap is name.endswith("1")
        assert core.io_port.perif is None
        assert core.io_port.sd_filter is None
        assert core.task_ring is None


@pytest.mark.parametrize("target", ["AM261x", "AM263x", "AM62x"])
def test_icssm_omits_tx_pru_and_keeps_tx_pru_windows_absent(sim_config, target):
    sim = Simulator(sim_config(target=target))
    assert set(sim.cores) == {"pru0", "pru1"}
    assert "tx_pru0" not in sim.cores
    assert "tx_pru1" not in sim.cores
    # SPRUIM2J Table 6-63 TX_PRU IRAM & Control/Debug windows remain read-zero on ICSS-M
    for addr in (0x0000A000, 0x0000C000, 0x00025000, 0x00025800, 0x0002A400, 0x0002A500):
        assert sim.memory_read(addr, 4) == b"\x00\x00\x00\x00"


# ---------------------------------------------------------------------------
# 2. IRAM size limit (6 KB = 6144 bytes = 1536 instructions, SPRUIM2J 6.4.4.4.1.1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("core", ["tx_pru0", "tx_pru1"])
def test_tx_pru_allows_exactly_6kb_and_refuses_larger_asm(sim_config, core):
    sim = Simulator(sim_config(target="AM243x"))
    max_words = 6144 // 4  # 1536 instructions
    ok_src = "nop\n" * (max_words - 1) + "halt\n"
    assert sim.load(core, ok_src) == []
    assert len(sim.cores[core].instructions) == max_words

    over_src = "nop\n" * max_words + "halt\n"  # 1537 instructions = 6148 bytes
    errors = sim.load(core, over_src)
    assert len(errors) == 1
    assert "6144" in errors[0] or "6 KB" in errors[0]
    # Failed load preserves previously loaded valid program
    assert len(sim.cores[core].instructions) == max_words


@pytest.mark.parametrize("core", ["tx_pru0", "tx_pru1"])
def test_tx_pru_refuses_binary_over_6kb(sim_config, core):
    sim = Simulator(sim_config(target="AM243x"))
    nop_word = 0x10000000  # NOP encoding accepted by disassembler
    assert sim.cores[core].load_binary([nop_word] * 1536) == []
    errors = sim.cores[core].load_binary([nop_word] * 1537, b"\xAA\xBB\xCC\xDD", 0x10000)
    assert len(errors) == 1
    assert "6144" in errors[0]
    assert sim.memory_read(0x10000, 4) == b"\x00\x00\x00\x00"


# ---------------------------------------------------------------------------
# 3. Local data memory map (TRM Table 6-62) and constant table / CTRL blocks
# ---------------------------------------------------------------------------


def test_tx_pru_local_data_memory_swap(sim_config):
    sim = Simulator(sim_config(target="AM243x"))
    sim.memory.write(0x0000, (0x11112222).to_bytes(4, "little"))  # DRAM0
    sim.memory.write(0x2000, (0x33334444).to_bytes(4, "little"))  # DRAM1
    sim.memory.write(0x10010, (0x55556666).to_bytes(4, "little"))  # Shared RAM

    # Note: LBBO offset max is 255, so load DRAM1 via 0x2000 base register
    src = (
        "ldi r1, 0\n"
        "lbbo &r2, r1, 0, 4\n"
        "ldi r1, 0x2000\n"
        "lbbo &r3, r1, 0, 4\n"
        "ldi32 r4, 0x10010\n"
        "lbbo &r5, r4, 0, 4\n"
        "halt\n"
    )
    assert sim.load("tx_pru0", src) == []
    assert sim.load("tx_pru1", src) == []
    _run_until_halt(sim, "tx_pru0")
    _run_until_halt(sim, "tx_pru1")

    # TX_PRU0: local 0 = DRAM0, local 0x2000 = DRAM1
    assert sim.registers("tx_pru0")[2] == 0x11112222
    assert sim.registers("tx_pru0")[3] == 0x33334444
    assert sim.registers("tx_pru0")[5] == 0x55556666
    # TX_PRU1: local 0 = DRAM1, local 0x2000 = DRAM0
    assert sim.registers("tx_pru1")[2] == 0x33334444
    assert sim.registers("tx_pru1")[3] == 0x11112222
    assert sim.registers("tx_pru1")[5] == 0x55556666


@pytest.mark.parametrize("target", ["AM243x", "AM64x"])
@pytest.mark.parametrize("core,c10,c11,c22", [
    ("tx_pru0", 0x2A000, 0x22000, 0x8000),
    ("tx_pru1", 0x2A200, 0x24000, 0x9000),
])
def test_tx_pru_constant_table_and_ctrl_registers(sim_config, target, core, c10, c11, c22):
    sim = Simulator(sim_config(target=target))
    ct = sim.cores[core].constant_table
    assert [ct.resolve(10), ct.resolve(11), ct.resolve(22)] == [c10, c11, c22]

    # C11 is the PRU core's control block, so TX_PRU reaches its own CTPPR0
    # (which drives its C28) by address
    own = {"tx_pru0": 0x25000, "tx_pru1": 0x25800}[core]
    src = (
        "ldi32 r4, 0x00000100\n"
        f"ldi32 r3, 0x{own + 0x28:x}\n"
        "sbbo &r4, r3, 0, 4\n"
        "ldi32 r5, 0xCAFE1234\n"
        "sbco &r5, c28, 0x20, 4\n"
        "lbco &r6, c28, 0x20, 4\n"
        "halt\n"
    )
    assert sim.load(core, src) == []
    _run_until_halt(sim, core)
    assert ct.resolve(28) == 0x10000
    assert sim.registers(core)[6] == 0xCAFE1234
    assert int.from_bytes(sim.memory_read(0x10020, 4), "little") == 0xCAFE1234
    # Other cores' C28 remain 0
    for other in sim.cores:
        if other != core:
            assert sim.cores[other].constant_table.resolve(28) == 0

    sim.hard_reset()
    assert ct.resolve(28) == 0
    assert sim.memory_read(own + 0x20, 16) == b"\x00" * 16


# ---------------------------------------------------------------------------
# 4. Scratchpads & IPC rules (Table 6-60, 6.4.6.2.3.1, 6.4.6.2.4)
# ---------------------------------------------------------------------------


def test_tx_pru_scratchpads_are_private_per_core_and_separate_from_pru_rtu(sim_config):
    sim = Simulator(sim_config(target="AM243x"))
    # Write distinct markers into Bank0 (XFR 10) from PRU0, TX_PRU0, TX_PRU1
    assert sim.load("pru0", "ldi32 r2, 0x11110001\nxout 10, &r2, 4\nhalt") == []
    assert sim.load("tx_pru0", "ldi32 r2, 0x22220002\nxout 10, &r2, 4\nhalt") == []
    assert sim.load("tx_pru1", "ldi32 r2, 0x33330003\nxout 10, &r2, 4\nhalt") == []
    for c in ("pru0", "tx_pru0", "tx_pru1"):
        _run_until_halt(sim, c)

    # Each reads back only its own Bank0; RTU0 shares PRU0's Bank0
    assert sim.load("rtu0", "xin 10, &r2, 4\nhalt") == []
    assert sim.load("tx_pru0", "ldi r2, 0\nxin 10, &r2, 4\nhalt") == []
    assert sim.load("tx_pru1", "ldi r2, 0\nxin 10, &r2, 4\nhalt") == []
    for c in ("rtu0", "tx_pru0", "tx_pru1"):
        sim.reset(c)
        _run_until_halt(sim, c)

    assert sim.registers("rtu0")[2] == 0x11110001
    assert sim.registers("tx_pru0")[2] == 0x22220002
    assert sim.registers("tx_pru1")[2] == 0x33330003

    # hard_reset clears TX_PRU scratchpads as well
    sim.hard_reset()
    assert sim.load("tx_pru0", "xin 10, &r2, 4\nhalt") == []
    _run_until_halt(sim, "tx_pru0")
    assert sim.registers("tx_pru0")[2] == 0


def test_tx_pru_xfr_shift_uses_own_bank0(sim_config):
    sim = Simulator(sim_config(target="AM243x"))
    sim.xfr.xfr_shift_en = True
    # Shift by 4 registers: R4 (0xAABBCCDD) -> slot (4 + 4) % 30 = slot 8
    assert sim.load("tx_pru0", "ldi r0, 4\nldi32 r4, 0xAABBCCDD\nxout 10, &r4, 4\nldi r0, 0\nxin 10, &r8, 4\nhalt") == []
    _run_until_halt(sim, "tx_pru0")
    assert sim.registers("tx_pru0")[8] == 0xAABBCCDD
    # PRU0 Bank0 slot 8 must still be 0
    assert sim.xfr.xin(SPAD_BANK0, 8 * 4, 4) == b"\x00\x00\x00\x00"


@pytest.mark.parametrize("xid", [SPAD_BANK1, SPAD_BANK2])
def test_tx_pru_shifted_xfr_to_unsupported_banks_is_reported(sim_config, xid):
    sim = Simulator(sim_config(target="AM243x"))
    sim.xfr.xfr_shift_en = True
    pru = sim.cores["tx_pru0"]
    program = f"ldi r0, 4\nldi r4, 0x1234\nxout {xid}, &r4, 4\nxin {xid}, &r8, 4\nxchg {xid}, &r4, 4\nhalt"
    assert sim.load("tx_pru0", program) == []
    bus_before = sim.xfr.snapshot()
    _run_until_halt(sim, "tx_pru0")
    assert pru.unsupported_xfr[xid]["count"] == 3
    assert sim.xfr.snapshot()["pads"] == bus_before["pads"]
    assert sim.xfr.snapshot()["tx_pads"] == bus_before["tx_pads"]


@pytest.mark.parametrize("xid", [SPAD_BANK1, SPAD_BANK2, IPC_SPAD])
@pytest.mark.parametrize("core", ["tx_pru0", "tx_pru1"])
def test_tx_pru_rejects_spad_bank1_bank2_and_ipc_spad(sim_config, caplog, core, xid):
    sim = Simulator(sim_config(target="AM243x"))
    # Seed PRU/RTU banks so we can prove TX_PRU never reads or overwrites them
    sim.xfr.xout(xid, 0, b"\xDE\xAD\xBE\xEF")
    bus_before = sim.xfr.snapshot()

    pru = sim.cores[core]
    pru.registers.regs[2] = 0x12345678
    assert sim.load(core, f"xin {xid}, &r2, 4\nxout {xid}, &r2, 4\nhalt") == []
    with caplog.at_level(logging.WARNING, logger="core.pru_core"):
        _run_until_halt(sim, core)
    assert sim.registers(core)[2] == 0  # fallback zero read
    assert sim.xfr.snapshot()["pads"] == bus_before["pads"]
    assert sim.xfr.snapshot()["tx_pads"] == bus_before["tx_pads"]
    assert pru.unsupported_xfr[xid]["count"] == 2

    # Strict mode raises before transfer
    sim.reset(core)
    strict_before = sim.xfr.snapshot()
    pru.strict_unsupported_xfr = True
    pru.registers.regs[2] = 0x12345678
    assert sim.load(core, f"xout {xid}, &r2, 4\nhalt") == []
    with pytest.raises(UnsupportedXFRError):
        pru.step()
    assert sim.xfr.snapshot() == strict_before


def test_pru0_unsupported_xfr_logging_matches_base(sim_config, caplog):
    sim = Simulator(sim_config(target="AM243x"))
    src = (
        "xin 0x90, &r2, 4\n"
        "xout 0xF0, &r2, 4\n"
        "xin 0x15, &r2, 4\n"
        "halt\n"
    )
    assert sim.load("pru0", src) == []
    with caplog.at_level(logging.WARNING):
        _run_until_halt(sim, "pru0")
    assert len(caplog.records) == 6


# ---------------------------------------------------------------------------
# 5. Accelerators per Table 6-60
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("core", ["tx_pru0", "tx_pru1"])
def test_tx_pru_accelerators_match_table_6_60(sim_config, core):
    sim = Simulator(sim_config(target="AM243x"))
    acc = sim.cores[core].accelerators
    # Supported on TX_PRU: MAC(0), CRC(1), XFR2VBUS_TX_RD(0x64), BSWAP(0xA0..0xA2)
    assert set(acc) == {0, 1, 0x64, 0xA0, 0xA1, 0xA2}

    # Unsupported on TX_PRU: XFR2PSI(0x50..0x54), shared XFR2VBUS(0x60..0x63), XFR2TR(0x70..0x72)
    sim.cores[core].strict_unsupported_xfr = True
    for bad_xid in (0x50, 0x51, 0x60, 0x61, 0x62, 0x63, 0x70, 0x71, 0x72):
        sim.reset(core)
        assert sim.load(core, f"xin {bad_xid}, &r2, 4\nhalt") == []
        with pytest.raises(UnsupportedXFRError):
            sim.step(core)


@pytest.mark.parametrize("core", ["tx_pru0", "tx_pru1"])
def test_tx_pru_mac_crc_bswap_assembly(sim_config, core):
    sim = Simulator(sim_config(target="AM243x"))
    # MAC: 300000 * 400000 = 120,000,000,000 = 0x1B_F08E_B000
    #   low32  = 0xF08EB000, high32 = 0x0000001B
    # BSWAP_BYTE_ORDER (0xA0): reverse bytes of 0x11223344 -> 0x44332211
    # CRC32 (1): 0xDEADBEEF -> CRC32 = 0x04A38328? Let's test CRC16/32 via known TRM/silicon frame:
    #   DE AD BE EF CA FE BA BE -> CRC32 = 0x383AD48D (documented in xfr/crc_accelerator.py)
    src = (
        "ldi r25, 0\n"
        "xout 0, &r25, 1\n"
        "ldi32 r28, 300000\n"
        "ldi32 r29, 400000\n"
        "nop\n"
        "xin 0, &r26, 8\n"
        "mov r10, r26\n"
        "mov r11, r27\n"
        "ldi32 r12, 0x11223344\n"
        "xin 0xA0, &r12, 4\n"
        "ldi r25, 1\n"
        "xout 1, &r25, 4\n"
        "ldi32 r29, 0xEFBEADDE\n"
        "xout 1, &r29, 4\n"
        "ldi32 r29, 0xBEBAFECA\n"
        "xout 1, &r29, 4\n"
        "nop\n"
        "xin 1, &r29, 4\n"
        "mov r13, r29\n"
        "halt\n"
    )
    assert sim.load(core, src) == []
    _run_until_halt(sim, core)
    regs = sim.registers(core)
    assert regs[10] == 0xF08EB000
    assert regs[11] == 0x0000001B
    assert regs[12] == 0x44332211
    assert regs[13] == 0x383AD48D


def test_tx_pru_xfr2vbus_dedicated_rx_0x64(sim_config):
    sim = Simulator(sim_config(target="AM243x"))
    sim.vbus_memory.add_region(MemoryRegion("MSMC", 0x70000000, 0x1000, 1, 1))
    sim.vbus_memory.write(0x70000000, (0xABCD1234).to_bytes(4, "little"))
    sim.vbus_memory.write(0x70000020, (0xDEAD5678).to_bytes(4, "little"))

    def read_prog(addr: int) -> str:
        return (
            f"ldi r18, 0\n"          # RD_AUTO=0, RD_SIZE=0 (4B)
            f"xout 0x64, &r18, 4\n"
            f"ldi32 r19, 0x{addr:08X}\n"
            f"ldi r20, 0\n"
            f"xout 0x64, &r19, 8\n"
            "wait_rd:\n"
            "xin 0x64, &r18, 4\n"
            "qbbc wait_rd, r18, 2\n"  # wait RD_DATA_FL (bit 2)
            "xin 0x64, &r2, 4\n"
            "halt\n"
        )

    assert sim.load("tx_pru0", read_prog(0x70000000)) == []
    assert sim.load("tx_pru1", read_prog(0x70000020)) == []
    _run_until_halt(sim, "tx_pru0")
    _run_until_halt(sim, "tx_pru1")
    assert sim.registers("tx_pru0")[2] == 0xABCD1234
    assert sim.registers("tx_pru1")[2] == 0xDEAD5678


# ---------------------------------------------------------------------------
# 6. R30/R31 and unsupported pin functions
# ---------------------------------------------------------------------------


def test_tx_pru_r30_r31_and_unsupported_pin_functions(sim_config):
    sim = Simulator(sim_config(target="AM243x"))
    tx0 = sim.cores["tx_pru0"]
    tx0.io_port.host_interrupts = 0b10  # Host Interrupt 1 -> R31[31]

    src = (
        "ldi r30, 0x1234\n"
        "mov r2, r31\n"
        "ldi r31, 0x25\n"  # MII TX commands not modelled; R31 write has no effect
        "mov r3, r31\n"
        "halt\n"
    )
    assert sim.load("tx_pru0", src) == []
    _run_until_halt(sim, "tx_pru0")
    assert sim.registers("tx_pru0")[30] == 0x1234
    assert sim.registers("tx_pru0")[2] == (1 << 31)
    assert sim.registers("tx_pru0")[3] == (1 << 31)
    assert tx0.io_port.host_interrupts == 0b10
    assert tx0.io_port.read_r31() == (1 << 31)
    assert not hasattr(tx0.io_port, "last_r31_event")
    assert not hasattr(tx0.io_port, "r31_event_flags")
    assert not hasattr(tx0.io_port, "on_r31_event")

    # IOPort.reset() and Simulator reset/hard_reset preserve external host_interrupts
    tx0.io_port.reset()
    assert tx0.io_port.host_interrupts == 0b10
    assert tx0.io_port.read_r31() == (1 << 31)
    sim.hard_reset()
    assert tx0.io_port.host_interrupts == 0b10
    assert tx0.io_port.read_r31() == (1 << 31)

    # Unsupported pin/peripheral functions refuse cleanly
    assert sim.io("tx_pru0")["gpo_pins"] == []
    assert sim.io("tx_pru0")["gpi_pins"] == []
    assert sim.perif_state("tx_pru0") is None
    assert sim.sd_state("tx_pru0") is None
    assert sim.gpcfg_state("tx_pru0") == {"mux_sel": 0}
    sim.gpcfg_write("tx_pru0", 1)
    assert sim.gpcfg_state("tx_pru0") == {"mux_sel": 0}

    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.set_input("tx_pru0", 0, True)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        tx0.io_port.set_gpi_word(0x1234)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.set_gpio_drive_mask("tx_pru0", 1)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.set_loopback("tx_pru0", 0, True)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.add_gpio_wire("tx_pru0", 0, "pru0", 0)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.attach_device("tx_pru0", _DummyDevice())
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.i2c_attach("tx_pru0", True)
    with pytest.raises(ValueError, match="no external GPIO pins"):
        sim.uart_inject("tx_pru0", 0, [0x55])


# ---------------------------------------------------------------------------
# 7. Six-core coordinated execution, pacing, step-back, MCP, headless runner
# ---------------------------------------------------------------------------


def test_all_six_cores_exchange_data_via_shared_ram_and_scratchpads(sim_config):
    """Run all 6 cores simultaneously with hand-computed results."""
    sim = Simulator(sim_config(target="AM243x"))
    # PRU0 writes 11 to Shared RAM 0x10000 and 100 to PRU/RTU SPAD Bank0 (r2)
    assert sim.load("pru0", "ldi32 r1, 0x10000\nldi r2, 11\nsbbo &r2, r1, 0, 4\nldi r2, 100\nxout 10, &r2, 4\nhalt") == []
    # RTU0 writes 22 to Shared RAM 0x10004 and 200 to IPC SPAD (r2)
    assert sim.load("rtu0", "ldi32 r1, 0x10004\nldi r2, 22\nsbbo &r2, r1, 0, 4\nldi r2, 200\nxout 15, &r2, 4\nhalt") == []
    # PRU1 writes 33 to Shared RAM 0x10008 and 300 to PRU/RTU SPAD Bank1 (r2)
    assert sim.load("pru1", "ldi32 r1, 0x10008\nldi r2, 33\nsbbo &r2, r1, 0, 4\nldi r2, 300\nxout 11, &r2, 4\nhalt") == []
    # RTU1 writes 44 to Shared RAM 0x1000C and 400 to PRU/RTU SPAD Bank2 (r2)
    assert sim.load("rtu1", "ldi32 r1, 0x1000C\nldi r2, 44\nsbbo &r2, r1, 0, 4\nldi r2, 400\nxout 12, &r2, 4\nhalt") == []
    # TX_PRU0 writes 55 to Shared RAM 0x10010 and 500 to its own SPAD Bank0 (r2), then reads it back + 5 -> 505
    assert sim.load("tx_pru0", "ldi32 r1, 0x10010\nldi r2, 55\nsbbo &r2, r1, 0, 4\nldi r2, 500\nxout 10, &r2, 4\nldi r2, 0\nxin 10, &r2, 4\nadd r3, r2, 5\nsbbo &r3, r1, 0x10, 4\nhalt") == []
    # TX_PRU1 writes 66 to Shared RAM 0x10014 and 600 to its own SPAD Bank0 (r2), then reads it back + 6 -> 606
    assert sim.load("tx_pru1", "ldi32 r1, 0x10014\nldi r2, 66\nsbbo &r2, r1, 0, 4\nldi r2, 600\nxout 10, &r2, 4\nldi r2, 0\nxin 10, &r2, 4\nadd r3, r2, 6\nsbbo &r3, r1, 0x10, 4\nhalt") == []

    # Step paced with 5 followers until all 6 halt
    for _ in range(30):
        res = sim.step_paced_many("pru0", ["rtu0", "pru1", "rtu1", "tx_pru0", "tx_pru1"], count=1)
        assert res["complete"] is True
        if all(c.halted for c in sim.cores.values()):
            break
    # Finish any followers that hadn't halted on pru0's halt step
    for c in sim.cores:
        if not sim.cores[c].halted:
            _run_until_halt(sim, c, 20)

    assert all(c.halted and c.fault is None for c in sim.cores.values())
    words = [int.from_bytes(sim.memory_read(0x10000 + 4 * i, 4), "little") for i in range(6)]
    assert words == [11, 22, 33, 44, 55, 66]
    # TX_PRU0/1 outputs at 0x10020 and 0x10024 prove each read its own private SPAD
    assert int.from_bytes(sim.memory_read(0x10020, 4), "little") == 505
    assert int.from_bytes(sim.memory_read(0x10024, 4), "little") == 606
    # PRU/RTU SPAD Bank0 remained 100, untouched by TX_PRU0/1
    assert int.from_bytes(sim.xfr.xin(SPAD_BANK0, 2 * 4, 4), "little") == 100
    assert int.from_bytes(sim.xfr.xin(IPC_SPAD, 0, 4), "little") == 200
    assert int.from_bytes(sim.xfr.xin(SPAD_BANK1, 2 * 4, 4), "little") == 300
    assert int.from_bytes(sim.xfr.xin(SPAD_BANK2, 2 * 4, 4), "little") == 400


def test_ws_set_register_r31_on_tx_pru_leaves_inputs_alone(monkeypatch, tmp_path):
    cfg = tmp_path / "memory.cfg"
    cfg.write_text("[device]\ntarget = AM243x\npru_clock_mhz = 250\n[DRAM0]\nbase = 0\nsize = 0x2000\n")
    fresh = Simulator(config_path=str(cfg))
    monkeypatch.setattr(srv, "sim", fresh)
    srv._clear_history()
    with TestClient(srv.app).websocket_connect("/ws") as ws:
        ws.send_json({"action": "set_register", "core": "tx_pru0", "index": 31, "value": 0x5})
        state = ws.receive_json()
        assert state["type"] == "state" and state["core"] == "tx_pru0"
    assert fresh.cores["tx_pru0"].io_port.gpi == 0


def test_ws_six_core_run_and_step_back(monkeypatch, tmp_path):
    cfg = tmp_path / "memory.cfg"
    cfg.write_text("[device]\ntarget = AM243x\npru_clock_mhz = 250\n[DRAM0]\nbase = 0\nsize = 0x2000\n")
    fresh = Simulator(config_path=str(cfg))
    monkeypatch.setattr(srv, "sim", fresh)
    srv._clear_history()

    all_cores = ["pru0", "rtu0", "pru1", "rtu1", "tx_pru0", "tx_pru1"]
    for i, c in enumerate(all_cores):
        assert fresh.load(c, f"ldi r2, {10 + i}\nxout 10, &r2, 4\nhalt\n") == []

    client = TestClient(srv.app)
    with client.websocket_connect("/ws") as ws:
        # Step all 6 cores via step_multicore, then step back
        ws.send_json({"action": "step_multicore", "core": "pru0", "partners": all_cores[1:]})
        for _ in all_cores:
            ws.receive_json()
        assert all(fresh.cores[c].pc == 1 for c in all_cores)

        ws.send_json({"action": "step_multicore", "core": "pru0", "partners": all_cores[1:]})
        for _ in all_cores:
            ws.receive_json()
        assert all(fresh.cores[c].pc == 2 for c in all_cores)
        # Step back restores registers and TX_PRU scratchpads
        ws.send_json({"action": "step_back", "core": "pru0"})
        for _ in all_cores:
            ws.receive_json()
        assert all(fresh.cores[c].pc == 1 for c in all_cores)
        assert fresh.xfr.xin(SPAD_BANK0, 2 * 4, 4, core_name="tx_pru0") == b"\x00\x00\x00\x00"


def test_ws_six_core_run_multicore_and_tx_pru_snapshot_restore(monkeypatch, tmp_path):
    cfg = tmp_path / "memory.cfg"
    cfg.write_text("[device]\ntarget = AM243x\npru_clock_mhz = 250\n[DRAM0]\nbase = 0\nsize = 0x2000\n")
    fresh = Simulator(config_path=str(cfg))
    fresh.vbus_memory.add_region(MemoryRegion("MSMC", 0x70000000, 0x1000, 1, 1))
    fresh.vbus_memory.write(0x70000000, (0x11223344).to_bytes(4, "little"))
    monkeypatch.setattr(srv, "sim", fresh)
    srv._clear_history()

    all_cores = ["pru0", "rtu0", "pru1", "rtu1", "tx_pru0", "tx_pru1"]
    loop = "start:\n    add r2, r2, 1\n    jmp start\n"
    for c in all_cores:
        assert fresh.load(c, loop) == []

    client = TestClient(srv.app)
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "run_multicore", "core": "pru0",
                      "partners": all_cores[1:], "max_steps": 50})
        states = {}
        for _ in all_cores:
            s = ws.receive_json()
            assert s["type"] == "state"
            states[s["core"]] = s
        assert set(states) == set(all_cores)
        cycles = {c: states[c]["cycles"] for c in all_cores}
        assert all(v > 0 for v in cycles.values())
        assert max(cycles.values()) - min(cycles.values()) <= 2

    # Step-back snapshot/restore and deepcopy cover TX_PRU mid-XFR2VBUS read (0x64)
    # Note: ldi32 expands to 2 instructions (w0 + w2), so xout 0x64 is at PC 5.
    read_src = (
        "ldi r18, 0\n"
        "xout 0x64, &r18, 4\n"
        "ldi32 r19, 0x70000000\n"
        "ldi r20, 0\n"
        "xout 0x64, &r19, 8\n"
        "wait_rd:\n"
        "xin 0x64, &r18, 4\n"
        "qbbc wait_rd, r18, 2\n"
        "xin 0x64, &r2, 4\n"
        "halt\n"
    )
    assert fresh.load("tx_pru0", read_src) == []
    fresh.reset("tx_pru0")
    fresh.step("tx_pru0", 5)
    snap_before = srv._snapshot("tx_pru0")
    fresh.step("tx_pru0", 1)  # submits XFR2VBUS read at PC 5; now mid-read (_busy=True)
    acc = fresh.cores["tx_pru0"].accelerators[0x64]
    assert acc._busy is True
    assert acc._pending == (0x11223344).to_bytes(4, "little")

    # deepcopy mid-read preserves independent in-flight 0x64 state
    cloned = copy.deepcopy(fresh)
    _run_until_halt(fresh, "tx_pru0")
    assert fresh.registers("tx_pru0")[2] == 0x11223344
    assert cloned.cores["tx_pru0"].accelerators[0x64]._busy is True
    assert cloned.registers("tx_pru0")[2] == 0
    _run_until_halt(cloned, "tx_pru0")
    assert cloned.registers("tx_pru0")[2] == 0x11223344

    # step-back mid-read via WebSocket restores 0x64 accelerator state
    fresh.reset("tx_pru0")
    srv._clear_history()
    with client.websocket_connect("/ws") as ws:
        for _ in range(7):
            ws.send_json({"action": "step", "core": "tx_pru0", "count": 1})
            ws.receive_json()
        assert fresh.cores["tx_pru0"].accelerators[0x64]._busy is True
        cycles_at_pc7 = fresh.cores["tx_pru0"].accelerators[0x64]._cycles_left
        ws.send_json({"action": "step_back", "core": "tx_pru0"})
        for _ in all_cores:
            ws.receive_json()
        assert fresh.cores["tx_pru0"].pc == 6
        assert fresh.cores["tx_pru0"].accelerators[0x64]._cycles_left == cycles_at_pc7 + 1

    srv._restore("tx_pru0", snap_before)
    assert fresh.cores["tx_pru0"].accelerators[0x64]._busy is False
    assert fresh.cores["tx_pru0"].accelerators[0x64]._pending is None


def test_mcp_and_headless_runner_support_tx_pru(sim_config, tmp_path):
    cfg = sim_config(target="AM243x")
    mcp = PRUSimulatorMCP(config_path=cfg)
    assert set(mcp.pru_config()["available_cores"]) == {
        "pru0", "rtu0", "pru1", "rtu1", "tx_pru0", "tx_pru1"
    }
    assert mcp.pru_load("ldi r4, 77\nhalt\n", core="tx_pru1")["success"]
    res = mcp.pru_run_until(core="tx_pru1", condition="halt")
    assert res["reason"] == "halted"
    assert int(mcp.pru_registers("tx_pru1")["r4"], 16) == 77

    # MCP pin:/gpi:/gpo: conditions on a TX core raise a clear ValueError
    assert mcp.pru_load("nop\nhalt\n", core="tx_pru0")["success"]
    for cond in ("pin:0==1", "gpi:0==1", "gpo:0==1"):
        with pytest.raises(ValueError, match="no external GPIO pins"):
            mcp.pru_run_until(core="tx_pru0", condition=cond)

    asm = tmp_path / "tx_test.asm"
    asm.write_text("    ldi r5, 99\n    halt\n", encoding="utf-8")
    code = headless_runner.main(["--assembly", str(asm), "--core", "tx_pru0", "--config", cfg])
    assert code == 0


# ---------------------------------------------------------------------------
# 7. Core-scoped SPAD view and rejected-load preservation
# ---------------------------------------------------------------------------


def test_tx_pru_spad_appears_in_read_spad_mcp_and_dashboard_views(sim_config, monkeypatch):
    from core.peripheral_view import read_spad

    cfg = sim_config(target="AM243x")
    sim = Simulator(cfg)
    assert sim.load("pru0", "ldi32 r2, 0x11112222\nxout 10, &r2, 4\nhalt\n") == []
    assert sim.load("tx_pru0", "ldi32 r2, 0xAABBCCDD\nxout 10, &r2, 4\nhalt\n") == []
    assert sim.load("tx_pru1", "ldi32 r2, 0x55667788\nxout 10, &r2, 4\nhalt\n") == []
    for core in ("pru0", "tx_pru0", "tx_pru1"):
        _run_until_halt(sim, core)

    # Default read_spad() without core stays unchanged (shared PRU/RTU banks).
    shared = read_spad(sim)
    assert set(shared) == {"bank0", "bank1", "bank2", "ipc"}
    assert shared["bank0"][2] == "0x11112222"

    # Focused TX_PRU view shows only that core's private bank0.
    spad_tx0 = read_spad(sim, "tx_pru0")
    assert set(spad_tx0) == {"bank0"}
    assert len(spad_tx0["bank0"]) == 30
    assert spad_tx0["bank0"][2] == "0xAABBCCDD"

    spad_tx1 = read_spad(sim, "tx_pru1")
    assert set(spad_tx1) == {"bank0"}
    assert spad_tx1["bank0"][2] == "0x55667788"

    # MCP pru_peripherals passes the requested core.
    mcp = PRUSimulatorMCP(config_path=cfg, simulator=sim)
    mcp_tx0 = mcp.pru_peripherals("tx_pru0")["spad"]
    assert set(mcp_tx0) == {"bank0"}
    assert mcp_tx0["bank0"][2] == "0xAABBCCDD"
    assert mcp.pru_peripherals("pru0")["spad"]["bank0"][2] == "0x11112222"

    # Dashboard WebSocket state passes the requested core.
    monkeypatch.setattr(srv, "sim", sim)
    srv._clear_history()
    with TestClient(srv.app).websocket_connect("/ws") as ws:
        ws.send_json({"action": "get_state", "core": "tx_pru0"})
        st0 = ws.receive_json()
        assert set(st0["spad"]) == {"bank0"}
        assert st0["spad"]["bank0"][2] == "0xAABBCCDD"

        ws.send_json({"action": "get_state", "core": "tx_pru1"})
        st1 = ws.receive_json()
        assert set(st1["spad"]) == {"bank0"}
        assert st1["spad"]["bank0"][2] == "0x55667788"

        ws.send_json({"action": "get_state", "core": "pru0"})
        stp = ws.receive_json()
        assert set(stp["spad"]) == {"bank0", "bank1", "bank2", "ipc"}
        assert stp["spad"]["bank0"][2] == "0x11112222"


def test_rejected_load_preserves_labels_instructions_and_dashboard_state(sim_config, monkeypatch):
    import base64

    cfg = sim_config(target="AM243x")
    sim = Simulator(cfg)
    orig_src = "orig_lbl:\n    ldi r2, 7\n    halt\n"
    assert sim.load("tx_pru0", orig_src) == []
    sim.cores["tx_pru0"].breakpoints.add(1)

    monkeypatch.setattr(srv, "sim", sim)
    srv._clear_history()

    class _DummyScenario:
        ui = {}

        def describe(self):
            return {"name": "dummy", "cores": ["tx_pru0"], "lead": "tx_pru0", "ui": {}}

    scenario_marker = _DummyScenario()
    sim._scenario = scenario_marker

    with TestClient(srv.app).websocket_connect("/ws") as ws:
        ws.send_json({"action": "step", "core": "tx_pru0", "count": 1})
        stepped = ws.receive_json()
        assert stepped["pc"] == 1
        assert stepped["labels"] == {"orig_lbl": 0}
        assert len(srv._history_order) == 1

        # 1. Oversized labeled load on tx_pru0 (> 6 KB)
        oversized = "over_lbl:\n" + ("    nop\n" * 1536) + "    halt\n"
        ws.send_json({"action": "load", "core": "tx_pru0", "source": oversized})
        err = ws.receive_json()
        state = ws.receive_json()
        assert err["type"] == "error"
        assert state["labels"] == {"orig_lbl": 0}
        assert len(state["instructions"]) == 2
        assert state["breakpoints"] == [1]
        assert sim._scenario is scenario_marker
        assert len(srv._history_order) == 1

        # 2. Syntax-error labeled load
        ws.send_json({"action": "load", "core": "tx_pru0", "source": "bad_lbl:\n    not_an_op r1\n"})
        err2 = ws.receive_json()
        state2 = ws.receive_json()
        assert err2["type"] == "error"
        assert state2["labels"] == {"orig_lbl": 0}
        assert len(state2["instructions"]) == 2
        assert sim._scenario is scenario_marker
        assert len(srv._history_order) == 1

        # 3. Failed ELF load
        ws.send_json({"action": "load_elf", "core": "tx_pru0",
                      "data": base64.b64encode(b"not-an-elf").decode("ascii")})
        err3 = ws.receive_json()
        state3 = ws.receive_json()
        assert err3["type"] == "error"
        assert state3["labels"] == {"orig_lbl": 0}
        assert len(state3["instructions"]) == 2
        assert sim._scenario is scenario_marker
        assert len(srv._history_order) == 1

        # Step-back still works because rejected loads kept history intact.
        ws.send_json({"action": "step_back", "core": "tx_pru0"})
        back_states = {s["core"]: s for s in (ws.receive_json() for _ in sim.cores)}
        assert back_states["tx_pru0"]["pc"] == 0
        assert back_states["tx_pru0"]["labels"] == {"orig_lbl": 0}
