# PRU general-purpose capture and shift modes

The PRU0 and PRU1 GP ports support parallel capture, serial input and serial
output on every configured target. These modes apply only when
`GPCFGn.PR1_PRUn_GP_MUX_SEL[29:26]` is zero. Peripheral-interface and sigma-delta
routing retain their existing behavior; RTU cores have no separate GP port.

The sources are AM64x/AM243x SPRUIM2J sections 6.4.5.2.2.3.2 through
6.4.5.2.2.3.4.2.1, Tables 6-70 through 6-73, and the GPCFG/GPECFG register
sections 6.4.14.5.3 through 6.4.14.5.7 (Tables 14-10158 and 14-10167).
AM261x SPRUJB6B sections 7.3.4.2.3, 7.3.4.3 and 7.3.5.2.2.3.2 through
7.3.5.2.2.3.4.2 describe the same modes and divider fields (its CFG register
table omits GPECFG offsets, which follow SPRUIM2J).
No GP mode difference was found between ICSSG and ICSSM. AM263x and AM62x
follow the existing ICSSM target profiles in `core/device_capabilities.py`;
their register offsets and GP mode equivalence are assumed equal to
ICSSM/ICSSG and were not separately verified against an AM263x or AM62x
TRM or register header.

## Registers

Offsets below are relative to ICSS CFG, whose existing local base is `0x26000`.
GPCFG0/1 are at `0x08`/`0x0c`; GPECFG0/1 are at `0x14`/`0x18`.
The intervening SYSCFG word is not part of this model.

| Register | Bits | Meaning and defined reset |
| --- | --- | --- |
| GPCFG | 1:0 | Input mode: 0 direct, 1 parallel capture, 2 shift in, 3 MII; reset 0 |
| GPCFG | 2 | Capture edge: 0 rising, 1 falling; reset 0 |
| GPCFG | 7:3, 12:8 | Input DIV0, DIV1; reset 0 each |
| GPCFG | 13 | Start-bit status, write 1 clears status, input shift register and counter; reset 0 |
| GPCFG | 14 | Output mode: 0 direct, 1 shift; reset 0 |
| GPCFG | 19:15, 24:20 | Output DIV0, DIV1; reset 0 each |
| GPCFG | 25 | Read-only current output shadow: 0 SH0, 1 SH1; reset 0 |
| GPCFG | 29:26 | Existing port mux selector; reset 0 |
| GPECFG | 0 | Start-bit polarity: 0 low, 1 high; reset 1 |
| GPECFG | 1 | Input shift enable; reset 1 |
| GPECFG | 4 | Reverse the 16 bits when loading an output shadow; reset 0 |
| GPECFG | 5 | Free-running output clock; reset 1 |
| GPECFG | 6 | Output pins 2:15 use R30 shadow instead of direct R30; reset 0 |
| GPECFG | 15:8 | Fixed output bit count, valid 4..255; reset 0 (reserved count) |
| GPECFG | 16 | Fixed output clock stop level, 0 low, 1 high; reset 0 |
| GPECFG | 17 | Fixed output count done, write 1 clears; reset 0 |

These fields follow the register tables cited above. Byte and halfword writes
are supported; unwritten W1C bytes do not acknowledge live status. Reserved
GPECFG bits read zero; reserved GPCFG bits retain written values as before.

## Input datapath

Parallel mode captures GPI0:15 on the selected edge of GPI16 (CLOCKIN).
R31[15:0] holds the captured data; R31[16] reads CLOCKIN. Pins do not overwrite
latched data between strobes. The capture-edge selector is assumed not to invert
the readable clock (see assumptions below). R31[31:17] reads zero: Figure 6-29 defines only bits 0:16, and
the TRM does not specify the other bits in this mode.

Shift input samples GPI0 (DATAIN) into bit 0, moves previous bits toward bit 27,
and discards overflow. R31[27:0] reads this register; R31[29] is the latched
start-bit flag. Sampling runs before start-bit detection as well as afterward.
The first matching sample sets SB; each sixteenth **subsequent** sample asserts
R31[28] (CNT16). CNT16 lasts one core clock, then self-clears even if input is
frozen. R31[31:30] reads zero. Clearing GPECFG[1] freezes data and start-bit
search without discarding divider phase. GPCFG[13] clears data, SB and count.
CNT16 is exposed as a plain status flag; **INTC routing is not connected yet**.

## Output datapath

Shift output drives physical GPO0 (DATAOUT) and GPO1 (CLOCKOUT). R30 remains
the software command register. While R30[29] or R30[30] is set, writes load
R30[15:0] into SH0 or SH1, respectively. GPECFG[4] reverses the word at load
time, so the serialized sequence is LSB first by default and MSB first with
swap. Build a complete command in a temporary register before `MOV r30, reg`:
`LDI32 r30, value` expands into partial writes while old load bits remain set.

R30[31] starts at SH0, then SH1, repeating the loaded words. Re-asserting
R30[31] while still shifting cancels any pending disable from an intervening
write with bit 31 clear. GPCFG[25] exposes
the selected shadow for ping-pong refills. In free-clock mode the clock runs
with shifting disabled. Clearing enable finishes the current 16-bit shadow,
resets selection to SH0 and drives data low after the final falling edge,
while the clock keeps running.
A later enable write starts a new sequence.

Fixed mode emits the first bit on enable, before the first clock edge, and
shifts the remaining N-1 bits on rising edges. At completion, DONE is set,
the last data bit persists, and the clock stops at the configured level.
Stop-low includes the final falling edge; stop-high holds the last rising edge.
If R30[31] is cleared before the fixed count expires, shifting finishes the
current 16-bit shadow with DONE clear and stops the clock at the configured
stop level (clearing data after the final falling edge when stopping low, or
holding the last bit when stopping high).
Clear DONE and write an enabled R30 command to start another packet. Reserved
counts 0..3 do not start a packet. Reserved divider encoding 31 produces no
clock edges. These reserved-value choices are simulator assumptions, not
silicon guarantees.

GPO2:15 follows R30 unless GPECFG[6] selects the separate R30 shadow, loaded
when R30[28] is high. Changing GPECFG[6] updates physical GPO2:15 immediately.
GPO16:19 remains direct (Table 6-72). Leaving serial
output mode restores physical GPO pins to `R30[19:0]`. The existing device
bus and pin loopback see generated physical pins. Signal Graph samples these
pins after instructions; fast clocks may alias there. VCD export additionally
records and emits shift-output transitions within multi-cycle instructions
(edge history is not collected when VCD export is inactive). R30-caused output
changes (enable, first fixed-mode bit, GPO2:15 updates, or leaving serial
output) are stamped at the instruction start cycle (`_device_cycle` at commit),
whereas cycle-driven clock edges use exact half-period times and direct-mode
VCD samples are stamped at instruction end.

## Timing, reset and modelling assumptions

Each divider encoding n=0..30 means 1+n/2. The effective sampling period is
`(1+DIV0/2)*(1+DIV1/2)` ICSS core clocks. Output clock toggles every half of
that period. Exact integer phase accumulation preserves fractional rates with
no floating-point drift and advances for every elapsed core cycle, including
memory stalls. The configured core clock therefore determines physical time;
there is no hard-coded 200 MHz sampling rate.

The TRM specifies effective rates but not fractional-divider pulse placement,
initial phase or duty cycle. The model uses the ideal product with evenly
spaced half-period output edges and samples input at whole-core-cycle
boundaries. It does not reproduce the separate dividers' internal jitter.
Mode/divider changes restart phase; an input-mode change preserves the output
shadow selection and running state. Ticks run for all elapsed cycles of the
instruction that writes GPCFG, so phase advances for cycles within that
instruction before the write took effect. Simultaneous output and input activity is
resolved output-first within a core tick. Cross-core wires (`add_gpio_wire`)
use the simulator's existing scheduling and bus resolution without a new timing
scheduler, and require enabling the driving core's `set_gpio_drive_mask` for
the wired output pins (e.g. `0x3` for DATAOUT/CLOCKOUT).

The TRM shows synchronization flops but does not give an unambiguous latency
contract here. External setters observe capture edges immediately; timed
external devices are observed once per elapsed core cycle. Metastability,
sub-cycle external strobes and pad synchronization delays are not simulated.
The final disabled output bit is held until its falling clock edge. This
completion timing, the mid-packet fixed-count disable stop behaviour, treating
R30[31] as a level enable across transient writes, the CNT16 pulse width and
exclusion of the start-bit sample from its count are
explicit assumptions where the functional text leaves timing unspecified.

The functional programming text misnames several GPCFG/GPECFG fields and puts
input dividers at output-divider positions. The register tables and SPRUJB6B
7.3.4.2.3 take precedence for offsets/fields. The register table's input-mode
entry says "29-bit" and shifts through bit 28; the dedicated functional section
and block diagram instead define 28 data bits plus CNT16 and SB. This model
uses that dedicated 28-bit definition.

`hard_reset()` clears GP datapaths, flags, shadows, any recorded edges and defined
GP configuration fields; GPECFG returns to `0x23`. The existing UI mux selection
is retained for compatibility with the simulator's reset behavior. A core-only
reset clears datapath state while retaining configuration. Step-back restores
registers, phases, pending completion and shadows without replaying writes or
copying edge history. Clocks progress only while simulated core time advances.

The three `source/gpio_*.asm` examples and `tests/test_gpio_modes.py` exercise
both capture edges, start-bit/clear/freeze, integer and fractional divider
products, output shadow order and loopback, fixed and free clocks, reset,
snapshot replay, and unchanged direct-mode values and cycle counts. Pad-level
results are TRM-based simulator tests, not silicon measurements.
