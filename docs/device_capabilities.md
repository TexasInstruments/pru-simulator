# Device capabilities

`core.device_capabilities.get_device_capabilities(target)` is the single query
for immutable silicon capabilities. `Simulator.capabilities` and each core's
`capabilities` expose its result. Targets are case insensitive and accept the
config's `#` inline comments. Missing targets default to AM243x; unknown names
raise `ValueError`. The target profile supplies the core version; the legacy
`core_version` config field does not select a different ISA.

Capabilities describe hardware presence, including hardware that is not yet
simulated. Broadside IDs are the union across the subsystem: existing core
restrictions still apply (for example, XFR2TR is RTU only). TX_PRU is present in
ICSSG silicon but is not simulated. ICSSG (AM243x, AM64x) is V4; ICSSM
(AM261x, AM263x) is V3, per the OpenPRU PRU Assembly Instruction Cheat Sheet
(`docs/PRU Assembly Instruction Cheat Sheet.md`, "Devices by Core Revision").

| Target | Core version | Broadside ID set below | RTU | TX_PRU | `icssg_pwm` | Source |
|---|---|---|---|---|---|---|
| AM243x | V4 | ICSSG | true | true | true | SPRUIM2J §§6.4.1–6.4.4, Table 6-60, §6.4.10 (PWM) |
| AM64x | V4 | ICSSG | true | true | true | SPRUIM2J covers both AM64x and AM243x, same sections |
| AM261x | V3 | ICSSM | false | false | false | SPRUJB6B §§7.3.1–7.3.4, Table 7-35; §7.3.1.2 (integrated PWM module not supported); V3 per the OpenPRU instruction cheat sheet, which supersedes the V4 statement in [#32](https://github.com/TexasInstruments/pru-simulator/issues/32#issuecomment-6115296936) |
| AM263x | V3 | ICSSM | false | false | false | Inferred from the AM261x table (SPRUJB6B Table 7-35) plus the hardware-owner statement in [#32](https://github.com/TexasInstruments/pru-simulator/issues/32) that AM261x/AM263x ICSSM are equivalent; no AM263x TRM was reviewed |

The same profile carries the local INTC sizes (`intc_events`, `intc_channels`,
`intc_hosts`):

| Target family | System events | Channels | Host interrupts | R31 host wiring | Source |
|---|---|---|---|---|---|
| ICSSG (AM243x, AM64x) | 160 (0-63 internal, 64-159 external) | 20 | 20 | hosts 0/1 -> R31 bits 30/31 of PRU0/PRU1; hosts 10/11 -> the same bits of RTU_PRU0/1 | SPRUIM2J 6.4.7, 6.4.7.1 |
| ICSSM (AM261x, AM263x, AM62x) | 64 | 10 | 10 | hosts 0/1 -> R31 bits 30/31 of PRU0/PRU1 (no RTU) | SPRUJB6B 7.3.7, 7.3.7.1 |

AM263x and AM62x take the ICSSM INTC sizes by the same equivalence as the rest
of this table; no AM263x or AM62x TRM was reviewed.

The PWM flag means the **ICSSG PWM module**, not SoC ePWM or firmware-generated
PWM. With the flag false no PWM peripheral is instantiated. The PWM CFG words
(`0x130..0x16C`) are then an absent ICSSG-only block: reads return zero and writes
are dropped by default, and `[device] icssg_only_blocks = strict` raises instead.
On LP-AM261 ICSSM0 silicon those words read as zero without a fault (reads only,
measured through the PRU and JTAG; writes not measured). See `docs/icssg_pwm.md`
and `docs/icssm_absent_blocks.md`.

## Broadside IDs

TRM entries without `0x` are decimal. ICSSM's exact set (SPRUJB6B Table 7-35) is:

| Widget | IDs |
|---|---|
| MAC, CRC | 0, 1 |
| SPAD banks 0–2 | 10, 11, 12 |
| RX L2, TX L2 | 20, 21, 40 |
| XFR2VBUS | 0x60–0x63 |

ICSSG adds these IDs (SPRUIM2J Table 6-60, pp.572–573):

| Widget | IDs |
|---|---|
| SUM32, stitch FIFO, queue pointer | 2, 8, 9, 38, 39, 47, 49 |
| IPC SPAD, RX classifier | 15, 22 |
| FDB / broadside RAM / RX data, depending on core and mode | 30–35, 38, 48, 49 |
| XFR2PSI and shared access | 0x50–0x54, 0x58, 0x59 |
| TX_PRU XFR2VBUS read | 0x64 |
| XFR2TR | 0x70–0x72 |
| Spinlock, BSWAP, queue empty | 0x90, 0xA0–0xA2, 0xF0 |

The fourth PSI receive thread, 0x54, supplements Table 6-60's abbreviated
0x50–0x53 range: Table 6-108 (XFR STATUS has four `rx_ready`/`tx_ready` bits,
one per PSI-L thread) and the XFRDMA statement that XID N serves the N-th
thread, together with TI `icss_xfer_defines.inc` and the independent silicon
observations documented in `xfr/xfrdma_accelerator.py`, justify it.

## Absent and unmodelled transfers

AM261x/AM263x instantiate only MAC, CRC and XFR2VBUS accelerators. Shared SPAD
banks remain available. They have no BSWAP, PSI DMA, IPC SPAD or XFR2TR; the
simulator now exposes only PRU0 and PRU1 on those targets. ICSSG's existing
accelerators and four simulated PRU/RTU cores remain available.

The web UI follows this: on those targets the scratchpad state has no IPC
bank and the IPC toggle is hidden.

On LP-AM261 ICSSM0 PRU0, with R2–R9 preloaded, `XIN 161, &r2, 16` zeroed R2–R5
and left R6–R9 intact ([silicon report in #32](https://github.com/TexasInstruments/pru-simulator/issues/32)).
The simulator writes zero bytes only to the requested destination range.
This silicon observation applies to **AM261x BSWAP_4_8 XIN only**; it establishes
neither other absent IDs' behaviour nor AM263x silicon behaviour.

All absent/unmodelled IDs reuse `PRUCore.unsupported_xfr`: one warning per ID,
a record for every transfer, and the existing zero-read / discard-write
compatibility fallback. Warnings explicitly identify this fallback as unverified
for other absent IDs. Set `core.strict_unsupported_xfr = True` to raise
`UnsupportedXFRError` before the transfer changes registers or bus state.
Strict mode also rejects the measured BSWAP ID so firmware can be checked for
unsupported accelerator use. Reset clears the diagnostic record.
Explicit caller registrations in `core.accelerators` still take precedence,
allowing custom models and instrumentation; built-in construction is filtered.

No repository assembly example uses BSWAP on AM26x. The external OpenPRU
`examples/fft/split_radix_fft_4k_single_core` AM261x-LP build cited in #32 does:
`fft_windowed_4k.asm` uses `xin BSWAP_4_8_XID, &CC1, 16` without a device guard.
It now receives zero data with a diagnostic instead of reaching the ICSSG
BSWAP model (which previously rejected that transfer length).
The repository's `source/xfr_test.asm` also writes IPC SPAD 15; on ICSSM this
now warns and discards the write, while its R10 scratchpad result stays 0xCAFE.

Regression tests run CRC, CRC bit-mirror, scratchpad and the multiply-only
section of the MAC example on both ICSSM targets. The complete MAC example has
an inherited discrepancy: its dot-product section returns 23 instead of the
header's 32 on both the base and this change. That section lacks the operand
latency handling needed by the existing MAC model; it is outside this change.

AM263x reserved C10 (#79), constant-table fallback rules, V3 ISA enforcement,
new accelerator/peripheral implementations and hardware validation are outside
this change. In particular C10 is unchanged pending AM263x silicon evidence.

## Local INTC, R31 host interrupts and SLP

`sim.intc` (`perif/intc.py`) models the PRU-ICSS local interrupt controller at
C0 (`0x00020000`). Blocks publish through one interface and need no INTC
internals:

```python
sim.intc.raise_event(n)   # pulse system event n (sets its raw status bit)
sim.intc.clear_event(n)   # clear it
```

Modelled registers (SPRUIM2J Table 14-10471, offsets from the INTC base):
GLOBAL_ENABLE_HINT `0x10`; STATUS_SET/CLR_INDEX `0x20`/`0x24`;
ENABLE_SET/CLR_INDEX `0x28`/`0x2C`; HINT_ENABLE_SET/CLR_INDEX `0x34`/`0x38`;
GLB_PRI_INTR `0x80`; RAW_STATUS_REG0-4 `0x200` (W1S); ENA_STATUS_REG0-4 `0x280`
(enabled status, write 1 clears); ENABLE_REG0-4 `0x300` (W1S);
ENABLE_CLR_REG0-4 `0x380` (W1C); CH_MAP_REG `0x400`; HINT_MAP_REG `0x800`;
PRI_HINT_REGj `0x900`; POLARITY `0xD00` and TYPE `0xD80` (stored only);
ENABLE_HINT_REG0 `0x1500`. Not modelled: nesting (GLB_NEST_LEVEL, NEST_LEVEL_REGj,
CONTROL.NEST_MODE), priority hold, REVISION, the debug interrupt path.

A host interrupt output is active when GLOBAL_ENABLE_HINT.ENABLE_HINT_ANY is set,
its host enable is set, and an event enabled in ENABLE_REG with raw status set
maps through CH_MAP and HINT_MAP to it. Channel and host maps reset to 0, as in
the TRM register descriptions. Lower channel wins, then lower event number
(6.4.7.1.2.3.2). The TRM does not say whether PRI_HINT_j/GLB_PRI_INTR depend on
the host or global enable; the model derives them from enabled status only.

R31 bits 30/31 show host interrupts 0/1 on every PRU read (10/11 on ICSSG RTU
cores), live each cycle. An R31 write with bit 5 (`vec_valid`) set pulses system
event `16 + R31[3:0]` (SPRUIM2J Table 6-67, `pr<k>_pru_mst_intr[x]`). Bit 4 is
reserved there; a write with bits 5 and 4 both set raises nothing (measured on
LP-AM243).

Event publishers so far: IEP compare hit and capture -> event 7
(`pr<n>_iep_tim_cap_cmp_pend`, Table 6-113) and R31 PRU events 16-31. MII_RT,
ECAP and UART do not publish yet; they use `sim.intc.raise_event`. Event 7 is held
by the IEP while any `CMP_STATUS` bit is set, so clear `CMP_STATUS` first and then
the event; clearing only the event leaves it set (measured on LP-AM243). Harness/MCP
entries: `Simulator.raise_intc_event`/`clear_intc_event`/`intc_host_state` and
`pru_intc_raise_event`/`pru_intc_clear_event`/`pru_intc_state`. The host
interrupt outputs 2.. (those that leave the ICSS) appear in `intc_host_state()["hosts"]`.

**SLP** (upstream #132) no longer halts: the core stops issuing instructions
without counting them as executed (idle cycles still advance the clocks) and
after `SLP 1` resumes at the next instruction when `R31 & PRU_WAKEUP_EN` is
non-zero. `SLP 0` has no wake events (SPRUIJ2; measured on LP-AM243, where only
clearing the CONTROL sleep bit woke the core), so in the model only a reset ends it.
PRU_WAKEUP_EN is at the core's CTRL block + `0x8` (SPRUIM2J Table 14-10066, PRU0
`0x22008`). SPRUJB6B's text does not list this register; the same offset is
assumed on ICSSM (same PRU core). `HALT` stays permanent. `PRUCore.run()`, the
dashboard Run and the run-until/export tools waiting for a halt stop at an SLP
the core cannot resume from by itself (`core.asleep_for_good`: it was `SLP 0`,
WAKEUP_EN is 0, or SLP was the last instruction), after any pending task-ring copy
has drained. Another core can still write PRU_WAKEUP_EN, so multicore runs stop for this only
when no stepped core can still execute. VCD export treats a final SLP as
`end_of_program` (complete), since no instruction is left to capture. The
CONTROL.SLEEPING bit and its forced wake are not modelled (`core.sleeping` is the
harness view).

**Known differences from LP-AM243** (ICSSG1 PRU0 at 200 MHz, reported on PR #135):

- An event reaches R31 bit 30 in the model at the next instruction. On the board it
  is the 6th instruction after an R31 event write and the 3rd after an indexed INTC
  set or clear.
- With only wake bit 31 enabled and R31 bit 31 reading 0, `SLP 1` woke within 1 us on
  the board. The model stays asleep. The cause is not known.
