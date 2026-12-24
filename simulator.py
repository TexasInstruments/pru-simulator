"""Simulator — top-level orchestrator wiring two PRU cores to shared memory and XFR buses.

Exposes a simple API for loading assembly, stepping, inspecting registers,
reading memory, and querying I/O state.
"""

import configparser
import copy
import math
import os
import logging
import re
from fractions import Fraction

from core.pru_core import PRUCore
from core.device_capabilities import get_device_capabilities
from mem.icssm_absent import (
    ICSSG_ONLY_BLOCKS, IcssgOnlyBlockRegion, icssg_only_regions,
    MODES as _ICSSG_ONLY_MODES, READ_ZERO)
from perif.pwm import IcssgPwm
from mem.memory_bus import MemoryBus
from mem.regions import MemoryRegion
from perif.iep import (IepTimer, IEP_SIZE, IEP_DEFAULT_CLOCK_MHZ, GLOBAL_CFG_RESET,
                       GLOBAL_CFG_RESET_AM261X)
from mem.constant_table import (
    AM335X_BLOCK_INDEX_MASK, AM335X_POINTER_BASES, ConstantTable, CTRL_REG_COUNT, CTRL_REG_OFFSET,
    POINTER_BASES, PROGRAMMABLE_FIRST)
from xfr.xfr_bus import XFRBus
from pru_io.device_model import DeviceBus, DeviceModel
from pru_io.io_port import IOPort
from pru_io.sd_filter import SigmaDeltaFilter
from pru_io.sd_registers import SDRegisters
from pru_io.tca9538 import TCA9538Device
from perif.peripheral_interface import PeripheralInterface
from perif.perif_registers import PerifRegisters
from perif.gpcfg import GpcfgRegisters, MUX_PERIF
from perif.loopback import Loopback

_GPCFG_INDEX = {"pru0": 0, "pru1": 1}   # rtu0 has no GPCFG GP-mux (TRM)
# RTU_PRU0/1 and TX_PRU0/1 CTRL bases, absent on ICSS-M.
_ICSSG_ONLY_CTRL_BASES = frozenset(
    base for name, base, _, _ in ICSSG_ONLY_BLOCKS if name.endswith(" Control"))
_MAX_CATCHUP_STEPS = 1000


logger = logging.getLogger(__name__)


def _cycles(section, key: str, where: str, default: str | None = None) -> int:
    """A cycle-count config value: an integer, 0 or more."""
    value = int(section.get(key, default))
    if value < 0:
        raise ValueError(f"[{where}] {key} must be 0 or more, got {value}")
    return value


class SDRegisterRegion(MemoryRegion):
    """Memory region backed by SD configuration registers with write callbacks.

    Note: MemoryRegion.__init__ allocates an unused _data bytearray (32 bytes).
    All reads/writes are delegated to SDRegisters._data. As a result, the
    step-back snapshot feature in server.py does not capture SD register state.
    """

    def __init__(self, sd_registers: SDRegisters):
        super().__init__("ICSS_SD_CFG", 0x00026044, 0x20, 2, 1, 0)
        self._sd_regs = sd_registers

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        return self._sd_regs.read(addr, length)

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        self._sd_regs.write(addr, data)


class PerifRegisterRegion(MemoryRegion):
    """Memory region backed by a per-core Peripheral Interface register block."""

    def __init__(self, perif_registers: PerifRegisters, base_addr: int):
        super().__init__("ICSS_PERIF_CFG", base_addr, 0x20, 2, 1, 0)
        self._regs = perif_registers

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        return self._regs.read(addr, length)

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        self._regs.write(addr, data)


class GpcfgRegion(MemoryRegion):
    """Memory region backed by the GPCFG0/1 registers (mux mode select)."""

    def __init__(self, gpcfg: GpcfgRegisters):
        super().__init__("ICSS_GPCFG", 0x00026008, 0x08, 2, 1, 0)
        self._gpcfg = gpcfg

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        return self._gpcfg.read(addr, length)

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        self._gpcfg.write(addr, data)


class IepRegisterRegion(MemoryRegion):
    """Memory region backed by the IEP0 timer (counter + compare registers)."""

    def __init__(self, iep: IepTimer, base_addr: int = 0x0002E000):
        super().__init__("ICSS_IEP", base_addr, IEP_SIZE, 2, 1, 0)
        self._iep = iep

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        return self._iep.read(addr - self.base_addr, length)

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        self._iep.write(addr - self.base_addr, data)


class IepClockRegisterRegion(MemoryRegion):
    """ICSS CFG IEPCLK word at C4 + 0x30; bit 0 selects the OCP clock."""

    BASE_ADDR = 0x00026030

    def __init__(self, iep: IepTimer):
        super().__init__("ICSS_IEPCLK", self.BASE_ADDR, 4, 2, 1, 0)
        self._iep = iep

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        local = addr - self.base_addr
        return self._iep.iepclk.to_bytes(4, "little")[local : local + length]

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        local = addr - self.base_addr
        value = bytearray(self._iep.iepclk.to_bytes(4, "little"))
        value[local : local + len(data)] = data
        self._iep.write_iepclk(int.from_bytes(value, "little"))


class SppRegisterRegion(MemoryRegion):
    """AM335x PRU-ICSS CFG SPP word at C4 + 0x34 (SPRUH73, PRU_ICSS_CFG SPP).

    Bit 1 XFR_SHIFT_EN is the scratchpad shift enable the XFR bus already
    models, so it reads and writes that state (measured on a BeagleBone Black,
    docs/silicon/am335x_profile/probes/scratchpad.asm). The other bits are
    stored.
    """

    BASE_ADDR = 0x00026034
    _XFR_SHIFT_EN = 1 << 1

    def __init__(self, xfr: XFRBus):
        super().__init__("ICSS_SPP", self.BASE_ADDR, 4, 2, 1, 0)
        self._xfr = xfr

    def _value(self) -> int:
        value = int.from_bytes(self._data, "little") & ~self._XFR_SHIFT_EN
        return value | (self._XFR_SHIFT_EN if self._xfr.xfr_shift_en else 0)

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        local = addr - self.base_addr
        return self._value().to_bytes(4, "little")[local : local + length]

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        local = addr - self.base_addr
        value = bytearray(self._value().to_bytes(4, "little"))
        value[local : local + len(data)] = data
        self._data[:] = value
        self._xfr.xfr_shift_en = bool(value[0] & self._XFR_SHIFT_EN)


class PruControlRegion(MemoryRegion):
    """CTRL window with a CYCLE register tracking the addressed simulator core.

    CYCLE is at 0x0c (TI PRU Software Support Package, pru_ctrl.h). Per
    SPRUIM2J (ICSSG_PRU_CYCLE) it is writable and does not wrap: a write
    clears the count on ICSSG targets, AM62x and AM335x (the last two
    measured); a count past FFFFFFFFh reads back saturated.

    CONTROL.COUNTER_ENABLE (bit 3) gates the count: a write that clears it
    holds CYCLE, and setting it again resumes from the held value. That is
    measured on AM62x PRU0 and PRU1 only, and assumed on the other targets.
    On AM62x the bit resets to 0; here the counter starts enabled, as it
    always has in this simulator, so firmware that never touches CONTROL
    still sees a running count. CONTROL reads back bit 3 as the
    live gate, so a read-modify-write of CONTROL keeps the counter running.
    A burst reads its words one after another, per_word_latency cycles
    apart, so when a core loads CYCLE as word k of a burst, it reads the
    count k * per_word_latency cycles after the burst's first word (measured
    on AM62x and AM335x PRU0, words 1-3; assumed on the other targets, with
    their own per-word cost). Host reads, and a core's loads of another
    core's CTRL window, see the addressed core's count as it stands: that
    core may not be running, and the simulator does not advance it during
    the burst. The other CONTROL bits are stored but have no effect, and the
    STALL register is not modelled. The rebase offset, the held count and
    the gate live in a hidden tail of the storage buffer so that
    snapshot/restore of the region carries them; an all-zero tail is the
    reset state.
    """

    _CONTROL = 0x00
    _COUNTER_ENABLE = 1 << 3
    _CYCLE = 0x0C
    # rebase offset, the count held while gated off, nonzero when gated off
    _OFFSET_BYTES = 24

    def __init__(self, core: PRUCore, backing: MemoryRegion, read_latency: int,
                 clear_on_write: bool = False, self_read_latency: int | None = None,
                 self_write_latency: int | None = None,
                 effect_after_first_cycle: bool = False, cores=None):
        super().__init__(backing.name, backing.base_addr, backing.size,
                         read_latency, backing.write_latency, backing.jitter,
                         backing.misaligned_write_penalty, backing.per_word_latency,
                         line_bytes=backing.line_bytes,
                         line_cross_fit=backing.line_cross_fit,
                         line_readers=backing.line_readers,
                         write_per_word_latency=backing.write_per_word_latency)
        self._core = core
        # Every simulated core, to tell a core's own access from one by
        # another core (or the host): a core may load or store another core's
        # CTRL window.
        self._cores = tuple(cores) if cores is not None else (core,)
        self._clear_on_write = clear_on_write
        self._effect_after_first_cycle = effect_after_first_cycle
        # RTU_PRU self-access costs (measured on LP-AM243, PR #84): when set,
        # a core reading or storing to its own CTRL window pays these latencies
        # instead of the window's, for every register. None keeps the window's.
        self._self_read_latency = self_read_latency
        self._self_write_latency = self_write_latency
        # Keep ordinary CTRL storage in the standard snapshot/restore buffer.
        self._data = backing._data
        self._data.extend(bytes(self._OFFSET_BYTES))

    def _tail(self, index: int) -> int:
        at = self.size + 8 * index
        return int.from_bytes(self._data[at:at + 8], "little", signed=True)

    def _set_tail(self, index: int, value: int) -> None:
        at = self.size + 8 * index
        self._data[at:at + 8] = value.to_bytes(8, "little", signed=True)

    def _offset(self) -> int:
        return self._tail(0)

    def _counting(self) -> bool:
        return self._tail(2) == 0

    def clear_cycle_offset(self) -> None:
        """Drop the CYCLE rebase and re-enable the counter; called when the
        addressed core's counter resets."""
        self._data[self.size:self.size + self._OFFSET_BYTES] = bytes(self._OFFSET_BYTES)

    def _own_access(self, flag: str) -> bool:
        """True while the addressed core itself is executing a load (*flag*
        "_load_active") or store ("_store_active") of this window. False for
        a host access and for one by another core."""
        issuer = next((c for c in self._cores if getattr(c, flag, False)), None)
        return issuer is self._core

    def _raw_count(self) -> int:
        if self._counting():
            return self._core.counters.cycles - self._offset()
        return self._tail(1)

    def deterministic_read_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        # Overridden here, not in calc_read_stalls, so that execution and the
        # headless runner's cycle-budget check charge the same cost.
        stalls = super().deterministic_read_stalls(addr, length, requester=requester)
        # Self-read of the core's own CTRL window (any register): the first
        # word is faster on the RTU_PRU; later words of a burst are not.
        if (self._self_read_latency is not None and requester is not None
                and requester.upper() == self._core.name):
            return stalls - (self.read_latency - self._self_read_latency)
        return stalls

    def calc_write_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        # Keyed on the requester, not on _store_active, so that the headless
        # runner's budget check prices a store before it executes.
        stalls = super().calc_write_stalls(addr, length, requester=requester)
        if (self._self_write_latency is not None and requester is not None
                and requester.upper() == self._core.name):
            return stalls - self.write_latency + self._self_write_latency
        return stalls

    def read(self, addr: int, length: int) -> bytes:
        data = bytearray(super().read(addr, length))
        if addr == self.base_addr + self._CONTROL and data:      # not an empty read
            data[0] = (data[0] & ~self._COUNTER_ENABLE & 0xFF) | (
                self._COUNTER_ENABLE if self._counting() else 0)
        cycle_addr = self.base_addr + self._CYCLE
        start, end = max(addr, cycle_addr), min(addr + length, cycle_addr + 4)
        if start < end:
            count = self._raw_count()
            if self._counting() and self._own_access("_load_active"):
                # Word position as _word_count counts words: by aligned word.
                count += ((start >> 2) - (addr >> 2)) * self.per_word_latency
            cycle = min(max(count, 0), 0xFFFFFFFF).to_bytes(4, "little")
            data[start - addr:end - addr] = cycle[start - cycle_addr:end - cycle_addr]
        return bytes(data)

    def write(self, addr: int, data: bytes) -> None:
        # A PRU store reaches CTRL before its instruction cycle is counted.
        # Measured: the LP-AM243 CYCLE clear (#84), and on AM62x the clear and
        # both COUNTER_ENABLE edges, all take effect at the end of the store's
        # first cycle. The AM243x/AM64x COUNTER_ENABLE edges are assumed to
        # follow the clear. Only PRU0/PRU1 stores are deferred: an RTU store
        # takes effect at the start of the store, which is not measured.
        # Host-side writes have no instruction cycle. A store from another
        # core takes effect at the addressed core's count as it stands: that
        # core may not be running to reach the end of the store's first cycle.
        store = (self._own_access("_store_active")
                 and self._core.name in ("PRU0", "PRU1"))
        at = self._core.counters.cycles + int(store and self._effect_after_first_cycle)
        count = at - self._offset() if self._counting() else self._tail(1)
        super().write(addr, data)
        cycle_addr = self.base_addr + self._CYCLE
        start, end = max(addr, cycle_addr), min(addr + len(data), cycle_addr + 4)
        if start < end:
            if self._clear_on_write:
                count = 0
            else:
                word = bytearray(min(max(count, 0), 0xFFFFFFFF).to_bytes(4, "little"))
                word[start - cycle_addr:end - cycle_addr] = data[start - addr:end - addr]
                count = int.from_bytes(word, "little")
        if addr == self.base_addr + self._CONTROL and data:      # not an empty store
            self._set_tail(2, 0 if data[0] & self._COUNTER_ENABLE else 1)
        # Rebase whether CYCLE or CONTROL changed: a count held while gated off
        # resumes from where it stopped once COUNTER_ENABLE is set again.
        if self._counting():
            self._set_tail(0, at - count)
        else:
            self._set_tail(1, max(count, 0))


class IepSaMxRegisterRegion(MemoryRegion):
    """ICSSG_SA_MX_REG at ICSS CFG + 0x40 (SPRUIM2J Table 14-10186).

    Bit 16 PWM_EFC_EN makes the IEP clear CMP_STATUS on the next IEP clock. The
    word is owned by the IEP model so that it follows IEP hardware reset and
    step-back snapshots. ICSSG only: the register does not exist on the ICSSM
    targets, so it is not mapped there.
    """

    BASE_ADDR = 0x00026040

    def __init__(self, iep: IepTimer):
        super().__init__("ICSS_SA_MX", self.BASE_ADDR, 4, 2, 1, 0)
        self._iep = iep

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        local = addr - self.base_addr
        return self._iep.sa_mx.to_bytes(4, "little")[local : local + length]

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        local = addr - self.base_addr
        value = bytearray(self._iep.sa_mx.to_bytes(4, "little"))
        value[local : local + len(data)] = data
        self._iep.write_sa_mx(int.from_bytes(value, "little"))


class PwmRegisterRegion(MemoryRegion):
    """ICSSG PWM configuration and state words at CFG + 0x130."""
    BASE_ADDR = 0x00026130
    def __init__(self, pwm: IcssgPwm):
        super().__init__("ICSS_PWM", self.BASE_ADDR, 0x40, 2, 1, 0)
        self._pwm = pwm
    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        return self._pwm.read(addr - self.base_addr + 0x130, length)
    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        self._pwm.write(addr - self.base_addr + 0x130, data)


class ConstantTableRegisterRegion(MemoryRegion):
    """CTBIR0, CTBIR1, CTPPR0, CTPPR1 of one core's CTRL block (+0x20..+0x2F).

    A write from firmware (SBBO/SBCO) or the host updates that core's
    constant table at once; a read returns the stored value.
    """

    def __init__(self, name: str, ctrl_base: int, table: ConstantTable,
                 read_latency: int, write_latency: int = 1,
                 per_word_latency: int = 1, write_per_word_latency: int = 1,
                 owner: str | None = None, self_read_latency: int | None = None,
                 self_write_latency: int | None = None):
        super().__init__(name, ctrl_base + CTRL_REG_OFFSET, 4 * CTRL_REG_COUNT,
                         read_latency, write_latency, 0,
                         per_word_latency=per_word_latency,
                         write_per_word_latency=write_per_word_latency)
        self._table = table
        self._owner = owner
        self._self_read_latency = self_read_latency
        self._self_write_latency = self_write_latency

    def deterministic_read_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        stalls = super().deterministic_read_stalls(addr, length, requester=requester)
        # Same self-read cost as the owner's CTRL window (RTU_PRU).
        if (self._self_read_latency is not None and requester is not None
                and requester.upper() == (self._owner or "").upper()):
            return stalls - (self.read_latency - self._self_read_latency)
        return stalls

    def calc_write_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        stalls = super().calc_write_stalls(addr, length, requester=requester)
        # Same self-store cost as the owner's CTRL window. The board runs stored
        # to CTRL and WAKEUP_EN only; CTBIR/CTPPR are assumed to cost the same.
        if (self._self_write_latency is not None and requester is not None
                and requester.upper() == (self._owner or "").upper()):
            return stalls - self.write_latency + self._self_write_latency
        return stalls

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        image = b"".join(v.to_bytes(4, "little") for v in self._table.ctrl)
        local = addr - self.base_addr
        return image[local : local + length]

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        image = bytearray(b"".join(v.to_bytes(4, "little") for v in self._table.ctrl))
        local = addr - self.base_addr
        image[local : local + len(data)] = data
        for reg in range(CTRL_REG_COUNT):
            self._table.write_ctrl(
                reg, int.from_bytes(image[4 * reg : 4 * reg + 4], "little"))


class Simulator:
    """Orchestrates ICSSG cores sharing memory, XFR, and one IEP timer."""

    def __init__(self, config_path: str = "memory.cfg"):
        self.xfr = XFRBus()
        self._explicit_read_latency: set[str] = set()
        self._explicit_write_latency: set[str] = set()
        self._explicit_per_word_latency: set[str] = set()
        self._explicit_write_per_word_latency: set[str] = set()
        self._ctrl_regions: dict[str, PruControlRegion] = {}
        self.memory = self._load_memory(config_path)
        self.constant_table = self._load_constants(config_path)
        # XFR2VBUS reaches SoC CBASS0/MSMC memory, a single external bus
        # shared by every core's accelerator instances (TRM 6.4.6.3.1) —
        # mirrors how self.memory above is already shared across cores. No
        # region is registered by default; see PRUCore.vbus_memory.
        self.vbus_memory = MemoryBus()
        dev = self._get_device_config(config_path)
        pru_clock = dev.get("pru_clock_mhz", "200")
        if "pru1_clock_mhz" in dev:
            raise ValueError(
                "[device] pru1_clock_mhz has been removed: all PRU cores use one "
                "frequency, set it with pru_clock_mhz")
        iep_clock = dev.get("iep_clock_mhz", IEP_DEFAULT_CLOCK_MHZ)
        target = self._device_target(dev)
        self.target: str = target
        self.capabilities = get_device_capabilities(target)
        core_names = (["pru0", "rtu0", "pru1", "rtu1"] if self.capabilities.rtu
                      else ["pru0", "pru1"])
        self.cores: dict[str, PRUCore] = {
            name: PRUCore(name.upper(), self.memory, self.xfr, IOPort(),
                          copy.deepcopy(self.constant_table),
                          dram_swap=name.endswith("1"),
                          vbus_memory=self.vbus_memory, target=target)
            for name in core_names
        }

        # The ICSSG-only blocks are absent on ICSS-M; silicon reads them as 0
        # (see mem/icssm_absent.py).  ``strict`` makes an access raise instead.
        icssg_only = dev.get("icssg_only_blocks", READ_ZERO).split("#", 1)[0].strip().lower()
        if icssg_only not in _ICSSG_ONLY_MODES:
            raise ValueError(
                f"Unknown icssg_only_blocks {icssg_only!r}; "
                f"expected one of {', '.join(_ICSSG_ONLY_MODES)}")
        am335x = target.lower() == "am335x"
        if not self.capabilities.rtu and not am335x:
            for region in icssg_only_regions(target, icssg_only):
                self.memory.add_region(region)

        # SPRUIM2J Table 6-65: these fixed entries depend on the executing
        # core. A shared sidecar cannot provide all four sets of addresses.
        if am335x:
            # AM335x_PRU.cmd: C10, C11 and C22 are fixed L4 addresses, the
            # same for both cores (constants_am335x.cfg).
            core_constants = {}
        elif target.lower() in ("am243x", "am64x"):
            core_constants = {
                "pru0": {10: 0x2A000, 11: 0x22000, 22: 0x8000},
                "rtu0": {10: 0x2A100, 11: 0x23000, 22: 0x8000},
                "pru1": {10: 0x2A200, 11: 0x24000, 22: 0x9000},
                "rtu1": {10: 0x2A300, 11: 0x23800, 22: 0x9000},
            }
        else:
            # C10 is RESERVED in SPRUJB6 Table 7-40, but silicon holds a
            # pointer (ICTE direct read on an LP-AM261, both PRUs). The
            # window behind it, and behind C12-C14, reads zero: see
            # mem/icssm_absent.py.
            core_constants = {
                "pru0": {10: 0x2A000, 11: 0x22000, 22: 0x8000},
                "pru1": {10: 0x2A200, 11: 0x24000, 22: 0x9000},
            }
        for name, entries in core_constants.items():
            self.cores[name].constant_table.load_from_dict(entries)

        # CTRL banks, one per core (SPRUIM2J Table 6-63). The root config's
        # legacy ICSS_CFG region at 0x22000 is actually PRU0 CTRL; a declared
        # window's storage is wrapped rather than shadowed by a second region.
        if self.capabilities.rtu:
            ctrl_windows = (("pru0", 0x22000), ("rtu0", 0x23000), ("rtu1", 0x23800),
                            ("pru1", 0x24000), ("tx_pru0", 0x25000), ("tx_pru1", 0x25800))
        else:
            ctrl_windows = (("pru0", 0x22000), ("pru1", 0x24000))
            # ICSS-M has no RTU_PRU or TX_PRU CTRL. A config written for the
            # ICSSG may declare them; the absent-block model must still win.
            for region in [r for r in self.memory.regions
                           if r.base_addr in _ICSSG_ONLY_CTRL_BASES
                           and not isinstance(r, IcssgOnlyBlockRegion)]:
                self.memory.regions.remove(region)
        # The CTRL cycle keys are checked once here, even if every window
        # declares its own value and none of them is used.
        for key in ("pru_ctrl_read_latency", "pru_ctrl_write_latency",
                    "pru_ctrl_per_word_latency", "rtu_ctrl_read_latency",
                    "rtu_ctrl_write_latency"):
            if key in dev:
                _cycles(dev, key, "device")
        for name, base in ctrl_windows:
            backing = next((r for r in self.memory.regions if r.base_addr == base), None)
            declared = backing is not None
            if backing is None:
                backing = MemoryRegion(f"{name.upper()}_CTRL", base, 0x30, 2, 1)
            else:
                self.memory.regions.remove(backing)
            # Only the PRU0/PRU1 CYCLE read was measured (#70). Treat each CTRL
            # window uniformly. Precedence: a window the config itself
            # declares keeps its own read_latency; otherwise the device key
            # pru_ctrl_read_latency; otherwise the legacy 2 stalls.
            # A declared window that omits read_latency gets the loader's 0
            # default, which is not an override; an explicit 0 still is.
            explicit = declared and backing.name in self._explicit_read_latency
            latency = backing.read_latency if explicit else int(
                dev.get("pru_ctrl_read_latency", 2 if declared else backing.read_latency))
            # A store into the window: AM62x PRU0 measured 3 cycles (1 + 2),
            # one, two or three in a row alike; DMEM stores cost 2 there.
            # Same precedence as the read latency: a declared window's own
            # write_latency (an explicit 0 included) wins over the device key.
            explicit_write = declared and backing.name in self._explicit_write_latency
            if "pru_ctrl_write_latency" in dev and not explicit_write:
                backing.write_latency = _cycles(dev, "pru_ctrl_write_latency", "device")
            # Each word after the first of a CTRL burst: AM62x and AM335x
            # measured 2 cycles, for loads and stores alike (4 to 32 B loads,
            # 4 to 16 B stores). A declared window sets each side on its own:
            # per_word_latency for loads, write_per_word_latency for stores.
            # The key fills whichever side the window leaves unset, so
            # declaring per_word_latency alone does not change store costs.
            explicit_per_word = declared and backing.name in self._explicit_per_word_latency
            explicit_write_per_word = (declared and backing.name
                                       in self._explicit_write_per_word_latency)
            if "pru_ctrl_per_word_latency" in dev:
                per_word = _cycles(dev, "pru_ctrl_per_word_latency", "device")
                if not explicit_per_word:
                    backing.per_word_latency = per_word
                if not explicit_write_per_word:
                    backing.write_per_word_latency = per_word
            # The read and store keys are independent: a window's own
            # read_latency overrides only the read key, its own write_latency
            # only the store key.
            rtu = name in ("rtu0", "rtu1")
            rtu_read = (_cycles(dev, "rtu_ctrl_read_latency", "device")
                        if "rtu_ctrl_read_latency" in dev else None)
            rtu_write = (_cycles(dev, "rtu_ctrl_write_latency", "device")
                         if "rtu_ctrl_write_latency" in dev else None)
            if name in self.cores:
                # COUNTER_ENABLE gating applies on every target (measured on
                # AM62x only); clear-on-write and the deferral are per target.
                self._ctrl_regions[name] = PruControlRegion(
                    self.cores[name], backing, latency,
                    clear_on_write=target.lower() in ("am243x", "am64x", "am62x", "am335x"),
                    self_read_latency=rtu_read if rtu and not explicit else None,
                    self_write_latency=rtu_write if rtu and not explicit_write else None,
                    effect_after_first_cycle=target.lower() in (
                        "am243x", "am64x", "am62x", "am335x"),
                    cores=self.cores.values())
                self.memory.add_region(self._ctrl_regions[name])
            else:
                # TX_PRU cores are not simulated: plain storage, CYCLE does not count.
                backing.read_latency = latency
                self.memory.add_region(backing)
        # CTBIR0/1 and CTPPR0/1 sit at +0x20 of each core's CTRL block and
        # drive C24-C31 of that core. TX_PRU cores are not simulated.
        if target.lower() in ("am243x", "am64x"):
            ctrl_bases = {"pru0": 0x22000, "rtu0": 0x23000,
                          "pru1": 0x24000, "rtu1": 0x23800}
        else:
            ctrl_bases = {"pru0": 0x22000, "pru1": 0x24000}
        self._ctrl_bases = ctrl_bases
        # The overlay costs what the rest of its CTRL window costs: on AM62x
        # and AM335x silicon a CTBIR/CTPPR access costs what a WAKEUP_EN
        # store or a CYCLE read costs, burst length included.
        for name, base in ctrl_bases.items():
            ctrl = self._ctrl_regions[name]
            self.memory.add_region(ConstantTableRegisterRegion(
                f"{name.upper()}_CTRL_CT", base, self.cores[name].constant_table,
                ctrl.read_latency, ctrl.write_latency,
                ctrl.per_word_latency, ctrl.write_per_word_latency,
                owner=name.upper(), self_read_latency=ctrl._self_read_latency,
                self_write_latency=ctrl._self_write_latency))

        # One resolver owns generic external devices and cross-core GPIO nets.
        # It is inert until a device or wire is attached.
        self.device_bus = DeviceBus()
        for name, core in self.cores.items():
            core.io_port.bind_device_bus(self.device_bus, name)

        # Every core runs at the one configured rate.
        pru_clock_mhz = float(pru_clock)
        self._pru_clock_mhz = pru_clock_mhz
        for core in self.cores.values():
            core.clock_mhz = pru_clock_mhz
            core.io_port.sd_filter = SigmaDeltaFilter(pru_clock_mhz=pru_clock_mhz)

        # Wire SD registers into memory bus (pru0 owns the register region)
        pru0_sd = self.cores["pru0"].io_port.sd_filter
        pru0_sd.registers = SDRegisters()
        self.memory.add_region(SDRegisterRegion(pru0_sd.registers))

        # RTU0 shares the same register space (same physical hardware)
        rtu0_sd = (self.cores["rtu0"].io_port.sd_filter
                   if self.capabilities.rtu else None)
        if rtu0_sd is not None:
            rtu0_sd.registers = pru0_sd.registers

        # Wire callback to update both cores' channel state on register writes
        def _combined_config_change(ch, field, value):
            pru0_sd._on_config_change(ch, field, value)
            if rtu0_sd is not None:
                rtu0_sd._on_config_change(ch, field, value)
        pru0_sd.registers.on_config_change = _combined_config_change

        # ---- Peripheral Interface (3-channel SCU): PRU0 + PRU1 --------------
        # TRM: GPCFG1_REG (0x2600C) and block 0x26100 belong to PRU1, not RTU0.
        uart_clock_mhz = float(dev.get("uart_clock_mhz", "192"))
        core_order = ["pru0", "pru1"]
        perif_bases = {"pru0": 0x260E0, "pru1": 0x26100}
        self._perif = {}
        for name in core_order:
            core = self.cores[name]
            perif = PeripheralInterface(pru_clock_mhz=pru_clock_mhz,
                                        uart_clock_mhz=uart_clock_mhz)
            perif.registers = PerifRegisters(perif_bases[name])
            perif.build_channels()
            core.io_port.perif = perif
            self.memory.add_region(PerifRegisterRegion(perif.registers, perif_bases[name]))
            self._perif[name] = perif

        # GPCFG mux-select register: PRU_GP_MUX_SEL == 1 enables Peripheral mode
        self._gpcfg = GpcfgRegisters()

        def _on_mux_change(pru_index: int, mux_sel: int) -> None:
            name = core_order[pru_index] if pru_index < len(core_order) else None
            if name is not None:
                self._perif[name].enabled = (mux_sel == MUX_PERIF)
        self._gpcfg.on_mux_change = _on_mux_change
        self.memory.add_region(GpcfgRegion(self._gpcfg))

        # IEP0 timer. Shared by all cores on the ICSSG, like the real peripheral.
        core_clock_rates = {name: pru_clock for name in self.cores}
        self.iep = IepTimer(
            clock_mhz=iep_clock,
            ocp_clock_mhz=pru_clock,
            core_clocks_mhz=core_clock_rates,
            global_cfg_reset=(GLOBAL_CFG_RESET_AM261X if target.lower() == "am261x"
                              else GLOBAL_CFG_RESET),
        )
        self.memory.add_region(IepRegisterRegion(self.iep))
        self.memory.add_region(IepClockRegisterRegion(self.iep))
        if self.capabilities.icssg_pwm:
            self.memory.add_region(IepSaMxRegisterRegion(self.iep))
            self.pwm = IcssgPwm(self.iep)
            self.memory.add_region(PwmRegisterRegion(self.pwm))
        if am335x:
            # AM335x CFG stops at PIN_MX (0x40), so the sigma-delta and
            # Peripheral Interface register blocks above it do not exist, and
            # its IEP has a different register layout from the ICSSG/ICSS-M
            # IEP modelled here. Leave them unmapped so an access faults
            # instead of answering for other hardware. GPCFG and IEPCLK stay.
            self.memory.regions = [
                r for r in self.memory.regions
                if not isinstance(r, (SDRegisterRegion, PerifRegisterRegion,
                                      IepRegisterRegion))]
            # SPP's XFR_SHIFT_EN drives the scratchpad shift the XFR bus models.
            self.memory.add_region(SppRegisterRegion(self.xfr))
            # The models behind those blocks go too: no GPCFG mux value or R30
            # bit selects them, so R31 reads GPI and the dashboard shows GPIO.
            for core in self.cores.values():
                core.io_port.sd_filter = None
                core.io_port.perif = None
            self._gpcfg.on_mux_change = None
        self.has_sd_perif = not am335x
        # AM335x keeps the IEP model for IEPCLK and timekeeping, but its
        # registers are unmapped, so the timer state is not reported.
        self.has_iep_registers = not am335x
        self._paced_pending: dict[tuple[str, frozenset[str]], dict[str, int | Fraction]] = {}
        for name, core in self.cores.items():
            core.iep = self.iep

            def observe_cycles(elapsed_cycles: int, *, _name=name, _core=core) -> None:
                self.iep.observe_core_cycles(_name, _core.counters.cycles)

            core.cycle_observer = observe_cycles

            def reset_timeline(*, _name=name) -> None:
                self._paced_pending.clear()
                self.iep.rebase_core(_name)
                if _name in self._ctrl_regions:
                    self._ctrl_regions[_name].clear_cycle_offset()

            core.reset_observer = reset_timeline
            if name in self._perif:
                self._perif[name].cycle_time_ns = (
                    lambda cycles, _name=name: self.iep.core_time_ns(_name, cycles))

        # Loopback: PRU0 TX channel-N -> PRU1 RX channel-N.
        self._loopback = Loopback(self._perif["pru0"], self._perif["pru1"])

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_memory(self, config_path: str) -> MemoryBus:
        """Create and return a MemoryBus populated from *config_path*.

        Falls back to a default set of regions when the file does not exist.
        """
        bus = MemoryBus()

        if not os.path.exists(config_path):
            bus.add_region(MemoryRegion("DRAM0",       0x00000000, 0x2000,  2,  1,  0,
                                         misaligned_write_penalty=1))
            bus.add_region(MemoryRegion("DRAM1",       0x00002000, 0x2000,  2,  1,  0,
                                         misaligned_write_penalty=1))
            bus.add_region(MemoryRegion("ICSS_SHARED", 0x00010000, 0x10000, 2,  1,  0,
                                         misaligned_write_penalty=1))
            bus.add_region(MemoryRegion("MS_RAM",      0x80000000, 0x10000, 40, 1, 10))
            return bus

        cfg = configparser.ConfigParser()
        cfg.read(config_path)
        for section in cfg.sections():
            if section == "device":
                continue
            if "base" in cfg[section]:
                if "read_latency" in cfg[section]:
                    self._explicit_read_latency.add(section)
                if "write_latency" in cfg[section]:
                    self._explicit_write_latency.add(section)
                if "per_word_latency" in cfg[section]:
                    self._explicit_per_word_latency.add(section)
                if "write_per_word_latency" in cfg[section]:
                    self._explicit_write_per_word_latency.add(section)
                bus.add_region(MemoryRegion(
                    name=section,
                    base_addr=int(cfg[section]["base"], 16),
                    size=int(cfg[section]["size"], 16),
                    read_latency=_cycles(cfg[section], "read_latency", section, "0"),
                    write_latency=_cycles(cfg[section], "write_latency", section, "0"),
                    jitter=int(cfg[section].get("jitter", "0")),
                    misaligned_write_penalty=int(
                        cfg[section].get("misaligned_write_penalty", "0")),
                    per_word_latency=_cycles(cfg[section], "per_word_latency", section, "1"),
                    write_per_word_latency=_cycles(
                        cfg[section], "write_per_word_latency", section, "1"),
                    line_bytes=int(cfg[section].get("line_bytes", "0"), 0),
                    line_cross_fit=int(cfg[section].get("line_cross_fit", "0")),
                    line_readers=self._parse_line_readers(
                        section, cfg[section].get("line_readers", "")),
                ))
        return bus

    @staticmethod
    def _parse_line_readers(section: str, text: str) -> tuple[str, ...]:
        names = tuple(text.lower().split())
        known = {"pru0", "rtu0", "pru1", "rtu1"}
        unknown = [n for n in names if n not in known]
        if unknown:
            raise ValueError(
                f"[{section}] line_readers has unknown core name(s) {', '.join(unknown)}; "
                f"expected any of {', '.join(sorted(known))}")
        return names

    def _load_constants(self, config_path: str) -> ConstantTable:
        """Load the C0-C31 table for the config's [device] target.

        Uses constants_<target>.cfg (e.g. constants_am261x.cfg) and falls back
        to constants_am243x.cfg when there is none, except on AM335x, whose
        table differs too much for AM243x's to stand in.  AM243x,
        AM261x, AM263x and AM62x each have a named file (AM263x's and AM62x's carry
        the AM261x values; AM62x's CTRL timing is measured on silicon, its
        constants and MS_RAM timing are still AM261x's).  A
        root-level config (memory.cfg) finds the file in its config/
        subdirectory; a preset inside config/ finds it alongside.
        """
        cfg_dir = os.path.dirname(os.path.abspath(config_path))
        target = self._device_target(self._get_device_config(config_path)).lower()
        table = (ConstantTable(AM335X_POINTER_BASES, AM335X_BLOCK_INDEX_MASK)
                 if target == "am335x" else ConstantTable(POINTER_BASES))
        names = [f"constants_{target}.cfg"] if re.fullmatch(r"[a-z0-9_]+", target) else []
        # AM335x never takes AM243x's table in place of its own: with neither
        # beside the config, it gets the empty table, as a config with no
        # constants file always has. Other targets keep the AM243x fallback.
        if target != "am335x":
            names.append("constants_am243x.cfg")
        candidates = [os.path.join(d, n) for n in names
                      for d in (os.path.join(cfg_dir, "config"), cfg_dir)]
        constants_path = next((p for p in candidates if os.path.exists(p)), None)
        if constants_path is None:
            return table
        cfg = configparser.ConfigParser()
        cfg.read(constants_path)
        if "constants" in cfg:
            for key, val in cfg["constants"].items():
                m = re.match(r'^c(\d+)$', key)
                if m:
                    n = int(m.group(1))
                    if n >= PROGRAMMABLE_FIRST:
                        # C24-C31 follow CTBIR0/1 and CTPPR0/1, not the config.
                        logger.warning("%s: c%d ignored; C24-C31 follow the "
                                       "CTBIR/CTPPR registers",
                                       constants_path, n)
                        continue
                    table.set(n, int(val, 0))
        return table

    @staticmethod
    def _device_target(dev: dict) -> str:
        """The [device] target, without an inline comment; AM243x if unset.

        Core selection, the constants file and the C29-C31 bases all read the
        target through here, so a commented line selects them consistently.
        """
        return dev.get("target", "AM243x").split("#", 1)[0].strip()

    def _get_device_config(self, config_path: str) -> dict:
        """Read [device] section from config file."""
        if not os.path.exists(config_path):
            return {}
        cfg = configparser.ConfigParser()
        cfg.read(config_path)
        if "device" in cfg:
            return dict(cfg["device"])
        return {}

    def _get_core(self, core: str) -> PRUCore:
        """Return the PRUCore for *core* name, raising KeyError for unknown names."""
        try:
            return self.cores[core]
        except KeyError:
            raise KeyError(f"Unknown core '{core}'. Available: {list(self.cores)}")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def load(self, core: str, source: str, include_paths: list[str] | None = None) -> list[str]:
        """Parse and load assembly *source* into *core*.

        Returns a list of error strings (empty on success).
        """
        return self._get_core(core).load_asm(source, include_paths)

    def load_elf(self, core: str, elf_data: bytes) -> list[str]:
        """Parse ELF .out file and load into *core*.

        Returns a list of error strings (empty on success).
        """
        from core.elf_loader import load_elf, ElfParseError
        errors: list[str] = []
        try:
            image = load_elf(elf_data)
            errors = self._get_core(core).load_binary(
                image.text_words, image.data_bytes, image.data_addr, image.symbols)
        except ElfParseError as exc:
            errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"ELF load failed: {exc}")
        return errors

    def step(self, core: str, count: int = 1) -> dict:
        """Execute *count* instructions on *core*.

        Returns a dict with keys: pc, cycles, stall_cycles, halted, fault.
        """
        pru = self._get_core(core)
        for _ in range(count):
            pru.step()
        return {
            "pc": pru.pc,
            "cycles": pru.counters.cycles,
            "stall_cycles": pru.counters.stall_cycles,
            "halted": pru.halted,
            "fault": dict(pru.fault) if pru.fault is not None else None,
        }

    def step_paced(self, lead: str, follow: str, count: int = 1,
                   guard_ns: float = 20.0, stop=None) -> dict:
        """Step *lead* and pace *follow* by elapsed core time."""
        return self.step_paced_many(lead, [follow], count=count, guard_ns=guard_ns,
                                    stop=stop)

    def step_paced_many(self, lead: str, followers: list[str], count: int = 1,
                        guard_ns: float = 20.0, stop=None) -> dict:
        """Step a lead core and catch each follower up by exact elapsed time.

        When both cores have enabled PERIF blocks, *guard_ns* keeps the follower
        behind the lead's line history. If either PERIF is absent or disabled,
        the follower catches up to the lead's exact core time without a guard.
        PERIF clocks continue to advance while mux-disabled; the mux controls
        signal routing, and the guard applies only while both routes are active.
        Each follower catch-up is limited to 1000 instructions per lead step.
        The result records the selected targets, actual lead_steps and incomplete work;
        subsequent calls finish those targets before executing another lead step.
        *stop*, if given, is called as ``stop(follower)`` before each follower
        instruction; a truthy result ends the catch-up with reason "stopped" and
        keeps the targets pending, like any other incomplete catch-up.
        """
        if isinstance(guard_ns, bool) or not isinstance(guard_ns, (int, float)):
            raise ValueError("guard_ns must be a number")
        if isinstance(guard_ns, float) and not math.isfinite(guard_ns):
            raise ValueError("guard_ns must be finite")
        if guard_ns < 0:
            raise ValueError("guard_ns must be non-negative")
        lead_pru = self._get_core(lead)
        lead_perif = self._perif.get(lead)
        follower_states = [
            (follower, self._get_core(follower), self._perif.get(follower))
            for follower in followers
        ]
        guard_units = self.iep.nanoseconds_to_units(guard_ns)
        lead_steps = 0

        def catch_up(targets: dict[str, int | Fraction]) -> dict | None:
            for follower, follow_pru, _ in follower_states:
                if follower not in targets:
                    continue
                target = targets[follower]
                steps = 0
                while (
                    self.iep.core_time_units(follower, follow_pru.counters.cycles) < target
                    and not follow_pru.halted
                    and follow_pru.pc < len(follow_pru.instructions)
                ):
                    if stop is not None and stop(follower):
                        return {"complete": False, "reason": "stopped",
                                "follower": follower, "targets": dict(targets),
                                "lead_steps": lead_steps}
                    if steps >= _MAX_CATCHUP_STEPS:
                        return {"complete": False, "reason": "pacing_incomplete",
                                "follower": follower, "targets": dict(targets),
                                "lead_steps": lead_steps}
                    previous_cycles = follow_pru.counters.cycles
                    follow_pru.step()
                    steps += 1
                    if (follow_pru.counters.cycles == previous_cycles
                            and not follow_pru.halted
                            and follow_pru.pc < len(follow_pru.instructions)):
                        return {"complete": False, "reason": "pacing_catchup_failed",
                                "follower": follower, "targets": dict(targets),
                                "lead_steps": lead_steps}
            return None

        # Resume the frozen targets before allowing the lead to add more time.
        # Store every follower's target up front so later followers cannot starve.
        # A different execution selection must not run or erase these followers.
        pacing_key = (lead, frozenset(followers))
        targets = self._paced_pending.get(pacing_key, {})
        if targets:
            incomplete = catch_up(targets)
            if incomplete is not None:
                return incomplete
            del self._paced_pending[pacing_key]
        for _ in range(count):
            if not lead_pru.halted and lead_pru.pc < len(lead_pru.instructions):
                lead_pru.step()
                lead_steps += 1
            lead_time = self.iep.core_time_units(lead, lead_pru.counters.cycles)
            targets = {}
            for follower, _, follow_perif in follower_states:
                use_guard = (
                    lead_perif is not None and follow_perif is not None
                    and lead_perif.enabled and follow_perif.enabled
                )
                targets[follower] = lead_time - (guard_units if use_guard else 0)
            incomplete = catch_up(targets)
            if incomplete is not None:
                self._paced_pending[pacing_key] = targets
                return incomplete
        return {"complete": True, "targets": dict(targets), "lead_steps": lead_steps}

    def registers(self, core: str) -> list[int]:
        """Return the 32 general-purpose register values for *core*."""
        pru = self._get_core(core)
        return [pru.registers.read_full(i) for i in range(32)]

    def memory_read(self, addr: int, length: int) -> bytes:
        """Read *length* bytes from the shared memory bus at *addr*."""
        data, _stalls = self.memory.read(addr, length)
        return data

    def io(self, core: str) -> dict:
        """Return I/O pin state for *core*.

        Returns a dict with keys:
          gpo_pins — list of 20 ints (0 or 1) representing GPO (R30) pins
          gpi_pins — list of 20 ints (0 or 1) representing GPI (R31) pins
        """
        pru = self._get_core(core)
        return {
            "gpo_pins": pru.io_port.get_gpo_pins(),
            "gpi_pins": pru.io_port.get_gpi_pins(),
            "gpo_drive_mask": pru.io_port.gpo_drive_mask,
            # Dedicated PWM pads are distinct from GPIO/R31.  None is the
            # TRM's Z state, intentionally not coerced into an input level.
            "pwm_pins": list(self.pwm.levels) if hasattr(self, "pwm") else [],
        }

    def set_input(self, core: str, pin: int, value: bool) -> None:
        """Set a single GPI pin on *core*'s I/O port."""
        self._get_core(core).io_port.set_gpi_pin(pin, value)

    def set_pwm_trip_input(self, setno: int, source: int, value: bool) -> None:
        """Drive a PWM trip source pin (TRIP_VEC encoding 0..8; 5 = PWMn_TZ_IN).

        ICSSG targets only.  This is the external-pad stimulus; it is not a GPI
        pin and never appears in R31.
        """
        if not hasattr(self, "pwm"):
            raise ValueError("this device has no ICSSG PWM module")
        self.pwm.set_trip_input(setno, source, value)

    def set_gpio_drive_mask(self, core: str, mask: int) -> None:
        """Set the GPIO output-enable bits for one core without changing R30."""
        self._get_core(core).io_port.set_gpo_drive_mask(mask)

    def add_gpio_wire(self, core_a: str, pin_a: int,
                      core_b: str, pin_b: int) -> bool:
        """Connect two GPIO pins through the shared DeviceBus resolver."""
        return self.device_bus.add_gpio_wire(core_a, pin_a, core_b, pin_b)

    def remove_gpio_wire(self, core_a: str, pin_a: int,
                         core_b: str, pin_b: int) -> bool:
        """Remove a direct GPIO connection."""
        return self.device_bus.remove_gpio_wire(core_a, pin_a, core_b, pin_b)

    def list_gpio_wires(self) -> list[dict]:
        """Return configured cross-core GPIO connections."""
        return self.device_bus.list_gpio_wires()

    def attach_device(self, core: str, device: DeviceModel) -> DeviceModel:
        """Attach a generic pin device at one core's GPIO endpoint."""
        return self._get_core(core).io_port.attach_device(device)

    def lease_gpio_outputs(self, core: str, mask: int, owner: object,
                           drive_mask: int = 0) -> None:
        """Lease GPIO directions and restore their initial state on release."""
        self.device_bus.lease_core_outputs(core, mask, owner, drive_mask=drive_mask)

    def detach_device(self, device: DeviceModel) -> None:
        """Detach a generic device and release all pins it previously drove."""
        self.device_bus.detach(device)

    def device_state(self) -> dict:
        """Return generic device, net, drive-mask, and contention state."""
        return self.device_bus.get_state()

    def set_loopback(self, core: str, group: int, enabled: bool) -> None:
        """Enable/disable GPO→GPI loopback for a 4-bit *group* (0–4) on *core*."""
        self._get_core(core).io_port.set_loopback_group(group, enabled)

    def sd_state(self, core: str) -> dict | None:
        """Return SD filter state for *core*, or None if no SD filter attached."""
        pru = self._get_core(core)
        if pru.io_port.sd_filter is None:
            return None
        sd = pru.io_port.sd_filter
        state = sd.get_state()
        # Add register config per channel if registers are wired
        if sd.registers is not None:
            for i, ch_state in enumerate(state["channels"]):
                ch_state["config"] = sd.registers.get_channel_config(i)
        return state

    def perif_state(self, core: str) -> dict | None:
        """Return Peripheral Interface state for *core*, or None if not attached."""
        perif = self._get_core(core).io_port.perif
        return perif.get_state() if perif is not None else None

    def i2c_attach(self, core: str, enabled: bool, address: int = 0x23) -> None:
        """Attach or detach a TCA9538 device model on *core*'s SCL/SDA
        (R30/R31 bits 0/1)."""
        pru = self._get_core(core)
        pru.io_port.attach_i2c_device(TCA9538Device(address) if enabled else None)

    def i2c_state(self, core: str) -> dict | None:
        """Return TCA9538 device state for *core*, or None if not attached."""
        dev = self._get_core(core).io_port.i2c_device
        return dev.get_state() if dev is not None else None

    def gpcfg_write(self, core: str, mux_sel: int) -> None:
        """Set the GPCFG PRU_GP_MUX_SEL for *core* (0=GP, 1=Perif, 3=SD)."""
        idx = _GPCFG_INDEX.get(core)
        if idx is None:
            return          # rtu0: no GPCFG mux — ignore (keeps WS server robust)
        self._gpcfg.set_mux_sel(idx, mux_sel)

    def gpcfg_state(self, core: str) -> dict:
        """Return the current GPCFG PRU_GP_MUX_SEL for *core*."""
        idx = _GPCFG_INDEX.get(core)
        return {"mux_sel": self._gpcfg.get_mux_sel(idx) if idx is not None else 0}

    def write_perif_register(self, core: str, addr: int, value: int) -> None:
        """Write a 32-bit Peripheral Interface config register on *core*."""
        perif = self._get_core(core).io_port.perif
        if perif is not None and perif.registers is not None:
            perif.registers.write(addr, (value & 0xFFFFFFFF).to_bytes(4, "little"))

    def perif_loopback(self, channel: int, enabled: bool, latency_ns: float = 0.0,
                       jitter_ns: float = 0.0, drift_ppm: float = 0.0) -> None:
        """Configure the PRU0-TX -> core-1-RX loopback for *channel*."""
        self._loopback.configure(channel, enabled, latency_ns, jitter_ns, drift_ppm)

    def loopback_state(self) -> dict:
        """Return the loopback configuration for the UI."""
        return self._loopback.get_state()

    def set_sd_modulator(self, core: str, channel: int, **params) -> None:
        """Update pattern generator parameters for *channel* on *core*."""
        sd = self._get_core(core).io_port.sd_filter
        if sd is None:
            return
        if channel < 0 or channel >= len(sd.modulators):
            raise ValueError(f"Channel {channel} out of range")
        mod = sd.modulators[channel]
        for key, val in params.items():
            if hasattr(mod, key):
                setattr(mod, key, val)

    def set_iep_clock_mhz(self, mhz: float) -> None:
        """Set the IEP0 clock (ICSSG_IEP_CLK) independently of the PRU clocks.

        Takes effect from the current simulated time; the counter keeps its
        value. The config equivalent is ``iep_clock_mhz`` under [device].
        """
        self.iep.set_clock_mhz(mhz)

    def reset(self, core: str) -> None:
        """Reset *core* to its initial state (registers, counters, PC, halted flag)."""
        self._get_core(core).reset()

    def set_strict_unsupported_xfr(self, enabled: bool) -> None:
        """Choose what happens when firmware drives an unmodelled XFR device ID.

        The default (``False``) keeps a simulator fallback -- XIN reads zeros,
        XOUT is ignored -- and records the event.  That result is unverified on
        hardware except for AM261x BSWAP_4_8 XIN.  ``True`` makes such a
        transfer raise :class:`~core.pru_core.UnsupportedXFRError` instead, for
        callers that would rather a run fail than continue on zero data.
        """
        for core in self.cores.values():
            core.strict_unsupported_xfr = enabled

    def unsupported_xfr_report(self) -> list[dict]:
        """Return one record per unmodelled XFR device ID seen since reset.

        Each record carries the device ID, the core and PC that first used it,
        the opcodes involved and how many transfers were made, so a caller can
        tell a run that exercised a real model from one that read zeros.
        """
        return [record
                for core in self.cores.values()
                for record in core.unsupported_xfr.values()]

    def ctrl_write(self, core: str, reg: int, value: int) -> None:
        """Host write of CTBIR0/1 or CTPPR0/1 (*reg* 0-3) of *core*.

        Goes through the memory bus to the core's CTRL block, the same path a
        PRU store takes, so C24-C31 of that core update at once.
        """
        self._get_core(core)
        base = self._ctrl_bases.get(core)
        if base is None:
            raise KeyError(f"Core '{core}' has no CTRL block with CTBIR/CTPPR")
        self.memory.write(base + CTRL_REG_OFFSET + 4 * reg,
                          (value & 0xFFFFFFFF).to_bytes(4, "little"))

    def constant_table_view(self, core: str) -> list[dict]:
        """List C0-C31 as *core* sees them: [{"c": n, "addr": value}, ...]."""
        table = self._get_core(core).constant_table
        return [{"c": n, "addr": table.resolve(n)} for n in range(32)]

    def hard_reset(self) -> None:
        """Full hardware reset: reset all cores, clear all SPAD banks, and reset XFR config.

        Each core's reset also clears its IO port and Peripheral Interface state
        (TX/RX FIFOs, overrun/underrun, RX valid/overflow, busy, line history),
        so the UI's status bits start clean.  Configuration entered in the UI --
        perif config registers, GPCFG mux, loopback parameters -- is kept.
        """
        self.iep.hardware_reset()
        if hasattr(self, "pwm"):
            self.pwm.reset()
        for core in self.cores.values():
            core.reset()
            core.constant_table.reset_ctrl()
        self.xfr.reset()

    def uart_inject(
        self,
        core: str = "pru0",
        pin: int = 0,
        payload: list[int] | None = None,
        baudrate: int = 4_000_000,
        trigger_cycle: int = 0,
        frames: int = 1,
        idle_gap_bits: int = 2,
    ) -> None:
        """Attach a UARTFrameGenerator to the specified core's IOPort.

        The generator will update GPI pin state on each step() call via
        the pre-tick hook in PRUCore.step().
        """
        from pru_io.uart_frame_generator import UARTFrameGenerator

        pru = self._get_core(core)
        gen = UARTFrameGenerator(
            pin=pin,
            payload=payload if payload is not None else [],
            baudrate=baudrate,
            pru_clock_mhz=self._pru_clock_mhz,
            frames=frames,
            idle_gap_bits=idle_gap_bits,
        )
        gen.attach(pru.io_port)
        gen.start(trigger_cycle=trigger_cycle)
        pru.io_port.uart_generator = gen
        pru.io_port.set_gpi_pin(pin, True)  # Set idle HIGH

    def status(self) -> dict:
        """Return a status snapshot for all cores.

        Returns a dict mapping each core name to:
          pc, cycles, stall_cycles, instruction_count, ipc, halted, fault
        """
        result: dict[str, dict] = {}
        for name, pru in self.cores.items():
            result[name] = {
                "pc": pru.pc,
                "cycles": pru.counters.cycles,
                "stall_cycles": pru.counters.stall_cycles,
                "instruction_count": pru.counters.instruction_count,
                "ipc": pru.counters.ipc,
                "halted": pru.halted,
                "fault": dict(pru.fault) if pru.fault is not None else None,
            }
        return result
