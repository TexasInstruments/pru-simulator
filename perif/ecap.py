"""Shared ICSS eCAP register block.

SPRUIM2J 14.3.6.1.6, Tables 14-10436..10469 specify offsets, resets and
fields; 12.4.2.4 specifies operation. SPRUJB6B 7.3.9 describes the ICSSM
counterpart at local 0x30000. See docs/ecap.md for integration and explicit
assumptions.
"""
from __future__ import annotations

from fractions import Fraction

TSCNT, CNTPHS = 0x00, 0x04
CAP1, CAP2, CAP3, CAP4 = 0x08, 0x0c, 0x10, 0x14
ECCTL, ECINT, ECCLR, ECFRC, REVID = 0x28, 0x2c, 0x30, 0x34, 0x5c
ECAP_SIZE = 0x60
MASK32 = 0xffffffff
# Table 14-10457: ECCTL1 bits 0..15, ECCTL2 bits 16..26.
CAPLDEN, ONESHOT, REARM = 1 << 8, 1 << 16, 1 << 19
RUN, SYNCEN, SWSYNC, APWM, POL = (1 << n for n in (20, 21, 24, 25, 26))


class Ecap:
    def __init__(self, clock_mhz=250, swsync_needs_running=False, force_sets_no_flag=False):
        # swsync_needs_running: SWSYNC loads CNTPHS only while the counter runs
        # (TSCNTSTP = 1). Measured on one AM261x (ICSSM) board; off elsewhere.
        self.swsync_needs_running = bool(swsync_needs_running)
        # force_sets_no_flag: a write to ECFRC sets no flag, in any mode, running or
        # stopped, at any access width. Measured on one AM261x (ICSSM) board; off elsewhere.
        self.force_sets_no_flag = bool(force_sets_no_flag)
        # Plain pulse hook; INTC routing is not connected yet (12.4.2.4.1.1.6).
        self.clock_hz = Fraction(str(clock_mhz).split("#", 1)[0].strip()) * 1_000_000
        if self.clock_hz <= 0:
            raise ValueError("eCAP clock must be positive")
        self._clock_num = self.clock_hz.numerator
        self._clock_den = self.clock_hz.denominator
        self.on_interrupt = None
        self.reset()

    @property
    def time(self) -> Fraction:
        if self._time is None:
            self._time = Fraction(self._time_units, self._time_per_sec)
        return self._time

    @time.setter
    def time(self, value: Fraction) -> None:
        self._time = value
        self._time_units = None

    def reset(self):
        """Register resets: Tables 14-10438..10469; reserved/X bits read zero."""
        self._time = Fraction(0)
        self._time_units = None
        self._time_per_sec = 1
        self._unit_den = self._clock_den
        self.ticks = 0
        self.count = self.phase = 0
        self.cap = [0] * 4
        self.control = 0x60000
        self.enable = self.flags = 0
        self.event = 0
        self.frozen = False
        self.input_level = False
        self.prescale_count = 0
        self.prescale_level = False
        self.pending_reset = False

    def _interrupt(self):
        if self.flags & self.enable & 0xfe and not self.flags & 1:
            self.flags |= 1
            if self.on_interrupt is not None:
                self.on_interrupt()

    def _flag(self, bits):
        self.flags |= bits & 0xfe
        self._interrupt()

    def _word(self, offset):
        if offset == TSCNT:
            return self.count
        if offset == CNTPHS:
            return self.phase
        if CAP1 <= offset <= CAP4:
            return self.cap[(offset - CAP1) // 4]
        if offset == ECCTL:
            return self.control
        if offset == ECINT:
            return self.enable | self.flags << 16
        if offset == REVID:
            return 0x44d22100  # Table 14-10469
        return 0

    def read(self, offset, length):
        return bytes((self._word(a & ~3) >> (8 * (a & 3))) & 0xff
                     for a in range(offset, offset + length))

    def write(self, offset, data):
        # Merge only addressed byte lanes; command registers never replay old bits.
        words = {}
        masks = {}
        for a, byte in enumerate(data, offset):
            word, shift = a & ~3, 8 * (a & 3)
            words[word] = words.get(word, 0) | byte << shift
            masks[word] = masks.get(word, 0) | 0xff << shift
        for word, value in words.items():
            mask = masks[word]
            merged = (self._word(word) & ~mask) | value
            if word == TSCNT:
                self.count = merged
                self.pending_reset = False
            elif word == CNTPHS:
                self.phase = merged
            elif CAP1 <= word <= CAP4:
                index = (word - CAP1) // 4
                self.cap[index] = merged
                # 12.4.2.4.1.2: active writes also seed the shadow register.
                if self.control & APWM and index < 2:
                    self.cap[index + 2] = merged
            elif word == ECCTL:
                if (merged ^ self.control) & APWM:
                    self.pending_reset = False
                if (merged ^ self.control) & (0x1f << 9):
                    self.prescale_count = 0
                    self.prescale_level = False
                self.control = merged & 0x07ffffff & ~(SWSYNC | REARM)
                if (value & SWSYNC and self.control & SYNCEN
                        and (self.control & RUN or not self.swsync_needs_running)):
                    self.count = self.phase
                    self.pending_reset = False
                if value & REARM:
                    self.event = 0
                    self.frozen = False
                    self.control |= CAPLDEN
            elif word == ECINT:
                self.enable = merged & 0xfe
                self._interrupt()
            elif word == ECCLR:
                self.flags &= ~(value & 0xff)
                self._interrupt()
            elif word == ECFRC:
                if not self.force_sets_no_flag:
                    self._flag(value)

    def _advance_ticks(self, elapsed: int) -> None:
        if not elapsed:
            return
        if self.control & RUN and self.control & APWM:
            self._advance_apwm(elapsed)
        elif self.control & RUN:
            total = self.count + elapsed
            self.count = total & MASK32
            if total > MASK32:
                self._flag(1 << 5)

    def sync(self, time):
        """Advance to exact shared time in seconds (12.4.2.4.1.1.4).

        Global clock phase is retained while stopped. Harness edges are stamped
        at instruction boundaries; no input synchronizer delay is invented.
        """
        if time <= self.time:
            return
        target = int(time * self.clock_hz)
        elapsed = target - self.ticks
        self._time, self._time_units, self.ticks = time, None, target
        self._advance_ticks(elapsed)

    def sync_units(self, units: int, per_second: int) -> None:
        """Advance to exact rational time ``units / per_second`` without Fraction churn."""
        if self._time_units is not None and self._time_per_sec == per_second:
            if units <= self._time_units:
                return
        else:
            cur = self.time
            if units * cur.denominator <= cur.numerator * per_second:
                return
            self._time_per_sec = per_second
            self._unit_den = per_second * self._clock_den
        self._time_units = units
        self._time = None
        target = (units * self._clock_num) // self._unit_den
        elapsed = target - self.ticks
        self.ticks = target
        self._advance_ticks(elapsed)

    @property
    def output(self):
        """APWM pin level, or None in capture mode (12.4.2.4.1.2).

        PRD+1 clocks per period; CMP clocks active, including zero/full duty.
        """
        if not self.control & APWM:
            return None
        return int(self.count < self.cap[1]) ^ bool(self.control & POL)

    def _advance_apwm(self, elapsed):
        # 12.4.2.4.1.1.7 and .1.2: transfer shadows on period equality.
        # The equality count occupies one clock before reset, giving PRD+1.
        # Skip repeated whole periods arithmetically, then jump between events.
        while elapsed:
            prd, cmp = self.cap[0], self.cap[1]
            if self.count == 0 and self.cap[:2] == self.cap[2:] and (
                self.pending_reset and prd == 0 or not self.pending_reset
            ):
                period = prd + 1
                if elapsed >= period:
                    period_flags = (
                        (1 << 6)
                        | ((1 << 7) if cmp <= prd else 0)
                        | ((1 << 5) if prd == MASK32 else 0)
                    )
                    if (
                        self.on_interrupt is None
                        or (self.flags & 1)
                        or not (self.enable & period_flags)
                    ):
                        elapsed %= period
                        if prd == 0:
                            self.pending_reset = True
                        self._flag(period_flags)
                        continue
            if self.pending_reset or self.count == prd:
                self.pending_reset = False
                if self.count == MASK32:
                    self._flag(1 << 5)
                self.count = 0
                elapsed -= 1
                if cmp == 0:
                    self._flag(1 << 7)
                if prd == 0:
                    self._flag(1 << 6)
                    self.cap[:2] = self.cap[2:]
                    self.pending_reset = True
                continue
            distance = MASK32 + 1 - self.count
            for compare in (prd, cmp):
                if compare > self.count:
                    distance = min(distance, compare - self.count)
            step = min(elapsed, distance)
            total = self.count + step
            self.count = total & MASK32
            elapsed -= step
            if total > MASK32:
                self._flag(1 << 5)
            if self.count == cmp:
                self._flag(1 << 7)
            if self.count == prd:
                self._flag(1 << 6)
                self.cap[:2] = self.cap[2:]
                self.pending_reset = True

    def set_input(self, level):
        """Drive capture pin; prescaler precedes edge qualification.

        SPRUIM2J 12.4.2.4.1.1.1..5, Fig 12-307; SPRUJB6B
        7.3.9.2.2.1..5. Divide-by-2N toggles PSout every N rising edges.
        """
        level = bool(level)
        if level == self.input_level:
            return
        self.input_level = level
        if self.control & APWM:
            return
        prescale = (self.control >> 9) & 31
        if prescale:
            if not level:
                return
            self.prescale_count += 1
            if self.prescale_count < prescale:
                return
            self.prescale_count = 0
            self.prescale_level = not self.prescale_level
            level = self.prescale_level
        if self.frozen:
            return
        event = self.event
        falling = bool(self.control & (1 << (event * 2)))
        if level == falling:
            return
        if self.control & CAPLDEN:
            self.cap[event] = self.count
        self._flag(1 << (event + 1))
        if self.control & (2 << (event * 2)):
            self.count = 0
        if self.control & ONESHOT and event == (self.control >> 17) & 3:
            self.frozen = True
            self.control &= ~CAPLDEN
        else:
            # Functional text explicitly wraps all four in continuous mode.
            self.event = (event + 1) & 3

    def snapshot(self):
        """Copy registers, sequencer and exact clock phase; retain no live lists."""
        return {
            "clock_hz": self.clock_hz, "time": self.time, "ticks": self.ticks,
            "count": self.count, "phase": self.phase, "cap": list(self.cap),
            "control": self.control, "enable": self.enable, "flags": self.flags,
            "event": self.event, "frozen": self.frozen,
            "input_level": self.input_level, "prescale_count": self.prescale_count,
            "prescale_level": self.prescale_level, "pending_reset": self.pending_reset,
        }

    def restore(self, state):
        """Restore without generating interrupt pulses or replacing the hook."""
        for key, value in state.items():
            setattr(self, key, list(value) if key == "cap" else value)
