"""INTC timing on an AM2434 (LP-AM243, ICSSG0 PRU0 at 250 MHz): words measured on the board.

Each case runs 16 back-to-back `mov rN, r31` after a trigger instruction and keeps R31 bits
31..30 of every sample, two bits per sample (sample k at bits 2k+1..2k, bit 2k = R31 bit 30).
The expected words below are the ones the board returned, not ones computed from the model.
@foxredlabs measured the same instruction counts at 200 MHz (6th instruction after an R31
event write, 3rd after an indexed set or clear), so the lag is counted in PRU cycles.

Events 16..31 raised by an R31 write reach R31 on the 6th instruction after the write, events
raised or cleared through INTC registers on the 3rd (an SBBO takes 2 cycles in the model).
"""

import copy

import pytest

from simulator import Simulator

INTC = 0x00020000
IEP = 0x0002E000
PRU0_WAKEUP_EN = 0x00022008


def w32(sim, addr, value):
    sim.memory.write(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))


def r32(sim, addr):
    return int.from_bytes(sim.memory.read(addr, 4)[0], "little")


def arm(sim, plan):
    """plan: event -> (channel, host).  Maps, enables events and hosts, sets the global enable."""
    for event, (channel, host) in plan.items():
        reg = INTC + 0x400 + 4 * (event // 4)
        w32(sim, reg, r32(sim, reg) | channel << 8 * (event % 4))
        reg = INTC + 0x800 + 4 * (channel // 4)
        w32(sim, reg, r32(sim, reg) | host << 8 * (channel % 4))
        w32(sim, INTC + 0x28, event)
        w32(sim, INTC + 0x34, host)
    w32(sim, INTC + 0x10, 1)


CHAIN = "\n".join(f"mov r{2 + k}, r31" for k in range(16))


def packed(sim, core="pru0"):
    regs = sim.registers(core)
    return sum((regs[2 + k] >> 30) << 2 * k for k in range(16))


def run_chain(sim, prefix):
    sim.load("pru0", prefix + "\n" + CHAIN + "\nhalt")
    sim.cores["pru0"].run(1000)
    assert sim.cores["pru0"].halted
    return packed(sim)


@pytest.fixture
def sim(nominal_config):
    return Simulator(nominal_config)


def r31_write(vec_byte):
    return f"ldi r31.b0, 0x{vec_byte:02x}"


def store(addr, value):
    return f"ldi32 r24, 0x{addr:08x}\nldi32 r25, 0x{value:08x}\nsbbo &r25, r24, 0, 4"


@pytest.mark.parametrize("plan, write, word", [
    ({16: (0, 0)}, 0x20, 0x55555400),     # c1_r31_evt: host 0, R31 bit 30 from sample 5
    ({17: (1, 1)}, 0x21, 0xAAAAA800),     # c1_r31_b31: host 1, R31 bit 31 from sample 5
    ({31: (0, 0)}, 0x2F, 0x55555400),     # c1_ev31
])
def test_r31_event_write_shows_on_the_sixth_instruction(sim, plan, write, word):
    arm(sim, plan)
    assert run_chain(sim, r31_write(write)) == word


@pytest.mark.parametrize("address, value", [
    (INTC + 0x20, 16),                    # c1_idx: STATUS_SET_INDEX
    (INTC + 0x200, 1 << 16),              # c1_raw_w1s: RAW_STATUS_REG0 write 1 to set
])
def test_indexed_and_raw_set_show_on_the_third_instruction(sim, address, value):
    arm(sim, {16: (0, 0)})
    assert run_chain(sim, store(address, value)) == 0x55555550


@pytest.mark.parametrize("address, value", [
    (INTC + 0x24, 16),                    # c2_single: STATUS_CLR_INDEX
    (INTC + 0x280, 1 << 16),              # c2_ena_w1c: ENA_STATUS_REG0 write 1 to clear
])
def test_clear_drops_r31_on_the_third_instruction(sim, address, value):
    arm(sim, {16: (0, 0)})
    prefix = r31_write(0x20) + "\n" + "nop\n" * 40 + store(address, value)
    assert run_chain(sim, prefix) == 0x5


def test_two_hosts_raised_by_consecutive_writes_keep_their_own_lag(sim):
    # c3_hosts: the first write is two instructions before sample 0, the second one instruction
    arm(sim, {16: (2, 0), 17: (3, 1)})
    assert run_chain(sim, r31_write(0x20) + "\n" + r31_write(0x21)) == 0xFFFFFD00


def test_raw_status_register_is_not_delayed(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\nhalt")
    sim.step("pru0")
    assert r32(sim, INTC + 0x200) == 1 << 16
    assert sim.registers("pru0")[0] == 0 and sim.cores["pru0"].io_port.read_r31() >> 30 == 0


def test_compare_enabled_below_the_count_raises_event_7(sim):
    # c4_cmp_below: the board read RAW_STATUS bit 7 set and CMP_STATUS 1 in 3 of 3 repetitions
    arm(sim, {7: (0, 0)})
    w32(sim, IEP + 0x00, 0x551)                     # CNT_ENABLE, DEFAULT_INC 5
    sim.iep.count = 100
    w32(sim, IEP + 0x78, 0)                         # CMP0 = 0, below the count
    w32(sim, IEP + 0x74, 0xFFFF)
    assert r32(sim, INTC + 0x200) & 0x80 == 0
    w32(sim, IEP + 0x70, 1 << 1)                    # CMP_EN
    assert r32(sim, IEP + 0x74) == 1
    assert r32(sim, INTC + 0x200) & 0x80


def test_event_7_from_the_enable_write_is_held_while_cmp_status_is_set(sim):
    arm(sim, {7: (0, 0)})
    w32(sim, IEP + 0x00, 0x551)
    sim.iep.count = 100
    w32(sim, IEP + 0x78, 0)
    w32(sim, IEP + 0x70, 1 << 1)
    w32(sim, INTC + 0x24, 7)
    assert r32(sim, INTC + 0x200) & 0x80            # c2_src_active: the clear has no effect
    w32(sim, IEP + 0x70, 0)
    w32(sim, IEP + 0x74, 1)
    w32(sim, INTC + 0x24, 7)
    assert r32(sim, INTC + 0x200) & 0x80 == 0


# --- the lag has to survive copies, step-back and several cores -----------------------------

def _visible_after(sim, core, steps):
    out = []
    for _ in range(steps):
        out.append(sim.cores[core].io_port.read_r31() >> 30 & 1)
        sim.step(core)
    return out


def test_lag_is_the_same_in_a_copied_simulator(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 10 + "halt")
    sim.step("pru0")
    twin = copy.deepcopy(sim)                       # copied while the event is in flight
    assert _visible_after(twin, "pru0", 7) == [0, 0, 0, 0, 0, 1, 1]
    assert _visible_after(sim, "pru0", 7) == [0, 0, 0, 0, 0, 1, 1]


def test_original_and_copy_do_not_share_the_pending_change(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 10 + "halt")
    sim.step("pru0")
    twin = copy.deepcopy(sim)
    for _ in range(6):
        twin.step("pru0")
    assert twin.cores["pru0"].io_port.read_r31() >> 30 & 1
    assert sim.cores["pru0"].io_port.read_r31() >> 30 & 1 == 0


def test_step_back_snapshot_restores_a_change_in_flight(sim):
    from ui import server as ui_server
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 10 + "halt")
    old = ui_server.sim
    ui_server.sim = sim
    try:
        sim.step("pru0")
        snap = ui_server._snapshot("pru0")          # the event is raised, R31 does not show it yet
        for _ in range(8):
            sim.step("pru0")
        assert sim.cores["pru0"].io_port.read_r31() >> 30 & 1
        ui_server._restore("pru0", snap)
        assert sim.cores["pru0"].io_port.read_r31() >> 30 & 1 == 0
        assert _visible_after(sim, "pru0", 6) == [0, 0, 0, 0, 0, 1]
    finally:
        ui_server.sim = old


def test_other_core_sees_the_event_after_the_same_lag(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\nhalt")
    sim.load("pru1", "nop\n" * 12 + "halt")
    sim.step("pru0")
    assert _visible_after(sim, "pru1", 7) == [0, 0, 0, 0, 0, 0, 1]


def test_core_reset_does_not_strand_a_change_in_flight(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru0", "nop\n" * 20 + r31_write(0x20) + "\nnop\nhalt")
    for _ in range(21):
        sim.step("pru0")
    assert sim.cores["pru0"].io_port.read_r31() >> 30 & 1 == 0   # still in flight
    sim.cores["pru0"].reset()                       # cycle counter back to 0
    assert sim.cores["pru0"].io_port.read_r31() >> 30 & 1


def test_sleeping_core_wakes_after_the_lag(sim):
    arm(sim, {16: (0, 0)})
    w32(sim, PRU0_WAKEUP_EN, 1 << 30)
    sim.load("pru0", "slp 1\nadd r1, r1, 1\nhalt")
    sim.step("pru0")
    assert sim.cores["pru0"].sleeping
    sim.intc.raise_event(16, lag=6)
    for _ in range(5):
        sim.step("pru0")
        assert sim.cores["pru0"].sleeping
    sim.step("pru0")
    sim.step("pru0")
    assert not sim.cores["pru0"].sleeping


def test_event_without_lag_does_not_wait_behind_a_lagged_one(sim):
    # An R31 event write to host 0 is in flight when a harness event for host 1 arrives.
    arm(sim, {16: (0, 0), 20: (1, 1)})
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 10 + "halt")
    sim.step("pru0")
    sim.raise_intc_event(20)
    assert sim.cores["pru0"].io_port.read_r31() >> 30 == 2      # host 1 at once, host 0 not yet
    for _ in range(5):
        sim.step("pru0")
    assert sim.cores["pru0"].io_port.read_r31() >> 30 == 3


def test_clear_does_not_overtake_the_set_of_the_same_event(sim):
    # Set with lag 6, then a clear with lag 4 one cycle later: R31 must end up low.
    arm(sim, {16: (0, 0)})
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 20 + "halt")
    sim.step("pru0")
    w32(sim, INTC + 0x24, 16)
    for _ in range(12):
        sim.step("pru0")
    assert r32(sim, INTC + 0x200) == 0
    assert sim.cores["pru0"].io_port.read_r31() >> 30 == 0


def test_core_that_is_ahead_does_not_hold_up_events_of_another_core(sim):
    arm(sim, {16: (0, 0)})
    sim.load("pru1", "nop\n" * 200 + "halt")
    for _ in range(200):
        sim.step("pru1")                            # pru1 is 200 cycles ahead and stops
    sim.load("pru0", r31_write(0x20) + "\n" + "nop\n" * 10 + "halt")
    sim.step("pru0")
    assert _visible_after(sim, "pru0", 7) == [0, 0, 0, 0, 0, 1, 1]
