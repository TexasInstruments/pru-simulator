"""Targeted tests for deterministic GPIO VCD export and its MCP surface."""

import hashlib
import json

import pytest

from mcp_server.server import PRUSimulatorMCP
from mcp_server.vcd_export import (
    _vcd_identifiers,
    export_multicore_waveform,
    export_pin_waveform,
    parse_pin_selection,
)
from perif.iep import IepTimer
from simulator import Simulator


def test_parse_pin_selection_is_sorted_unique_and_rejects_invalid_ranges():
    assert parse_pin_selection("3,1-2,0x3") == [1, 2, 3]
    with pytest.raises(ValueError, match="ascending"):
        parse_pin_selection("3-1")
    with pytest.raises(ValueError, match="0-19"):
        parse_pin_selection("20")


def test_pru_vcd_export_records_deterministic_gpo_transitions(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    source = "ldi r30, 0\nldi r30, 1\nldi r30, 3\nldi r30, 2\nhalt"
    assert mcp.pru_load(source=source)["success"]

    first_path = tmp_path / "first.vcd"
    first = mcp.pru_vcd_export(path=str(first_path), pins="0-1")
    first_bytes = first_path.read_bytes()

    assert first["success"] is True
    assert first["complete"] is True
    assert first["steps_executed"] == 5
    assert first["start_cycle"] == 0
    assert first["end_cycle"] == 5
    assert first["halted"] is True
    assert first["stop_reason"] == "halted"
    assert first["transition_count"] == 3
    assert first["cycle_period_ps"] == 5000
    assert first["signals"] == [
        {"name": "gpo_0", "kind": "gpo", "pin": 0},
        {"name": "gpo_1", "kind": "gpo", "pin": 1},
    ]
    assert first["sha256"] == hashlib.sha256(first_bytes).hexdigest()
    assert "#10000\n1!\n" in first_bytes.decode("ascii")
    assert "#15000\n1\"\n" in first_bytes.decode("ascii")
    assert "#20000\n0!\n" in first_bytes.decode("ascii")
    json.dumps(first)

    mcp.pru_reset()
    assert mcp.pru_load(source=source)["success"]
    second_path = tmp_path / "second.vcd"
    second = mcp.pru_vcd_export(path=str(second_path), pins="0-1")
    assert second_path.read_bytes() == first_bytes
    assert second["sha256"] == first["sha256"]


def test_pru_vcd_export_can_capture_gpi_and_respects_step_budget(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    mcp.pru_set_input(pin=2, value=True)
    assert mcp.pru_load(source="ldi r30, 4\nldi r30, 0\nhalt")["success"]

    result = mcp.pru_vcd_export(
        path=str(tmp_path / "budget.vcd"),
        pins="2",
        include_gpi=True,
        max_steps=1,
    )

    assert result["steps_executed"] == 1
    assert result["success"] is False
    assert result["complete"] is False
    assert result["halted"] is False
    assert result["stop_reason"] == "max_steps"
    assert result["transition_count"] == 1
    assert [signal["name"] for signal in result["signals"]] == ["gpo_2", "gpi_2"]
    text = (tmp_path / "budget.vcd").read_text(encoding="ascii")
    assert "0!" in text
    assert "1\"" in text
    assert "#5000\n1!" in text


def test_pru_vcd_export_zero_step_budget_is_incomplete_and_deterministic(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    source = "ldi r30, 1\nhalt"
    assert mcp.pru_load(source=source)["success"]

    first_path = tmp_path / "zero-first.vcd"
    first = mcp.pru_vcd_export(path=str(first_path), pins="0", max_steps=0)
    first_bytes = first_path.read_bytes()

    assert first["success"] is False
    assert first["complete"] is False
    assert first["steps_executed"] == 0
    assert first["start_cycle"] == 0
    assert first["end_cycle"] == 0
    assert first["halted"] is False
    assert first["stop_reason"] == "max_steps"
    assert first["transition_count"] == 0
    assert first["sha256"] == hashlib.sha256(first_bytes).hexdigest()

    mcp.pru_reset()
    assert mcp.pru_load(source=source)["success"]
    second_path = tmp_path / "zero-second.vcd"
    second = mcp.pru_vcd_export(path=str(second_path), pins="0", max_steps=0)

    assert second_path.read_bytes() == first_bytes
    assert second["sha256"] == first["sha256"]


def _parse_vcd(text: str) -> tuple[dict[tuple[str, str], str], list[int], dict[tuple[str, str], list[tuple[int, str]]]]:
    """Parse VCD scopes, variables, timestamps, and per-(scope, name) transitions."""
    scopes: list[str] = []
    var_to_key: dict[str, tuple[str, str]] = {}
    key_to_id: dict[tuple[str, str], str] = {}
    timestamps: list[int] = []
    history: dict[tuple[str, str], list[tuple[int, str]]] = {}
    current_ts: int | None = None
    in_defs = True

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if in_defs:
            if line.startswith("$scope "):
                parts = line.split()
                scopes.append(parts[2])
            elif line.startswith("$upscope"):
                scopes.pop()
            elif line.startswith("$var "):
                parts = line.split()
                identifier = parts[3]
                name = parts[4]
                key = (scopes[-1], name)
                var_to_key[identifier] = key
                key_to_id[key] = identifier
                history[key] = []
            elif line.startswith("$enddefinitions"):
                in_defs = False
            continue
        if line.startswith("#"):
            ts = int(line[1:])
            timestamps.append(ts)
            current_ts = ts
            continue
        val = line[0]
        identifier = line[1:]
        key = var_to_key[identifier]
        assert current_ts is not None
        history[key].append((current_ts, val))

    return key_to_id, timestamps, history


def test_vcd_identifiers_extend_past_94_signals_and_preserve_prefix():
    ids = _vcd_identifiers(200)
    assert len(ids) == 200
    assert len(set(ids)) == 200
    assert ids[:94] == [chr(c) for c in range(33, 127)]
    for identifier in ids:
        assert identifier
        assert all(33 <= ord(ch) <= 126 for ch in identifier)


def test_multicore_vcd_two_cores_known_phase_and_unmerged_follower_edges(tmp_path):
    """Two cores with a 2-cycle (10 ns) phase offset and follower edges inside a lead stall."""
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    # PRU0 (lead): stall on DRAM0 read (2-cycle read + 1 cycle = 3 cycles) before setting gpo_0=1,
    # then clears gpo_0=0, then halts.
    # Cycle timeline at 200 MHz (5 ns = 5000 ps per cycle):
    #   instr 0: ldi r0, 0           -> end at 1 cy = 5000 ps
    #   instr 1: lbbo &r1, r0, 0, 4  -> 2 stall + 1 = 3 cy -> end at 4 cy = 20000 ps
    #   instr 2: ldi r30, 1          -> end at 5 cy = 25000 ps  (pru0.gpo_0 -> 1)
    #   instr 3: ldi r30, 0          -> end at 6 cy = 30000 ps  (pru0.gpo_0 -> 0)
    #   instr 4: halt                -> end at 7 cy = 35000 ps
    lead_src = (
        "ldi r0, 0\n"
        "lbbo &r1, r0, 0, 4\n"
        "ldi r30, 1\n"
        "ldi r30, 0\n"
        "halt"
    )
    # PRU1 (follower): toggles gpo_1 every cycle during pru0's lbbo stall and finishes at cycle 7.
    #   instr 0: ldi r30, 0          -> end at 1 cy = 5000 ps
    #   instr 1: ldi r30, 2          -> end at 2 cy = 10000 ps (pru1.gpo_1 -> 1)
    #   instr 2: ldi r30, 0          -> end at 3 cy = 15000 ps (pru1.gpo_1 -> 0)
    #   instr 3: ldi r30, 2          -> end at 4 cy = 20000 ps (pru1.gpo_1 -> 1)
    #   instr 4: ldi r30, 0          -> end at 5 cy = 25000 ps (pru1.gpo_1 -> 0)
    #   instr 5: nop                 -> end at 6 cy = 30000 ps
    #   instr 6: halt                -> end at 7 cy = 35000 ps
    follow_src = (
        "ldi r30, 0\n"
        "ldi r30, 2\n"
        "ldi r30, 0\n"
        "ldi r30, 2\n"
        "ldi r30, 0\n"
        "nop\n"
        "halt"
    )
    assert mcp.pru_load(lead_src, core="pru0")["success"]
    assert mcp.pru_load(follow_src, core="pru1")["success"]

    orig_observers = {name: core.cycle_observer for name, core in mcp.sim.cores.items()}
    out_path = tmp_path / "two_core_phase.vcd"
    result = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0-1"
    )
    for name, core in mcp.sim.cores.items():
        assert core.cycle_observer is orig_observers[name]

    assert result["success"] is True
    assert result["complete"] is True
    assert result["stop_reason"] == "halted"
    assert result["lead"] == "pru0"
    assert result["followers"] == ["pru1"]
    assert result["lead_steps"] == 5
    assert result["cores"]["pru0"]["end_cycle"] == 7
    assert result["cores"]["pru0"]["steps_executed"] == 5
    assert result["cores"]["pru1"]["end_cycle"] == 7
    assert result["cores"]["pru1"]["steps_executed"] == 7

    text = out_path.read_text(encoding="ascii")
    _, timestamps, history = _parse_vcd(text)
    assert timestamps == sorted(timestamps)
    assert len(timestamps) == len(set(timestamps))

    # Follower edges inside pru0's lbbo stall (5000000 -> 20000000 fs) must appear at 10000000, 15000000, 20000000 fs.
    assert result["timescale"] == "1fs"
    assert result["collapsed_transitions"] == 0
    assert history[("pru1", "gpo_1")] == [
        (0, "0"),
        (10_000_000, "1"),
        (15_000_000, "0"),
        (20_000_000, "1"),
        (25_000_000, "0"),
    ]
    assert history[("pru0", "gpo_0")] == [
        (0, "0"),
        (25_000_000, "1"),
        (30_000_000, "0"),
    ]
    # Known 15000000 fs (3-cycle) phase between pru1's first rising edge (10000000 fs) and pru0's (25000000 fs).
    pru1_rise = next(ts for ts, val in history[("pru1", "gpo_1")] if val == "1")
    pru0_rise = next(ts for ts, val in history[("pru0", "gpo_0")] if val == "1")
    assert pru0_rise - pru1_rise == 15_000_000

    # Determinism after hard_reset and reload.
    mcp.sim.hard_reset()
    assert mcp.pru_load(lead_src, core="pru0")["success"]
    assert mcp.pru_load(follow_src, core="pru1")["success"]
    second_path = tmp_path / "two_core_phase_2.vcd"
    second = mcp.pru_vcd_export_multicore(
        path=str(second_path), lead="pru0", followers=["pru1"], pins="0-1"
    )
    assert second_path.read_bytes() == out_path.read_bytes()
    assert second["sha256"] == result["sha256"]


def _make_mixed_clock_sim(monkeypatch, core_clocks_mhz: dict[str, str]) -> Simulator:
    """Construct Simulator with per-core IepTimer clocks so no stale timer remains."""
    real_iep_cls = IepTimer

    def mixed_iep(*args, **kwargs):
        kwargs["core_clocks_mhz"] = core_clocks_mhz
        return real_iep_cls(*args, **kwargs)

    monkeypatch.setattr("simulator.IepTimer", mixed_iep)
    return Simulator(config_path="nonexistent.cfg")


def test_multicore_vcd_different_core_clocks_align_on_real_time_axis(tmp_path, monkeypatch):
    """300 MHz lead vs 200 MHz follower: half-fs rounding (6666667 fs) and aligned edges."""
    sim = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "300", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    assert all(core.iep is sim.iep for core in sim.cores.values())
    assert sim.pwm.iep is sim.iep
    assert all(getattr(region, "_iep", sim.iep) is sim.iep for region in sim.memory.regions)
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim)

    # pru0 @ 300 MHz: 6 cycles = 20000000 fs (20 ns)
    #   cy 1 (3333333.33 -> 3333333 fs): gpo_0 = 1
    #   cy 2 (6666666.67 -> 6666667 fs): gpo_0 = 0  (fraction >= 0.5 fs rounds up, not floor)
    #   cy 3 (10000000 fs):              gpo_0 = 1
    #   cy 6 (20000000 fs):              halt
    assert mcp.pru_load(
        "ldi r30, 1\nldi r30, 0\nldi r30, 1\nnop\nnop\nhalt", core="pru0"
    )["success"]
    # pru1 @ 200 MHz: 4 cycles = 20000000 fs (20 ns)
    #   cy 1 (5000000 fs):  gpo_0 = 1
    #   cy 2 (10000000 fs): gpo_0 = 0
    #   cy 3 (15000000 fs): gpo_0 = 1
    #   cy 4 (20000000 fs): halt
    assert mcp.pru_load(
        "ldi r30, 1\nldi r30, 0\nldi r30, 1\nhalt", core="pru1"
    )["success"]

    out_path = tmp_path / "mixed_clocks.vcd"
    result = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0"
    )
    assert result["complete"] is True
    assert result["cores"]["pru0"]["clock_mhz"] == 300.0
    assert result["cores"]["pru1"]["clock_mhz"] == 200.0
    assert result["cores"]["pru0"]["cycle_period_fs"] == 3_333_333
    assert result["cores"]["pru1"]["cycle_period_fs"] == 5_000_000
    assert result["cores"]["pru0"]["end_cycle"] == 6
    assert result["cores"]["pru1"]["end_cycle"] == 4

    _, timestamps, history = _parse_vcd(out_path.read_text(encoding="ascii"))
    assert all(a < b for a, b in zip(timestamps, timestamps[1:]))
    assert history[("pru0", "gpo_0")] == [
        (0, "0"), (3_333_333, "1"), (6_666_667, "0"), (10_000_000, "1")
    ]
    assert history[("pru1", "gpo_0")] == [
        (0, "0"), (5_000_000, "1"), (10_000_000, "0"), (15_000_000, "1")
    ]


def test_multicore_vcd_event_sort_overshoot_and_same_timestamp_grouping(tmp_path, monkeypatch):
    """Out-of-order follower catch-up events, overshoot, and same-timestamp grouping."""
    # Lead at 200 MHz (5000000 fs), follower at 300 MHz (3333333.33 fs):
    #   lead step 1 -> 5000000 fs (gpo_0=1)
    #   follower catchup -> 3333333 fs (gpo_0=1, before lead's 5000000!) and 6666667 fs (gpo_0=0, overshoots 5000000!)
    #   lead step 2 -> 10000000 fs (gpo_0=0), follower -> 10000000 fs (gpo_0=1, same instant)
    sim = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "200", "rtu0": "200", "pru1": "300", "rtu1": "200"}
    )
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim)
    assert mcp.pru_load("ldi r30, 1\nldi r30, 0\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nldi r30, 0\nldi r30, 1\nnop\nhalt", core="pru1")["success"]

    out_path = tmp_path / "sort_overshoot.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res["complete"] is True
    text = out_path.read_text(encoding="ascii")
    _, timestamps, history = _parse_vcd(text)
    assert timestamps == [0, 3_333_333, 5_000_000, 6_666_667, 10_000_000]
    assert history[("pru0", "gpo_0")] == [(0, "0"), (5_000_000, "1"), (10_000_000, "0")]
    assert history[("pru1", "gpo_0")] == [(0, "0"), (3_333_333, "1"), (6_666_667, "0"), (10_000_000, "1")]
    assert text.count("#10000000\n") == 1
    assert "#10000000\n0!\n1\"\n" in text

    # Also cover follower reaching a shared timestamp before the lead (300 MHz lead, 200 MHz follower):
    # canonical signal order (pru0 before pru1) and single #t header must hold.
    sim2 = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "300", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    mcp2 = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim2)
    assert mcp2.pru_load("nop\nnop\nldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp2.pru_load("nop\nldi r30, 1\nhalt", core="pru1")["success"]
    out_path2 = tmp_path / "follower_first_same_ts.vcd"
    res2 = mcp2.pru_vcd_export_multicore(
        path=str(out_path2), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res2["complete"] is True
    text2 = out_path2.read_text(encoding="ascii")
    _, timestamps2, _ = _parse_vcd(text2)
    assert timestamps2 == [0, 10_000_000]
    assert "#10000000\n1!\n1\"\n" in text2

    # Sub-0.5 fs step rounding must not emit a duplicate #0 header.
    sim3 = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "3000000000", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    mcp3 = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim3)
    assert mcp3.pru_load("ldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp3.pru_load("halt", core="pru1")["success"]
    out_path3 = tmp_path / "zero_fs_edge.vcd"
    res3 = mcp3.pru_vcd_export_multicore(
        path=str(out_path3), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res3["complete"] is True
    _, timestamps3, history3 = _parse_vcd(out_path3.read_text(encoding="ascii"))
    assert timestamps3 == [0]
    assert history3[("pru0", "gpo_0")] == [(0, "0"), (0, "1")]


def test_multicore_vcd_1fs_preserves_sub_ps_pulse_and_counts_collapsed_sub_fs_pulse(tmp_path, monkeypatch):
    """1fs timescale preserves sub-ps pulses; pulses collapsing within 1fs are counted."""
    # 5,000,000 MHz (0.2 ps/cycle = 200 fs/cycle): 0 -> 1 -> 0 collapsed under 1ps, preserved under 1fs.
    sim = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "5000000", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim)
    assert mcp.pru_load("ldi r30, 1\nldi r30, 0\nhalt", core="pru0")["success"]
    assert mcp.pru_load("halt", core="pru1")["success"]
    out_path = tmp_path / "sub_ps_pulse.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res["complete"] is True
    assert res["timescale"] == "1fs"
    assert res["transition_count"] == 2
    assert res["collapsed_transitions"] == 0
    text = out_path.read_text(encoding="ascii")
    assert "$timescale 1fs $end" in text
    _, timestamps, history = _parse_vcd(text)
    assert timestamps == [0, 200, 400]
    assert history[("pru0", "gpo_0")] == [(0, "0"), (200, "1"), (400, "0")]

    # 5,000,000,000 MHz (0.2 fs/cycle): 0 -> 1 -> 0 rounds both edges to 0 fs and must be counted.
    sim2 = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "5000000000", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    mcp2 = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim2)
    assert mcp2.pru_load("ldi r30, 1\nldi r30, 0\nhalt", core="pru0")["success"]
    assert mcp2.pru_load("halt", core="pru1")["success"]
    out_path2 = tmp_path / "collapsed_pulse.vcd"
    res2 = mcp2.pru_vcd_export_multicore(
        path=str(out_path2), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res2["complete"] is True
    assert res2["transition_count"] == 0
    assert res2["collapsed_transitions"] == 2
    _, timestamps2, history2 = _parse_vcd(out_path2.read_text(encoding="ascii"))
    assert timestamps2 == [0]
    assert history2[("pru0", "gpo_0")] == [(0, "0")]

    # 10,000,000,000 MHz (0.1 fs/cycle): 0 -> 1 -> 0 -> 1 in 0 fs emits net 0 -> 1 and counts 2 collapsed.
    sim3 = _make_mixed_clock_sim(
        monkeypatch, {"pru0": "10000000000", "rtu0": "200", "pru1": "200", "rtu1": "200"}
    )
    mcp3 = PRUSimulatorMCP(config_path="nonexistent.cfg", simulator=sim3)
    assert mcp3.pru_load("ldi r30, 1\nldi r30, 0\nldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp3.pru_load("halt", core="pru1")["success"]
    out_path3 = tmp_path / "collapsed_net.vcd"
    res3 = mcp3.pru_vcd_export_multicore(
        path=str(out_path3), lead="pru0", followers=["pru1"], pins="0"
    )
    assert res3["complete"] is True
    assert res3["transition_count"] == 1
    assert res3["collapsed_transitions"] == 2
    _, timestamps3, history3 = _parse_vcd(out_path3.read_text(encoding="ascii"))
    assert timestamps3 == [0]
    assert history3[("pru0", "gpo_0")] == [(0, "0"), (0, "1")]


def test_multicore_vcd_resumed_after_prior_steps_subtracts_start_time(tmp_path):
    """Resuming mid-run after step_paced_many keeps timestamps relative to capture start."""
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("nop\nnop\nldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp.pru_load("nop\nnop\nldi r30, 2\nhalt", core="pru1")["success"]

    paced = mcp.sim.step_paced_many("pru0", ["pru1"], count=2)
    assert paced["complete"] is True

    out_path = tmp_path / "resumed.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0-1"
    )
    assert res["complete"] is True
    assert res["cores"]["pru0"]["start_cycle"] == 2
    assert res["cores"]["pru1"]["start_cycle"] == 2
    assert res["cores"]["pru0"]["end_cycle"] == 4
    assert res["cores"]["pru1"]["end_cycle"] == 4
    _, timestamps, history = _parse_vcd(out_path.read_text(encoding="ascii"))
    assert timestamps == [0, 5_000_000]
    assert history[("pru0", "gpo_0")] == [(0, "0"), (5_000_000, "1")]
    assert history[("pru1", "gpo_1")] == [(0, "0"), (5_000_000, "1")]


def test_multicore_vcd_resumed_capture_stamps_pwm_with_shared_iep_clock(tmp_path):
    """When one core is pre-stepped ahead, lagging core's PWM writes use shared IEP time."""
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    # pru0 is stepped 4 cycles (20000000 fs) ahead before capture; on step 5 (25000000 fs)
    # pru0 sets gpo_0 = 1 and shared IEP is at 25000000 fs.
    assert mcp.pru_load("nop\nnop\nnop\nnop\nldi r30, 1\nhalt", core="pru0")["success"]
    # Lagging pru1 sets gpo_0 = 1 at 5000000 fs and writes PWM0_0 at core time 15000000 fs,
    # while the shared IEP clock is already at 25000000 fs.
    assert mcp.pru_load(
        "ldi r30, 1\nldi r1, 0x5\nsbco &r1, c5, 0x40, 4\nhalt", core="pru1"
    )["success"]
    mcp.pru_step(core="pru0", count=4)

    out_path = tmp_path / "resumed_pwm.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0", include_pwm=True
    )
    assert res["complete"] is True
    assert res["collapsed_transitions"] == 0
    _, timestamps, history = _parse_vcd(out_path.read_text(encoding="ascii"))
    assert timestamps == [0, 5_000_000, 25_000_000]
    assert history[("pru1", "gpo_0")] == [(0, "0"), (5_000_000, "1")]
    assert history[("pru0", "gpo_0")] == [(0, "0"), (25_000_000, "1")]
    assert history[("pwm", "pwm_0")] == [(0, "z"), (25_000_000, "0")]
    assert history[("pwm", "pwm_1")] == [(0, "z"), (25_000_000, "0")]

    # Simultaneous PWM writes by lead and lagging follower at the same shared IEP time
    # must stay ordered at that shared IEP timestamp and count the overwritten pulse.
    mcp2 = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp2.pru_load(
        "nop\nnop\nldi r1, 0xA\nsbco &r1, c5, 0x40, 4\nhalt", core="pru0"
    )["success"]
    assert mcp2.pru_load(
        "ldi r30, 1\nldi r1, 0x5\nsbco &r1, c5, 0x40, 4\nhalt", core="pru1"
    )["success"]
    mcp2.pru_step(core="pru0", count=3)  # pru0 at cycle 3 (15000000 fs)
    out_path2 = tmp_path / "resumed_pwm_same_iep.vcd"
    res2 = mcp2.pru_vcd_export_multicore(
        path=str(out_path2), lead="pru0", followers=["pru1"], pins="0", include_pwm=True
    )
    assert res2["complete"] is True
    # pru0 sbco completes at 25000000 fs (pwm_0: z -> 1), then pru1 sbco at core time
    # 15000000 fs writes pwm_0=0 at shared IEP time 25000000 fs: net z -> 0, 2 pads each collapse 1.
    assert res2["collapsed_transitions"] == 2
    _, timestamps2, history2 = _parse_vcd(out_path2.read_text(encoding="ascii"))
    assert timestamps2 == [0, 5_000_000, 25_000_000]
    assert history2[("pru1", "gpo_0")] == [(0, "0"), (5_000_000, "1")]
    assert history2[("pwm", "pwm_0")] == [(0, "z"), (25_000_000, "0")]
    assert history2[("pwm", "pwm_1")] == [(0, "z"), (25_000_000, "0")]


def test_multicore_vcd_pwm_edge_hand_computed_and_nonzero_initial_state(tmp_path):
    """ICSSG PWM edges match hand-computed IEP times and non-zero initial states transition."""
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    # Hand-computed timeline at 200 MHz (5000 ps/cycle), sbco = 2 cycles (write_latency=1):
    #   cy 1:  ldi r1, 0x5            (PWM0_0: POS init=L(1), NEG init=L(1), act=toggle(0))
    #   cy 3:  sbco &r1, c5, 0x40, 4  -> 0x26140 -> pwm_0, pwm_1: z -> 0 at 15000 ps
    #   cy 4:  ldi r1, 3              (CMP1 = 3 ticks)
    #   cy 6:  sbco &r1, c26, 0x80, 4 -> IEP_CMP1_REG0 = 3
    #   cy 7:  ldi r1, 0x4            (CMP_CFG bit 2 = CMP1 enable)
    #   cy 9:  sbco &r1, c26, 0x70, 4 -> IEP_CMP_CFG_REG = 0x4
    #   cy 10: ldi r1, 0x11           (GLOBAL_CFG: CNT_ENABLE | DEFAULT_INC=1)
    #   cy 12: sbco &r1, c26, 0x00, 4 -> IEP starts, ticks 2 cycles (count=2)
    #   cy 13: nop                    -> IEP ticks to 3 -> CMP1 fires -> pwm_0: 0 -> 1 at 65000 ps
    #   cy 14: halt
    lead_src = (
        "ldi r1, 0x5\n"
        "sbco &r1, c5, 0x40, 4\n"
        "ldi r1, 3\n"
        "sbco &r1, c26, 0x80, 4\n"
        "ldi r1, 0x4\n"
        "sbco &r1, c26, 0x70, 4\n"
        "ldi r1, 0x11\n"
        "sbco &r1, c26, 0x00, 4\n"
        "nop\n"
        "halt"
    )
    assert mcp.pru_load(lead_src, core="pru0")["success"]
    assert mcp.pru_load("nop\nnop\nnop\nhalt", core="pru1")["success"]

    out_path = tmp_path / "pwm_edges.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"], pins="0", include_pwm=True
    )
    assert res["complete"] is True
    _, timestamps, history = _parse_vcd(out_path.read_text(encoding="ascii"))
    assert timestamps == [0, 15_000_000, 65_000_000]
    assert history[("pwm", "pwm_0")] == [(0, "z"), (15_000_000, "0"), (65_000_000, "1")]
    assert history[("pwm", "pwm_1")] == [(0, "z"), (15_000_000, "0")]
    assert history[("pwm", "pwm_2")] == [(0, "z")]


def test_multicore_vcd_three_cores_and_four_cores_over_94_signals(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi r30, 1\nnop\nnop\nhalt", core="pru0")["success"]
    assert mcp.pru_load("nop\nldi r30, 2\nhalt", core="rtu0")["success"]
    assert mcp.pru_load("nop\nnop\nldi r30, 4\nhalt", core="pru1")["success"]

    three_path = tmp_path / "three_cores.vcd"
    res3 = mcp.pru_vcd_export_multicore(
        path=str(three_path), lead="pru0", followers=["rtu0", "pru1"], pins="0-2"
    )
    assert res3["success"] is True
    assert res3["complete"] is True
    assert list(res3["cores"]) == ["pru0", "rtu0", "pru1"]

    _, timestamps, history = _parse_vcd(three_path.read_text(encoding="ascii"))
    assert timestamps == [0, 5_000_000, 10_000_000, 15_000_000]
    assert history[("pru0", "gpo_0")] == [(0, "0"), (5_000_000, "1")]
    assert history[("rtu0", "gpo_1")] == [(0, "0"), (10_000_000, "1")]
    assert history[("pru1", "gpo_2")] == [(0, "0"), (15_000_000, "1")]

    # Four cores * (20 gpo + 20 gpi) + 24 pwm = 184 signals (> 94 limit).
    mcp.sim.hard_reset()
    for core in ("pru0", "rtu0", "pru1", "rtu1"):
        assert mcp.pru_load("ldi r30, 1\nhalt", core=core)["success"]
    four_path = tmp_path / "four_cores_full.vcd"
    res4 = mcp.pru_vcd_export_multicore(
        path=str(four_path),
        lead="pru0",
        followers=["rtu0", "pru1", "rtu1"],
        pins="0-19",
        include_gpi=True,
        include_pwm=True,
    )
    assert res4["complete"] is True
    assert len(res4["signals"]) == 4 * 40 + 24
    key_to_id, _, history4 = _parse_vcd(four_path.read_text(encoding="ascii"))
    assert len(set(key_to_id.values())) == 184
    assert ("pwm", "pwm_0") in history4


def test_multicore_vcd_gpi_wire_and_pwm_and_icssm_rejection(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    mcp.pru_gpio_drive_mask(core="pru0", mask=1)
    assert mcp.sim.add_gpio_wire("pru0", 0, "pru1", 1)
    assert mcp.pru_load("ldi r30, 1\nldi r30, 0\nhalt", core="pru0")["success"]
    assert mcp.pru_load("nop\nhalt", core="pru1")["success"]
    # Step once so gpo_0 and wired gpi_1 both start at 1 before export and fall to 0.
    mcp.sim.step_paced_many("pru0", ["pru1"], count=1)

    wire_path = tmp_path / "wire.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(wire_path), lead="pru0", followers=["pru1"],
        pins="0-1", include_gpi=True,
    )
    assert res["complete"] is True
    _, _, history = _parse_vcd(wire_path.read_text(encoding="ascii"))
    assert history[("pru0", "gpo_0")] == [(0, "1"), (5_000_000, "0")]
    assert history[("pru1", "gpi_1")] == [(0, "1"), (5_000_000, "0")]

    # ICSS-M target has no PWM module.
    am261x_cfg = tmp_path / "am261x.cfg"
    am261x_cfg.write_text("[device]\ntarget = AM261x\n[DRAM0]\nbase = 0\nsize = 0x2000\n")
    icssm = PRUSimulatorMCP(config_path=str(am261x_cfg))
    assert icssm.pru_load("halt", core="pru0")["success"]
    assert icssm.pru_load("halt", core="pru1")["success"]
    with pytest.raises(ValueError, match="PWM"):
        icssm.pru_vcd_export_multicore(
            path=str(tmp_path / "no_pwm.vcd"), include_pwm=True
        )


def test_multicore_vcd_guard_ns_keeps_follower_behind_when_perif_enabled(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    for core in ("pru0", "pru1"):
        mcp.sim.gpcfg_write(core, 1)
    assert mcp.pru_load("nop\nnop\nnop\nnop\nnop\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nldi r30, 0\nhalt", core="pru1")["success"]

    out_path = tmp_path / "guarded.vcd"
    res = mcp.pru_vcd_export_multicore(
        path=str(out_path), lead="pru0", followers=["pru1"],
        pins="0", guard_ns=20.0,
    )
    # 6 cycles on lead = 30 ns; with 20 ns guard, follower reaches 10 ns (2 cycles) and
    # does not reach its halt instruction -> lead_halted (incomplete).
    assert res["success"] is False
    assert res["complete"] is False
    assert res["stop_reason"] == "lead_halted"
    assert res["cores"]["pru0"]["end_cycle"] == 6
    assert res["cores"]["pru1"]["end_cycle"] == 2
    _, _, history = _parse_vcd(out_path.read_text(encoding="ascii"))
    assert history[("pru1", "gpo_0")] == [(0, "0"), (5_000_000, "1"), (10_000_000, "0")]


def test_multicore_vcd_reports_incomplete_and_halted_lead_and_breakpoints_and_faults(tmp_path, monkeypatch):
    # 1. Lead halts while follower is still incomplete -> never complete.
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nnop\nnop\nhalt", core="pru1")["success"]
    r_lead_halt = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "lead_halt.vcd"), pins="0"
    )
    assert r_lead_halt["success"] is False
    assert r_lead_halt["complete"] is False
    assert r_lead_halt["stop_reason"] == "lead_halted"
    assert r_lead_halt["cores"]["pru0"]["halted"] is True
    assert r_lead_halt["cores"]["pru0"]["complete"] is True
    assert r_lead_halt["cores"]["pru1"]["halted"] is False
    assert r_lead_halt["cores"]["pru1"]["complete"] is False

    # 2. Max steps exhausted (including 0) -> incomplete.
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("nop\njmp 0", core="pru0")["success"]
    assert mcp.pru_load("nop\njmp 0", core="pru1")["success"]
    r_zero = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "zero.vcd"), pins="0", max_steps=0
    )
    assert r_zero["success"] is False
    assert r_zero["complete"] is False
    assert r_zero["stop_reason"] == "max_steps"
    r_max = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "max.vcd"), pins="0", max_steps=3
    )
    assert r_max["success"] is False
    assert r_max["complete"] is False
    assert r_max["stop_reason"] == "max_steps"
    assert r_max["lead_steps"] == 3

    # 3. Breakpoint on lead and breakpoint on follower -> never complete; observers restored.
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi r30, 1\nnop\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nnop\nhalt", core="pru1")["success"]
    mcp.pru_breakpoint(core="pru1", address=1)
    orig_obs = {c: core.cycle_observer for c, core in mcp.sim.cores.items()}
    r_bp_follow = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "bp_follow.vcd"), pins="0"
    )
    for c, core in mcp.sim.cores.items():
        assert core.cycle_observer is orig_obs[c]
    assert r_bp_follow["success"] is False
    assert r_bp_follow["complete"] is False
    assert r_bp_follow["stop_reason"] == "breakpoint"
    assert r_bp_follow["breakpoint_core"] == "pru1"
    assert r_bp_follow["cores"]["pru1"]["pc"] == 1

    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi r30, 1\nnop\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nnop\nhalt", core="pru1")["success"]
    mcp.pru_breakpoint(core="pru0", address=1)
    orig_obs = {c: core.cycle_observer for c, core in mcp.sim.cores.items()}
    r_bp_lead = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "bp_lead.vcd"), pins="0"
    )
    for c, core in mcp.sim.cores.items():
        assert core.cycle_observer is orig_obs[c]
    assert r_bp_lead["success"] is False
    assert r_bp_lead["complete"] is False
    assert r_bp_lead["stop_reason"] == "breakpoint"
    assert r_bp_lead["breakpoint_core"] == "pru0"

    # 4. Core fault sets core.halted=True, but must NEVER be reported complete; observers restored.
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi32 r0, 0xFFFFFFFF\nlbbo &r1, r0, 0, 4\nhalt", core="pru0")["success"]
    assert mcp.pru_load("nop\njmp 0", core="pru1")["success"]
    orig_obs = {c: core.cycle_observer for c, core in mcp.sim.cores.items()}
    r_fault = mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "fault.vcd"), pins="0"
    )
    for c, core in mcp.sim.cores.items():
        assert core.cycle_observer is orig_obs[c]
    assert r_fault["success"] is False
    assert r_fault["complete"] is False
    assert r_fault["stop_reason"] == "core_fault"
    assert r_fault["cores"]["pru0"]["halted"] is True
    assert r_fault["cores"]["pru0"]["complete"] is False
    assert r_fault["cores"]["pru0"]["fault"] is not None

    # 5. Pacing stop: pacing_incomplete (>1000 follower instructions in 1 lead stall).
    cfg = tmp_path / "slow.cfg"
    cfg.write_text(
        "[device]\npru_clock_mhz=200\n"
        "[DRAM0]\nbase=0\nsize=0x2000\nread_latency=2500\nwrite_latency=1\njitter=0\n"
    )
    slow_mcp = PRUSimulatorMCP(config_path=str(cfg))
    assert slow_mcp.pru_load("ldi r0, 0\nlbbo &r1, r0, 0, 4\nhalt", core="pru0")["success"]
    assert slow_mcp.pru_load("add r0, r0, 1\njmp 0", core="pru1")["success"]
    r_pace = slow_mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "pace_incomplete.vcd"), pins="0"
    )
    assert r_pace["success"] is False
    assert r_pace["complete"] is False
    assert r_pace["stop_reason"] == "pacing_incomplete"

    # 6. Pacing stop: pacing_catchup_failed.
    stuck_mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert stuck_mcp.pru_load("nop\njmp 0", core="pru0")["success"]
    assert stuck_mcp.pru_load("nop\njmp 0", core="pru1")["success"]
    monkeypatch.setattr(stuck_mcp.sim.cores["pru1"], "step", lambda: None)
    r_stuck = stuck_mcp.pru_vcd_export_multicore(
        path=str(tmp_path / "pace_stuck.vcd"), pins="0"
    )
    assert r_stuck["success"] is False
    assert r_stuck["complete"] is False
    assert r_stuck["stop_reason"] == "pacing_catchup_failed"


def test_multicore_vcd_validation_and_single_core_unchanged(tmp_path):
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    assert mcp.pru_load("ldi r30, 1\nhalt", core="pru0")["success"]
    assert mcp.pru_load("ldi r30, 1\nhalt", core="pru1")["success"]

    with pytest.raises(ValueError, match="empty"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), followers=[])
    with pytest.raises(ValueError, match="distinct"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), lead="pru0", followers=["pru0"])
    with pytest.raises(ValueError, match="distinct"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), lead="pru0", followers=["pru1", "pru1"])
    with pytest.raises(KeyError):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), lead="pru0", followers=["nope"])
    with pytest.raises(ValueError, match="finite"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), guard_ns=float("nan"))
    with pytest.raises(ValueError, match="non-negative"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), guard_ns=-1.0)
    with pytest.raises(ValueError, match="non-negative"):
        export_multicore_waveform(mcp.sim, str(tmp_path / "x.vcd"), max_steps=-1)

    # Single-core export_pin_waveform keeps its exact byte format and result shape.
    single_path = tmp_path / "single.vcd"
    single = export_pin_waveform(mcp.sim, "pru0", str(single_path), pins="0")
    assert single["core"] == "pru0"
    assert single["complete"] is True
    assert single_path.read_text(encoding="ascii") == (
        "$version TI PRU Simulator deterministic VCD exporter $end\n"
        "$timescale 1ps $end\n"
        "$scope module pru0 $end\n"
        "$var wire 1 ! gpo_0 $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n"
        "0!\n"
        "#5000\n"
        "1!\n"
    )
    json.dumps(single)
