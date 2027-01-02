"""ICSS MII MDIO module tests (SPRUIM2J 6.4.12, SPRUJB6B 7.3.11).

Register offsets, field positions, reset values and frame cycle counts are
computed directly from the TRM tables and IEEE 802.3 Clause 22 / Clause 45
frame formats rather than imported from the model.

Expected transaction times are hand-calculated from:
  MDCLK period = (CLKDIV + 1) / pru_clock_hz
  Clause 22 frame (PREAMBLE=0): 32 + 2 + 2 + 5 + 5 + 2 + 16 = 64 MDCLK cycles
  Clause 22 frame (PREAMBLE=1):  0 + 2 + 2 + 5 + 5 + 2 + 16 = 32 MDCLK cycles (AM243x user-access reads: 64, measured)
  Clause 45 operation (addr + data): 64 + 64 = 128 MDCLK cycles
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.device_capabilities import get_device_capabilities   # noqa: E402
from perif.mdio import MdioPhy                               # noqa: E402
from simulator import Simulator                              # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_AM243X = os.path.join(REPO_ROOT, "config", "memory_am243x.cfg")
CFG_AM261X = os.path.join(REPO_ROOT, "config", "memory_am261x.cfg")
CFG_AM263X = os.path.join(REPO_ROOT, "config", "memory_am263x.cfg")
CFG_AM62X = os.path.join(REPO_ROOT, "config", "memory_am62x.cfg")

MDIO_BASE = 0x00032400

# TRM Table 6-154 / Table 14-11230 register offsets
OFF_VERSION = 0x00
OFF_CONTROL = 0x04
OFF_ALIVE = 0x08
OFF_LINK = 0x0C
OFF_LINK_INT_RAW = 0x10
OFF_LINK_INT_MASKED = 0x14
OFF_LINK_INT_MASK_SET = 0x18
OFF_LINK_INT_MASK_CLR = 0x1C
OFF_USER_INT_RAW = 0x20
OFF_USER_INT_MASKED = 0x24
OFF_USER_INT_MASK_SET = 0x28
OFF_USER_INT_MASK_CLR = 0x2C
OFF_MANUAL_IF = 0x30
OFF_POLL = 0x34
OFF_POLL_EN = 0x38
OFF_CLAUS45 = 0x3C
OFF_USER_ADDR0 = 0x40
OFF_USER_ADDR1 = 0x44
OFF_USER_ACCESS0 = 0x80
OFF_USER_PHY_SEL0 = 0x84
OFF_USER_ACCESS1 = 0x88
OFF_USER_PHY_SEL1 = 0x8C

# MDIO_CONTROL_REG bits
CTRL_IDLE = 1 << 31
CTRL_ENABLE = 1 << 30
CTRL_PREAMBLE = 1 << 20
CTRL_FAULT = 1 << 19
CTRL_FAULT_DETECT_EN = 1 << 18
CTRL_INT_TEST_EN = 1 << 17

# MDIO_USER_ACCESS_REG_j bits
UA_GO = 1 << 31
UA_WRITE = 1 << 30
UA_ACK = 1 << 29

# MDIO_POLL_REG bits
POLL_MANUALMODE = 1 << 31
POLL_STATECHANGEMODE = 1 << 30

# MDIO_MANUAL_IF_REG bits
MAN_MDCLK_O = 1 << 2
MAN_OE = 1 << 1
MAN_PIN = 1 << 0

# MDIO_USER_PHY_SEL_REG_j bits
PHYSEL_LINKSEL = 1 << 7
PHYSEL_LINKINT_EN = 1 << 6


def _rd32(sim: Simulator, off: int) -> int:
    return int.from_bytes(sim.memory_read(MDIO_BASE + off, 4), "little")


def _wr32(sim: Simulator, off: int, val: int) -> None:
    sim.memory.write(MDIO_BASE + off, (val & 0xFFFFFFFF).to_bytes(4, "little"))


def _skip_startup(sim: Simulator) -> None:
    """End the AM64x / AM243x start-up after ENABLE (33 MDC with no frame) at once.

    Most tests here check frame lengths and register rules, not the start-up;
    the tests near the end of this file cover the start-up itself. No effect on
    AM261x / AM263x, which have none.
    """
    sim.mdio._startup_until_units = 0


def _ua_word(phy: int, reg: int, data: int = 0, *, write: bool = False, go: bool = True) -> int:
    return (
        (UA_GO if go else 0)
        | (UA_WRITE if write else 0)
        | ((reg & 0x1F) << 21)
        | ((phy & 0x1F) << 16)
        | (data & 0xFFFF)
    )


def _run_asm(sim: Simulator, src: str, core: str = "pru0", max_steps: int = 100_000) -> list[int]:
    assert sim.load(core, src) == []
    sim.cores[core].run(max_steps=max_steps)
    assert sim.cores[core].halted
    assert sim.cores[core].fault is None
    return sim.registers(core)


def _advance_cycles(sim: Simulator, n: int) -> None:
    """Advance PRU0 by at least *n* core cycles using a small PRU loop."""
    sim.cores["pru0"].reset()
    # ldi32 (2) + sub/qbne loop (2 * iters) + halt (1)
    iters = max(1, (n - 2) // 2)
    src = f"ldi32 r28, {iters}\n_wait:\nsub r28, r28, 1\nqbne _wait, r28, 0\nhalt\n"
    _run_asm(sim, src, max_steps=max(10_000, iters * 3 + 100))


# ---------------------------------------------------------------------------
# Target capabilities & reset state
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("target,expected", [
    ("am243x", True),
    ("am64x", True),
    ("am261x", True),
    ("am263x", True),
    ("am62x", False),
])
def test_target_mdio_capability(target, expected):
    assert get_device_capabilities(target).mdio is expected


@pytest.mark.parametrize("cfg", [CFG_AM243X, CFG_AM261X, CFG_AM263X])
def test_reset_values_across_targets(cfg):
    sim = Simulator(cfg)
    assert sim.cores["pru0"].constant_table.resolve(21) == MDIO_BASE
    assert _rd32(sim, OFF_VERSION) == 0x00070107
    assert _rd32(sim, OFF_CONTROL) == 0x810000FF
    assert _rd32(sim, OFF_ALIVE) == 0
    assert _rd32(sim, OFF_LINK) == 0
    assert _rd32(sim, OFF_LINK_INT_RAW) == 0
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 0
    assert _rd32(sim, OFF_LINK_INT_MASK_SET) == 0
    assert _rd32(sim, OFF_LINK_INT_MASK_CLR) == 0
    assert _rd32(sim, OFF_USER_INT_RAW) == 0
    assert _rd32(sim, OFF_USER_INT_MASKED) == 0
    assert _rd32(sim, OFF_USER_INT_MASK_SET) == 0
    assert _rd32(sim, OFF_USER_INT_MASK_CLR) == 0
    # In automatic mode the AM243x reads the idle-high pad in bit 0 (measured);
    # the AM261x / AM263x keep the TRM reset value until measured.
    assert _rd32(sim, OFF_MANUAL_IF) == (1 if cfg == CFG_AM243X else 0)
    assert _rd32(sim, OFF_POLL) == 0
    assert _rd32(sim, OFF_POLL_EN) == 0xFFFFFFFF
    assert _rd32(sim, OFF_CLAUS45) == 0
    assert _rd32(sim, OFF_USER_ADDR0) == 0
    assert _rd32(sim, OFF_USER_ADDR1) == 0
    assert _rd32(sim, OFF_USER_ACCESS0) == 0
    assert _rd32(sim, OFF_USER_PHY_SEL0) == 0
    assert _rd32(sim, OFF_USER_ACCESS1) == 0
    assert _rd32(sim, OFF_USER_PHY_SEL1) == 0
    # Reserved space reads zero
    assert _rd32(sim, 0x48) == 0
    assert _rd32(sim, 0x90) == 0


def test_am62x_has_no_mdio_region():
    sim = Simulator(CFG_AM62X)
    assert not hasattr(sim, "mdio")
    with pytest.raises(ValueError, match="No memory region"):
        sim.memory_read(MDIO_BASE, 4)


def test_hard_reset_restores_mdio_state():
    sim = Simulator(CFG_AM243X)
    phy = sim.attach_phy(1, MdioPhy(phy_id=0x2000A231, link_up=True))
    _wr32(sim, OFF_POLL_EN, 0x00000002)
    _wr32(sim, OFF_CLAUS45, 0x00000004)
    _wr32(sim, OFF_USER_ADDR0, 0x1234)
    _wr32(sim, OFF_USER_INT_MASK_SET, 0x3)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2))
    # Advance enough cycles for poll (256) + access (256) = 512 cycles
    _advance_cycles(sim, 520)
    assert _rd32(sim, OFF_ALIVE) & (1 << 1)
    assert _rd32(sim, OFF_USER_INT_RAW) & 1

    sim.hard_reset()
    assert _rd32(sim, OFF_CONTROL) == 0x810000FF
    assert _rd32(sim, OFF_ALIVE) == 0
    assert _rd32(sim, OFF_LINK) == 0
    assert _rd32(sim, OFF_USER_INT_RAW) == 0
    assert _rd32(sim, OFF_USER_INT_MASK_SET) == 0
    assert _rd32(sim, OFF_POLL_EN) == 0xFFFFFFFF
    assert _rd32(sim, OFF_CLAUS45) == 0
    assert _rd32(sim, OFF_USER_ADDR0) == 0
    assert _rd32(sim, OFF_USER_ACCESS0) == 0
    # Attached PHY remains wired after hard_reset
    assert sim.mdio.phy(1) is phy


# ---------------------------------------------------------------------------
# Register rules: RO, W1C, W1S, GO guards, ENABLE -> IDLE
# ---------------------------------------------------------------------------

def test_register_write_guards_and_w1c_rules():
    # TRM behaviour; the AM243x differs in one place (GO while ENABLE = 0), see
    # test_go_written_while_disabled_stays_pending_on_am243x.
    sim = Simulator(CFG_AM261X)
    # VERSION is read-only
    _wr32(sim, OFF_VERSION, 0x12345678)
    assert _rd32(sim, OFF_VERSION) == 0x00070107

    # HIGHEST_USER_CHANNEL=1 and IDLE=1 are read-only
    _wr32(sim, OFF_CONTROL, 0x00000005)
    assert (_rd32(sim, OFF_CONTROL) >> 24) & 0x1F == 1
    assert _rd32(sim, OFF_CONTROL) & CTRL_IDLE

    # GO cannot be set while ENABLE == 0
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2, go=True))
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0

    # Enable MDIO with POLL_EN=0 and start a transaction
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 7)
    _skip_startup(sim)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2, go=True))
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO

    # Writes to USER_ACCESS_0 are blocked while GO == 1
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(5, 9, 0xBEEF, write=True, go=False))
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert ua & UA_GO
    assert ((ua >> 16) & 0x1F) == 1
    assert ((ua >> 21) & 0x1F) == 2

    # Disabling ENABLE mid-transaction lets current transaction finish before IDLE=1
    _wr32(sim, OFF_CONTROL, 7)  # ENABLE=0
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    # 64 * 8 = 512 cycles total; step 511 cycles -> still active
    _run_asm(sim, "ldi32 r28, 254\nw:\nsub r28, r28, 1\nqbne w, r28, 0\nhalt")
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    # Two more cycles -> finishes and sets IDLE=1
    sim.cores["pru0"].reset()
    _run_asm(sim, "nop\nhalt")
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0
    assert _rd32(sim, OFF_CONTROL) & CTRL_IDLE


@pytest.mark.parametrize("cfg,lead_in_cycles", [(CFG_AM261X, 0), (CFG_AM243X, 2)])
def test_clkdiv_zero_stalls_mdclk(cfg, lead_in_cycles):
    sim = Simulator(cfg)
    sim.attach_phy(0, MdioPhy(phy_id=0x11112222))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 0)  # CLKDIV = 0 disables MDCLK
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(0, 2))
    _advance_cycles(sim, 1000)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO

    # Setting CLKDIV = 1 lets it complete in 64 * 2 = 128 cycles (plus the
    # one-MDC lead-in of an AM243x read)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    _advance_cycles(sim, 128 + lead_in_cycles)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0
    assert ua & UA_ACK
    assert (ua & 0xFFFF) == 0x1111


def test_int_test_enable_and_w1c():
    sim = Simulator(CFG_AM243X)
    events = []
    sim.mdio.on_interrupt = lambda kind, ch, level: events.append((kind, ch, level))

    # Enable user int 0 and link int 0 (normal mode)
    _wr32(sim, OFF_USER_INT_MASK_SET, 0x1)
    _wr32(sim, OFF_USER_PHY_SEL0, PHYSEL_LINKINT_EN | 1)
    # Normal W1C on 0 has no effect; INT_TEST_ENABLE=0 cannot set bits
    _wr32(sim, OFF_USER_INT_RAW, 0x1)
    assert _rd32(sim, OFF_USER_INT_RAW) == 0

    # Turn on INT_TEST_ENABLE and set raw bits
    _wr32(sim, OFF_CONTROL, CTRL_INT_TEST_EN | 0xFF)
    _wr32(sim, OFF_USER_INT_RAW, 0x3)
    _wr32(sim, OFF_LINK_INT_RAW, 0x1)
    assert _rd32(sim, OFF_USER_INT_RAW) == 0x3
    assert _rd32(sim, OFF_USER_INT_MASKED) == 0x1
    assert _rd32(sim, OFF_LINK_INT_RAW) == 0x1
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 0x1
    assert ("user", 0, True) in events
    assert ("link", 0, True) in events

    # Turn off INT_TEST_ENABLE and clear via MASKED (clears both MASKED and RAW)
    _wr32(sim, OFF_CONTROL, 0xFF)
    _wr32(sim, OFF_USER_INT_MASKED, 0x1)
    assert _rd32(sim, OFF_USER_INT_RAW) == 0x2  # bit 1 untouched
    assert _rd32(sim, OFF_USER_INT_MASKED) == 0
    _wr32(sim, OFF_LINK_INT_RAW, 0x1)
    assert _rd32(sim, OFF_LINK_INT_RAW) == 0
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 0


# ---------------------------------------------------------------------------
# Hand-calculated transaction timing & elapsed-time advancement
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cfg,lead_in", [(CFG_AM261X, 0), (CFG_AM243X, 4)])
def test_clause22_frame_time_hand_calculation_and_preamble_disable(cfg, lead_in):
    # CLKDIV = 3 -> MDCLK = core clock / 4 (4 PRU cycles / MDC).
    # Clause 22 read with PREAMBLE=0: 64 MDC cycles = 256 PRU cycles; on the
    # AM243x one more MDC (4 cycles) in front of the frame, measured on an AM2434.
    sim = Simulator(cfg)
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))

    src_with_pre = """
        ldi32 r0, 0x00000000
        sbco  &r0, c21, 0x38, 4     ; POLL_EN = 0
        ldi32 r0, 0x40000003
        sbco  &r0, c21, 0x04, 4     ; ENABLE=1, PREAMBLE=0, CLKDIV=3
        ldi32 r0, 0x80420000
        sbco  &r0, c21, 0x80, 4     ; GO=1, PHY=2, REG=2 (PHYIDR1)
    poll_loop:
        lbco  &r1, c21, 0x80, 4
        qbbs  poll_loop, r1, 31
        lbco  &r2, c21, 0x80, 4
        halt
    """
    regs = _run_asm(sim, src_with_pre)
    assert (regs[2] & 0xFFFF) == 0xABCD
    assert regs[2] & UA_ACK

    # Exact cycle boundary check:
    # ldi32 (1) + sbco (2): USER_ACCESS write executes at C=1, ends at C=3.
    # 253 NOPs end at C=256 (elapsed from C=1 is 255 < 256 -> GO=1).
    # Next lbco reads at C=259 (elapsed is 258 >= 256 -> GO=0, ACK=1).
    sim2 = Simulator(cfg)
    sim2.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim2, OFF_POLL_EN, 0)
    _wr32(sim2, OFF_CONTROL, CTRL_ENABLE | 3)  # CLKDIV=3 -> 4 cycles/MDC
    _skip_startup(sim2)
    asm_boundary = (
        "ldi32 r0, 0x80420000\n"
        "sbco &r0, c21, 0x80, 4\n"
        + "nop\n" * (253 + lead_in)
        + "lbco &r1, c21, 0x80, 4\n"
        + "lbco &r2, c21, 0x80, 4\n"
        + "halt\n"
    )
    regs2 = _run_asm(sim2, asm_boundary)
    assert (regs2[1] & UA_GO) != 0, "At 255 PRU cycles (< 64*4=256), GO must still be 1"
    assert (regs2[2] & UA_GO) == 0, "At >= 256 PRU cycles, GO must be 0"
    assert (regs2[2] & UA_ACK) != 0
    assert (regs2[2] & 0xFFFF) == 0xABCD


def _preamble_read_done(cfg, cycles):
    """Start a PHYIDR1 read with PREAMBLE=1 (CLKDIV=3, 4 PRU cycles per MDC); return
    USER_ACCESS0 after `cycles` PRU cycles."""
    sim = Simulator(cfg)
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | CTRL_PREAMBLE | 3)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    _advance_cycles(sim, cycles)
    return _rd32(sim, OFF_USER_ACCESS0)


def test_read_with_preamble_set_takes_the_full_frame_on_am243x():
    # Measured on an AM2434: with PREAMBLE=1 a read still sends the 32 preamble
    # ones and takes as long as with PREAMBLE=0 (64 MDC = 256 PRU cycles here).
    assert _preamble_read_done(CFG_AM243X, 200) & UA_GO
    ua = _preamble_read_done(CFG_AM243X, 262)
    assert (ua & UA_GO) == 0 and ua & UA_ACK


def test_read_with_preamble_set_stays_short_on_am261x():
    # No board measurement for the AM261x ICSSM controller: TRM-based 32 MDC.
    assert _preamble_read_done(CFG_AM261X, 100) & UA_GO
    ua = _preamble_read_done(CFG_AM261X, 140)
    assert (ua & UA_GO) == 0 and ua & UA_ACK


def test_read_with_preamble_set_is_answered_by_phy_without_suppression_on_am243x():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(1, MdioPhy(phy_id=0x12345678, preamble_suppression=False))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | CTRL_PREAMBLE | 1)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2))
    _advance_cycles(sim, 140)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0 and ua & UA_ACK
    assert ua & 0xFFFF == 0x1234


def test_manual_if_bit0_reads_idle_high_in_automatic_mode_on_am243x():
    # Measured on an AM2434: after reset, automatic mode, MANUAL_IF reads 0x1.
    sim = Simulator(CFG_AM243X)
    assert _rd32(sim, OFF_MANUAL_IF) == 1
    sim.hard_reset()
    assert _rd32(sim, OFF_MANUAL_IF) == 1
    # Driving the line low with OE still shows on the pad.
    _wr32(sim, OFF_MANUAL_IF, MAN_OE)
    assert _rd32(sim, OFF_MANUAL_IF) == MAN_OE


def test_manual_if_bit0_reset_value_unchanged_on_am261x():
    sim = Simulator(CFG_AM261X)
    assert _rd32(sim, OFF_MANUAL_IF) == 0


@pytest.mark.parametrize("cfg,lead_in_nops", [(CFG_AM261X, 0), (CFG_AM243X, 3)])
def test_transaction_advances_by_simulated_time_not_instruction_count(cfg, lead_in_nops):
    # Compare executing NOPs (1 cycle/instr) vs LBCO from MS_RAM (many stall cycles/instr).
    # With MS_RAM stalls, far fewer instructions are needed to complete the same MDIO transaction!
    # The AM243x read takes one MDC (4 cycles) longer, so 3 NOPs go in front of the last read.
    sim = Simulator(cfg)
    sim.attach_phy(0, MdioPhy(phy_id=0x12345678))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)  # 64 * 4 = 256 cycles
    _skip_startup(sim)

    # MS_RAM read_latency=20 -> 4B LBBO takes 1 + 20 = 21 cycles per instruction!
    # 12 LBBOs = 252 cycles + SBCO(2) + LDI32(1) -> elapsed >= 256 in only 15 instructions!
    asm_msram = (
        "ldi32 r10, 0x70000000\n"
        "ldi32 r0, 0x80400000\n"      # PHY=0, REG=2 (PHYIDR1)
        "sbco &r0, c21, 0x80, 4\n"    # writes at C=2, ends at C=4
        + "lbbo &r5, r10, 0, 4\n" * 12  # 12 * 21 = 252 cycles -> ends at C=256 (elapsed=254 < 256)
        + "lbco &r1, c21, 0x80, 4\n"  # reads at C=256 (elapsed=254 -> GO=1!), ends at C=259
        + "nop\n" * lead_in_nops
        + "lbco &r2, c21, 0x80, 4\n"  # reads at C=259 (elapsed=257 >= 256 -> GO=0!)
        + "halt\n"
    )
    regs = _run_asm(sim, asm_msram)
    assert sim.cores["pru0"].counters.instruction_count < 30
    assert (regs[1] & UA_GO) != 0
    assert (regs[2] & UA_GO) == 0
    assert (regs[2] & 0xFFFF) == 0x1234


# ---------------------------------------------------------------------------
# Arbitration between USER_ACCESS_0, USER_ACCESS_1, and Polling
# ---------------------------------------------------------------------------

def test_user_channel_round_robin_and_poll_order():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(1, MdioPhy(phy_id=0x11110001))
    sim.attach_phy(2, MdioPhy(phy_id=0x22220002))
    _wr32(sim, OFF_POLL_EN, (1 << 1) | (1 << 2))
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 128 cycles/frame
    _skip_startup(sim)

    # Step 10 cycles so poll of PHY 1 is in progress (started at t=0, needs 128 cycles)
    _run_asm(sim, "nop\n" * 9 + "halt")
    assert _rd32(sim, OFF_ALIVE) == 0

    # Queue both USER_ACCESS_0 (PHY 2 reg 2) and USER_ACCESS_1 (PHY 1 reg 3)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    _wr32(sim, OFF_USER_ACCESS1, _ua_word(1, 3))

    # At 128 cycles total from start: poll of PHY 1 finishes -> ALIVE[1] set, UA0 starts
    _advance_cycles(sim, 120)
    assert (_rd32(sim, OFF_ALIVE) & (1 << 1)) != 0
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) != 0
    assert (_rd32(sim, OFF_USER_ACCESS1) & UA_GO) != 0

    # After 128 more cycles: UA0 completes (round-robin picks 0 first), UA1 starts
    _advance_cycles(sim, 128)
    ua0 = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua0 & UA_GO) == 0 and (ua0 & 0xFFFF) == 0x2222
    assert (_rd32(sim, OFF_USER_ACCESS1) & UA_GO) != 0

    # After 128 more cycles: UA1 completes
    _advance_cycles(sim, 128)
    ua1 = _rd32(sim, OFF_USER_ACCESS1)
    assert (ua1 & UA_GO) == 0 and (ua1 & 0xFFFF) == 0x0001


# ---------------------------------------------------------------------------
# PHY Model: BMSR latched-low, scheduled link/speed, Clause 45
# ---------------------------------------------------------------------------

def test_phy_bmsr_latched_low_link_status():
    phy = MdioPhy(link_up=True)
    # Initial read: link up (bit 2 = 1)
    assert (phy.read_c22(1) & 0x0004) == 0x0004

    # Momentary drop then recovery
    phy.set_link(False)
    phy.set_link(True)

    # First read after drop MUST still report link down (bit 2 = 0)
    assert (phy.read_c22(1) & 0x0004) == 0
    # Second read clears latch and reports link up (bit 2 = 1)
    assert (phy.read_c22(1) & 0x0004) == 0x0004

    # Down, read (clears latch), up, read -> bit 2 = 1 immediately
    phy.set_link(False)
    assert (phy.read_c22(1) & 0x0004) == 0
    phy.set_link(True)
    assert (phy.read_c22(1) & 0x0004) == 0x0004


def test_phy_no_vendor_specific_registers():
    phy = MdioPhy()
    for reg in range(16, 32):
        phy.write_c22(reg, 0xA55A)
        assert phy.read_c22(reg) == 0


def test_phy_scheduled_link_and_speed_change_with_state_change_mode():
    sim = Simulator(CFG_AM243X)
    phy = sim.attach_phy(3, MdioPhy(link_up=True, speed=1000))
    # Schedule link drop at 2000 ns (400 cycles @ 200 MHz), then recovery at 100M at 6000 ns
    phy.set_link(False, at_ns=2000)
    phy.set_link(True, speed=100, at_ns=6000)

    _wr32(sim, OFF_POLL_EN, 1 << 3)
    _wr32(sim, OFF_POLL, POLL_STATECHANGEMODE)
    _wr32(sim, OFF_LINK_INT_MASK_SET, 1)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)  # 4 cycles/MDC -> 256 cycles/poll = 1280 ns
    _skip_startup(sim)

    # Before 2000 ns: first poll at 1280 ns sees link UP
    _advance_cycles(sim, 260)
    assert _rd32(sim, OFF_LINK) == (1 << 3)
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 1
    _wr32(sim, OFF_LINK_INT_RAW, 1)

    # Advance past 2000 ns + poll time -> LINK[3] drops and State Change interrupt fires
    _advance_cycles(sim, 400)
    assert (_rd32(sim, OFF_LINK) & (1 << 3)) == 0
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1
    _wr32(sim, OFF_LINK_INT_RAW, 1)

    # Advance past 6000 ns + two polls (latched-low BMSR clears on 1st poll, up on 2nd)
    _advance_cycles(sim, 1200)
    assert (_rd32(sim, OFF_LINK) & (1 << 3)) == (1 << 3)
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1
    # Check PHY speed changed to 100M (1000BASE-T status reg 10 == 0)
    assert phy.read_c22(10) == 0


def test_clause45_address_and_data_phase_and_timing():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(4, MdioPhy(clause45=True, clause45_regs={(7, 0x003C): 0x0006}))
    sim.attach_phy(5, MdioPhy(clause45=False))  # Clause-22 only PHY

    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CLAUS45, (1 << 4) | (1 << 5))
    # Even with PREAMBLE=1, Clause 45 MUST take 128 MDC cycles (64 addr + 64 data)!
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | CTRL_PREAMBLE | 1)  # 2 cycles/MDC -> 256 cycles
    _skip_startup(sim)

    _wr32(sim, OFF_USER_ADDR0, 0x003C)
    asm_c45 = (
        "ldi32 r0, 0x80E40000\n"      # GO=1, WRITE=0, MMD=7 (0xE<<20 -> bit23:21=7), PHY=4
        "sbco &r0, c21, 0x80, 4\n"    # writes at C=1, ends at C=3
        + "nop\n" * 253               # ends at C=256 (elapsed=255 < 256)
        + "lbco &r1, c21, 0x80, 4\n"  # reads at C=256 (GO=1!)
        + "lbco &r2, c21, 0x80, 4\n"  # reads at C=259 (GO=0!)
        + "halt\n"
    )
    regs = _run_asm(sim, asm_c45)
    assert (regs[1] & UA_GO) != 0
    assert (regs[2] & UA_GO) == 0
    assert (regs[2] & UA_ACK) != 0
    assert (regs[2] & 0xFFFF) == 0x0006

    # Clause 45 write then read back at new address
    _wr32(sim, OFF_USER_ADDR0, 0x8000)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(4, 3, 0x5A3C, write=True))
    _advance_cycles(sim, 260)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0

    _wr32(sim, OFF_USER_ACCESS0, _ua_word(4, 3, write=False))
    _advance_cycles(sim, 260)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_ACK) != 0
    assert (ua & 0xFFFF) == 0x5A3C

    # Clause 45 read to Clause-22-only PHY 5 -> NACK, 0xFFFF
    _wr32(sim, OFF_USER_ADDR0, 0x0001)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(5, 1, write=False))
    _advance_cycles(sim, 260)
    ua5 = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua5 & UA_ACK) == 0
    assert (ua5 & 0xFFFF) == 0xFFFF


def test_normal_mode_mlink_pin_monitoring():
    sim = Simulator(CFG_AM243X)
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_USER_PHY_SEL0, PHYSEL_LINKSEL | PHYSEL_LINKINT_EN | 7)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)
    _skip_startup(sim)

    sim.mdio.set_mlink(0, True)
    assert (_rd32(sim, OFF_LINK) & (1 << 7)) != 0
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 1

    _wr32(sim, OFF_LINK_INT_RAW, 1)
    sim.mdio.set_mlink(0, False)
    assert (_rd32(sim, OFF_LINK) & (1 << 7)) == 0
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1


# ---------------------------------------------------------------------------
# Step-back / snapshot in ui/server.py
# ---------------------------------------------------------------------------

def test_ui_step_back_restores_mdio_and_phy(monkeypatch):
    import ui.server as srv

    sim = Simulator(CFG_AM243X)
    monkeypatch.setattr(srv, "sim", sim)
    srv._clear_history()
    try:
        phy = sim.attach_phy(1, MdioPhy(phy_id=0x20001234, link_up=True))
        assert sim.load("pru0", (
            "ldi32 r0, 0\n"
            "sbco  &r0, c21, 0x38, 4\n"     # POLL_EN = 0
            "ldi32 r0, 0x40000001\n"
            "sbco  &r0, c21, 0x04, 4\n"     # ENABLE=1, CLKDIV=1
            "ldi32 r0, 0xC0810141\n"        # GO=1, WRITE=1, REG=4 (ANAR), PHY=1, DATA=0x0141
            "sbco  &r0, c21, 0x80, 4\n"
            "loop  end_loop, 250\n"     # 33 MDC start-up + 64 MDC write, 2 cycles per MDC
            "nop\n"
            "end_loop:\n"
            "halt\n"
        )) == []

        while not sim.cores["pru0"].halted:
            srv._record_step("pru0")
            sim.step("pru0")

        assert phy.read_c22(4) == 0x0141
        assert _rd32(sim, OFF_USER_INT_RAW) == 1

        # Step back to the very beginning
        while srv._step_back("pru0"):
            pass

        assert _rd32(sim, OFF_CONTROL) == 0x810000FF
        assert _rd32(sim, OFF_POLL_EN) == 0xFFFFFFFF
        assert _rd32(sim, OFF_USER_ACCESS0) == 0
        assert _rd32(sim, OFF_USER_INT_RAW) == 0
        assert phy.read_c22(4) == 0x01E1
    finally:
        srv._clear_history()


# ---------------------------------------------------------------------------
# Full PRU assembly acceptance test
# ---------------------------------------------------------------------------

def test_firmware_acceptance_user_access_link_drop_and_manual_bitbang():
    """Real PRU assembly exercises:
    1. Enable MDIO (CLKDIV=1) and read PHY 1 ID (PHYIDR1/2) via USER_ACCESS.
    2. Write ANAR (reg 4) = 0x0141 via USER_ACCESS and read it back.
    3. Read empty PHY address 9 -> ACK=0, DATA=0xFFFF.
    4. Poll PHY 1 -> LINK[1]==1; harness drops link at chosen time -> LINK[1]==0
       and MDIO_LINK_INT_RAW[0]==1.
    5. Switch to MANUAL_IF bit-bang mode and read PHY 1 reg 4 -> gets 0x0141.
    """
    sim = Simulator(CFG_AM261X)
    phy = sim.attach_phy(1, MdioPhy(phy_id=0x01410DD1, link_up=True))
    # Drop link at 5000 ns (1125 cycles @ 225 MHz)
    phy.set_link(False, at_ns=5000)

    asm = """
        ; r11..r18 = results
        ; 1. Disable polling of all except PHY 1 (0x00000002), monitor PHY 1 on sel0
        ldi32 r0, 0x00000002
        sbco  &r0, c21, 0x38, 4         ; POLL_EN = bit 1
        ldi32 r0, 0x00000041            ; LINKINT_ENABLE=1, PHYADR_MON=1
        sbco  &r0, c21, 0x84, 4         ; USER_PHY_SEL_0
        ldi32 r0, 0x40000001            ; ENABLE=1, CLKDIV=1
        sbco  &r0, c21, 0x04, 4         ; CONTROL

        ; Wait until PHY 1 link is observed UP in MDIO_LINK (bit 1)
    wait_link_up:
        lbco  &r0, c21, 0x0C, 4
        qbbc  wait_link_up, r0, 1
        ; Clear initial 0->1 link-change raw interrupt
        ldi   r0, 1
        sbco  &r0, c21, 0x10, 4         ; LINK_INT_RAW W1C

        ; Read PHY 1 PHYIDR1 (reg 2) -> r11
        ldi32 r0, 0x80410000            ; GO=1, WRITE=0, REG=2, PHY=1
        sbco  &r0, c21, 0x80, 4
    w_id1:
        lbco  &r11, c21, 0x80, 4
        qbbs  w_id1, r11, 31

        ; Read PHY 1 PHYIDR2 (reg 3) -> r12
        ldi32 r0, 0x80610000            ; GO=1, WRITE=0, REG=3, PHY=1
        sbco  &r0, c21, 0x80, 4
    w_id2:
        lbco  &r12, c21, 0x80, 4
        qbbs  w_id2, r12, 31

        ; Write PHY 1 ANAR (reg 4) = 0x0141
        ldi32 r0, 0xC0810141            ; GO=1, WRITE=1, REG=4, PHY=1, DATA=0x0141
        sbco  &r0, c21, 0x80, 4
    w_wr4:
        lbco  &r0, c21, 0x80, 4
        qbbs  w_wr4, r0, 31

        ; Read back PHY 1 ANAR (reg 4) -> r13
        ldi32 r0, 0x80810000            ; GO=1, WRITE=0, REG=4, PHY=1
        sbco  &r0, c21, 0x80, 4
    w_rd4:
        lbco  &r13, c21, 0x80, 4
        qbbs  w_rd4, r13, 31

        ; Read empty PHY address 9 reg 2 -> r14 (ACK=0, DATA=0xFFFF)
        ldi32 r0, 0x80490000            ; GO=1, WRITE=0, REG=2, PHY=9
        sbco  &r0, c21, 0x80, 4
    w_empty:
        lbco  &r14, c21, 0x80, 4
        qbbs  w_empty, r14, 31

        ; 4. Wait until scheduled link drop is seen in MDIO_LINK_INT_RAW[0] and LINK[1]==0
    wait_link_down:
        lbco  &r15, c21, 0x10, 4        ; LINK_INT_RAW
        qbbc  wait_link_down, r15, 0
        lbco  &r16, c21, 0x0C, 4        ; MDIO_LINK

        ; 5. Switch to MANUALMODE=1 and bit-bang read of PHY 1 reg 4 -> r17
        ldi32 r0, 0x80000000            ; MANUALMODE=1
        sbco  &r0, c21, 0x34, 4         ; MDIO_POLL_REG

        ; Send 32 preamble 1s (OE=1, PIN=1)
        ldi   r2, 32
    bb_pre:
        ldi   r0, 0x3                   ; MDCLK=0, OE=1, PIN=1
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x7                   ; MDCLK=1, OE=1, PIN=1
        sbco  &r0, c21, 0x30, 4
        sub   r2, r2, 1
        qbne  bb_pre, r2, 0

        ; Send 14-bit header: ST(01) OP(10) PHY(00001) REG(00100) = 01_10_00001_00100 = 0x1824
        ldi32 r3, 0x1824
        ldi   r2, 14
    bb_hdr:
        sub   r2, r2, 1
        lsr   r4, r3, r2
        and   r4, r4, 1
        or    r0, r4, 0x2               ; OE=1, MDCLK=0
        sbco  &r0, c21, 0x30, 4
        or    r0, r0, 0x4               ; MDCLK=1
        sbco  &r0, c21, 0x30, 4
        qbne  bb_hdr, r2, 0

        ; Turnaround Z0 (2 clocks, OE=0); capture TA1 in r18
        ldi   r0, 0x0                   ; OE=0, MDCLK=0
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x4                   ; OE=0, MDCLK=1 (Z)
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x0
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x4                   ; MDCLK=1 (PHY drives ACK=0)
        sbco  &r0, c21, 0x30, 4
        lbco  &r18, c21, 0x30, 4

        ; Read 16 data bits MSB-first -> r17
        ldi32 r17, 0
        ldi   r2, 16
    bb_data:
        ldi   r0, 0x0                   ; OE=0, MDCLK=0
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x4                   ; OE=0, MDCLK=1
        sbco  &r0, c21, 0x30, 4
        lbco  &r4, c21, 0x30, 4
        and   r4, r4, 1
        lsl   r17, r17, 1
        or    r17, r17, r4
        sub   r2, r2, 1
        qbne  bb_data, r2, 0

        ; Trailing idle clock
        ldi   r0, 0x0
        sbco  &r0, c21, 0x30, 4
        ldi   r0, 0x4
        sbco  &r0, c21, 0x30, 4

        halt
    """
    regs = _run_asm(sim, asm, max_steps=50_000)

    # 1. PHY ID
    assert (regs[11] & UA_ACK) and (regs[11] & 0xFFFF) == 0x0141
    assert (regs[12] & UA_ACK) and (regs[12] & 0xFFFF) == 0x0DD1
    # 2. Write & read back ANAR
    assert (regs[13] & UA_ACK) and (regs[13] & 0xFFFF) == 0x0141
    # 3. Empty address: no ACK, all ones
    assert (regs[14] & UA_ACK) == 0 and (regs[14] & 0xFFFF) == 0xFFFF
    # 4. Link drop observed
    assert (regs[15] & 1) == 1
    assert (regs[16] & (1 << 1)) == 0
    # 5. Bit-bang read got ACK=0 on TA1 and DATA=0x0141
    assert (regs[18] & MAN_PIN) == 0
    assert regs[17] == 0x0141


def test_byte_access_user_access_and_w1c_masking():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(1, MdioPhy(phy_id=0xCAFEBABE))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_USER_INT_MASK_SET, 0x3)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 128 cycles
    _skip_startup(sim)

    # Write USER_ACCESS_0 byte-by-byte with GO (byte 3) written last
    asm = (
        "ldi r0, 0x00\nsbco &r0, c21, 0x80, 1\n"
        "ldi r0, 0x00\nsbco &r0, c21, 0x81, 1\n"
        "ldi r0, 0x41\nsbco &r0, c21, 0x82, 1\n"  # REG=2, PHY=1
        "ldi r0, 0x80\nsbco &r0, c21, 0x83, 1\n"  # GO=1 last
        "loop done_w, 70\n"
        "nop\n"
        "nop\n"
        "done_w:\n"
        "lbco &r1, c21, 0x80, 4\n"
        # Byte write to byte 1 of USER_INT_RAW must NOT clear bit 0 in byte 0
        "ldi r0, 0xFF\nsbco &r0, c21, 0x21, 1\n"
        "lbco &r2, c21, 0x20, 4\n"
        "halt\n"
    )
    regs = _run_asm(sim, asm)
    assert (regs[1] & UA_GO) == 0
    assert (regs[1] & UA_ACK) != 0
    assert (regs[1] & 0xFFFF) == 0xCAFE
    assert (regs[2] & 1) == 1


def test_poll_ipg_spacing():
    # With CLKDIV=1 (2 cycles/MDC) and IPG=16:
    # Poll 1 finishes at 64*2 = 128 cycles.
    # IPG = 16*2 = 32 cycles -> Poll 2 starts at 160 cycles, finishes at 160 + 128 = 288 cycles.
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(0, MdioPhy(link_up=True))
    sim.attach_phy(1, MdioPhy(link_up=True))
    _wr32(sim, OFF_POLL_EN, 0x3)
    _wr32(sim, OFF_POLL, 16)  # IPG = 16 MDC cycles
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)

    # _advance_cycles(128) runs 2 + 126 + 1 = 129 cycles (>= 128).
    _advance_cycles(sim, 128)
    assert _rd32(sim, OFF_ALIVE) == 0x1  # PHY 0 polled

    # _advance_cycles(156) runs 2 + 154 + 1 = 157 cycles -> total 286 (< 288)
    _advance_cycles(sim, 156)
    assert _rd32(sim, OFF_ALIVE) == 0x1

    # 2+ more cycles -> >= 288 cycles, PHY 1 poll completes
    _advance_cycles(sim, 4)
    assert _rd32(sim, OFF_ALIVE) == 0x3


def test_phy_soft_reset_and_speed_registers():
    phy10 = MdioPhy(link_up=True, speed=10)
    assert phy10.read_c22(0) == 0x1100
    assert phy10.read_c22(5) == 0x4061
    assert phy10.read_c22(10) == 0x0000

    phy100 = MdioPhy(link_up=True, speed=100)
    assert phy100.read_c22(0) == 0x3100
    assert phy100.read_c22(5) == 0x41E1
    assert phy100.read_c22(10) == 0x0000

    phy100.write_c22(4, 0x0061)
    assert phy100.read_c22(4) == 0x0061
    phy100.write_c22(0, 0x8000)  # BMCR soft reset
    assert (phy100.read_c22(0) & 0x8000) == 0
    assert phy100.read_c22(4) == 0x01E1


def _bb_clock_fn(sim, early: bool):
    """One manual-mode clock bit: set OE/PIN with MDC low, rise MDC, return the line.

    The AM243x PHY starts each read bit on the edge before the one it is sampled
    on, so a station reads the line before raising MDC (IEEE 802.3 22.2.4.5).
    The AM261x keeps the PHY starting the bit on its own edge and is read after it.
    """
    def clock(oe: int, pin: int) -> int:
        _wr32(sim, OFF_MANUAL_IF, (oe << 1) | pin)
        before = _rd32(sim, OFF_MANUAL_IF) & MAN_PIN
        _wr32(sim, OFF_MANUAL_IF, MAN_MDCLK_O | (oe << 1) | pin)
        after = _rd32(sim, OFF_MANUAL_IF) & MAN_PIN
        return before if early else after
    return clock


@pytest.mark.parametrize("cfg,early", [(CFG_AM261X, False), (CFG_AM243X, True)])
def test_manual_bitbang_write_and_empty_address_nack(cfg, early):
    sim = Simulator(cfg)
    phy = sim.attach_phy(1, MdioPhy(phy_id=0x11223344))
    _wr32(sim, OFF_POLL, POLL_MANUALMODE)
    bb_clock_bit = _bb_clock_fn(sim, early)

    def bb_write_c22(phy_addr: int, reg: int, data: int) -> None:
        for _ in range(32):
            bb_clock_bit(1, 1)
        frame = (0b01 << 30) | (0b01 << 28) | ((phy_addr & 0x1F) << 23) | ((reg & 0x1F) << 18) | (0b10 << 16) | (data & 0xFFFF)
        for bit in range(31, -1, -1):
            bb_clock_bit(1, (frame >> bit) & 1)

    def bb_read_c22(phy_addr: int, reg: int) -> tuple[int, int]:
        for _ in range(32):
            bb_clock_bit(1, 1)
        hdr = (0b01 << 12) | (0b10 << 10) | ((phy_addr & 0x1F) << 5) | (reg & 0x1F)
        for bit in range(13, -1, -1):
            bb_clock_bit(1, (hdr >> bit) & 1)
        bb_clock_bit(0, 0)          # TA0 (Z)
        ta1 = bb_clock_bit(0, 0)    # TA1 (0 if ACK, 1 if NACK)
        val = 0
        for _ in range(16):
            val = (val << 1) | bb_clock_bit(0, 0)
        bb_clock_bit(0, 0)
        return ta1, val

    bb_write_c22(1, 4, 0x00A1)
    assert phy.read_c22(4) == 0x00A1
    ta1_hit, val_hit = bb_read_c22(1, 4)
    assert (ta1_hit, val_hit) == (0, 0x00A1)

    ta1_miss, val_miss = bb_read_c22(9, 2)
    assert (ta1_miss, val_miss) == (1, 0xFFFF)


def test_alive_w1c_only_clears_written_bits():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(1, MdioPhy())
    sim.attach_phy(3, MdioPhy())
    _wr32(sim, OFF_POLL_EN, (1 << 1) | (1 << 3))
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 128 cycles/poll
    _skip_startup(sim)
    _advance_cycles(sim, 260)
    assert _rd32(sim, OFF_ALIVE) == ((1 << 1) | (1 << 3))

    # Stop polling and W1C bit 1 only
    _wr32(sim, OFF_CONTROL, 1)
    _wr32(sim, OFF_ALIVE, 1 << 1)
    assert _rd32(sim, OFF_ALIVE) == (1 << 3)


def test_user_bmsr_read_does_not_update_link():
    # TRM 6.4.12.2.3: LINK is updated from background polls only, not user BMSR reads.
    sim = Simulator(CFG_AM243X)
    phy = sim.attach_phy(1, MdioPhy(link_up=True))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 128 cycles
    _skip_startup(sim)

    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 1))
    _advance_cycles(sim, 130)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_ACK) != 0
    assert (ua & 0x0004) == 0x0004
    assert (_rd32(sim, OFF_ALIVE) & (1 << 1)) != 0
    assert _rd32(sim, OFF_LINK) == 0

    # Background poll DOES update LINK
    _wr32(sim, OFF_POLL_EN, 1 << 1)
    _advance_cycles(sim, 130)
    assert _rd32(sim, OFF_LINK) == (1 << 1)

    # Disable polling and let any in-flight poll finish before dropping link
    _wr32(sim, OFF_POLL_EN, 0)
    _advance_cycles(sim, 130)
    phy.set_link(False)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 1))
    _advance_cycles(sim, 130)
    ua2 = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua2 & UA_ACK) != 0
    assert (ua2 & 0x0004) == 0
    assert _rd32(sim, OFF_LINK) == (1 << 1)


def test_idle_stays_zero_while_enabled_and_returns_one_when_cleared():
    # TRM behaviour; the AM243x shows IDLE = 1 for a few cycles after ENABLE, see
    # test_idle_reads_one_for_a_few_cycles_after_enable_on_am243x.
    sim = Simulator(CFG_AM261X)
    sim.attach_phy(1, MdioPhy())
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    _advance_cycles(sim, 200)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0

    # Clearing ENABLE with no active frame sets IDLE=1 immediately
    _wr32(sim, OFF_CONTROL, 1)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) != 0

    # Clearing ENABLE mid-frame keeps IDLE=0 until the active frame finishes
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 128 cycles/frame
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2))
    _wr32(sim, OFF_CONTROL, 1)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    _advance_cycles(sim, 100)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0
    _advance_cycles(sim, 40)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) != 0


def test_user_write_does_not_set_ack():
    # TRM behaviour; the AM243x reads back ACK = 1 after a write to a present PHY,
    # see test_user_write_to_present_phy_sets_ack_on_am243x.
    sim = Simulator(CFG_AM261X)
    phy = sim.attach_phy(1, MdioPhy())
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 4, 0x0141, write=True))
    _advance_cycles(sim, 130)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0
    assert (ua & UA_ACK) == 0
    assert phy.read_c22(4) == 0x0141


def test_alive_clears_on_nack():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(2, MdioPhy())
    _wr32(sim, OFF_POLL_EN, 1 << 2)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    _advance_cycles(sim, 130)
    assert (_rd32(sim, OFF_ALIVE) & (1 << 2)) != 0

    sim.detach_phy(2)
    _advance_cycles(sim, 130)
    assert (_rd32(sim, OFF_ALIVE) & (1 << 2)) == 0


def test_fault_w1c_rule():
    sim = Simulator(CFG_AM243X)
    sim.mdio._fault = True
    assert (_rd32(sim, OFF_CONTROL) & CTRL_FAULT) != 0
    # Writing 0 to FAULT bit leaves it set
    _wr32(sim, OFF_CONTROL, 0xFF)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_FAULT) != 0
    # Writing 1 to FAULT bit clears it
    _wr32(sim, OFF_CONTROL, CTRL_FAULT | 0xFF)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_FAULT) == 0


def test_manual_mode_pauses_fsm():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(1, MdioPhy(phy_id=0x13572468))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 128 cycles/frame
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 2))
    _wr32(sim, OFF_POLL, POLL_MANUALMODE)
    _advance_cycles(sim, 500)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) != 0
    assert _rd32(sim, OFF_USER_INT_RAW) == 0

    _wr32(sim, OFF_POLL, 0)
    _advance_cycles(sim, 130)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0
    assert (ua & UA_ACK) != 0
    assert (ua & 0xFFFF) == 0x1357


def test_clause45_channel1_uses_user_addr1():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(4, MdioPhy(clause45=True, clause45_regs={(7, 0x003C): 0x0006}))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CLAUS45, 1 << 4)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 256 cycles
    _skip_startup(sim)

    _wr32(sim, OFF_USER_ADDR1, 0x003C)
    assert _rd32(sim, OFF_USER_ADDR1) == 0x003C
    _wr32(sim, OFF_USER_ACCESS1, _ua_word(4, 7, write=False))
    _advance_cycles(sim, 260)
    ua = _rd32(sim, OFF_USER_ACCESS1)
    assert (ua & UA_GO) == 0
    assert (ua & UA_ACK) != 0
    assert (ua & 0xFFFF) == 0x0006

    _wr32(sim, OFF_USER_ADDR1, 0x9000)
    _wr32(sim, OFF_USER_ACCESS1, _ua_word(4, 3, 0xBEEF, write=True))
    _advance_cycles(sim, 260)
    assert sim.mdio.phy(4).read_c45(3, 0x9000) == 0xBEEF


def test_normal_mode_linkint_enable_gating():
    sim = Simulator(CFG_AM243X)
    events = []
    sim.mdio.on_interrupt = lambda kind, ch, level: events.append((kind, ch, level))
    sim.attach_phy(2, MdioPhy(link_up=True))
    _wr32(sim, OFF_POLL_EN, 1 << 2)
    # Monitor PHY 2 on channel 0 with LINKINT_ENABLE = 0
    _wr32(sim, OFF_USER_PHY_SEL0, 2)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    _advance_cycles(sim, 130)

    assert _rd32(sim, OFF_LINK) == (1 << 2)
    assert _rd32(sim, OFF_LINK_INT_RAW) == 1
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 0
    assert ("link", 0, True) not in events

    _wr32(sim, OFF_USER_PHY_SEL0, PHYSEL_LINKINT_EN | 2)
    assert _rd32(sim, OFF_LINK_INT_MASKED) == 1
    assert ("link", 0, True) in events


def test_ui_step_back_mid_transaction_restores_active_op_and_time(monkeypatch):
    import ui.server as srv

    sim = Simulator(CFG_AM243X)
    monkeypatch.setattr(srv, "sim", sim)
    srv._clear_history()
    try:
        sim.attach_phy(1, MdioPhy(phy_id=0xCAFEBABE))
        _wr32(sim, OFF_POLL_EN, 0)
        _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 2 cycles/MDC -> 128 cycles
        _skip_startup(sim)
        # sbco writes at C=1, ends at C=3.
        # 60 NOPs -> C=63; lbco r1 reads at C=63 (elapsed=62 < 128 -> GO=1).
        # 66 NOPs -> C=132; lbco r2 reads at C=132 (elapsed=131 >= 128 -> GO=0, ACK=1).
        assert sim.load("pru0", (
            "ldi32 r0, 0x80410000\n"
            "sbco  &r0, c21, 0x80, 4\n"
            + "nop\n" * 60
            + "lbco  &r1, c21, 0x80, 4\n"
            + "nop\n" * 66
            + "lbco  &r2, c21, 0x80, 4\n"
            + "halt\n"
        )) == []

        while not sim.cores["pru0"].halted:
            srv._record_step("pru0")
            sim.step("pru0")

        assert (sim.registers("pru0")[1] & UA_GO) != 0
        assert (sim.registers("pru0")[2] & UA_GO) == 0
        assert (sim.registers("pru0")[2] & 0xFFFF) == 0xCAFE

        # Step back to mid-transaction (right after the first lbco, 69 steps back)
        for _ in range(69):
            assert srv._step_back("pru0")
        assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) != 0

        # Resume forward: remaining ~64 cycles finish on schedule at r2
        while not sim.cores["pru0"].halted:
            sim.step("pru0")
        assert (sim.registers("pru0")[2] & UA_GO) == 0
        assert (sim.registers("pru0")[2] & UA_ACK) != 0
        assert (sim.registers("pru0")[2] & 0xFFFF) == 0xCAFE
    finally:
        srv._clear_history()


def test_ui_step_back_restores_phy_latch_and_scheduled_events(monkeypatch):
    import ui.server as srv

    sim = Simulator(CFG_AM243X)
    monkeypatch.setattr(srv, "sim", sim)
    srv._clear_history()
    try:
        # Momentary drop so latched_link_low=True while link_up=True;
        # scheduled drop at 200 ns (40 cycles @ 200 MHz).
        phy = sim.attach_phy(1, MdioPhy(link_up=True))
        phy.set_link(False)
        phy.set_link(True)
        phy.set_link(False, at_ns=200)

        _wr32(sim, OFF_POLL_EN, 0)
        _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)  # 128 cycles
        _skip_startup(sim)
        assert sim.load("pru0", (
            "ldi32 r0, 0x80210000\n"        # GO=1, PHY=1, REG=1 (BMSR)
            "sbco  &r0, c21, 0x80, 4\n"
            + "nop\n" * 130
            + "halt\n"
        )) == []

        while not sim.cores["pru0"].halted:
            srv._record_step("pru0")
            sim.step("pru0")

        # After running: BMSR read cleared latch, and 200 ns scheduled drop fired
        assert not phy.link_up
        assert (_rd32(sim, OFF_USER_ACCESS0) & 0x0004) == 0

        # Step back to cycle 0 (before BMSR read and before 200 ns)
        while srv._step_back("pru0"):
            pass

        assert phy.link_up
        # Check scheduled event was restored, and latch was restored (read returns 0 first)
        assert len(phy._scheduled) == 1
        assert (phy.read_c22(1) & 0x0004) == 0
    finally:
        srv._clear_history()


def test_interrupt_callback_fires_while_firmware_does_not_touch_mdio():
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(3, MdioPhy(link_up=True))
    core = sim.cores["pru0"]
    seen = []
    sim.mdio.on_interrupt = lambda kind, ch, level: seen.append((kind, ch, core.counters.cycles))
    _wr32(sim, OFF_POLL_EN, 1 << 3)
    _wr32(sim, OFF_POLL, POLL_STATECHANGEMODE)
    _wr32(sim, OFF_LINK_INT_MASK_SET, 1)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)  # 4 cycles per MDC, 64 MDC per poll
    _skip_startup(sim)

    _run_asm(sim, "nop\n" * 400 + "halt\n")

    # The first poll ends after 64 * 4 = 256 cycles.
    assert seen == [("link", 0, 256)]


def test_scheduled_link_change_applies_during_run_with_mdio_disabled():
    sim = Simulator(CFG_AM243X)
    phy = sim.attach_phy(3, MdioPhy(link_up=True))
    phy.set_link(False, at_ns=500)            # 100 cycles at 200 MHz
    phy.set_link(True, at_ns=1_000_000)

    _run_asm(sim, "nop\n" * 98 + "halt\n")  # 99 cycles
    assert phy.read_c22(1) & (1 << 2)

    sim.cores["pru0"].reset()
    _run_asm(sim, "nop\n" * 200 + "halt\n")
    assert not phy.read_c22(1) & (1 << 2)

    # A detached PHY no longer follows simulated time.
    sim.detach_phy(3)
    assert not sim.mdio.needs_sync


def test_unanswering_phy_ignores_writes_clause22_and_clause45():
    sim = Simulator(CFG_AM243X)
    phy_no_sup = sim.attach_phy(1, MdioPhy(preamble_suppression=False, clause45=False))
    phy_sup = sim.attach_phy(2, MdioPhy(preamble_suppression=True, clause45=False))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | CTRL_PREAMBLE | 1)  # 32 * 2 = 64 cycles
    _skip_startup(sim)

    # Clause 22 write with PREAMBLE=1 to a PHY without preamble suppression -> no register change
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 4, 0x0141, write=True))
    _advance_cycles(sim, 70)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0
    assert phy_no_sup.read_c22(4) == 0x01E1

    # Same frame to a PHY with preamble suppression updates ANAR
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 4, 0x0141, write=True))
    _advance_cycles(sim, 70)
    assert phy_sup.read_c22(4) == 0x0141

    # Clause 45 write to Clause-22-only PHY and empty PHY -> no register change
    _wr32(sim, OFF_CLAUS45, (1 << 1) | (1 << 9))
    _wr32(sim, OFF_USER_ADDR0, 0x0010)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 3, 0xBEEF, write=True))
    _advance_cycles(sim, 260)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0
    assert phy_no_sup.read_c45(3, 0x0010) == 0

    _wr32(sim, OFF_USER_ACCESS0, _ua_word(9, 3, 0xBEEF, write=True))
    _advance_cycles(sim, 260)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0


@pytest.mark.parametrize("cfg,early", [(CFG_AM261X, False), (CFG_AM243X, True)])
def test_manual_short_preamble_rules_after_reset(cfg, early):
    sim = Simulator(cfg)
    phy_sup = sim.attach_phy(1, MdioPhy(phy_id=0x12345678, preamble_suppression=True, clause45=True))
    phy_nosup = sim.attach_phy(2, MdioPhy(phy_id=0x87654321, preamble_suppression=False))
    _wr32(sim, OFF_POLL, POLL_MANUALMODE)
    bb_clk = _bb_clock_fn(sim, early)

    def bb_read_c22(phy_addr: int, reg: int, preamble_ones: int, *, trailing_idle: bool = True) -> tuple[int, int]:
        for _ in range(preamble_ones):
            bb_clk(1, 1)
        hdr = (0b01 << 12) | (0b10 << 10) | ((phy_addr & 0x1F) << 5) | (reg & 0x1F)
        for bit in range(13, -1, -1):
            bb_clk(1, (hdr >> bit) & 1)
        bb_clk(0, 0)
        ta1 = bb_clk(0, 0)
        val = 0
        for _ in range(16):
            val = (val << 1) | bb_clk(0, 0)
        if trailing_idle:
            bb_clk(0, 0)
        return ta1, val

    def bb_write_c22(phy_addr: int, reg: int, data: int, preamble_ones: int) -> None:
        for _ in range(preamble_ones):
            bb_clk(1, 1)
        frame = (0b01 << 30) | (0b01 << 28) | ((phy_addr & 0x1F) << 23) | ((reg & 0x1F) << 18) | (0b10 << 16) | (data & 0xFFFF)
        for bit in range(31, -1, -1):
            bb_clk(1, (frame >> bit) & 1)

    def bb_c45_addr(phy_addr: int, mmd: int, addr: int, preamble_ones: int) -> None:
        for _ in range(preamble_ones):
            bb_clk(1, 1)
        frame = (0b00 << 30) | (0b00 << 28) | ((phy_addr & 0x1F) << 23) | ((mmd & 0x1F) << 18) | (0b10 << 16) | (addr & 0xFFFF)
        for bit in range(31, -1, -1):
            bb_clk(1, (frame >> bit) & 1)

    # First frame after reset MUST have 32 ones even when preamble_suppression=True
    assert bb_read_c22(1, 2, preamble_ones=4) == (1, 0xFFFF)
    bb_write_c22(1, 4, 0x00A1, preamble_ones=4)
    assert phy_sup.read_c22(4) == 0x01E1

    # First frame with 32 ones succeeds and synchronizes PHYs on the bus
    assert bb_read_c22(1, 2, preamble_ones=32) == (0, 0x1234)

    # Subsequent Clause 22 read with 0 extra preamble bits (trailing_idle from previous read gave >= 1 idle bit)
    assert bb_read_c22(1, 3, preamble_ones=0, trailing_idle=False) == (0, 0x5678)

    # Explicit 1 idle bit works for subsequent Clause 22 write; 0 idle bits after write is rejected
    bb_write_c22(1, 4, 0x00A1, preamble_ones=1)
    assert phy_sup.read_c22(4) == 0x00A1
    bb_write_c22(1, 4, 0x00FF, preamble_ones=0)
    assert phy_sup.read_c22(4) == 0x00A1

    # PHY without preamble_suppression rejects short preambles, also after a full one
    assert bb_read_c22(2, 2, preamble_ones=32) == (0, 0x8765)
    assert bb_read_c22(2, 2, preamble_ones=1) == (1, 0xFFFF)
    assert bb_read_c22(2, 2, preamble_ones=32) == (0, 0x8765)

    # Clause 45 always requires 32 ones
    phy_sup.write_c45(3, 0x0020, 0xABCD)
    bb_c45_addr(1, 3, 0x0020, preamble_ones=1)
    # Since short Clause 45 address frame was rejected, _bb_c45_addr stays 0
    assert phy_sup._bb_c45_addr == 0

    # After hard_reset(), the first manual frame again requires 32 ones
    sim.hard_reset()
    _wr32(sim, OFF_POLL, POLL_MANUALMODE)
    assert bb_read_c22(1, 2, preamble_ones=1) == (1, 0xFFFF)
    assert bb_read_c22(1, 2, preamble_ones=32) == (0, 0x1234)


def test_on_interrupt_reports_deassertion_and_mcp_max_cycles_fires_once():
    from mcp_server.server import PRUSimulatorMCP

    sim = Simulator(CFG_AM243X)
    events = []
    sim.mdio.on_interrupt = lambda kind, ch, level: events.append((kind, ch, level))

    # User interrupt: assert via INT_TEST_ENABLE, clear via W1C, re-assert, clear via MASK_CLEAR
    _wr32(sim, OFF_USER_INT_MASK_SET, 0x1)
    _wr32(sim, OFF_CONTROL, CTRL_INT_TEST_EN | 0xFF)
    _wr32(sim, OFF_USER_INT_RAW, 0x1)
    _wr32(sim, OFF_CONTROL, 0xFF)
    _wr32(sim, OFF_USER_INT_RAW, 0x1)          # W1C deasserts
    _wr32(sim, OFF_CONTROL, CTRL_INT_TEST_EN | 0xFF)
    _wr32(sim, OFF_USER_INT_RAW, 0x1)
    _wr32(sim, OFF_CONTROL, 0xFF)
    _wr32(sim, OFF_USER_INT_MASK_CLR, 0x1)     # Mask clear deasserts

    # Link interrupt: assert in normal mode, deassert by disabling LINKINT_ENABLE
    _wr32(sim, OFF_USER_PHY_SEL0, PHYSEL_LINKINT_EN | 1)
    _wr32(sim, OFF_CONTROL, CTRL_INT_TEST_EN | 0xFF)
    _wr32(sim, OFF_LINK_INT_RAW, 0x1)
    _wr32(sim, OFF_CONTROL, 0xFF)
    _wr32(sim, OFF_USER_PHY_SEL0, 1)           # Clearing LINKINT_ENABLE deasserts

    assert events == [
        ("user", 0, True),
        ("user", 0, False),
        ("user", 0, True),
        ("user", 0, False),
        ("link", 0, True),
        ("link", 0, False),
    ]

    # Budgeted run (max_cycles) in MCP server must not invoke on_interrupt on projection copy
    mcp = PRUSimulatorMCP(CFG_AM243X)
    mcp_events = []
    mcp.sim.mdio.on_interrupt = lambda kind, ch, level: mcp_events.append((kind, ch, level))
    mcp.sim.memory.write(MDIO_BASE + OFF_USER_INT_MASK_SET, (0x1).to_bytes(4, "little"))
    mcp.sim.memory.write(MDIO_BASE + OFF_CONTROL, (CTRL_INT_TEST_EN | 0xFF).to_bytes(4, "little"))
    mcp.pru_load(
        "ldi r0, 1\n"
        "sbco &r0, c21, 0x20, 4\n"   # INT_TEST_ENABLE=1 -> asserts user int 0
        "ldi32 r0, 0x000000FF\n"
        "sbco &r0, c21, 0x04, 4\n"   # INT_TEST_ENABLE=0
        "ldi r0, 1\n"
        "sbco &r0, c21, 0x20, 4\n"   # W1C -> deasserts user int 0
        "halt\n"
    )
    res = mcp.pru_run_until(max_cycles=500)
    assert res["reason"] == "halted"
    assert mcp_events == [("user", 0, True), ("user", 0, False)]


# ---------------------------------------------------------------------------
# AM64x / AM243x: differences measured on an AM2434 (LP-AM243, ICSSG1, DP83869)
# ---------------------------------------------------------------------------

def _start_read_at_clkdiv3(cfg):
    sim = Simulator(cfg)
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)  # 4 core cycles per MDC
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    return sim


def test_user_read_takes_65_mdc_on_am243x_and_64_on_am261x():
    # Measured on an AM2434: 64.9 MDC from GO to done (PREAMBLE 0 and 1), the line
    # first goes low 32.9 MDC after GO, so one MDC sits in front of the 64-MDC frame.
    sim = _start_read_at_clkdiv3(CFG_AM243X)
    _advance_cycles(sim, 256)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    _advance_cycles(sim, 8)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0
    sim = _start_read_at_clkdiv3(CFG_AM261X)
    _advance_cycles(sim, 260)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0


def test_user_write_frame_length_is_unchanged_on_am243x():
    # No write timing was measured: the lead-in is only applied to reads.
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(2, MdioPhy())
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 4, 0x0141, write=True))
    _advance_cycles(sim, 252)  # 63 MDC
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    _advance_cycles(sim, 4)  # 64 MDC
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0


_ENABLE_THEN_READS_ASM = """
    ldi32 r0, 0x40000003
    sbco  &r0, c21, 0x04, 4     ; ENABLE = 1
    lbco  &r10, c21, 0x04, 4
    lbco  &r11, c21, 0x04, 4
    lbco  &r12, c21, 0x04, 4
    halt
"""


def test_idle_reads_one_for_a_few_cycles_after_enable_on_am243x():
    # Measured on an AM2434: CONTROL read 2 cycles after the ENABLE write shows
    # IDLE = 1, the next read (5 cycles after) shows IDLE = 0. Any delay in (2, 5]
    # fits; the model uses 4 cycles.
    sim = Simulator(CFG_AM243X)
    _wr32(sim, OFF_POLL_EN, 0)
    regs = _run_asm(sim, _ENABLE_THEN_READS_ASM)
    assert regs[10] & CTRL_IDLE
    assert (regs[11] & CTRL_IDLE) == 0
    assert (regs[12] & CTRL_IDLE) == 0
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0


def test_snapshot_keeps_the_idle_window_after_enable_on_am243x():
    sim = Simulator(CFG_AM243X)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)
    assert _rd32(sim, OFF_CONTROL) & CTRL_IDLE
    snap = sim.mdio.snapshot()
    sim.mdio.reset()
    sim.mdio.restore(snap)
    assert _rd32(sim, OFF_CONTROL) & CTRL_IDLE
    _advance_cycles(sim, 8)
    assert (_rd32(sim, OFF_CONTROL) & CTRL_IDLE) == 0


def test_idle_is_zero_right_after_enable_on_am261x():
    sim = Simulator(CFG_AM261X)
    _wr32(sim, OFF_POLL_EN, 0)
    regs = _run_asm(sim, _ENABLE_THEN_READS_ASM)
    assert regs[10] & CTRL_ENABLE
    assert (regs[10] & CTRL_IDLE) == 0


def test_go_written_while_disabled_stays_pending_on_am243x():
    # Measured on an AM2434: GO written with ENABLE = 0 reads back as 1. Assumption
    # (not measured): the request runs once ENABLE is set.
    sim = Simulator(CFG_AM243X)
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    _advance_cycles(sim, 2000)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO  # nothing runs while disabled
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 3)
    _advance_cycles(sim, 400)  # 33 MDC start-up (132 cycles) + 65 MDC read (260)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0 and ua & UA_ACK
    assert ua & 0xFFFF == 0xABCD


def test_go_written_while_disabled_is_ignored_on_am261x():
    sim = Simulator(CFG_AM261X)
    sim.attach_phy(2, MdioPhy())
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_GO) == 0


def test_user_write_to_present_phy_sets_ack_on_am243x():
    # Measured on an AM2434 (write to a linked DP83869): the word reads back with
    # ACK = 1. A write to an address with no PHY was not measured; the model keeps
    # ACK = 0 there.
    sim = Simulator(CFG_AM243X)
    phy = sim.attach_phy(1, MdioPhy())
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 1)
    _skip_startup(sim)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(1, 4, 0x0141, write=True))
    _advance_cycles(sim, 130)
    ua = _rd32(sim, OFF_USER_ACCESS0)
    assert (ua & UA_GO) == 0
    assert ua & UA_ACK
    assert phy.read_c22(4) == 0x0141
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(9, 4, 0x0141, write=True))
    _advance_cycles(sim, 130)
    assert (_rd32(sim, OFF_USER_ACCESS0) & UA_ACK) == 0


_BITBANG_SAMPLE_AFTER_EDGE_ASM = """
    ldi32 r0, 0x80000000
    sbco  &r0, c21, 0x34, 4     ; MANUALMODE
    ldi   r20, 0                ; data
    ; 32 preamble ones, MAC drives (OE=1, PIN=1)
    ldi   r26, 32
pre:
    ldi   r2, 3
    jal   r3.w2, bit
    sub   r26, r26, 1
    qbne  pre, r26, 0
    ldi32 r27, 0x0000{HDR:04x}  ; ST=01 OP=10 PHY=1 REG=2, 14 bits
    ldi   r26, 14
hdr:
    sub   r26, r26, 1
    lsr   r2, r27, r26
    and   r2, r2, 1
    or    r2, r2, 2
    jal   r3.w2, bit
    qbne  hdr, r26, 0
    ldi   r2, 0                 ; TA0
    jal   r3.w2, bit
    ldi   r2, 0                 ; TA1
    jal   r3.w2, bit
    mov   r21, r2
    ldi   r26, 16
dat:
    ldi   r2, 0
    jal   r3.w2, bit
    lsl   r20, r20, 1
    or    r20, r20, r2
    sub   r26, r26, 1
    qbne  dat, r26, 0
    halt
bit:                            ; r2 = (oe << 1) | pin, returns the pad read after the rising edge in r2
    sbco  &r2, c21, 0x30, 4
    or    r2, r2, 4
    sbco  &r2, c21, 0x30, 4
    lbco  &r2, c21, 0x30, 4
    and   r2, r2, 1
    jmp   r3.w2
"""


@pytest.mark.parametrize("cfg,expected", [(CFG_AM243X, 0x4001), (CFG_AM261X, 0x2000)])
def test_manual_read_sampled_after_rising_edge(cfg, expected):
    # Measured on an AM2434 with a DP83869 (PHYIDR1 = 0x2000): a station that reads
    # the pad right after each rising edge gets the value one bit early
    # (0x4001 = 0x2000 << 1 with the idle 1 shifted in). The AM261x is unchanged.
    sim = Simulator(cfg)
    sim.attach_phy(1, MdioPhy(phy_id=0x2000A0F1))
    hdr = (0b01 << 12) | (0b10 << 10) | (1 << 5) | 2
    regs = _run_asm(sim, _BITBANG_SAMPLE_AFTER_EDGE_ASM.replace("{HDR:04x}", f"{hdr:04x}"), max_steps=200_000)
    assert regs[20] & 0xFFFF == expected


# ---------------------------------------------------------------------------
# AM64x / AM243x: start-up after ENABLE, IDLE window (measured on an LP-AM243)
# ---------------------------------------------------------------------------
# Measured words of that run (ICSSG1 at 200 MHz, DP83869 on PHY 3):
#   z4: IDLE read right after the ENABLE write = 1, one NOP later = 0, in all
#       six settings (CLKDIV 255, 15, 1, 0; POLL_EN 0x80000000 / 0xFFFFFFFF;
#       PREAMBLE 0 / 1), 4 runs each: mask word 0x0001 every time.
#   z3: first read written right after ENABLE, done 97.81 MDC after ENABLE at
#       CLKDIV 255 (POLL_EN 0; 125240 IEP ticks), second read 64.9 MDC; with
#       POLL_EN 0xFFFFFFFF 162.7 MDC and 129.9; also 98.6 MDC at CLKDIV 63 and
#       99.6 MDC at CLKDIV 15 (poll loop overhead included).
#   z3 F: a GO written 2000 cycles after ENABLE (7.8 MDC) is done at the same
#       time after ENABLE (97.8 MDC).
_MEASURED_FIRST_READ_AFTER_ENABLE_MDC = 97.8
_MEASURED_SECOND_READ_MDC = 64.9


def _idle_mask_asm(ctrl_dis: int, ctrl_en: int, k: int) -> str:
    return (
        f"    ldi32 r6, 0x{ctrl_dis:08x}\n"
        f"    ldi32 r7, 0x{ctrl_en:08x}\n"
        "    sbco  &r6, c21, 0x04, 4\n"
        "    lbco  &r2, c21, 0x04, 4\n"       # a disabled controller reads IDLE = 1
        "    sbco  &r7, c21, 0x04, 4\n"
        + "    nop\n" * k
        + "    lbco  &r10, c21, 0x04, 4\n"
        "    sbco  &r6, c21, 0x04, 4\n"
        "    halt\n"
    )


@pytest.mark.parametrize("clkdiv", [255, 15, 1, 0])
@pytest.mark.parametrize("poll_en", [0x80000000, 0xFFFFFFFF])
def test_idle_after_enable_is_one_for_read_0_and_zero_for_read_1_on_am243x(clkdiv, poll_en):
    # Kit case z4: mask 0x0001 = IDLE 1 for k = 0 NOPs after the ENABLE write,
    # 0 for k = 1 and every later k. The model used 4 cycles, which gave 0x0003.
    dis = clkdiv if clkdiv else 15
    for k, expected in ((0, 1), (1, 0), (2, 0), (5, 0)):
        sim = Simulator(CFG_AM243X)
        sim.attach_phy(3, MdioPhy())
        _wr32(sim, OFF_POLL_EN, poll_en)
        regs = _run_asm(sim, _idle_mask_asm(dis, 0x40000000 | clkdiv, k))
        assert (regs[10] >> 31) == expected, f"k={k}"


def test_idle_after_enable_on_am261x_has_no_window():
    sim = Simulator(CFG_AM261X)
    regs = _run_asm(sim, _idle_mask_asm(15, 0x40000001, 0))
    assert (regs[10] >> 31) == 0


def _enable_clkdiv15(sim: Simulator, poll_en: int = 0) -> None:
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim, OFF_POLL_EN, poll_en)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 15)  # 16 core cycles per MDC


def _mdc_until_go_clear(sim: Simulator, t_enable: int, limit_mdc: int = 400) -> float:
    """MDC (CLKDIV 15) from `t_enable` (time units of the ENABLE write) until GO of channel 0 reads 0."""
    while _rd32(sim, OFF_USER_ACCESS0) & UA_GO:
        assert (sim.iep.global_time_units - t_enable) / 16 < limit_mdc, "GO never cleared"
        _advance_cycles(sim, 2)
    return (sim.iep.global_time_units - t_enable) / 16


def test_first_read_after_enable_starts_33_mdc_late_on_am243x():
    # Kit case z3 (B, POLL_EN 0): the read written right after ENABLE is done
    # 97.8 MDC after ENABLE, the next one 64.9 MDC after its GO.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    t_enable = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    first = _mdc_until_go_clear(sim, t_enable)
    assert first == pytest.approx(_MEASURED_FIRST_READ_AFTER_ENABLE_MDC, abs=2.0)
    assert _rd32(sim, OFF_USER_ACCESS0) & 0xFFFF == 0xABCD
    t_go = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    second = _mdc_until_go_clear(sim, t_go)
    assert second == pytest.approx(_MEASURED_SECOND_READ_MDC, abs=2.0)


def test_read_written_during_start_up_is_done_at_the_same_time_on_am243x():
    # Kit case z3 (F): GO 7.8 MDC after ENABLE does not move the end.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    t_enable = sim.iep.global_time_units
    _advance_cycles(sim, 124)  # 7.8 MDC
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    done = _mdc_until_go_clear(sim, t_enable)
    assert done == pytest.approx(_MEASURED_FIRST_READ_AFTER_ENABLE_MDC, abs=2.0)


def test_read_written_after_the_start_up_takes_65_mdc_on_am243x():
    # Kit case z11, 40000-cycle spacing: the first read of the block was normal.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    _advance_cycles(sim, 700)  # 43 MDC, past the start-up
    t_go = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    assert _mdc_until_go_clear(sim, t_go) == pytest.approx(_MEASURED_SECOND_READ_MDC, abs=2.0)


def test_request_pending_in_start_up_survives_enable_clear_and_reruns_on_am243x():
    # Kit case z5, cold ENABLE, ENABLE cleared before the frame started: GO stays
    # set and the read completes 98 MDC after the next ENABLE. A frame that had
    # started (ENABLE cleared 33 MDC or more after the ENABLE) completes.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    _advance_cycles(sim, 60)
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    _advance_cycles(sim, 60)  # ~7 MDC after ENABLE: still in the start-up
    _wr32(sim, OFF_CONTROL, 15)
    _advance_cycles(sim, 3000)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    t_enable = sim.iep.global_time_units
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 15)
    done = _mdc_until_go_clear(sim, t_enable)
    assert done == pytest.approx(_MEASURED_FIRST_READ_AFTER_ENABLE_MDC, abs=2.0)

    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    _advance_cycles(sim, 560)  # 35 MDC: the start-up is over
    t_go = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    _advance_cycles(sim, 40)
    _wr32(sim, OFF_CONTROL, 15)  # a started frame finishes
    assert _mdc_until_go_clear(sim, t_go) == pytest.approx(_MEASURED_SECOND_READ_MDC, abs=2.0)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_ACK


@pytest.mark.parametrize("step", [2, 16, 5000])
@pytest.mark.parametrize("off_cycles", [0, 40])
@pytest.mark.parametrize("go_to_clear", [44, 600, 980])
def test_enable_cleared_and_set_during_a_frame_does_not_move_its_end_on_am243x(go_to_clear, off_cycles, step):
    # Not measured on a board: it follows from "a frame that has started
    # finishes". The start-up after the second ENABLE holds back the next frame,
    # not the one on the line. 44, 600, 980 cycles: the frame (65 MDC = 1040
    # cycles) ends after, during and early in the new start-up (528 cycles).
    def run(toggle: bool) -> tuple[int, Simulator, int]:
        sim = Simulator(CFG_AM243X)
        _enable_clkdiv15(sim)
        sim.mdio._startup_until_units = 0
        sim.iep.observe_core_cycles("pru0", 1000)
        sim.mdio.write32(OFF_USER_ACCESS0, _ua_word(2, 2))
        t = 1000 + go_to_clear
        sim.iep.observe_core_cycles("pru0", t)
        if toggle:
            sim.mdio.write32(OFF_CONTROL, 15)
            t += off_cycles
            sim.iep.observe_core_cycles("pru0", t)
            sim.mdio.write32(OFF_CONTROL, CTRL_ENABLE | 15)
            assert not sim.mdio.read32(OFF_CONTROL) >> 31  # a frame is running: not idle
        t_enable = t
        if step == 5000:  # one jump to the last cycle of the frame, one past it
            sim.iep.observe_core_cycles("pru0", max(t, 1000 + 1039))
            sim.mdio.advance_to(sim.iep.global_time_units)
            assert sim.mdio._user_access[0] & UA_GO
            sim.iep.observe_core_cycles("pru0", 1000 + 1040)
            sim.mdio.advance_to(sim.iep.global_time_units)
            assert not sim.mdio._user_access[0] & UA_GO
            return 1040, sim, t_enable
        while sim.mdio._user_access[0] & UA_GO:
            t += step
            assert t < 20000, "GO never cleared"
            sim.iep.observe_core_cycles("pru0", t)
            sim.mdio.advance_to(sim.iep.global_time_units)
        return t - 1000, sim, t_enable

    plain, _, _ = run(False)
    toggled, sim, t_enable = run(True)
    assert abs(toggled - plain) <= step if step != 5000 else toggled == plain
    assert sim.mdio._user_access[0] & 0xFFFF == 0xABCD and sim.mdio._user_access[0] & UA_ACK

    # The next read still waits for the end of the new start-up.
    t_go = 1000 + toggled
    sim.mdio.write32(OFF_USER_ACCESS0, _ua_word(2, 2))
    end = max(t_go, t_enable + 33 * 16) + 65 * 16
    sim.iep.observe_core_cycles("pru0", end - 20)
    sim.mdio.advance_to(sim.iep.global_time_units)
    assert sim.mdio._user_access[0] & UA_GO
    sim.iep.observe_core_cycles("pru0", end + 20)
    sim.mdio.advance_to(sim.iep.global_time_units)
    assert not sim.mdio._user_access[0] & UA_GO


def test_frame_that_ends_inside_a_new_start_up_raises_its_interrupt_and_leaves_idle_right_on_am243x():
    # ENABLE cleared and set during a frame, then cleared again: the frame ends
    # inside the new start-up. Its interrupt comes at once and IDLE goes to 1.
    for clear_again in (False, True):
        sim = Simulator(CFG_AM243X)
        _enable_clkdiv15(sim)
        sim.mdio._startup_until_units = 0
        _wr32(sim, OFF_USER_INT_MASK_SET, 0x1)
        seen = []
        sim.mdio.on_interrupt = lambda kind, ch, level: seen.append((kind, ch, level))
        sim.iep.observe_core_cycles("pru0", 1000)
        sim.mdio.write32(OFF_USER_ACCESS0, _ua_word(2, 2))
        sim.iep.observe_core_cycles("pru0", 1900)
        sim.mdio.write32(OFF_CONTROL, 15)
        sim.mdio.write32(OFF_CONTROL, CTRL_ENABLE | 15)
        if clear_again:
            sim.iep.observe_core_cycles("pru0", 1950)
            sim.mdio.write32(OFF_CONTROL, 15)
        assert not seen and not sim.mdio.read32(OFF_CONTROL) >> 31
        sim.iep.observe_core_cycles("pru0", 2045)  # the frame ends at 2040, the start-up at 2428
        sim.mdio.advance_to(sim.iep.global_time_units)
        assert seen == [("user", 0, True)]
        assert sim.mdio.read32(OFF_CONTROL) >> 31 == int(clear_again)


def test_start_up_survives_snapshot_and_restore_on_am243x():
    # Step-back restores the mdio state from a snapshot taken during the start-up.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    t_enable = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    _advance_cycles(sim, 100)
    snap = sim.mdio.snapshot()
    assert snap["startup_until"] > sim.iep.global_time_units
    sim.mdio.reset()
    sim.mdio.restore(snap)
    assert _rd32(sim, OFF_USER_ACCESS0) & UA_GO
    assert _mdc_until_go_clear(sim, t_enable) == pytest.approx(_MEASURED_FIRST_READ_AFTER_ENABLE_MDC, abs=2.5)


@pytest.mark.parametrize("step_mdc", [90, 30, 1])
def test_start_up_does_not_depend_on_the_step_size_on_am243x(step_mdc):
    # A core that runs ahead moves the MDIO block over the end of the start-up in
    # one jump: the read must not be credited with the start-up time.
    sim = Simulator(CFG_AM243X)
    _enable_clkdiv15(sim)
    assert sim.iep.global_time_units == 0  # ENABLE at core cycle 0
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    for mdc in range(step_mdc, 91, step_mdc):
        sim.iep.observe_core_cycles("pru0", mdc * 16)
        sim.mdio.advance_to(sim.iep.global_time_units)
    assert sim.mdio._user_access[0] & UA_GO  # 90 of 98 MDC: still running
    sim.iep.observe_core_cycles("pru0", 100 * 16)
    sim.mdio.advance_to(sim.iep.global_time_units)
    assert not sim.mdio._user_access[0] & UA_GO


def test_no_start_up_after_enable_on_am261x():
    sim = Simulator(CFG_AM261X)
    sim.attach_phy(2, MdioPhy(phy_id=0xABCD1234))
    _wr32(sim, OFF_POLL_EN, 0)
    _wr32(sim, OFF_CONTROL, CTRL_ENABLE | 15)
    t_enable = sim.iep.global_time_units
    _wr32(sim, OFF_USER_ACCESS0, _ua_word(2, 2))
    assert _mdc_until_go_clear(sim, t_enable) == pytest.approx(64.0, abs=2.0)
