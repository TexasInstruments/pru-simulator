#!/usr/bin/env python3
"""Run one probe ELF on PRU0 through remoteproc and print its result words.

    python3 run_probe.py ELF RUNS NWORDS    (on the board, as root)

The probe stores NWORDS words at data RAM 0x200 and 0xC0FFEE00 at 0x1F0.
Both are zeroed before each start. Restores the firmware name; the core is
left offline. The ELF goes to a firmware file named for this process, created
only if absent and removed afterwards.
"""
import json
import mmap
import os
import shutil
import struct
import sys
import time

with open("/proc/device-tree/compatible", "rb") as f:
    assert b"am33xx" in f.read(), "AM335x only"
PRUSS, NAME = 0x4A300000, "4a334000.pru"
FW = f"pru-sim-probe-{os.getpid()}.out"
FW_PATH = "/lib/firmware/" + FW
elf, runs, nwords = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
rp = next(f"/sys/class/remoteproc/{d}" for d in os.listdir("/sys/class/remoteproc")
          if open(f"/sys/class/remoteproc/{d}/name").read().strip() == NAME)


def setstate(s):
    with open(rp + "/state", "w") as f:
        f.write(s)


orig = open(rp + "/firmware").read().strip()
# Refuse a core that is already running: its firmware is not ours to stop.
# Every later stop is of a core this script started.
initial = open(rp + "/state").read().strip()
if initial != "offline":
    sys.exit(f"{rp} is {initial}; stop it first (echo stop > {rp}/state)")
os.close(os.open(FW_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
fd = m = None
out = []
try:
    shutil.copyfile(elf, FW_PATH)
    fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
    m = mmap.mmap(fd, 0x2000, offset=PRUSS)
    with open(rp + "/firmware", "w") as f:
        f.write(FW)
    for _ in range(runs):
        m[0x1F0:0x200 + 4 * nwords] = bytes(0x10 + 4 * nwords)
        setstate("start")
        t = time.time()
        while struct.unpack_from("<I", m, 0x1F0)[0] != 0xC0FFEE00 and time.time() - t < 2:
            time.sleep(0.005)
        ok = struct.unpack_from("<I", m, 0x1F0)[0] == 0xC0FFEE00
        out.append(list(struct.unpack_from(f"<{nwords}I", m, 0x200)) if ok else None)
        setstate("stop")
finally:
    # Each step on its own, so one failing cannot skip the rest: a core left
    # crashed or running is stopped, then the firmware name is restored, and
    # the temporary firmware file is always removed.
    try:
        if open(rp + "/state").read().strip() != "offline":
            setstate("stop")
    except OSError as e:
        print(f"could not stop {rp}: {e}", file=sys.stderr)
    try:
        with open(rp + "/firmware", "w") as f:
            f.write(orig)
    except OSError as e:
        print(f"could not restore {rp}/firmware to {orig}: {e}", file=sys.stderr)
    os.remove(FW_PATH)
    if m is not None:
        m.close()
    if fd is not None:
        os.close(fd)
print(json.dumps(out))
