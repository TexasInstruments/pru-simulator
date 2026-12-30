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

import re
from pathlib import Path

import pytest

from simulator import Simulator

ROOT = Path(__file__).resolve().parents[1]
AM62X = str(ROOT / "config" / "memory_am62x.cfg")
AM243X = str(ROOT / "config" / "memory_am243x.cfg")
AM64X = str(ROOT / "config" / "memory_am64x.cfg")
CTRL = {"pru0": 0x22000, "pru1": 0x24000}


def _run(core, body, results, config=AM62X):
    """Run *body* with r28 = own CTRL, r29 = 0 and the counter on; return the
    named result registers."""
    sim = Simulator(config)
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
# the model applies it on the other targets too, as assumed. On LP-AM243 the
# counter only runs while COUNTER_ENABLE is set (#84, issuecomment-7137512617),
# which supports hold and resume there; the edge timing is not measured.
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


def _store_cycles(sim, offset, size=4):
    assert sim.load("pru0", f"ldi32 r28, 0x22000\nsbbo &r1, r28, {offset}, {size}\nhalt") == []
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


# Per-word cost of a declared CTRL window: per_word_latency sets loads,
# write_per_word_latency sets stores, and the device key (2) fills the side a
# window leaves out. An 8 B store to CTBIR0/1 costs 3 + one extra word.
@pytest.mark.parametrize("latency_line,cycles", [
    (None, 5),                          # device key for both sides
    ("per_word_latency = 3", 5),        # loads only: stores keep the key
    ("write_per_word_latency = 4", 7),
    ("write_per_word_latency = 0", 3),  # an explicit zero is an override
])
def test_declared_ctrl_window_store_per_word_precedence(tmp_path, latency_line, cycles):
    sim = _am62x_with_declared_pru0_ctrl(tmp_path, latency_line)
    assert _store_cycles(sim, 0x20, 8) == cycles


def test_declared_ctrl_window_per_word_latency_sets_loads(tmp_path):
    sim = _am62x_with_declared_pru0_ctrl(tmp_path, "per_word_latency = 3")
    assert sim.load("pru0", "ldi32 r28, 0x22000\nlbbo &r1, r28, 0x20, 8\nhalt") == []
    sim.step("pru0", 2)
    before = sim.cores["pru0"].counters.cycles
    sim.step("pru0")
    assert sim.cores["pru0"].counters.cycles - before == 1 + 3 + 3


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


# AM243x CTRL bursts, LP-AM243 PRU0 and PRU1, 15 identical runs per case
# (#84, issuecomment-7541924953): a single CYCLE read costs 6 cycles, loads of
# 4/8/16/24/32 B cost 6/8/12/16/20, and CYCLE as word k of a burst is sampled
# 6 + 2k cycles after the prior read. Not measured here: stores. AM64x has
# the same PRU_ICSSG, so its preset takes the same values.
@pytest.mark.parametrize("config", [AM243X, AM64X, str(ROOT / "memory.cfg")],
                         ids=["memory_am243x", "memory_am64x", "memory"])
@pytest.mark.parametrize("core", ["pru0", "pru1"])
@pytest.mark.parametrize("size,cost", [(4, 6), (8, 8), (16, 12), (24, 16), (32, 20)])
def test_am243x_ctrl_burst_cost(config, core, size, cost):
    before, after = _run(core, [_read(2), f"lbbo &r8, r28, 0, {size}", _read(3)], [2, 3],
                         config=config)
    assert after - before - 6 == cost


@pytest.mark.parametrize("config", [AM243X, AM64X], ids=["memory_am243x", "memory_am64x"])
@pytest.mark.parametrize("core", ["pru0", "pru1"])
@pytest.mark.parametrize("access,word", [
    ("lbbo &r8, r28, 0x0c, 4", 0), ("lbbo &r8, r28, 0x08, 8", 1),
    ("lbbo &r8, r28, 0x04, 12", 2), ("lbbo &r8, r28, 0, 16", 3),
])
def test_am243x_ctrl_burst_samples_cycle_per_word(config, core, access, word):
    r2, cycle = _run(core, [_read(2), access, _read(3)], [2, 8 + word], config=config)
    assert cycle - r2 == 6 + 2 * word


# An empty transfer touches no word, so it pays the base latency only: with
# 2 cycles per extra word it must not come out negative.
@pytest.mark.parametrize("config", [AM243X, str(ROOT / "memory.cfg"), AM62X],
                         ids=["memory_am243x", "memory", "memory_am62x"])
def test_empty_ctrl_transfer_pays_base_latency(config):
    sim = Simulator(config)
    ctrl = sim._ctrl_regions["pru0"]
    assert ctrl.calc_write_stalls(0x22008, 0) == ctrl.write_latency
    assert ctrl.deterministic_read_stalls(0x22008, 0) == ctrl.read_latency


@pytest.mark.parametrize("where,line", [
    ("device", "pru_ctrl_read_latency = -1"),
    ("device", "pru_ctrl_per_word_latency = -1"),
    ("device", "pru_ctrl_write_latency = -1"),
    ("window", "write_per_word_latency = -2"),
    ("window", "per_word_latency = -2"),
    ("window", "write_latency = -1"),
    ("region", "read_latency = -1"),
])
def test_negative_ctrl_cycle_keys_are_refused(tmp_path, where, line):
    text = Path(AM62X).read_text()
    if where == "device":
        key = line.split(" = ")[0]
        text = re.sub(rf"^{key} = .*\n", "", text, flags=re.M)
        text = text.replace("[device]\n", f"[device]\n{line}\n", 1)
    elif where == "window":
        text += f"\n[PRU0_CTRL]\nbase = 0x00022000\nsize = 0x30\nread_latency = 3\n{line}\n"
    else:
        text += f"\n[SCRATCH]\nbase = 0x00040000\nsize = 0x100\n{line}\n"
    cfg = tmp_path / "memory_am62x.cfg"
    cfg.write_text(text)
    (tmp_path / "constants_am62x.cfg").write_text(
        (ROOT / "config" / "constants_am62x.cfg").read_text())
    with pytest.raises(ValueError, match="must be 0 or more"):
        Simulator(str(cfg))


# A device key every window overrides is unused, but a bad value is still
# refused at load, not later when one override is removed.
def test_negative_device_write_latency_refused_when_every_window_overrides(tmp_path):
    text = re.sub(r"^pru_ctrl_write_latency = .*\n", "", Path(AM62X).read_text(), flags=re.M)
    text = text.replace("[device]\n", "[device]\npru_ctrl_write_latency = -1\n", 1)
    for name, base in (("PRU0_CTRL", 0x22000), ("PRU1_CTRL", 0x24000)):
        text += (f"\n[{name}]\nbase = 0x{base:08X}\nsize = 0x30\n"
                 "read_latency = 3\nwrite_latency = 2\n")
    cfg = tmp_path / "memory_am62x.cfg"
    cfg.write_text(text)
    (tmp_path / "constants_am62x.cfg").write_text(
        (ROOT / "config" / "constants_am62x.cfg").read_text())
    with pytest.raises(ValueError, match="pru_ctrl_write_latency must be 0 or more"):
        Simulator(str(cfg))


# The same through instructions: an empty LBBO/SBBO at CONTROL (length from
# r0.b0 = 0) completes at its base latency and leaves the gate alone.
@pytest.mark.parametrize("config", [AM62X, AM243X], ids=["memory_am62x", "memory_am243x"])
@pytest.mark.parametrize("op", ["lbbo", "sbbo"])
def test_empty_transfer_at_control_keeps_the_gate(config, op):
    sim = Simulator(config)
    assert sim.load("pru0", "\n".join([
        "ldi32 r28, 0x22000", "ldi r0, 0", "ldi r2, 0",
        f"{op} &r2, r28, 0, r0.b0", "halt"])) == []
    sim.step("pru0", 3)                       # ldi32 is two instructions, then ldi x2
    sim.step("pru0")
    before = sim.cores["pru0"].counters.cycles
    sim.step("pru0")
    assert sim.cores["pru0"].fault is None
    ctrl = sim._ctrl_regions["pru0"]
    latency = ctrl.read_latency if op == "lbbo" else ctrl.write_latency
    assert sim.cores["pru0"].counters.cycles - before == 1 + latency
    assert ctrl._counting()


# One core loading or storing another core's CTRL window: the access sees the
# addressed core's count as it stands, with no per-word sampling and no store
# deferral, since that core may not be running. PRU1 is not stepped here, so
# its count stays where the test puts it. The host write to PRU1's CONTROL
# keeps these programs out of the silicon sets: on a board PRU1 would not be
# counting.
def _cross_core(config, program, pru1_cycles=1000, control=1 << 3):
    sim = Simulator(config)
    sim.cores["pru1"].counters.cycles = pru1_cycles
    sim.memory.write(CTRL["pru1"], control.to_bytes(4, "little"))
    lines = [f"ldi32 r28, {CTRL['pru1']}", *program, "halt"]
    assert sim.load("pru0", "\n".join(lines)) == []
    sim.step("pru0", 1_000)
    assert sim.cores["pru0"].halted and sim.cores["pru0"].fault is None
    return sim


def _pru1_cycle(sim):
    return int.from_bytes(sim.memory_read(CTRL["pru1"] + 12, 4), "little")


@pytest.mark.parametrize("config", [AM62X, AM243X], ids=["memory_am62x", "memory_am243x"])
def test_cross_core_burst_reads_an_idle_core_count_unsampled(config):
    sim = _cross_core(config, ["lbbo &r2, r28, 12, 4",
                               "lbbo &r8, r28, 0, 16",
                               "lbbo &r3, r28, 12, 4"])
    regs = sim.registers("pru0")
    assert regs[2] == regs[11] == regs[3] == 1000   # word 3 of the burst, then alone
    assert _pru1_cycle(sim) == 1000


@pytest.mark.parametrize("config", [AM62X, AM243X], ids=["memory_am62x", "memory_am243x"])
@pytest.mark.parametrize("offset,value,after", [
    (12, 0, 10),        # CYCLE clear lands at PRU1's count when stored: 1010 - 1000
    (0, 0, 1000),       # COUNTER_ENABLE off holds the count PRU1 had
])
def test_cross_core_store_takes_effect_at_the_addressed_count(config, offset, value, after):
    sim = _cross_core(config, [f"ldi r2, {value}", f"sbbo &r2, r28, {offset}, 4"])
    sim.cores["pru1"].counters.cycles = 1010
    assert _pru1_cycle(sim) == after


@pytest.mark.parametrize("config", [AM62X, AM243X], ids=["memory_am62x", "memory_am243x"])
def test_cross_core_reenable_resumes_from_the_held_count(config):
    sim = _cross_core(config, ["ldi r2, 8", "sbbo &r2, r28, 0, 4"], control=0)
    assert _pru1_cycle(sim) == 1000             # held while gated off, unchanged
    sim.cores["pru1"].counters.cycles += 1
    assert _pru1_cycle(sim) == 1001             # counts on PRU1's next cycle
