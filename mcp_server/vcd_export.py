"""Deterministic VCD export for PRU GPIO waveforms.

The exporter deliberately omits wall-clock metadata and uses timestamps relative
to the beginning of a capture.  This makes the same loaded program and simulator
configuration produce byte-identical output, suitable for CI comparisons.
"""

from __future__ import annotations

from fractions import Fraction
import hashlib
import math
from pathlib import Path


def parse_pin_selection(selection: str) -> list[int]:
    """Parse comma-separated pins and inclusive ranges into sorted pin numbers."""
    pins: set[int] = set()
    if not selection.strip():
        raise ValueError("Pin selection must not be empty")
    for item in selection.split(","):
        item = item.strip()
        if not item:
            raise ValueError(f"Invalid pin selection: {selection!r}")
        if "-" in item:
            start_text, end_text = item.split("-", 1)
            start, end = int(start_text, 0), int(end_text, 0)
            if start > end:
                raise ValueError(f"Pin range must be ascending: {item!r}")
            pins.update(range(start, end + 1))
        else:
            pins.add(int(item, 0))
    if min(pins) < 0 or max(pins) > 19:
        raise ValueError("PRU GPIO pins must be in the range 0-19")
    return sorted(pins)


def _vcd_identifiers(count: int) -> list[str]:
    """Return compact printable VCD identifiers (base-94 ASCII 33..126)."""
    alphabet = [chr(code) for code in range(33, 127)]
    base = len(alphabet)
    identifiers: list[str] = []
    for index in range(count):
        value = index
        chars = []
        while True:
            chars.append(alphabet[value % base])
            value = value // base - 1
            if value < 0:
                break
        identifiers.append("".join(reversed(chars)))
    return identifiers


def _validate_guard_ns(guard_ns: float) -> float:
    if isinstance(guard_ns, bool) or not isinstance(guard_ns, (int, float)):
        raise ValueError("guard_ns must be a number")
    if isinstance(guard_ns, float) and not math.isfinite(guard_ns):
        raise ValueError("guard_ns must be finite")
    if guard_ns < 0:
        raise ValueError("guard_ns must be non-negative")
    return float(guard_ns)


def _units_to_fs(delta_units: int, time_units_per_second: int) -> int:
    return round(
        Fraction(delta_units * 1_000_000_000_000_000, time_units_per_second)
    )


def _write_vcd(path: str | Path, lines: list[str]) -> tuple[Path, bytes]:
    output = ("\n".join(lines) + "\n").encode("ascii")
    output_path = Path(path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(output)
    return output_path, output


def export_pin_waveform(sim, core: str, path: str, max_steps: int = 10000,
                        pins: str = "0-19", include_gpi: bool = False,
                        include_pwm: bool = False) -> dict:
    """Run a loaded PRU core and export selected GPIO pins as deterministic VCD.

    Values are sampled before execution and after every retired instruction.
    Timestamps are relative to the capture start while ``start_cycle`` and
    ``end_cycle`` retain the corresponding absolute simulator counter values.

    ``complete`` is true only when the core halts or reaches the end of its
    loaded program.  ``success`` mirrors ``complete``: a valid partial VCD is
    still written when the step budget is exhausted, but that capture must not
    be reported as a successful complete run.
    """
    if max_steps < 0:
        raise ValueError("max_steps must be non-negative")

    selected_pins = parse_pin_selection(pins)
    pru = sim._get_core(core)
    clock_mhz = sim._pru_clock_mhz
    cycle_period_ps = round(1_000_000 / clock_mhz)
    if cycle_period_ps <= 0:
        raise ValueError(f"Invalid PRU clock frequency: {clock_mhz}")

    kinds = ["gpo"] + (["gpi"] if include_gpi else [])
    signals = [(kind, pin) for kind in kinds for pin in selected_pins]
    if include_pwm:
        if not hasattr(sim, "pwm"):
            raise ValueError("include_pwm needs an ICSSG target with a PWM module")
        signals += [("pwm", pin) for pin in range(24)]
    identifiers = _vcd_identifiers(len(signals))
    signal_ids = dict(zip(signals, identifiers))

    lines = [
        "$version TI PRU Simulator deterministic VCD exporter $end",
        "$timescale 1ps $end",
        f"$scope module {core} $end",
    ]
    metadata_signals = []
    for kind, pin in signals:
        identifier = signal_ids[(kind, pin)]
        name = f"{kind}_{pin}"
        lines.append(f"$var wire 1 {identifier} {name} $end")
        metadata_signals.append({"name": name, "kind": kind, "pin": pin})
    lines.extend(["$upscope $end", "$enddefinitions $end", "#0"])

    def snapshot() -> dict[tuple[str, int], int]:
        io_state = sim.io(core)
        return {(kind, pin): ("z" if io_state["pwm_pins"][pin] is None
                               else io_state["pwm_pins"][pin]) if kind == "pwm"
                else io_state[f"{kind}_pins"][pin] for kind, pin in signals}

    previous = snapshot()
    for signal in signals:
        lines.append(f"{previous[signal]}{signal_ids[signal]}")

    start_cycle = pru.counters.cycles
    steps_executed = 0
    transition_count = 0
    for _ in range(max_steps):
        if pru.halted or pru.pc >= len(pru.instructions):
            break
        before_cycle = pru.counters.cycles
        pru.step()
        if pru.counters.cycles == before_cycle:
            break
        steps_executed += 1
        current = snapshot()
        changes = [signal for signal in signals if current[signal] != previous[signal]]
        if changes:
            timestamp = (pru.counters.cycles - start_cycle) * cycle_period_ps
            lines.append(f"#{timestamp}")
            for signal in changes:
                lines.append(f"{current[signal]}{signal_ids[signal]}")
            transition_count += len(changes)
        previous = current

    output_path, output = _write_vcd(path, lines)

    complete = pru.halted or pru.pc >= len(pru.instructions)
    if pru.halted:
        stop_reason = "halted"
    elif pru.pc >= len(pru.instructions):
        stop_reason = "end_of_program"
    else:
        stop_reason = "max_steps"

    return {
        "success": complete,
        "complete": complete,
        "path": str(output_path),
        "core": core,
        "clock_mhz": clock_mhz,
        "timescale": "1ps",
        "cycle_period_ps": cycle_period_ps,
        "start_cycle": start_cycle,
        "end_cycle": pru.counters.cycles,
        "steps_executed": steps_executed,
        "halted": pru.halted,
        "stop_reason": stop_reason,
        "signals": metadata_signals,
        "transition_count": transition_count,
        "bytes": len(output),
        "sha256": hashlib.sha256(output).hexdigest(),
    }


def export_multicore_waveform(
    sim,
    path: str,
    lead: str = "pru0",
    followers: list[str] | tuple[str, ...] | None = None,
    max_steps: int = 10000,
    pins: str = "0-19",
    include_gpi: bool = False,
    include_pwm: bool = False,
    guard_ns: float = 0.0,
) -> dict:
    """Run a lead core and followers on the paced scheduler and export one VCD.

    Writes one ``$scope module <core> $end`` per core (and ``$scope module pwm $end``
    when ``include_pwm`` is true) on a single deterministic femtosecond time axis
    derived from ``sim.iep``.  Core signals are stamped at the stepping core's
    virtual time without merging follower edges into lead steps, while shared
    PWM pads are stamped at the shared IEP clock time.  Any transitions on a
    signal that collapse into the same ``1fs`` timestamp are counted in
    ``collapsed_transitions``.
    """
    if max_steps < 0:
        raise ValueError("max_steps must be non-negative")
    guard_ns = _validate_guard_ns(guard_ns)
    follower_list = ["pru1"] if followers is None else list(followers)
    if not follower_list:
        raise ValueError("followers must not be empty")

    all_cores = [lead, *follower_list]
    if len(set(all_cores)) != len(all_cores):
        raise ValueError("lead and followers must name distinct cores")
    for name in all_cores:
        sim._get_core(name)

    selected_pins = parse_pin_selection(pins)
    if include_pwm and not hasattr(sim, "pwm"):
        raise ValueError("include_pwm needs an ICSSG target with a PWM module")

    kinds = ["gpo"] + (["gpi"] if include_gpi else [])
    core_signals = {
        core: [(kind, core, pin) for kind in kinds for pin in selected_pins]
        for core in all_cores
    }
    signals: list[tuple[str, str | None, int]] = [
        sig for core in all_cores for sig in core_signals[core]
    ]
    if include_pwm:
        signals.extend(("pwm", None, pin) for pin in range(24))

    identifiers = _vcd_identifiers(len(signals))
    signal_ids = dict(zip(signals, identifiers))

    lines = [
        "$version TI PRU Simulator deterministic VCD exporter $end",
        "$timescale 1fs $end",
    ]
    metadata_signals: list[dict] = []
    for core in all_cores:
        lines.append(f"$scope module {core} $end")
        for kind, _, pin in core_signals[core]:
            sig = (kind, core, pin)
            name = f"{kind}_{pin}"
            lines.append(f"$var wire 1 {signal_ids[sig]} {name} $end")
            metadata_signals.append({
                "core": core,
                "name": name,
                "kind": kind,
                "pin": pin,
            })
        lines.append("$upscope $end")
    if include_pwm:
        lines.append("$scope module pwm $end")
        for pin in range(24):
            sig = ("pwm", None, pin)
            name = f"pwm_{pin}"
            lines.append(f"$var wire 1 {signal_ids[sig]} {name} $end")
            metadata_signals.append({
                "core": None,
                "name": name,
                "kind": "pwm",
                "pin": pin,
            })
        lines.append("$upscope $end")
    lines.extend(["$enddefinitions $end", "#0"])

    def snapshot() -> dict[tuple[str, str | None, int], int | str]:
        io_by_core = {core: sim.io(core) for core in all_cores}
        values: dict[tuple[str, str | None, int], int | str] = {}
        for kind, core, pin in signals:
            if kind == "pwm":
                level = io_by_core[lead]["pwm_pins"][pin]
                values[(kind, core, pin)] = "z" if level is None else level
            else:
                values[(kind, core, pin)] = io_by_core[core][f"{kind}_pins"][pin]
        return values

    initial = snapshot()
    for sig in signals:
        lines.append(f"{initial[sig]}{signal_ids[sig]}")

    start_cycles = {c: sim.cores[c].counters.cycles for c in all_cores}
    start_time_units = min(
        sim.iep.core_time_units(c, start_cycles[c]) for c in all_cores
    )
    time_units_per_second = sim.iep.time_units_per_second
    steps_by_core = {c: 0 for c in all_cores}
    last_sampled = dict(initial)
    events: list[tuple[int, int, tuple[str, str | None, int], int | str]] = []
    seq = 0

    def make_observer(core_name: str, orig_observer):
        def observe(elapsed_cycles: int) -> None:
            nonlocal seq
            if orig_observer is not None:
                orig_observer(elapsed_cycles)
            steps_by_core[core_name] += 1
            c_units = sim.iep.core_time_units(
                core_name, sim.cores[core_name].counters.cycles
            )
            core_t_fs = _units_to_fs(
                c_units - start_time_units, time_units_per_second
            )
            iep_t_fs = (
                _units_to_fs(
                    sim.iep.global_time_units - start_time_units,
                    time_units_per_second,
                )
                if include_pwm
                else core_t_fs
            )
            current = snapshot()
            for sig in signals:
                val = current[sig]
                if val != last_sampled[sig]:
                    ts = iep_t_fs if sig[0] == "pwm" else core_t_fs
                    events.append((ts, seq, sig, val))
                    seq += 1
                    last_sampled[sig] = val

        return observe

    def core_done(pru) -> bool:
        return pru.halted or pru.pc >= len(pru.instructions)

    def any_fault() -> bool:
        return any(sim.cores[c].fault is not None for c in all_cores)

    def all_done() -> bool:
        return all(core_done(sim.cores[c]) for c in all_cores)

    stop_reason: str | None = None
    breakpoint_core: str | None = None
    stopped_follower: str | None = None
    bp_hit: list[str] = []

    def follow_stop(follower: str) -> bool:
        if sim.cores[follower].pc in sim.cores[follower].breakpoints:
            bp_hit.append(follower)
            return True
        return False

    saved_observers = {c: sim.cores[c].cycle_observer for c in all_cores}
    try:
        for c in all_cores:
            sim.cores[c].cycle_observer = make_observer(c, saved_observers[c])

        for _ in range(max_steps):
            if any_fault():
                stop_reason = "core_fault"
                break
            if all_done():
                break
            hit_core = next(
                (c for c in all_cores
                 if not core_done(sim.cores[c])
                 and sim.cores[c].pc in sim.cores[c].breakpoints),
                None,
            )
            if hit_core is not None:
                stop_reason = "breakpoint"
                breakpoint_core = hit_core
                break

            bp_hit.clear()
            pacing = sim.step_paced_many(
                lead, follower_list, count=1, guard_ns=guard_ns, stop=follow_stop
            )
            if any_fault():
                stop_reason = "core_fault"
                break
            if pacing.get("reason") == "stopped":
                stop_reason = "breakpoint"
                breakpoint_core = bp_hit[0]
                break
            if not pacing["complete"]:
                stop_reason = pacing["reason"]
                stopped_follower = pacing.get("follower")
                break
            if all_done():
                break
            if core_done(sim.cores[lead]):
                stop_reason = "lead_halted"
                break
    finally:
        for c, observer in saved_observers.items():
            sim.cores[c].cycle_observer = observer

    if stop_reason is None:
        if any_fault():
            stop_reason = "core_fault"
        elif all_done():
            stop_reason = (
                "halted" if all(sim.cores[c].halted for c in all_cores)
                else "end_of_program"
            )
        else:
            stop_reason = "max_steps"

    complete = stop_reason in ("halted", "end_of_program")

    events.sort(key=lambda item: (item[0], item[1]))
    emitted_state = dict(initial)
    last_ts = 0
    transition_count = 0
    collapsed_transitions = 0
    idx = 0
    total_events = len(events)
    while idx < total_events:
        ts = events[idx][0]
        per_signal: dict[tuple[str, str | None, int], int | str] = {}
        count_per_signal: dict[tuple[str, str | None, int], int] = {}
        while idx < total_events and events[idx][0] == ts:
            _, _, sig, val = events[idx]
            per_signal[sig] = val
            count_per_signal[sig] = count_per_signal.get(sig, 0) + 1
            idx += 1
        changes = [
            sig for sig in signals
            if sig in per_signal and per_signal[sig] != emitted_state[sig]
        ]
        for sig, count in count_per_signal.items():
            emitted = 1 if per_signal[sig] != emitted_state[sig] else 0
            collapsed_transitions += count - emitted
        if changes:
            if ts > last_ts:
                lines.append(f"#{ts}")
                last_ts = ts
            for sig in changes:
                val = per_signal[sig]
                lines.append(f"{val}{signal_ids[sig]}")
                emitted_state[sig] = val
            transition_count += len(changes)

    output_path, output = _write_vcd(path, lines)

    def core_stop_reason(name: str) -> str:
        pru = sim.cores[name]
        if pru.fault is not None:
            return "core_fault"
        if stop_reason == "breakpoint" and breakpoint_core == name:
            return "breakpoint"
        if pru.halted:
            return "halted"
        if pru.pc >= len(pru.instructions):
            return "end_of_program"
        if (stop_reason in ("pacing_incomplete", "pacing_catchup_failed")
                and stopped_follower == name):
            return stop_reason
        if stop_reason == "max_steps":
            return "max_steps"
        return "incomplete"

    core_results: dict[str, dict] = {}
    for name in all_cores:
        pru = sim.cores[name]
        clock_hz = sim.iep.core_clock_hz(name)
        core_results[name] = {
            "core": name,
            "role": "lead" if name == lead else "follower",
            "clock_mhz": float(clock_hz / 1_000_000),
            "cycle_period_ps": round(Fraction(1_000_000_000_000, clock_hz)),
            "cycle_period_fs": round(Fraction(1_000_000_000_000_000, clock_hz)),
            "start_cycle": start_cycles[name],
            "end_cycle": pru.counters.cycles,
            "steps_executed": steps_by_core[name],
            "pc": pru.pc,
            "halted": pru.halted,
            "complete": core_done(pru) and pru.fault is None,
            "stop_reason": core_stop_reason(name),
            "fault": dict(pru.fault) if pru.fault is not None else None,
        }

    result = {
        "success": complete,
        "complete": complete,
        "path": str(output_path),
        "lead": lead,
        "followers": follower_list,
        "timescale": "1fs",
        "guard_ns": guard_ns,
        "lead_steps": steps_by_core[lead],
        "steps_executed": sum(steps_by_core.values()),
        "stop_reason": stop_reason,
        "cores": core_results,
        "signals": metadata_signals,
        "transition_count": transition_count,
        "collapsed_transitions": collapsed_transitions,
        "bytes": len(output),
        "sha256": hashlib.sha256(output).hexdigest(),
    }
    if breakpoint_core is not None:
        result["breakpoint_core"] = breakpoint_core
    return result
