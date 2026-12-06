"""AM62x PRU_CTRL: CYCLE read and store cost, CYCLE write, COUNTER_ENABLE.

Silicon: a PocketBeagle 2 (AM62x, PRUSS at 250 MHz), Linux remoteproc start,
firmware built with clpru -v3. Every sequence below ran 3-5 times on PRU0 (and
on PRU1 where marked) with identical words each time. Each test starts from a
CYCLE clear, so its words are absolute from that clear and do not depend on
the free-running counter this simulator starts with (COUNTER_ENABLE resets to
0 on silicon; see PruControlRegion).

CONTROL at 0x00 (bit 3 COUNTER_ENABLE), CYCLE at 0x0c: TI PRU Software
Support Package include/am335x/pru_ctrl.h (common CTRL layout).
"""

from pathlib import Path

import pytest

from simulator import Simulator

ROOT = Path(__file__).resolve().parents[1]
AM62X = str(ROOT / "config" / "memory_am62x.cfg")
CTRL = {"pru0": 0x22000, "pru1": 0x24000}


def _run(core, body, results):
    """Run *body* with r28 = own CTRL, r29 = 0 and the counter on; return the
    named result registers."""
    sim = Simulator(AM62X)
    lines = [f"ldi32 r28, {CTRL[core]}", "ldi r29, 0",
             "lbbo &r27, r28, 0, 4", "set r27, r27, 3", "sbbo &r27, r28, 0, 4",
             *body, "halt"]
    assert sim.load(core, "\n".join(lines)) == []
    sim.step(core, 10_000)
    assert sim.cores[core].fault is None
    assert sim.cores[core].halted
    return [sim.registers(core)[r] for r in results]


def _read(reg):
    return f"lbbo &r{reg}, r28, 12, 4"


@pytest.mark.parametrize("middle,delta", [
    ([], 4),                              # back-to-back CYCLE reads
    (["lbbo &r26, r29, 0x10, 4"], 7),     # around a 4 byte DMEM read
])
def test_am62x_cycle_read_cost(middle, delta):
    r2, r3 = _run("pru0", [_read(2), *middle, _read(3)], [2, 3])
    assert r3 - r2 == delta


# A store into CTRL costs 3 cycles, one, two or three in a row alike, and a
# NOP between two changes nothing; a DMEM store costs 2. The CTRL stores
# rewrite WAKEUP_EN (0x08) with its own value.
@pytest.mark.parametrize("middle,delta", [
    (["sbbo &r26, r28, 8, 4"], 7),
    (["sbbo &r26, r28, 8, 4"] * 2, 10),
    (["sbbo &r26, r28, 8, 4"] * 3, 13),
    (["sbbo &r26, r28, 8, 4", "nop", "sbbo &r26, r28, 8, 4"], 11),
    (["sbbo &r26, r25, 0, 4"], 6),
    (["sbbo &r26, r25, 0, 4", "sbbo &r26, r25, 4, 4"], 8),
])
def test_am62x_store_cost(middle, delta):
    setup = ["lbbo &r26, r28, 8, 4", "ldi r25, 0x100"]
    r2, r3 = _run("pru0", [*setup, _read(2), *middle, _read(3)], [2, 3])
    assert r3 - r2 == delta


def test_am62x_cycle_write_clears_then_counter_enable_holds_and_resumes():
    body = [
        # write 0x1000 with the counter on: it clears, it does not load
        "ldi32 r27, 0x1000", "sbbo &r27, r28, 12, 4", _read(2),
        *["nop"] * 20, _read(3),
        # COUNTER_ENABLE off, read, 20 NOPs, read; on, 20 NOPs, read
        "lbbo &r27, r28, 0, 4", "clr r27, r27, 3", "sbbo &r27, r28, 0, 4",
        _read(4), *["nop"] * 20, _read(5),
        "set r27, r27, 3", "sbbo &r27, r28, 0, 4", *["nop"] * 20, _read(6),
    ]
    assert _run("pru0", body, [2, 3, 4, 5, 6]) == [2, 26, 36, 36, 58]


def test_am62x_cycle_write_clears_while_held():
    body = ["lbbo &r27, r28, 0, 4", "clr r27, r27, 3", "sbbo &r27, r28, 0, 4",
            "ldi r26, 0x500", "sbbo &r26, r28, 12, 4", _read(2),
            "set r27, r27, 3", "sbbo &r27, r28, 0, 4", *["nop"] * 10, _read(3)]
    assert _run("pru0", body, [2, 3]) == [0, 12]


# The second sequence ran on both PRU0 and PRU1 with identical words.
@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_am62x_gate_edges_and_partial_writes(core):
    body = [
        "lbbo &r26, r28, 0, 4", "clr r26, r26, 3", "set r27, r26, 3",
        # off, byte write to CYCLE byte 1, read; on, read
        "sbbo &r26, r28, 0, 4", "ldi r20, 0x55", "sbbo &r20, r28, 13, 1",
        _read(2), "sbbo &r27, r28, 0, 4", _read(3),
        # 15 NOPs, byte write to CYCLE byte 0, read
        *["nop"] * 15, "sbbo &r20, r28, 12, 1", _read(4),
        # off then on back to back, 3 NOPs, read
        "sbbo &r26, r28, 0, 4", "sbbo &r27, r28, 0, 4", "nop", "nop", "nop",
        _read(5),
        # on (already on) then off back to back, 3 NOPs, read twice
        "sbbo &r27, r28, 0, 4", "sbbo &r26, r28, 0, 4", "nop", "nop", "nop",
        _read(6), _read(7),
    ]
    assert _run(core, body, [2, 3, 4, 5, 6, 7]) == [0, 2, 2, 12, 20, 20]


# Clear the clock, then wait for it to reach a target read from DMEM with a
# LOOP of NOPs, then read it: the target plus the cost of the wait itself.
@pytest.mark.parametrize("target,word", [(75, 85), (275, 285)])
def test_am62x_wait_to_cycle_target(target, word):
    body = [f"ldi r27, {target}", "sbbo &r27, r29, 0x10, 4",
            # restart the clock: counter off, on, then clear CYCLE
            "ldi32 r25, 0x22000", "lbbo &r24, r25, 0, 4", "clr r24, r24, 3",
            "sbbo &r24, r25, 0, 4", "set r24, r24, 3", "sbbo &r24, r25, 0, 4",
            "ldi r24, 0", "sbbo &r24, r25, 12, 4",
            # wait for CYCLE to reach the DMEM target
            "ldi32 r24, 0x22000", "lbbo &r25, r24, 12, 4",
            "lbco &r24, c24, 0x10, 4", "max r24, r25, r24", "sub r24, r24, r25",
            "loop done, r24", "nop", "done:", _read(2)]
    assert _run("pru0", body, [2]) == [word]


def test_counter_is_free_running_out_of_reset_and_control_shows_it():
    sim = Simulator(AM62X)
    assert sim.memory_read(0x22000, 4)[0] & 0x08
    sim.cores["pru0"].counters.cycles = 40
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 40


def test_read_modify_write_of_control_keeps_the_counter_running():
    sim = Simulator(AM62X)
    control = bytearray(sim.memory_read(0x22000, 4))
    control[0] |= 0x02                         # some other CONTROL bit
    sim.memory.write(0x22000, bytes(control))
    sim.cores["pru0"].counters.cycles = 40
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 40


def test_host_gate_holds_until_reenabled_and_core_reset_restarts_it():
    sim = Simulator(AM62X)
    core = sim.cores["pru0"]
    core.counters.cycles = 30
    sim.memory.write(0x22000, bytes(4))        # COUNTER_ENABLE off at 30
    core.counters.cycles = 90
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 30
    assert not sim.memory_read(0x22000, 4)[0] & 0x08
    sim.memory.write(0x22000, bytes([0x08, 0, 0, 0]))
    core.counters.cycles = 95
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 35
    sim.memory.write(0x22000, bytes(4))
    sim.reset("pru0")
    core.counters.cycles = 7
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 7


def test_held_count_and_gate_restore_with_the_region(monkeypatch):
    from ui import server

    sim = Simulator(AM62X)
    monkeypatch.setattr(server, "sim", sim)
    sim.cores["pru0"].counters.cycles = 50
    sim.memory.write(0x22000, bytes(4))        # held at 50
    snapshot = server._snapshot("pru0")
    sim.memory.write(0x22000, bytes([0x08, 0, 0, 0]))
    sim.cores["pru0"].counters.cycles = 80
    server._restore("pru0", snapshot)
    sim.cores["pru0"].counters.cycles = 120
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 50


# Not a silicon result: gating was measured on AM62x only. This checks that
# the model applies it on the other targets too, as assumed.
@pytest.mark.parametrize("preset", ["memory_am243x.cfg", "memory_am261x.cfg"])
def test_gate_is_modelled_on_other_targets_too(preset):
    sim = Simulator(str(ROOT / "config" / preset))
    sim.cores["pru0"].counters.cycles = 30
    sim.memory.write(0x22000, bytes(4))
    sim.cores["pru0"].counters.cycles = 90
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 30


def test_am62x_ctrl_presets():
    sim = Simulator(AM62X)
    ctrl = next(r for r in sim.memory.regions if r.base_addr == 0x22000)
    assert (ctrl.read_latency, ctrl.write_latency) == (3, 2)


def _am62x_with_declared_pru0_ctrl(tmp_path, latency_line):
    text = Path(AM62X).read_text()
    section = ["", "[PRU0_CTRL]", "base = 0x00022000", "size = 0x30", "read_latency = 3"]
    if latency_line:
        section.append(latency_line)
    cfg = tmp_path / "memory_am62x.cfg"
    cfg.write_text(text + "\n".join(section) + "\n")
    (tmp_path / "constants_am62x.cfg").write_text(
        (ROOT / "config" / "constants_am62x.cfg").read_text())
    return Simulator(str(cfg))


def _store_cycles(sim, offset):
    assert sim.load("pru0", f"ldi32 r28, 0x22000\nsbbo &r1, r28, {offset}, 4\nhalt") == []
    sim.step("pru0", 2)                        # ldi32 is two instructions
    before = sim.cores["pru0"].counters.cycles
    sim.step("pru0")
    assert sim.cores["pru0"].fault is None
    return sim.cores["pru0"].counters.cycles - before


@pytest.mark.parametrize("latency_line,cycles", [
    (None, 3),                   # declared without write_latency: device key
    ("write_latency = 0", 1),    # an explicit zero is an override
    ("write_latency = 5", 6),
])
# WAKEUP_EN (0x08), and CTPPR0 (0x28) in the constant-table overlay, which
# takes its window's effective write latency.
@pytest.mark.parametrize("offset", [0x08, 0x28], ids=["wakeup_en", "ctppr0"])
def test_declared_ctrl_window_write_latency_precedence(tmp_path, latency_line, cycles,
                                                       offset):
    sim = _am62x_with_declared_pru0_ctrl(tmp_path, latency_line)
    assert _store_cycles(sim, offset) == cycles


# CTBIR0 (+0x20) and CTPPR0 (+0x28) live in the constant-table overlay on top
# of the CTRL window. Each store writes the register's own value back. PRU0
# silicon, 3 runs: one CTPPR0 store 7, two 10, one CTBIR0 store 7, one CTPPR0
# read 8 (delta between CYCLE reads, which include one 4-cycle read).
@pytest.mark.parametrize("middle,delta", [
    (["sbbo &r22, r28, 0x28, 4"], 7),
    (["sbbo &r22, r28, 0x28, 4"] * 2, 10),
    (["sbbo &r20, r28, 0x20, 4"], 7),
    (["lbbo &r24, r28, 0x28, 4"], 8),
], ids=["ctppr0-store", "ctppr0-store-x2", "ctbir0-store", "ctppr0-read"])
def test_constant_table_register_cost(middle, delta):
    before, after = _run("pru0", ["lbbo &r20, r28, 0x20, 16",
                                  _read(2), *middle, _read(3)], [2, 3])
    assert after - before == delta



# CTRL bursts: each word after the first adds 2 cycles, loads and stores
# alike. Cost = delta between CYCLE reads less the 4-cycle read. PRU0 silicon,
# 3 runs, identical words (and identical on an AM335x). Stores write back the
# values loaded into r4..r7 (CTBIR0, CTBIR1, CTPPR0, CTPPR1).
@pytest.mark.parametrize("access,cost", [
    ("lbbo &r8, r28, 0x20, 4", 4), ("lbbo &r8, r28, 0x20, 8", 6),
    ("lbbo &r8, r28, 0x20, 12", 8), ("lbbo &r8, r28, 0x20, 16", 10),
    ("lbbo &r8, r28, 0, 8", 6), ("lbbo &r8, r28, 0, 16", 10),
    ("lbbo &r8, r28, 0, 32", 18), ("lbbo &r8.w0, r28, 0x0c, 2", 4),
    ("sbbo &r6, r28, 0x28, 4", 3), ("sbbo &r6, r28, 0x28, 8", 5),
    ("sbbo &r5, r28, 0x24, 12", 7), ("sbbo &r4, r28, 0x20, 16", 9),
])
def test_ctrl_burst_cost(access, cost):
    before, after = _run("pru0", ["lbbo &r4, r28, 0x20, 16", _read(2), access, _read(3)],
                         [2, 3])
    assert after - before - 4 == cost


# A CTRL burst reads its words one after another, 2 cycles apart, so the
# CYCLE word of a burst holds the count from when that word was read. Each
# case reads CYCLE into r2, then a burst with CYCLE as word k (r8 + k):
# r8+k - r2 = 4 (the r2 read) + 2k.
@pytest.mark.parametrize("access,word", [
    ("lbbo &r8, r28, 0x0c, 4", 0), ("lbbo &r8, r28, 0x08, 8", 1),
    ("lbbo &r8, r28, 0x04, 12", 2), ("lbbo &r8, r28, 0, 16", 3),
    ("lbbo &r8, r28, 0, 32", 3),
])
def test_ctrl_burst_samples_cycle_per_word(access, word):
    r2, cycle = _run("pru0", ["lbbo &r4, r28, 0x20, 16", _read(2), access, _read(3)],
                     [2, 8 + word])
    assert cycle - r2 == 4 + 2 * word


# Unaligned loads: CYCLE's word position counts aligned words, as the burst
# cost does. A load from +0x09 touches the words at +0x08 and +0x0C, so CYCLE
# is word 1 (2 cycles late); a load from +0x0D starts inside CYCLE (word 0).
def test_ctrl_unaligned_burst_samples_cycle_by_aligned_word():
    r2, lo, hi = _run("pru0", ["lbbo &r4, r28, 0x20, 16", _read(2),
                               "lbbo &r8, r28, 0x09, 7", _read(3)], [2, 8, 9])
    assert ((lo >> 24) | (hi & 0xFFFFFF) << 8) - r2 == 4 + 2


def test_ctrl_load_starting_inside_cycle_is_word_zero():
    # ldi32 makes CYCLE's byte 1 nonzero before the read: write 0, wait 0x300.
    r2, part = _run("pru0", ["ldi r2, 0", "sbbo &r2, r28, 12, 4",
                             "ldi r3, 0x180", "loop done, r3", "nop", "done:",
                             _read(2), "lbbo &r8.w0, r28, 0x0d, 2"], [2, 8])
    assert part & 0xFFFF == ((r2 + 4) >> 8) & 0xFFFF
