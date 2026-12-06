#!/usr/bin/env python3
"""Run one probe ELF on PRU0 through remoteproc and print its result words.

    python3 run_probe.py ELF RUNS NWORDS    (on the board, as root)

The probe stores NWORDS words at data RAM 0x200 and 0xC0FFEE00 at 0x1F0.
Both are zeroed before each start. Restores the firmware name; the core is
left offline.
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
PRUSS, NAME, FW = 0x4A300000, "4a334000.pru", "pru-sim-probe.out"
elf, runs, nwords = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
rp = next(f"/sys/class/remoteproc/{d}" for d in os.listdir("/sys/class/remoteproc")
          if open(f"/sys/class/remoteproc/{d}/name").read().strip() == NAME)


def setstate(s):
    with open(rp + "/state", "w") as f:
        f.write(s)


orig = open(rp + "/firmware").read().strip()
shutil.copy(elf, "/lib/firmware/" + FW)
fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
m = mmap.mmap(fd, 0x2000, offset=PRUSS)
out = []
try:
    if open(rp + "/state").read().strip() == "running":
        setstate("stop")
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
    if open(rp + "/state").read().strip() == "running":
        setstate("stop")
    with open(rp + "/firmware", "w") as f:
        f.write(orig)
    os.remove("/lib/firmware/" + FW)
    m.close()
    os.close(fd)
print(json.dumps(out))
