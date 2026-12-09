#!/usr/bin/env python3
"""Turn the programs a test run captured into clpru sources for silicon.

    python docs/silicon/harness/gen_cases.py CAPTURED.json OUTDIR TARGET...

Keeps each distinct (target, core, program) that:
  - was loaded by a simulator built from a stock preset in config/ (a
    test's own config file checks how config is read, not silicon),
  - ran to HALT in the simulator without a fault,
  - needed no host-side setup (no bus write from outside the program),
  - stored only inside the PRU-ICSS (below 0x40000), and
  - loaded only inside the PRU-ICSS, or on AM335x from the DDR window.
Everything else (fault tests, programs that preload memory, CTRL windows
declared by a test's own config) checks a modelling choice, not silicon.

Each source is the test's program with a prefix and an epilogue:
  prefix:   r0-r29 zeroed (silicon keeps registers across a restart; the
            simulator starts them at 0); CTBIR0 = 0, so C24 is the core's own
            data RAM, its reset value, which the simulator assumes;
  epilogue: in place of the final HALT, r0-r29 are stored to data RAM 0x80
            and 0xC0FFEE00 to 0xFC, then HALT.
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
    """Run *core* to HALT; return the registers that loaded CTRL +0x0C, and
    those of them loaded after the first read for which *is_ddr* is true."""
    pru, cycle = sim.cores[core], CTRL[core] + 0x0C
    bus = pru.memory
    reads, orig = [], bus.read

    def watch(addr, length, **kw):
        reads.append((addr, length))
        return orig(addr, length, **kw)

    bus.read = watch
    timing, after_ddr, ddr_seen = set(), set(), False
    try:
        for _ in range(limit):
            if pru.halted:
                break
            instr = pru.instructions[pru.pc]
            reads.clear()
            pru.step()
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
        del bus.read
    assert pru.halted and pru.fault is None
    return sorted(timing), sorted(after_ddr)


def main():
    captured, outdir, targets = sys.argv[1], sys.argv[2], set(sys.argv[3:])
    records = [x for x in json.load(open(captured)) if x["target"] in targets]
    tests, keep = {}, {}
    for x in records:
        key = (x["target"], x["core"], x["source"])
        tests.setdefault(key, set()).add(x["test"])
        if runs_on_silicon(x):
            keep.setdefault(key, x)
    os.makedirs(outdir, exist_ok=True)
    index = []
    for i, (key, x) in enumerate(sorted(keep.items(), key=lambda kv: min(tests[kv[0]]))):
        lines = x["source"].strip().splitlines()
        assert lines[-1].strip() == "halt"
        pre = ["zero &r0, 120", f"ldi32 r0, {CTRL[x['core']]:#x}", "ldi r1, 0",
               "sbbo &r1, r0, 0x20, 4", "ldi r0, 0"]
        body = pre + lines[:-1]
        post = ["sbco &r0, c24, 0x80, 120", "ldi32 r0, 0xC0FFEE00",
                "sbco &r0, c24, 0xFC, 4", "halt"]
        sim = Simulator(os.path.join(CONFIG_DIR, os.path.basename(x["config"])))
        sim.memory.write(CTRL[x["core"]], bytes(4))
        assert sim.load(x["core"], "\n".join(body + ["halt"])) == []
        timing, after_ddr = run_watching_cycle(sim, x["core"], lambda a: is_ddr(x, a))
        regs = sim.registers(x["core"])
        name = f"{x['target'].lower()}_{x['core']}_{i:02d}"
        asm = [f"; {t}" for t in sorted(tests[key])] + [f"; {x['target']} {x['core'].upper()}", ""]
        if x["target"] == "AM335x":
            asm.append(RSC)
        asm += ['    .sect   ".text:main"', "    .global ||main||", "||main||:"]
        asm += [l if l.endswith(":") else "    " + l for l in body + post]
        with open(os.path.join(outdir, f"{name}.asm"), "w") as f:
            f.write("\n".join(asm) + "\n")
        case = {"name": name, "target": x["target"], "core": x["core"],
                "tests": sorted(tests[key]), "timing": timing,
                "sim": [regs[r] for r in range(30)]}
        if after_ddr:
            case["timing_tolerance"] = DDR_TOLERANCE
            case["tolerant"] = after_ddr
        index.append(case)
    with open(os.path.join(outdir, "index.json"), "w") as f:
        json.dump(index, f, indent=1)
    skipped = sorted({t for k, ts in tests.items() if k not in keep for t in ts}
                     - {t for k in keep for t in tests[k]})
    print(f"{len(index)} programs, covering {sum(len(c['tests']) for c in index)} test cases")
    print("not run on silicon:", *skipped, sep="\n  ")


main()
