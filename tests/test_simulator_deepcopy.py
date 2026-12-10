"""A deep copy of the simulator must not reach back into the original.

The MCP cycle-budget check runs the next instruction on a deep copy and
refuses it when it does not fit. ``copy.deepcopy`` shares function objects,
so a closure or lambda stored as a callback keeps acting on the original.
"""

import collections
import copy
import enum
import fractions
import functools
import logging
import types

import pytest

from mcp_server.server import PRUSimulatorMCP
from pru_io.device_model import PUSH_PULL, DeviceBus, DeviceModel
from pru_io.scenarios import SCENARIOS, apply_scenario
from pru_io.ssi_runtime import SSIEmulatorRuntime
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
# Attached devices and lease owners are looked up by object identity.
# ----------------------------------------------------------------------

def _i2c_address_then_ack() -> str:
    """SCL on r30.t0, SDA on r30.t1: START, write address 0x23, ACK clock."""
    lines = ["set r30, r30, 0", "set r30, r30, 1",
             "clr r30, r30, 1", "clr r30, r30, 0"]
    for bit in range(7, -1, -1):
        level = "set" if (0x23 << 1) >> bit & 1 else "clr"
        lines += [f"{level} r30, r30, 1", "set r30, r30, 0", "clr r30, r30, 0"]
    lines += ["set r30, r30, 1", "set r30, r30, 0", "mov r5, r31",
              "clr r30, r30, 0", "halt"]
    return "\n".join(lines)


def _with_tca9538() -> PRUSimulatorMCP:
    mcp = PRUSimulatorMCP()
    assert mcp.pru_load(_i2c_address_then_ack())["success"]
    mcp.pru_device_attach("tca9538", "pru0")
    return mcp


@pytest.mark.parametrize("wired", [False, True])
def test_budgeted_run_matches_unbudgeted_with_a_device(wired):
    plain, budgeted = _with_tca9538(), _with_tca9538()
    if wired:
        for mcp in (plain, budgeted):
            mcp.sim.add_gpio_wire("pru0", 5, "pru1", 5)

    expected = plain.pru_run_until()
    result = budgeted.pru_run_until(max_cycles=1000)

    assert result == expected
    assert result["reason"] == "halted"
    assert budgeted.sim.device_state() == plain.sim.device_state()
    assert budgeted.pru_registers() == plain.pru_registers()


def test_copy_knows_which_core_each_device_is_on():
    original = _with_tca9538().sim

    clone = copy.deepcopy(original)

    assert clone.device_bus.core_for_device(clone.device_bus.devices[0]) == "pru0"
    assert clone.device_state() == original.device_state()


def test_copy_advances_its_time_driven_devices():
    original = _configured("SSI encoder (single core)")
    clone = copy.deepcopy(original)

    original.step("pru0", 2000)
    clone.step("pru0", 2000)

    assert clone.device_state() == original.device_state()
    assert clone.registers("pru0") == original.registers("pru0")


def test_standalone_bus_copy_keeps_device_drives():
    class PullsLow(DeviceModel):
        nets = {3: PUSH_PULL}
        time_driven = True

        def tick(self, cycle, bus):
            return 1 << 3, 0

    original = DeviceBus()
    original.attach(PullsLow())
    original.advance_cycles(None, 1)
    clone = copy.deepcopy(original)

    assert original.settle(2, 0) & (1 << 3) == 0
    assert clone.settle(2, 0) & (1 << 3) == 0


def test_copy_detach_releases_pins_and_leaves_original_attached():
    original = _with_tca9538().sim
    clone = copy.deepcopy(original)

    clone.detach_device(clone.device_bus.devices[0])

    assert not clone.device_bus._lease_owners
    assert clone.cores["pru0"].io_port.gpo_drive_mask == 0
    assert original.cores["pru0"].io_port.gpo_drive_mask == 0b11
    assert len(original.device_bus.devices) == 1
    original.detach_device(original.device_bus.devices[0])
    assert original.cores["pru0"].io_port.gpo_drive_mask == 0


def test_copy_release_all_core_outputs():
    original = _with_tca9538().sim
    clone = copy.deepcopy(original)

    clone.device_bus.release_all_core_outputs()

    assert clone.cores["pru0"].io_port.gpo_drive_mask == 0
    assert original.cores["pru0"].io_port.gpo_drive_mask == 0b11


def test_copy_accepts_a_lease_owner_that_deepcopy_does_not_copy():
    original = Simulator()
    original.lease_gpio_outputs("pru0", 0b1, "host", drive_mask=0b1)

    clone = copy.deepcopy(original)
    clone.device_bus.release_core_outputs("host")

    assert clone.cores["pru0"].io_port.gpo_drive_mask == 0
    assert original.cores["pru0"].io_port.gpo_drive_mask == 0b1


def test_copy_does_not_retick_a_device_when_no_pin_changed():
    class CountsTicks(DeviceModel):
        nets = {3: PUSH_PULL}
        ticks = 0

        def tick(self, cycle, bus):
            self.ticks += 1
            return 0, 0

    original = Simulator()
    original.attach_device("pru0", CountsTicks())
    clone = copy.deepcopy(original)
    before = original.device_bus.devices[0].ticks

    for sim in (original, clone):
        sim.set_gpio_drive_mask("pru0", 0)

    assert original.device_bus.devices[0].ticks == before
    assert clone.device_bus.devices[0].ticks == before


def test_copy_lease_owner_is_not_counted_twice():
    original = _with_tca9538().sim
    clone = copy.deepcopy(original)
    device = clone.device_bus.devices[0]

    clone.lease_gpio_outputs("pru0", 0b11, device, drive_mask=0b11)
    clone.device_bus.release_core_outputs(device)

    assert clone.cores["pru0"].io_port.gpo_drive_mask == 0


def test_copy_keeps_contention_history_per_device():
    mcp = PRUSimulatorMCP()
    mcp.pru_device_attach("ssi_encoder", "pru0")
    original = mcp.sim
    assert not original.load("pru0", "nop\nhalt")
    original.set_gpio_drive_mask("pru0", (1 << 20) - 1)
    original.step("pru0", 1)  # the encoder starts driving data against the core
    bus = original.device_bus
    assert len(bus.contentions) == 1
    clone = copy.deepcopy(original)

    # The same conflict is still active, so it must not be reported again.
    clone.set_gpio_drive_mask("pru0", (1 << 20) - 1)

    assert clone.device_bus.contentions == bus.contentions
    assert len(clone.device_bus.contentions_for_device(
        clone.device_bus.devices[0])) == 1
    assert len(bus.contentions_for_device(bus.devices[0])) == 1


def test_copy_does_not_repeat_a_conflict_between_like_named_devices():
    class Drives(DeviceModel):
        nets = {3: PUSH_PULL}

        def __init__(self):
            self.level = 0

        def tick(self, cycle, bus):
            return 1 << 3, self.level << 3

    original = DeviceBus()
    # Attach in descending id order, the reverse of how copies are laid out.
    for device in sorted((Drives(), Drives()), key=id, reverse=True):
        device.level = 1
        original.attach(device)
    original.set_pru_drive_mask(1 << 3)
    original.settle(1, 0)
    assert len(original.contentions) == 1

    # Equal drivers are ordered by id(), which differs from copy to copy.
    clones = [copy.deepcopy(original) for _ in range(50)]
    for clone in clones:
        clone.settle(1, 0)

    assert all(clone.contentions == original.contentions for clone in clones)


def test_copy_still_owns_its_ssi_emulator_block():
    mcp = PRUSimulatorMCP()
    apply_scenario(mcp.sim, "SSI (encoder PRU + reader)", mcp)
    clone = copy.deepcopy(mcp.sim)

    with pytest.raises(ValueError, match="another SSI emulator"):
        SSIEmulatorRuntime(clone).load()

    clone._scenario_runtime.close()
    # The clock pin, leased as an input, is an output again in the copy only.
    assert clone.cores["pru1"].io_port.gpo_drive_mask == 0xFFFFF
    assert mcp.sim.cores["pru1"].io_port.gpo_drive_mask == 0xFFFFE
    SSIEmulatorRuntime(clone).load()
    with pytest.raises(ValueError, match="another SSI emulator"):
        SSIEmulatorRuntime(mcp.sim).load()


def test_copy_can_close_an_emulator_whose_leases_were_released():
    # The claim must name its runtime, not just be a flag: with the GPIO leases
    # released, nothing else in the copy leads back to the runtime.
    mcp = PRUSimulatorMCP()
    runtime = SSIEmulatorRuntime(mcp.sim)
    runtime.load()
    mcp.sim.device_bus.release_core_outputs(runtime)
    clone = copy.deepcopy(mcp.sim)

    with pytest.raises(ValueError, match="another SSI emulator"):
        SSIEmulatorRuntime(clone).load()
    clone._ssi_emulator_owner.close()
    SSIEmulatorRuntime(clone).load()          # the copy is free again
    with pytest.raises(ValueError, match="another SSI emulator"):
        SSIEmulatorRuntime(mcp.sim).load()    # the original still holds its claim


# ----------------------------------------------------------------------
# Guard: walks everything reachable from the simulator (attributes, slots,
# containers including deques, closures and defaultdict factories) in the
# configurations built below, and fails if a copy shares mutable state.
# A closure hidden in a container type not handled by _children() would
# not be seen.
# ----------------------------------------------------------------------

_IMMUTABLE = (type(None), bool, int, float, complex, str, bytes, range, type,
              types.CodeType, types.ModuleType, fractions.Fraction, enum.Enum,
              logging.Logger)


def _children(obj):
    if isinstance(obj, dict):
        yield from obj.keys()
        yield from obj.values()
        if isinstance(obj, collections.defaultdict):
            yield obj.default_factory
    elif isinstance(obj, (list, tuple, set, frozenset, collections.deque)):
        yield from obj
    elif isinstance(obj, types.FunctionType):
        yield from (cell.cell_contents for cell in obj.__closure__ or ())
        yield from obj.__defaults__ or ()
        yield from (obj.__kwdefaults__ or {}).values()
        yield from obj.__dict__.values()      # state kept on the function itself
        return
    elif isinstance(obj, (types.MethodType, types.BuiltinMethodType)):
        yield obj.__self__
    elif isinstance(obj, functools.partial):
        yield from (obj.func, obj.args, obj.keywords)
    yield from getattr(obj, "__dict__", {}).values()
    for cls in type(obj).__mro__:
        slots = cls.__dict__.get("__slots__", ())
        for slot in (slots,) if isinstance(slots, str) else slots:
            if slot in ("__dict__", "__weakref__"):
                continue
            if slot.startswith("__") and not slot.endswith("__"):
                slot = f"_{cls.__name__.lstrip('_')}{slot}"      # name mangling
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
        return not (obj.__closure__ or obj.__defaults__ or obj.__kwdefaults__
                    or obj.__dict__)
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


# ----------------------------------------------------------------------
# The guard itself: a shallow copy shares everything, so each hiding place
# below must make it report something.
# ----------------------------------------------------------------------

def _shared_by_shallow_copy(original):
    mine = _reachable(original)
    theirs = _reachable(copy.copy(original), stop=mine.keys())
    return [obj for key, obj in theirs.items()
            if key in mine and not _harmless_to_share(obj)]


def _closure():
    state = []
    return lambda: state


class _StringSlot:
    __slots__ = "callback"                  # a str, not a tuple of names


class _PrivateSlot:
    __slots__ = ("__callback",)


def test_guard_sees_a_closure_in_a_string_declared_slot():
    holder = _StringSlot()
    holder.callback = _closure()
    assert _shared_by_shallow_copy(holder)


def test_guard_sees_a_closure_in_a_private_slot():
    holder = _PrivateSlot()
    holder._PrivateSlot__callback = _closure()
    assert _shared_by_shallow_copy(holder)


def _stateful_callback():
    return 0


def test_guard_sees_mutable_state_kept_on_a_closure_free_function():
    _stateful_callback.calls = []            # no closure, no defaults
    holder = types.SimpleNamespace(callback=_stateful_callback)
    assert _shared_by_shallow_copy(holder)


def _plain_function():
    return 0


def test_guard_still_allows_a_plain_module_level_function():
    assert _harmless_to_share(_plain_function)
