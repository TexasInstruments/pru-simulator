# tests/test_perif_drift_experiment.py
"""TX/RX firmware over the PRU0->PRU1 perif loopback."""
from pathlib import Path

from simulator import Simulator

_SRC = Path(__file__).parent.parent / "source"

TXCFG_PRU0 = 0x260E4
RXCFG_PRU1 = 0x26100
TXCFG_VAL = 0x00070010     # clk_sel=core, div=7 -> 25 MHz bit clock
RXCFG_VAL = 0x0007001F     # sample_size=7, sb_pol=1, clk_sel=core, div=7


def _setup_perif(sim):
    sim.gpcfg_write("pru0", 1)
    sim.gpcfg_write("pru1", 1)
    sim.write_perif_register("pru0", TXCFG_PRU0, TXCFG_VAL)
    sim.write_perif_register("pru1", RXCFG_PRU1, RXCFG_VAL)
    sim.perif_loopback(0, True)


def test_tx_pattern_roundtrip_python_rx():
    """TX firmware streams the counter pattern; a Python-armed RX decodes it."""
    sim = Simulator()
    _setup_perif(sim)
    errors = sim.load("pru0", (_SRC / "perif_tx_pattern.asm").read_text(encoding="utf-8"))
    assert errors == []

    ch = sim._perif["pru1"].channels[0]
    ch.arm_rx(True)

    received = []
    for _ in range(200):                      # chunked lockstep
        sim.step("pru0", 100)
        sim.cores["pru1"].io_port.perif.advance_cycles(
            sim.cores["pru0"].counters.cycles)
        while ch.rx_valid:
            received.append(ch.rx_head())
            ch.clr_val()
        if len(received) >= 32:
            break

    assert len(received) >= 32
    assert received[:32] == [i & 0xFF for i in range(32)]


def _load_demo_firmware(sim):
    assert sim.load("pru0", (_SRC / "perif_tx_pattern.asm").read_text(encoding="utf-8")) == []
    assert sim.load("pru1", (_SRC / "perif_rx_capture.asm").read_text(encoding="utf-8")) == []


def test_step_paced_produces_clean_capture():
    """Regression: instruction-lockstep corrupted the capture within bytes
    (observed 00 01 81 01 82 ...); step_paced must yield the clean pattern."""
    sim = Simulator()
    _setup_perif(sim)
    _load_demo_firmware(sim)
    for _ in range(60):
        sim.step_paced("pru0", "pru1", 1000)
    count = int.from_bytes(bytes(sim.memory_read(0x3FF8, 4)), "little")
    assert count >= 64
    data = list(sim.memory_read(0x2000, 64))
    assert data == [i & 0xFF for i in range(64)]


def test_step_paced_follow_never_leads():
    sim = Simulator()
    _setup_perif(sim)
    _load_demo_firmware(sim)
    for _ in range(50):
        sim.step_paced("pru0", "pru1", 100)
        t0 = sim._perif["pru0"]._now_ns
        t1 = sim._perif["pru1"]._now_ns
        assert t1 <= t0, f"follow leads: pru1 {t1} > pru0 {t0}"


def test_tx_firmware_self_configures():
    """No host setup at all: the TX firmware writes GPCFG0/TXCFG/CH0CFG0."""
    sim = Simulator()
    assert sim.load("pru0", (_SRC / "perif_tx_pattern.asm").read_text(encoding="utf-8")) == []
    sim.step("pru0", 40)
    assert sim.gpcfg_state("pru0")["mux_sel"] == 1
    regs = sim._perif["pru0"].registers
    assert regs.get_shared_config()["txcfg"] == 0x00070010
    assert regs.get_tx_frame_size(0) == 0


def test_rx_firmware_self_configures():
    """No host setup at all: the RX firmware writes GPCFG1/RXCFG."""
    sim = Simulator()
    assert sim.load("pru1", (_SRC / "perif_rx_capture.asm").read_text(encoding="utf-8")) == []
    sim.step("pru1", 40)
    assert sim.gpcfg_state("pru1")["mux_sel"] == 1
    assert sim._perif["pru1"].registers.get_shared_config()["rxcfg"] == 0x0007001F


def test_roundtrip_with_no_host_register_setup():
    """Only loopback is enabled by the host; firmware does the rest."""
    sim = Simulator()
    sim.perif_loopback(0, True)
    _load_demo_firmware(sim)
    for _ in range(60):
        sim.step_paced("pru0", "pru1", 1000)
    data = list(sim.memory_read(0x2000, 32))
    assert data == [i & 0xFF for i in range(32)]


def test_step_paced_rtu0_fallback_is_one_to_one():
    """No perif on rtu0: both cores advance exactly count instructions."""
    sim = Simulator()
    prog = "start:\n        add r2, r2, 1\n        jmp start\n"
    assert sim.load("pru0", prog) == []
    assert sim.load("rtu0", prog) == []
    sim.step_paced("pru0", "rtu0", 250)
    assert sim.cores["pru0"].counters.cycles == 250
    assert sim.cores["rtu0"].counters.cycles == 250
