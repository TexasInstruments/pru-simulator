# ICSS Hardware UART0

Technical note for `perif/uart.py` (hardware UART0 at PRU-local `0x00028000`,
constant `c7`). It states what is modelled, the TRM sources used, assumptions
where the TRM is silent or contradictory, and what is intentionally left out.

## Sources

* AM64x/AM243x TRM, SPRUIM2J (April 2026):
  * §6.4.8 "PRU_ICSSG UART Module" (PDF pp. 665–678): protocol, frame format,
    baud clock generation, 16× / 13× oversampling, Table 6-118 / Table 6-119
    (192 MHz functional clock), software reset (`UTRST`, `URRST`), interrupts
    (Table 6-120, Table 6-121), character timeout (Table 6-122), loopback.
  * §§14.3.6.1.9–24 (Table 14-10853): UART register map (`RBR`/`THR`, `IER`,
    `IIR`/`FCR`, `LCR`, `MCR`, `LSR`, `MSR`, `SCR`, `DLL`, `DLH`, `REVID1`,
    `REVID2`, `PWREMU_MGMT`, `MDR`) and reset values.
* AM261x TRM, SPRUJB6B (May 2025):
  * §7.3.8 "PRU-ICSS UART Module" (PDF pp. 417–430): functional behaviour and
    192 MHz `PRU_ICSS_UART_CLK` match SPRUIM2J §6.4.8.

## Availability

Mapped at PRU-local `0x00028000..0x0002803F` (64 bytes, constant `c7`) on every
target (`AM243x`, `AM64x`, `AM261x`, `AM263x`, `AM62x`), gated by
`DeviceCapabilities.uart`. Reset via `Simulator.hard_reset()` (and
`IepTimer.hardware_reset()`), and preserved across UI step-back snapshots.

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
    (`INTID=6`, 4 character times per Table 6-122) > `THREINT` (`INTID=1`).
  * `IIR.IPEND` is `0` when an enabled interrupt is pending and `1` otherwise.
  * Reading `IIR` clears a pending `THREINT` when `THREINT` is reported, leaving
    `LSR.THRE` intact.
  * **INTC routing is not connected yet.** `IcssUart0` exposes `IIR`/`IER`,
    `uart.irq_pending`, and the `uart.on_interrupt(pending, intid)` callback hook.
* **Resets (`PWREMU_MGMT`):** `UTRST = 0` resets and disables the transmitter
  state machine; `URRST = 0` resets and disables the receiver state machine
  (clearing `RTOINT` and error flags) while keeping configuration registers intact.
  Reserved bit 1 always reads `1` (reset `0x0002`).
* **Loopback (`MCR.LOOP`):** connects TSR output to RSR input at baud timing,
  disconnects external `UART0_RXD`, suppresses external TX output, and loops
  `MCR[3:0]` back into `MSR[7:4]` (updating `MSR[3:0]` deltas).

## Clocking and Timing

* The UART functional clock defaults to `192 MHz` (`[device] uart_clock_mhz`,
  shared with the Peripheral Interface).
* `bit_time = oversample * divisor / uart_clock_hz`, where `oversample` is `16`
  (`MDR.OSM_SEL = 0`) or `13` (`MDR.OSM_SEL = 1`) and `divisor = (DLH << 8) | DLL`.
  When `divisor = 0`, BCLK does not run (TRM §6.4.8.3.9.1).
* Both TX and RX advance by exact rational simulated nanoseconds (`iep.now_ns`),
  independent of instruction count or PRU core clock frequency.

## Simulator Harness API

Distinct from the bit-banged GPI helper `Simulator.uart_inject`:

* `Simulator.hw_uart_inject_rx(data, *, parity_error=False, framing_error=False, break_error=False)`:
  queues one or more bytes on `UART0_RXD` at the configured baud rate.
* `Simulator.hw_uart_read_tx(*, clear=False)`:
  returns completed external TX frames as `[{"byte": int, "start_ns": Fraction, "timestamp_ns": Fraction}, ...]`.

## Assumptions and Deliberately Unmodelled Features

* **`REVID1` reset value:** SPRUIM2J §14.3.6.1.19 header gives `44141102h` while
  Figure 14-3602 / Table 14-10886 show `11020002h`. The model returns `0x44141102`
  from the register header.
* **`FCR.FIFOEN` gating:** `RXFITL`, `RXCLR`, `TXCLR`, and `DMAMODE1` apply when
  `FIFOEN = 1` in the same write or already set; writing `FIFOEN = 0` disables
  FIFO mode and clears both FIFOs.
* **`PWREMU_MGMT` reset state:** writes to `THR` while `UTRST = 0` are ignored;
  external RX injections while `URRST = 0` or `divisor = 0` are ignored.
* **Parity error injection:** `parity_error=True` sets `LSR.PE` only when
  `LCR.PEN = 1` (parity checking enabled).
* **Deliberately not modelled:** bit-level `UART0_TXD` / `UART0_RXD` pin
  waveforms, INTC interrupt routing, DMA events (`URXEVT` / `UTXEVT`),
  hardware CTS/RTS autoflow handshaking, `PWREMU_MGMT.FREE` emulation suspend
  gating, and the two wait states on `DLL`/`DLH` writes.
