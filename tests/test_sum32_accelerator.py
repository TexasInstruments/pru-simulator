"""Tests for the PRU_ICSSG SUM32 hardware accelerator (XFR IDs 2, 38, 39, 47, 49)."""

import copy
import logging

import pytest

from core.pru_core import PRUCore, UnsupportedXFRError
from core.registers import RegisterFile
from mem.memory_bus import MemoryBus
from pru_io.io_port import IOPort
from simulator import Simulator
from xfr.xfr_bus import XFRBus


def _hand_sum32_reference(payload: bytes) -> int:
    """Reference 32-bit SUM32 over arbitrary bytes (zero-padded to 32-byte blocks).

    Each 32-byte XOUT adds eight 32-bit little-endian words with end-around
    carry (measured on an AM2434).
    """
    padded = payload + bytes((-len(payload)) % 32)
    total = 0
    for off in range(0, len(padded), 4):
        total += int.from_bytes(padded[off:off + 4], "little")
        total = (total & 0xFFFFFFFF) + (total >> 32)
    return total


def _hand_udp_checksum_reference(payload: bytes) -> int:
    """Standard RFC 1071 16-bit one's-complement UDP checksum (little-endian fold)."""
    total = _hand_sum32_reference(payload)
    folded = (total & 0xFFFF) + (total >> 16)
    folded = (folded & 0xFFFF) + (folded >> 16)
    return (~folded) & 0xFFFF


def _build_icssg_sim() -> Simulator:
    return Simulator()


def _write_bytes_to_shared(sim: Simulator, base_addr: int, data: bytes) -> None:
    sim.memory.write(base_addr, data)


# ---------------------------------------------------------------------------
# Unit tests: registers, width rules, clear/readback, core ownership
# ---------------------------------------------------------------------------

class TestSUM32Unit:
    def test_sum32_unit_registers_and_widths(self):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        unit = SUM32Unit()
        xout_acc = SUM32Accelerator(unit, 47, "PRU0")
        xin_acc = SUM32Accelerator(unit, 2, "PRU0")

        block = b"".join((i + 1).to_bytes(2, "little") for i in range(16))
        xout_acc.xout(2, block, 0)
        expected = _hand_sum32_reference(block)
        assert unit.sum == expected

        # XIN reads 4 bytes at R29 and self-clears the SUM
        raw = xin_acc.xin(29, 4, 0)
        assert int.from_bytes(raw, "little") == expected
        assert unit.sum == 0
        assert int.from_bytes(xin_acc.xin(29, 4, 0), "little") == 0

    def test_accumulate_wraps_at_32_bits(self):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        unit = SUM32Unit()
        unit.sum = 0xFFFF_FFF0
        xout_acc = SUM32Accelerator(unit, 47, "PRU0")
        xin_acc = SUM32Accelerator(unit, 2, "PRU0")

        # 0xFFFF_FFF0 + 0x0020: the carry comes back into bit 0
        xout_acc.xout(2, b"\x20\x00" + bytes(30), 0)
        assert unit.sum == 0x0000_0011
        assert int.from_bytes(xin_acc.xin(29, 4, 0), "little") == 0x0000_0011

    @pytest.mark.parametrize("start_reg,start_byte,length", [
        (3, 0, 32),
        (2, 1, 32),
        (2, 0, 16),
        (2, 0, 4),
        (2, 0, 31),
        (2, 0, 64),
    ])
    def test_xout_enforces_r2_32_bytes(self, start_reg, start_byte, length):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        acc = SUM32Accelerator(SUM32Unit(), 47, "PRU0")
        with pytest.raises(ValueError, match="32"):
            acc.xout(start_reg, bytes(length), start_byte)

    @pytest.mark.parametrize("start_reg,start_byte,length", [
        (28, 0, 4),
        (29, 1, 4),
        (29, 0, 1),
        (29, 0, 2),
        (29, 0, 8),
    ])
    def test_xin_enforces_r29_4_bytes(self, start_reg, start_byte, length):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        acc = SUM32Accelerator(SUM32Unit(), 2, "PRU0")
        with pytest.raises(ValueError, match="4"):
            acc.xin(start_reg, length, start_byte)

    def test_direction_and_xchg_rules(self):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        unit = SUM32Unit()
        xout_acc = SUM32Accelerator(unit, 47, "PRU0")
        xin_acc = SUM32Accelerator(unit, 2, "PRU0")

        with pytest.raises(ValueError):
            xout_acc.xin(29, 4, 0)
        with pytest.raises(ValueError):
            xin_acc.xout(2, bytes(32), 0)
        with pytest.raises(ValueError):
            xout_acc.xchg(2, bytes(32), 0)
        with pytest.raises(ValueError):
            xin_acc.xchg(29, bytes(4), 0)

    def test_snoop_and_sum32_only_share_one_unit_per_core(self):
        sim = _build_icssg_sim()
        for core_name, only_id, snoop_id in [
            ("pru0", 47, 49),
            ("pru1", 47, 49),
            ("rtu0", 39, 38),
            ("rtu1", 39, 38),
        ]:
            core = sim.cores[core_name]
            assert core.accelerators[only_id].unit is core.accelerators[2].unit
            assert core.accelerators[snoop_id].unit is core.accelerators[2].unit

    def test_cores_have_distinct_sum32_units(self):
        sim = _build_icssg_sim()
        units = {id(sim.cores[name].sum32) for name in ("pru0", "pru1", "rtu0", "rtu1")}
        assert len(units) == 4

    def test_tx_pru_refused_and_cross_core_ids_not_registered(self):
        from xfr.sum32_accelerator import SUM32Accelerator, SUM32Unit

        with pytest.raises(PermissionError):
            SUM32Accelerator(SUM32Unit(), 2, "TX_PRU0")
        with pytest.raises(ValueError):
            SUM32Accelerator(SUM32Unit(), 38, "PRU0")
        with pytest.raises(ValueError):
            SUM32Accelerator(SUM32Unit(), 47, "RTU0")

        sim = _build_icssg_sim()
        sim.set_strict_unsupported_xfr(True)
        # PRU0 does not own RTU's ID 39
        assert sim.load("pru0", "xout 39, &r2, 32\nhalt") == []
        with pytest.raises(UnsupportedXFRError):
            sim.step("pru0")
        # RTU0 does not own PRU's ID 47
        assert sim.load("rtu0", "xout 47, &r2, 32\nhalt") == []
        with pytest.raises(UnsupportedXFRError):
            sim.step("rtu0")

    @pytest.mark.parametrize("target", ["am261x", "am263x", "am62x"])
    @pytest.mark.parametrize("xid", [2, 38, 39, 47, 49])
    def test_icssm_targets_leave_sum32_ids_unsupported(self, sim_config, target, xid):
        sim = Simulator(sim_config(target=target))
        core = sim.cores["pru0"]
        assert core.sum32 is None
        core.strict_unsupported_xfr = True
        op = "xin" if xid == 2 else "xout"
        reg = "&r29, 4" if xid == 2 else "&r2, 32"
        assert core.load_asm(f"{op} {xid}, {reg}\nhalt") == []
        with pytest.raises(UnsupportedXFRError, match=f"absent on {target}"):
            core.step()


# ---------------------------------------------------------------------------
# Assembly tests on the simulator
# ---------------------------------------------------------------------------

class TestSUM32Assembly:
    @pytest.mark.parametrize("core_name,xout_id", [
        ("pru0", 47),
        ("pru0", 49),
        ("pru1", 47),
        ("rtu0", 39),
        ("rtu0", 38),
        ("rtu1", 39),
    ])
    def test_single_32_byte_block_checksum(self, core_name, xout_id):
        sim = _build_icssg_sim()
        payload = bytes((i * 17 + 3) & 0xFF for i in range(32))
        _write_bytes_to_shared(sim, 0x10000, payload)
        asm = f"""
            ldi32 r10, 0x10000
            lbbo &r2, r10, 0, 32
            xout {xout_id}, &r2, 32
            nop
            nop
            nop
            xin 2, &r29, 4
            ; Fold 32-bit sum in r29 to 16-bit RFC 1071 UDP checksum in r28.w0
            ; Note: in PRU syntax .w2 is bits [31:16] (.w1 is [23:8])
            add r28.w0, r29.w0, r29.w2
            adc r28.w0, r28.w0, 0
            ldi r27.w0, 0xFFFF
            xor r28.w0, r28.w0, r27.w0
            ; Second read after self-clear must return 0 in r26
            xin 2, &r29, 4
            mov r26, r29
            halt
        """
        assert sim.load(core_name, asm) == []
        sim.cores[core_name].run(100)
        regs = sim.registers(core_name)
        assert regs[26] == 0
        assert regs[28] & 0xFFFF == _hand_udp_checksum_reference(payload)

    @pytest.mark.parametrize("length", [1, 3, 5, 7, 13, 31, 33, 45, 63, 77])
    def test_non_multiple_lengths_match_python_reference(self, length):
        """Assembly pads tail bytes to 32B blocks and matches hand-written Python."""
        sim = _build_icssg_sim()
        payload = bytes(((i * 31 + 11) & 0xFF) for i in range(length))
        # Store payload in shared RAM followed by zeros up to next 32B boundary
        padded_len = ((length + 31) // 32) * 32
        _write_bytes_to_shared(sim, 0x10000, payload + bytes(padded_len - length))
        blocks = padded_len // 32

        asm = f"""
            ldi32 r10, 0x10000
            ldi r11, {blocks}
        loop_blk:
            lbbo &r2, r10, 0, 32
            xout 47, &r2, 32
            add r10, r10, 32
            sub r11, r11, 1
            qbne loop_blk, r11, 0
            nop
            nop
            nop
            xin 2, &r29, 4
            mov r25, r29
            add r28.w0, r29.w0, r29.w2
            adc r28.w0, r28.w0, 0
            ldi r27.w0, 0xFFFF
            xor r28.w0, r28.w0, r27.w0
            halt
        """
        assert sim.load("pru0", asm) == []
        sim.cores["pru0"].run(500)
        regs = sim.registers("pru0")
        assert regs[25] == _hand_sum32_reference(payload)
        assert regs[28] & 0xFFFF == _hand_udp_checksum_reference(payload)

    def test_carry_fold_with_all_ff_non_multiple_length(self):
        """35 bytes of 0xFF exercises carry into R29.w2 and end-around carry."""
        sim = _build_icssg_sim()
        payload = b"\xFF" * 35
        _write_bytes_to_shared(sim, 0x10000, payload + bytes(64 - len(payload)))
        asm = """
            ldi32 r10, 0x10000
            lbbo &r2, r10, 0, 32
            xout 47, &r2, 32
            lbbo &r2, r10, 32, 32
            xout 47, &r2, 32
            nop
            nop
            nop
            xin 2, &r29, 4
            mov r25, r29
            add r28.w0, r29.w0, r29.w2
            adc r28.w0, r28.w0, 0
            ; Second fold handles carry from the first add + adc
            adc r28.w0, r28.w0, 0
            ldi r27.w0, 0xFFFF
            xor r28.w0, r28.w0, r27.w0
            halt
        """
        assert sim.load("pru0", asm) == []
        sim.cores["pru0"].run(100)
        regs = sim.registers("pru0")
        assert regs[25] == _hand_sum32_reference(payload)
        assert regs[28] & 0xFFFF == _hand_udp_checksum_reference(payload)

    def test_snoop_and_only_accumulate_together(self):
        sim = _build_icssg_sim()
        b0 = bytes((i + 1) for i in range(32))
        b1 = bytes((i + 101) for i in range(32))
        _write_bytes_to_shared(sim, 0x10000, b0 + b1)
        asm = """
            ldi32 r10, 0x10000
            lbbo &r2, r10, 0, 32
            xout 49, &r2, 32
            lbbo &r2, r10, 32, 32
            xout 47, &r2, 32
            nop
            nop
            nop
            xin 2, &r29, 4
            halt
        """
        assert sim.load("pru0", asm) == []
        sim.cores["pru0"].run(100)
        assert sim.registers("pru0")[29] == _hand_sum32_reference(b0 + b1)

    def test_existing_programs_unaffected_when_sum32_unused(self):
        sim = _build_icssg_sim()
        assert sim.load("pru0", "ldi r2, 0x1234\nadd r3, r2, 5\nhalt") == []
        sim.cores["pru0"].run(20)
        assert sim.registers("pru0")[3] == 0x1239
        assert sim.cores["pru0"].counters.cycles == 3

    def test_fixed_hand_computed_vector_literal(self):
        """Hand-computed 32-byte vector 0x01..0x20 verifies the 32-bit end-around-carry sum literally."""
        sim = _build_icssg_sim()
        payload = bytes(range(1, 33))
        _write_bytes_to_shared(sim, 0x10000, payload)
        asm = """
            ldi32 r10, 0x10000
            lbbo &r2, r10, 0, 32
            xout 47, &r2, 32
            nop
            nop
            nop
            xin 2, &r29, 4
            add r28.w0, r29.w0, r29.w2
            adc r28.w0, r28.w0, 0
            ldi r27.w0, 0xFFFF
            xor r28.w0, r28.w0, r27.w0
            halt
        """
        assert sim.load("pru0", asm) == []
        sim.cores["pru0"].run(100)
        regs = sim.registers("pru0")
        # Word sum with end-around carry = 0x90888078 (as read on an AM2434); folded = 0x1101; ~0x1101 = 0xEEFE
        assert regs[29] == 0x90888078
        assert regs[28] & 0xFFFF == 0xEEFE


# ---------------------------------------------------------------------------
# Reset, deepcopy, and UI step-back snapshot
# ---------------------------------------------------------------------------

class TestSUM32Lifecycle:
    def test_hard_reset_and_core_reset_clear_sum(self):
        sim = _build_icssg_sim()
        assert sim.load("pru0", "ldi r2, 0x1111\nxout 47, &r2, 32\nhalt") == []
        assert sim.load("pru1", "ldi r2, 0x2222\nxout 47, &r2, 32\nhalt") == []
        sim.cores["pru0"].run(10)
        sim.cores["pru1"].run(10)
        assert sim.cores["pru0"].sum32.sum == 0x1111
        assert sim.cores["pru1"].sum32.sum == 0x2222

        sim.reset("pru0")
        assert sim.cores["pru0"].sum32.sum == 0
        assert sim.cores["pru1"].sum32.sum == 0x2222

        sim.hard_reset()
        assert sim.cores["pru1"].sum32.sum == 0

    def test_deepcopy_isolates_sum32(self):
        sim = _build_icssg_sim()
        sim.cores["pru0"].accelerators[47].xout(2, b"\x05\x00" + bytes(30), 0)
        cloned = copy.deepcopy(sim)
        cloned.cores["pru0"].accelerators[47].xout(2, b"\x07\x00" + bytes(30), 0)
        assert sim.cores["pru0"].sum32.sum == 5
        assert cloned.cores["pru0"].sum32.sum == 12

    def test_ui_snapshot_restore_replays_sum32(self, monkeypatch):
        from ui import server

        sim = _build_icssg_sim()
        monkeypatch.setattr(server, "sim", sim)
        assert sim.load("pru0", "ldi r2, 9\nxout 47, &r2, 32\nxin 2, &r29, 4\nhalt") == []
        sim.step("pru0")  # LDI
        sim.step("pru0")  # XOUT -> non-zero sum (9)
        assert sim.cores["pru0"].sum32.sum == 9
        saved = server._snapshot("pru0")
        sim.step("pru0")  # XIN (clears sum to 0, writes 9 to R29)
        assert sim.registers("pru0")[29] == 9
        assert sim.cores["pru0"].sum32.sum == 0

        server._restore("pru0", saved)
        assert sim.cores["pru0"].sum32.sum == 9
        assert sim.registers("pru0")[29] == 0
        sim.step("pru0")  # XIN replays and returns 9
        assert sim.registers("pru0")[29] == 9
        assert sim.cores["pru0"].sum32.sum == 0
