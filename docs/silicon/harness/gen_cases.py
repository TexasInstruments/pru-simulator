#!/usr/bin/env python3
"""Turn the programs a test run captured into clpru sources for silicon.

    python docs/silicon/harness/gen_cases.py CAPTURED.json OUTDIR TARGET...

Keeps each distinct (target, core, program) that:
  - was loaded by a simulator built from a stock preset in config/ (a
    test's own config file checks how config is read, not silicon),
  - ran to HALT in the simulator without a fault,
  - needed no host-side setup (no bus or scratchpad write, and no scratchpad
    shift turned on, from outside the program),
  - stored only inside the PRU-ICSS (below 0x40000), and
  - loaded only inside the PRU-ICSS, or on AM335x from the DDR window.
Everything else (fault tests, programs that preload memory, CTRL windows
declared by a test's own config) checks a modelling choice, not silicon.
The emitted program is then replayed in the simulator exactly as it will run
on the board (prefix, CONTROL = 0). If any replay stores or loads outside
those bounds, uses the XFR2VBUS bus, does not halt cleanly at its final
HALT, or leaves C24 away from its reset mapping (the epilogue stores through
C24), or a program does not end in HALT or defines the label main, the run
lists them and exits 1 without writing. The simulator is not a sandbox:
these checks catch mistakes, so only run reviewed programs.

Each source is the test's program with a prefix and an epilogue:
  prefix:   r0-r29 zeroed (silicon keeps registers across a restart; the
            simulator starts them at 0); CTBIR0 = 0, so C24 is the core's own
            data RAM, its reset value, which the simulator assumes;
  epilogue: in place of the final HALT, r0-r29 are stored to data RAM 0x80
            and 0xC0FFEE00 to 0xFC, then HALT.
Once the whole set is built, earlier generated sources and builds
(TARGET_CORE_NN.asm/.obj/.out) for the targets named are removed from OUTDIR
and the new set written; nothing else there is touched, and a run that fails
before then leaves OUTDIR as it was.
The same instruction stream, up to the epilogue, also runs in the simulator,
starting with CONTROL = 0 (COUNTER_ENABLE off, the silicon reset value), and
OUTDIR/index.json records its r0-r29, every test that ran the program, and
"timing": the registers that received the CYCLE register (CTRL +0x0C) from a
load, found by watching the simulator's bus, whatever the base register or
constant. compare.py checks those. A program that loads from AM335x DDR also
gets "timing_tolerance": DDR_TOLERANCE cycles and "tolerant": the timing
registers filled after its first DDR load, since those reads vary between
runs on silicon. Registers filled before it stay exact, so the tolerance
bounds the measured latency, not each timestamp.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.getcwd())          # run from the repository root
from simulator import Simulator          # noqa: E402

CONFIG_DIR = os.path.abspath("config")

CTRL = {"pru0": 0x22000, "pru1": 0x24000}
RSC = """    .sect   ".resource_table:retain", RW
    .retain
    .global ||pru_remoteproc_ResourceTable||
||pru_remoteproc_ResourceTable||:
    .bits   1,32
    .bits   0,32
    .bits   0,32
    .bits   0,32
    .bits   0,32
"""


# AM335x isolated DDR reads, 10 runs each on a BeagleBone Black
# (am335x_profile/ddr_isolated_10_runs.jsonl): 32 B 59-60, 4 B 52-53, 64 B
# 64-68 cycles, the widest spread being 4.
DDR_TOLERANCE = 4


def is_ddr(x, a):
    return x["target"] == "AM335x" and 0x80000000 <= a < 0x80100000


def runs_on_silicon(x):
    if os.path.dirname(os.path.abspath(x["config"])) != CONFIG_DIR:
        return False
    if x["errors"] or not x["halted"] or x["fault"] or x["host_writes"]:
        return False
    if any(a + n > 0x40000 for a, n in x["writes"]):
        return False
    return all(a + n <= 0x40000 or is_ddr(x, a) for a, n in x["reads"])


def run_watching_cycle(sim, core, is_ddr=lambda a: False, limit=50_000):
    """Run *core* to HALT; return the registers that loaded CTRL +0x0C, those
    of them loaded after the first read for which *is_ddr* is true, and every
    access: {"reads", "writes", "vbus"}, each a list of (address, length),
    and "error", what the simulator raised, if anything."""
    pru, cycle = sim.cores[core], CTRL[core] + 0x0C
    bus = pru.memory
    reads, orig = [], bus.read
    seen = {"reads": [], "writes": [], "vbus": [], "error": None}

    def watch(addr, length, **kw):
        reads.append((addr, length))
        seen["reads"].append((addr, length))
        return orig(addr, length, **kw)

    def watch_write(addr, data, _orig=bus.write, **kw):
        seen["writes"].append((addr, len(data)))
        return _orig(addr, data, **kw)

    def watch_vbus(orig_fn):
        def f(addr, data_or_len, *a, **kw):
            n = data_or_len if isinstance(data_or_len, int) else len(data_or_len)
            seen["vbus"].append((addr, n))
            return orig_fn(addr, data_or_len, *a, **kw)
        return f

    bus.read, bus.write = watch, watch_write
    pru.vbus_memory.read = watch_vbus(pru.vbus_memory.read)
    pru.vbus_memory.write = watch_vbus(pru.vbus_memory.write)
    timing, after_ddr, ddr_seen = set(), set(), False
    try:
        for _ in range(limit):
            if pru.halted:
                break
            instr = pru.instructions[pru.pc]
            reads.clear()
            try:
                pru.step()
            except Exception as e:       # e.g. an access to an unmapped address
                seen["error"] = str(e)
                break
            if instr.opcode not in ("LBBO", "LBCO"):
                continue
            ddr_now = any(is_ddr(addr) for addr, _ in reads)
            dst = instr.operands[0]
            first = dst.index * 4 + dst.offset // 8
            for addr, length in reads:
                if addr < cycle + 4 and cycle < addr + length:
                    for b in range(max(addr, cycle), min(addr + length, cycle + 4)):
                        timing.add((first + b - addr) // 4)
                        if ddr_seen:
                            after_ddr.add((first + b - addr) // 4)
            ddr_seen = ddr_seen or ddr_now
    finally:
        del bus.read, bus.write, pru.vbus_memory.read, pru.vbus_memory.write
    return sorted(timing), sorted(after_ddr), seen


def replay_problem(x, sim, seen):
    """Why the replay of *x* must not run on a board, or None."""
    pru = sim.cores[x["core"]]
    if seen["vbus"]:
        return "uses the XFR2VBUS bus"
    if seen["error"] or not pru.halted or pru.fault is not None:
        return "does not halt cleanly"
    if pru.pc != len(pru.instructions) - 1:
        # Only the final HALT becomes the epilogue; an earlier one would stop
        # the board run before the results are stored.
        return "halts before its final HALT"
    if any(a + n > 0x40000 for a, n in seen["writes"]):
        return "stores outside the PRU-ICSS"
    if not all(a + n <= 0x40000 or is_ddr(x, a) for a, n in seen["reads"]):
        return "loads outside the PRU-ICSS and DDR window"
    reset = Simulator(os.path.join(CONFIG_DIR, os.path.basename(x["config"])))
    c24 = reset.cores[x["core"]].constant_table.resolve(24)
    if sim.cores[x["core"]].constant_table.resolve(24) != c24:
        return "leaves C24 remapped, so the epilogue's stores would miss"
    # Only the epilogue may write the completion marker: a body store there
    # could let the runner collect results before the epilogue has run.
    marker = c24 + 0xFC
    if any(a < marker + 4 and a + n > marker for a, n in seen["writes"]):
        return "stores to the completion-marker word"
    return None


def main():
    captured, outdir, targets = sys.argv[1], sys.argv[2], set(sys.argv[3:])
    records = [x for x in json.load(open(captured)) if x["target"] in targets]
    tests, keep = {}, {}
    for x in records:
        key = (x["target"], x["core"], x["source"])
        tests.setdefault(key, set()).add(x["test"])
        if runs_on_silicon(x):
            keep.setdefault(key, x)
    index, sources = [], {}
    # Named by position: first test, then core and source to break ties, so
    # the names do not depend on the order the programs were captured in.
    order = sorted(keep.items(), key=lambda kv: (min(tests[kv[0]]), kv[0][1], kv[0][2]))
    refused, i = [], 0
    for key, x in order:
        # The epilogue replaces the final HALT. Trailing blank and comment
        # lines go, trailing directives (.endasmfunc) stay after the epilogue,
        # and a label on the HALT's line stays, so branches to it reach the
        # epilogue.
        lines, tail = x["source"].strip().splitlines(), []
        while lines and (not re.split(r";|//", lines[-1])[0].strip()
                         or lines[-1].strip().startswith(".")):
            line = lines.pop()
            if line.strip().startswith("."):
                tail.insert(0, line.strip())
        last = re.split(r";|//", lines[-1])[0].strip() if lines else ""
        m = re.fullmatch(r"(?:([A-Za-z_.$][\w.$]*):\s*)?halt", last, re.IGNORECASE)
        if not m:
            refused.append(f"{min(tests[key])}: does not end in HALT")
            continue
        if any(re.match(r"\s*(\|\|)?main(\|\|)?\s*:", l, re.IGNORECASE) for l in lines):
            refused.append(f"{min(tests[key])}: defines the label main, the emitted entry point")
            continue
        lines = lines[:-1] + ([m.group(1) + ":"] if m.group(1) else [])
        pre = ["zero &r0, 120", f"ldi32 r0, {CTRL[x['core']]:#x}", "ldi r1, 0",
               "sbbo &r1, r0, 0x20, 4", "ldi r0, 0"]
        body = pre + lines
        post = ["sbco &r0, c24, 0x80, 120", "ldi32 r0, 0xC0FFEE00",
                "sbco &r0, c24, 0xFC, 4", "halt"]
        sim = Simulator(os.path.join(CONFIG_DIR, os.path.basename(x["config"])))
        sim.memory.write(CTRL[x["core"]], bytes(4))
        assert sim.load(x["core"], "\n".join(body + ["halt"] + tail)) == []
        timing, after_ddr, seen = run_watching_cycle(sim, x["core"], lambda a: is_ddr(x, a))
        problem = replay_problem(x, sim, seen)
        if problem:
            refused.append(f"{min(tests[key])}: {problem}")
            continue
        regs = sim.registers(x["core"])
        name = f"{x['target'].lower()}_{x['core']}_{i:02d}"
        i += 1
        asm = [f"; {t}" for t in sorted(tests[key])] + [f"; {x['target']} {x['core'].upper()}", ""]
        if x["target"] == "AM335x":
            asm.append(RSC)
        asm += ['    .sect   ".text:main"', "    .global ||main||", "||main||:"]
        asm += [l if l.endswith(":") else "    " + l for l in body + post + tail]
        sources[f"{name}.asm"] = "\n".join(asm) + "\n"
        case = {"name": name, "target": x["target"], "core": x["core"],
                "tests": sorted(tests[key]), "timing": timing,
                "sim": [regs[r] for r in range(30)]}
        if after_ddr:
            case["timing_tolerance"] = DDR_TOLERANCE
            case["tolerant"] = after_ddr
        index.append(case)
    # A program the capture accepted but this run cannot emit would vanish
    # from the set without notice, so the run fails instead, writing nothing.
    if refused:
        sys.exit("not written; dropped after replay:\n  " + "\n  ".join(refused))
    # A target with no program here would have its earlier set deleted below,
    # for instance from a capture of only some of the tests.
    empty = sorted(t for t in targets if not any(c["target"] == t for c in index))
    if empty:
        sys.exit(f"not written; no programs for {' '.join(empty)} in {captured}")
    # Everything is built; only now replace the earlier output. That output's
    # generated sources and builds for these targets go first, so a program
    # removed or renumbered since cannot be left behind for the board's
    # globs. Results and other files in the directory stay. A run that fails
    # above leaves the earlier set untouched.
    os.makedirs(outdir, exist_ok=True)
    generated = re.compile(r"(%s)_pru[01]_\d+\.(asm|obj|out)" %
                           "|".join(re.escape(t.lower()) for t in targets))
    for f in os.listdir(outdir):
        if generated.fullmatch(f):
            os.remove(os.path.join(outdir, f))
    for fname, text in sources.items():
        with open(os.path.join(outdir, fname), "w") as f:
            f.write(text)
    with open(os.path.join(outdir, "index.json"), "w") as f:
        json.dump(index, f, indent=1)
    skipped = sorted({t for k, ts in tests.items() if k not in keep for t in ts}
                     - {t for k in keep for t in tests[k]})
    print(f"{len(index)} programs, covering {sum(len(c['tests']) for c in index)} test cases")
    print("not run on silicon:", *skipped, sep="\n  ")


main()
