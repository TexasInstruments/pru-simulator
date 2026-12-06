# Silicon checks for the CTRL timing tests

The tests in `tests/test_pru_ctrl_counter_enable.py` are checked against silicon
by running their own PRU programs on a board and comparing registers with the
simulator.

## How it works

1. **Capture.** Run the tests with the capture plugin. It records every program a
   test loads, with the target, the core, the simulator's final state, and every
   address the program touched:

       CAPTURE_OUT=captured.json PYTHONPATH=docs/silicon/harness \
           python -m pytest -p capture_plugin tests/test_pru_ctrl_counter_enable.py

2. **Generate.** `gen_cases.py` keeps the programs that silicon can run unchanged.
   The selection rules are in its docstring: the program halts cleanly, needs no
   host-side setup, and touches only safe memory. It writes one clpru source per
   program. Each source is the test's program plus a fixed prefix and epilogue:
   the prefix zeroes r0-r29, and the epilogue stores r0-r29 to data RAM. The same
   instruction stream also runs in the simulator, and `index.json` records the
   simulator's registers and the tests that use the program:

       python docs/silicon/harness/gen_cases.py captured.json docs/silicon/am62x AM62x

3. **Run on the board** (as root, with nothing else using the PRU):

       CMD_DIR=... sh build_cases.sh am62x am62x/*.asm
       python3 run_cases.py 0 3 am62x/*_pru0_*.out >  results.jsonl
       python3 run_cases.py 1 3 am62x/*_pru1_*.out >> results.jsonl

   Before each start, `run_cases.py` zeroes the result area, so a run can only
   report its own words.

4. **Compare:**

       python docs/silicon/harness/compare.py docs/silicon/am62x docs/silicon/am62x/results.jsonl

**What must match:** every CYCLE read in the program (an LBBO from CTRL +0x0C, or
an LBCO through C11), exactly and in every run. Other registers hold data the
simulator does not reproduce, and are not compared:
- memory contents;
- CONTROL's status bits, which read 0x800B on silicon and 0x8 here;
- the CFG reset value.

The simulator run starts with CONTROL = 0, the silicon reset value, so absolute
counts are compared as well as differences.

## AM62x

**Board:** a PocketBeagle 2, PRUSS at 250 MHz, Linux remoteproc, clpru 2.3.3
`-v3`, 3 runs per program.

**Result:** 30 of 30 programs match. Every CYCLE read is identical to the
simulator, and identical across runs (`am62x/compare.txt`).

**Files in `am62x/`:** the sources, `index.json`, `results.jsonl` (raw r0-r29 per
run), and `compare.txt`.

**Not run:** the `write_latency` precedence tests. They check how a test's own
config is read, not silicon timing. Tests that run no PRU program are not
captured.

## History

The first measurements behind #123 used hand-written probes. One of them included a
routine copied from a firmware project whose license does not allow
redistribution, so the probes are not attached. Instead, every sequence they
measured became a test, and the tests' own programs are what ran here.

Running the tests this way also showed that each word after the first of a CTRL
load or store costs 2 cycles: a setup load in one test cost 3 cycles more than
modelled. That cost is now modelled with `pru_ctrl_per_word_latency`.
