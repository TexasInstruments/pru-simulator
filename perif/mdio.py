"""ICSS MII MDIO module and IEEE 802.3 PHY model.

Models the PRU-ICSSG / PRU-ICSSM MII_MDIO_V1P7 controller at PRU-local
0x00032400 (constant table entry C21):
  - AM64x / AM243x TRM (SPRUIM2J): section 6.4.12 (functional description)
    and section 14.3.6.1.26 (PRU_MDIO_MDIO registers, Tables 14-11229..14-11290).
  - AM261x TRM (SPRUJB6B): section 7.3.11 and Table 7-109 (identical register
    map and offsets at 0x00032400).

Transactions advance in MDC cycles derived from simulated elapsed time on the
shared IepTimer timeline (`MDCLK = clk / (CLKDIV + 1)`), never by instruction
count.  INTC routing is not connected yet; interrupt outputs are
exposed via the masked/raw registers and the `on_interrupt` hook.
"""
from __future__ import annotations

from fractions import Fraction
from typing import Callable

MDIO_BASE = 0x00032400
MDIO_SIZE = 0x100

# Register offsets (SPRUIM2J Table 14-11230, SPRUJB6B Table 7-109)
MDIO_VERSION_REG = 0x00
MDIO_CONTROL_REG = 0x04
MDIO_ALIVE_REG = 0x08
MDIO_LINK_REG = 0x0C
MDIO_LINK_INT_RAW_REG = 0x10
MDIO_LINK_INT_MASKED_REG = 0x14
MDIO_LINK_INT_MASK_SET_REG = 0x18
MDIO_LINK_INT_MASK_CLEAR_REG = 0x1C
MDIO_USER_INT_RAW_REG = 0x20
MDIO_USER_INT_MASKED_REG = 0x24
MDIO_USER_INT_MASK_SET_REG = 0x28
MDIO_USER_INT_MASK_CLEAR_REG = 0x2C
MDIO_MANUAL_IF_REG = 0x30
MDIO_POLL_REG = 0x34
MDIO_POLL_EN_REG = 0x38
MDIO_CLAUS45_REG = 0x3C
MDIO_USER_ADDR0_REG = 0x40
MDIO_USER_ADDR1_REG = 0x44
MDIO_USER_ACCESS_REG_0 = 0x80
MDIO_USER_PHY_SEL_REG_0 = 0x84
MDIO_USER_ACCESS_REG_1 = 0x88
MDIO_USER_PHY_SEL_REG_1 = 0x8C

# Reset values (SPRUIM2J Tables 14-11233..14-11290)
_VERSION_RESET = 0x00070107   # MODID=7, REVMAJ=1, REVMINOR=7
_HIGHEST_USER_CHANNEL = 1
_CLKDIV_RESET = 0xFF
# AM64x / AM243x, measured on an AM2434: IDLE still reads 1 for a few PRU
# cycles after ENABLE is set. The second board gave the same answer in 24 of 24
# runs (CLKDIV 0, 1, 15 and 255, POLL_EN 0x80000000 and 0xFFFFFFFF, PREAMBLE 0
# and 1): 1 in a read right after the ENABLE write, 0 in the read one NOP later.
# Against the simulator's own access timing that puts the delay at 3 cycles
# (the first board alone gave 2 < delay <= 5).
_IDLE_AFTER_ENABLE_CYCLES = 3
# AM64x / AM243x: after ENABLE goes 0 -> 1 the controller starts no frame for 33
# MDCLK cycles (measured on an AM2434 at CLKDIV 15, 63 and 255: a first read
# written right after ENABLE is done 98 MDC after ENABLE = 33 + 65).
_START_UP_MDC = 33
# AM64x / AM243x: a user-access read takes one MDCLK cycle more than the frame.
_READ_LEAD_IN_MDC = 1
_POLL_EN_RESET = 0xFFFFFFFF

# CONTROL_REG fields (Table 14-11236)
_CTRL_IDLE = 1 << 31
_CTRL_ENABLE = 1 << 30
_CTRL_HIGHEST_SHIFT = 24
_CTRL_PREAMBLE = 1 << 20
_CTRL_FAULT = 1 << 19
_CTRL_FAULT_DETECT_EN = 1 << 18
_CTRL_INT_TEST_EN = 1 << 17
_CTRL_CLKDIV_MASK = 0xFFFF

# POLL_REG fields (Table 14-11272)
_POLL_MANUALMODE = 1 << 31
_POLL_STATECHANGEMODE = 1 << 30
_POLL_IPG_MASK = 0xFF

# MANUAL_IF_REG fields (Table 14-11269)
_MAN_MDCLK_O = 1 << 2
_MAN_OE = 1 << 1
_MAN_PIN = 1 << 0

# USER_ACCESS_REG_j fields (Table 14-11287)
_UA_GO = 1 << 31
_UA_WRITE = 1 << 30
_UA_ACK = 1 << 29
_UA_REGADR_SHIFT = 21
_UA_PHYADR_SHIFT = 16
_UA_DATA_MASK = 0xFFFF

# USER_PHY_SEL_REG_j fields (Table 14-11290)
_PHYSEL_LINKSEL = 1 << 7
_PHYSEL_LINKINT_EN = 1 << 6
_PHYSEL_PHYADR_MASK = 0x1F

# IEEE 802.3 Clause 22 register indices and bits
_REG_BMCR = 0
_REG_BMSR = 1
_REG_PHYIDR1 = 2
_REG_PHYIDR2 = 3
_REG_ANAR = 4
_REG_ANLPAR = 5
_REG_ANER = 6
_REG_ANNPTR = 7
_REG_CTRL1000 = 9
_REG_STAT1000 = 10
_REG_EXTSTAT = 15

_BMCR_RESET = 1 << 15
_BMCR_RESTART_AN = 1 << 9
_BMSR_LINK_STATUS = 1 << 2
_BMSR_AN_COMPLETE = 1 << 5
_BMSR_PREAMBLE_SUPP = 1 << 6

# Frame durations in MDCLK cycles (SPRUIM2J Tables 6-150, 6-152, 6-153)
_C22_FRAME_MDC = 64
_C22_NOPRE_FRAME_MDC = 32
_C45_FRAME_MDC = 64          # Address (64) + Data (64) = 128 MDC cycles total

_VALID_SPEEDS = (10, 100, 1000)


class MdioPhy:
    """Small IEEE 802.3 Clause 22 (and optional Clause 45) Ethernet PHY model.

    Implements standard Clause 22 registers 0..15 with latched-low BMSR[2] link
    status, settable PHY ID (default 0x20000001 is a placeholder, not a real OUI),
    scheduled link/speed transitions in simulated time, and optional Clause 45
    MMD register space.  No vendor-specific registers (16..31) are modelled.
    """

    def __init__(
        self,
        phy_id: int = 0x20000001,
        *,
        link_up: bool = True,
        speed: int = 1000,
        clause45: bool = False,
        clause45_regs: dict[tuple[int, int], int] | None = None,
        preamble_suppression: bool = True,
    ):
        if speed not in _VALID_SPEEDS:
            raise ValueError(f"Unsupported PHY speed {speed!r}; expected 10, 100, or 1000")
        self.phy_id = phy_id & 0xFFFFFFFF
        self.clause45 = bool(clause45 or clause45_regs is not None)
        self.preamble_suppression = bool(preamble_suppression)
        self._link_up = bool(link_up)
        self._latched_link_low = not self._link_up
        self._speed = speed
        self._c45_regs: dict[tuple[int, int], int] = {
            (mmd & 0x1F, reg & 0xFFFF): val & 0xFFFF
            for (mmd, reg), val in (clause45_regs or {}).items()
        }
        self._scheduled: list[tuple[Fraction, bool, int | None]] = []
        self._on_schedule_change: Callable[[], None] | None = None
        self._regs = [0] * 32
        self._init_c22_regs()
        self._reset_bitbang()

    def _init_c22_regs(self) -> None:
        self._regs = [0] * 32
        if self._speed == 10:
            bmcr = 0x1100
        elif self._speed == 100:
            bmcr = 0x3100
        else:
            bmcr = 0x1140
        self._regs[_REG_BMCR] = bmcr
        self._regs[_REG_ANAR] = 0x01E1
        self._regs[_REG_ANER] = 0x0004
        self._regs[_REG_ANNPTR] = 0x2001
        self._regs[_REG_CTRL1000] = 0x0200
        self._regs[_REG_EXTSTAT] = 0x3000

    def _reset_bitbang(self) -> None:
        self._bb_state = "PREAMBLE"
        self._bb_ones = 0
        self._bb_synced = False
        self._bb_saw_full_preamble = False
        self._bb_count = 0
        self._bb_shift = 0
        self._bb_c45 = False
        self._bb_op = 0
        self._bb_phy = 0
        self._bb_reg = 0
        self._bb_tx_data = 0
        self._bb_drive: int | None = None
        self._bb_c45_mmd = 0
        self._bb_c45_addr = 0

    @property
    def link_up(self) -> bool:
        return self._link_up

    @property
    def speed(self) -> int:
        return self._speed

    def set_link(
        self,
        up: bool,
        speed: int | None = None,
        *,
        at_ns: int | float | Fraction | None = None,
    ) -> None:
        """Set link state (and optional speed) immediately or at *at_ns*."""
        if speed is not None and speed not in _VALID_SPEEDS:
            raise ValueError(f"Unsupported PHY speed {speed!r}; expected 10, 100, or 1000")
        up = bool(up)
        if at_ns is None:
            self._apply_link(up, speed)
            return
        at = Fraction(str(at_ns))
        self._scheduled.append((at, up, speed))
        self._scheduled.sort(key=lambda item: item[0])
        if self._on_schedule_change is not None:
            self._on_schedule_change()

    def _apply_link(self, up: bool, speed: int | None) -> None:
        if not up:
            self._latched_link_low = True
        self._link_up = up
        if speed is not None:
            self._speed = speed

    def next_scheduled_ns(self, max_ns: Fraction) -> Fraction | None:
        """Return earliest scheduled event timestamp <= *max_ns*, or None."""
        if not self._scheduled:
            return None
        t = self._scheduled[0][0]
        return t if t <= max_ns else None

    def apply_due_events(self, now_ns: Fraction) -> None:
        """Apply all scheduled link/speed transitions with timestamp <= *now_ns*."""
        while self._scheduled and self._scheduled[0][0] <= now_ns:
            _, up, speed = self._scheduled.pop(0)
            self._apply_link(up, speed)

    def read_c22(self, reg: int) -> int:
        """Read a standard Clause 22 register (0..31); clears latched-low BMSR[2]."""
        reg &= 0x1F
        if reg == _REG_BMSR:
            val = 0x7909 | (_BMSR_PREAMBLE_SUPP if self.preamble_suppression else 0)
            if self._link_up:
                val |= _BMSR_AN_COMPLETE
                if not self._latched_link_low:
                    val |= _BMSR_LINK_STATUS
            self._latched_link_low = False
            return val
        if reg == _REG_PHYIDR1:
            return (self.phy_id >> 16) & 0xFFFF
        if reg == _REG_PHYIDR2:
            return self.phy_id & 0xFFFF
        if reg == _REG_ANLPAR:
            if not self._link_up:
                return 0x0000
            return 0x4061 if self._speed == 10 else 0x41E1
        if reg == _REG_STAT1000:
            return 0x3800 if (self._link_up and self._speed == 1000) else 0x0000
        if reg in (_REG_BMCR, _REG_ANAR, _REG_ANER, _REG_ANNPTR,
                   _REG_CTRL1000, _REG_EXTSTAT):
            return self._regs[reg]
        return 0

    def write_c22(self, reg: int, value: int) -> None:
        """Write a writable standard Clause 22 register (no vendor registers)."""
        reg &= 0x1F
        value &= 0xFFFF
        if reg == _REG_BMCR:
            if value & _BMCR_RESET:
                self._init_c22_regs()
                self._bb_synced = False
            else:
                self._regs[_REG_BMCR] = value & ~(_BMCR_RESET | _BMCR_RESTART_AN)
        elif reg in (_REG_ANAR, _REG_ANNPTR, _REG_CTRL1000):
            self._regs[reg] = value

    def read_c45(self, mmd: int, addr: int) -> int:
        return self._c45_regs.get((mmd & 0x1F, addr & 0xFFFF), 0)

    def write_c45(self, mmd: int, addr: int, value: int) -> None:
        self._c45_regs[(mmd & 0x1F, addr & 0xFFFF)] = value & 0xFFFF

    # -- Manual-mode serial wire decoder (IEEE 802.3 Cl22 & Cl45) ---------

    @property
    def bitbang_drive(self) -> int | None:
        return self._bb_drive

    def bitbang_release_done(self) -> None:
        """Release the last read bit when the next MDCLK rising edge begins."""
        if self._bb_state == "DONE":
            self._bb_drive = None
            self._bb_state = "PREAMBLE"
            self._bb_ones = 0

    def bitbang_rising_edge(self, bit_in: int, my_addr: int, *, early: bool = False) -> None:
        """Sample *bit_in* on MDCLK rising edge and update PHY serial state.

        With ``early`` the PHY starts each read bit on the rising edge that ends
        the previous bit slot (IEEE 802.3 22.2.4.5: the PHY drives TA[1] and each
        data bit from the edge before the one the station samples it on), so
        the value seen right after edge *k* is bit *k + 1*. Measured on an AM2434
        with a DP83869. Without it the bit is started on its own edge.
        """
        bit_in &= 1
        st = self._bb_state
        if st == "PREAMBLE":
            if bit_in == 1:
                self._bb_ones = min(self._bb_ones + 1, 32)
                if self._bb_ones >= 32:
                    self._bb_synced = True
            elif self._bb_ones >= 32 or (
                self._bb_synced and self.preamble_suppression and self._bb_ones >= 1
            ):
                # IEEE 802.3 22.2.4.4.2: after observing a 32-bit preamble once,
                # preamble-suppression PHYs accept frames preceded by >= 1 idle bit.
                self._bb_saw_full_preamble = self._bb_ones >= 32
                self._bb_state = "START1"
            else:
                self._bb_ones = 0
        elif st == "START1":
            if bit_in == 0 and not self._bb_saw_full_preamble:
                # Clause 45 requires a full 32-bit preamble (TRM 6.4.12.2.2).
                self._bb_state = "PREAMBLE"
                self._bb_ones = 0
            else:
                self._bb_c45 = (bit_in == 0)
                self._bb_state = "OP"
                self._bb_count = 0
                self._bb_shift = 0
        elif st == "OP":
            self._bb_shift = (self._bb_shift << 1) | bit_in
            self._bb_count += 1
            if self._bb_count == 2:
                self._bb_op = self._bb_shift
                self._bb_state = "PHYADR"
                self._bb_count = 0
                self._bb_shift = 0
        elif st == "PHYADR":
            self._bb_shift = (self._bb_shift << 1) | bit_in
            self._bb_count += 1
            if self._bb_count == 5:
                self._bb_phy = self._bb_shift
                self._bb_state = "REGADR"
                self._bb_count = 0
                self._bb_shift = 0
        elif st == "REGADR":
            self._bb_shift = (self._bb_shift << 1) | bit_in
            self._bb_count += 1
            if self._bb_count == 5:
                self._bb_reg = self._bb_shift
                self._bb_state = "TA"
                self._bb_count = 0
                self._bb_shift = 0
        elif st == "TA":
            addressed = (self._bb_phy == my_addr) and (
                (not self._bb_c45 and self._bb_op in (0b01, 0b10))
                or (self._bb_c45 and self.clause45 and self._bb_op in (0b00, 0b01, 0b11))
            )
            is_read = (not self._bb_c45 and self._bb_op == 0b10) or (
                self._bb_c45 and self._bb_op == 0b11
            )
            if self._bb_count == 0:
                self._bb_drive = None
                self._bb_count = 1
                if early and addressed and is_read:
                    self._bb_tx_data = (
                        self.read_c45(self._bb_reg, self._bb_c45_addr)
                        if self._bb_c45
                        else self.read_c22(self._bb_reg)
                    )
                    self._bb_drive = 0  # PHY drives TA[1] = 0 (ACK) from this edge
            elif early and addressed and is_read:
                self._bb_drive = (self._bb_tx_data >> 15) & 1  # first data bit
                self._bb_state = "DATA"
                self._bb_count = 1
                self._bb_shift = 0
            else:
                if addressed and is_read:
                    self._bb_tx_data = (
                        self.read_c45(self._bb_reg, self._bb_c45_addr)
                        if self._bb_c45
                        else self.read_c22(self._bb_reg)
                    )
                    self._bb_drive = 0  # PHY drives TA[0] = 0 (ACK)
                self._bb_state = "DATA"
                self._bb_count = 0
                self._bb_shift = 0
        elif st == "DATA":
            addressed = (self._bb_phy == my_addr) and (
                (not self._bb_c45 and self._bb_op in (0b01, 0b10))
                or (self._bb_c45 and self.clause45 and self._bb_op in (0b00, 0b01, 0b11))
            )
            is_read = (not self._bb_c45 and self._bb_op == 0b10) or (
                self._bb_c45 and self._bb_op == 0b11
            )
            if addressed and is_read:
                self._bb_drive = (self._bb_tx_data >> (15 - self._bb_count)) & 1
                self._bb_count += 1
                if self._bb_count == 16:
                    self._bb_state = "DONE"
            else:
                self._bb_shift = (self._bb_shift << 1) | bit_in
                self._bb_count += 1
                if self._bb_count == 16:
                    if addressed:
                        if not self._bb_c45 and self._bb_op == 0b01:
                            self.write_c22(self._bb_reg, self._bb_shift)
                        elif self._bb_c45 and self._bb_op == 0b00:
                            self._bb_c45_mmd = self._bb_reg
                            self._bb_c45_addr = self._bb_shift
                        elif self._bb_c45 and self._bb_op == 0b01:
                            self.write_c45(self._bb_reg, self._bb_c45_addr, self._bb_shift)
                    self._bb_state = "PREAMBLE"
                    self._bb_ones = 0
                    self._bb_drive = None

    def snapshot(self) -> dict:
        return {
            "link_up": self._link_up,
            "latched_link_low": self._latched_link_low,
            "speed": self._speed,
            "regs": list(self._regs),
            "c45_regs": dict(self._c45_regs),
            "scheduled": list(self._scheduled),
            "bb": (
                self._bb_state, self._bb_ones, self._bb_synced,
                self._bb_saw_full_preamble, self._bb_count, self._bb_shift,
                self._bb_c45, self._bb_op, self._bb_phy, self._bb_reg,
                self._bb_tx_data, self._bb_drive, self._bb_c45_mmd, self._bb_c45_addr,
            ),
        }

    def restore(self, snap: dict) -> None:
        self._link_up = snap["link_up"]
        self._latched_link_low = snap["latched_link_low"]
        self._speed = snap["speed"]
        self._regs = list(snap["regs"])
        self._c45_regs = dict(snap["c45_regs"])
        self._scheduled = list(snap["scheduled"])
        (
            self._bb_state, self._bb_ones, self._bb_synced,
            self._bb_saw_full_preamble, self._bb_count, self._bb_shift,
            self._bb_c45, self._bb_op, self._bb_phy, self._bb_reg,
            self._bb_tx_data, self._bb_drive, self._bb_c45_mmd, self._bb_c45_addr,
        ) = snap["bb"]


class MdioController:
    """PRU-ICSS MII MDIO controller (SPRUIM2J 6.4.12, SPRUJB6B 7.3.11).

    Synced to the shared `IepTimer` timeline: elapsed time advances MDCLK
    cycles (`clk_hz / (CLKDIV + 1)`), executing Clause 22 / Clause 45 user
    accesses in round-robin order and polling enabled PHY addresses.
    """

    def __init__(self, iep, *, am64x_measured: bool = False):
        self.iep = iep
        # True for the AM64x / AM243x (ICSSG) targets, where the controller was
        # measured on a board; other targets keep the TRM-based behaviour.
        self._am64x_measured = bool(am64x_measured)
        self._phys: dict[int, MdioPhy] = {}
        # True when elapsed time can change MDIO state or a scheduled PHY event
        # is pending.  A plain attribute: it is read after every instruction.
        self.needs_sync = False
        self.on_interrupt: Callable[[str, int, bool], None] | None = None
        self._bus_cycle_units = iep.core_time_units("pru0", 1) - iep.core_time_units("pru0", 0)
        self.reset()
        iep.add_reset_listener(self.reset)

    def reset(self) -> None:
        """Reset MDIO controller registers and state machine; keep attached PHYs."""
        # CONTROL_REG fields
        self._idle = True
        self._idle_hold_until = 0
        self._startup_until_units = 0
        self._enable = False
        self._preamble_dis = False
        self._fault = False
        self._fault_detect_en = False
        self._int_test_en = False
        self._clkdiv = _CLKDIV_RESET

        self._alive = 0
        self._link = 0

        # Interrupt state
        self._link_int_raw = 0
        self._link_int_mask = 0          # State Change Mode mask (bit 0)
        self._link_int_forced = 0        # INT_TEST_ENABLE forced masked bits
        self._user_int_raw = 0
        self._user_int_mask = 0          # bits [1:0]
        self._user_int_forced = 0
        self._last_linkint = 0
        self._last_userint = 0

        # Manual mode
        self._manual_clk = False
        self._manual_oe = False
        self._manual_pin_out = False

        # Poll / Clause 45 / User address
        self._manual_mode = False
        self._state_change_mode = False
        self._ipg = 0
        self._poll_en = _POLL_EN_RESET
        self._clause45 = 0
        self._user_addr = [0, 0]

        # User channels 0 and 1
        self._user_access = [0, 0]
        self._user_phy_sel = [0, 0]
        self._mlink = [False, False]

        # Scheduling / timing state
        self._last_time_units = self.iep.global_time_units
        self._mdc_phase_units = 0
        self._last_user_ch = 1
        self._last_poll_phy = 31
        self._ipg_remaining = 0
        self._active_op: dict | None = None
        for phy in self._phys.values():
            phy._reset_bitbang()
        self._update_needs_sync()

    def _update_needs_sync(self) -> None:
        self.needs_sync = (
            self._enable
            or not self._idle
            or any(p._scheduled for p in self._phys.values())
        )

    # -- PHY attachment & external pins ----------------------------------

    def attach_phy(self, addr: int, phy: MdioPhy | None = None) -> MdioPhy:
        """Attach *phy* (or a default `MdioPhy`) at MDIO address 0..31."""
        if not (0 <= addr <= 31):
            raise ValueError(f"PHY address {addr} out of range (0..31)")
        old = self._phys.get(addr)
        if old is not None and old is not phy and all(
            p is not old for a, p in self._phys.items() if a != addr
        ):
            old._on_schedule_change = None
        if phy is None:
            phy = MdioPhy()
        phy._on_schedule_change = self._update_needs_sync
        self._phys[addr] = phy
        self._update_needs_sync()
        return phy

    def detach_phy(self, addr: int) -> None:
        if not (0 <= addr <= 31):
            raise ValueError(f"PHY address {addr} out of range (0..31)")
        old = self._phys.pop(addr, None)
        if old is not None and all(p is not old for p in self._phys.values()):
            old._on_schedule_change = None
        self._update_needs_sync()

    def phy(self, addr: int) -> MdioPhy | None:
        return self._phys.get(addr)

    def set_mlink(self, channel: int, level: bool) -> None:
        """Drive external MLINK_I[0..1] pin (Normal Mode LINKSEL=1)."""
        if channel not in (0, 1):
            raise ValueError(f"MLINK channel {channel} out of range (0 or 1)")
        self.advance_to(self.iep.global_time_units)
        level = bool(level)
        if self._mlink[channel] != level:
            self._mlink[channel] = level
            self._apply_mlink_channel(channel)
            self._refresh_interrupts()

    # -- Interrupt outputs ----------------------------------------------

    @property
    def link_int_raw(self) -> int:
        return self._link_int_raw

    @property
    def link_int_masked(self) -> int:
        if self._state_change_mode:
            masked = (self._link_int_raw & 1) if (self._link_int_mask & 1) else 0
        else:
            en0 = 1 if (self._user_phy_sel[0] & _PHYSEL_LINKINT_EN) else 0
            en1 = 2 if (self._user_phy_sel[1] & _PHYSEL_LINKINT_EN) else 0
            masked = self._link_int_raw & (en0 | en1)
        return (masked | self._link_int_forced) & 0x3

    @property
    def user_int_raw(self) -> int:
        return self._user_int_raw

    @property
    def user_int_masked(self) -> int:
        return ((self._user_int_raw & self._user_int_mask) | self._user_int_forced) & 0x3

    @property
    def linkint(self) -> int:
        """External MDIO_LINKINT[1:0] output lines."""
        return self.link_int_masked

    @property
    def userint(self) -> int:
        """External MDIO_USERINT[1:0] output lines."""
        return self.user_int_masked

    def _refresh_interrupts(self) -> None:
        new_link = self.link_int_masked
        new_user = self.user_int_masked
        if self.on_interrupt is not None:
            for ch in (0, 1):
                bit = 1 << ch
                link_level = bool(new_link & bit)
                if link_level != bool(self._last_linkint & bit):
                    self.on_interrupt("link", ch, link_level)
                user_level = bool(new_user & bit)
                if user_level != bool(self._last_userint & bit):
                    self.on_interrupt("user", ch, user_level)
        self._last_linkint = new_link
        self._last_userint = new_user

    # -- Time-driven state machine ---------------------------------------

    def advance_to(self, target_units: int) -> None:
        """Advance MDIO clocks and scheduled PHY events up to *target_units*."""
        if target_units <= self._last_time_units:
            return
        while self._last_time_units < target_units:
            max_ns = self.iep.time_units_to_ns(target_units)
            next_ns: Fraction | None = None
            for phy in self._phys.values():
                t = phy.next_scheduled_ns(max_ns)
                if t is not None and (next_ns is None or t < next_ns):
                    next_ns = t
            if next_ns is not None:
                step_units = min(target_units, int(self.iep.nanoseconds_to_units(next_ns)))
                if step_units > self._last_time_units:
                    self._advance_span(step_units - self._last_time_units)
                    self._last_time_units = step_units
                for phy in self._phys.values():
                    phy.apply_due_events(next_ns)
                self._update_needs_sync()
                if step_units == self._last_time_units and next_ns == max_ns and step_units == target_units:
                    break
                if step_units <= self._last_time_units and next_ns < max_ns:
                    # Event was at or before current unit boundary; already applied.
                    continue
            else:
                self._advance_span(target_units - self._last_time_units)
                self._last_time_units = target_units

    def _advance_span(self, elapsed_units: int) -> None:
        if elapsed_units <= 0:
            return
        if self._startup_until_units > self._last_time_units:
            # No frame starts while the start-up after ENABLE runs (AM64x / AM243x).
            # A frame that is already on the line (ENABLE cleared and set again
            # during the frame) goes on; the next one waits for the end of it.
            start_up_units = min(elapsed_units, self._startup_until_units - self._last_time_units)
            elapsed_units -= start_up_units
            self._advance_active_op(start_up_units)
            if elapsed_units <= 0:
                return
        if (not self._enable and self._idle) or self._manual_mode or self._clkdiv == 0:
            self._mdc_phase_units = 0
            return
        has_go = bool((self._user_access[0] | self._user_access[1]) & _UA_GO)
        if self._active_op is None and not has_go and self._poll_en == 0:
            self._mdc_phase_units = 0
            return

        mdc_period_units = (self._clkdiv + 1) * self._bus_cycle_units
        total_units = self._mdc_phase_units + elapsed_units
        avail_mdc, self._mdc_phase_units = divmod(total_units, mdc_period_units)

        while avail_mdc > 0:
            if self._active_op is None:
                if not self._enable:
                    self._idle = True
                    self._mdc_phase_units = 0
                    self._update_needs_sync()
                    break
                if not self._schedule_next():
                    if self._ipg_remaining > 0 and self._poll_en != 0:
                        step = min(avail_mdc, self._ipg_remaining)
                        self._ipg_remaining -= step
                        avail_mdc -= step
                        continue
                    self._mdc_phase_units = 0
                    break

            step = min(avail_mdc, self._active_op["rem_mdc"])
            avail_mdc -= step
            self._active_op["rem_mdc"] -= step
            if self._active_op["rem_mdc"] == 0:
                self._finish_active_op()
                if not self._enable:
                    self._idle = True
                    self._mdc_phase_units = 0
                    self._update_needs_sync()
                    break

        self._refresh_interrupts()

    def _advance_active_op(self, elapsed_units: int) -> None:
        """Advance only the frame in progress, if any; start no other frame."""
        if self._active_op is None or self._manual_mode or self._clkdiv == 0:
            self._mdc_phase_units = 0
            return
        mdc_period_units = (self._clkdiv + 1) * self._bus_cycle_units
        avail_mdc, self._mdc_phase_units = divmod(
            self._mdc_phase_units + elapsed_units, mdc_period_units
        )
        self._active_op["rem_mdc"] -= min(avail_mdc, self._active_op["rem_mdc"])
        if self._active_op["rem_mdc"] == 0:
            self._finish_active_op()
            self._mdc_phase_units = 0
            if not self._enable:
                self._idle = True
            self._update_needs_sync()
            self._refresh_interrupts()

    def _schedule_next(self) -> bool:
        """Start the next user access (round-robin) or poll frame if ready."""
        if self._startup_until_units > self.iep.global_time_units:
            return False
        for offset in (1, 2):
            ch = (self._last_user_ch + offset) % 2
            ua = self._user_access[ch]
            if ua & _UA_GO:
                self._last_user_ch = ch
                phy_addr = (ua >> _UA_PHYADR_SHIFT) & 0x1F
                reg_addr = (ua >> _UA_REGADR_SHIFT) & 0x1F
                is_write = bool(ua & _UA_WRITE)
                is_c45 = bool((self._clause45 >> phy_addr) & 1)
                if is_c45:
                    # Clause 45 always sends 64-cycle address frame + 64-cycle data frame
                    rem_mdc = _C45_FRAME_MDC * 2
                elif self._preamble_dis and (is_write or not self._am64x_measured):
                    rem_mdc = _C22_NOPRE_FRAME_MDC
                else:
                    # Measured on an AM2434: a user-access read with PREAMBLE = 1
                    # still sends the 32-bit preamble and takes as long as with 0.
                    rem_mdc = _C22_FRAME_MDC
                if self._am64x_measured and not is_write:
                    # Measured on an AM2434: a user-access read takes about
                    # 64.9 MDC, and the line first goes low about 33 MDC after GO,
                    # so the extra time is in front of the frame.
                    rem_mdc += _READ_LEAD_IN_MDC
                self._active_op = {
                    "kind": "user",
                    "ch": ch,
                    "phy": phy_addr,
                    "reg": reg_addr,
                    "write": is_write,
                    "data": ua & _UA_DATA_MASK,
                    "c45": is_c45,
                    "c45_addr": self._user_addr[ch],
                    "rem_mdc": rem_mdc,
                }
                return True

        if self._ipg_remaining > 0 or self._poll_en == 0:
            return False

        for offset in range(1, 33):
            phy_addr = (self._last_poll_phy + offset) % 32
            if (self._poll_en >> phy_addr) & 1:
                self._last_poll_phy = phy_addr
                rem_mdc = _C22_NOPRE_FRAME_MDC if self._preamble_dis else _C22_FRAME_MDC
                self._active_op = {
                    "kind": "poll",
                    "phy": phy_addr,
                    "rem_mdc": rem_mdc,
                }
                return True
        return False

    def _finish_active_op(self) -> None:
        op = self._active_op
        self._active_op = None
        if op is None:
            return

        if op["kind"] == "poll":
            self._perform_c22_bmsr_read(op["phy"])
            self._ipg_remaining = self._ipg
            return

        ch = op["ch"]
        phy_addr = op["phy"]
        reg_addr = op["reg"]
        phy = self._phys.get(phy_addr)
        ua = self._user_access[ch] & ~(_UA_GO | _UA_ACK)

        if op["write"]:
            if phy is not None:
                if op["c45"]:
                    if phy.clause45:
                        phy.write_c45(reg_addr, op["c45_addr"], op["data"])
                elif phy.preamble_suppression or not self._preamble_dis:
                    phy.write_c22(reg_addr, op["data"])
                    if self._am64x_measured:
                        # Measured on an AM2434: a completed write to a present
                        # PHY reads back with ACK = 1.
                        ua |= _UA_ACK
        else:
            if op["c45"]:
                ack = phy is not None and phy.clause45
                data = phy.read_c45(reg_addr, op["c45_addr"]) if ack else 0xFFFF
            else:
                # The preamble is on the line for reads even with PREAMBLE = 1,
                # so a PHY without preamble suppression answers as well.
                ack = phy is not None and (
                    phy.preamble_suppression
                    or not self._preamble_dis
                    or self._am64x_measured
                )
                data = phy.read_c22(reg_addr) if ack else 0xFFFF
            self._update_alive(phy_addr, ack)
            ua = (ua & ~_UA_DATA_MASK) | (data & _UA_DATA_MASK)
            if ack:
                ua |= _UA_ACK

        self._user_access[ch] = ua
        self._user_int_raw |= 1 << ch

    def _perform_c22_bmsr_read(self, phy_addr: int) -> None:
        phy = self._phys.get(phy_addr)
        ack = phy is not None and (phy.preamble_suppression or not self._preamble_dis)
        data = phy.read_c22(_REG_BMSR) if ack else 0xFFFF
        self._update_alive(phy_addr, ack)
        self._update_link_from_read(phy_addr, ack, data)

    def _update_alive(self, phy_addr: int, ack: bool) -> None:
        bit = 1 << phy_addr
        old_alive = self._alive
        if ack:
            self._alive |= bit
        else:
            self._alive &= ~bit
        if self._state_change_mode and self._alive != old_alive:
            self._link_int_raw |= 1

    def _mlink_selected(self, phy_addr: int) -> int | None:
        if self._state_change_mode:
            return None
        for ch in (0, 1):
            sel = self._user_phy_sel[ch]
            if (sel & _PHYSEL_LINKSEL) and (sel & _PHYSEL_PHYADR_MASK) == phy_addr:
                return ch
        return None

    def _update_link_from_read(self, phy_addr: int, ack: bool, bmsr: int) -> None:
        if self._mlink_selected(phy_addr) is not None:
            return
        new_up = ack and bool(bmsr & _BMSR_LINK_STATUS)
        self._set_link_bit(phy_addr, new_up)

    def _apply_mlink_channel(self, ch: int) -> None:
        if self._state_change_mode:
            return
        sel = self._user_phy_sel[ch]
        if sel & _PHYSEL_LINKSEL:
            self._set_link_bit(sel & _PHYSEL_PHYADR_MASK, self._mlink[ch])

    def _set_link_bit(self, phy_addr: int, up: bool) -> None:
        bit = 1 << phy_addr
        old_link = self._link
        if up:
            self._link |= bit
        else:
            self._link &= ~bit
        if self._link == old_link:
            return
        if self._state_change_mode:
            self._link_int_raw |= 1
        else:
            for ch in (0, 1):
                if (self._user_phy_sel[ch] & _PHYSEL_PHYADR_MASK) == phy_addr:
                    self._link_int_raw |= 1 << ch

    # -- Manual mode helpers ---------------------------------------------

    def _manual_bus_level(self, *, ignore_done: bool = False) -> int:
        if self._manual_oe and not self._manual_pin_out:
            return 0
        for phy in self._phys.values():
            if ignore_done and phy._bb_state == "DONE":
                continue
            if phy.bitbang_drive == 0:
                return 0
        return 1

    def _step_manual_if(self, new_val: int) -> None:
        prev_clk = self._manual_clk
        self._manual_clk = bool(new_val & _MAN_MDCLK_O)
        self._manual_oe = bool(new_val & _MAN_OE)
        self._manual_pin_out = bool(new_val & _MAN_PIN)
        if self._manual_mode and not prev_clk and self._manual_clk:
            for phy in self._phys.values():
                phy.bitbang_release_done()
            bit_in = self._manual_bus_level(ignore_done=True)
            for addr, phy in self._phys.items():
                phy.bitbang_rising_edge(bit_in, addr, early=self._am64x_measured)

    # -- Register read / write -------------------------------------------

    def read32(self, off: int) -> int:
        self.advance_to(self.iep.global_time_units)
        if off == MDIO_VERSION_REG:
            return _VERSION_RESET
        if off == MDIO_CONTROL_REG:
            idle = self._idle or (
                self._enable and self.iep.global_time_units < self._idle_hold_until
            )
            return (
                (_CTRL_IDLE if idle else 0)
                | (_CTRL_ENABLE if self._enable else 0)
                | (_HIGHEST_USER_CHANNEL << _CTRL_HIGHEST_SHIFT)
                | (_CTRL_PREAMBLE if self._preamble_dis else 0)
                | (_CTRL_FAULT if self._fault else 0)
                | (_CTRL_FAULT_DETECT_EN if self._fault_detect_en else 0)
                | (_CTRL_INT_TEST_EN if self._int_test_en else 0)
                | self._clkdiv
            )
        if off == MDIO_ALIVE_REG:
            return self._alive
        if off == MDIO_LINK_REG:
            return self._link
        if off == MDIO_LINK_INT_RAW_REG:
            return self._link_int_raw
        if off == MDIO_LINK_INT_MASKED_REG:
            return self.link_int_masked
        if off in (MDIO_LINK_INT_MASK_SET_REG, MDIO_LINK_INT_MASK_CLEAR_REG):
            return self._link_int_mask
        if off == MDIO_USER_INT_RAW_REG:
            return self._user_int_raw
        if off == MDIO_USER_INT_MASKED_REG:
            return self.user_int_masked
        if off in (MDIO_USER_INT_MASK_SET_REG, MDIO_USER_INT_MASK_CLEAR_REG):
            return self._user_int_mask
        if off == MDIO_MANUAL_IF_REG:
            if self._manual_mode or self._am64x_measured:
                # Bit 0 follows the pad. In automatic mode MDIO is pinmuxed and
                # the line idles high (measured on an AM2434: 1 after reset).
                pin = self._manual_bus_level()
            else:
                pin = int(self._manual_pin_out)
            return (
                (_MAN_MDCLK_O if self._manual_clk else 0)
                | (_MAN_OE if self._manual_oe else 0)
                | (pin & 1)
            )
        if off == MDIO_POLL_REG:
            return (
                (_POLL_MANUALMODE if self._manual_mode else 0)
                | (_POLL_STATECHANGEMODE if self._state_change_mode else 0)
                | self._ipg
            )
        if off == MDIO_POLL_EN_REG:
            return self._poll_en
        if off == MDIO_CLAUS45_REG:
            return self._clause45
        if off == MDIO_USER_ADDR0_REG:
            return self._user_addr[0]
        if off == MDIO_USER_ADDR1_REG:
            return self._user_addr[1]
        if off == MDIO_USER_ACCESS_REG_0:
            return self._user_access[0]
        if off == MDIO_USER_PHY_SEL_REG_0:
            return self._user_phy_sel[0]
        if off == MDIO_USER_ACCESS_REG_1:
            return self._user_access[1]
        if off == MDIO_USER_PHY_SEL_REG_1:
            return self._user_phy_sel[1]
        return 0

    def write32(self, off: int, value: int, *, byte_mask: int = 0xF) -> None:
        self.advance_to(self.iep.global_time_units)
        value &= 0xFFFFFFFF
        bit_mask = sum(0xFF << (8 * k) for k in range(4) if (byte_mask >> k) & 1)
        written = value & bit_mask

        if off == MDIO_CONTROL_REG:
            if byte_mask & 0b0011:
                self._clkdiv = value & _CTRL_CLKDIV_MASK
            if byte_mask & 0b0100:
                self._preamble_dis = bool(value & _CTRL_PREAMBLE)
                if written & _CTRL_FAULT:
                    self._fault = False
                self._fault_detect_en = bool(value & _CTRL_FAULT_DETECT_EN)
                self._int_test_en = bool(value & _CTRL_INT_TEST_EN)
            if byte_mask & 0b1000:
                new_enable = bool(value & _CTRL_ENABLE)
                if new_enable and not self._enable:
                    self._enable = True
                    self._idle = False
                    if self._am64x_measured:
                        if self._active_op is None:
                            self._idle_hold_until = (
                                self.iep.global_time_units
                                + _IDLE_AFTER_ENABLE_CYCLES * self._bus_cycle_units
                            )
                        self._startup_until_units = (
                            self.iep.global_time_units
                            + _START_UP_MDC * (self._clkdiv + 1) * self._bus_cycle_units
                        )
                    if self._active_op is None:
                        self._mdc_phase_units = 0
                        if not self._manual_mode:
                            self._schedule_next()
                elif not new_enable and self._enable:
                    self._enable = False
                    if self._active_op is None:
                        self._idle = True
                        self._mdc_phase_units = 0
                self._update_needs_sync()

        elif off == MDIO_ALIVE_REG:
            self._alive &= ~written

        elif off == MDIO_LINK_INT_RAW_REG:
            bits = written & 0x3
            if self._int_test_en:
                self._link_int_raw |= bits
            else:
                self._link_int_raw &= ~bits
                self._link_int_forced &= ~bits

        elif off == MDIO_LINK_INT_MASKED_REG:
            bits = written & 0x3
            if self._int_test_en:
                self._link_int_forced |= bits
            else:
                self._link_int_raw &= ~bits
                self._link_int_forced &= ~bits

        elif off == MDIO_LINK_INT_MASK_SET_REG:
            self._link_int_mask |= written & 0x1

        elif off == MDIO_LINK_INT_MASK_CLEAR_REG:
            self._link_int_mask &= ~(written & 0x1)

        elif off == MDIO_USER_INT_RAW_REG:
            bits = written & 0x3
            if self._int_test_en:
                self._user_int_raw |= bits
            else:
                self._user_int_raw &= ~bits
                self._user_int_forced &= ~bits

        elif off == MDIO_USER_INT_MASKED_REG:
            bits = written & 0x3
            if self._int_test_en:
                self._user_int_forced |= bits
            else:
                self._user_int_raw &= ~bits
                self._user_int_forced &= ~bits

        elif off == MDIO_USER_INT_MASK_SET_REG:
            self._user_int_mask |= written & 0x3

        elif off == MDIO_USER_INT_MASK_CLEAR_REG:
            self._user_int_mask &= ~(written & 0x3)

        elif off == MDIO_MANUAL_IF_REG:
            if byte_mask & 0b0001:
                self._step_manual_if(value & 0x7)

        elif off == MDIO_POLL_REG:
            if byte_mask & 0b0001:
                self._ipg = value & _POLL_IPG_MASK
            if byte_mask & 0b1000:
                self._manual_mode = bool(value & _POLL_MANUALMODE)
                self._state_change_mode = bool(value & _POLL_STATECHANGEMODE)
                if self._enable and not self._manual_mode and self._active_op is None:
                    self._schedule_next()

        elif off == MDIO_POLL_EN_REG:
            self._poll_en = (self._poll_en & ~bit_mask) | written
            if self._enable and not self._manual_mode and self._active_op is None:
                self._schedule_next()

        elif off == MDIO_CLAUS45_REG:
            self._clause45 = (self._clause45 & ~bit_mask) | written

        elif off == MDIO_USER_ADDR0_REG:
            self._user_addr[0] = ((self._user_addr[0] & ~bit_mask) | written) & 0xFFFF

        elif off == MDIO_USER_ADDR1_REG:
            self._user_addr[1] = ((self._user_addr[1] & ~bit_mask) | written) & 0xFFFF

        elif off in (MDIO_USER_ACCESS_REG_0, MDIO_USER_ACCESS_REG_1):
            ch = 0 if off == MDIO_USER_ACCESS_REG_0 else 1
            if self._user_access[ch] & _UA_GO:
                return  # Writes blocked while GO == 1 (Table 14-11287)
            rw_mask = bit_mask & 0x63FFFFFF  # WRITE, ACK, REGADR, PHYADR, DATA
            cur = self._user_access[ch]
            updated = (cur & ~rw_mask) | (written & rw_mask)
            # GO is R/W1S and writeable only when MDIO state machine is enabled
            # (TRM). Measured on an AM2434: GO written with ENABLE = 0 reads
            # back as 1 and stays pending.
            if (self._enable or self._am64x_measured) and (written & _UA_GO):
                updated |= _UA_GO
            self._user_access[ch] = updated
            if self._enable and not self._manual_mode and self._active_op is None:
                self._schedule_next()

        elif off in (MDIO_USER_PHY_SEL_REG_0, MDIO_USER_PHY_SEL_REG_1):
            ch = 0 if off == MDIO_USER_PHY_SEL_REG_0 else 1
            if byte_mask & 0b0001:
                self._user_phy_sel[ch] = value & (_PHYSEL_LINKSEL | _PHYSEL_LINKINT_EN | _PHYSEL_PHYADR_MASK)
                self._apply_mlink_channel(ch)

        self._refresh_interrupts()

    def read(self, off: int, length: int) -> bytes:
        return bytes(
            (self.read32((off + i) & ~3) >> (((off + i) & 3) * 8)) & 0xFF
            for i in range(length)
        )

    def write(self, off: int, data: bytes) -> None:
        words: dict[int, dict[int, int]] = {}
        for i, b in enumerate(data):
            words.setdefault((off + i) & ~3, {})[(off + i) & 3] = b
        for w, parts in words.items():
            cur = self.read32(w)
            byte_mask = sum(1 << k for k in parts)
            merged = sum(parts.get(k, (cur >> (8 * k)) & 0xFF) << (8 * k) for k in range(4))
            self.write32(w, merged, byte_mask=byte_mask)

    # -- Snapshot / restore for step-back --------------------------------

    def snapshot(self) -> dict:
        return {
            "idle": self._idle,
            "idle_hold_until": self._idle_hold_until,
            "startup_until": self._startup_until_units,
            "enable": self._enable,
            "preamble_dis": self._preamble_dis,
            "fault": self._fault,
            "fault_detect_en": self._fault_detect_en,
            "int_test_en": self._int_test_en,
            "clkdiv": self._clkdiv,
            "alive": self._alive,
            "link": self._link,
            "link_int_raw": self._link_int_raw,
            "link_int_mask": self._link_int_mask,
            "link_int_forced": self._link_int_forced,
            "user_int_raw": self._user_int_raw,
            "user_int_mask": self._user_int_mask,
            "user_int_forced": self._user_int_forced,
            "last_linkint": self._last_linkint,
            "last_userint": self._last_userint,
            "manual_clk": self._manual_clk,
            "manual_oe": self._manual_oe,
            "manual_pin_out": self._manual_pin_out,
            "manual_mode": self._manual_mode,
            "state_change_mode": self._state_change_mode,
            "ipg": self._ipg,
            "poll_en": self._poll_en,
            "clause45": self._clause45,
            "user_addr": list(self._user_addr),
            "user_access": list(self._user_access),
            "user_phy_sel": list(self._user_phy_sel),
            "mlink": list(self._mlink),
            "last_time_units": self._last_time_units,
            "mdc_phase_units": self._mdc_phase_units,
            "last_user_ch": self._last_user_ch,
            "last_poll_phy": self._last_poll_phy,
            "ipg_remaining": self._ipg_remaining,
            "active_op": dict(self._active_op) if self._active_op is not None else None,
            "phys": {addr: phy.snapshot() for addr, phy in self._phys.items()},
        }

    def restore(self, snap: dict) -> None:
        self._idle = snap["idle"]
        self._idle_hold_until = snap.get("idle_hold_until", 0)
        self._startup_until_units = snap.get("startup_until", 0)
        self._enable = snap["enable"]
        self._preamble_dis = snap["preamble_dis"]
        self._fault = snap["fault"]
        self._fault_detect_en = snap["fault_detect_en"]
        self._int_test_en = snap["int_test_en"]
        self._clkdiv = snap["clkdiv"]
        self._alive = snap["alive"]
        self._link = snap["link"]
        self._link_int_raw = snap["link_int_raw"]
        self._link_int_mask = snap["link_int_mask"]
        self._link_int_forced = snap["link_int_forced"]
        self._user_int_raw = snap["user_int_raw"]
        self._user_int_mask = snap["user_int_mask"]
        self._user_int_forced = snap["user_int_forced"]
        self._last_linkint = snap["last_linkint"]
        self._last_userint = snap["last_userint"]
        self._manual_clk = snap["manual_clk"]
        self._manual_oe = snap["manual_oe"]
        self._manual_pin_out = snap["manual_pin_out"]
        self._manual_mode = snap["manual_mode"]
        self._state_change_mode = snap["state_change_mode"]
        self._ipg = snap["ipg"]
        self._poll_en = snap["poll_en"]
        self._clause45 = snap["clause45"]
        self._user_addr = list(snap["user_addr"])
        self._user_access = list(snap["user_access"])
        self._user_phy_sel = list(snap["user_phy_sel"])
        self._mlink = list(snap["mlink"])
        self._last_time_units = snap["last_time_units"]
        self._mdc_phase_units = snap["mdc_phase_units"]
        self._last_user_ch = snap["last_user_ch"]
        self._last_poll_phy = snap["last_poll_phy"]
        self._ipg_remaining = snap["ipg_remaining"]
        self._active_op = dict(snap["active_op"]) if snap["active_op"] is not None else None
        for addr, phy_snap in snap["phys"].items():
            if addr in self._phys:
                self._phys[addr].restore(phy_snap)
        self._update_needs_sync()

    def get_state(self) -> dict:
        self.advance_to(self.iep.global_time_units)
        return {
            "enabled": self._enable,
            "idle": self._idle,
            "alive": self._alive,
            "link": self._link,
            "link_int_raw": self._link_int_raw,
            "link_int_masked": self.link_int_masked,
            "user_int_raw": self._user_int_raw,
            "user_int_masked": self.user_int_masked,
            "manual_mode": self._manual_mode,
            "state_change_mode": self._state_change_mode,
            "phys": sorted(self._phys),
        }
