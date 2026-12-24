"""PRU_CTRL timing from LP-AM243 PRU1, issue #70.

C11/bank addresses: SPRUIM2J Table 6-65; CYCLE offset 0x0c:
TI PRU Software Support Package include/am335x/pru_ctrl.h (common CTRL layout).
"""

from pathlib import Path

import pytest

from mem.regions import MemoryRegion
from simulator import Simulator

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("core,expected", [
    ("pru0", (1, 0x1B)), ("pru1", (1, 0x1B)),
    # RTU store is 3 cycles; the clear still lands at the start of
    # the store, which is a model assumption the board run has not checked.
    ("rtu0", (3, 0x1B)),
])
def test_am243x_cycle_store_immediate_and_after_twenty_nops(core, expected):
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    source = "\n".join(["ldi r1, 0", "sbco &r1, c11, 12, 4",
                        "lbco &r2, c11, 12, 4", *(["nop"] * 20),
                        "lbco &r3, c11, 12, 4", "halt"])
    assert sim.load(core, source) == []
    sim.step(core, 24)
    assert sim.cores[core].fault is None
    assert (sim.registers(core)[2], sim.registers(core)[3]) == expected


# Back-to-back CYCLE reads: 6 cycles measured on LP-AM243 ICSSG0, 4 cycles measured
# on LP-AM261 ICSSM0 (register level).
@pytest.mark.parametrize("device,cycles", [("am243x", 6), ("am261x", 4)])
@pytest.mark.parametrize("core,base", [("pru0", 0x22000), ("pru1", 0x24000)])
@pytest.mark.parametrize("opcode", ["lbco", "lbbo"])
def test_back_to_back_cycle_reads(device, cycles, core, base, opcode):
    sim = Simulator(str(ROOT / "config" / f"memory_{device}.cfg"))
    if opcode == "lbco":
        source = "lbco &r2, c11, 12, 4\nlbco &r3, c11, 12, 4\nhalt"
    else:
        source = f"ldi32 r1, {base}\nlbbo &r2, r1, 12, 4\nlbbo &r3, r1, 12, 4\nhalt"
    assert sim.load(core, source) == []
    if opcode == "lbbo":
        sim.step(core, 2)
    before = sim.cores[core].counters.cycles
    sim.step(core, 2)
    assert sim.cores[core].fault is None
    assert sim.registers(core)[3] - sim.registers(core)[2] == cycles
    assert sim.cores[core].counters.cycles - before == 2 * cycles


@pytest.mark.parametrize("preset,cycles", [("memory_am243x.cfg", 6), ("memory_am261x.cfg", 4),
                                         ("memory_am263x.cfg", 4)])
def test_ctrl_window_cost_by_preset(preset, cycles):
    sim = Simulator(str(ROOT / "config" / preset))
    assert sim.load("pru0", "lbco &r2, c11, 0, 4\nhalt") == []
    sim.step("pru0")
    assert sim.cores["pru0"].fault is None
    assert sim.cores["pru0"].counters.cycles == cycles


@pytest.mark.parametrize("preset,core,base", [
    ("memory_am243x.cfg", "pru0", 0x22000),
    ("memory_am243x.cfg", "rtu0", 0x23000),
    ("memory_am261x.cfg", "pru0", 0x22000),
])
def test_constant_table_register_read_uses_ctrl_window_latency(preset, core, base):
    sim = Simulator(str(ROOT / "config" / preset))
    region = next(r for r in sim.memory.regions if r.base_addr == base + 0x20)
    ctrl = next(r for r in sim.memory.regions if r.base_addr == base)
    assert region.read_latency == ctrl.read_latency
    assert sim.load(core, "lbco &r2, c11, 0x20, 4\nhalt") == []
    sim.step(core)
    # The RTU_PRU reads its own CTRL window faster.
    expected = 4 if core == "rtu0" and preset == "memory_am243x.cfg" else 1 + ctrl.read_latency
    assert sim.cores[core].counters.cycles == expected


# Silicon words: back-to-back CYCLE reads / around a DMEM LBBO / around a CTRL LBBO.
# LP-AM261 ICSSM0 PRU0 and PRU1, 16 reps each, identical: 4 / 7 / 8.
# LP-AM243 ICSSG0, same method: 6 / 9 / 12. The AM263x preset reuses the AM261x
# figure (same ICSS-M RTL; AM263x silicon not measured directly).
@pytest.mark.parametrize("preset,words", [("memory_am261x.cfg", (4, 7, 8)),
                                          ("memory_am263x.cfg", (4, 7, 8)),
                                          ("memory_am243x.cfg", (6, 9, 12))])
@pytest.mark.parametrize("core,base", [("pru0", 0x22000), ("pru1", 0x24000)])
def test_cycle_read_deltas_match_silicon(preset, words, core, base):
    def delta(middle):
        sim = Simulator(str(ROOT / "config" / preset))
        lines = [f"ldi32 r1, {base}", "ldi32 r5, 0x400", "lbbo &r2, r1, 12, 4",
                 *middle, "lbbo &r3, r1, 12, 4", "halt"]
        assert sim.load(core, chr(10).join(lines)) == []
        sim.step(core, 20)
        assert sim.cores[core].fault is None
        return sim.registers(core)[3] - sim.registers(core)[2]

    assert delta([]) == words[0]
    assert delta(["lbbo &r6, r5, 0, 4"]) == words[1]
    assert delta(["lbbo &r6, r1, 0, 4"]) == words[2]


@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_root_template_ctrl_window_costs_six_on_am243x(core):
    sim = Simulator(str(ROOT / "memory.cfg"))
    assert sim.load(core, "lbco &r2, c11, 12, 4\nhalt") == []
    sim.step(core)
    assert sim.cores[core].fault is None
    assert sim.cores[core].counters.cycles == 6


# RTU_PRU0 self-reads of every CTRL register cost four cycles. RTU_PRU1 uses
# the same assumed timing. Other CTRL reads and TX_PRU remain unchanged.
_OTHER_CTRL = [("rtu0", 0x23000), ("rtu1", 0x23800),
               ("tx_pru0", 0x25000), ("tx_pru1", 0x25800)]


@pytest.mark.parametrize("cfg", ["memory.cfg", "config/memory_am243x.cfg"])
@pytest.mark.parametrize("window,base", _OTHER_CTRL)
def test_rtu_and_tx_pru_ctrl_windows_are_mapped(cfg, window, base):
    sim = Simulator(str(ROOT / cfg))
    assert sim.load("pru0", f"ldi32 r1, {base}\nlbbo &r2, r1, 0, 4\nhalt") == []
    sim.step("pru0", 3)  # ldi32 is two instructions
    assert sim.cores["pru0"].fault is None
    assert sim.cores["pru0"].counters.cycles == 2 + 6
    sim.memory.write(base + 4, bytes.fromhex("aabbccdd"))
    assert sim.memory_read(base + 4, 4) == bytes.fromhex("aabbccdd")


@pytest.mark.parametrize("cfg", ["memory.cfg", "config/memory_am243x.cfg"])
@pytest.mark.parametrize("core,base", [("rtu0", 0x23000), ("rtu1", 0x23800)])
def test_rtu_cycle_reads_observe_the_rtu(cfg, core, base):
    sim = Simulator(str(ROOT / cfg))
    sim.cores[core].counters.cycles = 33
    assert int.from_bytes(sim.memory_read(base + 0x0C, 4), "little") == 33
    assert sim.load(core, "lbco &r2, c11, 12, 4\nlbco &r3, c11, 12, 4\nhalt") == []
    sim.step(core, 2)
    assert sim.cores[core].fault is None
    assert sim.registers(core)[3] - sim.registers(core)[2] == 4


def test_rtu_ctrl_keeps_its_constant_table_registers():
    sim = Simulator(str(ROOT / "memory.cfg"))
    sim.ctrl_write("rtu0", 0, 0x12)
    assert sim.memory_read(0x23020, 4) == (0x12).to_bytes(4, "little")


@pytest.mark.parametrize("window,base", _OTHER_CTRL)
def test_root_template_retargeted_to_icssm_keeps_absent_ctrl(tmp_path, window, base):
    text = (ROOT / "memory.cfg").read_text().replace("target = AM243x", "target = AM261x")
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text)
    sim = Simulator(str(cfg))
    sim.memory.write(base + 4, bytes.fromhex("aabbccdd"))
    assert sim.memory_read(base + 4, 4) == bytes(4)


@pytest.mark.parametrize("target", ["AM243x", "AM261x"])
def test_explicit_ctrl_region_latency_wins(tmp_path, target):
    text = (ROOT / "memory.cfg").read_text()
    text = text.replace("target = AM243x", f"target = {target}").replace(
        "pru_ctrl_read_latency = 5", "pru_ctrl_read_latency = 3").replace(
        chr(10) + "read_latency = 5", chr(10) + "read_latency = 9")
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text)
    sim = Simulator(str(cfg))
    assert sim.load("pru0", "lbco &r2, c11, 12, 4\nhalt") == []
    sim.step("pru0")
    assert sim.cores["pru0"].counters.cycles == 10


def test_partial_and_burst_cycle_readback():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    core = sim.cores["pru1"]
    core.counters.cycles = 0x12345678
    assert sim.memory_read(0x2400d, 2) == bytes.fromhex("5634")
    assert sim.memory_read(0x24008, 12) == bytes(4) + bytes.fromhex("78563412") + bytes(4)
    # Other CTRL offsets retain generic storage; no extra register side effects.
    sim.memory.write(0x24020, bytes.fromhex("aabbccdd"))
    assert sim.memory_read(0x24020, 4) == bytes.fromhex("aabbccdd")


def test_cycle_reads_observe_the_addressed_core():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    sim.cores["pru0"].counters.cycles = 10
    sim.cores["pru1"].counters.cycles = 20
    assert int.from_bytes(sim.memory_read(0x2200c, 4), "little") == 10
    assert int.from_bytes(sim.memory_read(0x2400c, 4), "little") == 20


def test_ctrl_storage_and_cycle_readback_restore_together(monkeypatch):
    from ui import server

    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    monkeypatch.setattr(server, "sim", sim)
    sim.cores["pru1"].counters.cycles = 20
    sim.memory.write(0x24020, b"abcd")
    snapshot = server._snapshot("pru1")
    sim.cores["pru1"].counters.cycles = 40
    sim.memory.write(0x24020, b"wxyz")
    server._restore("pru1", snapshot)
    assert sim.memory_read(0x24020, 4) == b"abcd"
    assert int.from_bytes(sim.memory_read(0x2400c, 4), "little") == 20


@pytest.mark.parametrize("core,base", [("pru0", 0x22000), ("pru1", 0x24000)])
def test_cycle_write_clears_the_count(core, base):
    # Reported LP-AM243 behavior: every width and value clears CYCLE.
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    sim.cores[core].counters.cycles = 100
    sim.memory.write(base + 0x0C, bytes(4))
    sim.cores[core].counters.cycles = 107
    assert int.from_bytes(sim.memory_read(base + 0x0C, 4), "little") == 7
    sim.memory.write(base + 0x0C, (50).to_bytes(4, "little"))
    sim.cores[core].counters.cycles = 109
    assert int.from_bytes(sim.memory_read(base + 0x0C, 4), "little") == 2
    # A partial write also clears the entire count.
    sim.memory.write(base + 0x0E, bytes([1, 0]))
    assert int.from_bytes(sim.memory_read(base + 0x0C, 4), "little") == 0


def test_cycle_write_through_sbco_then_lbco():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    assert sim.load("pru0", "ldi r1, 0\nsbco &r1, c11, 12, 4\nlbco &r2, c11, 12, 4\nhalt") == []
    sim.cores["pru0"].counters.cycles = 1000
    sim.step("pru0", 3)
    # The count was cleared by SBCO, so LBCO sees a small delta, not ~1000.
    assert 0 < sim.registers("pru0")[2] <= 12


@pytest.mark.parametrize("preset", ["memory_am243x.cfg", "memory_am64x.cfg"])
@pytest.mark.parametrize("offset,width", [(12, 1), (13, 1), (14, 1), (15, 1),
                                         (12, 2), (13, 2), (14, 2)])
def test_icssg_partial_cycle_writes_clear(preset, offset, width):
    sim = Simulator(str(ROOT / "config" / preset))
    sim.cores["pru0"].counters.cycles = 100
    sim.memory.write(0x22000 + offset, bytes([0xff] * width))
    assert int.from_bytes(sim.memory_read(0x2200c, 4), "little") == 0
    sim.cores["pru0"].counters.cycles = 103
    assert int.from_bytes(sim.memory_read(0x2200c, 4), "little") == 3


@pytest.mark.parametrize("preset", ["memory_am261x.cfg", "memory_am263x.cfg"])
def test_am26_cycle_write_keeps_load_behavior_unmeasured(preset):
    sim = Simulator(str(ROOT / "config" / preset))
    sim.cores["pru0"].counters.cycles = 100
    sim.memory.write(0x2200c, (0x100).to_bytes(4, "little"))
    assert int.from_bytes(sim.memory_read(0x2200c, 4), "little") == 0x100


def test_cycle_saturates_instead_of_wrapping():
    # The TRM says the count does not wrap; it stops at FFFFFFFFh.
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    sim.cores["pru0"].counters.cycles = (1 << 32) + 5
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 0xFFFFFFFF


def test_cycle_rebase_restores_with_the_region(monkeypatch):
    from ui import server

    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    monkeypatch.setattr(server, "sim", sim)
    sim.cores["pru0"].counters.cycles = 100
    sim.memory.write(0x2200C, bytes(4))
    snapshot = server._snapshot("pru0")
    sim.memory.write(0x2200C, (900).to_bytes(4, "little"))
    server._restore("pru0", snapshot)
    sim.cores["pru0"].counters.cycles = 103
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 3


@pytest.mark.parametrize("hard", [False, True])
def test_core_reset_clears_the_cycle_rebase(hard):
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    sim.cores["pru0"].counters.cycles = 100
    sim.memory.write(0x2200C, bytes(4))
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 0
    sim.hard_reset() if hard else sim.reset("pru0")
    sim.cores["pru0"].counters.cycles = 5
    assert int.from_bytes(sim.memory_read(0x2200C, 4), "little") == 5


def _declared_window_sim(tmp_path, latency_line):
    text = (ROOT / "memory.cfg").read_text()
    lines = text.splitlines()
    start = lines.index("[ICSS_CFG]")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")),
               len(lines))
    section = [line for line in lines[start:end] if not line.startswith("read_latency")]
    if latency_line:
        section.insert(1, latency_line)
    text = chr(10).join(lines[:start] + section + lines[end:])
    text = text.replace("pru_ctrl_read_latency = 5", "pru_ctrl_read_latency = 3")
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text)
    return Simulator(str(cfg))


def test_declared_ctrl_window_without_read_latency_uses_device_key(tmp_path):
    sim = _declared_window_sim(tmp_path, None)
    assert sim.load("pru0", "lbco &r2, c11, 12, 4\nhalt") == []
    sim.step("pru0")
    assert sim.cores["pru0"].counters.cycles == 4


def test_declared_ctrl_window_with_zero_read_latency_is_an_override(tmp_path):
    sim = _declared_window_sim(tmp_path, "read_latency = 0")
    assert sim.load("pru0", "lbco &r2, c11, 12, 4\nhalt") == []
    sim.step("pru0")
    assert sim.cores["pru0"].counters.cycles == 1


def test_declared_ctrl_window_keeps_line_crossing_settings(tmp_path):
    # Wrapping a declared window must carry every timing key, not only the
    # latency fields, so a line-crossing read costs what the config says.
    sim = _declared_window_sim(
        tmp_path, "line_bytes = 8\nline_cross_fit = 7\nline_readers = PRU0")
    region = sim._ctrl_regions["pru0"]
    assert (region.line_bytes, region.line_cross_fit, region.line_readers) == (
        8, 7, ("pru0",))
    plain = MemoryRegion("plain", region.base_addr, region.size, region.read_latency,
                         region.write_latency, per_word_latency=region.per_word_latency,
                         line_bytes=8, line_cross_fit=7, line_readers=("pru0",))
    crossing = region.deterministic_read_stalls(region.base_addr + 4, 8, requester="pru0")
    assert crossing == plain.deterministic_read_stalls(
        region.base_addr + 4, 8, requester="pru0")
    assert crossing > region.deterministic_read_stalls(
        region.base_addr + 4, 8, requester="pru1")


# RTU_PRU0 numbers measured on two LP-AM243 boards (PR #84). The model sits behind
# two [device] keys; without them the RTU_PRU pays the PRU cost for every access.
def _rtu_ctrl_delta(core, body, k, cfg="config/memory_am243x.cfg", text=None):
    path = ROOT / cfg
    if text is not None:
        path = text
    sim = Simulator(str(path))
    source = "\n".join(["ldi r18, 11", "ldi32 r19, 0", "lbco &r20, c11, 12, 4",
                        *[body] * k, "lbco &r21, c11, 12, 4", "halt"])
    assert sim.load(core, source) == []
    sim.step(core, 100)
    assert sim.cores[core].fault is None
    r = sim.registers(core)
    return r[21] - r[20]


@pytest.mark.parametrize("reg", [0, 4, 8, 16, 32, 36, 40, 44])
def test_rtu_self_read_of_any_ctrl_register_costs_four_cycles(reg):
    deltas = [_rtu_ctrl_delta("rtu0", f"lbco &r4, c11, {reg}, 4", k) for k in (1, 4, 8)]
    assert deltas == [8, 20, 36]  # board: 4 per read, closing CYCLE read 4


@pytest.mark.parametrize("reg", [0, 8])
def test_rtu_self_store_to_ctrl_costs_three_cycles(reg):
    deltas = [_rtu_ctrl_delta("rtu0", f"sbco &r18, c11, {reg}, 4", k) for k in (1, 2, 3)]
    assert deltas == [7, 10, 13]  # board 7/10/13


@pytest.mark.parametrize("core", ["pru0", "pru1"])
def test_pru_ctrl_timing_is_unchanged_by_the_rtu_keys(core):
    assert [_rtu_ctrl_delta(core, "lbco &r4, c11, 0, 4", k) for k in (1, 4, 8)] == [12, 30, 54]
    assert [_rtu_ctrl_delta(core, "sbco &r18, c11, 0, 4", k) for k in (1, 2, 3)] == [8, 10, 12]


def test_rtu_keys_removed_make_the_rtu_cost_what_a_pru_costs(tmp_path):
    text = (ROOT / "config" / "memory_am243x.cfg").read_text(encoding="utf-8")
    text = "\n".join(line for line in text.splitlines()
                     if not line.startswith("rtu_ctrl_"))
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text, encoding="utf-8")
    assert _rtu_ctrl_delta("rtu0", "lbco &r4, c11, 0, 4", 1, text=cfg) == 12
    assert _rtu_ctrl_delta("rtu0", "sbco &r18, c11, 0, 4", 2, text=cfg) == 10


def test_pru_reading_the_rtu_window_keeps_the_window_cost():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    assert sim.load("pru0", "ldi32 r1, 0x23000\nlbbo &r2, r1, 0, 4\nhalt") == []
    sim.step("pru0", 3)
    assert sim.cores["pru0"].counters.cycles == 2 + 6


# LP-AM243 RTU_PRU0 self-loads of 4 to 32 B from CTRL + 0, K = 1/4/8 between two
# CYCLE reads: 4 cycles for the first word plus 2 for each further word.
@pytest.mark.parametrize("cfg", ["config/memory_am243x.cfg", "config/memory_am64x.cfg"])
@pytest.mark.parametrize("length,board", [
    (4, [8, 20, 36]), (8, [10, 28, 52]), (16, [14, 44, 84]),
    (24, [18, 60, 116]), (32, [22, 76, 148])])
def test_rtu_self_burst_costs_four_plus_two_per_further_word(cfg, length, board):
    assert [_rtu_ctrl_delta("rtu0", f"lbco &r4, c11, 0, {length}", k, cfg=cfg)
            for k in (1, 4, 8)] == board


@pytest.mark.parametrize("key", ["rtu_ctrl_read_latency", "rtu_ctrl_write_latency"])
def test_negative_rtu_ctrl_key_is_refused(tmp_path, key):
    text = (ROOT / "config" / "memory_am243x.cfg").read_text(encoding="utf-8")
    text = "\n".join(f"{key} = -1" if line.startswith(key) else line
                     for line in text.splitlines())
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        Simulator(str(cfg))


@pytest.mark.parametrize("core", ["rtu0", "rtu1"])
@pytest.mark.parametrize("reg", [32, 36, 40, 44])
def test_rtu_self_store_to_the_constant_table_registers_costs_three_cycles(core, reg):
    # CTBIR/CTPPR are a separate region laid over the CTRL window; a store there
    # is priced like one to the rest of the window (assumed, not measured).
    deltas = [_rtu_ctrl_delta(core, f"sbco &r18, c11, {reg}, 4", k) for k in (1, 2, 3)]
    assert deltas == [7, 10, 13]


def _am243x_with_rtu_window(tmp_path, *latencies):
    text = (ROOT / "config" / "memory_am243x.cfg").read_text(encoding="utf-8")
    text += "\n[RTU0_WINDOW]\nbase = 0x00023000\nsize = 0x30\n" + "\n".join(latencies) + "\n"
    cfg = tmp_path / "memory.cfg"
    cfg.write_text(text, encoding="utf-8")
    return cfg


def test_window_read_latency_does_not_disable_the_rtu_store_key(tmp_path):
    cfg = _am243x_with_rtu_window(tmp_path, "read_latency = 9")
    ctrl = Simulator(str(cfg))._ctrl_regions["rtu0"]
    assert ctrl.deterministic_read_stalls(0x23000, 4, requester="RTU0") == 9
    assert ctrl.calc_write_stalls(0x23000, 4, requester="RTU0") == 2


def test_window_write_latency_overrides_only_the_rtu_store_key(tmp_path):
    cfg = _am243x_with_rtu_window(tmp_path, "write_latency = 7")
    ctrl = Simulator(str(cfg))._ctrl_regions["rtu0"]
    assert ctrl.deterministic_read_stalls(0x23000, 4, requester="RTU0") == 3
    assert ctrl.calc_write_stalls(0x23000, 4, requester="RTU0") == 7


def test_another_core_or_the_host_storing_to_the_rtu_window_pays_the_window_cost():
    sim = Simulator(str(ROOT / "config" / "memory_am243x.cfg"))
    for addr in (0x23008, 0x23020):
        region = sim.memory._find_region(addr)
        assert region.calc_write_stalls(addr, 4, requester="RTU0") == 2
        assert region.calc_write_stalls(addr, 4, requester="PRU0") == region.write_latency == 1
        assert region.calc_write_stalls(addr, 4) == 1
