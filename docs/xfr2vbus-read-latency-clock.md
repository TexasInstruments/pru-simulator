# XFR2VBUS read latency and the core clock setting (AM243x)

What was measured on an AM243x chip, and what the simulator does with it. The model code is in
`xfr/xfr2vbus_accelerator.py` (`read_latency_cycles`); the tests are in
`tests/test_xfr2vbus_clock_latency.py`.

Tags: **MEASURED** = read from the board data below; **INFERRED** = a conclusion drawn from it;
**NOT MEASURED** = no data, and the model does not pretend otherwise.

## What was measured

- Board: AM243x LaunchPad (AM2434), ICSSG0. Reads of on-chip SRAM. Devices `0x60` and `0x61` from
  PRU0, device `0x64` from TX_PRU0. Every word of the 64 KB SRAM window held a unique value
  (`0xA5000000 | word index`), so the origin of every returned word is known.
- Two settings, each a separate power-up of the board:

| setting | ICSSG core clock (measured) | CORE_SYNC_REG[0] (read back) |
|---|---|---|
| synchronous | 250.02 MHz | 1 |
| asynchronous | 199.97 MHz | 0 |

- Status sweep: `XOUT` of a read command (combined R18/R19 form), one `jmp`, *n* `NOP`s, `XIN` of the
  status word; *n* = 0..95, the next sample only after the channel is idle. 32 sweeps per device and
  size (two loads of 16), all three devices. *n_done* is the smallest *n* from which every larger *n*
  up to 95 reads `0x05`.
- Pop sweep: the same, but a sample whose status has bit 2 set is popped at once (64 bytes) and every
  popped word compared with the word expected at that sample's address.
- Polling loops: `XOUT`, then `XIN` status / `QBEQ` back, unrolled, 2 cycles per poll (PL0) or
  3 (PL1); then pop 64 bytes and compare all words. 1024 reads per device, size, variant and load.
- Other clocks: an outside user ran the same `XOUT` / `jmp` / `NOP` sequence on another AM243x
  LaunchPad (ICSSG0 PRU0, device `0x60`, one read in flight) at 200, 225, 250, 300 and 333 MHz with
  CORE_SYNC_REG[0] = 0, and with CORE_SYNC_REG[0] = 1 and the core clock set to 200, 250 and 333 MHz.
- Unaligned reads: 4 B at +1, +2, +3; 32 B at +4, +8 ... +28; 64 B at +4, +8, +12, +16, +24, +32,
  +36, +48, +60; all 16 words of the pop buffer stored; two loads.

## Read latency (MEASURED)

| read size | 250 MHz, sync: *n_done* | 200 MHz, async: *n_done* | difference |
|---|---|---|---|
| 4 B | 16 (96 of 96 sweeps) | 20 (95 of 96; one sweep 21) | +4 |
| 32 B | 18 (96 of 96) | 27 (96 of 96) | +9 |
| 64 B | 22 (96 of 96) | 39 (96 of 96) | +17 |

*n_done* + 2 is the number of core cycles from the `XOUT` to the cycle in which `RD_DATA_FL` is set
(`XOUT`, the `jmp`, *n* `NOP`s, then the `XIN`). The model's tables are therefore
`{4: 18, 32: 20, 64: 24}` (250 MHz synchronous, the behaviour the model always had) and
`{4: 22, 32: 29, 64: 41}` (200 MHz asynchronous). The three devices (`0x60`, `0x61`, `0x64`) gave
the same numbers.

Deterministic at 250 MHz synchronous: all 96 sweeps of a size gave the same status sequence.
At 200 MHz asynchronous the sequences vary from sweep to sweep (below), which is what an
asynchronous clock crossing looks like (INFERRED). The polling loops saw the same spread as a
1-2 cycle earlier completion:

| 200 MHz async | sweeps | loops (PL0 / PL1 stop points, as *n* = cycles after the XOUT) |
|---|---|---|
| 4 B | 20 (once 21) | PL0 20 (22 in 4 of 6144 reads); PL1 21 |
| 32 B | 27 | PL0 26 in half of the reads, 28 in the other half; PL1 27 |
| 64 B | 39 | PL0 38 in half, 40 in half; PL1 39 |

The first poll sits at *n* = 0 and poll *k* at *n* = 2*k* (PL0) or 3*k* (PL1); this reproduces the
250 MHz sweep values exactly (INFERRED from 2048 reads each, stop point = first poll at or after
*n_done*). So at 200 MHz async the chip completes somewhere between *n* = 20-21, 26-27 and 37-39 for
4, 32 and 64 B. An independent user's report for the same setting gives 20-21, 26-27 and 37-39. The
model takes the value the sweeps give (20 / 27 / 39), the upper end of that range.

### Other clocks (MEASURED by an outside user)

CORE_SYNC_REG[0] = 0, smallest *n* from which the status stays `0x05`:

| core clock, MHz | 200 | 225 | 250 | 300 | 333 |
|---|---|---|---|---|---|
| 4 B | 21 | 22 | 23 to 24 | 26 | 28 |
| 32 B | 26 to 27 | 28 | 29 to 31 | 33 | 36 to 37 |
| 64 B | 37 to 39 | 40 | 41 to 45 | 47 to 48 | 51 to 53 |

The latency is constant neither in nanoseconds nor in core cycles, so the model uses a table and
does not scale.

CORE_SYNC_REG[0] = 1: the core ran at 250 MHz with the core clock set to 200, 250 and 333 MHz, and
*n_done* was 16 / 18 / 22 each time. The bit switches the core to ICLK, so the core clock
setting no longer matters. A simulator config for that case should say `pru_clock_mhz = 250`; the
model does not change the clock by itself.

### What the model does in every setting

| core clock | CORE_SYNC_REG[0] | model, 4 / 32 / 64 B | status |
|---|---|---|---|
| any | 1 | 18 / 20 / 24 cycles | MEASURED with 200, 250 and 333 MHz set |
| 200 MHz | 0 | 22 / 29 / 41 cycles | MEASURED on two boards |
| 225 MHz | 0 | 24 / 30 / 42 cycles | MEASURED |
| 250 MHz | 0 | 26 / 33 / 47 cycles | MEASURED, late end of the range |
| 300 MHz | 0 | 28 / 35 / 50 cycles | MEASURED, late end of the range |
| 333 MHz | 0 | 30 / 39 / 55 cycles | MEASURED, late end of the range |
| other | 0 | the row of the nearest measured clock | NOT MEASURED, an estimate |
| any | not configured | 18 / 20 / 24 cycles | default |

Configuration: the clock is `[device] pru_clock_mhz` (already there, default 200 MHz). The simulator
had no information about CORE_SYNC_REG, so there is one new optional key, `[device] core_sync`
(`0` or `1`, AM243x/AM64x only). Without it nothing changes, including at the default 200 MHz clock.
The clock is read when a read is issued, so a clock change at run time applies from the next read.
The AM261x keeps the 250 MHz synchronous numbers.

### Wait for the whole status, not for bit 2

At 300 and 333 MHz the chip can show status `0x0D`: `RD_DATA_FL` (bit 2) is set while `RD_MST_REQ`
(bit 3) is still set. Popping the data then gave wrong last words (64 B: words 14 and 15 still held
the previous read's data; 32 B: the last word) in up to 1014 of 1024 reads with a 3-cycle poll loop
(MEASURED by the outside user). Waiting until the whole status byte is `0x05` gave no wrong word in any
setting. **The model goes from `0x0B` straight to `0x05`, so firmware that polls bit 2 alone passes here
and can fail on the chip.**

The latency is not the only thing that changes with the setting on the chip: the completion point
moves by 1-2 cycles from read to read at 200 MHz async (above). The model is deterministic and does
not reproduce that.

## Status before completion (MEASURED), and why it is not modelled

Status of a single read, *n* NOPs after the `XOUT` (first sweep of a case; `0B` in flight, `05` data
landed, `08` only RD_MST_REQ, `00` nothing set):

| setting, size | status by *n* (all later *n* read `05`) |
|---|---|
| 250 sync, 4 B | 0-4: 0B; 5: **05**; 6-14: 0B; 15: 00; 16-: 05 |
| 250 sync, 32 B | 0: 0B; 1: **05**; 2-4: 0B; 5: **05**; 6: 0B; 7: **05**; 8-14: 0B; 15-17: 08; 18-: 05 |
| 250 sync, 64 B | odd 1-11: **05**, even 0-10: 0B; 12-14: 0B; 15-21: 08; 22-: 05 |
| 200 async, 4 B (92 of 96) | 0-4: 0B; 5: **05**; 6-9: 0B; 10: **05**; 11-19: 0B; 20-: 05 |
| 200 async, 4 B (3 of 96) | the same one cycle earlier: **05** at 4 and 9; 20-: 05 |
| 200 async, 4 B (1 of 96) | **05** at 4 and 9; 19-20: 00; 21-: 05 |
| 200 async, 32 B | odd 1-15: **05**, even 0-14: 0B; 16-18: 0B; 19-26: 08; 27-: 05 |
| 200 async, 64 B (90 of 96) | 1, 3, 5: 08; odd 7-19: **05**; 20, 22, 24: 08, 21, 23, 25: **05**; 26-38: 08; 39-: 05 |
| 200 async, 64 B (6 of 96) | as above, but 26: 08, 27: **05**, 28-38: 08; 39-: 05 |

**Pop data at an early `05`** (MEASURED): 54 early samples at 250 MHz sync and 117 at 200 MHz async,
over three devices and two loads: every one returned the data of the previous sample's read
(for all 171, the word origin is the sample with the next lower *n*), none the requested data. 0 of the samples
at or after *n_done* were wrong. This is what the model already returns for a pop before the data
has landed (`test_early_pop_returns_the_previous_read_and_consumes_nothing`), so the data side agrees.

**Can a rule reproduce the status sequences?** No (INFERRED), so the model leaves the early `05`
out and reports `0x0B` until the data has landed:

- At 250 MHz sync the early set is `{5}`, `{1,5,7}`, `{1,3,5,7,9,11}` for 4, 32, 64 B: not the same
  parity or run length for the three sizes (32 B has 1, 5, 7 but not 3).
- At 200 MHz async 4 B has an early `05` at an even *n* (10), 64 B has `08` at 1, 3, 5 and `05`
  from 7, and the sequences differ from sweep to sweep (two variants for 64 B, three for 4 B).
- The late phase shows `08` (32 and 64 B) or `00` (4 B) for 1 to 11 samples before completion, which
  the model does not have either. A rule for only `05` would not reproduce the sequence.
- The same nominal *n* gives a different early set in the pop images (250 sync: 4 B at 4, 32 B at
  1, 4, 6, 64 B at 1-9 odd) than in the status-only sweeps above (5; 1, 5, 7; 1-11 odd), so the
  status read depends on more than the cycles since the `XOUT` (what the core did just before).

Anything that depends on a `05` before completion is therefore NOT MEASURED well enough to model.

**Polling loops.** 73728 reads over both settings (36864 each, 2 variants x 3 devices x 3 sizes x
2 loads x 1024) returned the requested words in every read, 0 wrong, and no read stopped before the
completion point. What was tested: the loops above, at 2 and 3 cycles per poll, SRAM reads, one read
in flight at a time, a pop straight after the loop. Why no loop stopped on an early `05` although
the polls fall on cycles where a single read shows one:

- A 2-cycle loop samples only even *n*. At 250 MHz sync and for 32 and 64 B at 200 MHz async the
  early `05` sit on odd *n*, so those loops never sample one: no information from them.
- The 3-cycle loop samples *n* = 0, 3, 6, 9 ... and does meet early `05` of the single reads:
  64 B at 250 sync (*n* = 3, 9), 32 B at 200 async (3, 9, 15), 64 B at 200 async (9, 15, 21). None
  of the 18432 loop reads of those three cases (3 devices x 2048 each) stopped there. The 2-cycle
  loop at 200 async and 4 B (early `05` at 10) did not stop at 10 either (6144 reads).
- So the status of a read that is polled repeatedly differs from the status of a single late read
  at the same cycle: the earlier polls change what the later ones show, or the early `05` needs the
  quiet bus that a sweep has and a loop does not. The data cannot tell which (INFERRED).

This does not show that polling is safe in general: only the loop shapes above, in these sizes, on
this memory, were tested, and only the absence of a wrong word was measured, not its cause.

## Reads that are not aligned to the read size (MEASURED)

The TRM asks for a 32 B read at a 32-byte address and a 64 B read at a 64-byte address, and the
simulator refused anything else. The chip accepted every offset tried (status `0x05`, no hang):

| size | offset | result (all 2 loads, both settings, three devices: identical) |
|---|---|---|
| 32 B | +8, +16, +24 | all 8 requested words, at positions 0-7 |
| 64 B | +8, +16, +24, +32, +48 | all 16 requested words, at positions 0-15 |
| 32 B | +4, +12, +20, +28 | position 0: a word that was not requested; positions 1-7: requested words 0-6; word 7 missing |
| 64 B | +4, +12, +36, +60 | position 0: a word that was not requested; positions 1-15: requested words 0-14 |
| 4 B | +1 | no requested word (first word stale, second word from another address) |
| 4 B | +2, +3 | first word stale (not requested) |

The rule that fits every word: a 32 or 64 byte read is served correctly at any address that is a
multiple of 8; at 4 modulo 8 everything moves up one word and position 0 holds old data. The simulator
now accepts 32 and 64 byte reads at multiples of 8 (every measured requested word is reproduced) and
still refuses the others, because their first word is old register content that the model cannot know
and the shifted words would need a model of the 8-byte lanes. 4 B reads stay 4-byte aligned. Words
beyond the requested size are not claimed. Only the offsets in the table were measured; that the rule holds
for every other multiple of 8 is an inference.

## What is not covered

Asynchronous clocks other than the five above; devices other than `0x60` at 225 to 333 MHz; AM64x; ICSSG1;
memories other than on-chip SRAM; auto-repeat reads; more than one read in flight; read sizes between
those above (there are none); the scatter of the completion point with CORE_SYNC_REG[0] = 0 beyond the
counts given above.
