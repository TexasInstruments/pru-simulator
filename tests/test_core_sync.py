"""ICSS CFG CORE_SYNC_REG (0x0002603C) and the MSRAM fast path it enables.

Silicon reference: LP-AM261 E2, ICSSM0 PRU0, 2026-12-18. ICSSM core clock on SYS_CLK
(MSS_RCM SRC_SEL 0x222, DIV_VAL 0; 250 MHz on that 500 MHz-grade part; the preset
models 200 MHz), then firmware
sets CORE_SYNC_REG bit 0 CORE_VBUSP_SYNC_EN:

* MSRAM LBBO: 22 / 52 / 92 / 172 -> 14 / 17 / 21 / 29 cycles for 4 / 16 / 32 / 64 B.
* MSRAM SBBO: 5 / 9 / 17 cycles for 16 / 32 / 64 B, the same as without sync.
* Clearing the bit after setting it hung PRU0 on its next MSRAM LBBO until a power
  cycle. The simulator faults that read instead.
"""

import os

import pytest

from mem.core_sync import CORE_SYNC_ADDR, CoreSyncRegisterRegion
from simulator import Simulator

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AM261X_CFG = os.path.join(REPO_ROOT, "config", "memory_am261x.cfg")            # 225 MHz
AM261X_200_CFG = os.path.join(REPO_ROOT, "config", "memory_am261x_200mhz.cfg")  # SYS_CLK
AM243X_CFG = os.path.join(REPO_ROOT, "config", "memory_am243x.cfg")

MSRAM = 0x70170000


def _program(sync_writes: list[int], tail: str) -> str:
    """Write each value of *sync_writes* to CORE_SYNC_REG, then run *tail*."""
    lines = [f"ldi32 r1, 0x{CORE_SYNC_ADDR:08X}"]
    for value in sync_writes:
        lines += [f"ldi r3, {value}", "sbbo &r3, r1, 0, 4"]
    lines += [f"ldi32 r1, 0x{MSRAM:08X}", tail, "halt"]
    return "\n".join(lines) + "\n"


def _measure(sim: Simulator, sync_writes: list[int], tail: str) -> int:
    """Return the cycles taken by *tail*, the instruction after the setup."""
    assert sim.load("pru0", _program(sync_writes, tail)) == []
    core = sim.cores["pru0"]
    target = 2 + 2 * len(sync_writes) + 2        # two ldi32 pairs + ldi/sbbo per write
    for _ in range(target):
        sim.step("pru0")
    assert core.pc == target and not core.halted
    before = core.counters.cycles
    sim.step("pru0")
    return core.counters.cycles - before


@pytest.mark.parametrize("nbytes,cycles", [(4, 14), (16, 17), (32, 21), (64, 29)])
def test_sync_msram_lbbo_matches_silicon(nbytes, cycles):
    sim = Simulator(AM261X_200_CFG)
    assert _measure(sim, [1], f"lbbo &r2, r1, 0, {nbytes}") == cycles


@pytest.mark.parametrize("nbytes,cycles", [(4, 22), (16, 52), (32, 92), (64, 172)])
def test_async_msram_lbbo_unchanged_with_sync_clear(nbytes, cycles):
    # Writing 0 to a register that was never set is not a desync.
    sim = Simulator(AM261X_200_CFG)
    assert _measure(sim, [0], f"lbbo &r2, r1, 0, {nbytes}") == cycles


@pytest.mark.parametrize("nbytes,cycles", [(16, 5), (32, 9), (64, 17)])
@pytest.mark.parametrize("writes", [[0], [1]])
def test_msram_sbbo_matches_silicon_in_both_modes(writes, nbytes, cycles):
    sim = Simulator(AM261X_200_CFG)
    assert _measure(sim, writes, f"sbbo &r2, r1, 0, {nbytes}") == cycles


def test_sync_lbbo_is_deterministic():
    runs = {_measure(Simulator(AM261X_200_CFG), [1], "lbbo &r2, r1, 0, 64")
            for _ in range(10)}
    assert runs == {29}


@pytest.mark.parametrize("nbytes,cycles", [(4, 3), (16, 6)])
def test_sync_leaves_local_ram_timing_alone(nbytes, cycles):
    sim = Simulator(AM261X_200_CFG)
    src = _program([1], f"lbbo &r2, r0, 0, {nbytes}")   # r0 = 0: DRAM0
    assert sim.load("pru0", src) == []
    core = sim.cores["pru0"]
    target = len(core.instructions) - 2                 # up to the lbbo, before halt
    for _ in range(target):
        sim.step("pru0")
    assert core.pc == target and not core.halted
    before = core.counters.cycles
    sim.step("pru0")
    assert core.counters.cycles - before == cycles


def test_sync_data_reads_back_correctly():
    sim = Simulator(AM261X_200_CFG)
    payload = bytes(range(64))
    sim.memory.write(MSRAM, payload)
    _measure(sim, [1], "lbbo &r2, r1, 0, 64")
    regs = sim.cores["pru0"].registers.regs
    got = b"".join(regs[n].to_bytes(4, "little") for n in range(2, 18))
    assert got == payload


def test_register_implements_bit0_only():
    sim = Simulator(AM261X_200_CFG)
    assert sim.memory.read(CORE_SYNC_ADDR, 4)[0] == b"\x00\x00\x00\x00"
    sim.memory.write(CORE_SYNC_ADDR, (0xFFFFFFFF).to_bytes(4, "little"))
    assert sim.memory.read(CORE_SYNC_ADDR, 4)[0] == b"\x01\x00\x00\x00"
    assert sim.core_sync.sync_enabled


def test_pru_reads_register_back():
    sim = Simulator(AM261X_200_CFG)
    src = (f"ldi32 r1, 0x{CORE_SYNC_ADDR:08X}\nldi r3, 0x0F\nsbbo &r3, r1, 0, 4\n"
           "lbbo &r4, r1, 0, 4\nhalt\n")
    assert sim.load("pru0", src) == []
    for _ in range(5):
        sim.step("pru0")
    assert sim.cores["pru0"].registers.regs[4] == 1


def test_clearing_after_set_faults_next_msram_read():
    sim = Simulator(AM261X_200_CFG)
    assert sim.load("pru0", _program([1, 0], "lbbo &r2, r1, 0, 4")) == []
    core = sim.cores["pru0"]
    for _ in range(9):
        sim.step("pru0")
    assert core.halted
    assert core.fault is not None and core.fault["opcode"] == "LBBO"
    assert core.fault["address"] == MSRAM
    assert sim.core_sync.desynced and not sim.core_sync.sync_enabled


def test_host_reads_still_work_after_desync():
    # Review of 6b21422: silicon hangs only the PRU's own read. Host, debugger,
    # UI and XFR reads (no requester) must keep working so the user can inspect
    # MSRAM after the fault.
    sim = Simulator(AM261X_200_CFG)
    payload = bytes(range(16))
    sim.memory.write(MSRAM, payload)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    sim.memory.write(CORE_SYNC_ADDR, b"\x00\x00\x00\x00")
    assert sim.core_sync.desynced
    data, stalls = sim.memory.read(MSRAM, 16)
    assert data == payload and stalls == 21 + 3 * 10
    assert sim.memory_read(MSRAM, 16) == payload


def test_pru_read_after_desync_raises_typed_error():
    from mem.regions import CoreSyncDesyncError
    sim = Simulator(AM261X_200_CFG)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    sim.memory.write(CORE_SYNC_ADDR, b"\x00\x00\x00\x00")
    with pytest.raises(CoreSyncDesyncError):
        sim.memory.read(MSRAM, 4, requester="pru0")


def test_setting_again_does_not_recover():
    # Only a power cycle recovered the board; re-setting the bit was not tried on
    # silicon, so the model keeps the read faulting until a hardware reset.
    sim = Simulator(AM261X_200_CFG)
    assert sim.load("pru0", _program([1, 0, 1], "lbbo &r2, r1, 0, 4")) == []
    core = sim.cores["pru0"]
    for _ in range(11):
        sim.step("pru0")
    assert core.halted and core.fault["opcode"] == "LBBO"


def test_hard_reset_clears_register_and_desync():
    sim = Simulator(AM261X_200_CFG)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    sim.memory.write(CORE_SYNC_ADDR, b"\x00\x00\x00\x00")
    assert sim.core_sync.desynced
    sim.hard_reset()
    assert not sim.core_sync.desynced
    assert sim.core_sync.value == 0
    assert _measure(sim, [0], "lbbo &r2, r1, 0, 64") == 172


def test_desync_leaves_regions_without_sync_timing_alone():
    sim = Simulator(AM261X_200_CFG)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    sim.memory.write(CORE_SYNC_ADDR, b"\x00\x00\x00\x00")
    assert sim.memory.read(0x0000, 4)[1] == 2          # DRAM0 still answers


def test_225mhz_preset_has_no_sync_timing():
    # CORE_SYNC with the async DPLL_ETH core clock was not measured; the register is
    # mapped but MSRAM keeps its 225 MHz timing and clearing it does not fault.
    sim = Simulator(AM261X_CFG)
    assert _measure(sim, [1], "lbbo &r2, r1, 0, 64") == 156
    assert _measure(Simulator(AM261X_CFG), [1, 0], "lbbo &r2, r1, 0, 64") == 156


def test_register_mapped_on_icssg():
    sim = Simulator(AM243X_CFG)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    assert sim.memory.read(CORE_SYNC_ADDR, 4)[0] == b"\x01\x00\x00\x00"
    assert isinstance(sim.memory._find_region(CORE_SYNC_ADDR), CoreSyncRegisterRegion)
    # No sync timing in the AM243x preset: MSRAM cost unchanged (36 cycles for 64 B).
    src = "ldi32 r1, 0x70000000\nlbbo &r2, r1, 0, 64\nhalt\n"
    assert sim.load("pru0", src) == []
    core = sim.cores["pru0"]
    sim.step("pru0")
    sim.step("pru0")
    before = core.counters.cycles
    sim.step("pru0")
    assert core.counters.cycles - before == 36


AM263X_CFG = os.path.join(REPO_ROOT, "config", "memory_am263x.cfg")


@pytest.mark.parametrize("cfg,iep", [(AM261X_CFG, 200.0), (AM261X_200_CFG, 200.0),
                                     (AM263X_CFG, 200.0)])
def test_icssm_presets_keep_the_200mhz_iep_default(cfg, iep):
    sim = Simulator(cfg)
    assert sim.iep.active_clock_mhz == iep


def test_sync_keys_are_both_or_neither(tmp_path):
    cfg = tmp_path / "half.cfg"
    cfg.write_text("[device]\ntarget = AM261x\n\n[MS_RAM]\nbase = 0x70000000\n"
                   "size = 0x1000\nread_latency = 21\nwrite_latency = 1\n"
                   "sync_read_latency = 13\n")
    with pytest.raises(ValueError, match="sync_read_latency and sync_per_word_latency"):
        Simulator(str(cfg))


def test_step_back_restores_sync_state(monkeypatch):
    import ui.server as ui_server

    sim = Simulator(AM261X_200_CFG)
    monkeypatch.setattr(ui_server, "sim", sim)
    sim.memory.write(CORE_SYNC_ADDR, b"\x01\x00\x00\x00")
    snap = ui_server._snapshot("pru0")
    sim.memory.write(CORE_SYNC_ADDR, b"\x00\x00\x00\x00")
    assert sim.core_sync.desynced
    ui_server._restore("pru0", snap)
    assert sim.core_sync.sync_enabled and not sim.core_sync.desynced
