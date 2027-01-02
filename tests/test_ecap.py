"""ICSS eCAP register checks: SPRUIM2J 14.3.6.1.6, Tables 14-10436..10469."""
from fractions import Fraction
from pathlib import Path

import pytest

from simulator import Simulator

from perif.ecap import Ecap


def wr(ecap, offset, value, size=4):
    ecap.write(offset, value.to_bytes(size, "little"))


def rd(ecap, offset, size=4):
    return int.from_bytes(ecap.read(offset, size), "little")


def test_reset_and_read_only():
    e = Ecap()
    assert rd(e, 0x28) == 0x60000
    assert rd(e, 0x5c) == 0x44d22100
    for off in (0, 4, 8, 12, 16, 20, 0x2c, 0x30, 0x34):
        assert rd(e, off) == 0
    wr(e, 0x5c, 0)
    assert rd(e, 0x5c) == 0x44d22100
    wr(e, 0x18, 0xffffffff)
    assert rd(e, 0x18) == 0


def test_byte_lanes_and_reserved_bits():
    e = Ecap()
    wr(e, 1, 0x123456, 3)
    assert rd(e, 0) == 0x12345600
    wr(e, 0x28, 0xffffffff)
    assert rd(e, 0x28) == 0x06f7ffff  # SWSYNC/REARM read zero, FILTER read-only
    wr(e, 0x2c, 0xffffffff)
    assert rd(e, 0x2c) == 0xfe


def test_force_clear_and_global_interrupt_hook():
    e = Ecap()
    pulses = []
    e.on_interrupt = lambda: pulses.append(True)
    wr(e, 0x34, 2)
    assert rd(e, 0x2e, 2) == 2
    wr(e, 0x2c, 2, 2)
    assert rd(e, 0x2e, 2) == 3
    assert len(pulses) == 1
    wr(e, 0x34, 2)
    assert len(pulses) == 1
    wr(e, 0x30, 3)
    assert rd(e, 0x2e, 2) == 0
    wr(e, 0x34, 2)
    assert len(pulses) == 2
    assert rd(e, 0x30) == rd(e, 0x34) == 0
    wr(e, 0x2e, 0xffff, 2)
    assert rd(e, 0x2e, 2) == 3
    wr(e, 0x30, 0xff)
    for bit in range(1, 8):
        mask = 1 << bit
        before_pulses = len(pulses)
        wr(e, 0x2c, mask, 2)
        wr(e, 0x34, mask)
        assert rd(e, 0x2e, 2) == mask | 1
        assert len(pulses) == before_pulses + 1
        wr(e, 0x30, mask | 1)
        assert rd(e, 0x2e, 2) == 0
# Counter/capture rules: SPRUIM2J 12.4.2.4.1.1.1..6; SPRUJB6B 7.3.9.2.2.
def advance(e, ticks):
    e.sync(e.time + Fraction(ticks, e.clock_hz))


def test_counter_overflow_stop_and_software_sync():
    e = Ecap()
    wr(e, 0, 0xfffffffe)
    advance(e, 10)
    assert e.count == 0xfffffffe
    wr(e, 0x28, 1 << 20)
    advance(e, 3)
    assert e.count == 1
    assert rd(e, 0x2e, 2) == 0x20
    wr(e, 4, 123)
    wr(e, 0x28, (1 << 24))
    assert e.count == 1  # SYNCI_EN is required
    wr(e, 0x28, (1 << 24) | (1 << 21))
    assert e.count == 123
    assert not rd(e, 0x28) & (1 << 24)


@pytest.mark.parametrize("oneshot", [False, True])
def test_capture_sequence_and_rearm(oneshot):
    e = Ecap()
    # Rise, fall, rise, fall; reset after every capture: timestamps are deltas.
    ctl = 0x60000 | (1 << 20) | 0x100 | 0xee | int(oneshot) << 16
    wr(e, 0x28, ctl)
    for ticks, level in [(10, True), (4, False), (6, True), (4, False)]:
        advance(e, ticks)
        e.set_input(level)
    assert e.cap == [10, 4, 6, 4]
    assert e.flags == 0x1e
    advance(e, 6)
    e.set_input(True)
    assert e.cap[0] == (10 if oneshot else 6)
    if oneshot:
        assert not e.control & 0x100
        wr(e, 0x28, ctl | (1 << 19))
        assert e.control & 0x100
        e.set_input(False)
        advance(e, 5)
        e.set_input(True)
        assert e.cap[0] == 11  # counter kept running while sequence was frozen


@pytest.mark.parametrize("stop", range(4))
def test_one_shot_stop_value(stop):
    e = Ecap()
    wr(e, 0x28, (1 << 20) | (1 << 16) | stop << 17 | 0x100)
    for n in range(8):
        advance(e, 1)
        e.set_input(True)
        e.set_input(False)
    assert e.cap == list(range(1, stop + 2)) + [0] * (3 - stop)
    assert e.flags == sum(1 << n for n in range(1, stop + 2))


def test_caplden_blocks_load_but_not_event_sequencing():
    e = Ecap()
    wr(e, 0x28, (1 << 20) | 0x60000)
    advance(e, 10)
    e.set_input(True)
    assert e.cap == [0] * 4
    assert e.flags == 2
    assert e.event == 1


@pytest.mark.parametrize("prescale", [1, 2, 3, 31])
def test_prescaler_precedes_polarity(prescale):
    e = Ecap()
    wr(e, 0x28, 0x60000 | (1 << 20) | 0x100 | prescale << 9 | 0x44)
    # PSout toggles every prescale input rising edges; /2N output has both edges.
    for n in range(1, 4 * prescale + 1):
        advance(e, 3)
        e.set_input(True)
        advance(e, 2)
        e.set_input(False)
    assert e.cap == [5 * prescale - 2, 10 * prescale - 2,
                     15 * prescale - 2, 20 * prescale - 2]


def clocked_sim(tmp_path, target="am243x", core="200", ecap=None):
    cfg = tmp_path / "ecap.cfg"
    cfg.write_text("[device]\n" + f"target = {target}\npru_clock_mhz = {core}\n"
                   + (f"ecap_clock_mhz = {ecap}\n" if ecap else ""), encoding="utf-8")
    with cfg.open("a", encoding="utf-8") as stream:
        stream.write("\n[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n")
    (tmp_path / "constants_am243x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    return Simulator(str(cfg))


@pytest.mark.parametrize("oneshot", [False, True])
@pytest.mark.parametrize("target,rate", [("am243x", 250), ("am261x", 200)])
def test_firmware_period_and_duty(tmp_path, oneshot, target, rate):
    sim = clocked_sim(tmp_path, target)
    # Firmware configures c3 and computes rising-to-rising period and high time.
    ctl = 0x60000 | (1 << 20) | 0x100 | 0x44 | int(oneshot) << 16
    src = f"""ldi32 r0, {ctl}
    sbco &r0, c3, 0x28, 4
wait: qbbc wait, r31, 19
    lbco &r4, c3, 8, 16
    sub r8, r6, r4
    sub r9, r5, r4
    halt
"""
    assert sim.load("pru0", src) == []
    core = sim.cores["pru0"]
    sim.step("pru0", 4)
    # Branch loop: every instruction is one core cycle. Input period = 40 cycles,
    # high time = 16 cycles. At 200 MHz these are 200 ns and 80 ns.
    for steps, level in [(20, True), (16, False), (24, True), (16, False)]:
        sim.step("pru0", steps)
        sim.set_ecap_input(level)
    sim.set_input("pru0", 19, True)
    core.run(max_steps=30)
    assert core.halted and core.fault is None
    assert core.registers.read(8, 0, 32) == rate // 5
    assert core.registers.read(9, 0, 32) == rate * 2 // 25
    assert sim.ecap.frozen == oneshot


def test_shared_time_fractional_clock_and_multicycle_instruction(tmp_path):
    sim = clocked_sim(tmp_path, core="200", ecap="125.5")
    for name in ("pru0", "pru1"):
        assert sim.load(name, "lbbo &r0, r1, 0, 4\njmp 0") == []
    wr(sim.ecap, 0x28, (1 << 20) | 0x100)
    sim.step("pru0", 20)
    cycles = sim.cores["pru0"].counters.cycles
    assert cycles > 20  # memory latency contributes to elapsed time
    sim.set_ecap_input(True)
    assert sim.ecap.cap[0] == cycles * 251 // 400
    sim.step("pru1", 20)
    assert sim.ecap.count == cycles * 251 // 400  # shared, not summed


def test_gpi_tie(tmp_path):
    sim = clocked_sim(tmp_path)
    assert sim.load("pru0", "nop\njmp 0") == []
    sim.tie_ecap_input("pru0", 7)
    wr(sim.ecap, 0x28, (1 << 20) | 0x100)
    sim.step("pru0", 8)
    sim.set_input("pru0", 7, True)
    assert sim.ecap.cap[0] == 10
    sim.tie_ecap_input()
    sim.set_input("pru0", 7, False)
    assert sim.ecap.input_level
# APWM: SPRUIM2J 12.4.2.4.1.2, including its explicit duty-cycle examples.
@pytest.mark.parametrize("polarity", [0, 1])
@pytest.mark.parametrize("compare", [0, 1, 2, 4, 5, 6])
def test_apwm_period_and_duty(polarity, compare):
    e = Ecap()
    wr(e, 0x28, (1 << 25) | polarity << 26 | (1 << 20))
    wr(e, 8, 4)  # period is five clocks
    wr(e, 12, compare)
    assert e.cap == [4, compare, 4, compare]
    levels = []
    for _ in range(25):
        levels.append(e.output)
        advance(e, 1)
    expected = ([int(n < compare) ^ polarity for n in range(5)]) * 5
    assert levels == expected
    assert e.flags & 0x40
    assert bool(e.flags & 0x80) == (compare <= 4)


def test_apwm_shadow_transfer_at_equality_and_pending_reset():
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 9)
    wr(e, 12, 3)
    advance(e, 4)
    wr(e, 16, 5)
    wr(e, 20, 2)
    assert e.cap == [9, 3, 5, 2]
    advance(e, 4)
    assert e.cap[:2] == [9, 3]
    advance(e, 1)
    assert e.cap[:2] == [5, 2]  # shadow copies at old PRD equality, count = 9
    advance(e, 1)
    assert e.count == 0  # reset is retained even when new PRD < old count
    for n in range(18):
        assert e.count == n % 6
        assert e.output == int(n % 6 < 2)
        advance(e, 1)


def test_apwm_large_advance_matches_clock_steps():
    a, b = Ecap(), Ecap()
    for e in (a, b):
        wr(e, 0x28, (1 << 25) | (1 << 20))
        wr(e, 8, 99)
        wr(e, 12, 30)
    advance(a, 12345)
    for _ in range(12345):
        advance(b, 1)
    assert a.count == b.count == 45  # 123 full periods of 100 plus 45
    assert a.flags == b.flags == 0xc0


@pytest.mark.parametrize("target,rate", [("am243x", 250), ("am261x", 200)])
def test_firmware_apwm_over_several_periods(tmp_path, target, rate):
    sim = clocked_sim(tmp_path, target)
    source = """ldi32 r0, 0x2000000
    sbco &r0, c3, 0x28, 4
    ldi r0, 9
    sbco &r0, c3, 8, 4
    ldi r0, 4
    sbco &r0, c3, 12, 4
ready: qbbc ready, r31, 19
    ldi32 r0, 0x2100000
    sbco &r0, c3, 0x28, 4
loop: jmp loop
"""
    assert sim.load("pru0", source) == []
    sim.step("pru0", 9)
    assert sim.ecap.cap == [9, 4, 9, 4]
    sim.set_input("pru0", 19, True)
    # Complete ready branch, LDI32 and SBCO; remaining instructions only JMP.
    sim.step("pru0", 4)
    first_cycle = sim.cores["pru0"].counters.cycles
    # SBCO takes two core cycles; it starts at core cycle 15. Include the
    # global eCAP clock phase, not just floor(elapsed * clock ratio).
    for n in range(120):
        cycles = sim.cores["pru0"].counters.cycles
        count = (cycles * rate // 200 - (first_cycle - 2) * rate // 200) % 10
        assert sim.ecap.count == count
        assert sim.io("pru0")["ecap_output"] == int(count < 4)
        sim.step("pru0", 1)
    assert sim.ecap.flags == 0xc0

@pytest.mark.parametrize("mode", [0, 1 << 25])
def test_hard_reset_and_core_reset(tmp_path, mode):
    sim = clocked_sim(tmp_path)
    assert sim.load("pru0", "nop\njmp 0") == []
    wr(sim.ecap, 0x28, mode | (1 << 20) | 0x100)
    wr(sim.ecap, 8, 9)
    wr(sim.ecap, 12, 3)
    sim.step("pru0", 20)
    sim.set_ecap_input(True)
    pulses = []
    sim.ecap.on_interrupt = lambda: pulses.append(1)
    wr(sim.ecap, 0x2c, 0xfe)
    wr(sim.ecap, 0x34, 0xfe)
    before = sim.ecap.snapshot()
    sim.cores["pru0"].reset()
    assert sim.ecap.snapshot() == before  # core reset does not reset shared hardware
    sim.hard_reset()
    assert sim.ecap.snapshot() == Ecap().snapshot()
    assert sim.ecap.on_interrupt is not None
    assert sim.load("pru0", "nop\njmp 0") == []
    wr(sim.ecap, 0x28, 1 << 20)
    sim.step("pru0", 8)
    assert sim.ecap.count == 10  # no stale global time after reset


def test_snapshot_preserves_prescaler_and_no_list_aliasing():
    e = Ecap()
    wr(e, 0x28, (1 << 20) | 0x100 | (3 << 9))
    advance(e, 10)
    e.set_input(True)
    e.set_input(False)
    snap = e.snapshot()
    for _ in range(2):
        advance(e, 10)
        e.set_input(True)
        e.set_input(False)
    assert e.cap[0] == 30
    assert snap["cap"] == [0] * 4
    e.restore(snap)
    assert e.prescale_count == 1
    for _ in range(2):
        advance(e, 10)
        e.set_input(True)
        e.set_input(False)
    assert e.cap[0] == 30
    assert snap["cap"] == [0] * 4


def test_server_snapshot_replays_pending_apwm_reset(tmp_path, monkeypatch):
    from ui import server
    sim = clocked_sim(tmp_path)
    monkeypatch.setattr(server, "sim", sim)
    monkeypatch.setattr(server, "_iep_clock_override", None)
    assert sim.load("pru0", "nop\njmp 0") == []
    wr(sim.ecap, 0x28, (1 << 25) | (1 << 20))
    wr(sim.ecap, 8, 8)
    wr(sim.ecap, 12, 3)
    wr(sim.ecap, 16, 7)
    wr(sim.ecap, 20, 2)
    sim.tie_ecap_input("pru0", 7)
    sim.step("pru0", 7)  # floor(7*1.25)=8: equality, before next-clock reset
    assert sim.ecap.pending_reset
    snap = server._snapshot("pru0")
    before = sim.ecap.snapshot()
    sim.step("pru0", 53)
    expected = sim.ecap.snapshot()
    sim.tie_ecap_input()
    server._restore("pru0", snap)
    assert sim.ecap.snapshot() == before
    assert sim._ecap_gpi == ("pru0", 7)
    sim.step("pru0", 53)
    assert sim.ecap.snapshot() == expected


def test_clearing_global_flag_with_pending_source_reasserts():
    e = Ecap()
    pulses = []
    e.on_interrupt = lambda: pulses.append(1)
    wr(e, 0x2c, 2)
    wr(e, 0x34, 2)
    wr(e, 0x30, 1)  # source still pending: the interrupt gate remains asserted
    assert e.flags == 3
    assert len(pulses) == 2
    wr(e, 0x30, 3)
    assert e.flags == 0


def test_apwm_stop_and_sync_override_pending_period_reset():
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 9)
    wr(e, 12, 3)
    advance(e, 9)
    assert e.pending_reset
    wr(e, 4, 4)
    wr(e, 0x28, (1 << 25) | (1 << 21) | (1 << 24))
    assert e.count == 4 and not e.pending_reset
    advance(e, 100)
    assert e.count == 4 and e.output == 0
    wr(e, 0x28, (1 << 25) | (1 << 20))
    advance(e, 6)
    assert e.count == 0


def test_snapshot_frozen_capture_rearm_and_hook():
    e = Ecap()
    wr(e, 0x28, (1 << 16) | (1 << 20) | 0x100)
    wr(e, 0x2c, 2)
    advance(e, 7)
    e.set_input(True)
    snap = e.snapshot()
    assert snap["frozen"] and snap["cap"][0] == 7
    pulses = []
    e.on_interrupt = lambda: pulses.append(1)
    wr(e, 0x30, 3)
    wr(e, 0x28, (1 << 19) | (1 << 20))
    e.restore(snap)
    assert e.frozen and e.flags == 3
    assert pulses == []
    e.set_input(False)
    advance(e, 10)
    e.set_input(True)
    assert e.cap[0] == 7


def test_one_shot_freeze_blocks_reset_and_events():
    e = Ecap()
    # One-shot stop at event 2 (STOPVALUE=1), CTRRST on all events, CAPLDEN=1.
    wr(e, 0x28, (1 << 20) | (1 << 17) | (1 << 16) | 0x100 | 0xee)
    advance(e, 4)
    e.set_input(True)
    advance(e, 3)
    e.set_input(False)
    assert e.frozen
    assert e.cap[:2] == [4, 3]
    assert e.flags == 0x06
    # Clear flags and drive more edges while frozen: no flags and no CTRRST.
    wr(e, 0x30, 0xff)
    assert e.flags == 0
    advance(e, 5)
    e.set_input(True)
    advance(e, 2)
    e.set_input(False)
    assert e.flags == 0
    assert e.count == 7
    assert e.cap[:2] == [4, 3]


def test_gpi_tie_samples_loopback_and_direct_gpi_without_set_input(tmp_path):
    sim = clocked_sim(tmp_path)
    sim.set_loopback("pru0", 1, True)
    sim.tie_ecap_input("pru0", 7)
    ctl = 0x60000 | (1 << 20) | 0x100
    assert sim.load("pru0", f"""ldi32 r0, {ctl}
    sbco &r0, c3, 0x28, 4
    nop
    set r30, r30, 7
    nop
    halt
""") == []
    sim.step("pru0", 5)
    # LDI32 takes 2 cycles (2 ticks) before SBCO enables RUN; SET finishes at cycle 6 (7 ticks -> TSCNT=5).
    assert sim.ecap.flags & 2
    assert sim.ecap.cap[0] == 5
    # Direct io_port.set_gpi_pin (bypassing Simulator.set_input) is sampled on step.
    sim.set_loopback("pru0", 1, False)
    wr(sim.ecap, 0x28, ctl | (1 << 2))  # CAP2POL = falling
    sim.cores["pru0"].io_port.set_gpi_pin(7, False)
    sim.step("pru0", 1)
    # NOP finishes at cycle 7 (floor(7*1.25)=8 ticks -> TSCNT=6).
    assert sim.ecap.flags & 4
    assert sim.ecap.cap[1] == 6


def test_apwm_cap1_max_and_overflow_distance():
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 0xffffffff)
    wr(e, 12, 0)
    wr(e, 0, 0xfffffffe)
    advance(e, 2)
    assert e.count == 0
    assert e.flags & 0xe0 == 0xe0  # CNTOVF, PRDEQ, CMPEQ
    # Also verify overflow distance math when TSCNT starts above CAP1.
    e.reset()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 5)
    wr(e, 12, 2)
    wr(e, 0, 0xfffffffe)
    advance(e, 3)
    assert e.count == 1
    assert e.flags & 0x20


def test_apwm_period_zero_shadow_transfer():
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 0)
    wr(e, 12, 0)
    wr(e, 16, 4)
    wr(e, 20, 2)
    advance(e, 1)
    assert e.flags & 0xc0 == 0xc0
    assert e.cap[:2] == [4, 2]
    assert e.pending_reset
    advance(e, 1)
    assert e.count == 0
    levels = []
    for _ in range(5):
        levels.append(e.output)
        advance(e, 1)
    assert levels == [1, 1, 0, 0, 0]


def test_evtfltps_reprogram_restarts_divider():
    e = Ecap()
    wr(e, 0x28, (1 << 20) | 0x100 | (3 << 9))
    for _ in range(2):
        advance(e, 1)
        e.set_input(True)
        e.set_input(False)
    assert e.prescale_count == 2
    assert e.flags == 0
    wr(e, 0x28, (1 << 20) | 0x100 | (2 << 9))
    assert e.prescale_count == 0
    advance(e, 1)
    e.set_input(True)
    e.set_input(False)
    assert e.flags == 0  # restarted divider needs 2 rising edges, not 1
    advance(e, 1)
    e.set_input(True)
    assert e.flags == 2
    assert e.cap[0] == 4


def test_lazy_sync_catches_up_on_register_and_hook_boundaries(tmp_path):
    sim = clocked_sim(tmp_path)
    # Capture mode running with no hook and no GPI tie catches up on LBCO/set_ecap_input.
    ctl = 0x60000 | (1 << 20) | 0x100
    assert sim.load("pru0", f"""ldi32 r0, {ctl}
    sbco &r0, c3, 0x28, 4
    nop
    nop
    nop
    lbco &r1, c3, 0x00, 4
    halt
""") == []
    sim.cores["pru0"].run(max_steps=10)
    # LDI32 (2 cycles = 2 ticks) runs before SBCO enables RUN; LBCO reads at cycle 7 (8 ticks -> TSCNT=6).
    assert sim.cores["pru0"].registers.read_full(1) == 6
    # Hook in capture mode fires at the exact CNTOVF boundary step.
    sim.hard_reset()
    cap_pulses = []
    sim.ecap.on_interrupt = lambda: cap_pulses.append(sim.cores["pru0"].counters.cycles)
    wr(sim.ecap, 0, 0xfffffffe)
    wr(sim.ecap, 0x2c, 0x20)
    wr(sim.ecap, 0x28, 1 << 20)
    assert sim.load("pru0", "nop\nnop\nnop\nhalt\n") == []
    sim.cores["pru0"].run(max_steps=10)
    # Cycle 1 -> 1 tick (0xffffffff); cycle 2 -> 2 ticks (0x100000000 -> CNTOVF).
    assert cap_pulses == [2]
    # Hook in APWM mode fires at the exact CMPEQ boundary step.
    sim.hard_reset()
    apwm_pulses = []
    sim.ecap.on_interrupt = lambda: apwm_pulses.append(sim.cores["pru0"].counters.cycles)
    wr(sim.ecap, 8, 3)
    wr(sim.ecap, 12, 2)
    wr(sim.ecap, 0x2c, 0xc0)
    wr(sim.ecap, 0x28, (1 << 25) | (1 << 20))
    assert sim.load("pru0", "nop\nnop\nnop\nnop\nhalt\n") == []
    sim.cores["pru0"].run(max_steps=10)
    assert apwm_pulses == [2]


@pytest.mark.parametrize("prd,cmp,shd_prd,shd_cmp,start_cnt", [
    (0, 0, 0, 0, 0),
    (0, 1, 0, 1, 0),
    (0, 0, 4, 2, 0),
    (4, 2, 0, 0, 0),
    (5, 0, 5, 0, 0),
    (5, 3, 5, 3, 0),
    (5, 5, 5, 5, 0),
    (5, 6, 5, 6, 0),
    (5, 20, 5, 20, 3),
    (7, 3, 3, 5, 9),
])
@pytest.mark.parametrize("elapsed", [1, 2, 7, 25])
def test_apwm_jump_matches_single_cycle_stepping(prd, cmp, shd_prd, shd_cmp, start_cnt, elapsed):
    a, b = Ecap(), Ecap()
    pulses_a, pulses_b = [], []
    a.on_interrupt = lambda: pulses_a.append((a.count, a.flags))
    b.on_interrupt = lambda: pulses_b.append((b.count, b.flags))
    for e in (a, b):
        wr(e, 0x28, (1 << 25) | (1 << 20))
        wr(e, 8, prd)
        wr(e, 12, cmp)
        wr(e, 16, shd_prd)
        wr(e, 20, shd_cmp)
        wr(e, 0, start_cnt)
        wr(e, 0x2c, 0xe0)
    advance(a, elapsed)
    for _ in range(elapsed):
        advance(b, 1)
    assert a.snapshot() == b.snapshot()
    assert a.output == b.output
    assert pulses_a == pulses_b


def test_apwm_large_jump_zero_period_and_100_percent():
    for prd, cmp, exp_flags, exp_out in [
        (0, 0, 0xc0, 0),
        (0, 1, 0x40, 1),
        (9, 4, 0xc0, 1),
        (9, 10, 0x40, 1),
    ]:
        e = Ecap()
        pulses = []
        e.on_interrupt = lambda p=pulses, dev=e: p.append((dev.count, dev.flags))
        wr(e, 0x28, (1 << 25) | (1 << 20))
        wr(e, 8, prd)
        wr(e, 12, cmp)
        wr(e, 0x2c, 0xc0)
        advance(e, 100_000_000)
        assert e.count == 0
        assert e.flags == exp_flags | 1
        assert e.output == exp_out
        assert len(pulses) == 1

    # Max 32-bit period across more than 2**32 clocks.
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 0xffffffff)
    wr(e, 12, 0xffffffff)
    advance(e, 0x100000003)
    assert e.count == 3
    assert e.flags == 0xe0

    # Hook that clears INT each period still receives one callback per period.
    e = Ecap()
    seen = []

    def ack():
        seen.append(e.count)
        wr(e, 0x30, 0xff)

    e.on_interrupt = ack
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 4)
    wr(e, 12, 2)
    wr(e, 0x2c, 0x40)
    advance(e, 25)
    assert seen == [4, 4, 4, 4, 4]


def test_new_period_after_zero_period_jump_starts_one_clock_later():
    e = Ecap()
    wr(e, 0x28, (1 << 25) | (1 << 20))
    wr(e, 8, 0)
    wr(e, 12, 0)
    advance(e, 1000)
    wr(e, 8, 3)
    # The clock after the last period match still reloads 0, the next one counts.
    advance(e, 1)
    assert e.count == 0
    advance(e, 1)
    assert e.count == 1


# eCAP rate on AM261x (ICSSM) silicon, speed grade O, SDK clock setup, one board. eCAP and the
# PRU CYCLE counter over a short and a long spin gave
# [dT_S, dC_S, dT_L, dC_L, dT_L - dT_S, dC_L - dC_S] = [206, 214, 3006, 3014, 2800, 2800],
# so eCAP counts at 1.0000 of the PRU cycle counter. That core clock is 225 MHz.
AM261X_ECAP_RATE = (2800, 2800)
_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def ecap_rate_over_two_spins(sim, spins=(200, 3000)):
    assert sim.load("pru0", "nop\njmp 0") == []
    wr(sim.ecap, 0x28, (1 << 20) | 0x100)
    core = sim.cores["pru0"]
    d_count, d_cycles = [], []
    for n in spins:
        t0, c0 = sim.ecap.count, core.counters.cycles
        sim.step("pru0", n)
        d_count.append(sim.ecap.count - t0)
        d_cycles.append(core.counters.cycles - c0)
    return d_count[1] - d_count[0], d_cycles[1] - d_cycles[0]


def test_am261x_preset_ecap_counts_at_the_measured_ratio_to_the_pru_cycle_counter():
    sim = Simulator(str(_CONFIG_DIR / "memory_am261x.cfg"))
    assert sim.ecap.clock_hz == 225_000_000
    d_count, d_cycles = ecap_rate_over_two_spins(sim)
    assert Fraction(d_count, d_cycles) == Fraction(*AM261X_ECAP_RATE)


@pytest.mark.parametrize("name", ["memory_am261x_200mhz.cfg", "memory_am263x.cfg"])
def test_other_icssm_presets_keep_the_200_mhz_profile_rate(name):
    assert Simulator(str(_CONFIG_DIR / name)).ecap.clock_hz == 200_000_000


# SWSYNC on AM261x (ICSSM) silicon. One board, three passes, same words each
# time: CNTPHS = 0x55, TSCNT preset 0x1000, then a read of TSCNT after each
# sequence. Sequence 1: stopped, SYNCI_EN set in an earlier write, then SWSYNC.
# 2: running, same two writes. 3: running, SYNCI_EN and SWSYNC in one write.
# 4: stopped, one write. 5: running, SWSYNC with SYNCI_EN = 0.
# Measured TSCNT: 0x1000, 0x56, 0x56, 0x1000, 0x1006.
AM261X_SWSYNC_WORDS = [0x1000, 0x56, 0x56, 0x1000, 0x1006]
SYN, SW, RUN_CTL, STOP_CTL = 1 << 21, 1 << 24, 0x160000, 0x60000


def swsync_sequences(e):
    words = []
    wr(e, 0x04, 0x55)
    # 1: stopped, two writes
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, STOP_CTL | SYN)
    wr(e, 0x28, STOP_CTL | SYN | SW)
    advance(e, 1)
    words.append(rd(e, 0x00))
    # 2: running, two writes
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, RUN_CTL | SYN)
    wr(e, 0x28, RUN_CTL | SYN | SW)
    advance(e, 1)
    words.append(rd(e, 0x00))
    # 3: running, one write
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, RUN_CTL)
    wr(e, 0x28, RUN_CTL | SYN | SW)
    advance(e, 1)
    words.append(rd(e, 0x00))
    # 4: stopped, one write
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, STOP_CTL | SYN | SW)
    advance(e, 1)
    words.append(rd(e, 0x00))
    # 5: running, SWSYNC without SYNCI_EN: the counter keeps its own value
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, RUN_CTL)
    advance(e, 5)
    wr(e, 0x28, RUN_CTL | SW)
    advance(e, 1)
    words.append(rd(e, 0x00))
    return words


def test_am261x_swsync_loads_only_while_counter_runs():
    e = Ecap(clock_mhz=225, swsync_needs_running=True)
    assert swsync_sequences(e) == AM261X_SWSYNC_WORDS


def test_swsync_stopped_counter_loads_unless_am261x_rule_is_on():
    # Default (other targets): the load happens on the SWSYNC write whether or not the counter runs.
    e = Ecap(clock_mhz=225)
    words = swsync_sequences(e)
    assert words[0] == 0x55 and words[3] == 0x55
    assert words[1:3] == AM261X_SWSYNC_WORDS[1:3] and words[4] == AM261X_SWSYNC_WORDS[4]


@pytest.mark.parametrize("target,expected", [("am261x", True), ("am243x", False)])
def test_swsync_rule_follows_target(tmp_path, target, expected):
    (tmp_path / "constants_am261x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    sim = clocked_sim(tmp_path, target=target)
    assert sim.ecap.swsync_needs_running is expected


@pytest.mark.parametrize("target,value,expected", [
    ("am261x", "false", False), ("am261x", "true", True),
    ("am243x", "true", True), ("am243x", "false", False),
])
def test_swsync_rule_device_override(tmp_path, target, value, expected):
    (tmp_path / "constants_am261x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    (tmp_path / "constants_am243x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    cfg = tmp_path / "ecap.cfg"
    cfg.write_text(f"[device]\ntarget = {target}\npru_clock_mhz = 200\necap_swsync_needs_running = {value}\n"
                   "[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n",
                   encoding="utf-8")
    assert Simulator(str(cfg)).ecap.swsync_needs_running is expected


# ECFRC on AM261x (ICSSM) silicon. One board, four runs of three passes, the same
# words every time: a write to ECFRC sets no flag. CEVT1 (0x02), CNTOVF (0x20),
# PRDEQ (0x40) and CMPEQ (0x80) were forced one at a time with only that source
# enabled and ECCLR 0xFF before each force, in capture mode and in APWM mode
# (period and compare 0xFFFFFFFF), each with the counter stopped and running,
# TSCNT preset 0x10000000: every ECFLG low byte read 0x00, and the byte read
# before each force was 0x00. CEVT1 in capture mode, stopped, written as byte,
# halfword and word, and 0xFF as a word: 0x00 each. Real events on the same board
# do set their flags (capture-mode CNTOVF 0x20, APWM PRDEQ 0xC0 with CMPEQ).
FORCE_BITS = (0x02, 0x20, 0x40, 0x80)
CAP_STOP, CAP_RUN, APWM_STOP, APWM_RUN = 0x00060000, 0x00160000, 0x02060000, 0x02160000


def force_groups(e):
    """Flag bytes after each single force: four groups of four, as the board ran them."""
    words = []
    for apwm, running in ((False, False), (False, True), (True, False), (True, True)):
        wr(e, 0x28, CAP_STOP)
        wr(e, 0x28, APWM_STOP if apwm else CAP_STOP)
        if apwm:
            wr(e, 0x08, 0xFFFFFFFF)
            wr(e, 0x0C, 0xFFFFFFFF)
        wr(e, 0x00, 0x10000000)
        if running:
            wr(e, 0x28, APWM_RUN if apwm else CAP_RUN)
        for bit in FORCE_BITS:
            wr(e, 0x30, 0xFF)
            wr(e, 0x2C, bit)
            assert rd(e, 0x2C) >> 16 == 0
            wr(e, 0x34, bit)
            words.append(rd(e, 0x2C) >> 16 & 0xFF)
        wr(e, 0x28, CAP_STOP)
        wr(e, 0x2C, 0)
        wr(e, 0x30, 0xFF)
    return words


def force_widths(e):
    words = []
    wr(e, 0x28, CAP_STOP)
    wr(e, 0x00, 0x10000000)
    for size, value in ((1, 0x02), (2, 0x02), (4, 0x02), (4, 0xFF)):
        wr(e, 0x30, 0xFF)
        wr(e, 0x2C, 0x02)
        wr(e, 0x34, value, size)
        words.append(rd(e, 0x2C) >> 16 & 0xFF)
    return words


def test_am261x_force_register_sets_no_flag_in_any_mode_state_or_width():
    e = Ecap(clock_mhz=225, force_sets_no_flag=True)
    assert force_groups(e) == [0] * 16
    assert force_widths(e) == [0] * 4


def test_am261x_force_rule_still_lets_real_events_set_their_flags():
    e = Ecap(clock_mhz=225, force_sets_no_flag=True)
    wr(e, 0x28, CAP_STOP)
    wr(e, 0x00, 0xFFFFFFF0)
    wr(e, 0x30, 0xFF)
    wr(e, 0x2C, 0x20)
    wr(e, 0x28, CAP_RUN)
    advance(e, 50)
    assert rd(e, 0x2C) >> 16 & 0xFF == 0x21     # CNTOVF and INT
    wr(e, 0x30, 0xFF)
    wr(e, 0x28, CAP_STOP)
    wr(e, 0x28, APWM_STOP)
    wr(e, 0x08, 9)
    wr(e, 0x0C, 4)
    wr(e, 0x00, 0)
    wr(e, 0x2C, 0xC0)
    wr(e, 0x28, APWM_RUN)
    advance(e, 20)
    assert rd(e, 0x2C) >> 16 & 0xC0 == 0xC0     # PRDEQ and CMPEQ


def test_force_register_sets_flags_when_the_am261x_rule_is_off():
    # Present behaviour for other targets (TRM: ECFRC forces the event).
    e = Ecap(clock_mhz=225)
    assert force_groups(e)[:4] == [0x03, 0x21, 0x41, 0x81]
    assert force_widths(e) == [0x03, 0x03, 0x03, 0xFF]     # 0xFF forces every source


@pytest.mark.parametrize("target,expected", [("am261x", True), ("am243x", False)])
def test_force_rule_follows_target(tmp_path, target, expected):
    (tmp_path / "constants_am261x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    sim = clocked_sim(tmp_path, target=target)
    assert sim.ecap.force_sets_no_flag is expected


@pytest.mark.parametrize("target,value,expected", [
    ("am261x", "false", False), ("am261x", "true", True),
    ("am243x", "true", True), ("am243x", "false", False),
])
def test_force_rule_device_override(tmp_path, target, value, expected):
    (tmp_path / "constants_am261x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    (tmp_path / "constants_am243x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    cfg = tmp_path / "ecap.cfg"
    cfg.write_text(f"[device]\ntarget = {target}\npru_clock_mhz = 200\necap_force_sets_no_flag = {value}\n"
                   "[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n",
                   encoding="utf-8")
    assert Simulator(str(cfg)).ecap.force_sets_no_flag is expected


def test_am261x_target_gives_the_measured_force_words(tmp_path):
    # Through the simulator with the target preset: no [device] key needed.
    (tmp_path / "constants_am261x.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    sim = clocked_sim(tmp_path, target="am261x")
    assert force_groups(sim.ecap) == [0] * 16
    assert force_widths(sim.ecap) == [0] * 4


# AM243x (ICSSG) preset, measured on one LP-AM243. A first run and six passes of a
# second run, the same words in every pass:
#   Software sync: TSCNT 0x1000, 0x56, 0x56, 0x1000, 0x1006 for the five SWSYNC sequences above
#   (the same words as the AM261x), so a stopped counter never loads.
#   Clock ratio: PRU CYCLE 2800 cycles against IEP 11200 at DEFAULT_INC 5 (2240 IEP clocks): 1.25
#   PRU cycles per IEP clock. First run: eCAP counts 1.0000 of CYCLE (2800 in 2800).
# The PRU clock read 250.02 MHz against wall time in a separate run.
PRESET_AM243X = str(Path(__file__).resolve().parent.parent / "config" / "memory_am243x.cfg")


def test_am243x_preset_runs_pru_and_ecap_at_the_measured_clocks():
    sim = Simulator(PRESET_AM243X)
    assert sim._pru_clock_mhz == 250
    assert sim.ecap.clock_hz == 250_000_000          # eCAP counts at the PRU core clock: ratio 1.0000
    assert sim.iep.external_clock_hz == 200_000_000  # IEP default: 250 / 200 = 1.25 PRU cycles per IEP clock
    assert Fraction(sim._pru_clock_mhz) / (Fraction(sim.iep.external_clock_hz) / 1_000_000) == Fraction(5, 4)


def test_am243x_preset_swsync_loads_only_while_counter_runs():
    sim = Simulator(PRESET_AM243X)
    assert sim.ecap.swsync_needs_running is True
    assert swsync_sequences(sim.ecap) == AM261X_SWSYNC_WORDS


def test_am243x_preset_swsync_uses_the_run_bit_of_the_same_write():
    # Model rule, not measured: RUN, SYNCI_EN and SWSYNC set together on a stopped counter load it.
    e = Simulator(PRESET_AM243X).ecap
    wr(e, 0x04, 0x55)
    wr(e, 0x28, STOP_CTL)
    wr(e, 0x00, 0x1000)
    wr(e, 0x28, RUN_CTL | SYN | SW)
    assert rd(e, 0x00) == 0x55


@pytest.mark.parametrize("key", ["ecap_swsync_needs_running", "ecap_force_sets_no_flag"])
def test_misspelled_rule_override_is_rejected(tmp_path, key):
    cfg = tmp_path / "ecap.cfg"
    cfg.write_text(f"[device]\ntarget = am243x\npru_clock_mhz = 200\n{key} = ture\n"
                   "[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n",
                   encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        Simulator(str(cfg))
