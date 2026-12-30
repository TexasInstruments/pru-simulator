#!/usr/bin/env python3
"""Compare silicon r0-r29 with the simulator.

    python docs/silicon/harness/compare.py CASEDIR RESULTS.jsonl...

Timing registers are the case's "timing" list in index.json: every register
that received the CYCLE register (CTRL +0x0C) from a load in the simulator
run, whatever the base register or constant. They must be identical to the
simulator and identical across runs, except the "tolerant" registers of a
case with a "timing_tolerance" (those filled after an AM335x DDR load): every
run of those must be within that many cycles of the simulator. The case's
other timing registers, the samples before the DDR load, stay exact, so the
tolerance bounds the measured latency. Other registers hold data the simulator does not
reproduce (memory contents, CONTROL's read-only status bits, the CFG reset
value) and are only counted. A case with no timing registers (no CYCLE read)
is checked for its marker only, and counted as such.

Exits 1 if any case in index.json has no result line or no marker, a timing
register outside the simulator's value (or its tolerance), or, without a
tolerance, a timing register that varies between runs.
"""
import json
import os
import sys

casedir = sys.argv[1]
index = {c["name"]: c for c in json.load(open(os.path.join(casedir, "index.json")))}
failed = 0
seen = set()
for path in sys.argv[2:]:
    total = timing_ok = all_ok = marker_only = within_tol = 0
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
        tol = c.get("timing_tolerance", 0)
        loose = set(c.get("tolerant", [])) if tol else set()
        exact = [i for i in timing if i not in loose]
        marker_only += not timing
        t_stable = all(x[i] == runs[0][i] for x in runs for i in timing)
        tdiff = [i for i in timing if c["sim"][i] != runs[0][i]]
        ok = (all(x[i] == c["sim"][i] for x in runs for i in exact)
              and all(abs(x[i] - c["sim"][i]) <= tol for x in runs for i in loose))
        within_tol += ok and bool(loose) and not (t_stable and not tdiff)
        timing_ok += ok
        all_ok += ok and all(x == c["sim"] for x in runs)
        if not ok:
            failed += 1
            print(f"{c['name']} {test}: {'stable' if t_stable else 'VARIES'}"
                  + (f", outside ±{tol}" if tol else ""))
            for i in timing:
                s, h = c["sim"][i], runs[0][i]
                print(f"    r{i}: sim {s}  silicon {h}{'' if s == h else '   <--'}")
            if not t_stable:
                for k, x in enumerate(runs[1:], 1):
                    print(f"    run{k} differs at",
                          [f"r{i}" for i in timing if x[i] != runs[0][i]])
    print(f"{path}: {timing_ok}/{total} cases pass ({within_tol} of them within their "
          f"DDR tolerance, not identical; {marker_only} have no CYCLE read and are "
          f"checked for their marker only); {all_ok}/{total} identical in all 30 registers")
for name in sorted(set(index) - seen):
    print(f"{name} {index[name]['tests'][0].split('::')[1]}: NO RESULT")
    failed += 1
print(f"{len(seen)}/{len(index)} cases in index.json have results")
sys.exit(1 if failed else 0)
