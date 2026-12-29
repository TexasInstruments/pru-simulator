"""Enhanced GP datapath.

SPRUIM2J 6.4.5.2.2.3.2-.4.2.1, Tables 14-10158/14-10167;
SPRUJB6B 7.3.4.2.3, 7.3.5.2.2.3.2-.4.2.
See docs/gpio_modes.md for clock phase, synchronization and conflicting TRM
text assumptions.
"""
import copy
from fractions import Fraction


class GpioModes:
    def __init__(self, port):
        self.port = port
        self.cfg = 0
        self.ext = 0x23  # GPECFG: FREE, SHIFT_EN, SB_P reset to one.
        self.record_edges = False
        self.reset()

    @property
    def active(self):
        return not ((self.cfg >> 26) & 15)

    @property
    def used(self):
        return self.active and bool(self.cfg & 0x4003)

    def reset(self):
        """Reset datapath, retaining configuration like the surrounding IO port."""
        self.capture = self.shift = self.count = 0
        self.sb = self.cnt16 = False
        self.last_clock = (self.port.gpi >> 16) & 1
        self.in_phase = self.out_phase = 0
        self.shadows = [0, 0]
        self.selected = self.position = self.sent = 0
        self.r30 = self.gp_shadow = 0
        self.clock = self.data = 0
        self.running = self.stop_pending = self.done = False
        self.clear_data_pending = False
        self.edges = []  # (core cycle, physical GPO word) when record_edges is True

    def configure(self, value):
        old = self.cfg
        was_out = not ((old >> 26) & 15) and bool(old & (1 << 14))
        self.cfg = value & ~((1 << 13) | (1 << 25))
        is_out = self.active and bool(self.cfg & (1 << 14))
        if value & (1 << 13):  # GPCFG SB W1C, including register and counter.
            self.shift = self.count = 0
            self.sb = self.cnt16 = False
        if (old ^ self.cfg) & ((31 << 3) | (31 << 8) | (31 << 15) | (31 << 20) | 3 | (1 << 14)):
            self.in_phase = self.out_phase = 0
        if (old ^ self.cfg) & 3:
            self.last_clock = (self.port.gpi >> 16) & 1
        if (old ^ self.cfg) & (0xF << 26 | (1 << 14)):
            self.running = self.stop_pending = False
            self.selected = self.position = self.sent = 0
            self.clock = self.data = 0
            self.clear_data_pending = False
            if is_out:
                self.drive(self.port._device_cycle)
            elif was_out:
                self._apply_gpo(self.port._device_cycle, self.r30 & 0xFFFFF)

    def configure_ext(self, value):
        old = self.ext
        if value & (1 << 17):  # GPECFG CLK_DONE W1C, Table 14-10167.
            self.done = False
        self.ext = value & 0x1FF73
        if (old ^ self.ext) & 64:
            self.drive(self.port._device_cycle)

    def cfg_value(self):
        return self.cfg | (int(self.sb) << 13) | (self.selected << 25)

    def ext_value(self):
        return self.ext | (int(self.done) << 17)

    @staticmethod
    def period(cfg, shift):
        # Table 14-10158: encoding n is 1+n/2; 31 is reserved.
        a, b = (cfg >> shift) & 31, (cfg >> (shift + 5)) & 31
        if 31 in (a, b):
            return None  # reserved divider: no generated edges (model assumption)
        return (a + 2) * (b + 2)  # quarter core cycles, exact integer arithmetic

    def observe_input(self):
        clock = (self.port.gpi >> 16) & 1
        if self.active and self.cfg & 3 == 1:
            if clock != self.last_clock and clock == (0 if self.cfg & 4 else 1):
                self.capture = self.port.gpi & 0xFFFF
        self.last_clock = clock

    def read_r31(self):
        self.observe_input()
        mode = self.cfg & 3
        if mode == 1:
            # Figure 6-29 defines bits 0:16; undrawn bits are zero (assumption).
            return self.capture | (self.port.gpi & (1 << 16))
        if mode == 2:
            return self.shift | (int(self.cnt16) << 28) | (int(self.sb) << 29)
        return self.port.gpi & 0xFFFFF

    def write_r30(self, value):
        self.r30 = value
        if not self.active or not self.cfg & (1 << 14):
            return
        for n in (0, 1):
            if value & (1 << (29 + n)):
                word = value & 0xFFFF
                if self.ext & 16:
                    word = int(f"{word:016b}"[::-1], 2)
                self.shadows[n] = word
        if value & (1 << 28):
            self.gp_shadow = value & 0xFFFC
        valid_count = self.ext & 32 or ((self.ext >> 8) & 255) >= 4
        if value & (1 << 31) and valid_count:
            self.stop_pending = False
            if not self.running and not self.done:
                self.running = True
                self.clear_data_pending = False
                self.selected = self.position = self.sent = 0
                if not self.ext & 32:
                    self.emit()  # fixed mode first bit precedes the first clock
        elif self.running:
            self.stop_pending = True
        self.drive(self.port._device_cycle)

    def emit(self):
        self.data = (self.shadows[self.selected] >> self.position) & 1
        self.sent += 1
        self.position += 1
        if self.position == 16:
            self.position = 0
            self.selected ^= 1
            if self.stop_pending:
                self.running = False
                self.stop_pending = False
                self.selected = 0
                self.clear_data_pending = True
        if not self.ext & 32 and self.sent >= (self.ext >> 8) & 255:
            self.running = False
            self.stop_pending = False
            self.done = True
            self.clear_data_pending = False

    def _apply_gpo(self, cycle, word):
        if word != self.port.gpo:
            self.port.gpo = word
            if self.record_edges:
                self.edges.append((cycle, word))
            self.port._settle_gpo()

    def drive(self, cycle):
        if not self.active or not self.cfg & (1 << 14):
            return
        # Table 6-72 and GPECFG GP_EN: pins 16:19 remain direct.
        gp = self.gp_shadow if self.ext & 64 else self.r30
        word = ((self.r30 & 0xF0000) | (gp & 0xFFFC)
                | self.data | (self.clock << 1))
        self._apply_gpo(cycle, word)

    def tick(self, cycle):
        self.observe_input()
        if not self.active:
            return
        if self.cfg & (1 << 14):
            period = self.period(self.cfg, 15)
            free = bool(self.ext & 32)
            if period and (free or self.running
                           or ((self.done or self.clear_data_pending)
                               and self.clock and not self.ext & (1 << 16))):
                self.out_phase += 8
                while self.out_phase >= period:
                    self.out_phase -= period
                    when = Fraction(cycle) - Fraction(self.out_phase, 8)
                    self.clock ^= 1
                    if self.clock and self.running:
                        self.emit()
                    elif not self.clock and self.clear_data_pending:
                        self.data = 0
                        self.clear_data_pending = False
                    self.drive(when)
                    if not free and not self.running and (not self.clock or self.ext & (1 << 16)):
                        self.clear_data_pending = False
                        self.out_phase = 0
                        break
        self.cnt16 = False  # self-clearing core-clock pulse; INTC is not connected
        if self.cfg & 3 == 2 and self.ext & 2:
            period = self.period(self.cfg, 3)
            if period:
                self.in_phase += 4
                if self.in_phase >= period:
                    self.in_phase -= period
                    bit = self.port.gpi & 1
                    self.shift = ((self.shift << 1) | bit) & 0xFFFFFFF
                    if self.sb:
                        self.count = (self.count + 1) & 15
                        self.cnt16 = self.count == 0
                    elif bit == (self.ext & 1):
                        self.sb = True

    def snapshot(self):
        return copy.deepcopy({k: v for k, v in self.__dict__.items()
                              if k not in ("port", "edges", "record_edges")})

    def restore(self, state):
        self.__dict__.update(copy.deepcopy(state))
        self.edges.clear()
