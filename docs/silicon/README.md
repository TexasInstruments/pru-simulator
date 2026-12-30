# Silicon checks for the CTRL timing and AM335x tests

The tests in `tests/test_pru_ctrl_counter_enable.py` (AM62x) and
`tests/test_am335x_profile.py` (AM335x, plus its AM62x comparisons) are checked
against silicon by running their own PRU programs on a board and comparing
registers with the simulator.

## How it works

1. **Capture.** Run the tests with the capture plugin. It records every program a
   test loads, with the target, the core, the simulator's final state, and every
   address the program touched:

       CAPTURE_OUT=captured.json PYTHONPATH=docs/silicon/harness \
           python -m pytest -p capture_plugin tests/test_pru_ctrl_counter_enable.py

   The AM335x set is captured on its own, from its own tests:

       CAPTURE_OUT=captured_am335x.json PYTHONPATH=docs/silicon/harness \
           python -m pytest -p capture_plugin tests/test_am335x_profile.py

   A session with a failing test writes nothing, and leaves an earlier capture
   file as it was.

2. **Generate.** `gen_cases.py` keeps the programs that silicon can run unchanged.
   The selection rules are in its docstring: the simulator was built from a stock
   preset in `config/`, and the program halts cleanly, needs no host-side setup,
   and touches only safe memory. It writes one clpru source per program. Each
   source is the test's program plus a fixed prefix and epilogue: the prefix
   zeroes r0-r29, and the epilogue stores r0-r29 to data RAM. The same
   instruction stream also runs in the simulator, and `index.json` records the
   simulator's registers, the tests that use the program, and the timing
   registers: every register a load filled from CYCLE, found by watching the
   simulator's bus. That run is also checked: a program whose emitted form
   stores or loads outside the bounds, stores to the completion-marker word,
   uses the XFR2VBUS bus, or leaves C24 remapped stops the run: it is listed,
   and nothing is written. So does a named target with no programs in the
   capture, which would otherwise lose its earlier set. These checks catch mistakes; the simulator
   is not a sandbox, so only run programs you have read. Programs are numbered
   by their first test, then core and source, so the names do not depend on
   capture order. Once the whole set is built, it removes its earlier sources
   and builds for the targets named, so a program no longer generated cannot be left for
   the globs below; a run that fails before that leaves the directory as it
   was:

       python docs/silicon/harness/gen_cases.py captured.json docs/silicon/am62x AM62x
       python docs/silicon/harness/gen_cases.py captured_am335x.json \
           docs/silicon/am335x_profile AM335x AM62x

3. **Run on the board** (as root, with nothing else using the PRUs: both
   cores must be offline, since a program may write the other core's data
   RAM, and `run_cases.py` refuses to start if either is running). Copy
   `docs/silicon/harness` and the case directory to the board, side by side, and
   run from the directory that holds both:

       CMD_DIR=/path/to/cmd/files sh harness/build_cases.sh am62x am62x/*.asm
       python3 harness/run_cases.py 0 3 am62x/*_pru0_*.out >  am62x/results.jsonl
       python3 harness/run_cases.py 1 3 am62x/*_pru1_*.out >> am62x/results.jsonl

   Before each start, `run_cases.py` zeroes the result area, so a run can only
   report its own words. It loads the ELFs through a firmware file named for
   its own process, which it creates only if absent and removes afterwards.
   It exits 1, after printing its results, if a run gave no completion marker
   or a cleanup step failed.

4. **Compare** (exits 1 on any mismatch, any run-to-run change in a timing
   register, or a missing marker; a case with a `timing_tolerance` must instead
   be within that many cycles in every run):

       python docs/silicon/harness/compare.py docs/silicon/am62x docs/silicon/am62x/results.jsonl

**What must match:** every timing register, exactly and in every run, whatever
load filled it (LBBO through any base register, LBCO, or one word of a burst).
The exception is an AM335x program that loads from DDR, below.
Other registers hold data the simulator does not reproduce, and are not
compared:
- memory contents;
- CONTROL's status bits, which read 0x800B on silicon and 0x8 here;
- the CFG reset value.

The simulator run starts with CONTROL = 0, the silicon reset value, so absolute
counts are compared as well as differences.

## AM62x

**Board:** a PocketBeagle 2, PRUSS at 250 MHz, Linux remoteproc, clpru 2.3.3
`-v3`, 3 runs per program.

**Result:** 35 of 35 programs match. Every CYCLE read is identical to the
simulator, and identical across runs (`am62x/compare.txt`).

**Files in `am62x/`:** the sources, `index.json`, `results.jsonl` (raw r0-r29 per
run), and `compare.txt`.

**Not run:** the declared-window precedence tests (`write_latency`,
`per_word_latency` and `write_per_word_latency`). They bring their own config
file and check how it is read, not silicon timing. The AM243x burst tests are
not AM62x programs; their numbers come from an LP-AM243 (#84). Tests that run
no PRU program are not captured.

## AM335x (`am335x_profile/`)

**Source:** `tests/test_am335x_profile.py`, generated with targets `AM335x AM62x`.
Its AM62x programs are the misaligned-store and CTRL-burst comparisons, run on
the AM62x board above.

**Boards:** the directory holds 65 AM335x programs (`am335x_*`) and 8 AM62x
ones (`am62x_*`); each set runs on its own board, 3 runs per program, and both
append to one `results.jsonl`. The AM335x board is a BeagleBone Black, PRU-ICSS
at 200 MHz, Linux remoteproc, clpru 2.3.3 `-v3`. AM335x remoteproc needs a
resource table, which `gen_cases.py` adds to the AM335x sources only, so use
the explicit globs:

    # on the BeagleBone Black
    CMD_DIR=/path/to/cmd/files sh harness/build_cases.sh am335x am335x_profile/am335x_*.asm
    python3 harness/run_cases.py 0 3 am335x_profile/am335x_pru0_*.out >  am335x_profile/results.jsonl
    python3 harness/run_cases.py 1 3 am335x_profile/am335x_pru1_*.out >> am335x_profile/results.jsonl
    # on the AM62x board
    CMD_DIR=/path/to/cmd/files sh harness/build_cases.sh am62x am335x_profile/am62x_*.asm
    python3 harness/run_cases.py 0 3 am335x_profile/am62x_pru0_*.out >> am335x_profile/results.jsonl
    python3 harness/run_cases.py 1 3 am335x_profile/am62x_pru1_*.out >> am335x_profile/results.jsonl

Skip a `run_cases.py` line whose glob matches nothing.

**Result:** all 73 programs pass and `compare.py` exits 0. `compare.py` checks
timing registers only; for the three scratchpad XCHG programs
(`test_am335x_scratchpad_xchg_reads_without_writing`), r10 and r11 read
0x11111111 in every run, as the test asserts.
- 61 have every CYCLE read identical to the simulator and across runs; that
  includes CYCLE read as word 1, 2 or 3 of a burst, 2 cycles per word as on
  AM62x.
- 3 are the isolated DDR reads (`_25`-`_27`), which vary by a few cycles from
  run to run. `gen_cases.py` gives every program that loads from AM335x DDR a
  `timing_tolerance` of 4 cycles in `index.json`, the widest spread in
  `ddr_isolated_10_runs.jsonl` (10 more runs of each: 32 B 59-60, 4 B 52-53,
  64 B 64-68). It applies to the CYCLE samples taken after the DDR load
  (`"tolerant"`); the sample before it stays exact, so the tolerance bounds the
  measured latency. The supplemental runs are checked together with the full
  set, which `compare.py` needs to find every case:

      python docs/silicon/harness/compare.py docs/silicon/am335x_profile \
          docs/silicon/am335x_profile/results.jsonl \
          docs/silicon/am335x_profile/ddr_isolated_10_runs.jsonl

  The model uses the commonest cost: 48 / 55 / 63 for 4 / 32 / 64 B.
- 9 have no CYCLE read, so `compare.py` checks only their marker: `_30` (CRC),
  `_43` (MAC), `_44`-`_46` (scratchpad banks), `_47`-`_49` (scratchpad XCHG)
  and `_56` (SYSCFG through C4). Checked
  by hand, their raw words equal the simulator's apart from r27, which holds
  CONTROL (silicon reads 0x800B, the simulator 0x8: its status bits are not
  modelled), and, in `_56`, the SYSCFG reset value the test reads back.

**Not run:**
- The fault tests. They check that unmodelled blocks are left unmapped.
- The C29/C30 tests. In the simulator these point at unmapped addresses.
- The C31 test. It stores to DDR, which on the board is Linux's memory.

The probes below cover C29-C31 on silicon instead.

**`probes/`:** standalone sources, built with `clpru -v3` and `AM335x_PRU.cmd` and
run with `run_probe.py ELF RUNS NWORDS` (both PRUs must be offline:
`ctbir_index.asm` writes PRU1's data RAM, and `run_probe.py` refuses to start
if either core is running; it exits 1 if a run times out or a cleanup step
fails), plus the raw words from 3 runs:
- `c29_c31.asm` (18 words): each entry is read through LBCO and the candidate
  address through LBBO.
  - r2/r3 (C29) equal r4/r5 (EDMA TPCC, 0x49000000).
  - r6/r7 (C30, pointer 0x3000) equal r8/r9 (OCMC RAM, 0x40300000).
  - r10/r11 (C31, pointer 0x0080) equal r12/r13 (DDR 0x80008000), not r14/r15
    (DDR 0x80000000), so the pointer is applied.
  - r16-r19 repeat C31 with pointer 0x0090. Both reads gave zeros there, so
    that pair settles nothing.
  All three runs read identical words.
- `ctbir_index.asm` (4 words): how many CTBIR block-index bits C24 and C25
  use. Index 0x08 and 0x18 read the same word (0x800 + offset), index 0x10
  reads offset 0, and C25 with index 0x10 reads 0x2000: four bits, not eight.
  3 runs, identical.
- `c29_pointer.asm` (12 words): C29 with a nonzero pointer, which `c29_c31.asm`
  leaves at 0.
  - r2/r3 (C29, pointer 0x0001) equal r4/r5 (TPCC + 0x100), not r6/r7
    (TPCC + 0: 0x40014C00, 0x03224445).
  - r8/r9 (C29, pointer 0x0010, offset 4) equal r10/r11 (TPCC + 0x1004), not
    r12/r13 (TPCC + 4: 0x03224445, 0).
  The matching words are zeros, so this shows that the pointer is applied, and
  that the result is consistent with 0x49000000 + (pointer << 8); it cannot
  tell that address from another that also reads zero. 3 runs, identical.
- `ddr_reads.asm` (96 words): 32 back-to-back reads of 0x80000000 at each of
  4, 32 and 64 bytes. Each word is the cost of one read plus the 4-cycle CYCLE
  read around it.
- `scratchpad.asm` (6 words): bank 10 XCHG, and the scratchpad shift set from
  firmware through `SPP.XFR_SHIFT_EN`. It restores SPP before HALT.
  - r10 (0x11111111) is the slot's old value, returned by the XCHG, and r11
    (0x11111111) is the slot read back after it: XCHG did not write the bank.
  - r12 (2) is SPP read back with the shift on. r13 (0xA5A55A5A) is slot 9 and
    r14 (0) slot 5 after an XOUT of r5 with R0 = 4, so the shift moved it by
    four registers. r15 (0) is SPP read back after clearing the bit.
  3 runs, identical.

## History

The first measurements behind #123 and #124 used hand-written probes. One of them included a
routine copied from a firmware project whose license does not allow
redistribution, so the probes are not attached. Instead, every sequence they
measured became a test, and the tests' own programs are what ran here.

Running the tests this way also showed that each word after the first of a CTRL
load or store costs 2 cycles: a setup load in one test cost 3 cycles more than
modelled. That cost is now modelled with `pru_ctrl_per_word_latency`.

Finding timing registers from the bus, rather than from the source text, then
showed that a burst reads its words one after another: CYCLE as word 1, 2 or 3
of a load reads 2, 4 or 6 cycles after the first word. The old comparator had
skipped those registers. Three loads were added to measure words 1 and 2, and
that sampling is now modelled.
