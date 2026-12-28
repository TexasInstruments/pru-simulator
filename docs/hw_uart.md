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
* TI MCU+ SDK header `cslr_icss_m.h` (`CSL_ICSS_M_PR1_ICSS_UART_SLV_*`):
  * Confirms ICSSM UART base `0x00028000`, register offsets `0x00`–`0x34`,
    field masks/shifts, `PID` (`REVID1`) reset `0x44141102`, and register reset
    values (`INT_FIFO = 0x01`, `LSR1 = 0x60`, `PWR = 0x02`, others `0x00`).

## Availability

Mapped at PRU-local `0x00028000..0x0002803F` (64 bytes, constant `c7`), gated
by `DeviceCapabilities.uart`. Per-target confirmation:

* **AM243x, AM64x (ICSSG):** confirmed from SPRUIM2J.
* **AM261x (ICSSM):** functional behaviour, `0x28000` (`c7`), and `192 MHz`
  clock confirmed from SPRUJB6B (Table 7-38, Table 7-40, Table 7-58); offsets,
  fields, `PID` (`REVID1`) reset `0x44141102`, and reset values confirmed from
  TI MCU+ SDK header `cslr_icss_m.h` (`UART_SLV`). Offset `0x2C` (`REVID2` in
  SPRUIM2J, reset `0`) is reserved (`Resv_48[4]`) in `cslr_icss_m.h` and reads `0`.
* **AM263x (ICSSM):** inferred from AM261x (`SPRUJB6B` + `cslr_icss_m.h`) via
  ICSSM equivalence (`core/device_capabilities.py`); no AM263x TRM was reviewed.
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
  `MCR[3:0]` back into `MSR[7:4]` (updating `MSR[3:0]` deltas; `TERI` sets when
  the `RI` input goes low-to-high, i.e. `MSR.RI` / `MCR.OUT1` falls `1 -> 0`).

## Clocking and Timing

* The UART functional clock defaults to `192 MHz` (`[device] uart_clock_mhz`,
  shared with the Peripheral Interface).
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
  Figure 14-3602 / Table 14-10886 show `11020002h`. TI MCU+ SDK header
  `cslr_icss_m.h` (`PID_RESETVAL`) also gives `44141102h`. The model returns
  `0x44141102`.
* **ICSSM `THR`/`FCR` bit positions:** TI MCU+ SDK header `cslr_icss_m.h` (and
  SPRUJB6B §7.3.8.2.3.1) list `RBR_TBR_TBR_DATA` at `[17:8]` and
  `INT_FIFO_FCR_*` at `[15:8]` because TI's header merges read-only (`RBR`/`IIR`)
  and write-only (`THR`/`FCR`) aliases at offsets `0x00` and `0x08` into one
  struct field list. SPRUJB6B §§7.3.8.3.4–7.3.8.3.6.1.2 also state `THR` sits
  in `UART_RBR_TBR[7-0]`, so writes to `0x00` and `0x08` use bits `[7:0]`,
  matching SPRUIM2J.
* **`FCR.FIFOEN` gating:** `RXFITL`, `RXCLR`, `TXCLR`, and `DMAMODE1` apply when
  `FIFOEN = 1` in the same write or already set; writing `FIFOEN = 0` disables
  FIFO mode and clears both FIFOs.
* **`PWREMU_MGMT` reset state and loopback RX:** writes to `THR` while
  `UTRST = 0` are ignored; external RX injections via `hw_uart_inject_rx()`
  while `URRST = 0`, `divisor = 0`, or `MCR.LOOP = 1` are silently ignored.
* **`MSR.TERI` edge polarity:** TRM Table 14-10874 defines `TERI` as the `RI`
  input changing low-to-high while `MSR.RI` is the complement of the `RI` input,
  so `TERI` sets on a `1 -> 0` transition of `MSR.RI` (`MCR.OUT1` in loopback).
* **Parity error injection:** `parity_error=True` sets `LSR.PE` only when
  `LCR.PEN = 1` (parity checking enabled).
* **Deliberately not modelled:** bit-level `UART0_TXD` / `UART0_RXD` pin
  waveforms, INTC interrupt routing, DMA events (`URXEVT` / `UTXEVT`),
  hardware CTS/RTS autoflow handshaking, `PWREMU_MGMT.FREE` emulation suspend
  gating, and the two wait states on `DLL`/`DLH` writes.
