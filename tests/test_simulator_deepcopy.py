"""A deep copy of the simulator must not reach back into the original.

The MCP cycle-budget check runs the next instruction on a deep copy and
refuses it when it does not fit. ``copy.deepcopy`` shares function objects,
so a closure or lambda stored as a callback keeps acting on the original.
"""

import copy
import enum
import fractions
import functools
import logging
import types

import pytest

from mcp_server.server import PRUSimulatorMCP
from pru_io.scenarios import SCENARIOS, apply_scenario
from simulator import Simulator

GPCFG0 = 0x00026008
SD_SAMPLE_SIZE0 = 0x0002604C


def _refused_store(address: int, value: int) -> PRUSimulatorMCP:
    """Offer one SBBO to a one-cycle budget, which refuses it."""
    mcp = PRUSimulatorMCP()
    assert mcp.pru_load("sbbo &r1, r2, 0, 4\nhalt")["success"]
    registers = mcp.sim.cores["pru0"].registers.regs
    registers[1], registers[2] = value, address

    result = mcp.pru_run_until(max_cycles=1)

    assert result["reason"] == "budget_exceeded"
    assert mcp.sim.memory.read(address, 4)[0] == bytes(4)
    return mcp


def test_refused_gpcfg_write_leaves_peripheral_mode_off():
    mcp = _refused_store(GPCFG0, 1 << 26)

    assert mcp.sim._perif["pru0"].enabled is False


def test_refused_sd_sample_size_write_leaves_filters_unchanged():
    before = PRUSimulatorMCP().sim.cores["pru0"].io_port.sd_filter.channels[0].osr

    mcp = _refused_store(SD_SAMPLE_SIZE0, 0x1F)

    for core in ("pru0", "rtu0"):
        assert mcp.sim.cores[core].io_port.sd_filter.channels[0].osr == before


def test_copy_register_writes_configure_the_copy():
    original = Simulator()
    clone = copy.deepcopy(original)

    clone.memory.write(GPCFG0, (1 << 26).to_bytes(4, "little"))
    clone.memory.write(SD_SAMPLE_SIZE0, (0x1F).to_bytes(4, "little"))

    assert clone._perif["pru0"].enabled is True
    assert original._perif["pru0"].enabled is False
    for core in ("pru0", "rtu0"):
        copied = clone.cores[core].io_port.sd_filter.channels[0].osr
        assert copied != original.cores[core].io_port.sd_filter.channels[0].osr


def test_copy_step_advances_its_own_iep():
    original = Simulator()
    assert not original.load("pru0", "nop\nnop\nhalt")
    clone = copy.deepcopy(original)

    clone.step("pru0", 2)

    assert clone.iep._core_timelines["pru0"].last_cycles == 2
    assert original.iep._core_timelines["pru0"].last_cycles == 0


def test_copy_reset_leaves_original_timeline_alone():
    original = Simulator()
    assert not original.load("pru0", "nop\nnop\nhalt")
    original.step("pru0", 2)
    original._paced_pending[("pru0", frozenset())] = {}
    clone = copy.deepcopy(original)

    clone.cores["pru0"].reset()

    assert original._paced_pending == {("pru0", frozenset()): {}}
    assert original.iep._core_timelines["pru0"].last_cycles == 2
    assert clone._paced_pending == {}
    assert clone.iep._core_timelines["pru0"].last_cycles == 0


def test_copy_peripheral_timestamps_follow_its_own_iep():
    original = Simulator()
    clone = copy.deepcopy(original)
    clone.iep._core_timelines["pru0"].base_time_units += 1000

    assert (clone._perif["pru0"].cycle_time_ns(0)
            == clone.iep.core_time_ns("pru0", 0))
    assert original._perif["pru0"].cycle_time_ns(0) == 0


def test_copy_loopback_samples_its_own_source():
    original = Simulator()
    original._loopback.configure(0, True)
    clone = copy.deepcopy(original)
    clone._perif["pru0"].channels[0].tx_transitions.append((0.0, 1))

    assert clone._perif["pru1"].channels[0].rx_line_source(10.0) == 1
    assert original._perif["pru1"].channels[0].rx_line_source(10.0) == 0


# ----------------------------------------------------------------------
# Guard: catches any new shared state, whichever attribute it hangs from.
# ----------------------------------------------------------------------

_IMMUTABLE = (type(None), bool, int, float, complex, str, bytes, range, type,
              types.CodeType, types.ModuleType, fractions.Fraction, enum.Enum,
              logging.Logger)


def _children(obj):
    if isinstance(obj, dict):
        yield from obj.keys()
        yield from obj.values()
    elif isinstance(obj, (list, tuple, set, frozenset)):
        yield from obj
    elif isinstance(obj, types.FunctionType):
        yield from (cell.cell_contents for cell in obj.__closure__ or ())
        yield from obj.__defaults__ or ()
        yield from (obj.__kwdefaults__ or {}).values()
        return
    elif isinstance(obj, (types.MethodType, types.BuiltinMethodType)):
        yield obj.__self__
    elif isinstance(obj, functools.partial):
        yield from (obj.func, obj.args, obj.keywords)
    yield from getattr(obj, "__dict__", {}).values()
    for cls in type(obj).__mro__:
        for slot in cls.__dict__.get("__slots__", ()):
            if hasattr(obj, slot):
                yield getattr(obj, slot)


def _reachable(root, stop=frozenset()):
    found, pending = {}, [root]
    while pending:
        obj = pending.pop()
        if isinstance(obj, _IMMUTABLE) or id(obj) in found:
            continue
        found[id(obj)] = obj
        if id(obj) not in stop:
            pending.extend(_children(obj))
    return found


def _harmless_to_share(obj) -> bool:
    if isinstance(obj, _IMMUTABLE):
        return True
    if isinstance(obj, (tuple, frozenset)):
        return all(_harmless_to_share(item) for item in obj)
    if isinstance(obj, types.FunctionType):
        return not (obj.__closure__ or obj.__defaults__ or obj.__kwdefaults__)
    return False


def _configured(name):
    mcp = PRUSimulatorMCP()
    if name is not None:
        apply_scenario(mcp.sim, name, mcp)
        mcp.sim.step(mcp.sim._scenario.lead, 200)
    for channel in range(3):
        mcp.sim._loopback.configure(channel, True)
    return mcp.sim


@pytest.mark.parametrize("scenario", [None, *SCENARIOS])
def test_copy_shares_no_mutable_state_with_original(scenario):
    original = _configured(scenario)
    mine = _reachable(original)
    theirs = _reachable(copy.deepcopy(original), stop=mine.keys())

    shared = [obj for key, obj in theirs.items()
              if key in mine and not _harmless_to_share(obj)]

    assert shared == []
