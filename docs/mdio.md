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
    still sends the 32 preamble ones, and every user-access read takes one more
    MDCLK cycle in front of the frame (`65` in total; measured on an LP-AM243, see [Measured on AM64x / AM243x](#measured-on-am64x--am243x)). Writes
    and poll frames keep `32` / `64`; one poll frame in front of a read was seen
    to take about `65` (see below), which is not modelled.
  * Clause 45 (`CLAUS45[phy] == 1`): `128` MDCLK cycles (`64`-cycle address
    frame using `MDIO_USER_ADDRj_REG` followed by `64`-cycle data frame);
    `PREAMBLE` has no effect in Clause 45 mode.
* **Start-up after `ENABLE`** (AM64x / AM243x): when `ENABLE` goes from 0 to 1 the
  controller starts no frame for 33 MDCLK cycles (`CLKDIV + 1` core cycles each). A
  request written during that time (user access or poll) starts when it is over, so
  the first read after `ENABLE` is done 98 MDC after `ENABLE` (33 + 65), wherever in
  the 33 MDC `GO` was written. Measured on an LP-AM243 at `CLKDIV` 255, 63 and 15. If
  `ENABLE` is cleared before the frame has started, `GO` stays set and the request
  runs after the next `ENABLE`, with a new start-up; a frame that has started
  finishes. If `ENABLE` is set again while that frame is still running, the model
  lets the frame finish on time, keeps `IDLE` at `0`, and holds back only the next
  frame until the new start-up is over (not measured). The start-up shifts every
  first transaction after `ENABLE` on these two targets by 33 MDC compared with
  earlier versions of this model. The AM261x / AM263x have no start-up.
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
  On AM64x / AM243x the PHY starts each read bit on the rising edge *before* the one
  a station samples it on (IEEE 802.3 22.2.4.5), so the pad shows bit *k + 1*
  right after edge *k*; measured with a DP83869 (a station that reads right after
  each rising edge gets the data one bit early, `0x4001` for `PHYIDR1 = 0x2000`).
  The other targets start the bit on its own edge, as before.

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
  returns to `1` once `ENABLE` is cleared and any active frame finishes. On
  AM64x / AM243x `IDLE` still reads `1` for the first 3 core cycles after `ENABLE`
  is set: a read right after the `ENABLE` write shows `1`, a read one `NOP` later `0`
  (measured; the 3 comes from comparing with the model's own access timing, so it
  can be off by one cycle).
* **`GO` while disabled** (AM64x / AM243x): `GO` written with `ENABLE = 0` reads back
  as `1` and stays set; the model runs the request once `ENABLE` is set (the run is
  an assumption, only the read-back was measured). The other targets ignore the
  write, as the TRM says (`GO` is writable only when the state machine is enabled).
* **`ACK` on writes** (AM64x / AM243x): a completed user-access write to a present
  PHY reads back with `ACK = 1`. The TRM describes `ACK` for reads only, so the other
  targets keep `ACK = 0` on writes. A write to an address with no PHY was not measured
  and keeps `ACK = 0`.
* **Preamble suppression NACK**: when `PREAMBLE` disables the preamble, a PHY
  with `preamble_suppression=False` does not answer (`ACK = 0`, `DATA = 0xFFFF`,
  and writes do not alter its registers). On AM64x / AM243x this applies to
  writes and polls only: a user-access read still carries the preamble and is
  answered.
* **`MANUAL_IF` bit 0**: on AM64x / AM243x it follows the pad in every mode. In
  automatic mode the line idles high, so the register reads `0x1` after reset
  (measured on an LP-AM243). On the other targets, in automatic mode, it reads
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

## Measured on AM64x / AM243x

An LP-AM243 (ICSSG1 at 200 MHz, DP83869 PHYs, MDIO pads on PRG1_MDIO0, PHY 3 linked
at 1 Gbit/s, PHY 15 without link, reads only apart from one `ANNPTR` write that was
restored) and the board of an outside user (reported on PR #158, run at 200, 250 and
333 MHz core clock, `CLKDIV` 159 to 799 and 255) were measured against this model.
Nothing was measured on AM64x itself or on the AM26x family; the AM261x / AM263x
behaviour is unchanged. The simulator gives each statement for `AM243x` and `AM64x`;
that AM64x behaves like AM243x is inferred.

| Statement | Outside board | LP-AM243 | Status in the model |
|---|---|---|---|
| A user-access read takes `65 x (CLKDIV + 1)` core cycles | "about 65" MDC (`CLKDIV` 159..799, three core clocks) | `64.9` MDC (`64.83` minimum) over 10000 reads at `CLKDIV` 255, `POLL_EN = 0`, `PREAMBLE` 0 and 1 | modelled: 64 MDC frame + 1 MDC in front; 0.1 MDC left |
| `PREAMBLE = 1` does not shorten a read | reported 65 MDC | `64.9` MDC | modelled |
| The line first goes low 33 MDC after `GO` | reported, both settings | `32.9` MDC, both settings | not modelled (the line is not driven in automatic mode); it puts the extra MDC in front of the frame |
| `MANUAL_IF` reads `0x1` after reset in automatic mode | reported | `0x1` | modelled |
| `IDLE = 1` in a `CONTROL` read right after `ENABLE` | `1` in a read issued as the next instruction (20 of 24 runs); `0` even then at `CLKDIV` 0, `0` with one `NOP` between (24 of 24, `CLKDIV` 255, 15, 1) | `1` in a read right after the write, `0` one `NOP` later, in 24 of 24 runs (`CLKDIV` 255, 15, 1, 0; `POLL_EN` `0x80000000` and `0xFFFFFFFF`; `PREAMBLE` 0 and 1) | modelled: 3 cycles. Not modelled: the `0` at `CLKDIV` 0 on the outside board |
| First transaction after `ENABLE` (0 to 1) is late | all 1500 done within 98.4 MDC at 333 MHz; at 200 and 250 MHz 59 and 31 of 1500 ran past 155, worst case 258 | done 97.8 MDC after `ENABLE` at `CLKDIV` 255 (`POLL_EN = 0`, 3 of 3), 98 to 100 MDC at `CLKDIV` 63 and 15; with `POLL_EN = 0xFFFFFFFF` 162.7 MDC; a `GO` written 7.8 MDC after `ENABLE` is done at the same time; a read written long after `ENABLE` takes 65 MDC | modelled: 33 MDC start-up after `ENABLE` |
| `ENABLE` cleared after `GO` | not reported | a request that had not started stays set and is done 98 MDC after the next `ENABLE`; a frame that had started finishes (`CLKDIV` 15, 16 delays, `POLL_EN` 0 and `0x80000000`) | modelled through the start-up; with `POLL_EN = 0x80000000` a poll frame can be in front of the request, not modelled |
| With `POLL_EN` not 0 a read right after another read takes about twice as long | about 129 MDC with `POLL_EN` `0x8000`, `CLKDIV` 255 (all 1500 at 250 MHz and all 1500 at 333 MHz) | `129.8` MDC instead of `64.8`, for `POLL_EN` `0x80000000`, `0x80000008`, `0xC0000000`, `0xFFFFFFFF` at `CLKDIV` 255, and about `130` at `CLKDIV` 63 and 15 | not modelled. Both boards agree: the outside board's 65 MDC reads had `POLL_EN = 0` |
| Some reads take longer | 216 / 10500, 281 / 10500, 0 (three clocks), 89 and 86 / 10240, 61 / 10000; 131 to 163 MDC | 1164, 1084 and 1131 of 10000 (10.8 to 11.6 %) at `CLKDIV` 255, `POLL_EN = 0`, all 768 traced ones with the read frame twice on the line (148.8 MDC in total), data and `ACK` right; see below | not modelled, see below |
| A write to a present PHY reads back with `ACK = 1` | not reported | `0x60e32003` and `0x60e32001` after two writes to `ANNPTR` | modelled |
| `GO` written with `ENABLE = 0` reads back as `1` | not reported | `0x80430000` | modelled (read-back only) |
| Bit-banged read: the pad is one bit ahead | not reported | `PHYIDR1 = 0x2000` read as `0x4001` (also with a 2-bit preamble) when sampled right after each rising edge | modelled |
| `LINK_INT` and `ALIVE` order (`CLKDIV` 15, `POLL_EN = 0x80000008`) | not reported | `ALIVE[3]` is set 82.9 MDC after `ENABLE`; in state-change mode `LINK_INT_RAW[0]` is set with it and `LINK[3]` still reads `0` in the next reads, `1` 1500 cycles later; in normal mode `LINK_INT_RAW[0]` is also still `0` then and `1` later (state-change mode twice, same words; normal mode once) | not modelled: `ALIVE`, `LINK` and `LINK_INT_RAW` change at the same time |

### Slow reads: what is known

All numbers are from the LP-AM243 at `CLKDIV` 255 unless stated.

- A slow read has the read frame on the line twice. In 768 of 768 traced slow reads
  the pad showed twelve falling edges, and the second frame starts 83.9 MDC after
  the first one (148.8 MDC from `GO` to done). `ACK` and data are right.
- It is not the debugger: a run in which the debugger read the board 400 times a second and two runs at 3 reads a second gave
  10.8, 11.6 and 11.3 %. It does not depend on `POLL_EN` bit 31 (10.3 % without
  and 8.4 % with it; other `POLL_EN` values 7.1 to 36.4 %).
- The rate depends on `CLKDIV`: none in 20000 reads at 15, none in 8000 at 63, 7.4 %
  at 127, about 11 % at 255. It depends on the spacing between reads (6.8 % to 24.4 %
  for four spacings). It is not the same for every register or PHY: PHY 3 register 2
  9 %, none in 2500 reads of PHY 3 register 1, none for the absent PHY 30, and 22 %
  for PHY 15, which has no link (20 of those longer, up to 233 MDC).
- The slow reads are not a coin flip: the distance between two consecutive traced
  slow reads, counted in reads, is always 3, 12, 21, 30 ... (3 plus a multiple of 9).
- The position of `GO` inside one MDC period does not decide it. The outside user
  stepped `GO` through every core cycle of the period: slow reads came at all phases
  at `CLKDIV` 63 and 15, and at 127 and 255 no range stayed free from load to load
  (0.5 to 4.5 % of the reads, `POLL_EN = 0`, PHY with link). Something with a longer
  period is not ruled out.
- The divider and the link state alone do not decide it either: that board has slow
  reads at `CLKDIV` 63 and 15, where this one had none, and none on a PHY without link
  (0 of 460800 at `CLKDIV` 127 and 255), where this one had 22 %.
- The model keeps one frame per read, because the cause is not known.

## Known differences from LP-AM243

Not modelled, or not decided by the data:

- **Read time.** 0.1 MDC of the measured `64.9` is left (`65` is modelled).
- **Start-up.** The 33 MDC were measured after `ENABLE` from a quiet controller and
  in a series with short `ENABLE` off and on times, and fit the outside user's usual
  case; the few first reads there that took longer (up to 258 MDC) are not reproduced. Whether a `CLKDIV` change after
  `ENABLE` changes the start-up is not known (the model takes `CLKDIV` at the time of
  `ENABLE`).
- **Reads with `POLL_EN` not 0.** Back-to-back reads took twice as long on both
  boards; the model keeps 65 MDC. A poll frame in front of each read explains it
  (inferred, not seen on the line).
- **Repeated reads.** See above. The outside user saw the PHY act on the repeat, so a
  post-increment read of a DP83869 extended address register moved the address one
  extra step. The SDK's `MDIO_phyRegRead` shows it too. Manual mode did not repeat in
  50,000 reads.
- **`LINK_INT` order.** `ALIVE` (and, in state-change mode, `LINK_INT_RAW`) come
  before `LINK`; the delay is between about 20 and 1500 core cycles at `CLKDIV` 15
  and is not known more closely.
- **Delay of `IDLE` after `ENABLE`.** 3 cycles, one cycle either way, which the
  outside board fits except at `CLKDIV` 0.
- **Not measured:** writes and polls with `PREAMBLE = 1`, a write to an address with no
  PHY, a PHY without preamble suppression (a read is assumed to be answered), whether
  a repeated read returns the first or the second frame's data, Clause 45 timing apart
  from one 128 + 1 MDC absent-PHY read, manual-mode timing, AM64x and the AM26x family.
