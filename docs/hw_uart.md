# ICSS Hardware UART0

Technical note for `perif/uart.py` (hardware UART0 at PRU-local `0x00028000`,
constant `c7`). It states what is modelled, the TRM sources used, assumptions
where the TRM is silent or contradictory, and what is intentionally left out.

## Sources

* AM64x/AM243x TRM, SPRUIM2J (April 2026):
  * §6.4.8 "PRU_ICSSG UART Module" (PDF pp. 665–678): protocol, frame format
    (Table 6-116, Table 6-117), baud clock generation, 16× / 13× oversampling,
    192 MHz `ICSSGn_UART_CLK` (Table 6-55, Table 6-82, Table 6-118, Table 6-119),
    software reset (`UTRST`, `URRST`), interrupts (Table 6-120, Table 6-121),
    character timeout (Table 6-122), loopback.
  * §§14.3.6.1.9–24 (Table 14-10853): UART register map (`RBR`/`THR`, `IER`,
    `IIR`/`FCR`, `LCR`, `MCR`, `LSR`, `MSR`, `SCR`, `DLL`, `DLH`, `REVID1`,
    `REVID2`, `PWREMU_MGMT`, `MDR`) and reset values.
* AM261x TRM, SPRUJB6B (May 2025):
  * §7.3.8 "PRU-ICSS UART Module" (PDF pp. 417–430): functional behaviour,
    `0x00028000` local address (Table 7-38), `c7` constant entry (Table 7-40),
    192 MHz `PRU_ICSS_UART_CLK` (Table 7-58), interrupts (Table 7-73), and
    character timeout bit counts (Table 7-75).

## Availability

Mapped at PRU-local `0x00028000..0x0002803F` (64 bytes, constant `c7`), gated
by `DeviceCapabilities.uart`. Per-target confirmation:

* **AM243x, AM64x (ICSSG):** confirmed from SPRUIM2J.
* **AM261x (ICSSM):** functional behaviour, `0x28000` (`c7`), and `192 MHz`
  clock confirmed from SPRUJB6B (Table 7-38, Table 7-40, Table 7-58); register
  layout and reset values follow the shared TL16C550-compatible ICSS UART
  register set in SPRUIM2J (§§14.3.6.1.9–24). Offset `0x2C` (`REVID2` in
  SPRUIM2J, reset `0`) reads `0`.
* **AM263x (ICSSM):** inferred from AM261x (`SPRUJB6B`) via ICSSM equivalence
  (`core/device_capabilities.py`); no AM263x TRM was reviewed.
* **AM62x:** assumed equal to AM261x (`core/device_capabilities.py`), not
  verified on hardware or AM62x TRM.

Reset via `Simulator.hard_reset()` (and `IepTimer.hardware_reset()`).
`Simulator.load()` does **not** reset the UART (and `core.reset()` only rebases
that core's timeline). UART state is preserved across UI step-back snapshots and
`copy.deepcopy(Simulator)`.

## Registers and Behaviour

* **Shared offsets (`LCR.DLAB`) and dedicated latches:**
  * `0x00`: `RBR` (read) / `THR` (write) when `LCR.DLAB = 0`; `DLL` (R/W) when `DLAB = 1`.
  * `0x04`: `IER` (R/W) when `LCR.DLAB = 0`; `DLH` (R/W) when `DLAB = 1`.
  * `0x08`: `IIR` (read) / `FCR` (write).
  * `0x20` (`DLL`) and `0x24` (`DLH`) are always directly accessible regardless of `DLAB`.
  * `0x0C` (`LCR`), `0x10` (`MCR`), `0x14` (`LSR`), `0x18` (`MSR`), `0x1C` (`SCR`),
    `0x28` (`REVID1`), `0x2C` (`REVID2`), `0x30` (`PWREMU_MGMT`), `0x34` (`MDR`).
* **FIFO and non-FIFO modes (`FCR`):**
  * Power-on default is non-FIFO mode (`FCR.FIFOEN = 0`). Enabling `FIFOEN`
    activates 16-byte TX and RX FIFOs (`IIR[7:6] = 0b11`) and applies
    `RXFITL` trigger levels (`1, 4, 8, 14` bytes), `RXCLR`, and `TXCLR`.
  * Changing `FIFOEN` clears both FIFOs.
* **Frame format (`LCR`):** 5–8 data bits (`WLS`), 1 / 1.5 / 2 stop bits (`STB`,
  receiver clocks 1 stop bit), and odd / even / stick parity (`PEN`, `EPS`, `SP`).
* **Line status (`LSR`, reset `0x60`):**
  * `DR`: set while at least one unread character is in RBR / RX FIFO.
  * `OE`: in non-FIFO mode, overwrites the unread RBR entry and sets `OE`; in
    FIFO mode, sets `OE` when a 17th byte completes in RSR while the 16-byte
    FIFO is full (the 17th byte is dropped). Cleared only by reading `LSR`.
  * `PE`, `FE`, `BI`: reflect the character in RBR or at the top of the RX FIFO
    and clear when that character is read (if the next entry has no error).
  * `RXFIFOE`: set whenever any entry in RBR / RX FIFO has `PE`, `FE`, or `BI`.
  * `THRE` and `TEMT`: reflect empty THR/TX FIFO and empty THR/TX FIFO + TSR.
* **Interrupts (`IER`, `IIR`, hook):**
  * Priority order: `RLSINT` (`INTID=3`) > `RDAINT` (`INTID=2`) / `RTOINT`
    (`INTID=6`, 4 character times per Table 6-122) > `THREINT` (`INTID=1`) >
    Modem Status (`INTID=0`, `IPEND=0`, cleared by reading `MSR`; `DCTS` is
    suppressed when `MCR.AFE=1` per Table 14-10874).
  * `IIR.IPEND` is `0` when an enabled interrupt is pending and `1` otherwise.
  * Reading `IIR` clears a pending `THREINT` when `THREINT` is reported, leaving
    `LSR.THRE` intact; reading `MSR` clears `MSR[3:0]` and any modem status
    interrupt.
  * Read side effects (`RBR` pop, `IIR` `THREINT` clear, `LSR.OE` clear, `MSR`
    delta clear) occur only when byte lane 0 is included in the access.
  * **INTC routing is not connected yet.** `IcssUart0` exposes `IIR`/`IER`,
    `uart.irq_pending`, and the `uart.on_interrupt(pending, intid)` callback hook.
* **Resets (`PWREMU_MGMT`):** `UTRST = 0` resets and disables the transmitter
  state machine; `URRST = 0` resets and disables the receiver state machine
  (clearing `RTOINT` and error flags) while keeping configuration registers intact.
  Reserved bit 1 always reads `1` (reset `0x0002`).
* **Loopback (`MCR.LOOP`):** connects TSR output to RSR input at baud timing,
  disconnects external `UART0_RXD`, suppresses external TX output, and loops
  `MCR[3:0]` back into `MSR[7:4]` (updating `MSR[3:0]` deltas; `TERI` sets when
  the `RI` input goes low-to-high, i.e. `MSR.RI` / `MCR.OUT1` falls `1 -> 0`).

## Clocking and Timing

* The UART functional clock defaults to `192 MHz` (`[device] uart_clock_mhz`,
  shared with the Peripheral Interface). Two LP-AM243 boards fit it: 8N1 minus 5N1
  (three bits, 48 baud ticks) is 6499 PRU cycles at divisor 104 on one board, where
  192 MHz gives 6500, and 239 to 258 at divisor 4 on the other (model 250). The time
  from the THR write to `DR` grows by 204.4 PRU cycles per divisor step on the first
  board and by 201.8 to 204.0 (mean 202.4) on the other; ten full bits would give
  208.3. Most of the difference is `DR` coming before the end of the stop bit
  (below), not the clock. A fit of the same kind on one LP-AM261 gave 166.2 MHz at a PRU clock of
  225 MHz; that is not explained and is not in the presets.
* **Loopback timing rules.** One baud tick is `divisor / uart_clock`, 1/16 of a bit.
  Each rule has a `[device]` key that applies on any target. The AM243x column is
  `config/memory_am243x.cfg`; without that preset the AM243x rules are off.

  | key | meaning | am261x | AM243x preset | other |
  |---|---|---|---|---|
  | `uart_rx_first_stop_bit` | `DR` belongs to the first stop bit, not the last | true | true | false |
  | `uart_thre_delay_ticks` | `LSR.THRE` and the THRE interrupt return this many ticks after the THR write moves to the shifter | 2 | 1.5 | 0 |
  | `uart_dr_early_ticks` | `DR` comes this many ticks before the end of that stop bit | 0 | 3.5 | 0 |
  | `uart_break_early_ticks` | the break is reported this many ticks before the end of the character time | 0 | 5.5 | 0 |
  | `uart_cts_lag_clocks` | `MSR.CTS` trails the other modem lines by this many UART clocks | 4 | 4 | 0 |

  **AM243x (ICSSG), two LP-AM243 boards at 250 MHz.** One board, measured by an
  outside user with one timed read per trial (divisor 104, 8N1, PRU cycles after the
  register write):

  | event | board | ticks | model |
  |---|---|---|---|
  | `LSR.THRE` back after the THR write | 136 to 266 | 1 to 2 after the write | 204 |
  | THRE interrupt | 140 to 269 | the same | 204 |
  | `DR` | 21124 to 21253 | 3 to 4 before the end of the frame | 21193 |
  | `TEMT` | 21669 to 21797 | 0 to 1 after the end of the frame | 21667 |
  | `BI` after setting `LCR.BC` | 20853 to 20985 | 5 to 6 before the end of the frame | 20922 |

  Each range is one tick wide, which is what a write landing anywhere between two
  baud ticks gives (inferred). The model has no such phase and uses the middle of the
  range; `TEMT` has no rule, so it is up to one tick early. THRE scales with the
  divisor: 3 to 9 cycles at divisor 4, 32 to 66 at 26. `BI` was timed at divisor 104
  only. `DR` was checked at divisors
  4, 8 and 104 in 8N1 and at 4 and 104 in 5N1 and 8E1. The other board gave the same
  first-stop-bit rule (8N2 minus 8N1 between -4 and +9 cycles at divisor 4), `IIR`
  after a THR write `0xC2, 0xC1, 0xC1, 0xC2, ...` at divisor 2, and `MSR` after
  `MCR = 0x1F` `0xEA`, then `0xF1`, which both boards show. The model reproduces
  those words.

  **AM261x (ICSSM), one LP-AM261 board.** THRE was measured at divisor 2 only, as 3 to
  5 UART clocks, which is 1.5 to 2.5 ticks; that it scales with the divisor there, and
  that `LSR.THRE` moves with the interrupt, is inferred from the AM243x. The CTS lag is
  3 to 5 UART clocks at divisor 2. `DR` and break times were not measured against the
  end of the frame, so those two keys stay 0.

  The CTS lag delays both edges, so a pulse shorter than the lag still reaches `CTS`
  (model choice, not measured). Not measured on any board: real pins, ICSSG1, AM64x,
  13x oversampling, FIFOs off for these times.
* **Register reads take longer on the board:** 15 PRU cycles for a UART
  register on an LP-AM243, 3 in the model (a write takes 2 in both). Loops that count
  polls at small divisors differ by that much.
* `bit_time = oversample * divisor / uart_clock_hz`, where `oversample` is `16`
  (`MDR.OSM_SEL = 0`) or `13` (`MDR.OSM_SEL = 1`) and `divisor = (DLH << 8) | DLL`.
  When `divisor = 0`, BCLK does not run (TRM §6.4.8.3.9.1).
* Both TX and RX advance by exact rational simulated nanoseconds (`iep.now_ns`),
  independent of instruction count or PRU core clock frequency. All cores share
  the single `iep.now_ns` timeline (the maximum core time seen), so a UART
  access by a lagging core is stamped with the shared IEP time rather than that
  core's local cycle count.

## Simulator Harness API

Distinct from the bit-banged GPI helper `Simulator.uart_inject`. Harness RX
injection must be called **after** the firmware or test configures the UART baud
divisor, line format, and `PWREMU_MGMT.URRST = 1`:

* `Simulator.hw_uart_inject_rx(data, *, parity_error=False, framing_error=False, break_error=False)`:
  queues one or more bytes on `UART0_RXD` at the configured baud rate. Silently
  drops bytes if `PWREMU_MGMT.URRST = 0`, `divisor = 0`, or `MCR.LOOP = 1`
  (external `UART0_RXD` is disconnected in loopback mode).
* `Simulator.hw_uart_read_tx(*, clear=False)`:
  returns completed external TX frames as `[{"byte": int, "start_ns": Fraction, "timestamp_ns": Fraction}, ...]`.

## Assumptions and Deliberately Unmodelled Features

* **`REVID1` reset value:** SPRUIM2J §14.3.6.1.19 header gives `44141102h` while
  Figure 14-3602 / Table 14-10886 show `11020002h`. The model returns
  `0x44141102`.
* **Modem status interrupt (`IER.EDSSI`, `MSR`):** SPRUIM2J §6.4.8.3.4 (Table
  6-120, Figure 6-67, Table 6-121), §14.3.6.1.11 (Table 14-10862 marking
  `INTID=0h` Reserved), and SPRUJB6B §7.3.8.3.4 omit priority-4 modem status
  from the ICSS interrupt summary tables, whereas SPRUIM2J §14.3.6.1.10
  (`IER.EDSSI`), §14.3.6.1.15 (`MSR` `DCD`/`TERI`/`DDSR`/`DCTS` and `AFE`
  gating), §6.4.8.3.7.2.2, and §6.4.8.3.7.3 (and SPRUJB6B §7.3.8.3.6.3)
  explicitly specify modem status interrupts and loopback testing. Following the
  TL16C550 / public SoC UART table (SPRUIM2J §12.1.5.4.5.1, SPRUJB6B
  §13.1.4.4.5.1), enabled `MSR[3:0]` deltas raise the lowest-priority interrupt
  (`INTID=0`, `IPEND=0`) and clear on reading `MSR`.
* **ICSSM `THR`/`FCR` bit positions:** SPRUJB6B §7.3.8.2.3.1 lists
  `UART_RBR_TBR[17-8] TBR_DATA`, whereas SPRUJB6B §7.3.8.3.6.1.2 states `THR`
  is mapped in `UART_RBR_TBR[7-0]`, matching SPRUIM2J §§14.3.6.1.22–23 where
  `THR` (`0x00`) and `FCR` (`0x08`) occupy bits `[7:0]`. Writes to `0x00` and
  `0x08` use bits `[7:0]`.
* **`FCR.FIFOEN` gating:** `RXFITL`, `RXCLR`, `TXCLR`, and `DMAMODE1` apply when
  `FIFOEN = 1` in the same write or already set; writing `FIFOEN = 0` disables
  FIFO mode and clears both FIFOs.
* **`PWREMU_MGMT` reset state and loopback RX:** writes to `THR` while
  `UTRST = 0` are ignored; external RX injections via `hw_uart_inject_rx()`
  while `URRST = 0`, `divisor = 0`, or `MCR.LOOP = 1` are silently ignored.
* **`MSR.TERI` edge polarity:** TRM Table 14-10874 defines `TERI` as the `RI`
  input changing low-to-high while `MSR.RI` is the complement of the `RI` input,
  so `TERI` sets on a `1 -> 0` transition of `MSR.RI` (`MCR.OUT1` in loopback).
* **Loopback break (`LCR.BC`):** with `MCR.LOOP = 1`, setting `LCR.BC` makes the
  receiver report one break after one character time (start, data, parity and
  stop bit; the 1-stop-bit receive frame), less `uart_break_early_ticks`: one entry with data `0`, `LSR.BI`,
  `LSR.FE` and `LSR.DR` set, `LSR.PE` clear. A longer break adds no further
  characters. The entry goes through the normal receive path, so FIFO on or off
  behaves as for any received character, and reading `RBR` removes it (the next
  `LSR` read gives `0x60` again). Setting `BC` outside loopback, or clearing it
  before the report, reports nothing. The exception is `uart_break_early_ticks`: with it
  set, holding `BC` to the middle of the stop bit is enough (9.5 bits at 8N1; an LP-AM243 needed 20446
  to 20576 PRU cycles at divisor 104, 9.5 bits are 20583 and the model takes that). The break itself needs no
  `[device]` key. An LP-AM243 gives the same words in 8N1 and 8E1. One AM261x (ICSSM) board: divisor 2 and 4, FIFO on and off, 8N1, 8E1 and 5N1, breaks of
  1500, 3000 and 8000 PRU cycles, `LSR` `0xF9`, `RBR` `0x00`, second `LSR`
  `0x60` every time. **Not measured:** odd or stick parity (the model leaves
  `PE` clear; a real receiver may set it), a break without loopback (nothing
  appears on the model's external TX history), a break shorter than a character,
  data sent in loopback while the break is held (the model drops a byte whose received
  frame overlaps the break, because the line is low), a receiver reset during a break
  (the model cancels the report and starts no new one until `BC` is set again),
  and whether the `LSR` read alone, without the `RBR` read, clears `BI` and `FE`
  (the measured order was `LSR`, `RBR`, `LSR`; the model clears them with the
  `RBR` read as before). Without `uart_break_early_ticks` the report comes one full
  character time after the write; on the AM261x that is an assumption, its samples
  were read at least three character times after the write.
* **Parity error injection:** `parity_error=True` sets `LSR.PE` only when
  `LCR.PEN = 1` (parity checking enabled).
* **`MSR` with loopback off:** the model reads `0`. An LP-AM243 with nothing wired to
  the modem pins reads `0xE0` (one board). Not modelled: the model has no modem pins.
* **Deliberately not modelled:** bit-level `UART0_TXD` / `UART0_RXD` pin
  waveforms, INTC interrupt routing, DMA events (`URXEVT` / `UTXEVT`),
  hardware CTS/RTS autoflow handshaking, `PWREMU_MGMT.FREE` emulation suspend
  gating, and the two wait states on `DLL`/`DLH` writes.
