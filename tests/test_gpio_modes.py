"""Enhanced GP modes: SPRUIM2J 6.4.5.2.2.3 / SPRUJB6B 7.3.5.2.2.3."""
from pathlib import Path

import pytest

from simulator import Simulator


def make_sim():
    sim = Simulator(config_path="nonexistent.cfg")
    sim.cores["pru0"].constant_table.set(4, 0x26000)
    return sim


def run(sim, src):
    assert sim.load("pru0", src) == []
    sim.cores["pru0"].run(max_steps=2000)
    assert sim.cores["pru0"].halted
    assert sim.cores["pru0"].fault is None
    return sim.registers("pru0")


@pytest.mark.parametrize("negative", [False, True])
def test_parallel_firmware(negative):
    sim = make_sim()
    # Table 14-10158: mode=1, bit2 selects the falling edge.
    assert sim.load("pru0", f"ldi r0, {1 | (4 if negative else 0)}\n"
                    "sbco &r0, c4, 8, 4\n mov r1, r31\n mov r2, r31\n halt\n") == []
    core = sim.cores["pru0"]
    core.step()
    core.step()
    sim.set_input("pru0", 16, negative)
    core.io_port.set_gpi_word(0xA55A | (int(negative) << 16))
    core.step()
    core.io_port.set_gpi_word(0x1234 | (int(not negative) << 16))
    core.step()
    # Data is latched only at the selected edge, clock remains readable.
    assert sim.registers("pru0")[1] & 0xFFFF == 0
    core.io_port.set_gpi_word(0x5678 | (int(not negative) << 16))
    assert core.io_port.read_r31() & 0xFFFF == 0x1234


def wr(sim, off, value):
    sim.memory.write(0x26000 + off, value.to_bytes(4, "little"))


def rd(sim, off):
    return int.from_bytes(sim.memory_read(0x26000 + off, 4), "little")


def advance(port, cycles):
    port.advance_devices(cycles, lambda cycle, gpi: port.gpio_modes.tick(cycle))


@pytest.mark.parametrize("a,b", [(0, 0), (2, 0), (1, 0), (1, 1), (23, 2), (30, 30)])
def test_shift_in_dividers_and_order(a, b):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    wr(sim, 8, 2 | (a << 3) | (b << 8))
    # For 37 core clocks: floor(37 / ((1+a/2)*(1+b/2))) samples.
    port.set_gpi_word(1)
    advance(port, 37)
    samples = 148 // ((a + 2) * (b + 2))
    assert port.read_r31() & 0xFFFFFFF == (1 << min(samples, 28)) - 1
    assert bool(port.read_r31() & (1 << 29)) == bool(samples)
    # Freeze the shift; active-low start bit and an explicit hand-worked stream.
    wr(sim, 20, 0)
    wr(sim, 8, 2 | (1 << 13))
    advance(port, 5)
    assert port.read_r31() == 0
    wr(sim, 20, 2)
    for bit in [1, 1]:
        port.set_gpi_word(bit)
        advance(port, 1)
    assert port.read_r31() == 0b11  # leading 1s must not trigger SB when SB_P=0
    for bit in [0, 1, 0]:
        port.set_gpi_word(bit)
        advance(port, 1)
    assert port.read_r31() == (1 << 29) | 0b11010


def test_register_status_w1c_partial_writes_and_count16():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    assert rd(sim, 8) == rd(sim, 12) == 0
    assert rd(sim, 20) == rd(sim, 24) == 0x23
    wr(sim, 8, 2)
    port.set_gpi_word(1)
    advance(port, 1)  # start bit; sixteen subsequent samples assert CNT16
    advance(port, 15)
    assert port.read_r31() & (1 << 28) == 0
    advance(port, 1)
    assert port.read_r31() & (1 << 28)
    assert rd(sim, 8) & (1 << 13)
    # An unrelated byte write must not clear the live W1C status.
    sim.memory.write(0x2600B, b"\x00")
    assert rd(sim, 8) & (1 << 13)
    advance(port, 1)
    assert port.read_r31() & (1 << 28) == 0
    sim.memory.write(0x26009, b"\x20")
    assert port.read_r31() == 0
    assert rd(sim, 8) & (1 << 13) == 0
    assert rd(sim, 12) == 0  # independent core register
    # With a multi-cycle divider (period 3), CNT16 self-clears on the next cycle.
    wr(sim, 8, 2 | (2 << 3) | (1 << 8))
    advance(port, 3)   # start bit
    advance(port, 45)  # 15 subsequent samples
    assert port.read_r31() & (1 << 28) == 0
    advance(port, 3)   # 16th subsequent sample
    assert port.read_r31() & (1 << 28)
    advance(port, 1)   # non-sampling cycle
    assert port.read_r31() & (1 << 28) == 0


@pytest.mark.parametrize("swap", [False, True])
def test_shadow_load_order_free_clock_and_disable(swap):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 8, (1 << 14) | (6 << 15))  # divider 4, clock edges every 2 cycles
    wr(sim, 20, 0x23 | (16 if swap else 0))
    advance(port, 6)
    assert any(word & 2 for _, word in port.gpio_modes.edges)  # clock without enable
    port.write_r30((1 << 29) | 0xA55A)
    port.write_r30((1 << 30) | 0x3CC3)
    port.write_r30(1 << 31)
    assert rd(sim, 8) & (1 << 25) == 0
    data = []
    for i in range(32):
        # out_phase has 2 cycles remaining until next rising edge here.
        advance(port, 4)
        data.append(port.gpo & 1)
        if i == 15:
            assert rd(sim, 8) & (1 << 25)  # SH1 selected after SH0 finishes
    words = [0xA55A, 0x3CC3]
    expected = [(word >> bit) & 1 for word in words
                for bit in (range(15, -1, -1) if swap else range(16))]
    assert data == expected
    assert rd(sim, 8) & (1 << 25) == 0
    port.write_r30(0)  # finish current shadow, then stop data; clock remains free
    # Every remaining bit, including bit15, must be present on its rising edge.
    for bit in (range(15, -1, -1) if swap else range(16)):
        advance(port, 4)
        assert port.gpo & 1 == (0xA55A >> bit) & 1
    advance(port, 2)  # clear DATAOUT after the final bit's falling clock edge
    assert not port.gpio_modes.running
    assert port.gpo & 1 == 0
    assert rd(sim, 8) & (1 << 25) == 0


@pytest.mark.parametrize("high", [False, True])
def test_fixed_count_done_and_pin_shadow(high):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 20, (4 << 8) | (int(high) << 16))
    wr(sim, 8, (1 << 14) | (6 << 15))
    # Direct R30[19:16] and R30[15:2] pass through when GP_EN=0; R30[1:0] never leaks.
    port.write_r30(0xA0003)
    assert port.gpo == 0xA0000
    wr(sim, 20, (4 << 8) | (int(high) << 16) | 64)
    port.write_r30((1 << 28) | 0xA554F)
    port.write_r30((1 << 29) | 0xC554D)  # bit 3 is 1, bit 4 is 0
    port.gpio_modes.edges.clear()
    port.write_r30(0xC0003 | (1 << 31))
    assert port.gpo == 0xC554D  # first bit before edge, gp_shadow + direct 19:16, no 1:0 leak
    advance(port, 10 if high else 12)
    assert rd(sim, 20) & (1 << 17)
    assert port.gpo & 3 == 1 | (int(high) << 1)
    rising = 0
    prev_clk = 0
    for _, word in port.gpio_modes.edges:
        clk = (word >> 1) & 1
        if clk and not prev_clk:
            rising += 1
        prev_clk = clk
    assert rising == 3  # N - 1 rising edges for N = 4
    before = list(port.gpio_modes.edges)
    advance(port, 20)
    assert port.gpio_modes.edges == before
    sim.memory.write(0x26014, b"\x40")  # do not clear DONE via another byte
    assert rd(sim, 20) & (1 << 17)
    sim.memory.write(0x26016, bytes([2 | int(high)]))
    assert not rd(sim, 20) & (1 << 17)


def test_shift_in_assembly_and_multicycle_instruction():
    sim = make_sim()
    sim.cores["pru0"].io_port.set_gpi_word(1)
    src = Path("source/gpio_shift_in.asm").read_text(encoding="utf-8-sig")
    regs = run(sim, src)
    # Sixteen post-start samples plus SB, all ones. Divider product is three.
    assert regs[1] & 0xFFFFFFF >= (1 << 17) - 1
    assert regs[1] & (1 << 29)
    # A load takes multiple cycles. Shift exactly once per elapsed core cycle.
    sim.cores["pru0"].reset()
    wr(sim, 8, 2 | (1 << 13))
    wr(sim, 20, 3)
    assert sim.load("pru0", "lbco &r4, c4, 8, 8\n halt\n") == []
    core = sim.cores["pru0"]
    before = core.counters.cycles
    core.step()
    elapsed = core.counters.cycles - before
    assert elapsed > 1
    assert core.io_port.read_r31() & 0xFFFFFFF == (1 << elapsed) - 1


def test_snapshot_and_hard_reset(monkeypatch):
    import ui.server as server
    sim = make_sim()
    monkeypatch.setattr(server, "sim", sim)
    port = sim.cores["pru0"].io_port
    wr(sim, 8, 2 | (1 << 14) | (1 << 15))
    port.set_gpi_word(1)
    port.write_r30((1 << 29) | 0xA55A)
    port.write_r30(1 << 31)
    advance(port, 11)
    snap = server._snapshot("pru0")
    advance(port, 13)
    expected = port.gpio_modes.snapshot()
    server._restore("pru0", snap)
    advance(port, 13)
    assert port.gpio_modes.snapshot() == expected
    sim.hard_reset()
    assert port.gpio_modes.shift == 0
    assert port.gpio_modes.shadows == [0, 0]
    assert port.gpio_modes.edges == []
    assert rd(sim, 8) == 0
    assert rd(sim, 20) == 0x23


@pytest.mark.parametrize("target", ["am243x", "am64x", "am261x", "am263x", "am62x"])
def test_modes_on_all_targets(sim_config, target):
    sim = Simulator(sim_config(target=target))
    sim.cores["pru0"].constant_table.set(4, 0x26000)
    sim.cores["pru0"].io_port.set_gpi_word(1)
    regs = run(sim, "ldi r0, 2\n sbco &r0, c4, 8, 4\n mov r1, r31\n halt\n")
    assert regs[1] & 1
    assert regs[1] & (1 << 29)


@pytest.mark.parametrize("mux", [1, 2, 3])
def test_other_mux_modes_do_not_run_gp(mux):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 8, (mux << 26) | (1 << 14) | 2)
    port.write_r30(0x12345)
    advance(port, 30)
    assert port.gpo == 0x12345
    assert port.gpio_modes.shift == 0
    assert port.gpio_modes.edges == []


def test_shift_out_assembly_and_pin_loopback():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.set_loopback_group(0, True)
    # Output firmware initializes both shadows. During the wait loop the input
    # divider is set to the same product, three cycles, and cleared on a known
    # output-word boundary. One bit is sampled in the middle of each data cell.
    src = Path("source/gpio_shift_out.asm").read_text(encoding="utf-8-sig")
    assert sim.load("pru0", src) == []
    core = sim.cores["pru0"]
    while not core.io_port.gpio_modes.running:
        core.step()
        assert not core.halted
    mode = port.gpio_modes
    # Advance to the end of SH1, without taking time from firmware instructions.
    # Input is still direct. This is an external pin loop, not an R31 shortcut.
    while mode.sent < 32:
        core.step()
        assert not core.halted
    while mode.clock:
        core.step()
    # Disable input, then start both dividers with phase zero at a word boundary.
    wr(sim, 20, 0x21)
    wr(sim, 8, mode.cfg | 2 | (2 << 3) | (1 << 8) | (1 << 13))
    wr(sim, 20, 0x23)
    # Output rising edges at 1.5+3n, input samples at 3+3n: 28 samples in 84
    # cycles. SH0 sends bits 0..15, then SH1 sends bits 0..11.
    before = core.counters.cycles
    while core.counters.cycles - before < 84:
        core.step()
        assert not core.halted
    assert core.counters.cycles - before == 84
    bits = [(0xA55A >> i) & 1 for i in range(16)]
    bits += [(0x3CC3 >> i) & 1 for i in range(12)]
    expected = sum(bit << (27 - i) for i, bit in enumerate(bits))
    assert port.read_r31() & 0xFFFFFFF == expected
    assert port.gpi & 1 == port.gpo & 1
    assert mode.sb


def test_vcd_retains_clock_edges_during_multicycle_load(tmp_path):
    from mcp_server.vcd_export import export_pin_waveform
    sim = make_sim()
    wr(sim, 8, (1 << 14) | (2 << 15))  # period two, one toggle each cycle
    assert sim.load("pru0", "lbco &r4, c4, 8, 8\n halt\n") == []
    result = export_pin_waveform(sim, "pru0", str(tmp_path / "gpio.vcd"), pins="0-1")
    text = (tmp_path / "gpio.vcd").read_text()
    # A multi-cycle load contains several pin transitions, not just its final one.
    assert result["transition_count"] >= 3
    assert "#5000\n" in text  # 200 MHz default => first edge at 5 ns


def test_direct_mode_identical_values_and_cycles():
    from core.pru_core import PRUCore
    sim = make_sim()
    core = sim.cores["pru0"]
    # Compare an unattached port against the integrated port, instruction by
    # instruction, including cycle counts. No new register is touched.
    from pru_io.io_port import IOPort
    plain = PRUCore("pru0", sim.memory, sim.xfr, IOPort())
    src = "ldi32 r30, 0xA0DCBA98\n mov r2, r31\n add r30, r30, 1\n halt\n"
    assert sim.load("pru0", src) == []
    assert plain.load_asm(src) == []
    for port in (core.io_port, plain.io_port):
        port.set_gpi_word(0xABCDE)
    while not core.halted:
        core.step()
        plain.step()
        assert core.io_port.gpo == plain.io_port.gpo
        assert core.io_port.read_r31() == plain.io_port.read_r31()
        assert core.counters.cycles == plain.counters.cycles


@pytest.mark.parametrize("a,b", [(0, 0), (2, 0), (1, 0), (1, 1), (23, 2), (30, 30)])
def test_shift_out_divider_edge_times(a, b):
    from fractions import Fraction
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 8, (1 << 14) | (a << 15) | (b << 20))
    advance(port, 37)
    half_period = Fraction((a + 2) * (b + 2), 8)
    toggles = int(37 / half_period)
    expected = [(half_period * n, 2 if n % 2 else 0) for n in range(1, toggles + 1)]
    assert port.gpio_modes.edges == expected


def test_parallel_example_firmware():
    sim = make_sim()
    src = Path("source/gpio_parallel_capture.asm").read_text(encoding="utf-8-sig")
    assert sim.load("pru0", src) == []
    core = sim.cores["pru0"]
    core.step()
    core.step()
    core.io_port.set_gpi_word(0x1234)
    core.step()  # wait for external strobe
    core.io_port.set_gpi_word(0x11234)
    core.step()  # qbbc observes rising edge and falls through
    core.io_port.set_gpi_word(0x15678)  # data changes while clock stays high
    core.run(max_steps=20)
    assert core.halted
    assert sim.registers("pru0")[1] == 0x11234


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_fixed_count_invalid_counts_do_not_start(count):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 20, count << 8)
    wr(sim, 8, 1 << 14)
    port.write_r30((1 << 29) | 0xA55A)
    port.write_r30(1 << 31)
    assert not port.gpio_modes.running
    assert not port.gpio_modes.done
    port.gpio_modes.edges.clear()
    advance(port, 20)
    assert port.gpio_modes.edges == []


def test_reserved_divider_31_produces_no_edges_or_samples():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 8, 2 | (31 << 3) | (1 << 14) | (31 << 15))
    port.set_gpi_word(1)
    advance(port, 40)
    assert port.read_r31() == 0
    assert port.gpio_modes.edges == []


def test_phase_restarts_on_divider_change():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    # Shift-out: DIV0=6 has half-period 2 cycles. Advance 1 cycle, then switch
    # to DIV0=14 (half-period 4 cycles) and confirm a full 4-cycle wait.
    wr(sim, 8, (1 << 14) | (6 << 15))
    advance(port, 1)
    wr(sim, 8, (1 << 14) | (14 << 15))
    advance(port, 3)
    assert port.gpo & 2 == 0
    advance(port, 1)
    assert port.gpo & 2 == 2
    # Shift-in: DIV0=6 has period 4 cycles. Advance 3 cycles, then switch to
    # DIV0=2 (period 2 cycles) and confirm the next sample takes 2 cycles.
    wr(sim, 8, 2 | (6 << 3))
    port.set_gpi_word(1)
    advance(port, 3)
    wr(sim, 8, 2 | (2 << 3))
    advance(port, 1)
    assert port.read_r31() == 0
    advance(port, 1)
    assert port.read_r31() == (1 << 29) | 1


def test_leaving_serial_output_restores_r30_pins():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.set_loopback_group(0, True)
    port.write_r30(0x0A0F4)
    wr(sim, 8, (1 << 14) | (2 << 15))
    port.write_r30((1 << 29) | 0xF0F5)
    port.write_r30(0x8000F0F4)
    advance(port, 1)  # rising edge shifts bit 0 (1) and sets clock=1
    assert port.gpo == 0xF0F7
    wr(sim, 8, 0)
    assert port.gpo == 0x0F0F4
    assert port.gpi & 0xF == 0x4
    # Leaving via mux change also restores R30 control.
    wr(sim, 8, (1 << 14) | (2 << 15))
    port.write_r30((1 << 29) | 0xF0F5)
    port.write_r30(0x800A1234)
    advance(port, 1)
    assert port.gpo == 0xA1237
    wr(sim, 8, (1 << 26) | (1 << 14))
    assert port.gpo == 0xA1234


def test_free_clock_does_not_grow_edges_or_snapshots(monkeypatch):
    import ui.server as server
    sim = make_sim()
    monkeypatch.setattr(server, "sim", sim)
    port = sim.cores["pru0"].io_port
    assert sim.load("pru0",
                    "ldi r0, 0x4000\n sbco &r0, c4, 8, 4\n"
                    "ldi r1, 10000\n loop:\n sub r1, r1, 1\n qbne loop, r1, 0\n halt\n") == []
    sim.cores["pru0"].run(max_steps=30000)
    assert sim.cores["pru0"].halted
    assert sim.cores["pru0"].counters.cycles > 20000
    assert port.gpio_modes.edges == []
    snap = server._snapshot("pru0")
    assert "edges" not in snap["gpcfg"]["modes"][0]
    assert len(repr(snap["gpcfg"])) < 1024


def test_signal_graph_reports_physical_shift_out_pins(monkeypatch):
    import ui.server as server
    sim = make_sim()
    monkeypatch.setattr(server, "sim", sim)
    core = sim.cores["pru0"]
    port = core.io_port
    wr(sim, 8, (1 << 14) | (2 << 15))
    port.write_r30((1 << 29) | 0x0001)
    core.registers.write_full(30, 1 << 31)
    port.write_r30(1 << 31)
    advance(port, 1)  # rising clock edge while bit 0 is high
    assert port.gpo & 3 == 3
    assert server._capture_sample(core)[1] == port.gpo
    assert server._state("pru0")["io"]["gpo_pins"][:2] == [1, 1]


def test_two_core_shift_out_to_shift_in_wire():
    sim = make_sim()
    assert sim.add_gpio_wire("pru0", 0, "pru1", 0)
    sim.set_gpio_drive_mask("pru0", 0x3)
    wr(sim, 8, (1 << 14) | (2 << 15) | (1 << 20))  # pru0 shift-out, period 3
    # pru1 shift-in, same product 3, active-high start bit
    sim.memory.write(0x2600C, (2 | (2 << 3) | (1 << 8)).to_bytes(4, "little"))
    src0 = Path("source/gpio_shift_out.asm").read_text(encoding="utf-8-sig")
    src1 = "loop:\n qba loop\n"
    assert sim.load("pru0", src0) == []
    assert sim.load("pru1", src1) == []
    c0, c1 = sim.cores["pru0"], sim.cores["pru1"]
    while not c0.halted:
        if c0.counters.cycles <= c1.counters.cycles:
            c0.step()
        else:
            c1.step()
    while c1.counters.cycles < c0.counters.cycles:
        c1.step()
    received = c1.io_port.read_r31() & 0xFFFFFFF
    assert c1.io_port.read_r31() & (1 << 29)
    # Build the continuous transmitted bit stream (LSB-first SH0 then SH1, repeating).
    tx_bits = ([(0xA55A >> i) & 1 for i in range(16)]
               + [(0x3CC3 >> i) & 1 for i in range(16)]) * 4
    windows = {
        sum(bit << (27 - i) for i, bit in enumerate(tx_bits[off:off + 28]))
        for off in range(len(tx_bits) - 28)
    }
    assert received in windows


def test_gpecfg_gp_en_updates_stopped_outputs_immediately():
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    for grp in range(4):
        port.set_loopback_group(grp, True)
    wr(sim, 20, 4 << 8)  # fixed count 4, stop low, GP_EN=0
    wr(sim, 8, (1 << 14) | (6 << 15))
    port.write_r30((1 << 28) | 0x5554)
    port.write_r30((1 << 29) | 0x0008)  # bit 3 is 1 (final bit of 4-bit packet)
    port.write_r30((1 << 31) | 0xAAA8)
    advance(port, 12)
    assert rd(sim, 20) & (1 << 17)  # clock is now stopped
    assert port.gpo == 0xAAA9
    assert port.gpi & 0xFFFF == 0xAAA9
    # Switching GP_EN=1 must update GPO2:15 and loopback without any clock edge.
    wr(sim, 20, (4 << 8) | 64)
    assert port.gpo == 0x5555
    assert port.gpi & 0xFFFF == 0x5555
    # Switching back to GP_EN=0 restores direct R30[15:2].
    wr(sim, 20, 4 << 8)
    assert port.gpo == 0xAAA9
    assert port.gpi & 0xFFFF == 0xAAA9


@pytest.mark.parametrize("high", [False, True])
def test_fixed_count_mid_packet_disable_respects_stop_level(high):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    port.gpio_modes.record_edges = True
    wr(sim, 20, (32 << 8) | (int(high) << 16))  # fixed count 32, CLK_FREE=0
    wr(sim, 8, (1 << 14) | (2 << 15))  # half-period 1 cycle
    port.write_r30((1 << 29) | 0x8001)  # bit 0 = 1, bit 15 = 1
    port.write_r30((1 << 30) | 0xFFFF)
    port.write_r30(1 << 31)  # bit 0 emitted before first edge
    advance(port, 6)  # 3 rising edges (bits 1..3), still in SH0
    port.write_r30(0)  # clear R30[31] mid-packet
    advance(port, 40)
    assert not port.gpio_modes.running
    assert not port.gpio_modes.clear_data_pending
    assert not (rd(sim, 20) & (1 << 17))  # count 32 did not expire -> DONE stays 0
    assert rd(sim, 8) & (1 << 25) == 0
    assert (port.gpo >> 1) & 1 == int(high)
    if not high:
        assert port.gpo & 1 == 0  # cleared after final falling edge
    # Clock stays idle at the configured stop level until re-enabled.
    before = list(port.gpio_modes.edges)
    advance(port, 10)
    assert port.gpio_modes.edges == before


@pytest.mark.parametrize("free", [True, False])
def test_reenable_before_shadow_boundary_cancels_pending_stop(free):
    sim = make_sim()
    port = sim.cores["pru0"].io_port
    wr(sim, 20, (0x23 if free else (32 << 8)))
    wr(sim, 8, (1 << 14) | (2 << 15))
    port.write_r30((1 << 29) | 0xA55A)
    port.write_r30((1 << 30) | 0x3CC3)
    port.write_r30(1 << 31)
    advance(port, 6)
    port.write_r30(0)  # transient write without bit 31
    assert port.gpio_modes.stop_pending
    port.write_r30(1 << 31)  # re-assert enable before SH0 finishes
    assert not port.gpio_modes.stop_pending
    # Advance past the 16-bit boundary into SH1; shifting must continue.
    advance(port, 30)
    assert rd(sim, 8) & (1 << 25)  # now in SH1
    assert port.gpio_modes.running


def test_serial_output_r30_write_settles_reactive_device_once():
    from perif.gpio_modes import GpioModes
    from pru_io.device_model import DeviceModel, OPEN_DRAIN, PUSH_PULL
    from pru_io.io_port import IOPort

    class CountingDevice(DeviceModel):
        name = "counter"
        nets = {2: OPEN_DRAIN, 3: PUSH_PULL}

        def __init__(self):
            self.ticks = []

        def tick(self, cycle, bus):
            self.ticks.append((cycle, (bus >> 2) & 1))
            return (1 << 3, ((bus >> 2) & 1) << 3)

    # Standalone IOPort: DeviceBus.settle ticks every reactive device on call.
    port = IOPort()
    port.gpio_modes = GpioModes(port)
    dev = CountingDevice()
    port.attach_device(dev)
    port.set_gpo_drive_mask(0x4)
    port.gpio_modes.configure(1 << 14)
    dev.ticks.clear()
    port.write_r30(0x0004)
    assert dev.ticks == [(0, 1)]
    # Repeated write with unchanged physical pins must not tick again.
    port.write_r30(0x0004)
    assert dev.ticks == [(0, 1)]

    # Simulator IOPort: verify tick_devices itself is called once per pin change.
    sim = make_sim()
    sim_port = sim.cores["pru0"].io_port
    sim_dev = CountingDevice()
    sim_port.attach_device(sim_dev)
    sim_port.set_gpo_drive_mask(0x4)
    wr(sim, 8, (1 << 14) | (2 << 15))
    settle_calls = []
    orig_tick_devices = sim_port.tick_devices
    sim_port.tick_devices = lambda cycle: (
        settle_calls.append((cycle, sim_port.gpo)), orig_tick_devices(cycle)
    )[1]
    sim_dev.ticks.clear()
    sim_port.write_r30(0x0004)
    assert settle_calls == [(0, 4)]
    assert sim_dev.ticks == [(0, 1)]


def test_asm_examples_have_register_maps():
    for name in ("gpio_parallel_capture.asm", "gpio_shift_in.asm", "gpio_shift_out.asm"):
        head = "\n".join(Path("source", name).read_text(encoding="utf-8").splitlines()[:6])
        assert "; Register map:" in head
