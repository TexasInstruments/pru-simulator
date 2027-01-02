"""ICSS hardware UART0 peripheral model (PRU-local 0x28000, constant c7).

Models the 16550-compatible UART0 integrated in PRU_ICSSG (AM243x/AM64x,
SPRUIM2J section 6.4.8 and sections 14.3.6.1.9-24) and PRU-ICSS (AM261x/AM263x,
SPRUJB6B section 7.3.8; AM62x is assumed equal to AM261x and not verified on
hardware).

Both subsystems share the 64-byte register window at PRU-local 0x00028000
(constant c7) and the default 192 MHz functional clock. Offset 0x2C (REVID2=0
in SPRUIM2J) reads 0, and hardware writes to THR (0x00) and FCR (0x08) use
bits [7:0] (SPRUIM2J §§14.3.6.1.22-23; SPRUJB6B §7.3.8.3.6.1.2).

Deliberately not modelled (documented in docs/hw_uart.md):
  * Bit-level UART0_TXD/RXD waveform pins (bytes are transferred as timed frames).
  * INTC interrupt routing (exposes IIR/IER state, ``irq_pending``, and ``on_interrupt``).
  * DMA events (URXEVT/UTXEVT) and hardware CTS/RTS autoflow control.
  * Emulation suspend halt gating on PWREMU_MGMT.FREE and wait states on DLL/DLH writes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction

UART0_BASE = 0x00028000
UART0_SIZE = 0x40
UART_DEFAULT_CLOCK_MHZ = 192  # SPRUIM2J Table 6-82, §6.4.8.2.4; SPRUJB6B Table 7-58

# Register offsets (SPRUIM2J Table 14-10853)
REG_RBR_THR_DLL = 0x00
REG_IER_DLH = 0x04
REG_IIR_FCR = 0x08
REG_LCR = 0x0C
REG_MCR = 0x10
REG_LSR = 0x14
REG_MSR = 0x18
REG_SCR = 0x1C
REG_DLL = 0x20
REG_DLH = 0x24
REG_REVID1 = 0x28
REG_REVID2 = 0x2C
REG_PWREMU_MGMT = 0x30
REG_MDR = 0x34

# Reset values (SPRUIM2J §§14.3.6.1.9-24)
# Note: §14.3.6.1.19 header gives REVID1 reset = 44141102h while Figure 14-3602 /
# Table 14-10886 show 11020002h. We adopt 0x44141102 from the register header.
REVID1_RESET = 0x44141102
REVID2_RESET = 0x00000000
PWREMU_MGMT_RESET = 0x00000002  # bit 1 reserved reads 1h; UTRST/URRST/FREE = 0

# IER bits (Table 14-10859)
_IER_ERBI = 1 << 0
_IER_ETBEI = 1 << 1
_IER_ELSI = 1 << 2
_IER_EDSSI = 1 << 3
_IER_MASK = 0x0F

# IIR INTID encodings (Table 6-121, Table 14-10862, and Table 14-10874)
_INTID_NONE = 0
_INTID_MODEM = 0
_INTID_THRE = 1
_INTID_RDA = 2
_INTID_RLS = 3
_INTID_RTO = 6

# FCR bits (Table 14-10898)
_FCR_FIFOEN = 1 << 0
_FCR_RXCLR = 1 << 1
_FCR_TXCLR = 1 << 2
_FCR_DMAMODE1 = 1 << 3
_RX_TRIGGERS = (1, 4, 8, 14)

# LCR bits (Table 14-10865)
_LCR_WLS_MASK = 0x03
_LCR_STB = 1 << 2
_LCR_PEN = 1 << 3
_LCR_EPS = 1 << 4
_LCR_SP = 1 << 5
_LCR_BC = 1 << 6
_LCR_DLAB = 1 << 7

# MCR bits (Table 14-10868)
_MCR_DTR = 1 << 0   # bit 0 R/W (feeds MSR.DSR in loopback, Table 14-10874)
_MCR_RTS = 1 << 1
_MCR_OUT1 = 1 << 2
_MCR_OUT2 = 1 << 3
_MCR_LOOP = 1 << 4
_MCR_AFE = 1 << 5
_MCR_MASK = 0x3F

# LSR bits (Table 14-10871)
_LSR_DR = 1 << 0
_LSR_OE = 1 << 1
_LSR_PE = 1 << 2
_LSR_FE = 1 << 3
_LSR_BI = 1 << 4
_LSR_THRE = 1 << 5
_LSR_TEMT = 1 << 6
_LSR_RXFIFOE = 1 << 7

# PWREMU_MGMT bits (Table 14-10889)
_PWR_FREE = 1 << 0
_PWR_RES1 = 1 << 1
_PWR_URRST = 1 << 13
_PWR_UTRST = 1 << 14
_PWR_WRITABLE = (1 << 15) | _PWR_UTRST | _PWR_URRST | _PWR_FREE

# MDR bits (Table 14-10892)
_MDR_OSM_SEL = 1 << 0

_FIFO_DEPTH = 16

# Registers whose byte-lane-0 reads have hardware side effects (all have bits [31:8] = 0).
_SIDE_EFFECT_READ_REGS = frozenset({
    REG_RBR_THR_DLL,
    REG_IIR_FCR,
    REG_LSR,
    REG_MSR,
})


@dataclass(frozen=True)
class _RxEntry:
    data: int
    pe: bool = False
    fe: bool = False
    bi: bool = False

    def has_error(self) -> bool:
        return self.pe or self.fe or self.bi


@dataclass(frozen=True)
class _RxWireFrame:
    entry: _RxEntry
    end_ns: Fraction


class IcssUart0:
    """PRU_ICSSG / PRU-ICSS hardware UART0 model (TL16C550-based).

    Time is tracked in exact rational nanoseconds supplied by *iep*
    (``iep.now_ns``), *time_provider*, or an internal clock when instantiated
    standalone.
    """

    def __init__(
        self,
        uart_clock_mhz: float | str = UART_DEFAULT_CLOCK_MHZ,
        time_provider: Callable[[], Fraction] | None = None,
        iep=None,
        rx_at_first_stop_bit: bool = False,
        thre_delay_ticks: float = 0,
        cts_lag_clocks: float = 0,
        dr_early_ticks: float = 0,
        break_early_ticks: float = 0,
    ):
        clock_hz = Fraction(str(uart_clock_mhz)) * 1_000_000
        if clock_hz <= 0:
            raise ValueError(f"UART clock must be positive, got {uart_clock_mhz}")
        self._uart_clock_hz = clock_hz
        # Loopback receiver sets DR at the first stop bit; further stop bits of
        # the transmitted frame are not detected (TRM, UART0 stop-bit text).
        # Measured on one AM261x board, so off unless the target turns it on.
        self.rx_at_first_stop_bit = bool(rx_at_first_stop_bit)
        # Delays in baud ticks (BCLK periods, divisor / UART clock), see docs/hw_uart.md.
        # THRE (LSR bit and interrupt) comes back this many ticks after the THR to TSR
        # move, not at the THR write.
        self.thre_delay_ticks = self._ticks("thre_delay_ticks", thre_delay_ticks)
        # In loopback DR comes this many ticks before the end of the stop bit.
        self.dr_early_ticks = self._ticks("dr_early_ticks", dr_early_ticks)
        # In loopback the break is reported this many ticks before the end of the
        # character time.
        self.break_early_ticks = self._ticks("break_early_ticks", break_early_ticks)
        # In loopback the RTS to CTS path trails the other modem lines by this many
        # UART functional clocks (measured on one AM261x board; DTR, OUT1 and OUT2
        # appear at the MCR write).
        if cts_lag_clocks < 0:
            raise ValueError("cts_lag_clocks must not be negative")
        self.cts_lag_clocks = cts_lag_clocks
        self._cts_lag_ns = Fraction(str(cts_lag_clocks)) * 1_000_000_000 / clock_hz
        self._iep = iep
        self._time_provider = time_provider
        self._standalone_ns = Fraction(0)
        self.on_interrupt: Callable[[bool, int], None] | None = None
        self.reset()

    @staticmethod
    def _ticks(name: str, value: float) -> Fraction:
        ticks = Fraction(str(value))
        # 16 ticks are one bit (13 with MDR.OSM_SEL): an event further away than that
        # would fall into another bit.
        if not 0 <= ticks <= 13:
            raise ValueError(f"{name} must be 0 to 13 baud ticks, got {value}")
        return ticks

    def _now_ns(self) -> Fraction:
        if self._iep is not None:
            return self._iep.now_ns
        if self._time_provider is not None:
            return self._time_provider()
        return self._standalone_ns

    def advance_ns(self, delta_ns: int | float | Fraction) -> None:
        """Advance standalone time (only when constructed without iep/time_provider)."""
        if self._iep is not None or self._time_provider is not None:
            raise RuntimeError("advance_ns() is only for standalone IcssUart0 instances")
        self._standalone_ns += Fraction(delta_ns)
        self.sync()

    def reset(self) -> None:
        """Hardware reset: return all UART registers, FIFOs and logs to reset state."""
        self.ier = 0
        self.lcr = 0
        self.mcr = 0
        self.scr = 0
        self.dll = 0
        self.dlh = 0
        self.pwremu_mgmt = PWREMU_MGMT_RESET
        self.mdr = 0

        self.fifo_en = False
        self.rx_trigger_code = 0
        self.dma_mode1 = True

        self._tx_fifo: list[int] = []
        self._tx_active = False
        self._tx_byte: int | None = None
        self._tx_start_ns: Fraction | None = None
        self._tx_done_ns: Fraction | None = None
        self._tx_loopback = False
        self._tx_rx_early_ns: Fraction | None = None
        self._tx_rx_delivered = False   # the receive side of this frame has been decided
        self._tx_rx_end_ns: Fraction | None = None      # end of the frame as the receiver sees it
        self._tx_masked = False         # a loopback break covered part of this frame

        self._rx_fifo: list[_RxEntry] = []
        self._rx_wire_queue: list[_RxWireFrame] = []
        self._rx_wire_free_ns = Fraction(0)

        self._lsr_oe = False
        self._rto_pending = False
        self._rto_deadline_ns: Fraction | None = None
        self._thre_int_pending = True
        self._thre_int_at_ns: Fraction | None = None

        self._msr_prev_inputs = 0
        self._msr_deltas = 0
        self._rts_seen = 0                              # RTS as the CTS path sees it
        self._rts_edges: list[tuple[int, Fraction]] = []    # RTS edges on their way to CTS
        # Loopback breaks (LCR.BC set) not reported yet: (report time, time from which
        # clearing BC no longer cancels it).
        self._brk_due: list[tuple[Fraction, Fraction]] = []

        self.tx_history: list[dict] = []
        self._last_irq_state: tuple[bool, int] = (False, _INTID_NONE)

    # ------------------------------------------------------------------
    # Configuration & timing helpers (SPRUIM2J §6.4.8.2.3.3, §6.4.8.2.4)
    # ------------------------------------------------------------------

    @property
    def divisor(self) -> int:
        return ((self.dlh & 0xFF) << 8) | (self.dll & 0xFF)

    @property
    def oversample(self) -> int:
        return 13 if (self.mdr & _MDR_OSM_SEL) else 16

    @property
    def word_len(self) -> int:
        return 5 + (self.lcr & _LCR_WLS_MASK)

    @property
    def data_mask(self) -> int:
        return (1 << self.word_len) - 1

    @property
    def utrst(self) -> bool:
        return bool(self.pwremu_mgmt & _PWR_UTRST)

    @property
    def urrst(self) -> bool:
        return bool(self.pwremu_mgmt & _PWR_URRST)

    @property
    def loopback_en(self) -> bool:
        return bool(self.mcr & _MCR_LOOP)

    @property
    def has_pending_events(self) -> bool:
        """True while timed TX, RX, or RTO work is awaiting a future timestamp."""
        return (
            self._tx_active
            or bool(self._rx_wire_queue)
            or self._rto_deadline_ns is not None
            or self._tx_rx_early_ns is not None
            or self._thre_int_at_ns is not None
            or bool(self._rts_edges)
            or bool(self._brk_due)
        )

    def _bit_time_ns(self) -> Fraction:
        """Duration of one serial bit in nanoseconds."""
        div = self.divisor
        if div == 0:
            return Fraction(0)
        return Fraction(self.oversample * div * 1_000_000_000, self._uart_clock_hz)

    def _tick_ns(self) -> Fraction:
        """One baud tick (BCLK period) in nanoseconds."""
        return Fraction(self.divisor * 1_000_000_000, self._uart_clock_hz)

    def _tx_frame_duration_ns(self) -> Fraction:
        """TX frame duration per SPRUIM2J §6.4.8.2.3.3 and Table 6-117."""
        parity = 1 if (self.lcr & _LCR_PEN) else 0
        if not (self.lcr & _LCR_STB):
            stop_bits = Fraction(1)
        elif (self.lcr & _LCR_WLS_MASK) == 0:
            stop_bits = Fraction(3, 2)  # 1.5 stop bits for 5-bit word
        else:
            stop_bits = Fraction(2)
        total_bits = Fraction(1 + self.word_len + parity) + stop_bits
        return total_bits * self._bit_time_ns()

    def _rx_frame_duration_ns(self) -> Fraction:
        """RX frame duration per SPRUIM2J §6.4.8.2.3.2 (always 1 STOP bit)."""
        parity = 1 if (self.lcr & _LCR_PEN) else 0
        total_bits = 1 + self.word_len + parity + 1
        return total_bits * self._bit_time_ns()

    def _rto_duration_ns(self) -> Fraction:
        """Four character times per SPRUIM2J Table 6-122: 4 * (WLS + 3) bits."""
        return (4 * (self.word_len + 3)) * self._bit_time_ns()

    # ------------------------------------------------------------------
    # Event advancement
    # ------------------------------------------------------------------

    def sync(self) -> None:
        """Advance TX, RX, and receiver-timeout state up to current simulated time."""
        now = self._now_ns()
        while True:
            next_kind: str | None = None
            next_t: Fraction | None = None

            if self._tx_active and self._tx_done_ns is not None and self._tx_done_ns <= now:
                next_kind = "tx"
                next_t = self._tx_done_ns

            if (self._tx_active and self._tx_rx_early_ns is not None
                    and self._tx_rx_early_ns <= now
                    and (next_t is None or self._tx_rx_early_ns < next_t)):
                next_kind = "txrx"
                next_t = self._tx_rx_early_ns

            if (self._thre_int_at_ns is not None and self._thre_int_at_ns <= now
                    and (next_t is None or self._thre_int_at_ns < next_t)):
                next_kind = "thre"
                next_t = self._thre_int_at_ns

            if (self._rts_edges and self._rts_edges[0][1] <= now
                    and (next_t is None or self._rts_edges[0][1] < next_t)):
                next_kind = "cts"
                next_t = self._rts_edges[0][1]

            if (self._brk_due and self._brk_due[0][0] <= now
                    and (next_t is None or self._brk_due[0][0] < next_t)):
                next_kind = "brk"
                next_t = self._brk_due[0][0]

            if self._rx_wire_queue and self._rx_wire_queue[0].end_ns <= now:
                t_rx = self._rx_wire_queue[0].end_ns
                if next_t is None or t_rx < next_t:
                    next_kind = "rx"
                    next_t = t_rx

            if self._rto_deadline_ns is not None and self._rto_deadline_ns <= now:
                if next_t is None or self._rto_deadline_ns < next_t:
                    next_kind = "rto"
                    next_t = self._rto_deadline_ns

            if next_kind is None or next_t is None:
                break

            if next_kind == "tx":
                self._complete_tx(next_t)
            elif next_kind == "cts":
                self._update_msr_inputs(next_t)
            elif next_kind == "brk":
                self._brk_due.pop(0)
                if self.urrst and self.divisor > 0 and self.loopback_en:
                    # One zero character with BI, FE and DR; PE stays clear (measured with
                    # even parity only). A longer break does not add characters.
                    self._deliver_rx_entry(_RxEntry(0, fe=True, bi=True), next_t)
            elif next_kind == "thre":
                self._thre_int_at_ns = None
                self._thre_int_pending = True
            elif next_kind == "txrx":
                self._tx_rx_early_ns = None
                # Decided here, also when nothing is received: no second try at the last stop bit.
                self._tx_rx_delivered = True
                if (self.urrst and self.divisor > 0 and self._tx_byte is not None
                        and not self._tx_masked):
                    self._deliver_rx_entry(_RxEntry(self._tx_byte & self.data_mask), next_t)
            elif next_kind == "rx":
                frame = self._rx_wire_queue.pop(0)
                if self.urrst and self.divisor > 0 and not self.loopback_en:
                    self._deliver_rx_entry(frame.entry, frame.end_ns)
            elif next_kind == "rto":
                self._rto_deadline_ns = None
                if self.fifo_en and self._rx_fifo:
                    self._rto_pending = True

        self._notify_irq_if_changed()

    def _maybe_start_tx(self, now: Fraction) -> None:
        if self._tx_active or not self._tx_fifo or not self.utrst or self.divisor == 0:
            return
        self._tx_byte = self._tx_fifo.pop(0)
        self._tx_active = True
        self._tx_start_ns = now
        self._tx_done_ns = now + self._tx_frame_duration_ns()
        self._tx_loopback = self.loopback_en
        self._tx_rx_delivered = False
        self._tx_rx_early_ns = None
        self._tx_rx_end_ns = now + self._rx_frame_duration_ns()
        self._tx_masked = self._tx_loopback and bool(self.lcr & _LCR_BC)
        if self._tx_loopback:
            seen = self._tx_rx_end_ns if self.rx_at_first_stop_bit else self._tx_done_ns
            seen -= self.dr_early_ticks * self._tick_ns()
            if seen < self._tx_done_ns:
                self._tx_rx_early_ns = seen
        if not self._tx_fifo:
            if self.thre_delay_ticks:
                self._thre_int_pending = False
                self._thre_int_at_ns = now + self.thre_delay_ticks * self._tick_ns()
            else:
                self._thre_int_pending = True

    def _complete_tx(self, t_done: Fraction) -> None:
        tx_byte = self._tx_byte
        tx_start = self._tx_start_ns
        loopback = self._tx_loopback
        delivered = self._tx_rx_delivered or self._tx_masked
        self._tx_rx_delivered = False
        self._tx_rx_end_ns = None
        self._tx_masked = False
        self._tx_rx_early_ns = None
        self._tx_active = False
        self._tx_byte = None
        self._tx_start_ns = None
        self._tx_done_ns = None
        self._tx_loopback = False

        if tx_byte is not None:
            if loopback:
                if self.urrst and self.divisor > 0 and not delivered:
                    self._deliver_rx_entry(_RxEntry(tx_byte & self.data_mask), t_done)
            else:
                self.tx_history.append({
                    "byte": tx_byte,
                    "start_ns": tx_start,
                    "timestamp_ns": t_done,
                })

        self._maybe_start_tx(t_done)

    def _deliver_rx_entry(self, entry: _RxEntry, now: Fraction) -> None:
        if not self.fifo_en:
            # Non-FIFO mode (Table 14-10871 OE): unread RBR is overwritten and OE set.
            if self._rx_fifo:
                self._lsr_oe = True
                self._rx_fifo[0] = entry
            else:
                self._rx_fifo.append(entry)
            self._rto_pending = False
            self._rto_deadline_ns = None
            return

        # FIFO mode (Table 14-10871 OE): full 16-byte FIFO sets OE and drops new char.
        if len(self._rx_fifo) >= _FIFO_DEPTH:
            self._lsr_oe = True
        else:
            self._rx_fifo.append(entry)
        # Table 6-121: new character arrival clears RTOINT and restarts timer.
        self._rto_pending = False
        self._rto_deadline_ns = (
            now + self._rto_duration_ns() if self.divisor > 0 else None
        )

    # ------------------------------------------------------------------
    # Interrupt evaluation (SPRUIM2J Table 6-120, Table 6-121)
    # ------------------------------------------------------------------

    def _rda_active(self) -> bool:
        if not self._rx_fifo:
            return False
        if not self.fifo_en:
            return True
        return len(self._rx_fifo) >= _RX_TRIGGERS[self.rx_trigger_code]

    def _active_irq(self) -> tuple[bool, int]:
        head_err = bool(self._rx_fifo and self._rx_fifo[0].has_error())
        if (self.ier & _IER_ELSI) and (self._lsr_oe or head_err):
            return (True, _INTID_RLS)
        if self.ier & _IER_ERBI:
            if self._rda_active():
                return (True, _INTID_RDA)
            if self.fifo_en and self._rto_pending and self._rx_fifo:
                return (True, _INTID_RTO)
        if (self.ier & _IER_ETBEI) and self._thre_int_pending and not self._tx_fifo:
            return (True, _INTID_THRE)
        if self.ier & _IER_EDSSI:
            # Table 14-10874: DCTS generates an interrupt only when autoflow is disabled.
            modem_mask = 0x0E if (self.mcr & _MCR_AFE) else 0x0F
            if self._msr_deltas & modem_mask:
                return (True, _INTID_MODEM)
        return (False, _INTID_NONE)

    @property
    def irq_pending(self) -> bool:
        """True when an enabled UART0 interrupt is currently active."""
        self.sync()
        return self._active_irq()[0]

    def _notify_irq_if_changed(self) -> None:
        state = self._active_irq()
        if state != self._last_irq_state:
            self._last_irq_state = state
            if self.on_interrupt is not None:
                self.on_interrupt(*state)

    # ------------------------------------------------------------------
    # Harness API (RX injection & TX capture)
    # ------------------------------------------------------------------

    def inject_rx(
        self,
        data: int | bytes | bytearray | Iterable[int],
        *,
        parity_error: bool = False,
        framing_error: bool = False,
        break_error: bool = False,
    ) -> None:
        """Queue one or more received bytes onto UART0_RXD at simulated wire speed."""
        self.sync()
        if isinstance(data, int):
            items = [data]
        else:
            items = list(data)

        if self.loopback_en or not self.urrst or self.divisor == 0:
            return

        now = self._now_ns()
        frame_ns = self._rx_frame_duration_ns()
        pe = bool(parity_error) and bool(self.lcr & _LCR_PEN)
        fe = bool(framing_error)
        bi = bool(break_error)
        mask = self.data_mask

        for raw in items:
            start_ns = max(now, self._rx_wire_free_ns)
            end_ns = start_ns + frame_ns
            self._rx_wire_free_ns = end_ns
            self._rx_wire_queue.append(
                _RxWireFrame(_RxEntry(raw & mask, pe=pe, fe=fe, bi=bi), end_ns)
            )

    def read_tx(self, *, clear: bool = False) -> list[dict]:
        """Return completed external TX bytes with simulated timestamps."""
        self.sync()
        out = [dict(entry) for entry in self.tx_history]
        if clear:
            self.tx_history.clear()
        return out

    # ------------------------------------------------------------------
    # Register read/write (SPRUIM2J §§14.3.6.1.9-24)
    # ------------------------------------------------------------------

    def _compute_lsr(self) -> int:
        head = self._rx_fifo[0] if self._rx_fifo else None
        lsr = 0
        if self._rx_fifo:
            lsr |= _LSR_DR
        if self._lsr_oe:
            lsr |= _LSR_OE
        if head is not None:
            if head.pe:
                lsr |= _LSR_PE
            if head.fe:
                lsr |= _LSR_FE
            if head.bi:
                lsr |= _LSR_BI
        if not self._tx_fifo and self._thre_int_at_ns is None:
            lsr |= _LSR_THRE
            if not self._tx_active:
                lsr |= _LSR_TEMT
        if any(e.has_error() for e in self._rx_fifo):
            lsr |= _LSR_RXFIFOE
        return lsr

    def _rts_for_cts(self, now: Fraction) -> int:
        """RTS level at the CTS input: the MCR bit, trailing by the CTS lag.

        One edge per call: sync() steps through the edges in time order."""
        if self._rts_edges and self._rts_edges[0][1] <= now:
            self._rts_seen = self._rts_edges.pop(0)[0]
        return self._rts_seen

    def _update_msr_inputs(self, at: Fraction | None = None) -> None:
        now = self._now_ns() if at is None else at
        if self.loopback_en:
            # Table 14-10874: MSR[7]=OUT2(bit3), [6]=OUT1(bit2), [5]=DTR(bit0), [4]=RTS(bit1)
            rts = 1 if self.mcr & _MCR_RTS else 0
            if self._cts_lag_ns:
                target = self._rts_edges[-1][0] if self._rts_edges else self._rts_seen
                if rts != target:
                    self._rts_edges.append((rts, now + self._cts_lag_ns))
                rts = self._rts_for_cts(now)
            cur = (
                ((1 if self.mcr & _MCR_OUT2 else 0) << 3)
                | ((1 if self.mcr & _MCR_OUT1 else 0) << 2)
                | ((1 if self.mcr & _MCR_DTR else 0) << 1)
                | rts
            )
        else:
            cur = 0
            self._rts_seen = 0
            self._rts_edges.clear()
        changed = cur ^ self._msr_prev_inputs
        # DCTS (0), DDSR (1), DCD (3) track any edge; TERI (2) sets on RI input
        # low->high, which is a 1->0 edge of MSR.RI (complement of input, Table 14-10874).
        self._msr_deltas |= changed & 0xB
        if (changed & 0x4) and not (cur & 0x4):
            self._msr_deltas |= 0x4
        self._msr_prev_inputs = cur

    def read32(self, offset: int) -> int:
        self.sync()
        dlab = bool(self.lcr & _LCR_DLAB)
        now = self._now_ns()

        if offset == REG_RBR_THR_DLL:
            if dlab:
                return self.dll
            if not self._rx_fifo:
                return 0
            entry = self._rx_fifo.pop(0)
            self._rto_pending = False
            self._rto_deadline_ns = (
                now + self._rto_duration_ns()
                if (self.fifo_en and self._rx_fifo and self.divisor > 0)
                else None
            )
            self._notify_irq_if_changed()
            return entry.data

        if offset == REG_IER_DLH:
            return self.dlh if dlab else self.ier

        if offset == REG_IIR_FCR:
            pending, intid = self._active_irq()
            ipend = 0 if pending else 1
            fifoen_bits = 0xC0 if self.fifo_en else 0x00
            if pending and intid == _INTID_THRE:
                self._thre_int_pending = False
                self._notify_irq_if_changed()
            return fifoen_bits | (intid << 1) | ipend

        if offset == REG_LCR:
            return self.lcr

        if offset == REG_MCR:
            return self.mcr

        if offset == REG_LSR:
            val = self._compute_lsr()
            if self._lsr_oe:
                self._lsr_oe = False
                self._notify_irq_if_changed()
            return val

        if offset == REG_MSR:
            self._update_msr_inputs()
            deltas = self._msr_deltas
            val = (self._msr_prev_inputs << 4) | deltas
            if deltas:
                self._msr_deltas = 0
                self._notify_irq_if_changed()
            return val

        if offset == REG_SCR:
            return self.scr

        if offset == REG_DLL:
            return self.dll

        if offset == REG_DLH:
            return self.dlh

        if offset == REG_REVID1:
            return REVID1_RESET

        if offset == REG_REVID2:
            return REVID2_RESET

        if offset == REG_PWREMU_MGMT:
            return (self.pwremu_mgmt & _PWR_WRITABLE) | _PWR_RES1

        if offset == REG_MDR:
            return self.mdr

        return 0

    def write32(self, offset: int, value: int) -> None:
        self.sync()
        value &= 0xFFFFFFFF
        byte0 = value & 0xFF
        dlab = bool(self.lcr & _LCR_DLAB)
        now = self._now_ns()

        if offset == REG_RBR_THR_DLL:
            if dlab:
                self.dll = byte0
                self._maybe_start_tx(now)
            elif self.utrst:
                data = byte0 & self.data_mask
                self._thre_int_pending = False
                self._thre_int_at_ns = None
                if self.fifo_en:
                    if len(self._tx_fifo) < _FIFO_DEPTH:
                        self._tx_fifo.append(data)
                else:
                    if not self._tx_fifo:
                        self._tx_fifo.append(data)
                    else:
                        self._tx_fifo[0] = data
                self._maybe_start_tx(now)

        elif offset == REG_IER_DLH:
            if dlab:
                self.dlh = byte0
                self._maybe_start_tx(now)
            else:
                old_etbei = bool(self.ier & _IER_ETBEI)
                self.ier = byte0 & _IER_MASK
                if (not old_etbei and (self.ier & _IER_ETBEI) and not self._tx_fifo
                        and self._thre_int_at_ns is None):
                    # With a THR write still on its way the interrupt comes at its own time.
                    self._thre_int_pending = True

        elif offset == REG_IIR_FCR:
            new_fifo = bool(byte0 & _FCR_FIFOEN)
            if new_fifo != self.fifo_en:
                self.fifo_en = new_fifo
                self._tx_fifo.clear()
                self._rx_fifo.clear()
                self._rto_pending = False
                self._rto_deadline_ns = None
                self._thre_int_at_ns = None
                self._thre_int_pending = True
            if self.fifo_en:
                self.dma_mode1 = bool(byte0 & _FCR_DMAMODE1)
                self.rx_trigger_code = (byte0 >> 6) & 0x3
                if byte0 & _FCR_RXCLR:
                    self._rx_fifo.clear()
                    self._rto_pending = False
                    self._rto_deadline_ns = None
                if byte0 & _FCR_TXCLR:
                    self._tx_fifo.clear()
                    self._thre_int_at_ns = None
                    self._thre_int_pending = True

        elif offset == REG_LCR:
            old_lcr = self.lcr
            self.lcr = byte0
            if (byte0 & _LCR_BC and self._tx_loopback and self._tx_rx_end_ns is not None
                    and now < self._tx_rx_end_ns):
                self._tx_masked = True
            if not byte0 & _LCR_BC:
                if self._brk_due and now < self._brk_due[-1][1]:
                    self._brk_due.pop()
            elif (not old_lcr & _LCR_BC and self.loopback_en and self.urrst
                    and self.divisor > 0):
                # In loopback the break holds TX low; the receiver reports it after one
                # character time (start, data, parity and stop bit all low).
                end = now + self._rx_frame_duration_ns()
                at = end - self.break_early_ticks * self._tick_ns()
                # The stop bit is sampled in its middle. With the measured report time the
                # break only has to last that long; without it, until the report (as before).
                sure = min(at, end - self._bit_time_ns() / 2) if self.break_early_ticks else at
                self._brk_due.append((at, sure))

        elif offset == REG_MCR:
            self.mcr = byte0 & _MCR_MASK
            if not self.loopback_en:
                self._brk_due.clear()
            self._update_msr_inputs()

        elif offset == REG_SCR:
            self.scr = byte0

        elif offset == REG_DLL:
            self.dll = byte0
            self._maybe_start_tx(now)

        elif offset == REG_DLH:
            self.dlh = byte0
            self._maybe_start_tx(now)

        elif offset == REG_PWREMU_MGMT:
            old_utrst = self.utrst
            old_urrst = self.urrst
            self.pwremu_mgmt = (value & _PWR_WRITABLE) | _PWR_RES1
            if not self.utrst:
                self._tx_fifo.clear()
                self._tx_active = False
                self._tx_byte = None
                self._tx_start_ns = None
                self._tx_done_ns = None
                self._tx_loopback = False
                self._tx_rx_early_ns = None
                self._tx_rx_end_ns = None
                self._tx_masked = False
                self._thre_int_at_ns = None
                self._thre_int_pending = True
            elif not old_utrst and self.utrst:
                self._thre_int_pending = True
            if not self.urrst:
                self._rx_fifo.clear()
                self._rx_wire_queue.clear()
                self._brk_due.clear()       # the receiver starts over; a held break has no new edge
                self._rto_pending = False
                self._rto_deadline_ns = None
                self._lsr_oe = False
            elif not old_urrst and self.urrst:
                self._rx_wire_free_ns = now

        elif offset == REG_MDR:
            self.mdr = byte0 & _MDR_OSM_SEL

        self._notify_irq_if_changed()

    # ------------------------------------------------------------------
    # Byte-addressed MemoryBus adapter
    # ------------------------------------------------------------------

    def read(self, offset: int, length: int) -> bytes:
        self.sync()  # also when no register below is read through read32()
        words: dict[int, int] = {}
        out = bytearray()
        for i in range(length):
            byte_off = offset + i
            w = byte_off & ~3
            if w not in words:
                # Read side effects (RBR pop, IIR THRE clear, LSR OE clear, MSR
                # delta clear) occur only when byte lane 0 is part of the access.
                if w < offset and w in _SIDE_EFFECT_READ_REGS:
                    words[w] = 0
                else:
                    words[w] = self.read32(w)
            out.append((words[w] >> ((byte_off & 3) * 8)) & 0xFF)
        return bytes(out)

    def write(self, offset: int, data: bytes) -> None:
        words: dict[int, dict[int, int]] = {}
        for i, b in enumerate(data):
            byte_off = offset + i
            words.setdefault(byte_off & ~3, {})[byte_off & 3] = b
        for w, parts in words.items():
            if w == REG_PWREMU_MGMT:
                cur = self.read32(w) if len(parts) < 4 else 0
                val = sum(parts.get(k, (cur >> (8 * k)) & 0xFF) << (8 * k) for k in range(4))
                self.write32(w, val)
            elif 0 in parts:
                # All other writable fields occupy byte 0 only; avoid reading
                # side-effecting registers (RBR/IIR) on partial writes.
                self.write32(w, parts[0])

    # ------------------------------------------------------------------
    # Snapshot / restore for step-back
    # ------------------------------------------------------------------

    def snapshot(self) -> dict:
        return {
            "ier": self.ier,
            "lcr": self.lcr,
            "mcr": self.mcr,
            "scr": self.scr,
            "dll": self.dll,
            "dlh": self.dlh,
            "pwremu_mgmt": self.pwremu_mgmt,
            "mdr": self.mdr,
            "fifo_en": self.fifo_en,
            "rx_trigger_code": self.rx_trigger_code,
            "dma_mode1": self.dma_mode1,
            "tx_fifo": list(self._tx_fifo),
            "tx_active": self._tx_active,
            "tx_byte": self._tx_byte,
            "tx_start_ns": self._tx_start_ns,
            "tx_done_ns": self._tx_done_ns,
            "tx_loopback": self._tx_loopback,
            "tx_rx_early_ns": self._tx_rx_early_ns,
            "tx_rx_delivered": self._tx_rx_delivered,
            "tx_rx_end_ns": self._tx_rx_end_ns,
            "tx_masked": self._tx_masked,
            "rx_fifo": list(self._rx_fifo),
            "rx_wire_queue": list(self._rx_wire_queue),
            "rx_wire_free_ns": self._rx_wire_free_ns,
            "lsr_oe": self._lsr_oe,
            "rto_pending": self._rto_pending,
            "rto_deadline_ns": self._rto_deadline_ns,
            "thre_int_pending": self._thre_int_pending,
            "thre_int_at_ns": self._thre_int_at_ns,
            "msr_prev_inputs": self._msr_prev_inputs,
            "msr_deltas": self._msr_deltas,
            "rts_seen": self._rts_seen,
            "rts_edges": list(self._rts_edges),
            "brk_due": list(self._brk_due),
            "tx_history": [dict(e) for e in self.tx_history],
            "last_irq_state": self._last_irq_state,
            "standalone_ns": self._standalone_ns,
        }

    def restore(self, snap: dict) -> None:
        self.ier = snap["ier"]
        self.lcr = snap["lcr"]
        self.mcr = snap["mcr"]
        self.scr = snap["scr"]
        self.dll = snap["dll"]
        self.dlh = snap["dlh"]
        self.pwremu_mgmt = snap["pwremu_mgmt"]
        self.mdr = snap["mdr"]
        self.fifo_en = snap["fifo_en"]
        self.rx_trigger_code = snap["rx_trigger_code"]
        self.dma_mode1 = snap["dma_mode1"]
        self._tx_fifo = list(snap["tx_fifo"])
        self._tx_active = snap["tx_active"]
        self._tx_byte = snap["tx_byte"]
        self._tx_start_ns = snap["tx_start_ns"]
        self._tx_done_ns = snap["tx_done_ns"]
        self._tx_loopback = snap["tx_loopback"]
        self._tx_rx_early_ns = snap.get("tx_rx_early_ns")
        self._tx_rx_delivered = snap.get("tx_rx_delivered", False)
        self._tx_rx_end_ns = snap.get("tx_rx_end_ns")
        self._tx_masked = snap.get("tx_masked", False)
        self._rx_fifo = list(snap["rx_fifo"])
        self._rx_wire_queue = list(snap["rx_wire_queue"])
        self._rx_wire_free_ns = snap["rx_wire_free_ns"]
        self._lsr_oe = snap["lsr_oe"]
        self._rto_pending = snap["rto_pending"]
        self._rto_deadline_ns = snap["rto_deadline_ns"]
        self._thre_int_pending = snap["thre_int_pending"]
        self._thre_int_at_ns = snap.get("thre_int_at_ns")
        self._msr_prev_inputs = snap["msr_prev_inputs"]
        self._msr_deltas = snap["msr_deltas"]
        self._rts_seen = snap.get("rts_seen", 0)
        self._rts_edges = list(snap.get("rts_edges", []))
        self._brk_due = list(snap.get("brk_due", []))
        self.tx_history = [dict(e) for e in snap["tx_history"]]
        self._last_irq_state = snap["last_irq_state"]
        self._standalone_ns = snap["standalone_ns"]
