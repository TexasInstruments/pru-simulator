#!/usr/bin/env python3
"""Run PRU probe ELFs through Linux remoteproc and read back r0-r29.

    python3 run_cases.py CORE RUNS ELF...   (on the board, as root, with
                                            nothing else using that PRU)

Each ELF stores r0-r29 at its data RAM 0x80 and 0xC0FFEE00 at 0xFC before
HALT. Before every start the result area is zeroed, so a run can only report
its own words. Prints one JSON object per ELF: {"elf", "runs": [[r0..r29]...]}.
Restores the core's firmware name and leaves the core offline. The ELFs go
to a firmware file named for this process, created only if absent and removed
afterwards; no other file in /lib/firmware is touched. Both PRUs must be
offline: a case may write the other core's data RAM. Exits 1, after the JSON,
if any run timed out (its entry is null) or a cleanup step failed.
"""
import json
import mmap
import os
import shutil
import struct
import sys
import time

with open("/proc/device-tree/compatible", "rb") as f:
    AM335X = b"am33xx" in f.read()
PRUSS = 0x4A300000 if AM335X else 0x30040000
NAMES = ("4a334000.pru", "4a338000.pru") if AM335X else ("30074000.pru", "30078000.pru")
FW = f"pru-sim-case-{os.getpid()}.out"
FW_PATH = "/lib/firmware/" + FW
RESULTS, MARKER, NREGS = 0x80, 0xFC, 30

core, runs, elfs = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3:]
# Each case is built for one SoC: an AM335x source carries a resource table,
# an AM62x one does not. Refuse the other board's cases before starting a core.
# Each case is also built for one core (its name holds _pru0_ or _pru1_).
if core not in (0, 1):
    sys.exit(f"CORE must be 0 or 1, not {core}")
prefix = "am335x_" if AM335X else "am62x_"
wrong = [e for e in elfs if not (os.path.basename(e).startswith(prefix)
                                 and f"_pru{core}_" in os.path.basename(e))]
if wrong:
    sys.exit(f"not {prefix[:-1]} PRU{core} cases, refusing: {' '.join(wrong)}")
procs = {open(f"/sys/class/remoteproc/{d}/name").read().strip(): f"/sys/class/remoteproc/{d}"
         for d in os.listdir("/sys/class/remoteproc")}
rp = procs[NAMES[core]]
dram = 0x2000 * core


def state():
    return open(rp + "/state").read().strip()


def setstate(s):
    with open(rp + "/state", "w") as f:
        f.write(s)


orig_fw = open(rp + "/firmware").read().strip()
# Refuse a core that is already running: its firmware is not ours to stop.
# Every later stop is of a core this script started.
for path in (procs[NAMES[0]], procs[NAMES[1]]):
    initial = open(path + "/state").read().strip()
    if initial != "offline":
        sys.exit(f"{path} is {initial}; stop it first (echo stop > {path}/state)")
os.close(os.open(FW_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
fd = m = None
timeouts, cleanup_failed = 0, False
try:
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    m = mmap.mmap(fd, 0x4000, offset=PRUSS)
    with open(rp + "/firmware", "w") as f:
        f.write(FW)
    for elf in elfs:
        shutil.copyfile(elf, FW_PATH)
        out = []
        for _ in range(runs):
            m[dram + RESULTS:dram + MARKER + 4] = bytes(MARKER + 4 - RESULTS)
            setstate("start")
            t = time.time()
            while (struct.unpack_from("<I", m, dram + MARKER)[0] != 0xC0FFEE00
                   and time.time() - t < 2):
                time.sleep(0.005)
            ok = struct.unpack_from("<I", m, dram + MARKER)[0] == 0xC0FFEE00
            out.append(list(struct.unpack_from(f"<{NREGS}I", m, dram + RESULTS))
                       if ok else None)
            if not ok:
                timeouts += 1
                print(f"{os.path.basename(elf)}: no completion marker", file=sys.stderr)
            setstate("stop")
        print(json.dumps({"elf": os.path.basename(elf), "runs": out}), flush=True)
finally:
    # Each step on its own, so one failing cannot skip the rest: a core left
    # crashed or running is stopped, then the firmware name is restored, and
    # the temporary firmware file is always removed.
    # A failed step is reported and makes the exit status 1; an error from
    # the run itself still propagates.
    try:
        if state() != "offline":
            setstate("stop")
    except OSError as e:
        cleanup_failed = True
        print(f"could not stop {rp}: {e}", file=sys.stderr)
    try:
        with open(rp + "/firmware", "w") as f:
            f.write(orig_fw)
    except OSError as e:
        cleanup_failed = True
        print(f"could not restore {rp}/firmware to {orig_fw}: {e}", file=sys.stderr)
    try:
        os.remove(FW_PATH)
    except OSError as e:
        cleanup_failed = True
        print(f"could not remove {FW_PATH}: {e}", file=sys.stderr)
    if m is not None:
        m.close()
    if fd is not None:
        os.close(fd)
if timeouts or cleanup_failed:
    sys.exit(1)
