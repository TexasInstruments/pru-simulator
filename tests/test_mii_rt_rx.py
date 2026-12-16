"""MII_RT receive path (TI pru-simulator issue #125, RX half).

Expected values come from SPRUIM2J 6.4.11 / SPRUJB6 7.3.10 (cited per test),
minimum, maximum and boundary frame lengths (N = 60..72, 124..136, 1500..1512
including FCS) and independent Python CRC32.
"""

import zlib

import pytest

from tests.mii_rt_helpers import *   # noqa: F401,F403
from tests import mii_rt_helpers as H

# Frame length sets, bytes after SFD including the 4-byte FCS.
BOUNDARY_N = list(range(60, 73)) + list(range(124, 137)) + list(range(1500, 1513))
SHORT_N = [60, 63, 64, 65, 96, 124, 131]


def good_frame(port, n, **kw):
    """Frame of n bytes after the SFD, FCS included, injected on *port*."""
    return port.inject_frame(H.payload(n - 4), **kw)


# --------------------------------------------------------------------------
# Registers
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
def test_register_reset_values(sim_config, target):
    # SPRUIM2J Tables 14-11325 / 14-11331 / 14-11357 reset values.
    sim = H.Simulator(sim_config(target=target))
    assert H.read_word(sim, H.MII_RT_CFG + 0x40) == 0x05F1003F      # RX_FRMS0
    assert H.read_word(sim, H.MII_RT_CFG + 0x44) == 0x05F1003F      # RX_FRMS1
    assert H.read_word(sim, H.MII_RT_CFG + 0x48) & 0x1FF == 0xE1    # RX_PCNT0: max Eh, min 1h
    assert H.read_word(sim, H.MII_RT_CFG + 0x00) == 0               # RXCFG0
    assert H.read_word(sim, H.G_CFG) & 1 == 1                       # TX_L1_EN resets to 1h


def test_rxcfg_reserved_bits_read_zero(sim_config):
    sim = H.Simulator(sim_config(target="am243x"))
    H.write_word(sim, H.MII_RT_CFG, 0xFFFFFFFF)
    assert H.read_word(sim, H.MII_RT_CFG) == 0x3FF       # bits 31-10 RESERVED, read 0


def test_event_interface_names(sim_config):
    sim = H.Simulator(sim_config(target="am243x"))
    sim.intc.raise_event(7)
    sim.intc.clear_event(7)


# --------------------------------------------------------------------------
# R31 RX interface (6.4.11.2.3.6)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("n", BOUNDARY_N)
def test_r31_receives_frame_byte_for_byte(sim_config, target, n):
    sim, core = H.make(sim_config, target)
    frame = good_frame(sim.mii_rt.port(0), n)
    data, flags = H.collect_r31(core)
    assert data == H.payload(n - 4) + (zlib.crc32(H.payload(n - 4)) & 0xFFFFFFFF).to_bytes(4, "little")
    assert flags & H.RX_SOF and flags & H.RX_SFD and flags & H.RX_EOF
    # RX_MIN_FRM resets to 3Fh = 64 bytes after SFD incl. CRC (Table 14-11325), so
    # N = 60..63 are runts to the hardware at reset defaults.
    assert bool(flags & H.MIN_FRM) is (n < 64)
    assert bool(flags & H.RX_ERROR) is (n < 64)
    assert not flags & (H.ERROR_CRC | H.RX_ERR | H.MAX_FRM)
    assert frame.fcs_good


def test_r31_flags_not_visible_before_the_120ns_sync_delay(sim_config):
    # 6.4.11.2.3.6 note 2: data reaches the PRU ~120 ns after the MII pins.
    sim, core = H.make(sim_config)          # 200 MHz: 5 ns / cycle
    good_frame(sim.mii_rt.port(0), 64)
    H.run(core, 20)                          # 100 ns < 120 ns
    assert not H.r31(core) & H.RX_SOF
    H.run(core, 8)                           # 140 ns
    assert H.r31(core) & H.RX_SOF


def test_first_byte_follows_rx_cut_preamble(sim_config):
    # RXCFG[2] RX_CUT_PREAMBLE=1: first byte seen by the PRU is DA;
    # =0: "All data from Ethernet PHY are passed on to PRU register".
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE)
    sim.mii_rt.port(0).inject_frame(b"\xAA" * 60)
    data, _ = H.collect_r31(core)
    assert data[:4] == b"\xAA" * 4 and len(data) == 64
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE)
    sim.mii_rt.port(0).inject_frame(b"\xAA" * 60)
    data, _ = H.collect_r31(core)
    assert data[:8] == b"\x55" * 7 + b"\xD5" and len(data) == 8 + 64


def test_r31_word_and_byte_ready_flags(sim_config):
    # Table 6-129: BYTE_RDY = low byte valid, WORD_RDY = both valid.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(bytes([1, 2, 3]) + bytes(60))
    H.run_until(core, lambda: H.r31(core) & H.BYTE_RDY)
    v = H.r31(core)
    assert v & H.DATA_RDY and v & 0xFF == 1
    H.run_until(core, lambda: H.r31(core) & H.WORD_RDY)
    v = H.r31(core)
    assert v & 0xFF == 1 and (v >> 8) & 0xFF == 2


def test_pop16_drains_a_buffered_frame_two_bytes_at_a_time(sim_config):
    # A 32-byte frame fits the L1 FIFO; read it after it has fully arrived
    # using RX_POP16 (Table 6-144 bit 17) and WORD_RDY.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(28))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    out = bytearray()
    while H.r31(core) & H.BYTE_RDY:
        v = H.r31(core)
        assert v & H.WORD_RDY
        out += bytes([v & 0xFF, (v >> 8) & 0xFF])
        H.cmd(core, H.POP16)
        H.run(core, 2)
    assert bytes(out) == H.payload(28) + zlib.crc32(H.payload(28)).to_bytes(4, "little")


def test_pop_latency_two_cycles(sim_config):
    # 6.4.11.2.3.6 / Table 6-129: RX_POP to BYTE_RDY/WORD_RDY has 2 cycles latency.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(bytes(range(1, 61)))
    H.run_until(core, lambda: H.r31(core) & H.WORD_RDY)
    H.run(core, 40)                           # let several bytes queue up
    assert H.r31(core) & 0xFF == 1
    H.cmd(core, H.POP8)
    H.run(core, 1)
    assert H.r31(core) & 0xFF == 1            # not yet
    H.run(core, 1)
    assert H.r31(core) & 0xFF == 2            # 2 cycles later: next byte


def test_byte_swap_and_data_rdy_mode(sim_config):
    # Table 6-145: RX_BYTE_SWAP=1 puts Byte0 in R31[15:8].
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.BYTE_SWAP)
    sim.mii_rt.port(0).inject_frame(bytes([0x11, 0x22]) + bytes(58))
    H.run_until(core, lambda: H.r31(core) & H.WORD_RDY)
    assert H.r31(core) & 0xFFFF == 0x1122
    # RX_DATA_RDY_MODE_DIS=1: bit 16 is TX_EOF, not DATA_RDY.
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.DATA_RDY_MODE_DIS)
    sim.mii_rt.port(0).inject_frame(bytes(60))
    H.run_until(core, lambda: H.r31(core) & H.BYTE_RDY)
    assert not H.r31(core) & H.DATA_RDY


def test_flag_clear_commands(sim_config):
    # Table 6-144: RX_SOF_CLR / RX_SFD_CLR / RX_EOF_CLR / RX_ERROR_CLR.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(bytes(40))     # runt: sets MIN_FRM + RX_ERROR
    _, flags = H.collect_r31(core)
    v = H.r31(core)
    assert v & H.RX_SOF and v & H.RX_SFD and v & H.RX_EOF and v & H.MIN_FRM and v & H.RX_ERROR
    H.cmd(core, H.SOF_CLR)
    assert not H.r31(core) & H.RX_SOF and H.r31(core) & H.RX_SFD
    H.cmd(core, H.SFD_CLR)
    assert not H.r31(core) & H.RX_SFD
    H.cmd(core, H.EOF_CLR)
    assert not H.r31(core) & (H.RX_EOF | H.EOF_ERROR) and H.r31(core) & H.MIN_FRM
    H.cmd(core, H.ERROR_CLR)
    assert not H.r31(core) & (H.MIN_FRM | H.RX_ERROR)


def test_l1_fifo_overflow_drops_and_reset_recovers(sim_config):
    # 6.4.11.2.3.6 note 1: unread data overflows the 32-byte FIFO, an event is
    # raised and RX_RESET recovers.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run(core, 16 * 80)                      # whole frame passed, nothing popped
    held = []
    while H.r31(core) & H.BYTE_RDY:
        held.append(H.r31(core) & 0xFF)
        H.cmd(core, H.POP8)
        H.run(core, 2)
    assert held == list(H.payload(32))        # first 32 bytes kept, rest dropped
    assert (38, ) == tuple(e for e in sim.intc.raised if e == 38)[:1]   # PRU0_RX_OVERFLOW
    H.cmd(core, H.RESET)
    assert not H.r31(core) & (H.BYTE_RDY | H.RX_EOF)


def test_rx_disabled_and_mux_select(sim_config):
    sim, core = H.make(sim_config, rxcfg=H.CUT_PRE)            # RX_ENABLE = 0
    sim.mii_rt.port(0).inject_frame(bytes(60))
    H.run(core, 3000)
    assert not H.r31(core) & (H.RX_SOF | H.BYTE_RDY)
    # RX_MUX_SEL=1 attaches PRU0 to port 1.
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    sim.mii_rt.port(0).inject_frame(b"\x01" * 60)
    sim.mii_rt.port(1).inject_frame(b"\x02" * 60)
    data, _ = H.collect_r31(core)
    assert data[:4] == b"\x02" * 4


def test_r31_is_gpio_unless_gpi_mode_is_mii(sim_config):
    # 6.4.11.2.3.6: "the PRU GPI mode should be set for MII_G_RT mode".
    sim, core = H.make(sim_config)
    sim.gpcfg_write("pru0", 0)
    sim.mii_rt.port(0).inject_frame(bytes(60))
    H.run(core, 3000)
    assert H.r31(core) == 0


@pytest.mark.parametrize("target", H.TARGETS)
def test_firmware_reads_frame_through_r31_with_instructions(sim_config, target):
    # Real PRU code: poll BYTE_RDY, store byte, RX_POP8 (write r31.w2 = 1).
    sim, core = H.make(sim_config, target)
    n = 24
    sim.mii_rt.port(0).inject_frame(H.payload(n - 4))
    asm = f"""
        ldi  r10, 0x100
        ldi  r12, {n}
    poll:
        mov  r6, r31
        qbbc poll, r6, 17
        sbbo r6.b0, r10, 0, 1
        add  r10, r10, 1
        ldi  r31.w2, 1
        add  r0, r0, 0
        add  r0, r0, 0
        sub  r12, r12, 1
        qbne poll, r12, 0
        halt
    """
    assert core.load_asm(asm) == []
    core.pc = 0
    core.run(max_steps=200_000)
    assert core.halted
    got = sim.memory.read(0x100, n)[0]
    want = H.payload(n - 4) + (zlib.crc32(H.payload(n - 4)) & 0xFFFFFFFF).to_bytes(4, "little")
    assert got == want


# --------------------------------------------------------------------------
# CRC, RX_ERR, frame size, preamble checks
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("n", [64, 65, 100, 1518])
def test_bad_fcs_flags_error_crc_and_event(sim_config, target, n):
    sim, core = H.make(sim_config, target)
    frame = sim.mii_rt.port(0).inject_frame(H.payload(n - 4), fcs="bad")
    assert not frame.fcs_good
    data, flags = H.collect_r31(core)
    assert len(data) == n                         # data still delivered
    assert flags & H.ERROR_CRC                    # bit 24
    assert not flags & H.RX_ERROR                 # CRC is not part of RX_ERROR (Table 6-129 bit 19)
    assert 36 in sim.intc.raised                  # PRU0_RX_CRC, system event 36
    H.cmd(core, H.ERROR_CLR)
    assert not H.r31(core) & H.ERROR_CRC


def test_good_fcs_never_flags_crc(sim_config):
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    _, flags = H.collect_r31(core)
    assert not flags & H.ERROR_CRC
    assert 36 not in sim.intc.raised
    assert {35, 34, 42} <= set(sim.intc.raised)   # SOF, SFD, EOF of PRU0


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("err_at", [0, 1, 17, 40])
def test_rx_err_discards_from_the_error_byte(sim_config, target, err_at):
    # 6.4.11.2.3.4: all nibbles from the RX_ERR nibble on are discarded.
    sim, core = H.make(sim_config, target)
    sim.mii_rt.port(0).inject_frame(H.payload(76), rx_err_at=err_at)
    data, flags = H.collect_r31(core)
    assert data == H.payload(76)[:err_at]
    assert flags & H.RX_ERR and flags & H.RX_ERROR and flags & H.RX_EOF
    assert not flags & H.ERROR_CRC                # truncated frame: no CRC verdict
    assert 32 in sim.intc.raised                  # PRU0_RX_ERR


def test_rx_err_does_not_stop_the_next_frame(sim_config):
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(76), rx_err_at=10)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.collect_r31(core)
    H.cmd(core, H.EOF_CLR | H.ERROR_CLR | H.SOF_CLR | H.SFD_CLR)
    data, flags = H.collect_r31(core)
    assert data == H.payload(60) + (zlib.crc32(H.payload(60)) & 0xFFFFFFFF).to_bytes(4, "little")
    assert not flags & (H.RX_ERR | H.RX_ERROR)


@pytest.mark.parametrize("n,min_err,max_err", [
    (63, True, False),       # RX_MIN_FRM reset 3Fh: N+1 = 64 bytes minimum
    (64, False, False),
    (1522, False, False),    # RX_MAX_FRM reset 5F1h: N+1 = 1522 bytes maximum
    (1523, False, True),
])
def test_frame_size_limits(sim_config, n, min_err, max_err):
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(n - 4))
    data, flags = H.collect_r31(core)
    assert bool(flags & H.MIN_FRM) is min_err
    assert bool(flags & H.MAX_FRM) is max_err
    assert bool(flags & H.RX_ERROR) is (min_err or max_err)
    if max_err:
        assert len(data) == 1522                 # truncated at the marker
        assert not flags & H.ERROR_CRC
    else:
        assert len(data) == n


def test_frame_size_registers_are_honoured(sim_config):
    sim, core = H.make(sim_config)
    H.write_word(sim, H.MII_RT_CFG + 0x40, (99 << 16) | 79)     # max 100, min 80 bytes
    sim.mii_rt.port(0).inject_frame(H.payload(76))               # 80 bytes: ok
    sim.mii_rt.port(0).inject_frame(H.payload(77))               # 81 bytes
    sim.mii_rt.port(0).inject_frame(H.payload(98))               # 102 bytes: too long
    _, f1 = H.collect_r31(core)
    assert not f1 & (H.MIN_FRM | H.MAX_FRM)
    H.cmd(core, H.EOF_CLR | H.ERROR_CLR)
    _, f2 = H.collect_r31(core)
    assert not f2 & (H.MIN_FRM | H.MAX_FRM)
    H.cmd(core, H.EOF_CLR | H.ERROR_CLR)
    d3, f3 = H.collect_r31(core)
    assert f3 & H.MAX_FRM and len(d3) == 100


def test_preamble_count_checks(sim_config):
    # RX_PCNT reset: max Eh (16th nibble builds 0xD5 = 7 preamble bytes), min 1h.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=7)
    _, flags = H.collect_r31(core)
    assert not flags & (H.MAX_PRE | H.RX_ERROR)
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=8)   # 17th nibble is D
    _, flags = H.collect_r31(core)
    assert flags & H.MAX_PRE and flags & H.RX_ERROR
    # min 3 nibbles of 5 before D5: a bare SFD has one (the SFD's own low nibble)
    sim, core = H.make(sim_config)
    H.write_word(sim, H.MII_RT_CFG + 0x48, (0xE << 4) | 3)
    sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=0)
    _, flags = H.collect_r31(core)
    assert flags & H.RX_ERROR and not flags & H.MAX_PRE


# --------------------------------------------------------------------------
# Link speed and timing (port model)
# --------------------------------------------------------------------------

def test_port_timing_100m_and_1g(sim_config):
    sim, _ = H.make(sim_config, "am243x")
    p = sim.mii_rt.port(0)
    f = p.inject_frame(bytes(60))
    # 100 Mbit/s MII: 80 ns per byte; wire = 7 + 1 + 64 bytes
    assert f.end_ns - f.start_ns == 72 * 80
    sim.mii_rt.set_link_speed(1, 1000)
    g = sim.mii_rt.port(1).inject_frame(bytes(60))
    assert g.end_ns - g.start_ns == 72 * 8        # 1 Gbit/s: 8 ns per byte


def test_back_to_back_frames_keep_minimum_ifg(sim_config):
    sim, _ = H.make(sim_config)
    p = sim.mii_rt.port(0)
    a = p.inject_frame(bytes(60))
    b = p.inject_frame(bytes(60))
    assert b.start_ns - a.end_ns == 12 * 80       # 96 bit times at 100 Mbit/s
    with pytest.raises(ValueError):
        p.inject_frame(bytes(60), ifg_bytes=11)


def test_1g_not_available_on_icssm(sim_config):
    sim, _ = H.make(sim_config, "am261x")
    with pytest.raises(ValueError):
        sim.mii_rt.set_link_speed(0, 1000)


@pytest.mark.parametrize("target", H.TARGETS)
def test_back_to_back_frames_at_min_ifg_through_r31(sim_config, target):
    sim, core = H.make(sim_config, target)
    p = sim.mii_rt.port(0)
    frames = [H.payload(60, seed=s) for s in (1, 2, 3)]
    for fr in frames:
        p.inject_frame(fr)
    for fr in frames:
        data, flags = H.collect_r31(core)
        assert data == fr + (zlib.crc32(fr) & 0xFFFFFFFF).to_bytes(4, "little")
        assert not flags & (H.ERROR_CRC | H.RX_ERROR)
        H.cmd(core, H.EOF_CLR | H.SOF_CLR | H.SFD_CLR)


def test_1g_frame_reaches_r31_on_icssg(sim_config):
    sim, core = H.make(sim_config, "am243x", clock=250)
    sim.mii_rt.set_link_speed(0, 1000)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    data, flags = H.collect_r31(core)
    assert len(data) == 64 and flags & H.RX_EOF
    # 72 wire bytes at 8 ns = 576 ns (+120 ns sync) = 174 cycles at 250 MHz;
    # at 100 Mbit/s the same frame would need 5760 ns = 1440 cycles.
    assert core.counters.cycles < 400


# --------------------------------------------------------------------------
# RX L2 (6.4.11.2.3.7)
# --------------------------------------------------------------------------

L2_CFG = H.RX_ENABLE | H.CUT_PRE | H.L2_EN


@pytest.mark.parametrize("target", H.TARGETS)
@pytest.mark.parametrize("n", BOUNDARY_N)
def test_l2_receives_frame_across_both_banks(sim_config, target, n):
    sim, core = H.make(sim_config, target, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(n - 4))
    data, first, last, flags = H.collect_l2(core)
    want = H.payload(n - 4) + (zlib.crc32(H.payload(n - 4)) & 0xFFFFFFFF).to_bytes(4, "little")
    assert data == want
    # Table 6-130 status byte: bit 5 RX_SOF, bit 4 RX_SFD, bit 1 STATUS_RDY, bit 3 RX_EOF
    assert first & 0x30 == 0x30 and first & 0x02
    assert last & 0x08 and last & 0x02
    assert not last & 0x80                         # ERROR_CRC clear
    assert flags & H.RX_EOF


@pytest.mark.parametrize("n", [60, 64, 70, 128, 131])
def test_l2_bad_fcs_sets_status_error_crc(sim_config, n):
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(n - 4), fcs="bad")
    data, first, last, flags = H.collect_l2(core)
    assert len(data) == n
    assert last & 0x80 and last & 0x08             # Table 6-130 bit 7 with EOF
    assert flags & H.ERROR_CRC


def test_l2_rx_err_status_bits(sim_config):
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(76), rx_err_at=20)
    data, first, last, flags = H.collect_l2(core)
    assert data == H.payload(76)[:20]
    bank, status, ptr = H.bank_image(core, 0)
    assert ptr == 20
    assert status[10] & 0x05 == 0x05               # entry of the error: RX_ERR bit0 + RX_ERROR bit2
    assert flags & H.RX_ERR


def test_l2_write_pointer_counts_bytes_and_wraps(sim_config):
    # Table 6-131: R18[5:0] byte pointer, 0 = Bank0.R2.Byte0, 63 = Bank1.R9.Byte3.
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(46))   # 50 bytes
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    assert H.bank_image(core, 0)[2] == 50 and H.bank_image(core, 1)[2] == 50
    assert H.bank_image(core, 1)[0][:18] == (H.payload(46) + zlib.crc32(H.payload(46)).to_bytes(4, "little"))[32:50]


def test_l2_xin_instruction_reads_bank_registers(sim_config):
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    pl = H.payload(26)
    sim.mii_rt.port(0).inject_frame(pl)               # 30 bytes
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    assert core.load_asm("xin 20, &r2, 68\nxin 21, &r30, 4\nhalt") == []
    core.pc = 0
    core.run(max_steps=10)
    body = pl + zlib.crc32(pl).to_bytes(4, "little")
    regs = core.registers.regs
    got = b"".join(r.to_bytes(4, "little") for r in regs[2:10])
    assert got[:30] == body
    assert regs[18] & 0x3F == 30                      # R18 = write pointer
    assert not core.unsupported_xfr                   # IDs 20/21 are modelled now


def test_l2_backpressure_until_done_and_reset(sim_config):
    # 6.4.11.2.3.7: L2 backpressures L1 after the L2 EOF until RX_L2_DONE.
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    p = sim.mii_rt.port(0)
    p.inject_frame(H.payload(76))
    p.inject_frame(H.payload(28, seed=9))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 6000)                                 # second frame fully on the wire
    body = H.payload(76) + zlib.crc32(H.payload(76)).to_bytes(4, "little")
    assert H.bank_image(core, 0)[2] == 80 % 64        # pointer has not moved since EOF
    assert H.bank_image(core, 0)[0][:16] == body[64:80]   # first frame intact, second not written
    # Firmware clears the flags, then signals RX_L2_DONE (no RX_RESET: it would
    # flush the frame waiting in L1).  The held frame then flows into L2 behind
    # the first one: pointer 16 -> 48.
    H.cmd(core, H.SOF_CLR | H.SFD_CLR | H.EOF_CLR)
    sim.mii_rt.rx[0].l2_done()
    H.run(core, 8)
    want = H.payload(28, seed=9) + zlib.crc32(H.payload(28, seed=9)).to_bytes(4, "little")
    b0, st0, ptr = H.bank_image(core, 0)
    b1, st1, _ = H.bank_image(core, 1)
    assert ptr == 48
    assert b0[16:32] + b1[:16] == want
    assert st0[8] & 0x32 == 0x32                       # SOF, SFD, STATUS_RDY on its first entry
    assert st1[7] & 0x0A == 0x0A                       # EOF + STATUS_RDY on its last entry
    assert H.r31(core) & H.RX_EOF


def test_rx_l2_done_clears_listed_flags_only(sim_config):
    # Table 6-129: bits 29, 28, 24, 20 are cleared by RX_L2_DONE; SOF/SFD are not.
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(60), fcs="bad")
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    assert H.r31(core) & H.ERROR_CRC
    sim.mii_rt.rx[0].l2_done()
    v = H.r31(core)
    assert not v & (H.RX_EOF | H.ERROR_CRC | H.MIN_FRM | H.MAX_FRM)
    assert v & H.RX_SOF and v & H.RX_SFD


@pytest.mark.parametrize("n", [60, 70, 100])
def test_l2_done_without_rx_reset_leaves_pointer_mid_buffer(sim_config, n):
    # Table 6-137: "IF Packet less than 64B you also need to issue RX_RESET".
    # L2 DONE + SOF/EOF clear does not replace the RX FIFO reset: R18 is not
    # rewound, so the next frame starts mid-buffer.
    sim, core = H.make(sim_config, "am261x", rxcfg=L2_CFG)
    p = sim.mii_rt.port(0)
    p.inject_frame(H.payload(n - 4))
    p.inject_frame(H.payload(n - 4, seed=5))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    ptr1 = H.bank_image(core, 0)[2]
    assert ptr1 == n % 64
    sim.mii_rt.rx[0].l2_done()
    H.cmd(core, H.SOF_CLR | H.SFD_CLR | H.EOF_CLR)    # DONE + clears, no RX_RESET
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    ptr2 = H.bank_image(core, 0)[2]
    assert ptr2 == (2 * n) % 64                       # second frame did not start at R18 = 0
    assert ptr2 != n % 64 or n % 64 == 0


def test_rx_reset_zeroes_l2_and_pointer_and_aborts_frame(sim_config):
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    p = sim.mii_rt.port(0)
    p.inject_frame(H.payload(200))
    H.run(core, 16 * 60)                               # ~50 data bytes in
    assert 40 < H.bank_image(core, 0)[2] < 64
    H.cmd(core, H.RESET)
    data, status, ptr = H.bank_image(core, 0)
    assert ptr == 0 and data == bytes(32) and status == bytes(16)
    assert not H.r31(core) & (H.RX_SOF | H.RX_EOF)
    H.run(core, 16 * 250)                              # rest of the aborted frame passes
    assert H.bank_image(core, 0)[2] == 0              # "remaining frame is not placed into the FIFO"
    assert 42 in sim.intc.raised                       # RX_RESET mid-frame causes an EOF event
    p.inject_frame(H.payload(60))                      # a new frame is received normally
    data, first, last, flags = H.collect_l2(core)
    assert len(data) == 64


def test_l2_scratch_pad_mode(sim_config):
    # 6.4.11.2.6.4: RX_L2_EN=0 -> banks are a plain read/write scratch pad,
    # addressed by register; RX_RESET has no effect.
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE)
    core.registers.regs[4] = 0xDEADBEEF
    core.registers.regs[5] = 0x01020304
    asm = "xout 20, &r4, 8\nxout 21, &r4, 4\nldi r4, 0\nldi r5, 0\nxin 20, &r4, 8\nxin 21, &r8, 8\nhalt"
    assert core.load_asm(asm) == []
    core.pc = 0
    core.run(max_steps=20)
    assert core.registers.regs[4:6] == [0xDEADBEEF, 0x01020304]
    assert core.registers.regs[8:10] == [0, 0]         # bank 1 holds R8.. = zero
    H.cmd(core, H.RESET)
    assert core.accelerators[20].xin(4, 4) == (0xDEADBEEF).to_bytes(4, "little")
    assert core.accelerators[21].xin(4, 4) == (0xDEADBEEF).to_bytes(4, "little")


def test_iet_mode_meta_data(sim_config):
    # ICSS_G_CFG[2] RX_L2_G_EN=1: R10:R13 hold meta data (Table 6-133): R10.b0 SMD
    # = D5h, R12:R13 the eight bytes before the data (55h x7, SMD), cleared on RX_L2_DONE.
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.L2_EN)     # preamble kept (CUT=0)
    H.write_word(sim, H.G_CFG, H.read_word(sim, H.G_CFG) | 4)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run_until(core, lambda: H.r31(core) & H.RX_EOF)
    H.run(core, 8)
    img = core.accelerators[20].xin(10, 16)
    assert img[0] == 0xD5
    assert img[8:16] == b"\x55" * 7 + b"\xD5"
    sim.mii_rt.rx[0].l2_done()
    assert core.accelerators[20].xin(10, 16) == bytes(16)


@pytest.mark.parametrize("target", H.TARGETS)
def test_port1_reaches_pru1_with_pru1_event_numbers(sim_config, target):
    sim, core = H.make(sim_config, target, pru=1, rxcfg=H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    sim.mii_rt.port(1).inject_frame(H.payload(60), fcs="bad")
    data, flags = H.collect_r31(core)
    assert len(data) == 64 and flags & H.ERROR_CRC
    # PRU1_RX_SOF 47, PRU1_RX_SFD 46, PRU1_RX_CRC 48, PRU1_RX_EOF 54
    assert {47, 46, 48, 54} <= set(sim.intc.raised)
    assert not {35, 34, 36, 42} & set(sim.intc.raised)


def test_strict_unsupported_xfr_accepts_rx_l2(sim_config):
    sim, core = H.make(sim_config, "am261x", rxcfg=L2_CFG)
    sim.set_strict_unsupported_xfr(True)
    assert core.load_asm("xin 20, &r2, 32\nxin 21, &r2, 32\nhalt") == []
    core.pc = 0
    core.run(max_steps=10)
    assert core.halted and not core.unsupported_xfr


# --------------------------------------------------------------------------
# Flag and status bit detail (Tables 6-129 and 6-130)
# --------------------------------------------------------------------------

def test_l2_status_sof_and_sfd_are_separate_bits(sim_config):
    # Table 6-130: bit 5 = RX_SOF, bit 4 = RX_SFD.  Without RX_CUT_PREAMBLE the
    # SOF belongs to the first preamble byte and the SFD to byte 7, so the
    # first status entry holds SOF only and the entry holding byte 7 SFD only.
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.L2_EN)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run_until(core, lambda: H.bank_image(core, 0)[2] >= 10)
    data, status, _ = H.bank_image(core, 0)
    assert data[:8] == b"\x55" * 7 + b"\xD5"
    assert status[0] & 0x20 and not status[0] & 0x10        # SOF, no SFD
    assert status[3] & 0x10 and not status[3] & 0x20        # SFD, no SOF
    # With RX_CUT_PREAMBLE the first data byte follows the SFD: both on entry 0.
    sim, core = H.make(sim_config, rxcfg=L2_CFG)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run_until(core, lambda: H.bank_image(core, 0)[2] >= 4)
    status = H.bank_image(core, 0)[1]
    assert status[0] & 0x20 and status[0] & 0x10


def test_error_clr_clears_max_preamble_error(sim_config):
    # Table 6-129 bit 26: RX_MAX_PRE_CNT_ERR is cleared by RX_ERROR_CLR only.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=8)
    H.collect_r31(core)
    assert H.r31(core) & H.MAX_PRE
    H.cmd(core, H.EOF_CLR | H.SOF_CLR | H.SFD_CLR)
    assert H.r31(core) & H.MAX_PRE
    H.cmd(core, H.ERROR_CLR)
    assert not H.r31(core) & (H.MAX_PRE | H.RX_ERROR)


def test_eof_error_bit_follows_eof_and_error_events(sim_config):
    # Table 6-129 bit 27: RX_EOF_ERROR is set by RX_EOF or RX_ERROR and cleared
    # by RX_EOF_CLR and/or RX_ERROR_CLR.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.collect_r31(core)
    v = H.r31(core)
    assert v & H.RX_EOF and v & H.EOF_ERROR and not v & H.RX_ERROR
    H.cmd(core, H.EOF_CLR)
    assert not H.r31(core) & (H.RX_EOF | H.EOF_ERROR)
    # an RX_ERROR frame: ERROR_CLR alone clears bit 27 while EOF stays
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60), preamble=8)
    H.collect_r31(core)
    v = H.r31(core)
    assert v & H.RX_ERROR and v & H.RX_EOF and v & H.EOF_ERROR
    H.cmd(core, H.ERROR_CLR)
    v = H.r31(core)
    assert v & H.RX_EOF and not v & (H.EOF_ERROR | H.RX_ERROR)


def test_rx_error_without_eof_sets_eof_error(sim_config):
    # RX_ERROR alone (RX_ERR mid-frame, before the frame ends) sets bit 27.
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(200), rx_err_at=20)
    H.run_until(core, lambda: H.r31(core) & H.RX_ERR)
    v = H.r31(core)
    assert v & H.RX_ERROR and v & H.EOF_ERROR and not v & H.RX_EOF


@pytest.mark.parametrize("target", H.TARGETS)
def test_l2_byte_swap_swaps_each_byte_pair(sim_config, target):
    # Table 6-145: RX_BYTE_SWAP applies to R31 and to the RX L2 buffer.
    data = bytes(range(0x10, 0x10 + 28))
    plain, _ = H.make(sim_config, target, rxcfg=L2_CFG)
    swapped, core_s = H.make(sim_config, target, rxcfg=L2_CFG | H.BYTE_SWAP)
    plain.mii_rt.port(0).inject_frame(data)
    swapped.mii_rt.port(0).inject_frame(data)
    core_p = plain.cores["pru0"]
    for c in (core_p, core_s):
        H.run_until(c, lambda c=c: H.bank_image(c, 0)[2] >= 30)
    img_p = H.bank_image(core_p, 0)[0]
    img_s = H.bank_image(core_s, 0)[0]
    assert img_p[:28] == data
    want = bytearray(data)
    for i in range(0, 28, 2):
        want[i], want[i + 1] = want[i + 1], want[i]
    assert img_s[:28] == bytes(want)


# --------------------------------------------------------------------------
# R31 routing across GPI mode changes
# --------------------------------------------------------------------------

def test_mii_mode_owns_r31_when_sigma_delta_enable_is_still_latched(sim_config):
    # One GPI mode at a time, selected by GPCFG: an R30[25] left set by earlier
    # sigma-delta code must not keep R31 away from the receiver.
    sim, core = H.make(sim_config)
    sim.gpcfg_write("pru0", 3)                       # sigma-delta mode
    core.io_port.write_r30(1 << 25)                  # sd_en latched
    sim.gpcfg_write("pru0", H.GPCFG_MII)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run(core, 100)
    assert H.r31(core) & H.RX_SOF                    # read path
    H.cmd(core, H.SOF_CLR)
    assert not H.r31(core) & H.RX_SOF                # command path


def test_mii_command_is_not_also_taken_as_a_sigma_delta_command(sim_config, monkeypatch):
    # R31 bit 23 is RX_ERROR_CLR here and "reinit" in sigma-delta mode.
    sim, core = H.make(sim_config)
    sim.gpcfg_write("pru0", 3)
    core.io_port.write_r30(1 << 25)
    sim.gpcfg_write("pru0", H.GPCFG_MII)
    taken = []
    monkeypatch.setattr(core.io_port.sd_filter, "process_r31_command", taken.append)
    H.cmd(core, H.ERROR_CLR)
    assert taken == []


# --------------------------------------------------------------------------
# Each receiver sees the wire on its own core's time
# --------------------------------------------------------------------------

def add_pru1(sim, rxcfg=H.RX_ENABLE | H.CUT_PRE):
    """Configure PRU1 on an existing simulator (port 0 unless MUX_SEL is set)."""
    core = sim.cores["pru1"]
    assert core.load_asm(H.SPIN) == []
    core.reset()
    sim.gpcfg_write("pru1", H.GPCFG_MII)
    H.write_word(sim, H.MII_RT_CFG + 4, rxcfg)
    return core


@pytest.mark.parametrize("target", H.TARGETS)
def test_lagging_core_does_not_see_bytes_from_its_future(sim_config, target):
    sim, pru0 = H.make(sim_config, target)
    pru1 = add_pru1(sim)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run(pru0, 3000)                                # only PRU0 moves in time
    assert H.r31(pru0) & H.RX_SOF
    assert H.r31(pru1) == 0
    assert 47 not in sim.intc.raised                 # PRU1_RX_SOF
    data, _ = H.collect_r31(pru1, limit=20_000)      # arrives on PRU1's time
    assert data[:60] == H.payload(60)


@pytest.mark.parametrize("target", H.TARGETS)
def test_mux_switch_does_not_replay_a_frame_that_already_passed(sim_config, target):
    sim, core = H.make(sim_config, target)
    sim.mii_rt.port(1).inject_frame(b"\x02" * 60)
    H.run(core, 3000)                                # passes while port 0 is selected
    H.write_word(sim, H.MII_RT_CFG, H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    H.run(core, 100)
    assert H.r31(core) == 0
    assert 35 not in sim.intc.raised                 # PRU0_RX_SOF
    sim.mii_rt.port(1).inject_frame(b"\x03" * 60)
    data, _ = H.collect_r31(core, limit=20_000)
    assert data[:60] == b"\x03" * 60


# --------------------------------------------------------------------------
# Core reset and hardware reset
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
def test_resetting_one_core_keeps_the_other_cores_frames(sim_config, target):
    sim, pru0 = H.make(sim_config, target)
    add_pru1(sim)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    sim.reset("pru1")                                # both select port 0
    data, _ = H.collect_r31(pru0, limit=20_000)
    assert data[:60] == H.payload(60)


def test_reset_core_does_not_receive_frames_that_passed_before_the_reset(sim_config):
    sim, pru0 = H.make(sim_config)
    pru1 = add_pru1(sim)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run(pru0, 3000)
    sim.reset("pru1")                                # PRU1 restarts at the present
    H.run(pru1, 3000)
    assert H.r31(pru1) == 0


@pytest.mark.parametrize("port", [0, 1])
def test_reset_core_still_receives_a_frame_that_had_not_arrived(sim_config, port):
    sim, pru0 = H.make(sim_config)
    mux = H.MUX_SEL if port else 0
    pru1 = add_pru1(sim, H.RX_ENABLE | H.CUT_PRE | mux)
    H.run(pru0, 1000)
    sim.mii_rt.port(port).inject_frame(H.payload(60))   # starts at the present
    sim.reset("pru1")
    data, _ = H.collect_r31(pru1, limit=20_000)
    assert data[:60] == H.payload(60)


def test_core_reset_also_passes_over_the_unselected_port(sim_config):
    sim, pru0 = H.make(sim_config)
    pru1 = add_pru1(sim)                             # port 0
    sim.mii_rt.port(1).inject_frame(H.payload(60))
    H.run(pru0, 3000)                                # passes before the reset
    sim.reset("pru1")
    H.write_word(sim, H.MII_RT_CFG + 4, H.RX_ENABLE | H.CUT_PRE | H.MUX_SEL)
    H.run(pru1, 100)
    assert H.r31(pru1) == 0


def test_frame_injected_after_a_core_reset_arrives_without_delay(sim_config):
    sim, core = H.make(sim_config)
    H.run(core, 50_000)
    sim.reset("pru0")
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    data, _ = H.collect_r31(core, limit=5_000)       # 72 wire bytes are ~1200 cycles
    assert data[:60] == H.payload(60)


def test_hard_reset_drops_queued_frames(sim_config):
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    sim.hard_reset()
    H.run(core, 3000)
    assert H.r31(core) == 0
    assert sim.mii_rt.port(0).injected == []


# --------------------------------------------------------------------------
# Cost when the wire is idle
# --------------------------------------------------------------------------

def test_idle_wire_does_no_time_conversion_per_instruction(sim_config):
    sim, core = H.make(sim_config)
    path = sim.mii_rt.rx[0]
    convert, calls = path.cycle_time_ns, []
    path.cycle_time_ns = lambda cycles: calls.append(cycles) or convert(cycles)
    H.run(core, 200)
    assert calls == []
    # The port still knows the present: a frame injected now starts now.
    frame = sim.mii_rt.port(0).inject_frame(H.payload(60))
    assert frame.start_ns == core.counters.cycles * 5      # 200 MHz


# --------------------------------------------------------------------------
# UI step-back
# --------------------------------------------------------------------------

@pytest.mark.parametrize("port", [0, 1])
def test_step_back_receives_the_same_bytes_again(sim_config, monkeypatch, port):
    from ui import server
    mux = H.MUX_SEL if port else 0
    sim, core = H.make(sim_config, rxcfg=H.RX_ENABLE | H.CUT_PRE | mux)
    monkeypatch.setattr(server, "sim", sim)
    path = sim.mii_rt.rx[0]
    sim.mii_rt.port(port).inject_frame(H.payload(60))
    H.run(core, 200)                                 # a few bytes into the frame
    snap = server._snapshot("pru0")
    before = H.r31(core)
    H.run(core, 2000)
    after, fifo = H.r31(core), [entry[0] for entry in path.l1]
    server._restore("pru0", snap)
    assert H.r31(core) == before
    H.run(core, 2000)
    assert H.r31(core) == after
    assert [entry[0] for entry in path.l1] == fifo


def test_step_back_across_eof_keeps_an_rx_reset_frame_aborted(sim_config, monkeypatch):
    from ui import server
    sim, core = H.make(sim_config)
    monkeypatch.setattr(server, "sim", sim)
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    H.run(core, 200)
    H.cmd(core, H.RESET)                             # abort mid-frame
    snap = server._snapshot("pru0")
    H.run(core, 2000)                                # the aborted frame ends
    assert H.r31(core) == 0
    server._restore("pru0", snap)
    assert sim.mii_rt.rx[0].killed                   # still inside the aborted frame
    H.run(core, 2000)
    assert H.r31(core) == 0                          # no second EOF, no runt error


def test_step_back_restores_the_frame_counters(sim_config, monkeypatch):
    from ui import server
    sim, core = H.make(sim_config)
    monkeypatch.setattr(server, "sim", sim)
    path = sim.mii_rt.rx[0]
    sim.mii_rt.port(0).inject_frame(H.payload(60))
    snap = server._snapshot("pru0")                  # before SOF
    H.run(core, 200)
    path.l2_done()
    assert (path.frames_seen, path.l2_done_count) == (1, 1)
    server._restore("pru0", snap)
    assert (path.frames_seen, path.l2_done_count) == (0, 0)
    H.run(core, 200)
    assert path.frames_seen == 1                     # counted once, not twice


# --------------------------------------------------------------------------
# Port idle
# --------------------------------------------------------------------------

@pytest.mark.parametrize("target", H.TARGETS)
def test_port_goes_idle_when_only_one_pru_runs(sim_config, target):
    sim, core = H.make(sim_config, target)
    port = sim.mii_rt.port(0)
    assert port.idle
    port.inject_frame(H.payload(60))
    assert not port.idle
    H.run(core, 200)                                 # part way through the frame
    assert not port.idle
    H.run(core, 5000)
    assert port.idle


def test_idle_port_still_holds_the_frame_for_a_lagging_receiver(sim_config):
    sim, pru0 = H.make(sim_config)
    pru1 = add_pru1(sim)
    port = sim.mii_rt.port(0)
    port.inject_frame(H.payload(60))
    H.run(pru0, 5000)
    assert port.idle
    assert port.has_pending(sim.mii_rt.rx[1])
    data, _ = H.collect_r31(pru1, limit=20_000)
    assert data[:60] == H.payload(60)
    assert not port.has_pending(sim.mii_rt.rx[1])


# --------------------------------------------------------------------------
# RX_MUX_SEL changes while a frame is in progress
# --------------------------------------------------------------------------

def drain(core, cycles):
    """Pop R31 bytes for *cycles* core cycles; return what arrived."""
    out = bytearray()
    end = core.counters.cycles + cycles
    while core.counters.cycles < end:
        core.step()
        if H.r31(core) & H.BYTE_RDY:
            out.append(H.r31(core) & 0xFF)
            H.cmd(core, H.POP8)
            H.run(core, 2)
    return bytes(out)


def select_port(sim, port):
    mux = H.MUX_SEL if port else 0
    H.write_word(sim, H.MII_RT_CFG, H.RX_ENABLE | H.CUT_PRE | mux)


@pytest.mark.parametrize("target", H.TARGETS)
def test_mux_switch_does_not_splice_the_other_ports_frame(sim_config, target):
    sim, core = H.make(sim_config, target)
    sim.mii_rt.port(0).inject_frame(b"\x02" * 60)
    sim.mii_rt.port(1).inject_frame(b"\x03" * 60)   # overlaps port 0
    before = drain(core, 400)                       # both SOFs have passed
    assert before and set(before) == {0x02}
    select_port(sim, 1)
    after = drain(core, 3000)                       # both frames end
    assert 0x03 not in after
    assert not H.r31(core) & H.RX_EOF
    assert 42 not in sim.intc.raised                # PRU0_RX_EOF
    sim.mii_rt.port(1).inject_frame(H.payload(60))  # the next one is whole
    data, flags = H.collect_r31(core, limit=20_000)
    assert data[:60] == H.payload(60) and len(data) == 64
    assert not flags & (H.ERROR_CRC | H.RX_ERROR)


def test_mux_switch_back_does_not_join_two_frames_of_one_port(sim_config):
    sim, core = H.make(sim_config)
    port = sim.mii_rt.port(0)
    port.inject_frame(b"\x02" * 60)
    second = port.inject_frame(b"\x03" * 60)
    drain(core, 400)
    select_port(sim, 1)                              # first frame ends unseen
    H.run_until(core, lambda: core.counters.cycles * 5 > second.start_ns + 800)
    select_port(sim, 0)                              # middle of the second one
    assert 0x03 not in drain(core, 3000)
    assert not H.r31(core) & H.RX_EOF
    assert 42 not in sim.intc.raised                 # PRU0_RX_EOF



def test_mux_switch_back_before_eof_ends_the_frame_with_a_crc_error(sim_config):
    sim, core = H.make(sim_config)
    sim.mii_rt.port(0).inject_frame(b"\x02" * 60)
    data = drain(core, 400)
    select_port(sim, 1)
    H.run(core, 200)                                 # a few bytes are missed
    select_port(sim, 0)
    data += drain(core, 3000)
    assert len(data) < 64
    assert H.r31(core) & H.RX_EOF and H.r31(core) & H.ERROR_CRC


# --------------------------------------------------------------------------
# Injection time when a core without a receiver is ahead
# --------------------------------------------------------------------------

@pytest.mark.parametrize("pru,port", [(0, 0), (1, 1)])
def test_pru_reset_keeps_a_frame_injected_while_an_rtu_is_ahead(sim_config, pru, port):
    mux = H.MUX_SEL if port else 0
    sim, core = H.make(sim_config, "am243x", pru=pru,
                       rxcfg=H.RX_ENABLE | H.CUT_PRE | mux)
    rtu = sim.cores[f"rtu{pru}"]
    assert rtu.load_asm(H.SPIN) == []
    H.run(rtu, 50_000)                               # only the RTU moves
    frame = sim.mii_rt.port(port).inject_frame(H.payload(60))
    assert frame.start_ns == sim.iep.now_ns
    sim.reset(f"pru{pru}")
    data, _ = H.collect_r31(core, limit=20_000)
    assert data[:60] == H.payload(60)
