"""PRU-ICSS local interrupt controller (INTC) model.

Written from the AM64x/AM243x TRM SPRUIM2J section 6.4.7 (PRU_ICSSG Local
INTC) and register chapter 14.3.6.1.7 (Table 14-10471), and for ICSSM from
AM261x TRM SPRUJB6B section 7.3.7 (PRU-ICSS Local INTC).

Event interface used by every block::

    sim.intc.raise_event(n)    # a pulse: sets raw status bit n
    sim.intc.clear_event(n)    # clears raw status bit n

so MII_RT, IEP, ECAP and UART publish without knowing INTC internals.

Sizes (SPRUIM2J 6.4.7 feature list, SPRUJB6B 7.3.7 feature list)
    ICSSG: 160 system events (0..63 internal, 64..159 external), 20 channels,
           20 host interrupts.
    ICSSM: 64 system events, 10 channels, 10 host interrupts.

Register map (SPRUIM2J Table 14-10471; base C0 = 0x00020000 in PRU local
space, constant_table C0).  Offsets from the INTC base:

    0x000 REVISION_REG            not modelled (reads 0)
    0x004 CONTROL_REG             [4] PRIORITY_HOLD_MODE [3:2] NEST_MODE
                                  [1] WAKEUP_MODE; stored only, nesting and
                                  wakeup mode are not modelled
    0x010 GLOBAL_ENABLE_HINT_REG  [0] ENABLE_HINT_ANY (Table 14-10480)
    0x01C GLB_NEST_LEVEL_REG      not modelled (reads 0)
    0x020 STATUS_SET_INDEX_REG    W, [9:0] index: sets raw status (Table 14-10486)
    0x024 STATUS_CLR_INDEX_REG    W, [9:0] index: clears raw status
    0x028 ENABLE_SET_INDEX_REG    W, [9:0] index: sets event enable
    0x02C ENABLE_CLR_INDEX_REG    W, [9:0] index: clears event enable
    0x034 HINT_ENABLE_SET_INDEX_REG  W, [9:0] host index: enables host
    0x038 HINT_ENABLE_CLR_INDEX_REG  W, [9:0] host index: disables host
    0x080 GLB_PRI_INTR_REG        R, [31] GLB_NONE (reset 1), [9:0] GLB_PRI_INTR
    0x200 RAW_STATUS_REG0..4      W1S, raw (unenabled) status, 32 events each
    0x280 ENA_STATUS_REG0..4      enabled status = raw & enable; the TRM text
                                  (6.4.7.1.2.5) says a write of 1 clears the
                                  status of that interrupt
    0x300 ENABLE_REG0..4          W1S event enable (read returns the enables)
    0x380 ENABLE_CLR_REG0..4      W1C event enable (read returns the enables)
    0x400 CH_MAP_REG0..39         one register per 4 events, 5-bit field at
                                  bits 8*(n%4)+4:8*(n%4) (Table 14-10567)
    0x800 HINT_MAP_REG0..4        one register per 4 channels, same layout
                                  (Table 14-10687)
    0x900 PRI_HINT_REG0..19       R, [31] NONE_HINT_j (reset 1), [9:0] PRI_HINT_j
                                  (Table 14-10702)
    0xD00 POLARITY_REG0..4        reset 0xFFFFFFFF; stored only. 6.4.7.2 says
                                  polarity of all interrupts is always high
    0xD80 TYPE_REG0..4            reset 0; stored only. 6.4.7.2 says the type
                                  is always pulse after the processing block
    0x1500 ENABLE_HINT_REG0       host interrupt enables, bit j = host j
                                  (the TRM calls the field ENABLE_HINT_j; this
                                  is the register an AM335x-era HIER maps to)

R31 lag: R31 bits 30/31 show a raw status change a fixed number of PRU cycles
after the instruction that made it (LAG_* below, measured on an AM2434); the
registers themselves read the new state at once.  See docs/device_capabilities.md.

Not modelled (documented rather than guessed): nesting (GLB_NEST_LEVEL_REG,
NEST_LEVEL_REGj, CONTROL.NEST_MODE), priority hold mode, REVISION, the debug
interrupt path of Figure 6-62, and the polarity/type conversion (events here
are already active-high pulses, as the TRM says they are after processing).

Priority rules (6.4.7.1.2.3.2): between channels the lowest channel number
wins; within a channel the lowest event number wins.  The TRM does not say
whether PRI_HINT_j / GLB_PRI_INTR depend on the host enable or the global
enable, so this model derives them from enabled status only (raw & enable) and
ignores GER and the host enable.  Host output and the R31 bits do honour both.

R31 wiring (6.4.7.1): host 0 -> R31 bit 30 and host 1 -> R31 bit 31 of PRU0,
PRU1 (and TX_PRU).  On ICSSG hosts 10 and 11 drive the same two bits of
RTU_PRU0/1.  ICSSM has no RTU, so only hosts 0/1 reach R31 (SPRUJB6B 7.3.7.1).
Hosts 2..9 (ICSSM) or 2..9 and 12..19 (ICSSG) leave the subsystem or go to
Task Managers; the harness observes them through ``host_state``.
"""

from __future__ import annotations

# ---- register offsets: SPRUIM2J Table 14-10471 ---------------------------
REVISION = 0x000
CONTROL = 0x004
GLOBAL_ENABLE_HINT = 0x010
GLB_NEST_LEVEL = 0x01C
STATUS_SET_INDEX = 0x020
STATUS_CLR_INDEX = 0x024
ENABLE_SET_INDEX = 0x028
ENABLE_CLR_INDEX = 0x02C
HINT_ENABLE_SET_INDEX = 0x034
HINT_ENABLE_CLR_INDEX = 0x038
GLB_PRI_INTR = 0x080
RAW_STATUS_BASE = 0x200      # RAW_STATUS_REG0..4
ENA_STATUS_BASE = 0x280      # ENA_STATUS_REG0..4
ENABLE_BASE = 0x300          # ENABLE_REG0..4
ENABLE_CLR_BASE = 0x380      # ENABLE_CLR_REG0..4
CH_MAP_BASE = 0x400          # CH_MAP_REG0..39
HINT_MAP_BASE = 0x800        # HINT_MAP_REG0..4
PRI_HINT_BASE = 0x900        # PRI_HINT_REG0..19
POLARITY_BASE = 0xD00        # POLARITY_REG0..4
TYPE_BASE = 0xD80            # TYPE_REG0..4
ENABLE_HINT_REG0 = 0x1500    # host interrupt enables
INTC_SIZE = 0x2000           # SPRUJB6B memory map: 8 KB window

_MASK32 = 0xFFFFFFFF
_NONE_FLAG = 1 << 31         # GLB_NONE / NONE_HINT_j reset value 1h

# SPRUIM2J Table 6-113 / SPRUJB6B Table 7-67 event numbers used by the models.
EVENT_IEP_CAP_CMP = 7        # pr<n>_iep_tim_cap_cmp_pend (IEP0)
EVENT_PRU_MST_INTR_BASE = 16  # pr<n>_pru_mst_intr[0..15] = events 16..31

# R31 bits 30/31 lag the event by a fixed number of PRU cycles (measured on
# AM2434 ICSSG0 at 250 MHz and, by @foxredlabs, ICSSG1 at 200 MHz: the same
# instruction counts at both clocks).  A lag is the number of cycles after the
# instruction that caused the change until R31 shows it; 1 is "the next
# instruction", the behaviour of a model without a lag.
LAG_NONE = 1
LAG_REGISTER_WRITE = 4       # STATUS_SET/CLR_INDEX, RAW_STATUS W1S, ENA_STATUS W1C (an SBBO takes 2 cycles here)
LAG_R31_EVENT_WRITE = 6      # R31 write with vec_valid (events 16..31), a 1-cycle LDI


class Intc:
    """One INTC instance shared by every core of the subsystem."""

    def __init__(self, events: int = 160, channels: int = 20, hosts: int = 20,
                 r31_hosts: dict[str, tuple[int, int]] | None = None):
        self.events = events
        self.channels = channels
        self.hosts = hosts
        # core name prefix -> (host for R31 bit 30, host for R31 bit 31)
        self.r31_hosts = dict(r31_hosts or {})
        self._words = (events + 31) // 32
        # event -> callable: while it returns true, clearing the event has no effect
        self.level_sources: dict = {}
        # Returns the cycle counter of every core; None turns the R31 lag off.  Set by
        # the Simulator as a bound method, so that deepcopy rebinds it to the copy.
        self.clock = None
        self.reset()

    # ------------------------------------------------------------------
    def reset(self) -> None:
        self.control = 0
        self.ger = 0                                   # ENABLE_HINT_ANY, reset 0h
        self.raw = 0                                   # raw status bit n = event n
        self.enable = 0                                # event enables
        self.ch_map = [0] * self.events                # CH_MAP reset 0h
        self.hint_map = [0] * self.channels            # HINT_MAP reset 0h
        self.hint_enable = 0                           # host enables
        self.polarity = [_MASK32] * self._words        # POLARITY reset FFFFFFFFh
        self.type = [0] * self._words                  # TYPE reset 0h
        # What the R31 path sees of the raw status: `raw` delayed by the lag of
        # each change.  _lagged holds [core cycles at the change, lag, bits, is_set]
        # in the order of the changes.
        self._r31_raw = 0
        self._lagged: list[list] = []

    # ---- R31 lag ---------------------------------------------------------
    def _note_change(self, mask: int, is_set: bool, lag: int) -> None:
        """Record a change of raw status bits for the R31 path."""
        if self.clock is None:
            return
        now = self.clock()
        self._settle(now)
        if lag <= LAG_NONE:
            waiting = 0
            for _stamp, _lag, bits, _set in self._lagged:
                waiting |= bits
            self._apply_r31(mask & ~waiting, is_set)
            mask &= waiting              # only behind a change of the same event
        if mask:
            self._lagged.append([now, lag, mask, is_set])

    def _apply_r31(self, mask: int, is_set: bool) -> None:
        self._r31_raw = (self._r31_raw | mask) if is_set else (self._r31_raw & ~mask)

    def _settle(self, now: tuple) -> None:
        """Apply the changes whose lag has passed at the core cycles *now*.

        The lag has passed when any core has run that many cycles since the change,
        so a core that is ahead and stopped does not hold up the others.  A counter
        that went back (core reset) ends the lag.  Each change waits only for its
        own lag, except that changes of one event keep their order.
        """
        held = 0
        left = []
        for stamp, lag, mask, is_set in self._lagged:
            ran = [n - s for n, s in zip(now, stamp)]
            ready = mask & ~held if max(ran) >= lag or min(ran) < 0 else 0
            self._apply_r31(ready, is_set)
            rest = mask & ~ready
            if rest:
                left.append([stamp, lag, rest, is_set])
                held |= rest
        self._lagged = left

    def _r31_status(self) -> int:
        if self.clock is None:
            return self.enabled_status
        if self._lagged:
            self._settle(self.clock())
        return self._r31_raw & self.enable

    # ---- event interface ------------------------------------------------
    def _check_event(self, n: int) -> None:
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < self.events:
            raise ValueError(
                f"INTC event {n!r} out of range 0..{self.events - 1} on this device")

    def raise_event(self, event: int, lag: int = LAG_NONE) -> None:
        """Pulse system event *event*: set its raw status bit.

        *lag* is the number of PRU cycles until R31 shows it (see LAG_*)."""
        self._check_event(event)
        self._set_raw(1 << event, lag)

    def clear_event(self, event: int, lag: int = LAG_NONE) -> None:
        """Clear the raw status bit of system event *event*."""
        self._check_event(event)
        self._clear_raw(1 << event, lag)

    def _set_raw(self, mask: int, lag: int = LAG_NONE) -> None:
        self.raw |= mask
        self._note_change(mask, True, lag)

    def _clear_raw(self, mask: int, lag: int = LAG_NONE) -> None:
        """Clear raw status bits, except events whose level source still holds them."""
        for event, pending in self.level_sources.items():
            if mask >> event & 1 and pending():
                mask &= ~(1 << event)
        self.raw &= ~mask
        self._note_change(mask, False, lag)

    # ---- derived state --------------------------------------------------
    @property
    def enabled_status(self) -> int:
        return self.raw & self.enable

    def _pending_for_host(self, host: int, status: int | None = None) -> list[tuple[int, int]]:
        """(channel, event) pairs pending (enabled status) for *host*."""
        if status is None:
            status = self.enabled_status
        out = []
        if not status:
            return out
        for event in range(self.events):
            if status >> event & 1:
                ch = self.ch_map[event]
                if ch < self.channels and self.hint_map[ch] == host:
                    out.append((ch, event))
        return out

    def host_pending(self, host: int, status: int | None = None) -> bool:
        """Host interrupt *host* output: GER, host enable and a pending event."""
        if not 0 <= host < self.hosts:
            return False
        if not (self.ger & 1 and self.hint_enable >> host & 1):
            return False
        return bool(self._pending_for_host(host, status))

    def host_state(self) -> list[bool]:
        """Output of every host interrupt, for the harness (hosts 2.. leave the ICSS)."""
        return [self.host_pending(h) for h in range(self.hosts)]

    def priority(self, host: int | None = None) -> int | None:
        """Highest-priority pending event (lowest channel, then lowest event)."""
        if host is None:
            status = self.enabled_status
            cands = [(self.ch_map[e], e) for e in range(self.events)
                     if status >> e & 1 and self.ch_map[e] < self.channels]
        else:
            cands = self._pending_for_host(host)
        return min(cands)[1] if cands else None

    def r31_bits(self, core_name: str) -> int:
        """R31 bits 30/31 for *core_name*: host interrupts wired to that core,
        as R31 sees them (raw status changes lag, see LAG_*)."""
        hosts = self.r31_hosts.get(core_name.lower().rstrip("0123456789"))
        if hosts is None:
            return 0
        status = self._r31_status()
        bits = 0
        if self.host_pending(hosts[0], status):
            bits |= 1 << 30
        if self.host_pending(hosts[1], status):
            bits |= 1 << 31
        return bits

    # ---- register access ------------------------------------------------
    def _reg_span(self, offset: int, base: int, count: int) -> int | None:
        if base <= offset < base + 4 * count and (offset - base) % 4 == 0:
            return (offset - base) // 4
        return None

    def _word(self, value: int, i: int) -> int:
        return (value >> (32 * i)) & _MASK32

    def _prio_word(self, event: int | None) -> int:
        return _NONE_FLAG if event is None else event & 0x3FF

    def read32(self, offset: int) -> int:
        if offset == CONTROL:
            return self.control
        if offset == GLOBAL_ENABLE_HINT:
            return self.ger & 1
        if offset == GLB_PRI_INTR:
            return self._prio_word(self.priority())
        if offset == ENABLE_HINT_REG0:
            return self.hint_enable
        i = self._reg_span(offset, RAW_STATUS_BASE, self._words)
        if i is not None:
            return self._word(self.raw, i)
        i = self._reg_span(offset, ENA_STATUS_BASE, self._words)
        if i is not None:
            return self._word(self.enabled_status, i)
        i = self._reg_span(offset, ENABLE_BASE, self._words)
        if i is None:
            i = self._reg_span(offset, ENABLE_CLR_BASE, self._words)
        if i is not None:
            return self._word(self.enable, i)
        i = self._reg_span(offset, CH_MAP_BASE, (self.events + 3) // 4)
        if i is not None:
            return sum(self.ch_map[4 * i + k] << (8 * k)
                       for k in range(4) if 4 * i + k < self.events)
        i = self._reg_span(offset, HINT_MAP_BASE, (self.channels + 3) // 4)
        if i is not None:
            return sum(self.hint_map[4 * i + k] << (8 * k)
                       for k in range(4) if 4 * i + k < self.channels)
        i = self._reg_span(offset, PRI_HINT_BASE, self.hosts)
        if i is not None:
            return self._prio_word(self.priority(i))
        i = self._reg_span(offset, POLARITY_BASE, self._words)
        if i is not None:
            return self.polarity[i]
        i = self._reg_span(offset, TYPE_BASE, self._words)
        if i is not None:
            return self.type[i]
        return 0

    def _set_bits(self, attr: str, i: int, value: int, set_: bool) -> None:
        mask = (value & _MASK32) << (32 * i)
        mask &= (1 << self.events) - 1
        cur = getattr(self, attr)
        setattr(self, attr, (cur | mask) if set_ else (cur & ~mask))

    def write32(self, offset: int, value: int) -> None:
        value &= _MASK32
        idx = value & 0x3FF
        if offset == CONTROL:
            self.control = value & 0x1E
        elif offset == GLOBAL_ENABLE_HINT:
            self.ger = value & 1
        elif offset == STATUS_SET_INDEX:
            if idx < self.events:
                self._set_raw(1 << idx, LAG_REGISTER_WRITE)
        elif offset == STATUS_CLR_INDEX:
            if idx < self.events:
                self._clear_raw(1 << idx, LAG_REGISTER_WRITE)
        elif offset == ENABLE_SET_INDEX:
            if idx < self.events:
                self.enable |= 1 << idx
        elif offset == ENABLE_CLR_INDEX:
            if idx < self.events:
                self.enable &= ~(1 << idx)
        elif offset == HINT_ENABLE_SET_INDEX:
            if idx < self.hosts:
                self.hint_enable |= 1 << idx
        elif offset == HINT_ENABLE_CLR_INDEX:
            if idx < self.hosts:
                self.hint_enable &= ~(1 << idx)
        elif offset == ENABLE_HINT_REG0:
            self.hint_enable = value & ((1 << self.hosts) - 1)
        elif (i := self._reg_span(offset, RAW_STATUS_BASE, self._words)) is not None:
            self._set_raw(((value & _MASK32) << (32 * i)) & ((1 << self.events) - 1),
                          LAG_REGISTER_WRITE)                # W1S
        elif (i := self._reg_span(offset, ENA_STATUS_BASE, self._words)) is not None:
            self._clear_raw(value << (32 * i), LAG_REGISTER_WRITE)   # write 1 clears
        elif (i := self._reg_span(offset, ENABLE_BASE, self._words)) is not None:
            self._set_bits("enable", i, value, True)         # W1S
        elif (i := self._reg_span(offset, ENABLE_CLR_BASE, self._words)) is not None:
            self._set_bits("enable", i, value, False)        # W1C
        elif (i := self._reg_span(offset, CH_MAP_BASE, (self.events + 3) // 4)) is not None:
            for k in range(4):
                if 4 * i + k < self.events:
                    self.ch_map[4 * i + k] = (value >> (8 * k)) & 0x1F
        elif (i := self._reg_span(offset, HINT_MAP_BASE, (self.channels + 3) // 4)) is not None:
            for k in range(4):
                if 4 * i + k < self.channels:
                    self.hint_map[4 * i + k] = (value >> (8 * k)) & 0x1F
        elif (i := self._reg_span(offset, POLARITY_BASE, self._words)) is not None:
            self.polarity[i] = value
        elif (i := self._reg_span(offset, TYPE_BASE, self._words)) is not None:
            self.type[i] = value
        # GLB_PRI_INTR, PRI_HINT_REGj are read-only; REVISION and the rest
        # are unmodelled and ignored.

    # ---- byte access used by the memory bus -----------------------------
    def read(self, offset: int, length: int) -> bytes:
        out = bytearray()
        for i in range(length):
            byte_off = offset + i
            word = self.read32(byte_off & ~0x3)
            out.append((word >> ((byte_off & 0x3) * 8)) & 0xFF)
        return bytes(out)

    def _is_set_or_clear(self, offset: int) -> bool:
        return any(self._reg_span(offset, base, self._words) is not None
                   for base in (RAW_STATUS_BASE, ENA_STATUS_BASE,
                                ENABLE_BASE, ENABLE_CLR_BASE))

    def write(self, offset: int, data: bytes) -> None:
        words: dict[int, list[int | None]] = {}
        for i, b in enumerate(data):
            byte_off = offset + i
            words.setdefault(byte_off & ~0x3, [None] * 4)[byte_off & 0x3] = b
        for w, parts in words.items():
            if any(p is None for p in parts):
                # In the set/clear registers a 1 is a command, so unwritten
                # lanes are 0; the other registers keep their stored bytes.
                cur = 0 if self._is_set_or_clear(w) else self.read32(w)
                parts = [p if p is not None else (cur >> (8 * k)) & 0xFF
                         for k, p in enumerate(parts)]
            self.write32(w, parts[0] | parts[1] << 8 | parts[2] << 16 | parts[3] << 24)

    def snapshot(self) -> dict:
        return {"control": self.control, "ger": self.ger, "raw": self.raw,
                "enable": self.enable, "ch_map": list(self.ch_map),
                "hint_map": list(self.hint_map), "hint_enable": self.hint_enable,
                "polarity": list(self.polarity), "type": list(self.type),
                "r31_raw": self._r31_raw, "lagged": [list(c) for c in self._lagged]}

    def restore(self, snap: dict) -> None:
        self.control = snap["control"]
        self.ger = snap["ger"]
        self.raw = snap["raw"]
        self.enable = snap["enable"]
        self.ch_map = list(snap["ch_map"])
        self.hint_map = list(snap["hint_map"])
        self.hint_enable = snap["hint_enable"]
        self.polarity = list(snap["polarity"])
        self.type = list(snap["type"])
        self._r31_raw = snap.get("r31_raw", self.raw)
        self._lagged = [list(c) for c in snap.get("lagged", [])]


class NullIntc:
    """No-op INTC for code that has no controller; same two-method contract."""

    def raise_event(self, event: int, lag: int = 1) -> None:
        pass

    def clear_event(self, event: int, lag: int = 1) -> None:
        pass
