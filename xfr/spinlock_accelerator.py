"""PRU_ICSSG Spinlock hardware accelerator (broadside ID 0x90).

Hardware reference: AM64x/AM243x TRM (SPRUIM2J)
  * Table 6-60 "Hardware Module Broadside ID Mapping":
    ``XFR2SPIN | 0x90 | 1 copy per PRU_ICSSG system``.
  * Section 6.4.6.2.9 "PRU_ICSSG Spinlock":
    64 ownership flags shared across SLICE0 and SLICE1 within a PRU_ICSSG
    subsystem.
  * Section 6.4.6.2.9.1 "PRU0/1 and RTU_PRU0/1 Spinlock Interface" and
    Table 6-98 "PRU registers to Spinlock Mapping":
      - ``R1.b0[5-0]`` (Always exported): ``own_req_vector[5:0]``, selects
        which of the 64 flags (0..63) to arbitrate or clear.
      - ``R1.b3[0]`` (XIN, ``INT_SPIN_ID = 0x90``): ``own_req`` asserts and
        arbitrates the selected flag; ``own_req_status`` returns ``0h``
        (not owned/lost) or ``1h`` (owned/won).
      - ``R1.b0`` / ``R1.b3`` (XOUT, ``INT_SPIN_ID = 0x90``): ``own_req_clr``
        clears the flag selected by ``R1.b0/own_req_vector``.
  * Section 6.4.6.2.8.1.1 (Task Manager event table): ``SPINLOCK_FEED_REQ[63:0]``
    asserts when a spinlock transitions from 1 (owned) to 0 (freed).

Assumptions where SPRUIM2J Section 6.4.6.2.9 / Table 6-98 is silent or contradicts itself:
  1. XIN register operand: Section 6.4.6.2.9 prose mentions "XIN of R1.b0"
     while Table 6-98 assigns ``R1.b3[0]`` (``own_req_status``). This model
     follows Table 6-98 and accepts ``XIN 0x90, &R1.b3, 1`` only.
  2. XOUT register operand: Table 6-98's "PRU Register" column lists ``R1.b0``
     for ``INT_SPIN_ID 0x90`` XOUT while its "Description" column says
     "during the XOUT R1.b3 transaction". Both ``&R1.b0, 1`` and ``&R1.b3, 1``
     are accepted, using ``R1.b0[5:0]`` as the selected flag.
  3. Who may release: Table 6-98 does not explicitly state what happens when a
     non-owner asserts ``own_req_clr``. Only the current owner of a flag may
     release it; an XOUT from any other core (or on an unowned flag) leaves
     ownership unchanged and increments :attr:`SpinlockBank.ignored_releases`.
  4. Re-acquisition by owner: If the core that already owns a flag executes
     ``XIN 0x90, &r1.b3, 1`` for that flag, ``R1.b3[0]`` returns ``1``
     ("1h: owned/won").
  5. Response latency: Section 6.4.6.2.9 notes a "2 clock cycle response of
     Spinlock status" without specifying a stall rule for ``XIN 0x90``;
     arbitration completes immediately in the executing step.
  6. Interrupt routing: When an owned flag is released via XOUT (1 -> 0), bit
     ``flag`` is recorded in :attr:`SpinlockBank.freed_flags` (sticky status,
     standing in for the 1-clock ``SPINLOCK_FEED_REQ`` pulse) and
     :attr:`SpinlockBank.on_freed` is invoked if set. INTC routing for
     ``SPINLOCK_FEED_REQ[63:0]`` is not connected yet.
  7. Single-core reset: Section 6.4.6.2.9 is silent on per-core reset;
     ``release_owner()`` drops flags owned by the reset core without setting
     :attr:`SpinlockBank.freed_flags` or calling :attr:`SpinlockBank.on_freed`.
"""

from __future__ import annotations

from typing import Callable

from core.registers import RegisterFile
from xfr.accelerator import Accelerator

SPINLOCK_INT_ID = 0x90     # Table 6-60 / Table 6-98: INT_SPIN_ID
SPINLOCK_FLAG_COUNT = 64   # 64 ownership flags (0..63), Section 6.4.6.2.9
SPINLOCK_FLAG_MASK = 0x3F  # R1.b0[5:0]


def _check_flag(flag: int) -> int:
    if not 0 <= flag < SPINLOCK_FLAG_COUNT:
        raise ValueError(
            f"Spinlock flag index must be in 0..{SPINLOCK_FLAG_COUNT - 1} "
            f"(SPRUIM2J Section 6.4.6.2.9); got {flag}"
        )
    return flag


class SpinlockBank:
    """Subsystem-wide 64-flag spinlock state shared across ICSSG cores."""

    def __init__(self) -> None:
        self._owners: list[str | None] = [None] * SPINLOCK_FLAG_COUNT
        # Sticky 64-bit status flag and hook for SPINLOCK_FEED_REQ[63:0] (1 -> 0).
        # INTC routing is not connected yet.
        self.freed_flags: int = 0
        self.ignored_releases: int = 0
        self.on_freed: Callable[[int], None] | None = None

    def owner(self, flag: int) -> str | None:
        """Return the current owning core name for *flag*, or ``None`` if free."""
        return self._owners[_check_flag(flag)]

    def is_owned(self, flag: int) -> bool:
        """Return whether *flag* is currently owned by any core."""
        return self.owner(flag) is not None

    def acquire(self, flag: int, requester: str) -> bool:
        """Arbitrate *flag* for *requester*; return True if owned/won."""
        idx = _check_flag(flag)
        current = self._owners[idx]
        if current is None:
            self._owners[idx] = requester
            return True
        return current == requester

    def release(self, flag: int, requester: str) -> bool:
        """Release *flag* only if *requester* is its current owner."""
        idx = _check_flag(flag)
        if self._owners[idx] != requester:
            self.ignored_releases += 1
            return False
        self._owners[idx] = None
        self.freed_flags |= 1 << idx
        if self.on_freed is not None:
            self.on_freed(idx)
        return True

    def release_owner(self, requester: str) -> None:
        """Clear all flags owned by *requester* (used on single-core reset)."""
        for idx, current in enumerate(self._owners):
            if current == requester:
                self._owners[idx] = None

    def reset(self) -> None:
        """Reset all 64 ownership flags and status counters to power-on state."""
        self._owners = [None] * SPINLOCK_FLAG_COUNT
        self.freed_flags = 0
        self.ignored_releases = 0

    def snapshot(self) -> dict:
        """Capture shared lock ownership and status flags."""
        return {
            "owners": list(self._owners),
            "freed_flags": self.freed_flags,
            "ignored_releases": self.ignored_releases,
        }

    def restore(self, state: dict) -> None:
        """Restore shared lock ownership and status flags."""
        self._owners = list(state["owners"])
        self.freed_flags = int(state["freed_flags"])
        self.ignored_releases = int(state.get("ignored_releases", 0))


class SpinlockAccelerator(Accelerator):
    """Per-core broadside endpoint (XFR ID 0x90) backed by :class:`SpinlockBank`."""

    DEVICE_ID = SPINLOCK_INT_ID

    def __init__(self, register_file: RegisterFile, bank: SpinlockBank,
                 core_name: str) -> None:
        self._regs = register_file
        self.bank = bank
        self.core_name = core_name

    def _selected_flag(self) -> int:
        # Table 6-98: R1.b0[5-0] is always exported to own_req_vector[5:0].
        return self._regs.read_full(1) & SPINLOCK_FLAG_MASK

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        if start_reg != 1 or start_byte != 3 or length != 1:
            raise ValueError(
                "Spinlock 0x90 XIN must target &R1.b3 for 1 byte "
                "(SPRUIM2J Table 6-98: R1.b3[0] own_req_status)"
            )
        won = self.bank.acquire(self._selected_flag(), self.core_name)
        return b"\x01" if won else b"\x00"

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        # Table 6-98 lists R1.b0 in PRU Register and R1.b3 in Description; accept both.
        if start_reg != 1 or start_byte not in (0, 3) or len(data) != 1:
            raise ValueError(
                "Spinlock 0x90 XOUT must transfer 1 byte at &R1.b0 or &R1.b3 "
                "(SPRUIM2J Table 6-98)"
            )
        self.bank.release(self._selected_flag(), self.core_name)

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        raise ValueError(
            "Spinlock 0x90 does not support XCHG "
            "(SPRUIM2J Table 6-98 lists XIN and XOUT only)"
        )

    def reset(self) -> None:
        self.bank.release_owner(self.core_name)
