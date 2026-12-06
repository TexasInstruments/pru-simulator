#!/usr/bin/env python3
"""Compare silicon r0-r29 with the simulator.

    python docs/silicon/harness/compare.py CASEDIR RESULTS.jsonl...

Timing registers are the destinations of CYCLE reads in the case's source
(LBBO from CTRL +0x0C, or LBCO through C11 at 0x0C); those must match. Other
registers hold data the simulator does not reproduce (memory contents,
CONTROL's read-only status bits, the CFG reset value) and are listed apart.
"""
import json
import os
import re
import sys

CYCLE_READ = re.compile(r"^\s*lbbo &r(\d+)(?:\.w0)?, r28, (?:12|0xc), [24]\s*$|"
                        r"^\s*lbco &r(\d+), c11, (?:12|0xc), 4\s*$", re.I)
casedir = sys.argv[1]
index = {c["name"]: c for c in json.load(open(os.path.join(casedir, "index.json")))}
for path in sys.argv[2:]:
    total = timing_ok = all_ok = 0
    for line in open(path):
        r = json.loads(line)
        c = index[r["elf"][:-4]]
        runs = r["runs"]
        total += 1
        test = c["tests"][0].split("::")[1]
        if any(x is None for x in runs):
            print(f"{c['name']} {test}: NO MARKER"); continue
        src = open(os.path.join(casedir, c["name"] + ".asm")).read().splitlines()
        timing = sorted({int(m.group(1) or m.group(3)) for l in src
                         if (m := CYCLE_READ.match(l))})
        stable = all(x == runs[0] for x in runs)
        diff = {i: (c["sim"][i], runs[0][i]) for i in range(30) if c["sim"][i] != runs[0][i]}
        tdiff = {i: v for i, v in diff.items() if i in timing}
        timing_ok += stable and not tdiff
        all_ok += stable and not diff
        if not stable or tdiff:
            print(f"{c['name']} {test}: {'stable' if stable else 'VARIES'}")
            for i in timing:
                s, h = c["sim"][i], runs[0][i]
                print(f"    r{i}: sim {s}  silicon {h}{'' if s == h else '   <--'}")
            if not stable:
                for k, x in enumerate(runs[1:], 1):
                    print(f"    run{k} differs at", [i for i in range(30) if x[i] != runs[0][i]])
    print(f"{path}: {timing_ok}/{total} cases: every CYCLE read identical and stable; "
          f"{all_ok}/{total} identical in all 30 registers")
