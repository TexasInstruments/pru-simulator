"""pytest plugin: record every program a test runs in the simulator.

For each Simulator a test creates and each core it loads, records the target,
core, source text, final registers, halted/fault state, every address the
program read or wrote while stepping, and any host-side bus writes (setup the
silicon run could not reproduce). Writes CAPTURE_OUT (JSON) at session end.
"""
import json
import os
import sys

import pytest

import simulator
from mem.memory_bus import MemoryBus

_RECORDS = []
_SIMS = []
_STATE = {"stepping": False, "cur": None}

_orig_init = simulator.Simulator.__init__
_orig_load = simulator.Simulator.load
_orig_step = simulator.Simulator.step
_orig_write = MemoryBus.write
_orig_read = MemoryBus.read


def _init(self, *a, **k):
    _STATE["cur"] = None
    _orig_init(self, *a, **k)
    self._cap = {"host_writes": [], "progs": {}, "config": a[0] if a else k.get("config_path")}
    _SIMS.append(self)
    _STATE["cur"] = self


def _load(self, core, source, include_paths=None):
    errs = _orig_load(self, core, source, include_paths)
    self._cap["progs"][core] = {"source": source, "errors": errs, "reads": [], "writes": []}
    return errs


def _step(self, core, count=1):
    _STATE["stepping"], _STATE["cur"] = core, self
    try:
        return _orig_step(self, core, count)
    finally:
        _STATE["stepping"] = False


def _write(self, addr, data, **kw):
    sim = _STATE["cur"]
    if sim is not None and hasattr(sim, "_cap") and sim.memory is self:
        if _STATE["stepping"]:
            prog = sim._cap["progs"].get(_STATE["stepping"])
            if prog is not None:
                prog["writes"].append([addr, len(data)])
        else:
            sim._cap["host_writes"].append([addr, len(data)])
    return _orig_write(self, addr, data, **kw)


def _read(self, addr, length, **kw):
    sim = _STATE["cur"]
    if (sim is not None and hasattr(sim, "_cap") and sim.memory is self
            and _STATE["stepping"]):
        prog = sim._cap["progs"].get(_STATE["stepping"])
        if prog is not None:
            prog["reads"].append([addr, length])
    return _orig_read(self, addr, length, **kw)


simulator.Simulator.__init__ = _init
simulator.Simulator.load = _load
simulator.Simulator.step = _step
MemoryBus.write = _write
MemoryBus.read = _read


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    _SIMS.clear()
    yield
    for sim in _SIMS:
        for core, prog in sim._cap["progs"].items():
            pru = sim.cores[core]
            regs = sim.registers(core)
            _RECORDS.append({
                "test": item.nodeid, "target": sim.target, "config": os.path.abspath(
                    str(sim._cap["config"])), "core": core, "source": prog["source"],
                "errors": prog["errors"], "halted": bool(pru.halted),
                "fault": None if pru.fault is None else str(pru.fault),
                "regs": [regs[i] for i in range(32)],
                "reads": prog["reads"], "writes": prog["writes"],
                "host_writes": sim._cap["host_writes"]})


def pytest_sessionfinish(session, exitstatus):
    out = os.environ.get("CAPTURE_OUT")
    if not out:
        return
    # A failed or interrupted session may hold only some programs; leave any
    # earlier capture as it was instead of replacing it with a partial one.
    if exitstatus != 0:
        print(f"\ncapture_plugin: session failed ({exitstatus}); {out} not written",
              file=sys.stderr)
        return
    with open(out, "w") as f:
        json.dump(_RECORDS, f, indent=1)
