# ICSS MII MDIO Module

Models the PRU-ICSSG / PRU-ICSSM MII Management Interface (`MII_MDIO_V1P7`) at
PRU-local address `0x00032400` (constant table entry `C21`) and an attachable
IEEE 802.3 PHY model (`perif/mdio.py`).

## Sources

* AM64x / AM243x TRM (SPRUIM2J):
  * Section 6.4.12 "PRU_ICSSG MII MDIO Module" (Clause 22 / Clause 45 frames,
    polling, user access arbitration, normal and state-change interrupts, manual
    mode, host software interface).
  * Section 14.3.6.1.26 "PRU_MDIO_MDIO Registers" (Tables 14-11229..14-11290),
    Table 6-65 (Constant Table `C21 = 0x00032400`).
* AM261x TRM (SPRUJB6B):
  * Section 7.3.11 "PRU-ICSS MII MDIO Module" and Table 7-109 (identical
    register map at `0x00032400`), Table 7-40 (Constant Table `C21 = 0x00032400`).

## Target Availability

Gated by `core.device_capabilities.get_device_capabilities(target).mdio`:

* **AM243x, AM64x (ICSSG)**: enabled (`0x00032400`..`0x000324FF`, `C21 = 0x00032400`).
* **AM261x, AM263x (ICSSM)**: enabled (`0x00032400`..`0x000324FF`, `C21 = 0x00032400`).
* **AM62x**: not modelled on AM62x (`readme.md`: N/A).

## Register Map (`0x00032400` + offset)

| Offset | Register | Reset | Notes |
|---|---|---|---|
| `0x00` | `MDIO_VERSION_REG` | `0x00070107` | Read-only (`MODID=7`, `REVMAJ=1`, `REVMINOR=7`) |
| `0x04` | `MDIO_CONTROL_REG` | `0x810000FF` | `IDLE` [31] RO, `ENABLE` [30], `HIGHEST_USER_CHANNEL` [28:24]=1 RO, `PREAMBLE` [20], `FAULT` [19] R/W1C, `FAULT_DETECT_ENABLE` [18], `INT_TEST_ENABLE` [17], `CLKDIV` [15:0] |
| `0x08` | `MDIO_ALIVE_REG` | `0x00000000` | R/W1C; bit *p* updated on poll or user read of PHY *p* |
| `0x0C` | `MDIO_LINK_REG` | `0x00000000` | Read-only; updated on background poll of BMSR or `MLINK` pin when `LINKSEL=1` |
| `0x10` | `MDIO_LINK_INT_RAW_REG` | `0x00000000` | Bits `[1:0]` R/W1C (W1S when `INT_TEST_ENABLE=1`) |
| `0x14` | `MDIO_LINK_INT_MASKED_REG` | `0x00000000` | Bits `[1:0]` R/W1C; drives `MDIO_LINKINT[1:0]` |
| `0x18` | `MDIO_LINK_INT_MASK_SET_REG` | `0x00000000` | Bit `0` R/W1S (State Change Mode mask) |
| `0x1C` | `MDIO_LINK_INT_MASK_CLEAR_REG` | `0x00000000` | Bit `0` R/W1C |
| `0x20` | `MDIO_USER_INT_RAW_REG` | `0x00000000` | Bits `[1:0]` R/W1C (W1S when `INT_TEST_ENABLE=1`) |
| `0x24` | `MDIO_USER_INT_MASKED_REG` | `0x00000000` | Bits `[1:0]` R/W1C; drives `MDIO_USERINT[1:0]` |
| `0x28` | `MDIO_USER_INT_MASK_SET_REG` | `0x00000000` | Bits `[1:0]` R/W1S |
| `0x2C` | `MDIO_USER_INT_MASK_CLEAR_REG` | `0x00000000` | Bits `[1:0]` R/W1C |
| `0x30` | `MDIO_MANUAL_IF_REG` | `0x00000000` (reads `0x1` on AM64x / AM243x, see below) | `MDIO_MDCLK_O` [2], `MDIO_OE` [1], `MDIO_PIN` [0] |
| `0x34` | `MDIO_POLL_REG` | `0x00000000` | `MANUALMODE` [31], `STATECHANGEMODE` [30], `IPG` [7:0] |
| `0x38` | `MDIO_POLL_EN_REG` | `0xFFFFFFFF` | Per-PHY poll enable bits `[31:0]` |
| `0x3C` | `MDIO_CLAUS45_REG` | `0x00000000` | Per-PHY Clause 45 enable bits `[31:0]` |
| `0x40` | `MDIO_USER_ADDR0_REG` | `0x00000000` | `[15:0]` Clause 45 address for channel 0 |
| `0x44` | `MDIO_USER_ADDR1_REG` | `0x00000000` | `[15:0]` Clause 45 address for channel 1 |
| `0x80` | `MDIO_USER_ACCESS_REG_0` | `0x00000000` | `GO` [31], `WRITE` [30], `ACK` [29], `REGADR` [25:21], `PHYADR` [20:16], `DATA` [15:0] |
| `0x84` | `MDIO_USER_PHY_SEL_REG_0` | `0x00000000` | `LINKSEL` [7], `LINKINT_ENABLE` [6], `PHYADR_MON` [4:0] |
| `0x88` | `MDIO_USER_ACCESS_REG_1` | `0x00000000` | Channel 1 user access |
| `0x8C` | `MDIO_USER_PHY_SEL_REG_1` | `0x00000000` | Channel 1 PHY select |

## Timing, Arbitration, and Modes

* **Clocking**: `MDCLK = clk_hz / (CLKDIV + 1)`, derived from simulated elapsed
  time on the shared `IepTimer` timeline (memory stalls included, independent of
  instruction count). `CLKDIV = 0` disables `MDCLK`.
* **Instruction timing**: MDIO state is synced to the global timeline at the
  start of each register access, so reads see time up to the end of the previous
  instruction (rather than including the reading instruction's own stall
  cycles).
* **Reset and scheduled PHY events**: `hard_reset()` resets the controller
  registers and state machine while keeping attached PHYs; scheduled
  `set_link(at_ns=...)` events that have not fired survive `hard_reset()` and
  are evaluated against the restarted timeline (time resets to `0`).
* **Frame durations**:
  * Clause 22 (`CLAUS45[phy] == 0`): `64` MDCLK cycles with `PREAMBLE = 0`, or
    `32` MDCLK cycles with `PREAMBLE = 1`. On AM64x / AM243x a user-access
    *read* with `PREAMBLE = 1` also takes `64` cycles, because the controller
    still sends the 32 preamble ones (measured on an AM2434, see
    [Known differences](#known-differences-from-lp-am243)); writes and poll frames
    keep `32`, which has not been measured.
  * Clause 45 (`CLAUS45[phy] == 1`): `128` MDCLK cycles (`64`-cycle address
    frame using `MDIO_USER_ADDRj_REG` followed by `64`-cycle data frame);
    `PREAMBLE` has no effect in Clause 45 mode.
* **Arbitration**: an in-flight frame finishes before the next starts (including
  when `ENABLE` is cleared to `0`). `USER_ACCESS_0` and `USER_ACCESS_1` are
  scheduled round-robin ahead of the next poll. Enabled PHYs in `POLL_EN` are
  polled round-robin with `IPG` MDCLK cycles between polls.
* **Manual mode**: setting `MANUALMODE = 1` pauses the automatic state machine
  and routes `MDCLK_O`, `MDIO_OE`, and `MDIO_PIN` directly between
  `MDIO_MANUAL_IF_REG` and the attached `MdioPhy` serial decoders. A PHY with
  `preamble_suppression=True` (IEEE 802.3 22.2.4.4.2 / BMSR MF preamble
  suppression bit) accepts Clause 22 frames without the 32-bit preamble after at
  least one idle `1` bit; the first frame after reset still requires 32
  contiguous `1` bits, and Clause 45 frames always require 32 `1` bits.

## Interrupts and Assumptions

* **Interrupt routing**: `MDIO_LINKINT[1:0]` and `MDIO_USERINT[1:0]` are
  reflected in the raw/masked registers, `MdioController.linkint`/`userint`, and
  the `MdioController.on_interrupt` callback `(kind, channel, level)` (`True`
  when asserted, `False` when deasserted). **INTC routing is not connected
  yet** because INTC is not present on this base.
* **Polling vs. Clause 45**: the TRM defines `USER_ADDR0/1` only for user
  channels, not for polling. Background polling always issues a Clause 22 read
  of BMSR (register 1); PHYs that do not respond to Clause 22 should have their
  bit in `MDIO_POLL_EN_REG` cleared.
* **Physical fault detection**: `FAULT_DETECT_ENABLE` and `FAULT` (R/W1C) are
  implemented in `MDIO_CONTROL_REG`, while physical bus contention/fault
  injection is not modelled.
* **Clause 45 post-increment**: not supported (per TRM 6.4.12.2.2).
* **IDLE while enabled**: `IDLE` (`MDIO_CONTROL_REG[31]`) stays `0` for as long
  as `ENABLE = 1` (even with `POLL_EN = 0` and no transaction pending), and
  returns to `1` once `ENABLE` is cleared and any active frame finishes.
* **Preamble suppression NACK**: when `PREAMBLE` disables the preamble, a PHY
  with `preamble_suppression=False` does not answer (`ACK = 0`, `DATA = 0xFFFF`,
  and writes do not alter its registers). On AM64x / AM243x this applies to
  writes and polls only: a user-access read still carries the preamble and is
  answered.
* **`MANUAL_IF` bit 0**: on AM64x / AM243x it follows the pad in every mode. In
  automatic mode the line idles high, so the register reads `0x1` after reset
  (measured on an AM2434). On the other targets, in automatic mode, it reads
  back the written `MDIO_PIN` value (`0x0` after reset) until measured.
* **Clock source**: `MDCLK` is derived from the PRU clock.

## PHY Model (`MdioPhy`)

Attach a PHY at any address `0..31` via `sim.attach_phy(addr, MdioPhy(...))`:

* Standard IEEE 802.3 Clause 22 registers `0..15` (`BMCR`, `BMSR` with
  latched-low link status bit 2, `PHYIDR1`/`PHYIDR2` from `phy_id` — default
  `0x20000001` is a placeholder, not a real OUI — `ANAR`,
  `ANLPAR`, `ANER`, `ANNPTR`, `CTRL1000`, `STAT1000`, `EXTSTAT`). No
  vendor-specific registers (`16..31` read `0` and ignore writes).
* `phy.set_link(up, speed=..., at_ns=...)` applies link/speed changes
  immediately or at a chosen simulated timestamp in nanoseconds.
* Unpopulated addresses return no ACK (`ACK = 0`, `DATA = 0xFFFF`, `ALIVE` bit
  cleared).
* Optional Clause 45 MMD register file (`clause45=True`, `clause45_regs={...}`).

## Known differences from LP-AM243

Measured on an LP-AM243 (AM2434, ICSSG1, two DP83869 PHYs, reads only) against this
model and reported on PR #158. Not repeated on any other board; do not read these as
AM261x / AM263x behaviour.

- **Read time.** A read takes about `65 x (CLKDIV + 1)` core cycles from `GO` to done
  on the board (200, 250 and 333 MHz, `CLKDIV` 159 to 799); the model takes `64 x
  (CLKDIV + 1)`. The extra cycle is not modelled.
- **First `CONTROL` read after `ENABLE`.** 13 cycles after the `ENABLE` write, `IDLE`
  still reads `1` on the board; the model reads `0` at once. The delay in cycles (and
  whether it depends on `CLKDIV`) is not known, so it is not modelled.
- **First read after `ENABLE`.** It is late on the board every time (up to 258 MDC);
  the model starts it at once.
- **Repeated reads.** Some user-access reads put the same read frame on the line twice
  and clear `GO` after the second one (131 to 163 MDC instead of 65). The PHY acts
  on the repeat, so a post-increment read of a DP83869 extended address register
  moved the address one extra step. The rate changes from run to run and does not
  follow the core clock (for example 216, 281 and 0 slow reads in 10,500 at 200, 250
  and 333 MHz with `POLL_EN = 0`, `CLKDIV` 255). The SDK's `MDIO_phyRegRead` shows it
  too; no slow writes, and none for an empty address or a PHY with no link, were seen. Manual mode did
  not repeat in 50,000 reads. The cause is not known and the model does not repeat
  frames. TI erratum i2329 (SPRZ457J) lists this state machine as unreliable on
  AM64x / AM243x and recommends manual mode, without describing a repeated frame.
- **Inferred, not measured:** that a PHY without preamble suppression answers a read
  with `PREAMBLE = 1` (the 32 ones are on the line, but no such PHY was tried), and
  that AM64x behaves like AM243x.
- **Not measured:** whether a repeated read returns the first or the second frame's
  data, whether writes repeat, a PHY without preamble suppression, polls with
  `PREAMBLE = 1`, Clause 45, manual-mode timing, AM64x and the AM26x family.
