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
  shared with the Peripheral Interface). On one LP-AM243 (PRU 250 MHz) the time
  from the THR write to `DR` grew by 201.8 to 204.0 PRU cycles per divisor step
  between divisors 2 and 8 (six passes, mean 202.4; the first run gave 202.0),
  where 192 MHz gives 208.8 in the model, 3 % more. The per-pass value moves by
  about one polling loop of the firmware that read it (the ends of the line move
  by 7 to 13 cycles from pass to pass). The three-bit
  frame-length step at divisor 4 (8N1 minus 5N1) was 239 to 258 cycles, mean
  250.7, and the model gives 252: that fits 192 MHz. The two readings do not give
  one clock (the slope alone would give 197.6 MHz). The AM243x preset keeps
  192 MHz and nothing is modelled from the slope. A fit of the same kind on one
  LP-AM261 gave 166.2 MHz at a PRU clock of 225 MHz; that is an AM261x figure
  and is not in the presets.
* Three loopback timing rules are on by default in the code for `target = am261x`
  and off for other targets; the AM243x preset `config/memory_am243x.cfg` switches
  them on with `[device]` lines (see below). Each has a `[device]` override that
  applies on any target:
  * `uart_rx_first_stop_bit` (boolean): the receiver sets `DR` at the first stop
    bit instead of the last.
  * `uart_thre_delay_clocks` (number, default `4` on am261x, `0` elsewhere): the
    THRE interrupt returns this many UART functional clocks after the THR write
    moves to the shifter, not at the write itself.
  * `uart_cts_lag_clocks` (number, default `4` on am261x, `0` elsewhere): in
    loopback, `MSR.CTS` trails the other modem status lines by this many UART
    functional clocks. Both edges are delayed, so a pulse shorter than the lag still
    reaches `CTS` (model choice, not measured).
  All three were first measured on one LP-AM261 (AM261x ICSSM). For the 4-clock
  values that measurement brackets the delay: 3 to 5 clocks all fit, and 4 is the
  midpoint, not a measured value.
  **AM243x (ICSSG), one LP-AM243 board:** the same three rules fit the words of
  a first run and of all six passes of a second run (two runs, one power-up
  each), with the same result in every pass. Loopback `DR` of an 8N2 frame came
  within 9 PRU cycles of the 8N1 time in every pass (8N2 minus 8N1 between -4 and
  +9 at divisor 4; the model without the rule is 84 cycles later). `IIR` after a
  THR write read `0xC2, 0xC1, 0xC1, 0xC2, ...` (one read late, as on the AM261x).
  `MSR` after `MCR = 0x1F` read `0xEA`, then `0xF1`. With the AM243x clocks (PRU
  250 MHz, UART 192 MHz) and the read spacing of the AM261x test (four cycles), the
  model reproduces the words for a THRE delay of 3 to 5 clocks and a CTS lag of 4
  to 6 clocks (checked in the model, not a bracket measured on the board); 4 lies
  inside both ranges and inside the AM261x range of 3 to 5, and is not separated
  from its neighbours. The AM243x preset therefore carries all three lines. The data come from
  one board; other AM243x or AM64x boards are not measured.
  **Not matched on either chip:** the time from the THR write to `TEMT` is later
  than the model gives (AM243x: `TEMT` 24 to 25 cycles after `DR` at divisor 4,
  model 13). No rule is modelled for it.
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
  stop bit; the 1-stop-bit receive frame): one entry with data `0`, `LSR.BI`,
  `LSR.FE` and `LSR.DR` set, `LSR.PE` clear. A longer break adds no further
  characters. The entry goes through the normal receive path, so FIFO on or off
  behaves as for any received character, and reading `RBR` removes it (the next
  `LSR` read gives `0x60` again). Setting `BC` outside loopback, or clearing it
  before the character time has passed, reports nothing. The rule applies to
  every target and has no `[device]` key. It was measured on one AM261x (ICSSM)
  board only: divisor 2 and 4, FIFO on and off, 8N1, 8E1 and 5N1, breaks of
  1500, 3000 and 8000 PRU cycles, `LSR` `0xF9`, `RBR` `0x00`, second `LSR`
  `0x60` every time. **Not measured:** odd or stick parity (the model leaves
  `PE` clear; a real receiver may set it), a break without loopback (nothing
  appears on the model's external TX history), a break shorter than a character,
  data sent in loopback while the break is held (the model drops a byte whose received
  frame overlaps the break, because the line is low), a receiver reset during a break
  (the model cancels the report and starts no new one until `BC` is set again),
  and whether the `LSR` read alone, without the `RBR` read, clears `BI` and `FE`
  (the measured order was `LSR`, `RBR`, `LSR`; the model clears them with the
  `RBR` read as before). The timing of the report (one character time after the
  write) is the physical assumption, not a measured value; the board samples were
  read at least three character times after the write.
* **Parity error injection:** `parity_error=True` sets `LSR.PE` only when
  `LCR.PEN = 1` (parity checking enabled).
* **Deliberately not modelled:** bit-level `UART0_TXD` / `UART0_RXD` pin
  waveforms, INTC interrupt routing, DMA events (`URXEVT` / `UTXEVT`),
  hardware CTS/RTS autoflow handshaking, `PWREMU_MGMT.FREE` emulation suspend
  gating, and the two wait states on `DLL`/`DLH` writes.
