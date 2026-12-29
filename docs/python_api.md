# Running the simulator from Python

Run Python from the repository root after installing `requirements.txt`.
`Simulator()` reads `memory.cfg`; pass `config_path="config/memory_am261x.cfg"`
to select another supplied target. Loading source returns a list of errors;
always check it before stepping. PCs are instruction word addresses, and
`step` counts instructions, not cycles. Memory and peripheral waits can add
cycles, and on a halted or finished RTU core with a busy XFR2TR task ring,
`step` advances one simulated cycle (and shared IEP time) without retiring an
instruction until the ring drains. No wall-clock sleep is needed: time
advances only through `step` or `step_paced` calls.
Every Python block below is an independent example executed by
`tests/test_documentation.py`.

Load, step, then run to a register condition with a bounded loop:

```python
from simulator import Simulator

sim = Simulator()
assert sim.load("pru0", "ldi r1, 0\nadd r1, r1, 1\nqbne 1, r1, 5\nhalt") == []
state = sim.step("pru0")
assert state["pc"] == 1 and state["cycles"] == 1
for _ in range(20):
    if sim.registers("pru0")[1] == 5:
        break
    state = sim.step("pru0")
    assert state["fault"] is None
    assert not state["halted"], "program halted before the condition"
else:
    raise AssertionError("condition not reached within the instruction budget")
assert sim.registers("pru0")[1] == 5
```

`sim.registers(core)` returns 32 integers. `sim.memory_read(address, length)`
returns bytes. Pin lists contain twenty GPIO levels; output drive enables
are separate from R30. This example reads registers, shared memory and pins:

```python
from simulator import Simulator

sim = Simulator()
sim.set_gpio_drive_mask("pru0", 1 << 5)
assert sim.load("pru0", "ldi r1, 42\nsbco &r1, c24, 0, 4\nset r30.t5\nhalt") == []
for _ in range(10):
    state = sim.step("pru0")
    assert state["fault"] is None
    if state["halted"]:
        break
assert state["halted"]
assert sim.registers("pru0")[1] == 42
assert sim.memory_read(0, 4) == b"\x2a\x00\x00\x00"
assert sim.io("pru0")["gpo_pins"][5] == 1
assert len(sim.io("pru0")["gpi_pins"]) == 20
```

To drive an input at a chosen cycle, advance to an instruction boundary,
check the cycle count, and change the pin before the next instruction samples
it. Here cycle 3 means three instructions have completed. For instructions
with stalls, choose an available boundary; `step` cannot inject in the middle
of an instruction. A time-driven `DeviceModel` is useful for per-cycle pin
stimulus during stalls (see [device bus](device_bus.md)).

```python
from simulator import Simulator

sim = Simulator()
assert sim.load("pru0", "nop\nnop\nnop\nmov r1, r31\nhalt") == []
sim.set_input("pru0", 5, False)
state = sim.step("pru0", count=3)
assert state["cycles"] == 3
sim.set_input("pru0", 5, True)
sim.step("pru0")
assert sim.registers("pru0")[1] & (1 << 5)
```

Another processor can be represented by a host memory write between PRU
instructions. Use the shared `MemoryBus.write(address, bytes)`; the write is
immediate and does not consume PRU cycles. It models the visible memory
update, without simulating another CPU, its caches or bus arbitration.
This writes DRAM0 after cycle 2, before the PRU's load:

```python
from simulator import Simulator

sim = Simulator()
assert sim.load("pru0", "nop\nnop\nlbbo &r1, r0, 0, 4\nhalt") == []
state = sim.step("pru0", count=2)
assert state["cycles"] == 2
sim.memory.write(0, (0x12345678).to_bytes(4, "little"))
assert sim.cores["pru0"].counters.cycles == 2
sim.step("pru0")
assert sim.registers("pru0")[1] == 0x12345678
```

For two cores, `step_paced` advances the lead and catches up the follower by
elapsed simulated time. `step_paced_many` accepts a list of followers, including
just one. Check `complete` and count actual `lead_steps`: a bounded catch-up
can finish only part of a batch. Retry `pacing_incomplete`; other incomplete
reasons need caller handling. `guard_ns` applies when both PERIF routes are
active. This is instruction-level pacing, with the ordering limits described
in [device capabilities](device_capabilities.md).

```python
from simulator import Simulator

sim = Simulator()
for core in ("pru0", "pru1"):
    assert sim.load(core, "ldi r1, 1\nadd r1, r1, 1\nhalt") == []
result = sim.step_paced("pru0", "pru1", count=1, guard_ns=0)
assert result["complete"] and result["lead_steps"] == 1
remaining = 2
for _ in range(10):
    result = sim.step_paced_many("pru0", ["pru1"], count=remaining, guard_ns=0)
    remaining -= result["lead_steps"]
    if result["complete"]:
        break
    assert result["reason"] == "pacing_incomplete", result
else:
    raise AssertionError("paced execution did not complete")
assert remaining == 0
assert all(sim.cores[core].halted for core in ("pru0", "pru1"))
assert sim.registers("pru0")[1] == sim.registers("pru1")[1] == 2
```

Attach a pin device through `attach_device`. Here a stateless fixture drives
pin 5 high; the PRU releases its outputs to avoid contention. `tick` returns
a drive mask and values, not a new R31 value. A stateful device should also
implement `reset`, `snapshot`, `restore`, `events` and `faults`; see
[device bus](device_bus.md) for the contract and supplied protocol devices.

```python
from simulator import Simulator
from pru_io.device_model import DeviceModel, PUSH_PULL

class HighInput(DeviceModel):
    name = "high_input"
    nets = {5: PUSH_PULL}

    def tick(self, cycle, bus):
        return 1 << 5, 1 << 5

sim = Simulator()
sim.set_gpio_drive_mask("pru0", 0)
device = sim.attach_device("pru0", HighInput())
assert sim.load("pru0", "mov r1, r31\nhalt") == []
sim.step("pru0")
assert sim.registers("pru0")[1] & (1 << 5)
assert not device.faults()
sim.detach_device(device)
assert device not in sim.device_bus.devices
```

Use `sim.reset(core)` to restart one core; `sim.hard_reset()` resets all
cores, the IEP timeline, PWM, constant-table control registers and shared
scratchpad/XFR state. It preserves ordinary RAM and peripheral configuration
such as the GPCFG mux and loopback parameters. Loading a program is not a
full hardware reset.

Use [simulate.py](../skills/pru-assembly/scripts/simulate.py) for routine assembly
or ELF checks with fixed budgets, condition checks and pin-edge timing reports.
Use the [MCP server](mcp_server.md) for tool-based interactive loading,
inspection, breakpoints and run control. Use Python when your test needs
custom stimuli, memory updates, device fixtures or assertions across cores.
