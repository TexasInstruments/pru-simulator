"""ICSSM hardware queue manager in MII_RT G_CFG (AM261x / AM263x).

The queue registers are not documented in SPRUJB6; the expected values here
come from silicon measurements on an LP-AM261 (October 2026).  Addresses and
expectations are typed out, not read from the model.
"""

import copy
import os

import pytest

from simulator import Simulator

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = {t: os.path.join(REPO_ROOT, "config", f"memory_{t}.cfg")
       for t in ("am261x", "am263x", "am243x", "am62x")}

G = 0x33000          # MII_RT G_CFG, PRU local address (SPRUJB6 address table)
SHARED = 0x10000     # ICSS shared RAM


def push_addr(q): return G + 0xD00 + 4 * q
def peek_addr(q): return G + 0xE00 + 4 * q
def cnt_addr(q): return G + 0xE40 + 4 * q


class Bus:
    def __init__(self, sim):
        self.m = sim.memory

    def wr32(self, a, v):
        self.m.write(a, (v & 0xFFFFFFFF).to_bytes(4, "little"))

    def rd32(self, a):
        return int.from_bytes(self.m.read(a, 4)[0], "little")

    def push(self, q, v): self.wr32(push_addr(q), v)
    def pop(self, q): return self.rd32(push_addr(q))
    def peek(self, q): return self.rd32(peek_addr(q))
    def cnt(self, q): return self.rd32(cnt_addr(q))
    def sh(self, off): return self.rd32(SHARED + off)


@pytest.fixture(params=["am261x", "am263x"])
def bus(request):
    return Bus(Simulator(CFG[request.param]))


ENTRIES = [0x4000 + 8 * i for i in range(8)]


def test_fifo_order(bus):
    for e in ENTRIES:
        bus.push(3, e)
    assert [bus.pop(3) for _ in ENTRIES] == ENTRIES
    assert bus.pop(3) == 0


def test_link_goes_into_word0_of_previous_tail(bus):
    for e in ENTRIES:
        bus.push(3, e)
    assert bus.sh(ENTRIES[0]) == ENTRIES[1]
    assert bus.sh(ENTRIES[2]) == ENTRIES[3]
    assert bus.sh(ENTRIES[-1]) == 0          # tail has no link yet


def test_pop_follows_word0_in_shared_ram(bus):
    # The next head comes from word 0 of the popped entry in shared RAM, not
    # from QM-private state.  Firmware never does this on real silicon; it is
    # a modelling rule (not measured) used here to prove the link is followed.
    bus.push(1, 0x4000)
    bus.push(1, 0x4008)
    bus.push(1, 0x4010)
    bus.wr32(SHARED + 0x4008, 0x4018)   # redirect the link of a queued entry
    assert bus.pop(1) == 0x4000
    assert bus.peek(1) == 0x4008
    assert bus.pop(1) == 0x4008
    assert bus.pop(1) == 0x4018         # followed word 0, not the pushed 0x4010


def test_pop_on_empty_returns_zero_count_zero(bus):
    assert bus.pop(5) == 0
    assert bus.cnt(5) == 0
    assert bus.peek(5) == 0


def test_push_into_emptied_queue_starts_new_chain(bus):
    bus.push(5, 0x4000)
    bus.push(5, 0x4008)
    bus.pop(5)
    bus.pop(5)
    bus.wr32(SHARED + 0x4000, 0xDEAD0000)
    bus.push(5, 0x4010)
    assert bus.sh(0x4000) == 0xDEAD0000      # no write into the stale tail
    assert bus.pop(5) == 0x4010 and bus.pop(5) == 0


def test_queues_are_independent(bus):
    bus.push(0, 0x4000)
    bus.push(31, 0x4008)
    assert bus.cnt(0) == 1 and bus.cnt(31) == 1 and bus.cnt(1) == 0
    assert bus.pop(31) == 0x4008 and bus.pop(0) == 0x4000


def test_count_tracks_depth(bus):
    for i, e in enumerate(ENTRIES, 1):
        bus.push(3, e)
        assert bus.cnt(3) == i
    bus.pop(3)
    assert bus.cnt(3) == 7


def test_count_saturates_at_1023_and_stays_wrong(bus):
    big = [0x1000 + 4 * i for i in range(2048)]
    for e in big:
        bus.push(7, e)
    assert bus.cnt(7) == 1023                 # not 0 (wrap at 1024)
    assert bus.pop(7) == big[0]
    assert bus.cnt(7) == 1022
    for _ in range(1022):
        bus.pop(7)
    assert bus.cnt(7) == 0                    # 1025 entries are still queued
    assert bus.pop(7) == big[1023]
    assert bus.pop(7) == big[1024]


def test_peek_below_16_does_not_pop(bus):
    bus.push(15, 0x4000)
    bus.push(15, 0x4008)
    assert bus.peek(15) == 0x4000
    assert bus.peek(15) == 0x4000
    assert bus.cnt(15) == 2
    assert bus.pop(15) == 0x4000


def test_peek_window_ends_at_q15_count_block_follows(bus):
    # 0xE00..0xE3C are peek registers q0..q15; 0xE40 is already the count of q0.
    bus.push(0, 0x4000)
    bus.push(20, 0x4008)
    assert bus.rd32(G + 0xE3C) == 0           # peek q15, empty
    assert bus.rd32(G + 0xE40) == 1           # count q0, not a "peek q16"
    assert bus.rd32(G + 0xE40 + 4 * 20) == 1  # count q20
    assert bus.pop(0) == 0x4000 and bus.pop(20) == 0x4008


def test_reset_clears_one_queue_only(bus):
    bus.push(9, 0x4000)
    bus.push(9, 0x4008)
    bus.push(10, 0x4010)
    bus.wr32(G + 0xF40, 9)
    assert bus.pop(9) == 0 and bus.cnt(9) == 0 and bus.peek(9) == 0
    assert bus.cnt(10) == 1 and bus.pop(10) == 0x4010
    bus.push(9, 0x4000)                         # reusable after the reset
    assert bus.pop(9) == 0x4000


def test_other_words_read_zero_and_drop_writes(bus):
    bus.wr32(G + 0x10, 0xA5A55A5A)
    assert bus.rd32(G + 0x10) == 0
    assert bus.rd32(G + 0xFFC) == 0


def test_diagnostics_recorded_not_raised_by_default():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    qm = sim.icssm_queue_manager
    b.push(2, 0)
    b.push(2, 0x4002)
    b.push(2, 0x8000)
    b.push(2, 0x14000)
    b.push(2, 0x4000)
    b.push(6, 0x4000)
    text = " | ".join(qm.diagnostics)
    for word in ("entry 0", "aligned", "outside", "upper bits", "already queued"):
        assert word in text


def test_frame_queue_convention_is_not_enforced(bus):
    # Firmware rule, not hardware: a descriptor whose word 1 is 0 may be pushed.
    bus.wr32(SHARED + 0x5004, 0)
    bus.push(1, 0x5000)
    assert bus.pop(1) == 0x5000


def test_strict_mode_raises_on_bad_entry(tmp_path):
    import configparser, shutil
    cfg = configparser.ConfigParser()
    cfg.read(CFG["am261x"])
    cfg["device"]["icssm_queue_manager"] = "strict"
    path = tmp_path / "memory.cfg"
    with open(path, "w") as f:
        cfg.write(f)
    shutil.copytree(os.path.join(REPO_ROOT, "config"), tmp_path / "config",
                    dirs_exist_ok=True)
    b = Bus(Simulator(str(path)))
    with pytest.raises(ValueError, match="not 4 byte aligned"):
        b.push(2, 0x4002)
    assert b.cnt(2) == 0
    b.push(2, 0x4000)                           # valid entries still work
    assert b.pop(2) == 0x4000


@pytest.mark.parametrize("target", ["am243x", "am62x"])
def test_not_present_on_other_targets(target):
    sim = Simulator(CFG[target])
    assert sim.icssm_queue_manager is None
    assert not any(r.name == "ICSSM_QUEUE_MANAGER" for r in sim.memory.regions)


def test_pru_firmware_can_push_and_pop():
    sim = Simulator(CFG["am261x"])
    src = f"""
        ldi32 r10, 0x{G + 0xD00 + 4 * 2:X}
        ldi32 r2, 0x4000
        sbbo &r2, r10, 0, 4
        ldi32 r2, 0x4008
        sbbo &r2, r10, 0, 4
        lbbo &r3, r10, 0, 4
        lbbo &r4, r10, 0, 4
        lbbo &r5, r10, 0, 4
        halt
    """
    assert sim.load("pru0", src) == []
    for _ in range(64):
        sim.step("pru0")
        if sim.cores["pru0"].halted:
            break
    c = sim.cores["pru0"]
    assert (c.registers.read_full(3), c.registers.read_full(4),
            c.registers.read_full(5)) == (0x4000, 0x4008, 0)


def _strict_bus(tmp_path):
    import configparser, shutil
    cfg = configparser.ConfigParser()
    cfg.read(CFG["am261x"])
    cfg["device"]["icssm_queue_manager"] = "strict"
    path = tmp_path / "memory.cfg"
    with open(path, "w") as f:
        cfg.write(f)
    shutil.copytree(os.path.join(REPO_ROOT, "config"), tmp_path / "config",
                    dirs_exist_ok=True)
    return Bus(Simulator(str(path)))


def test_strict_repush_after_pop_is_legal(tmp_path):
    b = _strict_bus(tmp_path)
    b.push(2, 0x4000)
    assert b.pop(2) == 0x4000
    b.push(2, 0x4000)                           # descriptor reuse, not "already queued"
    assert b.pop(2) == 0x4000


def test_strict_repush_after_pop_in_chain_is_legal(tmp_path):
    b = _strict_bus(tmp_path)
    b.push(2, 0x4000)
    b.push(2, 0x4008)
    assert b.pop(2) == 0x4000
    b.push(3, 0x4000)                           # popped entry may go to another queue
    assert b.pop(3) == 0x4000


def test_strict_repush_after_reset_is_legal(tmp_path):
    b = _strict_bus(tmp_path)
    b.push(4, 0x4000)
    b.push(4, 0x4008)
    b.wr32(G + 0xF40, 4)
    b.push(4, 0x4000)
    b.push(4, 0x4008)
    assert b.pop(4) == 0x4000 and b.pop(4) == 0x4008


def test_strict_double_push_still_raises(tmp_path):
    b = _strict_bus(tmp_path)
    b.push(2, 0x4000)
    with pytest.raises(ValueError, match="already queued"):
        b.push(3, 0x4000)


@pytest.mark.parametrize("v", [32, 33, 0xFFFFFFFF, 0x80000000])
def test_reset_index_out_of_range_is_ignored(bus, v):
    bus.push(0, 0x4000)
    bus.push(31, 0x4008)
    bus.wr32(G + 0xF40, v)                      # no exception, no queue touched
    assert bus.cnt(0) == 1 and bus.cnt(31) == 1
    assert bus.pop(0) == 0x4000 and bus.pop(31) == 0x4008


def test_reset_index_31_is_valid(bus):
    bus.push(31, 0x4000)
    bus.wr32(G + 0xF40, 31)
    assert bus.cnt(31) == 0 and bus.pop(31) == 0


def test_non_word_write_to_push_address_is_dropped_with_diagnostic():
    sim = Simulator(CFG["am261x"])
    qm = sim.icssm_queue_manager
    m = sim.memory
    m.write(push_addr(5), b"\x00\x40")                    # half-word
    m.write(push_addr(5), b"\x00")                        # byte
    m.write(push_addr(5) + 2, b"\x00\x00")                # misaligned half-word
    assert len(qm.diagnostics) == 3
    assert all("non-word write to queue 5" in d for d in qm.diagnostics)
    assert Bus(sim).cnt(5) == 0 and Bus(sim).pop(5) == 0


def test_non_word_write_raises_in_strict_mode(tmp_path):
    b = _strict_bus(tmp_path)
    with pytest.raises(ValueError, match="non-word write to queue 5"):
        b.m.write(push_addr(5), b"\x00\x40")


def test_non_word_write_outside_push_range_is_silent():
    sim = Simulator(CFG["am261x"])
    sim.memory.write(G + 0x10, b"\x01")
    sim.memory.write(G + 0xF40, b"\x01")                  # byte write to reset: ignored
    assert sim.icssm_queue_manager.diagnostics == []


def test_sub_word_reads_return_the_right_bytes(bus):
    bus.push(0, 0x5634)
    m = bus.m
    base = peek_addr(0)
    assert m.read(base, 4)[0] == bytes([0x34, 0x56, 0, 0])
    assert m.read(base, 1)[0] == b"\x34"
    assert m.read(base + 1, 1)[0] == b"\x56"
    assert m.read(base + 2, 1)[0] == b"\x00"
    assert m.read(base, 2)[0] == b"\x34\x56"
    assert m.read(base + 1, 2)[0] == b"\x56\x00"
    assert m.read(base + 2, 2)[0] == b"\x00\x00"


def test_multi_word_read_spans_adjacent_registers(bus):
    bus.push(0, 0x5634)
    bus.push(1, 0x6678)
    data = bus.m.read(peek_addr(0), 8)[0]
    assert data == bytes([0x34, 0x56, 0, 0, 0x78, 0x66, 0, 0])
    assert bus.m.read(peek_addr(0) + 3, 3)[0] == bytes([0, 0x78, 0x66])


def test_byte_read_of_push_address_pops_once(bus):
    bus.push(6, 0x4000)
    bus.push(6, 0x4008)
    assert bus.m.read(push_addr(6), 1)[0] == b"\x00"       # low byte of 0x4000
    assert bus.cnt(6) == 1                                 # one pop, not four


def test_entry_is_masked_to_16_bits_in_non_strict_mode():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(2, 0x15000)
    assert any("upper bits" in d for d in sim.icssm_queue_manager.diagnostics)
    assert b.pop(2) == 0x5000


def test_entry_masked_value_links_into_shared_ram(bus):
    bus.push(2, 0x4000)
    bus.push(2, 0x1_5008)
    assert bus.sh(0x4000) == 0x5008


def _qm_region(sim):
    return next(r for r in sim.memory.regions if r.name == "ICSSM_QUEUE_MANAGER")


def test_access_latency_read_2_write_1_burst_adds_cycles():
    sim = Simulator(CFG["am261x"])
    r = _qm_region(sim)
    a = push_addr(0)
    assert r.calc_read_stalls(a, 1) == 2
    assert r.calc_read_stalls(a, 4) == 2
    assert r.calc_read_stalls(a, 8) == 3
    assert r.calc_read_stalls(a, 16) == 5
    assert r.write_latency == 1


# --------------------------------------------------------------------------
# Review follow-ups (PR 136)

PRU_SEQUENCE = f"""
    ldi32 r10, 0x{G + 0xD00 + 4 * 2:X}
    ldi32 r11, 0x{G + 0xE00 + 4 * 2:X}
    ldi32 r12, 0x{G + 0xF40:X}
    ldi32 r2, 0x4000
    sbbo &r2, r10, 0, 4
    ldi32 r2, 0x4008
    sbbo &r2, r10, 0, 4
    lbbo &r3, r11, 0, 4
    lbbo &r4, r10, 0, 4
    lbbo &r5, r10, 0, 4
    lbbo &r6, r10, 0, 4
    ldi32 r2, 0x4010
    sbbo &r2, r10, 0, 4
    ldi32 r2, 2
    sbbo &r2, r12, 0, 4
    lbbo &r7, r10, 0, 4
    halt
"""


@pytest.mark.parametrize("core", ["pru0", "pru1"])
@pytest.mark.parametrize("target", ["am261x", "am263x"])
def test_firmware_push_peek_pop_reset_from_either_pru(target, core):
    sim = Simulator(CFG[target])
    assert sim.load(core, PRU_SEQUENCE) == []
    c = sim.cores[core]
    for _ in range(128):
        sim.step(core)
        if c.halted:
            break
    assert c.halted
    # peek, pop, pop, pop on empty, pop after reset
    assert [c.registers.read_full(i) for i in range(3, 8)] == [
        0x4000, 0x4000, 0x4008, 0, 0]


def test_queues_16_and_up_have_no_peek_register(bus):
    # 0xE00 + 4*20 is not a peek of q20: it is the count register of q4.
    bus.push(4, 0x4000)
    bus.push(4, 0x4008)
    bus.push(20, 0x5000)
    assert bus.rd32(peek_addr(20)) == 2
    assert bus.cnt(20) == 1 and bus.pop(20) == 0x5000


def test_host_inspection_does_not_pop():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(3, 0x4000)
    b.push(3, 0x4008)
    for _ in range(3):
        assert sim.memory_read(push_addr(3), 4) == (0x4000).to_bytes(4, "little")
    sim.memory_read(G + 0xD00, 128)                 # a dump of all 32 queues
    assert b.cnt(3) == 2
    assert b.pop(3) == 0x4000 and b.pop(3) == 0x4008
    assert sim.memory_read(push_addr(3), 4) == bytes(4)


def test_host_inspection_shows_the_head_of_a_queue_above_15():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(20, 0x4000)
    assert sim.memory_read(push_addr(20), 4) == (0x4000).to_bytes(4, "little")
    assert b.cnt(20) == 1 and b.pop(20) == 0x4000


def test_ui_step_back_restores_queue_state(monkeypatch):
    from ui import server

    sim = Simulator(CFG["am261x"])
    monkeypatch.setattr(server, "sim", sim)
    server._clear_history()
    b = Bus(sim)
    b.push(2, 0x4000)
    server._record_step("pru0")
    b.push(2, 0x4008)
    b.push(2, 0)                                    # leaves a diagnostic
    assert server._step_back("pru0")
    assert b.cnt(2) == 1
    assert sim.icssm_queue_manager.diagnostics == []
    b.push(3, 0x4008)                               # no longer owned by q2
    assert sim.icssm_queue_manager.diagnostics == []
    assert b.pop(2) == 0x4000 and b.pop(2) == 0

    server._record_step("pru0")
    assert b.pop(3) == 0x4008
    assert server._step_back("pru0")
    assert b.pop(3) == 0x4008
    server._clear_history()


def test_hard_reset_empties_the_queues():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(2, 0x4000)
    b.push(2, 0)                                    # leaves a diagnostic
    sim.hard_reset()
    assert b.cnt(2) == 0 and b.peek(2) == 0 and b.pop(2) == 0
    assert sim.icssm_queue_manager.diagnostics == []
    b.push(2, 0x4000)                               # not "already queued"
    assert sim.icssm_queue_manager.diagnostics == []


def test_popping_one_of_two_occurrences_keeps_the_other_tracked():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    diags = sim.icssm_queue_manager.diagnostics
    b.push(2, 0x4000)
    b.push(3, 0x4000)
    assert b.pop(3) == 0x4000
    diags.clear()
    b.push(4, 0x4000)                               # still sits in q2
    assert len(diags) == 1 and "already queued in q2" in diags[0]


def test_reset_keeps_occurrences_in_other_queues_tracked():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    diags = sim.icssm_queue_manager.diagnostics
    b.push(2, 0x4000)
    b.push(3, 0x4000)
    b.wr32(G + 0xF40, 3)
    diags.clear()
    b.push(4, 0x4000)
    assert len(diags) == 1 and "already queued in q2" in diags[0]


def test_redirected_link_leaves_no_stale_ownership():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(1, 0x4000)
    b.push(1, 0x4008)
    b.push(1, 0x4010)
    b.wr32(SHARED + 0x4008, 0x4018)
    assert [b.pop(1) for _ in range(3)] == [0x4000, 0x4008, 0x4018]
    for e in (0x4000, 0x4008, 0x4010):
        b.push(2, e)
    assert sim.icssm_queue_manager.diagnostics == []


@pytest.mark.parametrize("offset,length,stalls", [
    (0, 5, 3), (1, 4, 3), (2, 2, 2), (3, 2, 3), (2, 8, 4)])
def test_read_stalls_count_the_register_words_touched(offset, length, stalls):
    r = _qm_region(Simulator(CFG["am261x"]))
    assert r.calc_read_stalls(push_addr(0) + offset, length) == stalls


def test_refused_push_leaves_the_live_shared_ram_alone():
    # A cycle budget runs each instruction on a deepcopy of the simulator first.
    from mcp_server.server import PRUSimulatorMCP
    mcp = PRUSimulatorMCP(config_path=CFG["am261x"])
    sim = mcp.sim
    b = Bus(sim)
    b.push(2, 0x4000)
    assert mcp.pru_load(f"""
    ldi32 r10, 0x{push_addr(2):X}
    ldi32 r2, 0x4008
    sbbo &r2, r10, 0, 4
    halt
""", "pru0")["success"]
    core = sim.cores["pru0"]
    while core.instructions[core.pc].opcode != "SBBO":
        sim.step("pru0")
    result = mcp.pru_run_until("pru0", max_steps=5, max_cycles=1)
    assert result["reason"] == "budget_exceeded"
    assert b.cnt(2) == 1
    assert b.rd32(SHARED + 0x4000) == 0             # no link word written


def test_a_copy_of_the_simulator_links_in_its_own_shared_ram():
    sim = Simulator(CFG["am261x"])
    b = Bus(sim)
    b.push(2, 0x4000)
    other = Bus(copy.deepcopy(sim))
    other.push(2, 0x4008)
    assert other.rd32(SHARED + 0x4000) == 0x4008
    assert b.rd32(SHARED + 0x4000) == 0
