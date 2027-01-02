"""Local INTC, R31 host-interrupt bits, IEP event and SLP wake-up.

Upstream issues: TexasInstruments/pru-simulator #98 (INTC) and #132 (SLP).

Every offset and event number below is a literal from the manuals, not read
back from the model:

* SPRUIM2J Table 14-10471 (ICSSG INTC registers): GLOBAL_ENABLE_HINT 0x10,
  STATUS_SET_INDEX 0x20, STATUS_CLR_INDEX 0x24, ENABLE_SET_INDEX 0x28,
  ENABLE_CLR_INDEX 0x2C, HINT_ENABLE_SET_INDEX 0x34, GLB_PRI_INTR 0x80,
  RAW_STATUS_REG0 0x200, ENA_STATUS_REG0 0x280, ENABLE_REG0 0x300,
  ENABLE_CLR_REG0 0x380, CH_MAP_REG0 0x400 (REG39 0x49C), HINT_MAP_REG0 0x800,
  PRI_HINT_REG0 0x900, POLARITY_REG0 0xD00, ENABLE_HINT_REG0 0x1500.
* SPRUIM2J 6.4.7.1: host 0 -> R31 bit 30, host 1 -> R31 bit 31 of PRU0/PRU1;
  hosts 10/11 -> the same bits of RTU_PRU0/1.  160 events, 20 channels, 20 hosts.
* SPRUJB6B 7.3.7: ICSSM has 64 events, 10 channels, 10 hosts, PRU0/1 only.
* Table 6-113: event 7 = pr<n>_iep_tim_cap_cmp_pend, events 16..31 =
  pr<n>_pru_mst_intr[0..15].  Table 6-67: R31 bit 5 + bits 3:0 -> mst_intr[x].
* Table 14-10066: PRU_WAKEUP_EN at CTRL block + 0x8 (PRU0 CTRL 0x22000).
"""

import copy
import os

import pytest

from simulator import Simulator

INTC = 0x00020000
PRU0_WAKEUP_EN = 0x00022008
IEP = 0x0002E000

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def w32(sim, addr, value):
    sim.memory.write(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))


def r32(sim, addr):
    return int.from_bytes(sim.memory.read(addr, 4)[0], "little")


def r31(sim, core="pru0"):
    return sim.cores[core].io_port.read_r31()


def route(sim, event, channel, host):
    """Map event -> channel -> host with the register layout of Tables
    14-10567/14-10687: 5-bit field at bit 8*(n%4) of register n//4."""
    reg = INTC + 0x400 + 4 * (event // 4)
    shift = 8 * (event % 4)
    w32(sim, reg, (r32(sim, reg) & ~(0x1F << shift)) | (channel << shift))
    reg = INTC + 0x800 + 4 * (channel // 4)
    shift = 8 * (channel % 4)
    w32(sim, reg, (r32(sim, reg) & ~(0x1F << shift)) | (host << shift))


def arm(sim, event, host, channel=None):
    """Route, enable the event and the host, and set the global enable."""
    route(sim, event, host if channel is None else channel, host)
    w32(sim, INTC + 0x28, event)        # ENABLE_SET_INDEX
    w32(sim, INTC + 0x34, host)         # HINT_ENABLE_SET_INDEX
    w32(sim, INTC + 0x10, 1)            # GLOBAL_ENABLE_HINT.ENABLE_HINT_ANY


@pytest.fixture
def sim(nominal_config):
    return Simulator(nominal_config)


@pytest.fixture
def sim_icssm(sim_config):
    return Simulator(sim_config(pru_clock_mhz=200, target="AM261x"))


# ---------------------------------------------------------------------------
# Register behaviour
# ---------------------------------------------------------------------------

def test_event_interface_is_sim_intc(sim):
    assert callable(sim.intc.raise_event) and callable(sim.intc.clear_event)
    sim.intc.raise_event(40)
    assert r32(sim, INTC + 0x204) == 1 << 8        # RAW_STATUS_REG1 bit 8
    sim.intc.clear_event(40)
    assert r32(sim, INTC + 0x204) == 0


def test_raw_status_ignores_enable_and_enabled_status_honours_it(sim):
    sim.intc.raise_event(5)
    assert r32(sim, INTC + 0x200) == 1 << 5         # raw: pending regardless
    assert r32(sim, INTC + 0x280) == 0              # enabled status: not enabled
    w32(sim, INTC + 0x300, 1 << 5)                  # ENABLE_REG0 W1S
    assert r32(sim, INTC + 0x280) == 1 << 5
    w32(sim, INTC + 0x380, 1 << 5)                  # ENABLE_CLR_REG0 W1C
    assert r32(sim, INTC + 0x300) == 0
    assert r32(sim, INTC + 0x280) == 0
    assert r32(sim, INTC + 0x200) == 1 << 5


def test_status_clear_by_write_one_and_by_index(sim):
    w32(sim, INTC + 0x300, 0b11)
    w32(sim, INTC + 0x200, 0b11)                    # RAW_STATUS W1S sets
    assert r32(sim, INTC + 0x280) == 0b11
    w32(sim, INTC + 0x280, 0b01)                    # write 1 clears (6.4.7.1.2.5)
    assert r32(sim, INTC + 0x280) == 0b10
    w32(sim, INTC + 0x24, 1)                        # STATUS_CLR_INDEX
    assert r32(sim, INTC + 0x280) == 0
    w32(sim, INTC + 0x20, 33)                       # STATUS_SET_INDEX
    assert r32(sim, INTC + 0x204) == 1 << 1


def test_channel_and_host_map_field_layout_and_reset(sim):
    assert r32(sim, INTC + 0x400) == 0 and r32(sim, INTC + 0x800) == 0
    w32(sim, INTC + 0x404, 0x0A090807)              # events 4..7 -> ch 7,8,9,10
    assert r32(sim, INTC + 0x404) == 0x0A090807
    w32(sim, INTC + 0x404, 0xFFFFFFFF)              # 5-bit fields only
    assert r32(sim, INTC + 0x404) == 0x1F1F1F1F
    w32(sim, INTC + 0x49C, 0x13121110)              # CH_MAP_REG39: events 156..159
    assert r32(sim, INTC + 0x49C) == 0x13121110
    w32(sim, INTC + 0x810, 0x13121110)              # HINT_MAP_REG4: channels 16..19
    assert r32(sim, INTC + 0x810) == 0x13121110


def test_polarity_reset_and_host_enable_register(sim):
    assert r32(sim, INTC + 0xD00) == 0xFFFFFFFF     # POLARITY reset FFFFFFFFh
    assert r32(sim, INTC + 0xD80) == 0              # TYPE reset 0h
    w32(sim, INTC + 0x34, 3)                        # HINT_ENABLE_SET_INDEX host 3
    w32(sim, INTC + 0x34, 11)
    assert r32(sim, INTC + 0x1500) == (1 << 3) | (1 << 11)
    w32(sim, INTC + 0x38, 3)                        # HINT_ENABLE_CLR_INDEX
    assert r32(sim, INTC + 0x1500) == 1 << 11


# ---------------------------------------------------------------------------
# Propagation to R31
# ---------------------------------------------------------------------------

def test_iep_cmp0_reaches_r31_bit30_and_sicr_clears_it(sim):
    arm(sim, event=7, host=0)
    w32(sim, IEP + 0x78, 50)                        # CMP0_REG0
    w32(sim, IEP + 0x70, 1 << 1)                    # CMP_CFG: CMP_EN bit 1 = CMP0
    w32(sim, IEP + 0x00, 0x551)                     # CNT_ENABLE, DEFAULT_INC 5
    core = sim.cores["pru0"]
    sim.load("pru0", "\n".join(["nop"] * 60) + "\nhalt")
    for _ in range(5):
        sim.step("pru0")
    assert r31(sim) & (1 << 30) == 0                # count 25 < 50: no hit yet
    for _ in range(35):
        sim.step("pru0")
    assert sim.iep.cmp_status & 1                   # IEP recorded the hit
    assert r31(sim) & (1 << 30)                     # ... and R31.b30 shows host 0
    assert r31(sim) & (1 << 31) == 0
    w32(sim, INTC + 0x24, 7)                        # STATUS_CLR_INDEX = SICR
    for _ in range(6):
        sim.step("pru0")
    assert r31(sim) & (1 << 30)                     # CMP_STATUS still set: stays
    w32(sim, IEP + 0x74, 1)                         # CMP_STATUS, write 1 to clear
    w32(sim, INTC + 0x24, 7)
    assert r31(sim) & (1 << 30)                     # R31 drops a few cycles later
    for _ in range(6):
        sim.step("pru0")
    assert r31(sim) & (1 << 30) == 0


def test_r31_bit_read_by_firmware_cycle_by_cycle(sim):
    arm(sim, event=7, host=0)
    sim.load("pru0", "loop:\n mov r1, r31\n qbbc loop, r1, 30\n ldi r2, 1\n halt")
    for _ in range(10):
        sim.step("pru0")
    assert sim.registers("pru0")[2] == 0
    sim.intc.raise_event(7)
    for _ in range(4):
        sim.step("pru0")
    assert sim.registers("pru0")[2] == 1


def test_disabled_event_does_not_propagate(sim):
    route(sim, 7, 0, 0)
    w32(sim, INTC + 0x34, 0)
    w32(sim, INTC + 0x10, 1)                        # host + GER on, event NOT enabled
    sim.intc.raise_event(7)
    assert r32(sim, INTC + 0x200) & (1 << 7)        # raw status is set
    assert r31(sim) & (1 << 30) == 0
    assert r32(sim, INTC + 0x80) >> 31 == 1         # GLB_NONE


def test_global_enable_off_blocks_everything(sim):
    arm(sim, 7, 0)
    arm(sim, 20, 1)
    w32(sim, INTC + 0x10, 0)                        # ENABLE_HINT_ANY = 0
    sim.intc.raise_event(7)
    sim.intc.raise_event(20)
    assert r31(sim) >> 30 == 0
    w32(sim, INTC + 0x10, 1)
    assert r31(sim) >> 30 == 0b11


def test_host_enable_off_blocks_that_host_only(sim):
    arm(sim, 7, 0)
    arm(sim, 20, 1)
    w32(sim, INTC + 0x38, 0)                        # disable host 0
    sim.intc.raise_event(7)
    sim.intc.raise_event(20)
    assert r31(sim) >> 30 == 0b10


def test_hipir_picks_lowest_channel_then_lowest_event(sim):
    # Channels 1, 2 and 5 all feed host 0 (HINT_MAP).  Event numbers are
    # chosen so event order and channel order disagree.
    route(sim, 20, 2, 0)
    route(sim, 9, 1, 0)
    route(sim, 30, 1, 0)
    route(sim, 3, 5, 0)
    route(sim, 2, 5, 0)
    for ev in (20, 9, 30, 3, 2):
        w32(sim, INTC + 0x28, ev)
        sim.intc.raise_event(ev)
    w32(sim, INTC + 0x34, 0)
    w32(sim, INTC + 0x10, 1)
    order = []
    for _ in range(5):
        pri = r32(sim, INTC + 0x900)                # PRI_HINT_REG0
        assert pri >> 31 == 0                       # NONE_HINT_0 clear
        assert r32(sim, INTC + 0x80) == pri         # GLB_PRI_INTR agrees
        order.append(pri & 0x3FF)
        w32(sim, INTC + 0x24, pri & 0x3FF)
    assert order == [9, 30, 20, 2, 3]
    assert r32(sim, INTC + 0x900) >> 31 == 1


def test_pri_hint_is_per_host(sim):
    route(sim, 20, 2, 0)
    route(sim, 9, 3, 1)
    for ev in (20, 9):
        w32(sim, INTC + 0x28, ev)
        sim.intc.raise_event(ev)
    assert r32(sim, INTC + 0x900) & 0x3FF == 20     # host 0
    assert r32(sim, INTC + 0x904) & 0x3FF == 9      # host 1
    assert r32(sim, INTC + 0x80) & 0x3FF == 20      # channel 2 beats channel 3


# ---------------------------------------------------------------------------
# PRU-generated events
# ---------------------------------------------------------------------------

def test_pru_r31_event_write_reaches_mapped_host(sim):
    # vec 5 -> pr<k>_pru_mst_intr[5] = system event 21 (Table 6-113);
    # route it to host 1 = R31 bit 31.
    arm(sim, event=21, host=1)
    sim.load("pru0", "ldi r31, 0x25\n" + "nop\n" * 8 + "halt")   # bit 5 valid | vec 5
    assert r31(sim) >> 31 == 0
    sim.step("pru0")
    assert r32(sim, INTC + 0x200) & (1 << 21)       # raw status is set at once
    for _ in range(5):                              # R31 shows it from the 6th instruction on
        assert r31(sim, "pru0") >> 31 == 0
        sim.step("pru0")
    assert r31(sim, "pru0") >> 31 == 1
    assert r31(sim, "pru1") >> 31 == 1              # both PRUs see host 1
    assert r31(sim, "rtu0") >> 30 == 0              # RTUs see hosts 10/11 only


def test_r31_write_without_valid_strobe_makes_no_event(sim):
    arm(sim, event=21, host=1)
    sim.load("pru0", "ldi r31, 0x05\nhalt")         # vec 5 but valid = 0
    sim.step("pru0")
    assert r32(sim, INTC + 0x200) == 0
    assert r31(sim) >> 30 == 0


def test_r31_event_vec_maps_to_events_16_to_31(sim):
    for vec in (0, 15):
        sim.load("pru0", f"ldi r31, {0x20 | vec}\nhalt")
        sim.reset("pru0")
        sim.step("pru0")
    assert r32(sim, INTC + 0x200) == (1 << 16) | (1 << 31)


def test_icssg_rtu_sees_hosts_10_and_11(sim):
    arm(sim, 7, 10)
    arm(sim, 8, 11)
    sim.intc.raise_event(7)
    sim.intc.raise_event(8)
    assert r31(sim, "rtu0") >> 30 == 0b11
    assert r31(sim, "rtu1") >> 30 == 0b11
    assert r31(sim, "pru0") >> 30 == 0
    assert sim.intc_host_state()["hosts"][10] == 1


def test_hosts_2_and_up_are_observable_by_the_harness(sim):
    arm(sim, 40, 5)
    sim.raise_intc_event(40)
    state = sim.intc_host_state()
    assert state["hosts"][5] == 1
    assert sum(state["hosts"]) == 1
    assert r31(sim) >> 30 == 0                      # not wired to R31
    sim.clear_intc_event(40)
    assert sim.intc_host_state()["hosts"][5] == 0


# ---------------------------------------------------------------------------
# SLP (#132)
# ---------------------------------------------------------------------------

SLEEP_LOOP = """
 ldi r10.w0, 0
 ldi r10.w2, 2
loop:
 slp 1
 add r1, r1, 1
 ldi r5, 7
 sbbo &r5, r10, 0x24, 4
 jmp loop
"""


def _sleeper(sim):
    arm(sim, event=7, host=0)
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)               # wake on R31 bit 30
    sim.load("pru0", SLEEP_LOOP)


def test_slp_idles_without_retiring_instructions(sim):
    _sleeper(sim)
    core = sim.cores["pru0"]
    for _ in range(5):
        sim.step("pru0")
    assert core.sleeping
    retired, cycles = core.counters.instruction_count, core.counters.cycles
    for _ in range(100):
        sim.step("pru0")
    assert core.counters.instruction_count == retired
    assert core.counters.cycles == cycles + 100     # time still passes
    assert sim.registers("pru0")[1] == 0
    assert core.halted is False


def test_slp_wakes_exactly_once_per_event(sim):
    _sleeper(sim)
    for _ in range(5):
        sim.step("pru0")
    for expected in (1, 2, 3):
        sim.raise_intc_event(7)
        for _ in range(60):
            sim.step("pru0")
        assert sim.registers("pru0")[1] == expected
        assert sim.cores["pru0"].sleeping
    for _ in range(60):
        sim.step("pru0")
    assert sim.registers("pru0")[1] == 3            # no event, no wake


def test_slp_ignores_event_not_enabled_in_wakeup_en(sim):
    _sleeper(sim)
    w32(sim, PRU0_WAKEUP_EN, 1 << 31)               # only host 1 may wake
    for _ in range(5):
        sim.step("pru0")
    sim.raise_intc_event(7)                         # host 0 -> bit 30
    for _ in range(60):
        sim.step("pru0")
    assert sim.cores["pru0"].sleeping
    assert sim.registers("pru0")[1] == 0
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    for _ in range(60):
        sim.step("pru0")
    assert sim.registers("pru0")[1] == 1


def test_slp_ignores_event_that_is_disabled_in_intc(sim):
    _sleeper(sim)
    w32(sim, INTC + 0x2C, 7)                        # ENABLE_CLR_INDEX
    for _ in range(5):
        sim.step("pru0")
    sim.raise_intc_event(7)
    for _ in range(60):
        sim.step("pru0")
    assert sim.cores["pru0"].sleeping


def test_slp_wakes_from_iep_compare(sim):
    _sleeper(sim)
    w32(sim, IEP + 0x78, 400)
    w32(sim, IEP + 0x70, 1 << 1)
    w32(sim, IEP + 0x00, 0x551)                     # 5 counts per cycle: hit at cycle 80
    for _ in range(40):
        sim.step("pru0")
    assert sim.cores["pru0"].sleeping and sim.registers("pru0")[1] == 0
    for _ in range(80):
        sim.step("pru0")
    assert sim.registers("pru0")[1] >= 1        # CMP_STATUS holds event 7


def test_halt_stays_permanent_and_ignores_events(sim):
    arm(sim, 7, 0)
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    sim.load("pru0", "halt\nadd r1, r1, 1\nhalt")
    sim.step("pru0")
    sim.raise_intc_event(7)
    for _ in range(20):
        sim.step("pru0")
    assert sim.cores["pru0"].halted
    assert sim.registers("pru0")[1] == 0


def test_run_stops_at_slp_when_nothing_can_wake_it(sim):
    sim.load("pru0", "slp 0\nadd r1, r1, 1\nhalt")
    steps = sim.cores["pru0"].run(1000)
    assert steps == 1
    assert sim.cores["pru0"].sleeping


# ---------------------------------------------------------------------------
# ICSSM versus ICSSG sizes
# ---------------------------------------------------------------------------

def test_icssm_has_64_events_10_channels_10_hosts(sim_icssm):
    assert sim_icssm.intc_host_state()["events"] == 64
    assert sim_icssm.intc_host_state()["channels"] == 10
    assert len(sim_icssm.intc_host_state()["hosts"]) == 10
    sim_icssm.raise_intc_event(63)
    with pytest.raises(ValueError):
        sim_icssm.raise_intc_event(64)
    # CH_MAP has 16 registers (64 events / 4), REG16 does not exist.
    w32(sim_icssm, INTC + 0x43C, 0x1F1F1F1F)        # CH_MAP_REG15 exists
    assert r32(sim_icssm, INTC + 0x43C) == 0x1F1F1F1F
    w32(sim_icssm, INTC + 0x440, 0x1F1F1F1F)        # REG16 does not
    assert r32(sim_icssm, INTC + 0x440) == 0
    # HINT_MAP has 3 registers for 10 channels; channel 10 does not exist.
    w32(sim_icssm, INTC + 0x808, 0x1F1F1F1F)
    assert r32(sim_icssm, INTC + 0x808) == 0x00001F1F
    w32(sim_icssm, INTC + 0x80C, 0x1F)
    assert r32(sim_icssm, INTC + 0x80C) == 0


def test_icssg_has_160_events_20_channels_20_hosts(sim):
    state = sim.intc_host_state()
    assert (state["events"], state["channels"], len(state["hosts"])) == (160, 20, 20)
    sim.raise_intc_event(159)
    with pytest.raises(ValueError):
        sim.raise_intc_event(160)
    assert r32(sim, INTC + 0x210) == 1 << 31        # RAW_STATUS_REG4 bit 31


def test_icssm_pru_cores_get_hosts_0_and_1_and_no_rtu(sim_icssm):
    assert "rtu0" not in sim_icssm.cores
    arm(sim_icssm, 7, 0)
    arm(sim_icssm, 8, 1)
    sim_icssm.raise_intc_event(7)
    sim_icssm.raise_intc_event(8)
    assert r31(sim_icssm, "pru0") >> 30 == 0b11
    assert r31(sim_icssm, "pru1") >> 30 == 0b11


def test_icssm_iep_compare_reaches_r31(sim_icssm):
    arm(sim_icssm, 7, 0)
    w32(sim_icssm, IEP + 0x78, 50)
    w32(sim_icssm, IEP + 0x70, 1 << 1)
    w32(sim_icssm, IEP + 0x00, 0x551)
    sim_icssm.load("pru0", "\n".join(["nop"] * 40) + "\nhalt")
    for _ in range(40):
        sim_icssm.step("pru0")
    assert r31(sim_icssm) & (1 << 30)


def test_hard_reset_clears_intc(sim):
    arm(sim, 7, 0)
    sim.raise_intc_event(7)
    assert r31(sim) >> 30
    sim.hard_reset()
    assert r31(sim) >> 30 == 0
    assert r32(sim, INTC + 0x10) == 0


def test_step_back_snapshot_restores_intc_and_sleep_state(sim):
    from ui import server as ui_server
    _sleeper(sim)
    old = ui_server.sim
    ui_server.sim = sim
    try:
        for _ in range(2):
            sim.step("pru0")
        snap = ui_server._snapshot("pru0")          # before SLP: awake
        for _ in range(3):
            sim.step("pru0")
        assert sim.cores["pru0"].sleeping
        w32(sim, PRU0_WAKEUP_EN, 0x55)
        w32(sim, INTC + 0x2C, 7)                    # disable event 7 after the snapshot
        sim.intc.raise_event(12)
        ui_server._restore("pru0", snap)
    finally:
        ui_server.sim = old
    assert not sim.cores["pru0"].sleeping
    assert sim.cores["pru0"].wakeup_en == 1 << 30
    assert r32(sim, INTC + 0x300) == 1 << 7         # event 7 enable is back
    assert r32(sim, INTC + 0x200) == 0              # event 12 raised later is gone


def test_mcp_tools_raise_clear_and_observe_hosts(sim_config):
    from mcp_server.server import PRUSimulatorMCP
    mcp = PRUSimulatorMCP(config_path=sim_config(pru_clock_mhz=200))
    sim = mcp.sim
    arm(sim, 40, 5)
    assert mcp.pru_intc_raise_event(event=40) == {"ok": True, "event": 40}
    state = mcp.pru_intc_state()
    assert state["hosts"][5] == 1 and state["r31"]["pru0"] == 0
    mcp.pru_intc_clear_event(event=40)
    assert mcp.pru_intc_state()["hosts"][5] == 0
    with pytest.raises(ValueError):
        mcp.pru_intc_raise_event(event=160)
    assert mcp.pru_step("pru0")["sleeping"] is False

# ---------------------------------------------------------------------------
# Event sources and bus/mode corner cases
# ---------------------------------------------------------------------------

def test_iep_capture_raises_event_7(sim):
    arm(sim, event=7, host=0)
    sim.iep.cap_cfg |= 1                             # enable capture slot 0
    assert r31(sim) & (1 << 30) == 0
    sim.iep.capture_event(0)
    assert sim.iep.cap_valid(0)
    assert r31(sim) & (1 << 30)


def test_iep_tick_path_compare_raises_event_7(sim):
    arm(sim, event=7, host=0)
    sim.iep.compare[0] = 3
    w32(sim, IEP + 0x70, 1 << 1)                     # CMP_CFG: CMP0 enabled
    w32(sim, IEP + 0x00, 0x111)                      # CNT_ENABLE, DEFAULT_INC 1
    for _ in range(2):
        sim.iep.tick()
    assert r31(sim) & (1 << 30) == 0
    sim.iep.tick()                                   # count reaches 3
    assert sim.iep.cmp_status & 1
    assert r31(sim) & (1 << 30)


def test_iep_compare_interrupt_survives_pwm_status_auto_clear(sim):
    arm(sim, event=7, host=0)
    w32(sim, 0x00026040, 1 << 16)                    # ICSSG_SA_MX.PWM_EFC_EN
    w32(sim, IEP + 0x78, 3)                         # CMP0 active threshold
    w32(sim, IEP + 0x70, 1 << 1)                    # CMP0 enabled
    w32(sim, IEP + 0x00, 0x111)                     # CNT_ENABLE, DEFAULT_INC 1
    sim.iep.tick()
    sim.iep.tick()
    assert r31(sim) & (1 << 30) == 0
    sim.iep.tick()
    assert sim.iep.cmp_status & 1
    assert r31(sim) & (1 << 30)
    sim.iep.tick()
    assert sim.iep.cmp_status & 1 == 0
    assert r31(sim) & (1 << 30)                     # INTC latches independently


def test_intc_byte_and_halfword_writes_keep_other_bytes(sim):
    w32(sim, INTC + 0x400, 0x04030201)               # CH_MAP_REG0, four 5-bit fields
    sim.memory.write(INTC + 0x401, bytes([0x07]))    # sb to byte 1 only
    assert r32(sim, INTC + 0x400) == 0x04030701
    sim.memory.write(INTC + 0x402, (0x0A09).to_bytes(2, "little"))   # sh to upper half
    assert r32(sim, INTC + 0x400) == 0x0A090701


def test_core_reset_clears_wakeup_en(sim):
    core = sim.cores["pru0"]
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    assert core.wakeup_en == 1 << 30
    core.reset()
    assert core.wakeup_en == 0


def test_r31_intc_bits_visible_in_perif_and_sd_modes(sim):
    arm(sim, event=7, host=0)
    sim.raise_intc_event(7)
    port = sim.cores["pru0"].io_port
    assert r31(sim) & (1 << 30)                      # GPI mode
    port.perif.enabled = True
    assert r31(sim) & (1 << 30)                      # peripheral mode
    port.perif.enabled = False
    port.sd_filter.sd_en = True
    assert r31(sim) & (1 << 30)                      # sigma-delta mode


# ---------------------------------------------------------------------------
# Review follow-ups (PR 135)
# ---------------------------------------------------------------------------

def test_run_drains_the_task_ring_of_a_sleeping_rtu():
    from tests.test_task_ring_accelerator import (
        SETUP_ASM, fill_source_table, make_core, make_memory, ptr)
    bus = make_memory()
    fill_source_table(bus)
    core = make_core(SETUP_ASM + """
    ldi32 r2, 0x00030009
    xout 0x72, &r2, 4
    slp 1
    halt
""", bus=bus)
    core.run(max_steps=1000)
    assert core.sleeping and not core.halted
    assert core.task_ring.busy is False
    assert core.task_ring.wrt_ptr == ptr(2)


def test_sleeping_core_wakes_on_sigma_delta_valid(sim):
    w32(sim, PRU0_WAKEUP_EN, 1 << 28)               # R31[28]: SD data valid
    sim.load("pru0", "ldi32 r30, 0x02000000\nslp 1\nldi r1, 1\nhalt")   # sd_en
    for _ in range(3):
        sim.step("pru0")
    core = sim.cores["pru0"]
    assert core.sleeping and not r31(sim) & (1 << 28)
    sim.step("pru0", 5000)
    assert core.halted and sim.registers("pru0")[1] == 1


@pytest.mark.parametrize("offset,data,left", [
    (0x380, b"\x01", 0x01010100),
    (0x382, b"\x01\x00", 0x01000101),
])
@pytest.mark.parametrize("base", [0x000, -0x100])    # ENABLE_CLR, ENA_STATUS
@pytest.mark.parametrize("reg", [0, 1, 4])           # REG0, REG1, last ICSSG one
def test_partial_write_one_to_clear_touches_only_written_lanes(
        sim, reg, base, offset, data, left):
    all_four = 0x01010101                            # bits 0, 8, 16, 24
    word = 4 * reg
    w32(sim, INTC + 0x200 + word, all_four)          # raw
    w32(sim, INTC + 0x300 + word, all_four)          # enable
    sim.memory.write(INTC + offset + base + word, data)
    cleared = (0x300 if base == 0 else 0x200) + word
    kept = (0x200 if base == 0 else 0x300) + word
    assert r32(sim, INTC + cleared) == left
    assert r32(sim, INTC + kept) == all_four


ASLEEP = "ldi r1, 1\nslp 0\nldi r1, 2\nhalt"        # WAKEUP_EN stays 0


def _mcp(sim_config):
    from mcp_server.server import PRUSimulatorMCP
    return PRUSimulatorMCP(config_path=sim_config(pru_clock_mhz=200))


@pytest.mark.parametrize("source", [ASLEEP, "ldi r1, 1\nslp 0"])
def test_mcp_run_until_halt_stops_at_a_sleep_with_no_wake(sim_config, source):
    mcp = _mcp(sim_config)
    assert mcp.pru_load(source, "pru0")["success"]
    result = mcp.pru_run_until("pru0", max_steps=500)
    assert result["reason"] == "sleeping" and result["condition_met"] is False
    assert result["cycles"] == 2


def test_mcp_run_until_cycles_still_counts_sleep_cycles(sim_config):
    mcp = _mcp(sim_config)
    mcp.pru_load(ASLEEP, "pru0")
    assert mcp.pru_run_until("pru0", "cycles>50", max_steps=500)["reason"] == (
        "condition_met")


def test_mcp_run_until_halt_keeps_waiting_when_a_wake_is_enabled(sim_config):
    mcp = _mcp(sim_config)
    mcp.pru_load(ASLEEP.replace("slp 0", "slp 1"), "pru0")
    w32(mcp.sim, PRU0_WAKEUP_EN, 1 << 30)
    assert mcp.pru_run_until("pru0", max_steps=50)["reason"] == "max_steps"


def test_mcp_run_until_halt_stops_when_slp_was_the_last_instruction(sim_config):
    mcp = _mcp(sim_config)
    mcp.pru_load("ldi r1, 1\nslp 0", "pru0")
    w32(mcp.sim, PRU0_WAKEUP_EN, 1 << 30)            # enabled, nothing to resume
    result = mcp.pru_run_until("pru0", max_steps=50)
    assert result["reason"] == "sleeping" and result["cycles"] == 2


@pytest.mark.parametrize("condition_core", ["pru0", "pru1"])
def test_mcp_multicore_halt_reports_sleeping(sim_config, condition_core):
    mcp = _mcp(sim_config)
    for core in ("pru0", "pru1"):
        mcp.pru_load("slp 0\nhalt", core)           # asleep for good too
    mcp.pru_load(ASLEEP, condition_core)
    result = mcp.pru_run_until_multicore(
        "pru0", "pru1", condition_core=condition_core, max_steps=500)
    assert result["reason"] == "sleeping" and result["success"] is False
    assert result["lead_steps"] < 10


def test_mcp_multicore_reports_sleeping_on_the_last_allowed_step(sim_config):
    mcp = _mcp(sim_config)
    mcp.pru_load(ASLEEP, "pru0")
    mcp.pru_load("halt", "pru1")
    result = mcp.pru_run_until_multicore("pru0", "pru1", max_steps=2)
    assert result["reason"] == "sleeping" and result["lead_steps"] == 2


# One PRU sleeps with R31 bit 30 already asserted; the other enables its wake later.
ARM_OTHER = """
    ldi r1, 20
wait:
    sub r1, r1, 1
    qbne wait, r1, 0
    ldi32 r2, {wakeup_en}
    ldi32 r3, 0x40000000
    sbbo &r3, r2, 0, 4
loop:
    jmp loop
"""
SLEEPER = "slp 1\nldi r1, 7\nhalt"


def _load_cross_core_wake(sim, sleeper="pru1"):
    other = "pru0" if sleeper == "pru1" else "pru1"
    wakeup_en = {"pru0": PRU0_WAKEUP_EN, "pru1": 0x00024008}[sleeper]
    arm(sim, 16, 0)
    sim.raise_intc_event(16)
    sim.load(other, ARM_OTHER.format(wakeup_en=wakeup_en))
    sim.load(sleeper, SLEEPER)
    assert r31(sim, sleeper) & (1 << 30)


@pytest.mark.parametrize("lead,follow", [("pru0", "pru1"), ("pru1", "pru0")])
def test_mcp_multicore_waits_for_another_core_to_arm_the_wake(
        sim_config, lead, follow):
    mcp = _mcp(sim_config)
    _load_cross_core_wake(mcp.sim)
    result = mcp.pru_run_until_multicore(
        lead, follow, condition_core="pru1", max_steps=500)
    assert result["reason"] == "halted" and result["success"] is True
    assert mcp.sim.registers("pru1")[1] == 7


def test_vcd_export_stops_at_a_sleep_with_no_wake(sim, tmp_path):
    from mcp_server.vcd_export import export_pin_waveform
    sim.load("pru0", ASLEEP)
    result = export_pin_waveform(sim, "pru0", str(tmp_path / "w.vcd"), max_steps=500)
    assert result["stop_reason"] == "sleeping" and result["complete"] is False
    assert result["steps_executed"] == 2


def test_headless_runner_cycle_condition_counts_sleep_cycles(tmp_path):
    from tests.test_headless_runner import invoke
    source = tmp_path / "sleep.asm"
    source.write_text(ASLEEP + "\n", encoding="utf-8")
    _, payload = invoke("--assembly", source, "--core", "pru0", "--max-steps", 500,
                        "--until", "cycles>=50")
    assert payload["reason"] == "condition_met"


def test_headless_runner_stops_at_a_sleep_with_no_wake(tmp_path):
    from tests.test_headless_runner import invoke
    source = tmp_path / "sleep.asm"
    source.write_text(ASLEEP + "\n", encoding="utf-8")
    _, payload = invoke("--assembly", source, "--core", "pru0", "--max-steps", 500)
    assert payload["reason"] == "condition_unmet"
    assert payload["state"]["steps"] == 2


@pytest.mark.parametrize("action", ["run", "run_multicore"])
def test_dashboard_run_stops_at_a_sleep_with_no_wake(sim, monkeypatch, action):
    from fastapi.testclient import TestClient
    from ui import server as ui_server
    monkeypatch.setattr(ui_server, "sim", sim)
    monkeypatch.setattr(ui_server, "_execution_cores",
                        ["pru0"] if action == "run" else ["pru0", "pru1"])
    ui_server._clear_history()
    sim.load("pru0", ASLEEP)
    sim.load("pru1", "slp 0\nhalt")                 # neither core halts
    with TestClient(ui_server.app).websocket_connect("/ws") as ws:
        _dashboard_run(ws, action, "pru0", ["pru1"], 500)
        assert ui_server._execution_owner is None   # the dashboard stops asking
    assert sim.cores["pru0"].counters.cycles == 2


def _dashboard_run(ws, action, core, partners, max_steps):
    ws.send_json({"action": "start_execution", "mode": "run", "request_id": 1})
    ws.send_json({"action": action, "core": core, "partners": partners,
                  "max_steps": max_steps, "managed": True})
    ws.send_json({"action": "marker"})              # answered after the run
    while ws.receive_json().get("tag") != "ws":
        pass


# The dashboard leads with pru0.  Sleeper as lead: one batch must reach the wake.
# Sleeper as follower: a batch that ends before the wake is enabled must leave the
# dashboard running.
@pytest.mark.parametrize("sleeper,max_steps,halts", [
    ("pru0", 500, True), ("pru1", 5, False)])
def test_dashboard_multicore_run_waits_for_a_cross_core_wake(
        sim, monkeypatch, sleeper, max_steps, halts):
    from fastapi.testclient import TestClient
    from ui import server as ui_server
    monkeypatch.setattr(ui_server, "sim", sim)
    monkeypatch.setattr(ui_server, "_execution_cores", ["pru0", "pru1"])
    ui_server._clear_history()
    _load_cross_core_wake(sim, sleeper)
    with TestClient(ui_server.app).websocket_connect("/ws") as ws:
        _dashboard_run(ws, "run_multicore", "pru0", ["pru1"], max_steps)
        if halts:
            assert sim.cores[sleeper].halted
        else:
            assert sim.cores[sleeper].sleeping
            assert ui_server._execution_owner is not None


def test_slp0_does_not_wake_on_r31(sim):
    arm(sim, 16, 0)
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    sim.load("pru0", "slp 0\nadd r1, r1, 1\nhalt")
    sim.raise_intc_event(16)
    for _ in range(20):
        sim.step("pru0")
    assert sim.cores["pru0"].asleep_for_good
    assert sim.registers("pru0")[1] == 0


def test_r31_write_with_bit4_set_raises_nothing(sim):
    sim.load("pru0", "ldi r31.b0, 0x35\nhalt")
    sim.step("pru0")
    assert r32(sim, INTC + 0x200) == 0


def test_event7_status_register_clear_is_held_by_cmp_status(sim):
    w32(sim, IEP + 0x78, 50)                        # CMP0_REG0
    w32(sim, IEP + 0x70, 1 << 1)                    # CMP_EN bit 1 = CMP0
    w32(sim, IEP + 0x00, 0x551)
    w32(sim, INTC + 0x28, 7)                        # ENABLE_SET_INDEX
    sim.load("pru0", "\n".join(["nop"] * 40) + "\nhalt")
    for _ in range(40):
        sim.step("pru0")
    sim.raise_intc_event(16)
    w32(sim, INTC + 0x280, 1 << 7 | 1 << 16)        # ENA_STATUS_REG0, write 1 clears
    assert r32(sim, INTC + 0x200) == 1 << 7         # 16 cleared, 7 held
    w32(sim, IEP + 0x74, 1)
    assert r32(sim, INTC + 0x200) == 1 << 7         # event stays until it is cleared
    w32(sim, INTC + 0x280, 1 << 7)
    assert r32(sim, INTC + 0x200) == 0


def test_clearing_another_event_does_not_raise_event7(sim):
    """CMP_STATUS can be set without an event 7; no INTC clear may add one."""
    w32(sim, IEP + 0x70, 1 << 1)                    # CMP0 = 0 = COUNT: status only
    assert sim.iep.cmp_status & 1
    before = r32(sim, INTC + 0x200) & (1 << 7)
    sim.raise_intc_event(16)
    w32(sim, INTC + 0x24, 16)                       # STATUS_CLR_INDEX
    assert r32(sim, INTC + 0x200) == before


def test_event7_hold_follows_the_copied_simulator(sim):
    twin = copy.deepcopy(sim)
    twin.iep.cmp_status = 1
    for s in (sim, twin):
        s.raise_intc_event(7)
        w32(s, INTC + 0x24, 7)
    assert r32(sim, INTC + 0x200) == 0              # the original has no compare hit
    assert r32(twin, INTC + 0x200) == 1 << 7


def test_step_back_snapshot_keeps_slp0_unwakeable(sim):
    from ui import server as ui_server
    core = sim.cores["pru0"]
    arm(sim, 16, 0)
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    sim.load("pru0", "slp 0\nadd r1, r1, 1\nhalt")
    sim.step("pru0")
    snap = ui_server._snapshot_core(core)
    core.reset()
    assert not core.sleep_no_wake
    ui_server._restore_core(core, snap)
    sim.raise_intc_event(16)
    sim.step("pru0")
    assert core.sleeping and core.asleep_for_good


def test_unload_wakes_a_sleeping_core_for_the_next_program(sim):
    core = sim.cores["pru0"]
    assert sim.load("pru0", "slp 0\nhalt") == []
    core.run(10)
    assert core.sleeping and core.sleep_no_wake
    sim.unload("pru0")
    assert not core.sleeping and not core.sleep_no_wake
    assert sim.load("pru0", "ldi r1, 5\nhalt") == []
    core.run(10)
    assert core.halted and core.registers.read_full(1) == 5


def test_dashboard_run_ends_when_the_core_sleeps_for_good(sim, monkeypatch):
    import ui.server as srv

    monkeypatch.setattr(srv, "sim", sim)
    owner = object()
    monkeypatch.setattr(srv, "_execution_owner", owner)
    stopped = []
    monkeypatch.setattr(srv, "_stop_execution", lambda: stopped.append(True))
    monkeypatch.setattr(srv, "_publish_updates", lambda *args, **kwargs: None)
    assert sim.load("pru0", "slp 0\nhalt") == []
    srv._publish_step_updates(owner, ["pru0"])
    assert stopped == []
    sim.cores["pru0"].run(10)
    srv._publish_step_updates(owner, ["pru0"])
    assert stopped == [True]
