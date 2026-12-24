"""Focused regressions for DeviceBus cycle and GPIO lifecycle behavior."""

import pytest

from core.pru_core import PRUCore
from pru_io.device_model import OPEN_DRAIN, PUSH_PULL, DeviceModel
from pru_io.io_port import IOPort
from pru_io.tca9538_device_model import TCA9538Model
from simulator import Simulator
from xfr.xfr_bus import XFRBus

_MASK_20 = (1 << 20) - 1


class _PinDevice(DeviceModel):
    def __init__(self, pin, mode=PUSH_PULL, value=0, *, name="pin-device",
                 time_driven=False):
        self.name = name
        self.nets = {pin: mode}
        self.pin = pin
        self.value = value
        self.time_driven = time_driven
        self.calls = []
        self.enabled = True

    def tick(self, cycle, bus):
        self.calls.append((cycle, bus))
        if self.time_driven:
            self.value = (cycle + 1) & 1
        if not self.enabled:
            return 0, 0
        return 1 << self.pin, self.value << self.pin

    def reset(self):
        self.calls.clear()
        self.enabled = False

    def snapshot(self):
        return {"value": self.value, "calls": list(self.calls),
                "enabled": self.enabled}

    def restore(self, snap):
        self.value = snap["value"]
        self.calls = list(snap["calls"])
        self.enabled = snap["enabled"]


def _level(word, pin):
    return (word >> pin) & 1


def test_reactive_device_does_not_tick_for_repeated_r30_value():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    port.set_gpo_drive_mask(1)
    device = sim.attach_device("pru0", _PinDevice(4))
    initial_calls = len(device.calls)

    port.write_r30(1)
    first_changed_value_calls = len(device.calls)
    port.write_r30(1)

    assert first_changed_value_calls > initial_calls
    assert len(device.calls) == first_changed_value_calls


def test_reactive_device_is_settled_by_r30_changes_and_not_by_idle_steps():
    sim = Simulator()
    sim.cores["pru0"].io_port.set_gpo_drive_mask(_MASK_20 ^ (1 << 4))
    device = sim.attach_device("pru0", _PinDevice(4))
    assert sim.load(
        "pru0", "nop\n" * 50 + "ldi r30, 1\nldi r30, 1\nldi r30, 0\nhalt\n") == []
    settled = len(device.calls)

    sim.step("pru0", 50)
    assert len(device.calls) == settled

    sim.step("pru0")   # R30 0 -> 1
    assert len(device.calls) == settled + 1
    sim.step("pru0")   # the same value again
    assert len(device.calls) == settled + 1
    sim.step("pru0")   # R30 1 -> 0
    assert len(device.calls) == settled + 2


def test_elapsed_cycles_count_even_without_timed_devices_and_late_attach_uses_time():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    sampled = []
    port.advance_devices(7, lambda cycle, gpi: sampled.append((cycle, gpi)))
    device = sim.attach_device("pru0", _PinDevice(4))

    assert port._device_cycle == 7
    assert device.calls[0][0] == 7
    assert [cycle for cycle, _ in sampled] == list(range(1, 8))


def test_core_observer_advances_timed_device_for_instruction_and_stall_cycles():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    port.set_gpo_drive_mask(_MASK_20 ^ (1 << 4))
    device = sim.attach_device(
        "pru0", _PinDevice(4, name="clock", time_driven=True))
    assert sim.load(
        "pru0",
        "ldi r0, 0\n"
        "lbbo &r1, r0, 0, 4\n"
        "wbs 1\n"
        "halt\n",
    ) == []
    sim.set_input("pru0", 1, False)

    sim.step("pru0", 3)

    assert sim.cores["pru0"].counters.stall_cycles == 3
    assert [cycle for cycle, _ in device.calls] == [1, 2, 3, 4, 5]
    assert port._device_cycle == 5

    sim.set_input("pru0", 1, True)
    sim.step("pru0")

    sim.step("pru0")  # HALT is an executed core cycle
    assert [cycle for cycle, _ in device.calls] == [1, 2, 3, 4, 5, 6, 7]
    assert port._device_cycle == 7

    sim.step("pru0")  # halted no-op must not advance external time
    assert [cycle for cycle, _ in device.calls] == [1, 2, 3, 4, 5, 6, 7]
    assert port._device_cycle == 7


class _TickCounter(DeviceModel):
    """Time-driven model that only counts how often the bus ticked it."""

    name = "tick-counter"
    nets = {4: PUSH_PULL}
    time_driven = True

    def __init__(self):
        self.ticks = 0

    def tick(self, cycle, bus):
        self.ticks += 1
        return 0, 0


def _ticks_over_steps(core, source, steps):
    device = core.io_port.attach_device(_TickCounter())
    baseline = device.ticks
    assert core.load_asm(source) == []
    for _ in range(steps):
        core.step()
    return device.ticks - baseline


def test_time_driven_device_ticks_on_a_bare_core_as_under_a_simulator(monkeypatch):
    # MS_RAM (memory.cfg) has random read jitter; pin it so the stalls are exact.
    monkeypatch.setattr("mem.regions.random.randint", lambda low, high: 0)
    memory = Simulator().memory

    for source, steps, expected in (
        ("nop\n" * 5 + "halt\n", 5, 5),
        # ldi32 is two cycles; the 8-word AM243x MSRAM LBBO is 21 + 7 more
        # words (silicon-measured cost, #67).
        ("ldi32 r1, 0x70000000\nlbbo &r2, r1, 0, 32\nhalt\n", 3, 2 + 21 + 7),
    ):
        bare = PRUCore("PRU0", memory, XFRBus(), IOPort())
        owned = Simulator().cores["pru0"]

        assert _ticks_over_steps(bare, source, steps) == expected
        assert _ticks_over_steps(owned, source, steps) == expected


def test_time_driven_device_ticks_each_elapsed_cycle_and_pin_edges_reach_reactive_models():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    port.set_gpo_drive_mask(_MASK_20 ^ 1)
    timed = sim.attach_device(
        "pru0", _PinDevice(0, value=0, name="clock", time_driven=True))
    watcher = sim.attach_device("pru0", _PinDevice(2, name="watcher"))
    watcher.calls.clear()

    port.advance_devices(4)

    assert [cycle for cycle, _ in timed.calls] == [1, 2, 3, 4]
    assert [cycle for cycle, _ in watcher.calls] == [1, 2, 3, 4]
    assert [_level(bus, 0) for _, bus in watcher.calls] == [0, 1, 0, 1]


def test_unwired_and_shared_resolvers_have_matching_device_semantics():
    sims = [Simulator(), Simulator()]
    devices = []
    for sim in sims:
        port = sim.cores["pru0"].io_port
        port.set_gpo_drive_mask(_MASK_20 ^ 1)
        timed = sim.attach_device(
            "pru0", _PinDevice(0, value=0, name="clock", time_driven=True))
        watcher = sim.attach_device("pru0", _PinDevice(2, name="watcher"))
        watcher.calls.clear()
        devices.append((timed, watcher))
    # An unrelated shared net routes one simulator through the general resolver.
    sims[1].set_gpio_drive_mask("rtu0", _MASK_20 ^ (1 << 8))
    sims[1].add_gpio_wire("pru0", 8, "rtu0", 8)

    for sim in sims:
        port = sim.cores["pru0"].io_port
        port.advance_devices(4)
        port.write_r30(1 << 3)

    assert devices[0][0].calls == devices[1][0].calls
    assert devices[0][1].calls == devices[1][1].calls
    assert sims[0].cores["pru0"].io_port.gpi == sims[1].cores["pru0"].io_port.gpi
    assert sims[0].device_bus.faults() == sims[1].device_bus.faults()


def test_cross_core_wire_resolves_direction_without_changing_drive_masks():
    sim = Simulator()
    a = sim.cores["pru0"].io_port
    b = sim.cores["rtu0"].io_port
    pin_a, pin_b = 3, 7
    a.set_gpo_drive_mask(_MASK_20)
    a.write_r30(1 << pin_a)
    b.set_gpo_drive_mask(_MASK_20 ^ (1 << pin_b))

    assert sim.add_gpio_wire("pru0", pin_a, "rtu0", pin_b)

    assert _level(b.gpi, pin_b) == 1
    assert a.gpo_drive_mask == _MASK_20
    assert b.gpo_drive_mask == (_MASK_20 ^ (1 << pin_b))
    assert sim.list_gpio_wires() == [
        {"core_a": "pru0", "pin_a": pin_a, "core_b": "rtu0", "pin_b": pin_b}
    ]
    assert sim.device_bus.faults() == []


def test_two_core_push_pull_conflict_is_reported():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 2)
    sim.set_gpio_drive_mask("rtu0", 1 << 2)
    sim.add_gpio_wire("pru0", 2, "rtu0", 2)
    sim.cores["pru0"].io_port.write_r30(1 << 2)

    assert any("push-pull contention" in fault and "pru0=1" in fault
               and "rtu0=0" in fault for fault in sim.device_bus.faults())


def test_device_vs_core_push_pull_conflict_is_reported():
    sim = Simulator()
    port = sim.cores["pru1"].io_port
    port.set_gpo_drive_mask(1 << 5)
    port.write_r30(1 << 5)
    sim.attach_device("pru1", _PinDevice(5, value=0, name="low-device"))

    assert any("push-pull contention" in fault and "pru1=1" in fault
               and "low-device=0" in fault for fault in sim.device_bus.faults())


def test_mixed_open_drain_and_push_pull_conflict_is_reported():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", _MASK_20 ^ (1 << 6))
    sim.attach_device("pru0", _PinDevice(6, OPEN_DRAIN, 0, name="open-drain"))
    sim.attach_device("pru0", _PinDevice(6, PUSH_PULL, 1, name="push-pull"))

    assert any("mixed open-drain/push-pull contention" in fault
               and "open-drain=0" in fault and "push-pull=1" in fault
               for fault in sim.device_bus.faults())


def test_detach_releases_previous_device_drive():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    port.set_gpo_drive_mask(_MASK_20 ^ 1)
    device = sim.attach_device("pru0", _PinDevice(0, value=0))
    assert _level(port.gpi, 0) == 0

    sim.detach_device(device)

    assert _level(port.gpi, 0) == 1
    assert device not in sim.device_bus.devices


def test_reset_keeps_attachment_and_direction_but_drops_stale_device_drive():
    sim = Simulator()
    port = sim.cores["pru0"].io_port
    port.set_gpo_drive_mask(_MASK_20 ^ 1)
    device = sim.attach_device("pru0", _PinDevice(0, value=0))
    port.write_r30(1)
    assert port.gpo == 1
    assert _level(port.gpi, 0) == 0

    sim.reset("pru0")

    assert port.gpo == 0
    assert port.gpo_drive_mask == (_MASK_20 ^ 1)
    assert device in sim.device_bus.devices
    assert sim.device_bus._last_drives[sim.device_bus._device_serial(device)] == (0, 0)
    assert _level(port.gpi, 0) == 1


def test_standalone_ioport_reset_uses_reset_gpo_for_device_resolution():
    port = IOPort()
    port.set_gpo_drive_mask(_MASK_20 ^ 1)
    device = port.attach_device(_PinDevice(0, value=0))
    port.write_r30(1)
    assert _level(port.gpi, 0) == 0

    port.reset()

    assert device in port.device_bus.devices
    assert port.gpo == 0
    assert _level(port.gpi, 0) == 1


def test_ui_step_back_restores_device_drives_wires_masks_and_cycle(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    port = sim.cores["pru0"].io_port
    sim.set_gpio_drive_mask("pru0", _MASK_20)
    sim.set_gpio_drive_mask("rtu0", _MASK_20 ^ (1 << 5))
    device = sim.attach_device("rtu0", _PinDevice(5, value=0))
    sim.add_gpio_wire("pru0", 0, "rtu0", 1)
    port.write_r30(1)
    port.advance_devices(4)
    before = ui_server._snapshot("pru0")

    port.write_r30(1 << 2)
    sim.set_gpio_drive_mask("rtu0", _MASK_20)
    sim.remove_gpio_wire("pru0", 0, "rtu0", 1)
    port.advance_devices(3)
    device.enabled = False

    ui_server._restore("pru0", before)

    assert port.gpo == before["cores"]["pru0"]["gpo"]
    assert port.gpo_drive_mask == _MASK_20
    assert port._device_cycle == 4
    assert sim.cores["rtu0"].io_port.gpo_drive_mask == (_MASK_20 ^ (1 << 5))
    assert sim.list_gpio_wires() == [
        {"core_a": "pru0", "pin_a": 0, "core_b": "rtu0", "pin_b": 1}
    ]
    assert device in sim.device_bus.devices
    assert device.enabled is True
    assert sim.device_bus._last_drives[sim.device_bus._device_serial(device)] == (1 << 5, 0)


def test_ui_step_back_restores_every_core_with_shared_gpio(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    pru0 = sim.cores["pru0"]
    rtu0 = sim.cores["rtu0"]
    sim.set_gpio_drive_mask("pru0", 0)
    sim.set_gpio_drive_mask("rtu0", 1 << 1)
    sim.add_gpio_wire("pru0", 0, "rtu0", 1)
    before = ui_server._snapshot("pru0")

    rtu0.registers.write_full(30, 1 << 1)
    rtu0.io_port.write_r30(1 << 1)
    assert _level(pru0.io_port.gpi, 0) == 1

    ui_server._restore("pru0", before)

    assert rtu0.registers.read_full(30) == 0
    assert rtu0.io_port.gpo == 0
    assert _level(pru0.io_port.gpi, 0) == 0


def test_ui_step_back_rewinds_remote_core_and_tca_transaction(
        monkeypatch, nominal_config):
    from pathlib import Path
    from ui import server as ui_server

    sim = Simulator(nominal_config)
    monkeypatch.setattr(ui_server, "sim", sim)
    firmware = Path("source/i2c_tca9538_running_led.asm").read_text()
    assert sim.load("rtu0", firmware) == []
    sim.set_gpio_drive_mask("rtu0", 3)
    model = sim.attach_device("rtu0", TCA9538Model())
    rtu0 = sim.cores["rtu0"]
    before = ui_server._snapshot("pru0")

    sim.step("rtu0", count=20_000)

    assert model.device.config_reg == 0x00
    assert model.events()
    assert rtu0.counters.instruction_count > 0

    ui_server._restore("pru0", before)

    assert rtu0.pc == 0
    assert rtu0.counters.instruction_count == 0
    assert rtu0.registers.read_full(30) == 0
    assert model.device.config_reg == 0xFF
    assert model.events() == []


def test_ui_step_back_preserves_shared_history_order(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    histories = {name: [] for name in sim.cores}
    monkeypatch.setattr(ui_server, "_history", histories)
    monkeypatch.setattr(ui_server, "_history_order", [])
    assert sim.load("pru0", "ldi r1, 1\nldi r2, 2") == []
    assert sim.load("rtu0", "ldi r3, 3") == []

    ui_server._record_step("pru0")
    sim.step("pru0")
    ui_server._record_step("rtu0")
    sim.step("rtu0")
    ui_server._record_step("pru0")
    sim.step("pru0")

    assert sim.cores["pru0"].pc == 2
    assert sim.cores["rtu0"].pc == 1

    assert ui_server._step_back("pru0")
    assert sim.cores["pru0"].pc == 1
    assert sim.cores["rtu0"].pc == 1
    assert [core for core, _ in ui_server._history_order] == ["pru0", "rtu0"]

    # Rewinding the earlier PRU0 instruction also rewinds the later RTU0
    # instruction and discards that event from the shared timeline.
    assert ui_server._step_back("pru0")
    assert sim.cores["pru0"].pc == 0
    assert sim.cores["rtu0"].pc == 0
    assert ui_server._history_order == []
    assert all(not history for history in histories.values())


def test_ui_step_back_restores_xfr_mac_mux_loopback_and_diagnostics(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    mac = sim.cores["pru0"].accelerators[0]
    sim.xfr.xout(10, 0, b"before")
    sim.gpcfg_write("pru0", 0)
    sim.perif_loopback(0, False)
    sim.cores["pru0"].unsupported_xfr.clear()
    before = ui_server._snapshot("pru0")

    sim.xfr.xout(10, 0, b"after!")
    sim.xfr.xfr_shift_en = True
    mac.xout(26, (5).to_bytes(8, "little"))
    mac.xout(25, b"\x01")
    sim.gpcfg_write("pru0", 1)
    sim.perif_loopback(0, True, latency_ns=3.0)
    sim.cores["pru0"].unsupported_xfr[99] = {"count": 1}

    ui_server._restore("pru0", before)

    assert sim.xfr.xin(10, 0, 6) == b"before"
    assert sim.xfr.xfr_shift_en is False
    assert (mac._accumulator, mac.mac_mode, mac.acc_carry) == (0, False, False)
    assert sim.gpcfg_state("pru0")["mux_sel"] == 0
    assert sim.loopback_state()["channels"][0]["enabled"] is False
    assert sim.cores["pru0"].unsupported_xfr == {}


def test_ui_step_back_restores_device_attachments(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    original = sim.attach_device("pru0", _PinDevice(4, name="original"))
    before = ui_server._snapshot("pru0")
    later = sim.attach_device("rtu0", _PinDevice(5, name="later"))
    sim.detach_device(original)

    ui_server._restore("pru0", before)

    assert sim.device_bus.devices == [original]
    assert later not in sim.device_bus.devices


def test_default_inputs_and_standalone_attachment_settle_immediately():
    from pru_io.device_model import DeviceBus
    bus = DeviceBus()
    device = bus.attach(_PinDevice(4, value=0))
    assert bus.get_state()["bus"] & (1 << 4) == 0
    assert device.calls
    sim = Simulator()
    assert sim.io("pru0")["gpo_drive_mask"] == 0
    sim.attach_device("pru0", _PinDevice(4, value=1))
    assert _level(sim.cores["pru0"].io_port.gpi, 4) == 1
    assert sim.device_bus.faults() == []


def test_conflict_is_low_sorted_and_one_record_per_episode():
    results = []
    for reverse in (False, True):
        sim = Simulator()
        devices = [_PinDevice(4, value=1, name="high"),
                   _PinDevice(4, value=0, name="low")]
        for device in devices[::-1] if reverse else devices:
            sim.attach_device("pru0", device)
        for cycle in range(10000):
            sim.device_bus.settle(cycle, 0, port="pru0")
        assert _level(sim.cores["pru0"].io_port.gpi, 4) == 0
        assert len(sim.device_bus.contentions) == 1
        results.append(sim.device_bus.contentions)
        snap = sim.device_bus.snapshot()
        sim.device_bus.restore(snap)
        sim.device_bus.settle(10001, 0, port="pru0")
        assert len(sim.device_bus.contentions) == 1
        devices[0].value = 0
        sim.device_bus._last_inputs.clear()
        sim.device_bus.settle(10002, 0, port="pru0")
        devices[0].value = 1
        sim.device_bus._last_inputs.clear()
        sim.device_bus.settle(10003, 0, port="pru0")
        assert len(sim.device_bus.contentions) == 2
        assert len(sim.device_bus.contentions_for_device(devices[0])) == 2
    assert results[0][0] == results[1][0]


def test_generic_direction_lease_detach_and_snapshot_restore():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 4)
    device = sim.attach_device("pru0", _PinDevice(4, value=1))
    sim.lease_gpio_outputs("pru0", 1 << 4, device)
    assert sim.io("pru0")["gpo_drive_mask"] == 0
    snap = sim.device_bus.snapshot()
    sim.detach_device(device)
    assert sim.io("pru0")["gpo_drive_mask"] == 1 << 4
    sim.device_bus.restore(snap)
    assert sim.io("pru0")["gpo_drive_mask"] == 0
    sim.detach_device(device)
    assert sim.io("pru0")["gpo_drive_mask"] == 1 << 4


def test_unrelated_same_pin_conflicts_are_separate_and_filtered():
    sim = Simulator()
    attached = []
    for core in ("pru0", "pru1"):
        sim.set_gpio_drive_mask(core, 1 << 4)
        attached.append(sim.attach_device(core, _PinDevice(4, value=1)))
    assert len(sim.device_bus.contention_records) == 2
    assert len(sim.device_bus.contentions_for_device(attached[0])) == 1
    sim.device_bus.settle(1, 0, port="pru0")
    sim.device_bus.settle(1, 0, port="pru1")
    assert len(sim.device_bus.contention_records) == 2
    records = sim.device_bus.contentions_for_device(attached[0])
    records[0]["drivers"][0]["value"] = 99
    assert all(driver["value"] in (0, 1)
               for record in sim.device_bus.contention_records
               for driver in record["drivers"])


def test_mixed_conflicts_resolve_low_in_both_attach_orders():
    for reverse in (False, True):
        sim = Simulator()
        devices = [_PinDevice(3, OPEN_DRAIN, 0, name="low"),
                   _PinDevice(3, PUSH_PULL, 1, name="high")]
        for device in devices[::-1] if reverse else devices:
            sim.attach_device("pru0", device)
        assert _level(sim.cores["pru0"].io_port.gpi, 3) == 0
        assert len(sim.device_bus.contention_records) == 1
        assert sim.device_bus.contention_records[0]["kind"] == "mixed_open_drain_push_pull"


def test_standalone_detach_clears_conflict_episode():
    from pru_io.device_model import DeviceBus
    bus = DeviceBus()
    bus.attach(_PinDevice(2, value=0, name="low"))
    high = bus.attach(_PinDevice(2, value=1, name="high"))
    assert len(bus.contentions) == 1
    bus.detach(high)
    bus.attach(high)
    assert len(bus.contentions) == 2


def test_reset_one_core_preserves_unrelated_contention_episode():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru1", 1 << 4)
    device = sim.attach_device("pru1", _PinDevice(4, value=1))
    before = sim.device_bus.contentions_for_device(device)
    assert len(before) == 1
    sim.reset("pru0")
    assert sim.device_bus.contentions_for_device(device) == before
    sim.device_bus.settle(1, 0, port="pru1")
    assert sim.device_bus.contentions_for_device(device) == before


def test_registered_bus_requires_endpoint_before_attachment_mutates_state():
    import pytest
    sim = Simulator()
    before = sim.device_bus.snapshot()
    with pytest.raises(ValueError, match="endpoint"):
        sim.device_bus.attach(_PinDevice(4))
    assert sim.device_bus.snapshot() == before


def test_output_lease_enables_transmitter_and_restores_both_directions():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 2)
    device = sim.attach_device("pru0", _PinDevice(5))
    sim.lease_gpio_outputs("pru0", 3, device, drive_mask=1)
    assert sim.io("pru0")["gpo_drive_mask"] == 1
    snap = sim.device_bus.snapshot()
    sim.detach_device(device)
    assert sim.io("pru0")["gpo_drive_mask"] == 2
    sim.device_bus.restore(snap)
    assert sim.io("pru0")["gpo_drive_mask"] == 1
    sim.detach_device(device)
    assert sim.io("pru0")["gpo_drive_mask"] == 2


def test_overlapping_direction_leases_restore_after_last_owner():
    sim = Simulator()
    owners = [object(), object()]
    for owner in owners:
        sim.lease_gpio_outputs("pru0", 1, owner, drive_mask=1)
    sim.lease_gpio_outputs("pru0", 1, owners[0], drive_mask=1)
    sim.device_bus.release_core_outputs(owners[0])
    assert sim.io("pru0")["gpo_drive_mask"] == 1
    sim.device_bus.release_core_outputs(owners[1])
    assert sim.io("pru0")["gpo_drive_mask"] == 0


def test_contradictory_or_invalid_direction_leases_do_not_mutate_state():
    import pytest
    sim = Simulator()
    owner = object()
    sim.lease_gpio_outputs("pru0", 1, owner, drive_mask=1)
    before = sim.device_bus.snapshot()
    for request_owner in (owner, object()):
        with pytest.raises(ValueError, match="direction"):
            sim.lease_gpio_outputs("pru0", 3, request_owner, drive_mask=2)
        assert sim.device_bus.snapshot() == before
    for mask, drive in ((-1, 0), (1 << 20, 0), (1, 2), (1, -1)):
        with pytest.raises(ValueError):
            sim.lease_gpio_outputs("pru0", mask, object(), drive_mask=drive)
        assert sim.device_bus.snapshot() == before


@pytest.mark.parametrize("drive_mask", [True, False])
def test_boolean_lease_drive_masks_are_rejected_before_ownership_changes(drive_mask):
    sim = Simulator()
    before = sim.device_bus.snapshot()

    with pytest.raises(ValueError, match="drive mask"):
        sim.lease_gpio_outputs("pru0", 1, object(), drive_mask=drive_mask)

    assert sim.device_bus.snapshot() == before


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
@pytest.mark.parametrize("gpo", [0, 1 << 4])
def test_last_detach_restores_active_loopback(mode, gpo):
    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 8, "rtu0", 8)
    port.set_loopback_group(1, True)
    port.write_r30(gpo)
    device = port.attach_device(_PinDevice(4, value=1 - _level(gpo, 4)))
    port.tick_devices(0)
    assert _level(port.gpi, 4) != _level(gpo, 4)

    port.detach_device(device)

    assert _level(port.gpi, 4) == _level(gpo, 4)


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
@pytest.mark.parametrize("device_level", [0, 1])
def test_repeated_r30_preserves_device_input_over_loopback(mode, device_level):
    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
    port.set_loopback_group(1, True)
    gpo = ((1 - device_level) << 4) | (1 << 5)
    port.write_r30(gpo)
    if mode == "wired":
        sim.add_gpio_wire("pru0", 4, "rtu0", 6)
        device = sim.attach_device("rtu0", _PinDevice(6, value=device_level))
    else:
        device = port.attach_device(_PinDevice(4, value=device_level))
    assert _level(port.read_r31(), 4) == device_level
    calls = len(device.calls)

    for _ in range(3):
        port.write_r30(gpo)
        assert _level(port.read_r31(), 4) == device_level
        assert _level(port.read_r31(), 5) == 1  # unmanaged loopback still works
    assert len(device.calls) == calls

    port.write_r30(gpo & ~(1 << 5))
    assert _level(port.read_r31(), 4) == device_level
    assert _level(port.read_r31(), 5) == 0


class _ReactiveRelay(DeviceModel):
    def __init__(self, input_pin, output_pin):
        self.name = "relay"
        self.input_pin = input_pin
        self.output_pin = output_pin
        self.nets = {output_pin: PUSH_PULL}
        self.calls = []

    def tick(self, cycle, bus):
        self.calls.append((cycle, bus))
        return 1 << self.output_pin, _level(bus, self.input_pin) << self.output_pin


@pytest.mark.parametrize("through_port", [False, True])
def test_standalone_detach_propagates_release_to_reactive_peer(through_port):
    from pru_io.device_model import DeviceBus
    port = IOPort() if through_port else None
    bus = port.device_bus if port else DeviceBus()
    attach = port.attach_device if port else bus.attach
    low = attach(_PinDevice(0, value=0))
    peer = attach(_ReactiveRelay(0, 4))
    assert _level(bus.get_state()["bus"], 4) == 0
    bus.settle(100, 0)
    if port:
        port.advance_devices(110)
    else:
        bus.advance_cycles(None, 10, first_cycle=101)
    calls = len(peer.calls)

    (port.detach_device if port else bus.detach)(low)

    assert len(peer.calls) > calls
    assert _level(peer.calls[-1][1], 0) == 1
    assert peer.calls[-1][0] == 110
    assert _level(bus.get_state()["bus"], 4) == 1
    if port:
        assert _level(port.read_r31(), 4) == 1


def test_standalone_detach_uses_restored_bus_time():
    from pru_io.device_model import DeviceBus
    bus = DeviceBus()
    low = bus.attach(_PinDevice(0, value=0))
    peer = bus.attach(_ReactiveRelay(0, 4))
    bus.settle(100, 0)
    snap = bus.snapshot()
    bus.settle(200, 0)
    bus.restore(snap)

    bus.detach(low)

    assert peer.calls[-1][0] == 100


def test_standalone_attach_samples_current_r30_and_updates_r31():
    port = IOPort()
    port.set_gpo_drive_mask(1)
    port.write_r30(1)

    peer = port.attach_device(_ReactiveRelay(0, 4))

    assert _level(peer.calls[0][1], 0) == 1
    assert _level(port.read_r31(), 4) == 1
    calls = len(peer.calls)
    port.write_r30(1)
    assert len(peer.calls) == calls  # an unchanged write is not a new edge


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
def test_releasing_own_high_drive_does_not_hide_peer_falling_edge(mode):
    class ReleasingDriver(DeviceModel):
        nets = {4: PUSH_PULL}

        def __init__(self):
            self.seen = []

        def tick(self, cycle, bus):
            self.seen.append(_level(bus, 4))
            return (16, 16) if bus & 1 else (0, 0)

    class PeerPuller(DeviceModel):
        nets = {4: OPEN_DRAIN}

        def tick(self, cycle, bus):
            return (0, 0) if bus & 1 else (16, 0)

    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 4, "pru0", 6)
    port.set_gpo_drive_mask(1)
    port.write_r30(1)
    driver = port.attach_device(ReleasingDriver())
    port.attach_device(PeerPuller())
    port.tick_devices(0)
    assert _level(port.gpi, 4) == 1
    driver.seen.clear()

    port.write_r30(0)

    assert driver.seen == [1, 0]
    assert _level(port.gpi, 4) == 0


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
def test_two_open_drain_releases_propagate_the_shared_rising_edge(mode):
    class ReleasingPuller(DeviceModel):
        nets = {4: OPEN_DRAIN}

        def __init__(self):
            self.seen = []

        def tick(self, cycle, bus):
            self.seen.append(_level(bus, 4))
            return (0, 0) if bus & 1 else (16, 0)

    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 4, "pru0", 6)
    port.set_gpo_drive_mask(1)
    devices = [port.attach_device(ReleasingPuller()) for _ in range(2)]
    port.tick_devices(0)
    assert _level(port.gpi, 4) == 0
    for device in devices:
        device.seen.clear()

    port.write_r30(1)

    assert [device.seen for device in devices] == [[0, 1], [0, 1]]
    assert _level(port.gpi, 4) == 1


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
def test_reactive_peer_sees_relay_output_in_same_settle(mode):
    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 8, "rtu0", 8)
    port.set_gpo_drive_mask(1)
    relay = port.attach_device(_ReactiveRelay(0, 4))
    watcher = port.attach_device(_ReactiveRelay(4, 5))
    port.write_r30(1)
    watcher.calls.clear()
    relay.calls.clear()

    port.write_r30(0)

    assert _level(watcher.calls[-1][1], 4) == 0
    assert _level(port.gpi, 5) == 0
    assert len(watcher.calls) <= 2
    # The relay changed its own output and must not consume that as a fresh edge.
    assert len(relay.calls) <= 2


def test_cross_core_reactive_peer_sees_new_drive_before_settle_returns():
    sim = Simulator()
    source = sim.cores["pru0"].io_port
    source.set_gpo_drive_mask(1)
    sim.attach_device("pru0", _ReactiveRelay(0, 4))
    watcher = sim.attach_device("rtu0", _ReactiveRelay(7, 5))
    sim.add_gpio_wire("pru0", 4, "rtu0", 7)
    source.write_r30(1)
    watcher.calls.clear()

    source.write_r30(0)

    assert _level(watcher.calls[-1][1], 7) == 0
    assert _level(sim.cores["rtu0"].io_port.gpi, 5) == 0
    assert len(watcher.calls) <= 2


def test_standalone_reactive_watcher_sees_each_timed_edge():
    port = IOPort()
    port.attach_device(_PinDevice(0, value=0, name="clock", time_driven=True))
    watcher = port.attach_device(_ReactiveRelay(0, 4))
    watcher.calls.clear()

    port.advance_devices(4)

    assert [cycle for cycle, _ in watcher.calls] == [1, 2, 3, 4]
    assert [_level(bus, 0) for _, bus in watcher.calls] == [0, 1, 0, 1]


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
def test_device_does_not_resample_its_own_new_drive(mode):
    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 4, "pru0", 6)
    port.set_gpo_drive_mask(1)
    relay = port.attach_device(_ReactiveRelay(0, 4))
    port.write_r30(1)
    relay.calls.clear()

    port.write_r30(0)

    assert len(relay.calls) == 1
    assert _level(port.gpi, 4) == 0


@pytest.mark.parametrize("mode", ["standalone", "unwired", "wired"])
def test_later_idle_timed_cycles_do_not_reconsume_reactive_output(mode):
    class HeldClock(DeviceModel):
        time_driven = True
        nets = {0: PUSH_PULL}

        def tick(self, cycle, bus):
            return (0, 0) if cycle == 0 else (1, 0)

    if mode == "standalone":
        port = IOPort()
    else:
        sim = Simulator()
        port = sim.cores["pru0"].io_port
        if mode == "wired":
            sim.add_gpio_wire("pru0", 4, "pru0", 6)
    port.attach_device(HeldClock())
    relay = port.attach_device(_ReactiveRelay(0, 4))
    relay.calls.clear()

    port.advance_devices(4)

    assert [cycle for cycle, _ in relay.calls] == [1]


def _record_i2c_events(model, start_cycle, transactions):
    for cycle in range(start_cycle, start_cycle + transactions * 4, 4):
        for offset, bus in enumerate((3, 1, 0, 3)):
            model.tick(cycle + offset, bus)


def test_ui_event_payload_and_snapshot_stay_bounded_and_restore_evicted_events(monkeypatch):
    from ui import server as ui_server

    sim = Simulator()
    monkeypatch.setattr(ui_server, "sim", sim)
    model = sim.attach_device("pru0", TCA9538Model())
    _record_i2c_events(model, 0, 1000)
    before = model.events()
    snap = ui_server._snapshot("pru0")

    assert len(before) == 256
    assert before[-1] == {"cycle": 3999, "kind": "stop"}
    assert len(sim.device_state()["events"]) == 256
    assert len(snap["device_bus"]["devices"][0]["events"]) == 256

    _record_i2c_events(model, 4000, 1000)
    sim.reset("pru0")
    ui_server._restore("pru0", snap)

    assert model.events() == before
    assert model.faults() == []
    _record_i2c_events(model, 4000, 1)
    replay = model.events()
    ui_server._restore("pru0", snap)
    _record_i2c_events(model, 4000, 1)
    assert model.events() == replay
    assert snap["device_bus"]["devices"][0]["events"] == before


def test_ui_event_payload_is_bounded_across_multiple_devices():
    sim = Simulator()
    for pin in (0, 4):
        model = sim.attach_device("pru0", TCA9538Model(scl_pin=pin, sda_pin=pin + 1))
        for cycle in range(1000):
            model.tick(cycle, (3 if cycle & 1 else 1) << pin)

    state = sim.device_state()

    assert len(state["events"]) == 256
    assert state["events"][-1]["cycle"] == 999


def test_recurring_contention_retention_is_bounded_and_snapshot_restores_history():
    from pru_io.device_model import DeviceBus

    bus = DeviceBus()
    device = bus.attach(_PinDevice(4, value=1))
    bus.set_pru_drive_mask(1 << 4)
    for cycle in range(600):
        device.value = cycle & 1
        bus.settle(cycle, 1 << 4)
    snap = bus.snapshot()

    assert len(bus.contentions) == len(bus.contention_records) == 256
    assert bus.contention_records[-1]["cycle"] == 598
    assert bus.get_state()["contentions"] == 256

    for cycle in range(600, 1200):
        device.value = cycle & 1
        bus.settle(cycle, 1 << 4)
    bus.reset()
    bus.restore(snap)

    assert bus.contentions == snap["contentions"]
    assert bus.contention_records == snap["contention_records"]
    assert bus.get_state()["contentions"] == 256
    device.value = 0
    bus.settle(600, 1 << 4)
    assert bus.contention_records[-1]["cycle"] == 600
    assert snap["contention_records"][-1]["cycle"] == 598


def test_repeated_tca_faults_and_their_snapshots_are_bounded():
    model = TCA9538Model()
    for cycle in range(1000):
        model.tick(cycle, 3 if cycle & 1 else 1)

    before = model.faults()
    snap = model.snapshot()

    assert len(before) == len(snap["faults"]) == 256
    model.reset()
    model.restore(snap)
    assert model.faults() == before


def test_attaching_a_timed_device_to_a_standalone_port_does_not_advance_it():
    port = IOPort()
    device = port.attach_device(_TickCounter())
    assert device.ticks == 0
    port.write_r30(1)
    assert device.ticks == 0


def test_bare_core_r30_changes_do_not_add_timed_device_cycles():
    bare = PRUCore("PRU0", Simulator().memory, XFRBus(), IOPort())
    device = bare.io_port.attach_device(_TickCounter())
    assert bare.load_asm("ldi r30, 1\nldi r30, 0\nldi r30, 2\nhalt") == []
    bare.run()
    assert bare.counters.cycles == 4
    assert device.ticks == 4


def _device_driver_id(record: dict) -> int:
    for driver in record["drivers"]:
        if driver["type"] == "device":
            return driver["device_id"]
    raise AssertionError(f"No device driver in {record!r}")


def test_recycled_device_address_does_not_inherit_detached_contentions(monkeypatch):
    import pru_io.device_model as device_model

    real_id = id
    recycled_addr = 0x12345678

    # Shared-bus Simulator path.
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 4)
    dev_a = _PinDevice(4, value=1, name="dev_a")
    dev_b = _PinDevice(4, value=0, name="dev_b")

    def fake_id(obj):
        if obj is dev_a or obj is dev_b:
            return recycled_addr
        return real_id(obj)

    monkeypatch.setattr(device_model, "id", fake_id, raising=False)

    sim.attach_device("pru0", dev_a)
    records_a = sim.device_bus.contentions_for_device(dev_a)
    assert len(records_a) == 1
    serial_a = _device_driver_id(records_a[0])
    assert serial_a != recycled_addr

    sim.detach_device(dev_a)
    assert sim.device_bus.contentions_for_device(dev_a) == []
    assert sim.device_bus.contentions_for_device(dev_b) == []

    sim.attach_device("pru0", dev_b)
    assert sim.device_bus.contentions_for_device(dev_b) == []
    assert sim.device_bus.faults_for_device(dev_b) == []

    dev_b.value = 1
    sim.device_bus._last_inputs.clear()
    sim.device_bus.settle(1, 0, port="pru0")
    records_b = sim.device_bus.contentions_for_device(dev_b)
    assert len(records_b) == 1
    assert _device_driver_id(records_b[0]) != serial_a
    assert len(sim.device_bus.contention_records) == 2

    # Stand-alone DeviceBus path.
    bus = device_model.DeviceBus()
    bus.set_pru_drive_mask(1 << 4)
    dev_a = _PinDevice(4, value=1, name="standalone_a")
    dev_b = _PinDevice(4, value=0, name="standalone_b")

    bus.attach(dev_a)
    standalone_a = bus.contentions_for_device(dev_a)
    assert len(standalone_a) == 1
    bus.detach(dev_a)
    assert bus.contentions_for_device(dev_b) == []

    bus.attach(dev_b)
    assert bus.contentions_for_device(dev_b) == []


def test_snapshot_restore_preserves_device_serials_and_reset_port():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 4)
    dev_a = sim.attach_device("pru0", _PinDevice(4, value=1, name="dev_a"))
    before = sim.device_bus.contentions_for_device(dev_a)
    assert len(before) == 1
    serial_a = _device_driver_id(before[0])
    snap = sim.device_bus.snapshot()

    sim.detach_device(dev_a)
    dev_b = sim.attach_device("pru0", _PinDevice(4, value=1, name="dev_b"))
    records_b = sim.device_bus.contentions_for_device(dev_b)
    assert len(records_b) == 1
    assert _device_driver_id(records_b[0]) > serial_a

    sim.device_bus.restore(snap)
    assert sim.device_bus.contentions_for_device(dev_a) == before
    assert sim.device_bus.contentions_for_device(dev_b) == []

    dev_c = sim.attach_device("pru1", _PinDevice(4, value=0, name="dev_c"))
    assert sim.device_bus.contentions_for_device(dev_c) == []

    sim.reset("pru0")
    assert sim.device_bus.contentions_for_device(dev_a) == []
    assert sim.device_bus._active_conflicts == {}


def test_deepcopy_device_bus_rekeys_serials_and_isolates_state():
    import copy

    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 4)
    sim.add_gpio_wire("pru0", 0, "pru1", 0)
    dev = sim.attach_device("pru0", _PinDevice(4, value=1, name="orig"))
    sim.lease_gpio_outputs("pru0", 1 << 5, dev, drive_mask=1 << 5)
    assert len(sim.device_bus.contentions_for_device(dev)) == 1

    cloned = copy.deepcopy(sim)
    cloned_dev = cloned.device_bus.devices[0]
    assert cloned_dev is not dev
    assert len(cloned.device_bus.contentions_for_device(cloned_dev)) == 1

    # Stepping/writing R30 on the clone must work without KeyError or affecting live sim.
    cloned.cores["pru0"].io_port.write_r30(1 << 4)
    assert len(cloned.device_bus.contentions_for_device(cloned_dev)) == 1

    cloned.detach_device(cloned_dev)
    assert cloned.device_bus.devices == []
    assert cloned.io("pru0")["gpo_drive_mask"] == 1 << 4
    assert sim.device_bus.devices == [dev]
    assert sim.io("pru0")["gpo_drive_mask"] == (1 << 4) | (1 << 5)


def test_duplicate_attach_is_rejected_without_mutating_bus():
    import pytest
    from pru_io.device_model import DeviceBus

    # Registered-port Simulator path.
    sim = Simulator()
    dev = sim.attach_device("pru0", _PinDevice(4, value=1))
    before = sim.device_bus.snapshot()
    with pytest.raises(ValueError, match="already attached"):
        sim.attach_device("pru0", dev)
    assert sim.device_bus.snapshot() == before
    sim.detach_device(dev)
    sim.device_bus.settle(1, 0, port="pru0")
    assert sim.device_bus.devices == []

    # Stand-alone DeviceBus path.
    bus = DeviceBus()
    standalone = bus.attach(_PinDevice(2, value=0))
    snap = bus.snapshot()
    with pytest.raises(ValueError, match="already attached"):
        bus.attach(standalone)
    assert bus.snapshot() == snap
    bus.detach(standalone)
    bus.settle(1, 0)
    assert bus.devices == []


def test_restore_legacy_snapshot_translates_device_ids_to_serials():
    sim = Simulator()
    sim.set_gpio_drive_mask("pru0", 1 << 4)
    dev = sim.attach_device("pru0", _PinDevice(4, value=1, name="legacy"))
    snap = sim.device_bus.snapshot()

    # Simulate a pre-serial snapshot using raw id(dev) and no serial fields.
    raw_id = id(dev)
    snap.pop("device_serials")
    snap.pop("next_device_serial")
    for record in snap["contention_records"]:
        for driver in record["drivers"]:
            if driver["type"] == "device":
                driver["device_id"] = raw_id
    snap["active_conflicts"] = {
        net: tuple(
            (name, value, mode, raw_id if device_id is not None else None)
            for name, value, mode, device_id in identity
        )
        for net, identity in snap["active_conflicts"].items()
    }

    sim.device_bus.restore(snap)
    restored = sim.device_bus.contentions_for_device(dev)
    assert len(restored) == 1
    assert _device_driver_id(restored[0]) == sim.device_bus._device_serial(dev)

    # Settling unchanged state must not duplicate the restored active conflict.
    sim.device_bus.settle(1, 0, port="pru0")
    assert len(sim.device_bus.contentions) == 1
    assert len(sim.device_bus.contentions_for_device(dev)) == 1
