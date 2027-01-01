# ICSS eCAP

The simulator provides one shared eCAP at PRU-local `0x30000` (c3) on all
supported targets. Firmware uses LBCO/SBCO or LBBO/SBBO. Harnesses drive the
capture input with `sim.set_ecap_input(level)`. An optional
`sim.tie_ecap_input("pru0", 7)` samples that core's raw GPI7; call
`sim.tie_ecap_input()` to disconnect. This is harness wiring, not a model of
device pin multiplexing. `sim.io(core)["ecap_output"]` and
`sim.ecap.output` expose APWM's 0/1 level, or `None` in capture mode. The server
state's `io.ecap_output` exposes the same level. APWM does not change R31.

## Register contract

Offsets, fields, access and resets follow SPRUIM2J section 14.3.6.1.6,
Tables 14-10436 through 14-10469 (the register descriptions also cross-reference
older table numbers 14-6985 through 14-7005). For ICSSM (AM261x), SPRUJB6B
places eCAP at local `0x30000` and describes the same module in section 7.3.9.
All values are little-endian; byte and halfword writes affect only their
addressed lanes.

| Offset | Register | Reset / implemented fields | Source |
|---|---|---|---|
| `0x00` | TSCNT | 32-bit read/write counter, zero | Tables 14-10437..10439 |
| `0x04` | CNTPHS | 32-bit read/write phase, zero | Tables 14-10440..10442 |
| `0x08..0x14` | CAP1..CAP4 | Four 32-bit read/write registers, zero | Tables 14-10443..10454 |
| `0x28` | ECCTL1/ECCTL2 | `0x00060000` | Tables 14-10455..10457 |
| `0x2c` | ECEINT/ECFLG | Enable bits 7:1, flags 23:16, zero | Tables 14-10458..10460 |
| `0x30` | ECCLR | Write-one-to-clear flags 7:0, reads zero | Tables 14-10461..10463 |
| `0x34` | ECFRC | Write-one-to-force events 7:1, reads zero (am261x: sets nothing, see [Forced events](#forced-events-ecfrc-on-the-am261x)) | Tables 14-10464..10466 |
| `0x5c` | PID / REVID | Read-only `0x44d22100` | Tables 14-10467..10469 |

ECCTL1 has CAPnPOL at bits 0/2/4/6 (0 rising, 1 falling), CTRRSTn at
1/3/5/7, CAPLDEN at 8, EVTFLTPS at 13:9, and stored emulation controls at
15:14. ECCTL2 occupies the upper halfword: CONT_ONESHT at 16, STOPVALUE
(also called STOP_WRAP) at 18:17, REARM_RESET at 19, TSCNTSTP at 20,
SYNCI_EN at 21, SYNCO_SEL at 23:22, SWSYNC at 24, CAP_APWM at 25,
and APWMPOL at 26. FILTER at 31:27 reads zero. These encodings and resets
come from Table 14-10457. SWSYNC and REARM are self-clearing commands.
Reserved and unspecified/X bits read zero and ignore writes.

## Capture and interrupts

SPRUIM2J 12.4.2.4.1.1.1 through 12.4.2.4.1.1.7 describe the capture path.
Each event has independent edge polarity and optional counter reset after
latching. CAPLDEN gates timestamp writes. The input prescaler bypasses at
zero; encodings 1..31 divide by 2..62. Figure 12-307 places the prescaler
before polarity selection: its output toggles every N input rising edges for
encoding N, so rising/falling selectors apply to the divided signal.

The mod4 sequence selects CAP1 through CAP4. Continuous mode wraps all four
slots: section 12.4.2.4.1.1.3 explicitly says `0->1->2->3->0` and ignores
the one-shot action. One-shot stops after STOPVALUE+1 captures, clears CAPLDEN
and blocks further capture events. TSCNT keeps counting until TSCNTSTP is
cleared. REARM resets the sequence, unfreezes it and enables CAPLDEN, following
Table 14-10457. Software synchronization loads CNTPHS only with SYNCI_EN set
(section 6.4.9.1 and Table 14-10457).

Event flags are CEVT1..4 at bits 1..4, CNTOVF at 5, PRDEQ at 6 and CMPEQ
at 7; bit 0 is global INT. Overflow means `0xffffffff -> 0`. Flags latch
independently of enables. An enabled pending event sets INT and calls the
plain zero-argument `sim.ecap.on_interrupt` hook once while INT is clear.
Clear the serviced source and INT with ECCLR before expecting another pulse.
INTC routing is not connected yet. The interrupt gate is reevaluated after
flag, enable and clear writes; clearing only INT with an enabled source still
pending immediately reasserts it. Sources: section 12.4.2.4.1.1.6,
Figure 12-310 and Tables 14-10460/10463/10466.

## APWM

Section 12.4.2.4.1.2 specifies CAP1 as active period, CAP2 as active compare,
and CAP3/CAP4 as their shadows. Active writes also update their shadow;
shadow writes wait for period equality. Capture input events are ignored in
APWM. The counter occupies counts 0 through CAP1 inclusive, then resets:
period length is CAP1+1 clocks. Shadow transfer occurs at equality, with the
reset retained for the next clock even if the new period is smaller.

Output is active for CAP2 clocks, with APWMPOL selecting high or low as active.
The TRM's explicit examples give zero duty for CAP2=0, one active clock for
CAP2=1, and full duty for CAP2>=CAP1+1. PRDEQ and CMPEQ latch their event flags;
CEVT flags are exclusive to capture mode. CNTOVF works in both modes
(section 12.4.2.4.1.1.7).

## Clock and simulation resolution

According to the TRM the counter uses the system/VBUS clock, not the selectable
IEP clock or the PRU instruction count (section 12.4.2.4.1.1.4, Figure 12-309).
On an AM261x of speed grade O it was measured at the ICSSM core clock instead,
see below.
SPRUIM2J Table 6-55 identifies ICSSG's interface clock as
SYSCLK0_RSTISO/2; section 6.4.4.2.1 gives ICLK as 250 MHz. The ICSSG profile
therefore defaults eCAP to 250 MHz. SPRUJB6B section 7.3.9.2.2.4 also says
system clock; its ICSS integration diagrams (Figures 7-20/7-21) connect
SYS_CLK to VBUSP, and Table 7-31 lists 200 MHz (MODE1, 400 MHz R5 devices)
and 250 MHz (MODE2, 500 MHz R5 devices). In the AM261x datasheet Operating
Performance Points (Section 6.6), speed grades L (400 MHz R5) and P (200 MHz
R5) run ICSS at 200 MHz, while speed grade O (500 MHz R5) lists 225 MHz for
ICSS. The ICSSM 200 MHz default stands for the L and P speed grades (MODE1);
`config/memory_am261x.cfg` sets `ecap_clock_mhz = 225` for the O speed grade
with the SDK ICSSM clock setup. Measured on one LP-AM261: the counter advances
at 1.0000 of the PRU cycle counter (2800 eCAP counts in 2800 cycles), so it
follows the ICSSM core clock rather than the 250 MHz SYS_CLK. That core clock
was read as 225.000 MHz against the 25 MHz crystal in a separate run on the same
board. The L and P grades are not measured. Set `[device] ecap_clock_mhz` for
another clock configuration. This does not change `pru_clock_mhz` or
`iep_clock_mhz`.

**AM243x (ICSSG), one LP-AM243 board:** the counter also advanced at 1.0000 of the PRU
CYCLE counter (2800 counts in 2800 cycles, in one pass of the first run),
so it ran at the core clock rate. The interface clock is nominally 250 MHz on this chip too, so
this does not show which of the two clocks the eCAP follows when they differ. On that board the core clock was read as 250.02 MHz
against wall time in a separate run of the same host image, and the CYCLE counter ran
1.25 times faster than the IEP counter in all six passes of another run (IEP at its 200 MHz
default). The eCAP clock of 250 MHz in `config/memory_am243x.cfg` follows from these two
readings together; the eCAP clock itself was not read against wall time, and the two readings
come from different runs. The 225 MHz of the AM261x is an AM261x figure and does not apply to the
AM243x: the ratio of 1.0000 is the same on both chips, the clock it is a ratio to is not.

Like IEP, eCAP advances to the furthest shared core time. Exact rational
arithmetic retains clock phase and prevents fractional-frequency drift. While
the counter is stopped or running in capture mode without a GPI tie or
interrupt hook, eCAP catches up lazily on register or simulator access with no
per-instruction overhead. Memory stalls and multi-cycle instructions count as
elapsed time. A harness edge is applied at the current instruction boundary.
GPI ties sample the resolved pin at step boundaries; an edge within a
multi-cycle instruction is stamped at its end at worst. Multiple transitions
entirely within one step can be missed. Because the cycle observer runs at the
end of `step()`, firmware reads of TSCNT, CAP1-4 or ECFLG also observe the
value as of the previous instruction boundary (matching IEP), and a lagging
paced core reads the furthest shared time. No analog delay, metastability or
synchronizer latency is inferred from the TRM. Clock phase continues while
TSCNT is stopped.

`hard_reset` clears registers, flags, sequencing and elapsed time; it keeps any
`tie_ecap_input` wiring while resetting `input_level` to 0, so a tied pin left
high produces an edge on the next sync. A core-only reset preserves shared eCAP
state and rebases that core through the existing IEP timeline. Server snapshots
include eCAP registers, exact time, prescaler, input state, pending APWM reset
and the optional GPI tie; restoring generates no interrupt hook calls.

## Software sync and a stopped counter

By default a software sync (`SWSYNC` with `SYNCI_EN` set) loads `TSCNT` from
`CNTPHS` whether or not the counter runs. For `target = am261x` the model
instead loads the counter only while it runs (`ECCTL.TSCNTSTP` = run, evaluated on
the control value after the same write). `[device] ecap_swsync_needs_running`
(boolean) overrides the default on any target: `true` turns the rule on,
`false` turns it off. `config/memory_am243x.cfg` switches it on for the AM243x preset.

The rule was measured on two devices: one LP-AM261 (AM261x ICSSM, three passes) and one
LP-AM243 (AM243x ICSSG: the first run, and all six passes of a second run, with the same
words every time: `TSCNT` 0x1000, 0x56, 0x56, 0x1000, 0x1006 for the five sequences of
the AM261x measurement, so a stopped counter never loads). Other boards of either family are
not measured. That the `RUN` bit counts when it is set in the same write as `SWSYNC` is
inferred on both chips: the measurements cover only `RUN` set one write earlier or not set at
all.

## Forced events (ECFRC) on the am261x

By default a write to `ECFRC` sets the written event flags (bits 7:1) in any
mode, as the TRM describes (Tables 14-10464..10466). For `target = am261x` the
model instead sets nothing: a write to `ECFRC` leaves `ECFLG` unchanged, so no
interrupt follows from it. Real events (counter overflow, period and compare
match, captures) still set their flags. `[device] ecap_force_sets_no_flag`
(boolean) overrides the default on any target: `true` turns the rule on,
`false` turns it off.

**This contradicts the TRM, and it was measured on one board of one device
family (AM261x ICSSM) only.** Other boards of this family were not measured; for
the AM243x see the end of this section. On that board, in four runs of three passes each with the
same result every time, forcing CEVT1, CNTOVF, PRDEQ and CMPEQ one at a time set
no flag in capture mode and in APWM mode, with the counter stopped and running,
and a CEVT1 force written as a byte, a halfword, a word and as `0xFF` in a word
set nothing either; the flag byte before each force was clear, and real events
on the same board set their flags. Why the force has no effect (for example a
missing or gated path to the flag logic, or a different `ECFRC` bit layout than
the one in the SDK header used for the test) is not known.

**AM243x:** the preset does not switch this rule on. One LP-AM243 showed the same
effect in a single run and a single pass: in an interrupt-bookkeeping case, CEVT1
was forced with `ECFRC` while only PRDEQ was enabled, and the flag byte read `0x80`
afterwards (no CEVT1 flag, no INT), where the TRM would add CEVT1. That is not a
clean force test: bit 7 (`CMPEQ`) was set in every word of that case, on both chips, for
a reason that is not known. A clean force test (each event forced alone, counter
stopped and running) was not run on the AM243x. Use `ecap_force_sets_no_flag = true` in
`[device]` to reproduce what that run read; the AM243x default stays the TRM behaviour
until that test has run.

## Assumptions and limits

SPRUJB6B 7.3.9.2.2.1..7 and 7.3.9.2.3 describe the same capture/APWM
operations as ICSSG, and its local memory map puts eCAP at `0x30000`. It does
not provide a complete ICSS eCAP register/reset table in the supplied edition;
the model assumes ICSSG offsets, reset values and REVID for ICSSM. AM263x and
AM62x inherit the existing ICSSM capability profile; their eCAP clock/reset
values have not been independently verified. Clock defaults are operating
configuration assumptions, not reset-programming of SoC PLLs.

Where wording differs, the implementation uses these explicit readings:

- Reset starts the input and prescaler output low, the mod4 sequencer at
  event 1 and the sequence unfrozen. Changing EVTFLTPS restarts the divider
  phase. The functional prescaler description does not specify its live
  reprogramming phase; this chooses a deterministic fresh divider.
- CAPLDEN gates register loads only; polarity, event flags, sequencing and
  CTRRST still operate. The TRM describes the bit as a load enable but does
  not explicitly specify every downstream interaction when it is zero.
- REARM enables CAPLDEN, following the register table's three-step definition;
  the functional text instead qualifies loads with "providing CAPLDEN is set".
- APWM level is the combinational comparison `TSCNT < CAP2`, inverted by
  APWMPOL. An immediate active write or software sync can therefore change
  output immediately. The TRM specifies duty examples but not all live-write
  or sync corner cases. Enabling APWM at counter zero starts at the active
  level; CMP=0 produces its flag at a subsequent counter reset.
- Period equality transfers shadows, then the next clock resets; this matches
  the TRM's equality trigger and its CAP2=CAP1 duty example. No extra input
  pipeline cycles are added.
- Interrupt reassertion after clearing only INT is immediate, using the
  Figure 12-310 level gate; sub-clock interrupt pulse width is not modelled.

External hardware sync pins/chaining are not modelled (ICSSM explicitly lacks
them in 7.3.9.2.2.4). SYNCO_SEL and emulation fields store their documented
bits, but sync output, emulator suspend and subsystem clock gating are not
connected. No INTC delivery, DMA, pinmux, or electrical pad behaviour is added.
Register-bus latencies use the existing ICSS-local register convention and
have not been measured for eCAP. Firmware that never uses eCAP retains its
instruction and cycle counts.

Tests in `tests/test_ecap.py` include real PRU assembly for period/duty
measurement in both capture modes and APWM sampling over multiple periods.
Register, reset, overflow, prescaler, shadow and snapshot expectations are
computed from these TRM rules and clock ratios.
