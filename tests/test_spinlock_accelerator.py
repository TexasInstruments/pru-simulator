"""Tests for the PRU_ICSSG Spinlock hardware accelerator (XFR ID 0x90)."""

import copy

import pytest

from core.pru_core import UnsupportedXFRError
from simulator import Simulator


def _build_icssg_sim() -> Simulator:
    return Simulator()


# ---------------------------------------------------------------------------
# Unit tests: interface mapping, ownership, release rules, freed hook
# ---------------------------------------------------------------------------

class TestSpinlockUnit:
    def test_register_mapping_and_all_64_flags(self):
        sim = _build_icssg_sim()
        pru0 = sim.cores["pru0"]
        acc0 = pru0.accelerators[0x90]

        for flag in range(64):
            pru0.registers.write(1, 0, 8, flag)
            # Acquire via XIN 0x90, &r1.b3, 1 -> R1.b3[0] = 1
            assert acc0.xin(1, 1, 3) == b"\x01"
            assert sim.spinlock.owner(flag) == "PRU0"
            # Re-check by same owner -> still 1 (owned/won)
            assert acc0.xin(1, 1, 3) == b"\x01"

        # R1.b0[5:0] masks upper bits (flag 64 aliases to flag 0)
        pru0.registers.write(1, 0, 8, 0xC0)
        assert acc0.xin(1, 1, 3) == b"\x01"

        # Release all 64 flags via XOUT 0x90, &r1.b3, 1
        for flag in range(64):
            pru0.registers.write(1, 0, 8, flag)
            acc0.xout(1, b"\x00", 3)
            assert sim.spinlock.owner(flag) is None

    def test_xout_accepts_r1_b0_and_r1_b3(self):
        sim = _build_icssg_sim()
        pru0 = sim.cores["pru0"]
        acc0 = pru0.accelerators[0x90]

        pru0.registers.write(1, 0, 8, 5)
        assert acc0.xin(1, 1, 3) == b"\x01"
        acc0.xout(1, bytes([5]), 0)  # Table 6-98 PRU Register column R1.b0
        assert sim.spinlock.owner(5) is None

        assert acc0.xin(1, 1, 3) == b"\x01"
        acc0.xout(1, b"\x00", 3)    # Table 6-98 Description text R1.b3
        assert sim.spinlock.owner(5) is None

    def test_who_may_release_only_owner_can_clear(self):
        sim = _build_icssg_sim()
        pru0 = sim.cores["pru0"]
        pru1 = sim.cores["pru1"]
        rtu0 = sim.cores["rtu0"]

        pru0.registers.write(1, 0, 8, 7)
        pru1.registers.write(1, 0, 8, 7)
        rtu0.registers.write(1, 0, 8, 7)

        assert pru0.accelerators[0x90].xin(1, 1, 3) == b"\x01"
        assert pru1.accelerators[0x90].xin(1, 1, 3) == b"\x00"
        assert rtu0.accelerators[0x90].xin(1, 1, 3) == b"\x00"

        # Non-owners cannot release flag 7
        pru1.accelerators[0x90].xout(1, b"\x00", 3)
        rtu0.accelerators[0x90].xout(1, bytes([7]), 0)
        assert sim.spinlock.owner(7) == "PRU0"
        assert sim.spinlock.ignored_releases == 2

        # Owner can release flag 7, then PRU1 can acquire it
        pru0.accelerators[0x90].xout(1, b"\x00", 3)
        assert sim.spinlock.owner(7) is None
        assert pru1.accelerators[0x90].xin(1, 1, 3) == b"\x01"
        assert sim.spinlock.owner(7) == "PRU1"

    def test_freed_hook_and_status_bitmask(self):
        sim = _build_icssg_sim()
        freed_events = []
        sim.spinlock.on_freed = freed_events.append

        pru0 = sim.cores["pru0"]
        pru1 = sim.cores["pru1"]
        pru0.registers.write(1, 0, 8, 12)
        pru1.registers.write(1, 0, 8, 12)

        pru0.accelerators[0x90].xin(1, 1, 3)
        # Non-owner release must not fire freed hook
        pru1.accelerators[0x90].xout(1, b"\x00", 3)
        assert freed_events == []
        assert sim.spinlock.freed_flags == 0

        # Owner release transitions 1 -> 0 and records SPINLOCK_FEED_REQ hook
        pru0.accelerators[0x90].xout(1, b"\x00", 3)
        assert freed_events == [12]
        assert sim.spinlock.freed_flags == (1 << 12)

    @pytest.mark.parametrize("start_reg,start_byte,length", [
        (0, 3, 1),
        (1, 0, 1),
        (1, 0, 4),
        (1, 3, 2),
    ])
    def test_xin_rejects_invalid_register_or_length(self, start_reg, start_byte, length):
        sim = _build_icssg_sim()
        acc = sim.cores["pru0"].accelerators[0x90]
        with pytest.raises(ValueError):
            acc.xin(start_reg, length, start_byte)

    @pytest.mark.parametrize("start_reg,start_byte,length", [
        (0, 0, 1),
        (1, 1, 1),
        (1, 2, 1),
        (1, 0, 4),
        (1, 3, 2),
    ])
    def test_xout_rejects_invalid_register_or_length(self, start_reg, start_byte, length):
        sim = _build_icssg_sim()
        acc = sim.cores["pru0"].accelerators[0x90]
        with pytest.raises(ValueError):
            acc.xout(start_reg, bytes(length), start_byte)

    def test_xchg_is_rejected(self):
        sim = _build_icssg_sim()
        acc = sim.cores["pru0"].accelerators[0x90]
        with pytest.raises(ValueError):
            acc.xchg(1, b"\x00", 3)

    def test_bank_reset_clears_owners_and_status_counters(self):
        from xfr.spinlock_accelerator import SpinlockBank

        bank = SpinlockBank()
        assert bank.acquire(5, "PRU0") is True
        assert bank.release(5, "PRU0") is True
        assert bank.acquire(6, "PRU1") is True
        assert bank.release(6, "PRU0") is False
        assert bank.freed_flags == (1 << 5)
        assert bank.ignored_releases == 1

        bank.reset()
        assert bank.owner(5) is None
        assert bank.owner(6) is None
        assert bank.freed_flags == 0
        assert bank.ignored_releases == 0

    @pytest.mark.parametrize("target", ["am261x", "am263x", "am62x"])
    def test_icssm_targets_leave_spinlock_unsupported(self, sim_config, target):
        sim = Simulator(sim_config(target=target))
        assert getattr(sim, "spinlock", None) is None
        core = sim.cores["pru0"]
        core.strict_unsupported_xfr = True
        assert core.load_asm("ldi r1.b0, 0\nxin 0x90, &r1.b3, 1\nhalt") == []
        core.step()
        with pytest.raises(UnsupportedXFRError, match=f"absent on {target}"):
            core.step()


# ---------------------------------------------------------------------------
# Assembly & paced multi-core contention tests
# ---------------------------------------------------------------------------

class TestSpinlockPacedContention:
    def test_two_paced_cores_contend_with_single_owner_and_mutual_exclusion(self):
        """PRU0 and PRU1 contend via step_paced for flag 3 while incrementing a shared counter."""
        sim = _build_icssg_sim()
        # Shared RAM 0x10000: counter (4B)
        # Shared RAM 0x10004: pru0 inside-critical-section flag (4B)
        # Shared RAM 0x10008: pru1 inside-critical-section flag (4B)
        # Shared RAM 0x1000C: mutual-exclusion violation count (4B)
        # Shared RAM 0x10010: total spin-retry (lost arbitration) count (4B)
        sim.memory.write(0x10000, bytes(20))

        def make_worker_asm(my_flag_off: int, peer_flag_off: int, iters: int) -> str:
            return f"""
                ldi32 r10, 0x10000
                ldi r11, {iters}
                ldi r12, 1
                ldi r13, 0
                ldi r1.b0, 3
            loop_iter:
            acquire:
                xin 0x90, &r1.b3, 1
                qbbs acquired, r1.b3, 0
                add r16, r16, 1
                qba acquire
            acquired:
                ; Mark self inside CS
                sbbo &r12, r10, {my_flag_off}, 4
                ; Check if peer is simultaneously inside CS
                lbbo &r14, r10, {peer_flag_off}, 4
                qbeq no_overlap, r14, 0
                lbbo &r15, r10, 12, 4
                add r15, r15, 1
                sbbo &r15, r10, 12, 4
            no_overlap:
                ; Non-atomic read-modify-write protected by spinlock
                lbbo &r15, r10, 0, 4
                add r15, r15, 1
                sbbo &r15, r10, 0, 4
                ; Clear self inside CS before releasing lock
                sbbo &r13, r10, {my_flag_off}, 4
                xout 0x90, &r1.b3, 1
                sub r11, r11, 1
                qbne loop_iter, r11, 0
                halt
            """

        assert sim.load("pru0", make_worker_asm(4, 8, 12)) == []
        assert sim.load("pru1", make_worker_asm(8, 4, 12)) == []

        observed_overlap_owners = False
        for _ in range(4000):
            if not sim.cores["pru0"].halted:
                res = sim.step_paced("pru0", "pru1", count=1)
            else:
                res = sim.step_paced("pru1", "pru0", count=1)
            assert res["complete"] is True
            # At any paced point, at most one core may own flag 3
            owner = sim.spinlock.owner(3)
            assert owner in (None, "PRU0", "PRU1")
            p0_cs = int.from_bytes(sim.memory_read(0x10004, 4), "little")
            p1_cs = int.from_bytes(sim.memory_read(0x10008, 4), "little")
            if p0_cs and p1_cs:
                observed_overlap_owners = True
            if sim.cores["pru0"].halted and sim.cores["pru1"].halted:
                break

        assert sim.cores["pru0"].halted and sim.cores["pru1"].halted
        assert not observed_overlap_owners
        violations = int.from_bytes(sim.memory_read(0x1000C, 4), "little")
        counter = int.from_bytes(sim.memory_read(0x10000, 4), "little")
        assert violations == 0
        assert counter == 24
        assert sim.spinlock.owner(3) is None
        # Both cores actually contended for flag 3 (at least one retry occurred)
        assert sim.registers("pru0")[16] + sim.registers("pru1")[16] > 0

    def test_rtu_and_pru_share_spinlock_across_slice(self):
        sim = _build_icssg_sim()
        assert sim.load("rtu0", "ldi r1.b0, 9\nxin 0x90, &r1.b3, 1\nhalt") == []
        assert sim.load("pru1", "ldi r1.b0, 9\nxin 0x90, &r1.b3, 1\nhalt") == []
        sim.cores["rtu0"].run(10)
        sim.cores["pru1"].run(10)
        assert (sim.registers("rtu0")[1] >> 24) & 1 == 1
        assert (sim.registers("pru1")[1] >> 24) & 1 == 0
        assert sim.spinlock.owner(9) == "RTU0"

    def test_assembly_release_via_r1_b0_and_non_owner_cannot_release(self):
        sim = _build_icssg_sim()
        assert sim.load("pru0", "ldi r1.b0, 15\nxin 0x90, &r1.b3, 1\nhalt") == []
        assert sim.load("rtu1", "ldi r1.b0, 15\nxout 0x90, &r1.b0, 1\nhalt") == []
        sim.cores["pru0"].run(10)
        sim.cores["rtu1"].run(10)
        # Non-owner RTU1 could not release PRU0's lock
        assert sim.spinlock.owner(15) == "PRU0"
        assert sim.spinlock.ignored_releases == 1

        # Owner PRU0 releases via XOUT &r1.b0, 1 (without resetting the core)
        assert sim.load("pru0", "ldi r1.b0, 15\nxout 0x90, &r1.b0, 1\nhalt") == []
        sim.cores["pru0"].pc = 0
        sim.cores["pru0"].halted = False
        sim.cores["pru0"].run(10)
        assert sim.spinlock.owner(15) is None
        assert sim.spinlock.freed_flags & (1 << 15)


# ---------------------------------------------------------------------------
# Reset, deepcopy, and UI step-back snapshot
# ---------------------------------------------------------------------------

class TestSpinlockLifecycle:
    def test_single_core_reset_releases_only_that_cores_locks(self):
        sim = _build_icssg_sim()
        sim.cores["pru0"].registers.write(1, 0, 8, 1)
        sim.cores["pru1"].registers.write(1, 0, 8, 2)
        assert sim.cores["pru0"].accelerators[0x90].xin(1, 1, 3) == b"\x01"
        assert sim.cores["pru1"].accelerators[0x90].xin(1, 1, 3) == b"\x01"

        # Trigger a release (sets freed_flags) and a non-owner XOUT (bumps ignored_releases)
        sim.cores["pru0"].accelerators[0x90].xout(1, b"\x00", 3)
        sim.cores["pru0"].registers.write(1, 0, 8, 2)
        sim.cores["pru0"].accelerators[0x90].xout(1, b"\x00", 3)
        assert sim.spinlock.freed_flags == (1 << 1)
        assert sim.spinlock.ignored_releases == 1

        sim.cores["pru0"].registers.write(1, 0, 8, 1)
        assert sim.cores["pru0"].accelerators[0x90].xin(1, 1, 3) == b"\x01"
        sim.reset("pru0")
        assert sim.spinlock.owner(1) is None
        assert sim.spinlock.owner(2) == "PRU1"

        sim.hard_reset()
        assert sim.spinlock.owner(2) is None
        assert sim.spinlock.freed_flags == 0
        assert sim.spinlock.ignored_releases == 0

    def test_deepcopy_keeps_shared_lock_state_consistent_without_aliasing(self):
        sim = _build_icssg_sim()
        sim.cores["pru0"].registers.write(1, 0, 8, 4)
        assert sim.cores["pru0"].accelerators[0x90].xin(1, 1, 3) == b"\x01"

        cloned = copy.deepcopy(sim)
        assert cloned.spinlock is not sim.spinlock
        assert cloned.spinlock.owner(4) == "PRU0"
        # All cloned cores share the cloned lock bank
        assert cloned.cores["pru0"].accelerators[0x90].bank is cloned.spinlock
        assert cloned.cores["pru1"].accelerators[0x90].bank is cloned.spinlock

        # Mutate cloned lock state: original must stay untouched
        cloned.cores["pru0"].accelerators[0x90].xout(1, b"\x00", 3)
        cloned.cores["pru1"].registers.write(1, 0, 8, 4)
        assert cloned.cores["pru1"].accelerators[0x90].xin(1, 1, 3) == b"\x01"

        assert sim.spinlock.owner(4) == "PRU0"
        assert cloned.spinlock.owner(4) == "PRU1"

    def test_ui_snapshot_restore_preserves_shared_lock_state(self, monkeypatch):
        from ui import server

        sim = _build_icssg_sim()
        monkeypatch.setattr(server, "sim", sim)
        assert sim.load("pru0", "ldi r1.b0, 2\nxin 0x90, &r1.b3, 1\nxout 0x90, &r1.b3, 1\nhalt") == []
        assert sim.load("pru1", "ldi r1.b0, 2\nxin 0x90, &r1.b3, 1\nhalt") == []

        sim.step("pru0")  # ldi r1.b0, 2
        sim.step("pru0")  # xin 0x90 -> PRU0 owns flag 2
        assert sim.spinlock.owner(2) == "PRU0"
        snap = server._snapshot("pru0")

        sim.step("pru0")  # xout 0x90 -> releases flag 2
        assert sim.spinlock.owner(2) is None
        sim.step("pru1")  # ldi
        sim.step("pru1")  # xin 0x90 -> PRU1 owns flag 2
        assert sim.spinlock.owner(2) == "PRU1"

        server._restore("pru0", snap)
        assert sim.spinlock.owner(2) == "PRU0"
        # PRU1 must not own flag 2 after restore
        assert (sim.registers("pru1")[1] >> 24) & 1 == 0
