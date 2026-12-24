#!/usr/bin/env python3
"""Compare silicon r0-r29 with the simulator.

    python docs/silicon/harness/compare.py CASEDIR RESULTS.jsonl...

Timing registers are the case's "timing" list in index.json: every register
that received the CYCLE register (CTRL +0x0C) from a load in the simulator
run, whatever the base register or constant. They must be identical to the
simulator and identical across runs. Other registers hold data the simulator
does not reproduce (memory contents, CONTROL's read-only status bits, the CFG
reset value) and are only counted.

Exits 1 if any case in index.json has no result line or no marker, a timing
register that differs from the simulator, or a timing register that varies
between runs.
"""
import json
import os
import sys

casedir = sys.argv[1]
index = {c["name"]: c for c in json.load(open(os.path.join(casedir, "index.json")))}
failed = 0
seen = set()
for path in sys.argv[2:]:
    total = timing_ok = all_ok = 0
    for line in open(path):
        r = json.loads(line)
        c = index[r["elf"][:-4]]
        seen.add(c["name"])
        runs = r["runs"]
        total += 1
        test = c["tests"][0].split("::")[1]
        if not runs or any(x is None for x in runs):
            print(f"{c['name']} {test}: NO MARKER")
            failed += 1
            continue
        timing = c["timing"]
        t_stable = all(x[i] == runs[0][i] for x in runs for i in timing)
        tdiff = [i for i in timing if c["sim"][i] != runs[0][i]]
        ok = t_stable and not tdiff
        timing_ok += ok
        all_ok += ok and all(x == c["sim"] for x in runs)
        if not ok:
            failed += 1
            print(f"{c['name']} {test}: {'stable' if t_stable else 'VARIES'}")
            for i in timing:
                s, h = c["sim"][i], runs[0][i]
                print(f"    r{i}: sim {s}  silicon {h}{'' if s == h else '   <--'}")
            if not t_stable:
                for k, x in enumerate(runs[1:], 1):
                    print(f"    run{k} differs at",
                          [f"r{i}" for i in timing if x[i] != runs[0][i]])
    print(f"{path}: {timing_ok}/{total} cases: every CYCLE read identical and stable; "
          f"{all_ok}/{total} identical in all 30 registers")
for name in sorted(set(index) - seen):
    print(f"{name} {index[name]['tests'][0].split('::')[1]}: NO RESULT")
    failed += 1
print(f"{len(seen)}/{len(index)} cases in index.json have results")
sys.exit(1 if failed else 0)
