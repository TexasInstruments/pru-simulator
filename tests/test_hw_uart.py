"""Hardware UART0 (PRU-local 0x28000, c7) unit, firmware, reset and step-back tests.

Register offsets, reset values, field encodings, oversampling formulas and
interrupt priorities follow AM64x/AM243x TRM SPRUIM2J section 6.4.8 and
sections 14.3.6.1.9-24, and AM261x TRM SPRUJB6B section 7.3.8.
"""

import copy
from fractions import Fraction
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.device_capabilities import get_device_capabilities  # noqa: E402
from perif.uart import IcssUart0                            # noqa: E402
from simulator import Simulator                              # noqa: E402
import ui.server as ui_server                                # noqa: E402

UART_BASE = 0x00028000
RBR = 0x00
THR = 0x00
IER = 0x04
IIR = 0x08
FCR = 0x08
LCR = 0x0C
MCR = 0x10
LSR = 0x14
MSR = 0x18
SCR = 0x1C
DLL = 0x20
DLH = 0x24
REVID1 = 0x28
REVID2 = 0x2C
PWREMU_MGMT = 0x30
MDR = 0x34

# LSR bits (SPRUIM2J Table 14-10871)
LSR_DR = 1 << 0
LSR_OE = 1 << 1
LSR_PE = 1 << 2
LSR_FE = 1 << 3
LSR_BI = 1 << 4
LSR_THRE = 1 << 5
LSR_TEMT = 1 << 6
LSR_RXFIFOE = 1 << 7

# LCR bits (SPRUIM2J Table 14-10865)
LCR_WLS_5 = 0x00
LCR_WLS_6 = 0x01
LCR_WLS_7 = 0x02
LCR_WLS_8 = 0x03
LCR_STB = 1 << 2
LCR_PEN = 1 << 3
LCR_EPS = 1 << 4
LCR_SP = 1 << 5
LCR_BC = 1 << 6
LCR_DLAB = 1 << 7

# PWREMU_MGMT bits (SPRUIM2J Table 14-10889)
PWR_FREE = 1 << 0
PWR_URRST = 1 << 13
PWR_UTRST = 1 << 14
PWR_ENABLE_ALL = PWR_UTRST | PWR_URRST | PWR_FREE  # 0x6001


def _make_uart(clock_mhz: float = 192.0) -> tuple[IcssUart0, list[Fraction]]:
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=clock_mhz, time_provider=lambda: now[0])
    return uart, now


def _init_uart(uart: IcssUart0, divisor: int = 1, lcr: int = LCR_WLS_8,
               fcr: int = 0, mdr: int = 0) -> None:
    uart.write32(DLL, divisor & 0xFF)
    uart.write32(DLH, (divisor >> 8) & 0xFF)
    uart.write32(MDR, mdr)
    uart.write32(LCR, lcr)
    uart.write32(FCR, fcr)
    uart.write32(PWREMU_MGMT, PWR_ENABLE_ALL)


# ---------------------------------------------------------------------------
# Unit tests: reset values, shared offsets, FIFOs, format, LSR, IIR, timing
# ---------------------------------------------------------------------------

def test_reset_register_values_match_trm():
    uart, _ = _make_uart()
    assert uart.read32(RBR) == 0x00
    assert uart.read32(IER) == 0x00
    assert uart.read32(IIR) == 0x01          # IPEND=1, FIFOEN=0
    assert uart.read32(LCR) == 0x00
    assert uart.read32(MCR) == 0x00
    assert uart.read32(LSR) == 0x60          # THRE=1, TEMT=1
    assert uart.read32(MSR) == 0x00
    assert uart.read32(SCR) == 0x00
    assert uart.read32(DLL) == 0x00
    assert uart.read32(DLH) == 0x00
    assert uart.read32(REVID1) == 0x44141102
    assert uart.read32(REVID2) == 0x00000000
    assert uart.read32(PWREMU_MGMT) == 0x0002  # reserved bit 1 resets to 1
    assert uart.read32(MDR) == 0x00


def test_shared_offsets_follow_lcr_dlab_and_dedicated_latches():
    uart, _ = _make_uart()
    # DLAB = 0: 0x04 is IER, dedicated 0x20/0x24 still reach DLL/DLH
    uart.write32(IER, 0x05)
    uart.write32(DLL, 0x68)
    uart.write32(DLH, 0x01)
    assert uart.read32(IER) == 0x05
    assert uart.read32(DLL) == 0x68
    assert uart.read32(DLH) == 0x01

    # DLAB = 1: 0x00 -> DLL, 0x04 -> DLH
    uart.write32(LCR, LCR_DLAB | LCR_WLS_8)
    assert uart.read32(0x00) == 0x68
    assert uart.read32(0x04) == 0x01
    uart.write32(0x00, 0x34)
    uart.write32(0x04, 0x12)
    assert uart.read32(DLL) == 0x34
    assert uart.read32(DLH) == 0x12

    # Back to DLAB = 0: IER was untouched
    uart.write32(LCR, LCR_WLS_8)
    assert uart.read32(IER) == 0x05


def test_scr_and_readonly_registers():
    uart, _ = _make_uart()
    uart.write32(SCR, 0x123456AB)
    assert uart.read32(SCR) == 0xAB
    uart.write32(REVID1, 0xFFFFFFFF)
    uart.write32(REVID2, 0xFFFFFFFF)
    uart.write32(LSR, 0xFFFFFFFF)
    uart.write32(MSR, 0xFFFFFFFF)
    assert uart.read32(REVID1) == 0x44141102
    assert uart.read32(REVID2) == 0x00
    assert uart.read32(LSR) == 0x60
    assert uart.read32(MSR) == 0x00


def test_baud_rate_16x_and_13x_elapsed_time_and_divisor_zero():
    uart, now = _make_uart(192.0)
    # 192 MHz, divisor=1, 8N1 (10 bits):
    # 16x -> 10 * 16 * 1 / 192e6 s = 160 / 192e6 s = 2500 / 3 ns (833.333... ns)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, mdr=0)
    uart.write32(THR, 0x5A)
    assert (uart.read32(LSR) & (LSR_THRE | LSR_TEMT)) == LSR_THRE  # moved to TSR
    now[0] = Fraction(2499, 3)
    assert (uart.read32(LSR) & LSR_TEMT) == 0
    assert uart.read_tx() == []
    now[0] = Fraction(2500, 3)
    assert (uart.read32(LSR) & LSR_TEMT) == LSR_TEMT
    tx = uart.read_tx(clear=True)
    assert len(tx) == 1
    assert tx[0]["byte"] == 0x5A
    assert tx[0]["timestamp_ns"] == Fraction(2500, 3)

    # 13x -> 10 * 13 * 1 / 192e6 s = 130 / 192e6 s = 4062.5 / 6 ns = 2031.25 / 3 = 16250 / 24 ns
    expected_13x = Fraction(10 * 13 * 1_000_000_000, 192_000_000)
    uart.write32(MDR, 1)
    start_t = now[0]
    uart.write32(THR, 0xA5)
    now[0] = start_t + expected_13x - Fraction(1, 10)
    assert uart.read_tx() == []
    now[0] = start_t + expected_13x
    tx = uart.read_tx(clear=True)
    assert len(tx) == 1
    assert tx[0]["byte"] == 0xA5
    assert tx[0]["timestamp_ns"] == start_t + expected_13x

    # Divisor == 0: BCLK does not operate (TRM 6.4.8.3.9.1)
    uart.write32(DLL, 0)
    uart.write32(DLH, 0)
    uart.write32(THR, 0x77)
    now[0] += Fraction(1_000_000)
    assert uart.read_tx() == []
    assert (uart.read32(LSR) & (LSR_THRE | LSR_TEMT)) == 0


def test_stop_bits_and_word_length_masking():
    uart, now = _make_uart(192.0)
    # 5-bit, 1.5 stop bits (STB=1, WLS=0), parity disabled -> 1 + 5 + 1.5 = 7.5 bits
    # At 16x, divisor=1 -> 7.5 * 16 = 120 input clocks = 625 ns
    _init_uart(uart, divisor=1, lcr=LCR_WLS_5 | LCR_STB, mdr=0)
    uart.write32(THR, 0xFF)  # masked to 5 bits -> 0x1F
    now[0] = Fraction(624)
    assert uart.read_tx() == []
    now[0] = Fraction(625)
    tx = uart.read_tx(clear=True)
    assert tx[0]["byte"] == 0x1F
    assert tx[0]["timestamp_ns"] == Fraction(625)

    # 6-bit, 2 stop bits (STB=1, WLS=1), odd parity (PEN=1) -> 1 + 6 + 1 + 2 = 10 bits -> 2500/3 ns
    uart.write32(LCR, LCR_WLS_6 | LCR_STB | LCR_PEN)
    t0 = now[0]
    uart.write32(THR, 0xFF)  # masked to 6 bits -> 0x3F
    now[0] = t0 + Fraction(9 * 16 * 1_000_000_000, 192_000_000)  # 9 bits: not done yet
    assert uart.read_tx() == []
    now[0] = t0 + Fraction(2500, 3)
    tx = uart.read_tx(clear=True)
    assert tx[0]["byte"] == 0x3F


def test_tx_frame_duration_with_parity_and_stop_bits():
    uart, now = _make_uart(192.0)
    # 8E1 (WLS=8, PEN=1, STB=0): 1 + 8 + 1 + 1 = 11 bits -> 11*16/192e6 s = 2750/3 ns
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8 | LCR_PEN | LCR_EPS, mdr=0)
    t0 = now[0]
    uart.write32(THR, 0x4B)
    now[0] = t0 + Fraction(10 * 16 * 1_000_000_000, 192_000_000)  # 10 bits (no parity)
    assert uart.read_tx() == []
    assert (uart.read32(LSR) & LSR_TEMT) == 0
    now[0] = t0 + Fraction(11 * 16 * 1_000_000_000, 192_000_000)
    tx = uart.read_tx(clear=True)
    assert len(tx) == 1
    assert tx[0]["byte"] == 0x4B
    assert tx[0]["timestamp_ns"] == t0 + Fraction(2750, 3)

    # 8E2 (WLS=8, PEN=1, STB=1): 1 + 8 + 1 + 2 = 12 bits -> 12*16/192e6 s = 1000 ns
    uart.write32(LCR, LCR_WLS_8 | LCR_PEN | LCR_EPS | LCR_STB)
    t1 = now[0]
    uart.write32(THR, 0x4C)
    now[0] = t1 + Fraction(11 * 16 * 1_000_000_000, 192_000_000)
    assert uart.read_tx() == []
    now[0] = t1 + Fraction(1000)
    tx = uart.read_tx(clear=True)
    assert len(tx) == 1
    assert tx[0]["byte"] == 0x4C
    assert tx[0]["timestamp_ns"] == t1 + Fraction(1000)


def test_non_fifo_overrun_overwrites_rbr_and_clears_oe_on_lsr_read():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0)
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)

    uart.inject_rx(0x11)
    uart.inject_rx(0x22)
    now[0] = frame_ns
    assert (uart.read32(LSR) & (LSR_DR | LSR_OE)) == LSR_DR  # only 0x11 arrived

    now[0] = 2 * frame_ns
    # RBR was unread, so 0x22 overwrites 0x11 and sets OE
    assert uart.read32(RBR) == 0x22
    # Reading RBR clears DR, NOT OE (TRM Table 14-10871)
    lsr1 = uart.read32(LSR)
    assert (lsr1 & LSR_DR) == 0
    assert (lsr1 & LSR_OE) == LSR_OE
    # Second LSR read sees OE cleared
    assert (uart.read32(LSR) & LSR_OE) == 0


def test_fifo_mode_16_bytes_and_overrun_preserves_fifo():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x01)
    assert (uart.read32(IIR) & 0xC0) == 0xC0
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)

    # Inject 17 bytes; 17th overflows when FIFO has 16 bytes
    for i in range(17):
        uart.inject_rx(0x30 + i)
    now[0] = 16 * frame_ns
    assert (uart.read32(LSR) & (LSR_DR | LSR_OE)) == LSR_DR
    now[0] = 17 * frame_ns
    lsr = uart.read32(LSR)
    assert (lsr & LSR_OE) == LSR_OE
    assert (uart.read32(LSR) & LSR_OE) == 0

    # All 16 bytes preserved in FIFO; 17th was not transferred (TRM Table 14-10871)
    received = [uart.read32(RBR) for _ in range(16)]
    assert received == [0x30 + i for i in range(16)]
    assert (uart.read32(LSR) & LSR_DR) == 0


def test_fifo_error_flags_per_entry_and_rxfifoe():
    uart, now = _make_uart(192.0)
    # 8E1 (11 bits)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8 | LCR_PEN | LCR_EPS, fcr=0x01)
    frame_ns = Fraction(11 * 16 * 1_000_000_000, 192_000_000)

    uart.inject_rx(0x41)                       # clean
    uart.inject_rx(0x42, parity_error=True)    # PE
    uart.inject_rx(0x43, framing_error=True)   # FE
    uart.inject_rx(0x00, break_error=True)     # BI
    now[0] = 4 * frame_ns

    # Top of FIFO is clean 0x41 -> PE/FE/BI are 0, but RXFIFOE is 1
    lsr = uart.read32(LSR)
    assert (lsr & (LSR_DR | LSR_PE | LSR_FE | LSR_BI | LSR_RXFIFOE)) == (LSR_DR | LSR_RXFIFOE)

    assert uart.read32(RBR) == 0x41
    lsr = uart.read32(LSR)
    assert (lsr & (LSR_PE | LSR_FE | LSR_BI | LSR_RXFIFOE)) == (LSR_PE | LSR_RXFIFOE)

    assert uart.read32(RBR) == 0x42
    lsr = uart.read32(LSR)
    assert (lsr & (LSR_PE | LSR_FE | LSR_BI | LSR_RXFIFOE)) == (LSR_FE | LSR_RXFIFOE)

    assert uart.read32(RBR) == 0x43
    lsr = uart.read32(LSR)
    assert (lsr & (LSR_PE | LSR_FE | LSR_BI | LSR_RXFIFOE)) == (LSR_BI | LSR_RXFIFOE)

    assert uart.read32(RBR) == 0x00
    lsr = uart.read32(LSR)
    assert (lsr & (LSR_DR | LSR_PE | LSR_FE | LSR_BI | LSR_RXFIFOE)) == 0


def test_parity_error_ignored_when_pen_disabled():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0)  # PEN=0
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)
    uart.inject_rx(0x41, parity_error=True)
    now[0] = frame_ns
    assert (uart.read32(LSR) & (LSR_DR | LSR_PE | LSR_RXFIFOE)) == LSR_DR


def test_stick_parity_settings_accepted_and_checked():
    uart, now = _make_uart(192.0)
    # Stick parity 1 (SP=1, EPS=0, PEN=1) and stick parity 0 (SP=1, EPS=1, PEN=1)
    for lcr in (LCR_WLS_8 | LCR_PEN | LCR_SP, LCR_WLS_8 | LCR_PEN | LCR_EPS | LCR_SP):
        _init_uart(uart, divisor=1, lcr=lcr, fcr=0)
        t0 = now[0]
        frame_ns = Fraction(11 * 16 * 1_000_000_000, 192_000_000)
        uart.inject_rx(0x55, parity_error=True)
        now[0] = t0 + frame_ns
        assert (uart.read32(LSR) & LSR_PE) == LSR_PE
        assert uart.read32(RBR) == 0x55


def test_fcr_trigger_levels_iir_priority_rto_and_hook():
    uart, now = _make_uart(192.0)
    events: list[tuple[bool, int]] = []
    uart.on_interrupt = lambda pending, intid: events.append((pending, intid))

    # Enable FIFO with 4-byte trigger (RXFITL=1 -> 0x41) and ERBI | ETBEI | ELSI (0x07)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x41)
    uart.write32(IER, 0x07)
    assert uart.irq_pending is True
    # THR empty -> INTID=1 (0x02), FIFOs enabled (0xC0)
    assert uart.read32(IIR) == 0xC2
    # Reading IIR cleared THREINT while LSR.THRE remains 1
    assert uart.read32(IIR) == 0xC1
    assert (uart.read32(LSR) & LSR_THRE) == LSR_THRE
    assert uart.irq_pending is False

    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)
    # 2 bytes < trigger 4 -> no RDAINT yet
    uart.inject_rx(b"AB")
    now[0] += 2 * frame_ns
    assert uart.read32(IIR) == 0xC1

    # 4 character times for 8-bit word = 44 bit times (TRM Table 6-122) -> RTOINT (INTID=6 -> 0xCC)
    rto_ns = Fraction(44 * 16 * 1_000_000_000, 192_000_000)
    now[0] += rto_ns - Fraction(1, 10)
    assert uart.read32(IIR) == 0xC1
    now[0] += Fraction(1, 10)
    assert uart.read32(IIR) == 0xCC
    assert uart.irq_pending is True

    # Reading one character clears RTOINT
    assert uart.read32(RBR) == ord("A")
    assert uart.read32(IIR) == 0xC1

    # Now inject 3 more bytes (total 4 == trigger) -> RDAINT (INTID=2 -> 0xC4)
    uart.inject_rx(b"CDE")
    now[0] += 3 * frame_ns
    assert uart.read32(IIR) == 0xC4

    # Inject a 5th byte with framing error; drain until it reaches head -> RLSINT (INTID=3 -> 0xC6)
    uart.inject_rx(0xFF, framing_error=True)
    now[0] += frame_ns
    assert uart.read32(IIR) == 0xC4  # head is 'B' (clean), trigger 4 still met -> RDAINT
    for _ in range(4):
        uart.read32(RBR)
    # Now erroneous 0xFF is at head -> RLSINT (priority 1)
    assert uart.read32(IIR) == 0xC6
    assert uart.read32(RBR) == 0xFF
    assert uart.read32(IIR) == 0xC1
    assert any(p and iid == 3 for p, iid in events)
    assert events[-1] == (False, 0)


def test_iir_priority_rls_over_rda_and_trigger_14_and_rto_restart_on_rbr():
    uart, now = _make_uart(192.0)
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)
    rto_ns = Fraction(44 * 16 * 1_000_000_000, 192_000_000)

    # 1. RLS (INTID=3) takes priority over RDA (INTID=2) when both are active
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x41)  # trigger 4
    uart.write32(IER, 0x05)  # ERBI | ELSI
    uart.inject_rx(0xEE, framing_error=True)
    uart.inject_rx(b"ABCD")  # total 5 >= trigger 4, head has FE
    now[0] += 5 * frame_ns
    assert uart.read32(IIR) == 0xC6  # RLSINT first
    assert uart.read32(RBR) == 0xEE  # pop error entry; 4 clean bytes remain (>= trigger 4)
    assert uart.read32(IIR) == 0xC4  # now RDAINT

    # 2. Trigger level 14 (RXFITL=3 -> 0xC1): 13 bytes < 14, 14th byte triggers RDAINT
    uart.write32(FCR, 0xC1 | 0x02)  # RXFITL=3 (14), RXCLR
    uart.inject_rx(bytes(range(13)))
    now[0] += 13 * frame_ns
    assert uart.read32(IIR) == 0xC1  # 13 bytes do not trigger RDA
    uart.inject_rx(0x99)
    now[0] += frame_ns
    assert uart.read32(IIR) == 0xC4  # 14th byte triggers RDAINT

    # 3. RTO timer restarts when RBR is read and FIFO remains non-empty
    uart.write32(FCR, 0x41 | 0x02)  # trigger 4, RXCLR
    uart.inject_rx(b"XY")
    now[0] += 4 * frame_ns  # read two character times after the last arrival
    assert uart.read32(RBR) == ord("X")  # 'Y' remains; RTO timer restarts here
    t_read = now[0]
    now[0] = t_read + rto_ns - Fraction(1, 10)
    assert uart.read32(IIR) == 0xC1
    now[0] = t_read + rto_ns
    assert uart.read32(IIR) == 0xCC  # RTOINT fires 4 char times after RBR read
    assert uart.read32(RBR) == ord("Y")
    assert uart.read32(IIR) == 0xC1


def test_mcr_loopback_data_and_modem_status():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x01)
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)

    # Enable loopback + DTR(bit0) + RTS(bit1) + OUT1(bit2) + OUT2(bit3)
    uart.write32(MCR, 0x1F)
    msr = uart.read32(MSR)
    assert (msr & 0xF0) == 0xF0  # CTS, DSR, RI, CD reflect MCR[3:0]
    assert (msr & 0x0F) == 0x0B  # DCD, DDSR, DCTS set; TERI only on MSR.RI 1->0
    assert (uart.read32(MSR) & 0x0F) == 0x00  # cleared on read

    # TERI (MSR[2]) sets when RI input goes low->high (MSR.RI / MCR.OUT1 falls 1->0)
    uart.write32(MCR, 0x1B)  # OUT1 = 0 (MSR.RI: 1 -> 0)
    msr_fall = uart.read32(MSR)
    assert (msr_fall & 0x04) == 0x04
    assert (uart.read32(MSR) & 0x04) == 0x00
    uart.write32(MCR, 0x1F)  # OUT1 = 1 (MSR.RI: 0 -> 1) does not set TERI
    assert (uart.read32(MSR) & 0x04) == 0x00

    # External RX is disconnected in loopback mode (TRM Table 14-10868)
    uart.inject_rx(0x99)
    now[0] += frame_ns
    assert (uart.read32(LSR) & LSR_DR) == 0

    # TX bytes loop back into RBR after frame_ns, and are not emitted externally
    t0 = now[0]
    uart.write32(THR, 0x55)
    now[0] = t0 + frame_ns - Fraction(1, 10)
    assert (uart.read32(LSR) & LSR_DR) == 0
    now[0] = t0 + frame_ns
    assert (uart.read32(LSR) & LSR_DR) == LSR_DR
    assert uart.read32(RBR) == 0x55
    assert uart.read_tx() == []


def test_pwremu_mgmt_reset_bits_preserve_config_and_reset_state_machines():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=10, lcr=LCR_WLS_7 | LCR_PEN, fcr=0x01, mdr=1)
    uart.write32(SCR, 0x5E)

    # Put 3 bytes in TX (1 in flight + 2 in TX FIFO) and 1 in RX, then clear UTRST & URRST
    uart.write32(THR, 0x33)
    uart.write32(THR, 0x34)
    uart.write32(THR, 0x35)
    assert (uart.read32(LSR) & (LSR_THRE | LSR_TEMT)) == 0
    uart.inject_rx(0x44)
    now[0] += Fraction(100)  # mid-TX/RX
    uart.write32(PWREMU_MGMT, PWR_FREE)  # UTRST=0, URRST=0

    # Config registers survive (TRM 6.4.8.3.2.1)
    assert uart.read32(DLL) == 10
    assert uart.read32(LCR) == (LCR_WLS_7 | LCR_PEN)
    assert uart.read32(MDR) == 1
    assert uart.read32(SCR) == 0x5E
    assert (uart.read32(IIR) & 0xC0) == 0xC0
    # TX/RX state machines & TX FIFO reset
    assert (uart.read32(LSR) & (LSR_THRE | LSR_TEMT | LSR_DR)) == (LSR_THRE | LSR_TEMT)
    uart.write32(PWREMU_MGMT, PWR_ENABLE_ALL)  # re-enable TX/RX; queued bytes stay cleared
    now[0] += Fraction(1_000_000)
    assert uart.read_tx() == []
    assert (uart.read32(LSR) & LSR_DR) == 0


def test_uart_timing_depends_on_simulated_time_not_instruction_count(sim_config):
    """At different PRU core clocks, byte completion follows real simulated ns."""
    # Firmware configures 12 Mbaud (divisor=1, 16x, 192 MHz -> 833.333 ns/byte),
    # sends 'A', and polls LSR.TEMT while counting loop iterations in R10.
    src = """
        ldi32 r1, 0x00028000
        ldi r0, 1
        sbbo &r0, r1, 0x20, 4
        ldi r0, 0x03
        sbbo &r0, r1, 0x0C, 4
        ldi32 r0, 0x6001
        sbbo &r0, r1, 0x30, 4
        ldi r0, 0x41
        sbbo &r0, r1, 0x00, 4
        ldi r10, 0
    poll:
        add r10, r10, 1
        lbbo &r2, r1, 0x14, 4
        qbbc poll, r2, 6
        halt
    """
    counts = {}
    times_ns = {}
    for mhz in (200, 250):
        sim = Simulator(sim_config(pru_clock_mhz=mhz))
        assert sim.load("pru0", src) == []
        sim.cores["pru0"].run(max_steps=5000)
        assert sim.cores["pru0"].halted
        counts[mhz] = sim.registers("pru0")[10]
        tx = sim.hw_uart_read_tx()
        assert len(tx) == 1
        assert tx[0]["byte"] == 0x41
        times_ns[mhz] = tx[0]["timestamp_ns"]

    # 250 MHz core executes more polling iterations in the same ~833.33 ns byte time
    assert counts[250] > counts[200]
    # Actual completion time matches frame duration (2500/3 ns) + write start offset
    assert times_ns[250] - times_ns[200] < Fraction(50)  # both ~833 ns + setup cycles


# ---------------------------------------------------------------------------
# Acceptance & Firmware Integration Tests (PRU assembly via constant c7)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("target", ["AM243x", "AM64x", "AM261x", "AM263x", "AM62x"])
def test_device_capabilities_and_mapping_across_targets(sim_config, target):
    caps = get_device_capabilities(target)
    assert caps.uart is True
    sim = Simulator(sim_config(target=target))
    assert hasattr(sim, "uart")
    assert sim.cores["pru0"].constant_table.resolve(7) == UART_BASE
    assert int.from_bytes(sim.memory_read(UART_BASE + REVID1, 4), "little") == 0x44141102


def test_firmware_acceptance_baud_tx_rx_overrun_and_parity_error(nominal_config):
    """Acceptance test:
    PRU0 firmware configures baud rate (DLL/DLH via DLAB=1) & 8E1 FIFO mode,
    transmits 'OK!' using c7, polls LSR to receive 'Hi' into DRAM0[0..1],
    and detects an overrun error (LSR.OE) and parity error (LSR.PE) into DRAM0[4..7].
    """
    sim = Simulator(nominal_config)
    # 1. Init 8E1, FIFOEN=1, divisor=1 via DLAB=1, PWREMU_MGMT=0x6001
    # 2. Send 'O', 'K', '!' polling LSR.THRE (bit 5), then wait for LSR.TEMT (bit 6)
    # 3. Signal Python via R10=1 (by looping until Python injects RX bytes, or
    #    running phase 1 up to a known state, injecting, and continuing!)
    src = """
        ; Phase 1: configure 8E1 (LCR=0x1B) + DLAB=1 (0x9B), divisor=1, FIFOEN=1
        ldi r0, 0x9B
        sbco &r0, c7, 0x0C, 4
        ldi r0, 1
        sbco &r0, c7, 0x00, 4       ; DLL = 1 (DLAB=1)
        ldi r0, 0
        sbco &r0, c7, 0x04, 4       ; DLH = 0 (DLAB=1)
        ldi r0, 0x1B
        sbco &r0, c7, 0x0C, 4       ; LCR = 0x1B (8E1, DLAB=0)
        ldi r0, 0x01
        sbco &r0, c7, 0x08, 4       ; FCR = 0x01 (FIFOEN=1)
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4       ; PWREMU_MGMT = UTRST | URRST | FREE

        ; Send "OK!" polling LSR.THRE (bit 5)
        ldi r11, 0x4F               ; 'O'
        jal r12, tx_byte
        ldi r11, 0x4B               ; 'K'
        jal r12, tx_byte
        ldi r11, 0x21               ; '!'
        jal r12, tx_byte
    wait_temt:
        lbco &r2, c7, 0x14, 4
        qbbc wait_temt, r2, 6       ; wait LSR.TEMT

        ; Notify test harness via R10 = 1 and wait for 2 RX bytes ('H', 'i')
        ldi r10, 1
        ldi r14, 0                  ; DRAM0 write offset
    rx_two:
        lbco &r2, c7, 0x14, 4
        qbbc rx_two, r2, 0          ; poll LSR.DR
        lbco &r3, c7, 0x00, 4       ; read RBR
        sbco &r3.b0, c24, r14, 1
        add r14, r14, 1
        qbgt rx_two, r14, 2         ; loop while r14 < 2 (PRU qbgt: OP2 > OP1)

        ; Phase 2: signal R10 = 2, wait for overrun (17th byte) -> capture LSR.OE
        ldi r10, 2
    wait_oe:
        lbco &r2, c7, 0x14, 4
        qbbc wait_oe, r2, 1         ; poll LSR.OE (bit 1)
        ldi r15, 1
        sbco &r15.b0, c24, 4, 1     ; DRAM0[4] = 1 (OE seen)

        ; Drain the 16 overrun-test bytes so FIFO is empty again
        ldi r14, 0
    drain16:
        lbco &r3, c7, 0x00, 4
        add r14, r14, 1
        qbgt drain16, r14, 16       ; loop while r14 < 16

        ; Phase 3: signal R10 = 3, wait for parity-error byte -> capture LSR.PE
        ldi r10, 3
    wait_pe:
        lbco &r2, c7, 0x14, 4
        qbbc wait_pe, r2, 0         ; poll LSR.DR
        sbco &r2.b0, c24, 5, 1      ; DRAM0[5] = LSR (expect PE bit 2 & RXFIFOE bit 7)
        lbco &r3, c7, 0x00, 4       ; read erroneous byte
        sbco &r3.b0, c24, 6, 1      ; DRAM0[6] = byte
        lbco &r4, c7, 0x14, 4       ; LSR after RBR read -> PE & RXFIFOE cleared
        sbco &r4.b0, c24, 7, 1      ; DRAM0[7] = LSR after read
        halt

    tx_byte:
        lbco &r2, c7, 0x14, 4
        qbbc tx_byte, r2, 5         ; wait LSR.THRE
        sbco &r11, c7, 0x00, 4
        jmp r12
    """
    assert sim.load("pru0", src) == []

    # Run until R10 == 1 (TX done, ready for RX)
    for _ in range(5000):
        sim.step("pru0")
        if sim.registers("pru0")[10] == 1:
            break
    assert sim.registers("pru0")[10] == 1
    assert bytes(e["byte"] for e in sim.hw_uart_read_tx()) == b"OK!"

    # Inject "Hi"
    sim.hw_uart_inject_rx(b"Hi")
    for _ in range(5000):
        sim.step("pru0")
        if sim.registers("pru0")[10] == 2:
            break
    assert sim.registers("pru0")[10] == 2
    assert sim.memory_read(0x0000, 2) == b"Hi"

    # Inject 17 bytes to cause FIFO overrun
    sim.hw_uart_inject_rx(bytes(range(17)))
    for _ in range(20000):
        sim.step("pru0")
        if sim.registers("pru0")[10] == 3:
            break
    assert sim.registers("pru0")[10] == 3
    assert sim.memory_read(0x0004, 1) == b"\x01"

    # Inject byte with parity error
    sim.hw_uart_inject_rx(0x5A, parity_error=True)
    sim.cores["pru0"].run(max_steps=5000)
    assert sim.cores["pru0"].halted
    assert sim.cores["pru0"].fault is None

    lsr_pe = sim.memory_read(0x0005, 1)[0]
    rx_byte = sim.memory_read(0x0006, 1)[0]
    lsr_after = sim.memory_read(0x0007, 1)[0]
    assert (lsr_pe & (LSR_DR | LSR_PE | LSR_RXFIFOE)) == (LSR_DR | LSR_PE | LSR_RXFIFOE)
    assert rx_byte == 0x5A
    assert (lsr_after & (LSR_DR | LSR_PE | LSR_RXFIFOE)) == 0


def test_firmware_loopback_and_13x_iep_measured_duration(nominal_config):
    """PRU0 configures 13x oversampling + MCR.LOOP=1, sends a byte, measures
    IEP elapsed time until LSR.DR=1, and reads the byte back from RBR."""
    sim = Simulator(nominal_config)
    # Configure IEP (c26) at 200 MHz (DEFAULT_INC=5 -> 1 tick = 5 ns -> count is in ns)
    # Configure UART0 at 13x (MDR=1), divisor=2, 8N1 (10 bits)
    # Expected frame duration = 10 * 13 * 2 / 192e6 s = 260 / 192e6 s = 1354.166... ns
    src = """
        ldi r0, 0x11                ; IEP CNT_ENABLE=1, DEFAULT_INC=1 (5 ns/tick at 200 MHz)
        sbco &r0, c26, 0x00, 4
        ldi r0, 2
        sbco &r0, c7, 0x20, 4       ; DLL = 2
        ldi r0, 1
        sbco &r0, c7, 0x34, 4       ; MDR = 1 (13x)
        ldi r0, 0x03
        sbco &r0, c7, 0x0C, 4       ; LCR = 8N1
        ldi r0, 0x10
        sbco &r0, c7, 0x10, 4       ; MCR = LOOP
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4

        ldi r0, 0xA7
        sbco &r0, c7, 0x00, 4       ; THR = 0xA7
        lbco &r5, c26, 0x10, 4      ; start IEP count right after THR write
    wait_dr:
        lbco &r2, c7, 0x14, 4
        qbbc wait_dr, r2, 0         ; poll LSR.DR
        lbco &r6, c26, 0x10, 4      ; end IEP count
        lbco &r7, c7, 0x00, 4       ; read RBR
        halt
    """
    assert sim.load("pru0", src) == []
    sim.cores["pru0"].run(max_steps=5000)
    assert sim.cores["pru0"].halted
    regs = sim.registers("pru0")
    assert regs[7] == 0xA7
    assert sim.hw_uart_read_tx() == []  # loopback does not drive external TXD

    elapsed_ns = (regs[6] - regs[5]) * 5  # 200 MHz IEP with DEFAULT_INC=1 -> 5 ns/tick
    expected_ns = Fraction(10 * 13 * 2 * 1_000_000_000, 192_000_000)  # 1354.166... ns
    # Polling loop latency is within one poll iteration (4 cycles = 20 ns)
    assert float(expected_ns) - 15 <= elapsed_ns <= float(expected_ns) + 35


def test_hard_reset_restores_uart_state(nominal_config):
    sim = Simulator(nominal_config)
    sim.load("pru0", "spin:\n qba spin\n")
    sim.uart.write32(DLL, 5)
    sim.uart.write32(LCR, LCR_WLS_8 | LCR_PEN)
    sim.uart.write32(FCR, 0x01)
    sim.uart.write32(IER, 0x07)
    sim.uart.write32(SCR, 0xDE)
    sim.uart.write32(PWREMU_MGMT, PWR_ENABLE_ALL)
    sim.uart.write32(THR, 0x41)
    sim.hw_uart_inject_rx(0x42, parity_error=True)
    sim.step("pru0", 1200)

    assert len(sim.hw_uart_read_tx()) == 1
    assert (sim.uart.read32(LSR) & LSR_DR) == LSR_DR

    sim.hard_reset()

    assert sim.uart.read32(DLL) == 0
    assert sim.uart.read32(LCR) == 0
    assert sim.uart.read32(IER) == 0
    assert sim.uart.read32(SCR) == 0
    assert sim.uart.read32(IIR) == 0x01
    assert sim.uart.read32(LSR) == 0x60
    assert sim.uart.read32(PWREMU_MGMT) == 0x02
    assert sim.hw_uart_read_tx() == []


def test_ui_step_back_restores_uart_registers_fifos_and_inflight_timers(
        monkeypatch, nominal_config):
    fresh = Simulator(nominal_config)
    monkeypatch.setattr(ui_server, "sim", fresh)
    ui_server._clear_history()

    src = """
        ldi r0, 1
        sbco &r0, c7, 0x20, 4
        ldi r0, 0x03
        sbco &r0, c7, 0x0C, 4
        ldi r0, 0x01
        sbco &r0, c7, 0x08, 4
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4
        ldi r0, 0x55
        sbco &r0, c7, 0x00, 4       ; start TX of 0x55
    wait_rx:
        lbco &r2, c7, 0x14, 4
        qbbc wait_rx, r2, 0
        lbco &r3, c7, 0x00, 4       ; read RBR
        halt
    """
    assert fresh.load("pru0", src) == []
    # Run until just after THR write (pc == 11, TX of 0x55 is in flight)
    fresh.cores["pru0"].run(max_steps=11)
    assert fresh.cores["pru0"].pc == 11
    assert (fresh.uart.read32(LSR) & LSR_TEMT) == 0
    fresh.hw_uart_inject_rx(0x7A)
    snap = ui_server._snapshot("pru0")

    # Step past completion of TX & RX and past RBR read
    fresh.cores["pru0"].run(max_steps=500)
    assert fresh.cores["pru0"].halted
    tx_first = fresh.hw_uart_read_tx()
    assert len(tx_first) == 1
    assert fresh.registers("pru0")[3] == 0x7A
    assert (fresh.uart.read32(LSR) & LSR_DR) == 0

    # Step back to snap: in-flight TX/RX restored, TX history empty, RBR unread
    ui_server._restore("pru0", snap)
    assert fresh.cores["pru0"].pc == 11
    assert (fresh.uart.read32(LSR) & LSR_TEMT) == 0
    assert fresh.hw_uart_read_tx() == []
    assert (fresh.uart.read32(LSR) & LSR_DR) == 0

    # Re-running completes identically with the same TX completion timestamp
    fresh.cores["pru0"].run(max_steps=500)
    assert fresh.cores["pru0"].halted
    tx_second = fresh.hw_uart_read_tx()
    assert len(tx_second) == 1
    assert tx_second[0]["timestamp_ns"] == tx_first[0]["timestamp_ns"]
    assert fresh.registers("pru0")[3] == 0x7A


def test_byte_accesses_and_fcr_clear_rules():
    uart, now = _make_uart(192.0)
    # Write FCR with FIFOEN=0 -> RXFITL/RXCLR/TXCLR are not programmed (Table 14-10898)
    uart.write(FCR, bytes([0xC6]))
    assert uart.fifo_en is False
    assert uart.rx_trigger_code == 0

    # Enable FIFO, write PWREMU_MGMT via byte-1 write at offset 0x31 (UTRST=bit6, URRST=bit5)
    uart.write(DLL, bytes([1]))
    uart.write(LCR, bytes([LCR_WLS_8]))
    uart.write(FCR, bytes([0x01]))
    uart.write(PWREMU_MGMT + 1, bytes([0x60]))  # sets bits 14:13, keeps bit 1 = 1
    assert uart.read32(PWREMU_MGMT) == 0x6002

    # Queue 2 TX bytes: byte 0 enters TSR, byte 1 sits in TX FIFO. TXCLR clears FIFO only.
    uart.write(THR, bytes([0x11]))
    uart.write(THR, bytes([0x22]))
    assert (uart.read(LSR, 1)[0] & (LSR_THRE | LSR_TEMT)) == 0
    uart.write(FCR, bytes([0x01 | 0x04]))  # TXCLR
    assert (uart.read(LSR, 1)[0] & (LSR_THRE | LSR_TEMT)) == LSR_THRE
    now[0] += Fraction(10 * 16 * 1_000_000_000, 192_000_000)
    tx = uart.read_tx(clear=True)
    assert [e["byte"] for e in tx] == [0x11]

    # RXCLR clears unread RX FIFO bytes without clearing a byte still in wire RSR
    uart.inject_rx(b"\xAA\xBB")
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)
    now[0] += frame_ns  # 0xAA landed, 0xBB still arriving
    assert (uart.read(LSR, 1)[0] & LSR_DR) == LSR_DR
    uart.write(FCR, bytes([0x01 | 0x02]))  # RXCLR
    assert (uart.read(LSR, 1)[0] & LSR_DR) == 0
    now[0] += frame_ns  # 0xBB finishes arriving
    assert uart.read(RBR, 1) == b"\xBB"


def test_pru1_can_access_uart0_via_c7(nominal_config):
    sim = Simulator(nominal_config)
    src = """
        ldi r0, 1
        sbco &r0, c7, 0x20, 4
        ldi r0, 0x03
        sbco &r0, c7, 0x0C, 4
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4
        ldi r0, 0x39
        sbco &r0, c7, 0x00, 4
    wait_temt:
        lbco &r2, c7, 0x14, 4
        qbbc wait_temt, r2, 6
        halt
    """
    assert sim.load("pru1", src) == []
    sim.cores["pru1"].run(max_steps=5000)
    assert sim.cores["pru1"].halted
    assert [e["byte"] for e in sim.hw_uart_read_tx()] == [0x39]


def test_deepcopy_simulator_isolates_uart_clock(nominal_config):
    """copy.deepcopy(sim) binds the copy's UART to the copy's IEP clock."""
    sim = Simulator(nominal_config)
    sim.uart.write32(DLL, 1)
    sim.uart.write32(LCR, LCR_WLS_8)
    sim.uart.write32(PWREMU_MGMT, PWR_ENABLE_ALL)
    sim.uart.write32(THR, 0x61)

    sim_copy = copy.deepcopy(sim)
    # Advance only the copy's IEP past the 833.33 ns frame time (at 200 MHz, 1000 cycles = 5000 ns)
    sim_copy.iep.observe_core_cycles("pru0", 1000)
    assert sim_copy.uart._now_ns() == sim_copy.iep.now_ns
    assert sim.uart._now_ns() == Fraction(0)

    tx_copy = sim_copy.hw_uart_read_tx()
    assert len(tx_copy) == 1
    assert tx_copy[0]["byte"] == 0x61
    assert sim.hw_uart_read_tx() == []
    assert (sim.uart.read32(LSR) & LSR_TEMT) == 0


def test_lagging_pru1_uses_shared_iep_time(nominal_config):
    """A lagging core's UART write is stamped with the shared IEP time (max over cores)."""
    sim = Simulator(nominal_config)
    # Advance PRU0 by 4003 cycles (20015 ns at 200 MHz)
    sim.iep.observe_core_cycles("pru0", 4003)
    assert sim.iep.now_ns == Fraction(20015)

    # PRU1 is only 4 cycles into its own timeline when it configures and writes THR
    src = """
        ldi r0, 1
        sbco &r0, c7, 0x20, 4
        ldi r0, 0x03
        sbco &r0, c7, 0x0C, 4
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4
        ldi r0, 0x5A
        sbco &r0, c7, 0x00, 4
    wait_temt:
        lbco &r2, c7, 0x14, 4
        qbbc wait_temt, r2, 6
        halt
    """
    assert sim.load("pru1", src) == []
    sim.cores["pru1"].run(max_steps=5000)
    assert sim.cores["pru1"].halted
    tx = sim.hw_uart_read_tx()
    assert len(tx) == 1
    assert tx[0]["byte"] == 0x5A
    assert tx[0]["start_ns"] == Fraction(20015)


def test_modem_status_interrupt_priority_loopback_afe_and_msr_clear():
    uart, now = _make_uart(192.0)
    events: list[tuple[bool, int]] = []
    uart.on_interrupt = lambda pending, intid: events.append((pending, intid))

    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x01)
    # Enable EDSSI (bit 3) and ETBEI (bit 1) to check priority vs THREINT
    uart.write32(IER, 0x0A)
    uart.write32(MCR, 0x1F)  # LOOP + OUT2 + OUT1 + RTS + DTR -> deltas 0x0B

    # THREINT (INTID=1, priority 3) takes precedence over modem status (INTID=0, priority 4)
    assert uart.irq_pending is True
    assert uart.read32(IIR) == 0xC2  # reading IIR clears THREINT

    # Now modem status interrupt (INTID=0, IPEND=0 -> 0xC0) is active; IIR read does not clear it
    assert uart.irq_pending is True
    assert uart.read32(IIR) == 0xC0
    assert uart.read32(IIR) == 0xC0
    assert events[-1] == (True, 0)

    # Reading MSR clears deltas and deasserts the interrupt
    msr = uart.read32(MSR)
    assert events[-1] == (False, 0)
    assert msr == 0xFB
    assert uart.irq_pending is False
    assert uart.read32(IIR) == 0xC1

    # With autoflow enabled (MCR.AFE=1), DCTS alone does not raise modem interrupt
    uart.write32(MCR, 0x3F)  # enable AFE (bit 5), inputs unchanged
    uart.write32(MCR, 0x3D)  # toggle RTS (CTS) only -> DCTS set
    assert uart.irq_pending is False
    assert uart.read32(IIR) == 0xC1
    assert (uart.read32(MSR) & 0x0F) == 0x01

    # Disabling AFE or changing another modem input raises it again
    uart.write32(MCR, 0x3C)  # toggle DTR -> DDSR set -> interrupt
    assert uart.irq_pending is True
    assert uart.read32(IIR) == 0xC0
    uart.write32(IER, 0x00)  # disabling EDSSI masks it immediately
    assert uart.irq_pending is False
    assert uart.read32(IIR) == 0xC1
    assert events[-1] == (False, 0)


def test_upper_byte_reads_do_not_trigger_side_effects(nominal_config):
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x01)
    frame_ns = Fraction(10 * 16 * 1_000_000_000, 192_000_000)

    # 1. Upper-byte reads of RBR (0x01..0x03) and multi-byte read spanning into IER
    #    must not pop the queued character.
    uart.write32(IER, 0x05)
    uart.inject_rx(b"AB")
    now[0] += 2 * frame_ns
    assert uart.read(RBR + 1, 1) == b"\x00"
    assert uart.read(RBR + 1, 3) == b"\x00\x00\x00"
    assert uart.read(RBR + 1, 4) == b"\x00\x00\x00\x05"
    assert uart.read(RBR, 1) == b"A"
    assert uart.read(RBR, 1) == b"B"

    # 2. Upper-byte read of LSR (0x15) must not clear LSR.OE
    uart.inject_rx(bytes(17))
    now[0] += 17 * frame_ns
    assert uart.read(LSR + 1, 1) == b"\x00"
    assert (uart.read32(LSR) & LSR_OE) == LSR_OE

    # 3. Upper-byte read of IIR (0x09) must not clear THREINT
    uart.write32(FCR, 0x03)  # RXCLR
    uart.write32(IER, 0x02)  # ETBEI
    assert uart.read(IIR + 1, 1) == b"\x00"
    assert uart.read32(IIR) == 0xC2

    # 4. Upper-byte read of MSR (0x19) must not clear MSR deltas or modem IRQ
    uart.write32(IER, 0x08)  # EDSSI
    uart.write32(MCR, 0x1F)
    assert uart.read(MSR + 1, 1) == b"\x00"
    assert uart.irq_pending is True
    assert (uart.read32(MSR) & 0x0F) == 0x0B

    # 5. PRU assembly lbco at RBR+1 preserves RBR[0] for subsequent RBR read
    sim = Simulator(nominal_config)
    src = """
        ldi r0, 1
        sbco &r0, c7, 0x20, 4
        ldi r0, 0x03
        sbco &r0, c7, 0x0C, 4
        ldi r0, 0x01
        sbco &r0, c7, 0x08, 4
        ldi32 r0, 0x6001
        sbco &r0, c7, 0x30, 4
        ldi r10, 1
    wait_rx:
        lbco &r2, c7, 0x14, 4
        qbbc wait_rx, r2, 0
        lbco &r4, c7, 0x01, 1
        lbco &r5, c7, 0x00, 1
        halt
    """
    assert sim.load("pru0", src) == []
    for _ in range(100):
        sim.step("pru0")
        if sim.registers("pru0")[10] == 1:
            break
    sim.hw_uart_inject_rx(b"Z")
    sim.cores["pru0"].run(max_steps=5000)
    assert sim.cores["pru0"].halted
    regs = sim.registers("pru0")
    assert (regs[4] & 0xFF) == 0x00
    assert (regs[5] & 0xFF) == ord("Z")


def test_upper_byte_read_still_processes_timed_events():
    uart, now = _make_uart(192.0)
    _init_uart(uart, divisor=1, lcr=LCR_WLS_8, fcr=0x01)
    uart.write32(IER, 0x01)  # ERBI, trigger level 1
    events: list[tuple[bool, int]] = []
    uart.on_interrupt = lambda pending, intid: events.append((pending, intid))
    uart.inject_rx(0x5A)
    now[0] += Fraction(10 * 16 * 1_000_000_000, 192_000_000)  # one 8N1 frame

    assert uart.read(RBR + 1, 1) == b"\x00"
    assert events == [(True, 2)]  # RDAINT reported by the upper-byte read
    assert uart.read32(RBR) == 0x5A  # and the byte is still there


# ---------------------------------------------------------------------------
# AM261x (ICSSM) loopback frame timing, measured on one board
# ---------------------------------------------------------------------------
# Divisor 4, loopback, FIFO off, THR write to DR, PRU cycles at 225 MHz, three
# passes (DR repeats to a few cycles; 8N2 = 8N1 in all three):
#   8N1 914 (0x392), 8N2 914 (0x392), 5N1 638 (0x27e/0x27f).
# DR to TEMT of the same frames: 8N1 24, 8N2 103, 5N1 24 cycles.
# The UART clock of that board (about 166 MHz) is set with [device]
# uart_clock_mhz; the preset is not changed for the rule.
BOARD_UART_MHZ = 166.1667
BOARD_PRU_MHZ = 225


def _board_frame_times(lcr, rx_at_first_stop_bit):
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0],
                     rx_at_first_stop_bit=rx_at_first_stop_bit)
    _init_uart(uart, divisor=4, lcr=lcr, fcr=0)
    uart.write32(MCR, 0x10)                      # loopback
    uart.write32(THR, 0x55)
    t_dr = t_temt = None
    for _ in range(20000):
        now[0] += 1
        lsr = uart.read32(LSR)
        if t_dr is None and lsr & LSR_DR:
            t_dr = now[0]
        if t_temt is None and lsr & LSR_TEMT:
            t_temt = now[0]
        if t_dr is not None and t_temt is not None:
            break
    cyc = lambda ns: float(ns) * BOARD_PRU_MHZ / 1000
    return cyc(t_dr), cyc(t_temt - t_dr)


def test_am261x_loopback_dr_at_first_stop_bit_for_two_stop_bits():
    dr_8n1, gap_8n1 = _board_frame_times(LCR_WLS_8, True)
    dr_8n2, gap_8n2 = _board_frame_times(LCR_WLS_8 | LCR_STB, True)
    dr_5n1, _ = _board_frame_times(LCR_WLS_5, True)
    assert abs(dr_8n2 - dr_8n1) <= 1             # board: 914 and 914
    assert 240 <= dr_8n1 - dr_5n1 <= 300         # board: 914 - 638 = 276, three bits
    # TEMT follows the second stop bit: one more bit time (board: 103 - 24 = 79 cycles)
    assert 60 <= gap_8n2 - gap_8n1 <= 100


def test_loopback_dr_at_end_of_frame_when_rule_is_off():
    # Present behaviour, kept for other targets: DR comes with the last stop bit.
    dr_8n1, _ = _board_frame_times(LCR_WLS_8, False)
    dr_8n2, _ = _board_frame_times(LCR_WLS_8 | LCR_STB, False)
    assert 80 <= dr_8n2 - dr_8n1 <= 92           # one bit at divisor 4: 64 UART clocks


@pytest.mark.parametrize("target,expected", [("am261x", True), ("am243x", False)])
def test_loopback_first_stop_bit_rule_follows_target(tmp_path, target, expected):
    (tmp_path / f"constants_{target}.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    cfg = tmp_path / "u.cfg"
    cfg.write_text(f"[device]\ntarget = {target}\npru_clock_mhz = 200\n"
                   "[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n",
                   encoding="utf-8")
    sim = Simulator(str(cfg))
    assert sim.uart.rx_at_first_stop_bit is expected


def _uart_sim(tmp_path, target, extra=""):
    (tmp_path / f"constants_{target}.cfg").write_text("[constants]\nc3 = 0x30000\n", encoding="utf-8")
    cfg = tmp_path / "u.cfg"
    cfg.write_text(f"[device]\ntarget = {target}\npru_clock_mhz = 200\n{extra}"
                   "[DRAM0]\nbase = 0\nsize = 0x2000\nread_latency = 2\nwrite_latency = 1\njitter = 0\n",
                   encoding="utf-8")
    return Simulator(str(cfg))


@pytest.mark.parametrize("target,thre,cts", [("am261x", 2, 4), ("am243x", 0, 0)])
def test_thre_delay_and_cts_lag_default_follows_target(tmp_path, target, thre, cts):
    sim = _uart_sim(tmp_path, target)
    assert sim.uart.thre_delay_ticks == thre
    assert sim.uart.cts_lag_clocks == cts
    assert sim.uart.dr_early_ticks == sim.uart.break_early_ticks == 0    # off without a [device] line


@pytest.mark.parametrize("target,key,attr", [
    ("am261x", "uart_thre_delay_ticks", "thre_delay_ticks"),
    ("am261x", "uart_cts_lag_clocks", "cts_lag_clocks"),
    ("am243x", "uart_thre_delay_ticks", "thre_delay_ticks"),
    ("am243x", "uart_cts_lag_clocks", "cts_lag_clocks"),
])
@pytest.mark.parametrize("value", [0, 3, 5.5])
def test_thre_delay_and_cts_lag_override_is_respected(tmp_path, target, key, attr, value):
    # Both directions: switch the rule off on am261x (0), on for am243x (3, 5.5).
    sim = _uart_sim(tmp_path, target, f"{key} = {value}\n")
    assert getattr(sim.uart, attr) == value
    other, default = ("cts_lag_clocks", 4) if attr == "thre_delay_ticks" else ("thre_delay_ticks", 2)
    assert getattr(sim.uart, other) == (default if target == "am261x" else 0)   # the other key is untouched


@pytest.mark.parametrize("key", ["uart_thre_delay_ticks", "uart_dr_early_ticks", "uart_break_early_ticks"])
@pytest.mark.parametrize("value", [-1, 13.5])
def test_tick_values_outside_one_bit_are_refused(tmp_path, key, value):
    with pytest.raises(ValueError, match="baud ticks"):
        _uart_sim(tmp_path, "am243x", f"{key} = {value}\n")


@pytest.mark.parametrize("target,value,expected", [("am261x", "false", False), ("am243x", "true", True)])
def test_first_stop_bit_override_is_respected(tmp_path, target, value, expected):
    sim = _uart_sim(tmp_path, target, f"uart_rx_first_stop_bit = {value}\n")
    assert sim.uart.rx_at_first_stop_bit is expected


# ---------------------------------------------------------------------------
# AM261x (ICSSM) THRE interrupt after a THR write, measured on one board
# ---------------------------------------------------------------------------
# Divisor 2, FIFO on, IER = ETBEI, loopback. IIR reads one PRU instruction apart
# (4 cycles at 225 MHz), three passes with the same words:
#   before the write: 0xC2, 0xC1 (the first read clears the interrupt)
#   THR write, then four reads: 0xC1, 0xC2, 0xC1, 0xC1
#   after the frame: 0xC1
# THRE comes back one read late (3 to 7 cycles after the write), not at the write.
def _cyc_ns(cycles):
    return Fraction(cycles * 1000, BOARD_PRU_MHZ)


def _board_thre_words(thre_delay_ticks):
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0],
                     thre_delay_ticks=thre_delay_ticks)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    t = 8434
    now[0] = _cyc_ns(t)
    uart.write32(IER, 0x02)
    words = []
    for t in (8437, 8441):
        now[0] = _cyc_ns(t)
        words.append(uart.read32(IIR))
    now[0] = _cyc_ns(8446)
    uart.write32(THR, 0x77)
    for t in (8449, 8453, 8457, 8461):
        now[0] = _cyc_ns(t)
        words.append(uart.read32(IIR))
    now[0] += 20000                           # frame over
    words.append(uart.read32(IIR))
    return words


def test_am261x_thre_interrupt_returns_after_thr_to_tsr_move():
    assert _board_thre_words(2) == [0xC2, 0xC1, 0xC1, 0xC2, 0xC1, 0xC1, 0xC1]


@pytest.mark.parametrize("ticks", [1.5, 2, 2.5])
def test_am261x_thre_delay_between_three_and_five_uart_clocks_fits(ticks):
    # At divisor 2 these are 3 to 5 UART clocks (18 to 30 ns): between the first and the second
    # read after the write (13 and 31 ns).
    assert _board_thre_words(ticks) == [0xC2, 0xC1, 0xC1, 0xC2, 0xC1, 0xC1, 0xC1]


def test_thre_interrupt_at_the_write_when_delay_is_off():
    # Present behaviour for other targets: the interrupt is pending again at the THR write.
    assert _board_thre_words(0)[2:4] == [0xC2, 0xC1]


def test_thre_delay_survives_snapshot_restore():
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0], thre_delay_ticks=2)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(IER, 0x02)
    assert uart.read32(IIR) == 0xC2
    uart.write32(THR, 0x77)
    snap = copy.deepcopy(uart.snapshot())
    t_write = now[0]
    now[0] += _cyc_ns(10)
    assert uart.read32(IIR) == 0xC2
    uart.restore(snap)
    now[0] = t_write                            # the time source is the caller's
    assert uart.read32(IIR) == 0xC1             # back before the delay ran out
    now[0] += _cyc_ns(10)
    assert uart.read32(IIR) == 0xC2


# ---------------------------------------------------------------------------
# AM261x (ICSSM) loopback modem status, measured on one board
# ---------------------------------------------------------------------------
# Divisor 2, loopback. MSR read before (MCR = 0x10), MCR = 0x1F, then four MSR
# reads one PRU instruction (4 cycles) apart, a settled read 100 cycles later,
# then EDSSI, MCR = 0x10 and the IIR 100 cycles later. Three passes, same words:
#   0x00, then 0xEA, 0xF1, 0xF0, 0xF0, settled 0xF0, IIR 0xC0.
# DCD, RI and DSR appear at the MCR write (0xEA has DDCD and DDSR); CTS and
# DCTS only on the next read (0xF1).
MSR_BOARD_WORDS = [0x00, 0xEA, 0xF1, 0xF0, 0xF0, 0xF0, 0xC0]


def _board_msr_words(cts_lag_clocks):
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0],
                     cts_lag_clocks=cts_lag_clocks)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    now[0] = _cyc_ns(1000)
    words = [uart.read32(MSR)]
    uart.write32(MCR, 0x1F)
    t = 1000
    for _ in range(4):
        t += 4
        now[0] = _cyc_ns(t)
        words.append(uart.read32(MSR))
    now[0] = _cyc_ns(t + 100)
    words.append(uart.read32(MSR))
    uart.read32(MSR)
    uart.write32(IER, 0x08)
    uart.write32(MCR, 0x10)
    now[0] += _cyc_ns(100)
    words.append(uart.read32(IIR))
    return words


def test_am261x_cts_trails_the_other_modem_lines_by_one_read():
    # Reads are taken at 3, 7, 11 and 15 cycles after the write in the first read of each pass;
    # the first read here is at 4 cycles, between the board's 3 and 7.
    assert _board_msr_words(4) == MSR_BOARD_WORDS


@pytest.mark.parametrize("clocks", [3, 4, 5])
def test_am261x_cts_lag_between_three_and_five_uart_clocks_fits(clocks):
    assert _board_msr_words(clocks) == MSR_BOARD_WORDS


def test_cts_appears_at_the_mcr_write_when_lag_is_off():
    # Present behaviour for other targets.
    assert _board_msr_words(0)[1:3] == [0xFB, 0xF0]


def test_cts_lag_raises_the_modem_interrupt_after_the_lag():
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0], cts_lag_clocks=4)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    uart.read32(MSR)
    uart.write32(IER, 0x08)
    uart.write32(MCR, 0x12)                     # RTS only: CTS input moves after the lag
    assert not uart.irq_pending
    now[0] += 100                               # 100 ns, no register access in between
    assert uart.irq_pending
    assert uart.read32(IIR) == 0xC0
    assert uart.read32(MSR) == 0x11


def test_cts_lag_survives_snapshot_restore():
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0], cts_lag_clocks=4)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    uart.write32(MCR, 0x12)
    snap = copy.deepcopy(uart.snapshot())
    t0 = now[0]
    now[0] += 100
    assert uart.read32(MSR) & 0x11 == 0x11
    uart.restore(snap)
    now[0] = t0
    assert uart.read32(MSR) & 0x10 == 0


# ---------------------------------------------------------------------------
# AM261x (ICSSM) LCR.BC break in loopback, measured on one board
# ---------------------------------------------------------------------------
# Loopback (MCR 0x10), LCR.BC set, then LSR, RBR, LSR read in this order, then
# LSR reads until DR is clear. One word per sample = LSR | RBR << 8 | second LSR
# << 16 | further bytes read << 24. Four runs, three passes each, all six
# samples gave 0x6000F9 in every pass:
#   divisor 2, 8N1, FIFO on, break 1500 cycles; the same with FIFO off;
#   divisor 4, 8N1, FIFO on, 3000 cycles; 8E1; 5N1; 8N1 with an 8000-cycle break
#   (about ten frames). Control without a break (0x55 sent): 0x605561.
# Not measured: odd or stick parity, a break without loopback, a break shorter
# than one character, clearing BC before the character time has passed.
BREAK_WORD = 0x6000F9


def _board_break_word(divisor, lcr, fcr, spin_cycles):
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0])
    _init_uart(uart, divisor=divisor, lcr=lcr, fcr=fcr)
    uart.write32(MCR, 0x10)                      # loopback
    uart.write32(LCR, lcr | LCR_BC)
    now[0] += _cyc_ns(spin_cycles)
    word = uart.read32(LSR)
    word |= uart.read32(RBR) << 8
    word |= uart.read32(LSR) << 16
    extra = 0
    while uart.read32(LSR) & LSR_DR and extra < 15:
        uart.read32(RBR)
        extra += 1
    return word | extra << 24


@pytest.mark.parametrize("divisor,lcr,fcr,spin", [
    (2, 0x03, 0x07, 1500),        # 8N1, FIFO on
    (2, 0x03, 0x00, 1500),        # FIFO off
    (4, 0x03, 0x07, 3000),        # divisor 4
    (2, 0x1B, 0x07, 1500),        # 8E1: PE stays clear
    (2, 0x00, 0x07, 1500),        # 5N1
    (2, 0x03, 0x07, 8000),        # long break: still one zero character
])
def test_loopback_break_sets_bi_fe_dr_with_a_zero_byte(divisor, lcr, fcr, spin):
    assert _board_break_word(divisor, lcr, fcr, spin) == BREAK_WORD


def test_loopback_break_reports_after_one_character_time_not_at_the_write():
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0])
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    assert uart.read32(LSR) == 0x60              # break still being sent
    now[0] += _cyc_ns(1500)
    assert uart.read32(LSR) == 0xF9


def test_loopback_break_is_not_reported_without_loopback_or_when_cleared_early():
    # Not measured: only that the model does not invent a break there.
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0])
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)        # no loopback
    now[0] += _cyc_ns(8000)
    assert uart.read32(LSR) == 0x60
    uart.write32(MCR, 0x10)
    uart.write32(LCR, LCR_WLS_8)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    uart.write32(LCR, LCR_WLS_8)                 # BC cleared inside one character
    now[0] += _cyc_ns(8000)
    assert uart.read32(LSR) == 0x60


def test_loopback_break_survives_snapshot_restore():
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=BOARD_UART_MHZ, time_provider=lambda: now[0])
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    snap = copy.deepcopy(uart.snapshot())
    now[0] += _cyc_ns(1500)
    assert uart.read32(LSR) == 0xF9
    uart.restore(snap)
    now[0] = Fraction(0)
    assert uart.read32(LSR) == 0x60
    now[0] += _cyc_ns(1500)
    assert uart.read32(LSR) == 0xF9


# ---------------------------------------------------------------------------
# AM243x (ICSSG) preset, measured on one LP-AM243
# ---------------------------------------------------------------------------
# A first run and six passes of a second run (PRU 250 MHz, UART 192 MHz), divisor 2
# and 4, loopback, reads one PRU instruction apart:
#   IIR after a THR write: 0xC2, 0xC1, 0xC1, 0xC2, 0xC1, 0xC1, 0xC1 (every pass)
#   MSR after MCR = 0x1F:  0x00, 0xEA, 0xF1, 0xF0, 0xF0, 0xF0, IIR 0xC0 (every pass)
#   DR, 8N1 and 8N2, divisor 4: 841 to 857 as read by the firmware, and 8N2 minus 8N1 between -4 and +9 cycles;
#   8N1 minus 5N1 239 to 258 cycles.
# The uart under test takes its clocks and its three rules from the shipped preset.
PRESET_AM243X = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "config", "memory_am243x.cfg")


def _am243x_preset_uart(now):
    sim = Simulator(PRESET_AM243X)
    pru_mhz = float(sim._pru_clock_mhz)
    uart = IcssUart0(uart_clock_mhz=float(sim.uart._uart_clock_hz) / 1e6, time_provider=lambda: now[0],
                     rx_at_first_stop_bit=sim.uart.rx_at_first_stop_bit,
                     thre_delay_ticks=sim.uart.thre_delay_ticks,
                     cts_lag_clocks=sim.uart.cts_lag_clocks,
                     dr_early_ticks=sim.uart.dr_early_ticks,
                     break_early_ticks=sim.uart.break_early_ticks)
    return uart, pru_mhz


def test_am243x_preset_carries_the_measured_clocks_and_loopback_rules():
    sim = Simulator(PRESET_AM243X)
    assert float(sim._pru_clock_mhz) == 250.0
    assert float(sim.uart._uart_clock_hz) == 192e6           # TRM value kept: the divisor slope is not modelled
    assert sim.uart.rx_at_first_stop_bit is True
    assert sim.uart.thre_delay_ticks == 1.5
    assert sim.uart.dr_early_ticks == 3.5
    assert sim.uart.break_early_ticks == 5.5
    assert sim.uart.cts_lag_clocks == 4


def test_am243x_preset_thre_interrupt_returns_one_read_late():
    now = [Fraction(0)]
    uart, pru_mhz = _am243x_preset_uart(now)
    ns = lambda cycles: Fraction(cycles * 1000) / Fraction(str(pru_mhz))
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    now[0] = ns(8434)
    uart.write32(IER, 0x02)
    words = []
    for t in (8437, 8441):
        now[0] = ns(t)
        words.append(uart.read32(IIR))
    now[0] = ns(8446)
    uart.write32(THR, 0x77)
    for t in (8449, 8453, 8457, 8461):
        now[0] = ns(t)
        words.append(uart.read32(IIR))
    now[0] += 20000
    words.append(uart.read32(IIR))
    assert words == [0xC2, 0xC1, 0xC1, 0xC2, 0xC1, 0xC1, 0xC1]


def test_am243x_preset_cts_trails_the_other_modem_lines_by_one_read():
    now = [Fraction(0)]
    uart, pru_mhz = _am243x_preset_uart(now)
    ns = lambda cycles: Fraction(cycles * 1000) / Fraction(str(pru_mhz))
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    now[0] = ns(1000)
    words = [uart.read32(MSR)]
    uart.write32(MCR, 0x1F)
    t = 1000
    for _ in range(4):
        t += 4
        now[0] = ns(t)
        words.append(uart.read32(MSR))
    now[0] = ns(t + 100)
    words.append(uart.read32(MSR))
    uart.read32(MSR)
    uart.write32(IER, 0x08)
    uart.write32(MCR, 0x10)
    now[0] += ns(100)
    words.append(uart.read32(IIR))
    assert words == MSR_BOARD_WORDS


def _am243x_frame_dr(lcr):
    now = [Fraction(0)]
    uart, pru_mhz = _am243x_preset_uart(now)
    _init_uart(uart, divisor=4, lcr=lcr, fcr=0)
    uart.write32(MCR, 0x10)
    uart.write32(THR, 0x55)
    for _ in range(20000):
        now[0] += 1
        if uart.read32(LSR) & LSR_DR:
            return float(now[0]) * pru_mhz / 1000
    raise AssertionError("no DR")


def test_am243x_preset_loopback_dr_at_first_stop_bit():
    dr_8n1 = _am243x_frame_dr(LCR_WLS_8)
    dr_8n2 = _am243x_frame_dr(LCR_WLS_8 | LCR_STB)
    dr_5n1 = _am243x_frame_dr(LCR_WLS_5)
    assert abs(dr_8n2 - dr_8n1) <= 12            # board: -4 to +9 in seven runs
    assert 240 <= dr_8n1 - dr_5n1 <= 300         # board: 239 to 258 (three bits at divisor 4, UART 192 MHz)
    # Ten bit times minus 3.5 ticks; the board's 841 to 857 adds the firmware's store, poll step and
    # a register read, which takes about 15 cycles on the board.
    assert 810 <= dr_8n1 <= 822


# Model rules around the measured loopback behaviour. Not measured on a board.

# A second LP-AM243 (ICSSG0 PRU0, 250 MHz), loopback, PRU cycles from the register write.
# The ranges are one baud tick wide: they follow the phase of the write against the baud
# clock. The preset takes one value inside each range.
AM243X_EVENTS_DIV_104 = {"thre": (136, 266), "dr": (21124, 21253), "bi": (20853, 20985)}


def _am243x_first(divisor, lcr, write, offset, mask, ier=0):
    """PRU cycles from *write* until ``reg(offset) & mask == mask``, found by bisection."""
    def probe(cycles):
        now = [Fraction(0)]
        uart, pru_mhz = _am243x_preset_uart(now)
        _init_uart(uart, divisor=divisor, lcr=lcr, fcr=0)
        uart.write32(MCR, 0x10)
        uart.write32(IER, ier)
        uart.read32(IIR)
        uart.write32(*write)
        now[0] = Fraction(cycles * 1000) / Fraction(str(pru_mhz))
        return uart.read32(offset) & mask == mask
    lo, hi = 0, 200000
    assert probe(hi)
    while lo < hi:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if probe(mid) else (mid + 1, hi)
    return lo


@pytest.mark.parametrize("divisor,lo,hi", [(4, 3, 9), (26, 32, 66), (104, 136, 266)])
def test_am243x_preset_thre_returns_one_to_two_ticks_after_the_write(divisor, lo, hi):
    assert lo <= _am243x_first(divisor, LCR_WLS_8, (THR, 0x55), LSR, 0x20) <= hi
    assert lo <= _am243x_first(divisor, LCR_WLS_8, (THR, 0x55), IIR, 0x02, ier=0x02) <= hi


def test_am243x_preset_dr_and_break_times_at_divisor_104():
    lo, hi = AM243X_EVENTS_DIV_104["dr"]
    assert lo <= _am243x_first(104, LCR_WLS_8, (THR, 0x55), LSR, LSR_DR) <= hi
    lo, hi = AM243X_EVENTS_DIV_104["bi"]
    assert lo <= _am243x_first(104, LCR_WLS_8, (LCR, LCR_WLS_8 | LCR_BC), LSR, 0x10) <= hi


@pytest.mark.parametrize("hold,reported", [(20300, False), (20700, True)])
def test_am243x_preset_break_needs_nine_and_a_half_bits(hold, reported):
    # Board: the shortest BC hold that gives a break lies between 20446 and 20576 cycles.
    now = [Fraction(0)]
    uart, pru_mhz = _am243x_preset_uart(now)
    _init_uart(uart, divisor=104, lcr=LCR_WLS_8, fcr=0)
    uart.write32(MCR, 0x10)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    now[0] = Fraction(hold * 1000) / Fraction(str(pru_mhz))
    uart.write32(LCR, LCR_WLS_8)
    snap = copy.deepcopy(uart.snapshot())
    for _ in range(2):                          # the second time from the snapshot
        now[0] = Fraction(30000 * 1000) / Fraction(str(pru_mhz))
        assert uart.read32(LSR) == (0xF9 if reported else 0x60)
        uart.restore(snap)


def _am243x_break_uart():
    now = [Fraction(0)]
    uart, pru_mhz = _am243x_preset_uart(now)
    _init_uart(uart, divisor=104, lcr=LCR_WLS_8, fcr=0)
    uart.write32(MCR, 0x10)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)

    def at(cycles):
        now[0] = Fraction(cycles * 1000) / Fraction(str(pru_mhz))
    return uart, at


def test_break_hold_time_survives_snapshot_restore():
    uart, at = _am243x_break_uart()
    snap = copy.deepcopy(uart.snapshot())        # taken while BC is held
    for _ in range(2):
        at(20700)
        uart.write32(LCR, LCR_WLS_8)             # held long enough, not reported yet
        assert uart.read32(LSR) == 0x60
        at(21000)
        assert uart.read32(LSR) == 0xF9
        at(0)
        uart.restore(snap)


def test_break_set_again_before_the_report_keeps_the_first_one():
    # Not measured: only that the model does not lose a break that is already certain.
    uart, at = _am243x_break_uart()
    at(20700)
    uart.write32(LCR, LCR_WLS_8)
    at(20800)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    at(21000)
    assert uart.read32(LSR) == 0xF9              # the first break, at its own time
    uart.read32(RBR)
    at(41000)
    assert uart.read32(LSR) == 0x60
    at(41800)
    assert uart.read32(LSR) == 0xF9              # the second one


def test_am243x_preset_dr_slope_per_divisor_step():
    # Board: 204.4 cycles per step, and 201.8 to 204.0 on the other board between 2 and 8.
    # A DR at the end of the frame gives 208.3.
    slope = (_am243x_first(104, LCR_WLS_8, (THR, 0x55), LSR, LSR_DR)
             - _am243x_first(4, LCR_WLS_8, (THR, 0x55), LSR, LSR_DR)) / 100
    assert 203.0 <= slope <= 204.5


def _loopback_uart(**rules):
    now = [Fraction(0)]
    uart = IcssUart0(uart_clock_mhz=192, time_provider=lambda: now[0], **rules)
    _init_uart(uart, divisor=2, lcr=LCR_WLS_8, fcr=0x07)
    uart.write32(MCR, 0x10)
    return uart, now


@pytest.mark.parametrize("first_stop", [False, True])
@pytest.mark.parametrize("break_first", [False, True])
def test_loopback_byte_under_a_break_is_not_received_as_data(first_stop, break_first):
    uart, now = _loopback_uart(rx_at_first_stop_bit=first_stop)
    lcr = LCR_WLS_8 | LCR_STB
    uart.write32(LCR, lcr)
    if break_first:
        uart.write32(LCR, lcr | LCR_BC)
        uart.write32(THR, 0x55)
    else:
        uart.write32(THR, 0x55)
        now[0] += 500                           # inside the frame (one bit is 167 ns)
        uart.write32(LCR, lcr | LCR_BC)
    now[0] += 20000
    assert uart.read32(LSR) == 0xF9
    assert uart.read32(RBR) == 0x00
    assert uart.read32(LSR) == 0x60             # the break is the only entry


def test_break_after_the_received_frame_keeps_the_byte():
    uart, now = _loopback_uart()
    uart.write32(LCR, LCR_WLS_8 | LCR_STB)
    uart.write32(THR, 0x55)
    now[0] += 1750                              # second stop bit: ten bits are 1667 ns
    uart.write32(LCR, LCR_WLS_8 | LCR_STB | LCR_BC)
    now[0] += 20000
    assert uart.read32(RBR) == 0x55
    assert uart.read32(LSR) == 0xF9


def test_byte_after_the_break_is_received_again():
    uart, now = _loopback_uart()
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    uart.write32(THR, 0x55)
    now[0] += 20000
    uart.write32(LCR, LCR_WLS_8)
    assert uart.read32(RBR) == 0x00
    uart.write32(THR, 0x66)
    now[0] += 20000
    assert uart.read32(RBR) == 0x66


def test_receiver_reset_cancels_a_break_that_is_not_reported_yet():
    uart, now = _loopback_uart()
    running = uart.read32(PWREMU_MGMT)
    uart.write32(LCR, LCR_WLS_8 | LCR_BC)
    now[0] += 1000
    uart.write32(PWREMU_MGMT, running & ~(1 << 13))      # URRST = 0
    uart.write32(PWREMU_MGMT, running)
    now[0] += 20000
    assert uart.read32(LSR) == 0x60


def test_receiver_released_between_the_stop_bits_does_not_get_the_byte():
    uart, now = _loopback_uart(rx_at_first_stop_bit=True)
    uart.write32(LCR, LCR_WLS_8 | LCR_STB)
    running = uart.read32(PWREMU_MGMT)
    uart.write32(PWREMU_MGMT, running & ~(1 << 13))
    uart.write32(THR, 0x55)
    now[0] += 1750                              # first stop bit over, second still running
    uart.write32(PWREMU_MGMT, running)
    now[0] += 20000
    assert uart.read32(LSR) == 0x60


def test_enabling_etbei_does_not_bring_the_thre_interrupt_forward():
    uart, now = _loopback_uart(thre_delay_ticks=2)       # 20.8 ns
    uart.write32(THR, 0x55)
    now[0] += 5
    uart.write32(IER, 0x02)
    assert uart.read32(IIR) == 0xC1
    now[0] += 20
    assert uart.read32(IIR) == 0xC2


def test_rts_pulse_shorter_than_the_lag_reaches_cts():
    uart, now = _loopback_uart(cts_lag_clocks=4)         # 20.8 ns
    uart.read32(MSR)
    uart.write32(MCR, 0x12)
    now[0] += 10
    uart.write32(MCR, 0x10)
    snap = copy.deepcopy(uart.snapshot())
    t0 = now[0]
    for _ in range(2):                          # the second time from the snapshot
        now[0] = t0 + 12                        # first edge has arrived, second has not
        assert uart.read32(MSR) == 0x11
        now[0] = t0 + 30
        assert uart.read32(MSR) == 0x01
        uart.restore(snap)
