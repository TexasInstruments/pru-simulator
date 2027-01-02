"""PRU_ICSSG SUM32 hardware accelerator (broadside IDs 2, 38, 39, 47, 49).

Hardware reference: AM64x/AM243x TRM (SPRUIM2J)
  * Table 6-60 "Hardware Module Broadside ID Mapping":
    ``SUM32 | RTU_PRU MAP: 38 for SUM32 + RAM, 39 for SUM32 ONLY |
      PRU MAP: 49 for SUM32 + RAM, 47 for SUM32 ONLY, 02 for results |
      4 copies: 1 for each RTU_PRU1/0, 1 for each PRU1/0``.
    TX_PRU cores have no SUM32 module (Table 6-60 / Section 6.4.6.2.6).
  * Section 6.4.6.2.6 "PRU_ICSSG SUM32 Hardware Accelerator",
    Figure 6-50 "SUM32 Integration", Figure 6-51 "Integration of the PRU
    and SUM32 (Register View)", Table 6-93 "SUM32 XFR ID", and
    Table 6-94 "Register (R2-R9, R29) Descriptions".

Register mapping (Table 6-94):
  * R2 - R9: Data (write only). Always write 32 bytes for SUM32 XFR IDs.
  * R29:     Sum (read only). Always read 4 bytes. Returns the current
             32-bit SUM value; the read event self-clears the SUM to 0.

Assumptions where SPRUIM2J Section 6.4.6.2.6 is silent or contradicts itself:
  1. Accumulation: the TRM does not state the adder. Measured on an AM2434:
     the eight 32-bit words of R2-R9 are added with end-around carry (32-bit
     ones' complement).
  2. Read ID vs prose: Table 6-93 assigns XFR ID 2 to XIN (read) and IDs
     49/47 (PRU) and 38/39 (RTU_PRU) to XOUT (write), while Table 6-91 marks
     49/38 write-only. The prose sentence "An XIN with either mode's Device
     ID will read the SUM32 value" contradicts those tables; this model follows
     Table 6-93 and Table 6-91 (XIN is accepted on ID 2 only).
  3. Pipeline timing: Section 6.4.6.2.6 mentions a 2-cycle operation plus
     1-cycle read pipe ("can see up to 2 cycle stall ... FW must insure 3
     NOPs"). The model accumulates and reads back immediately, so it does not
     catch missing NOPs. Measured on an AM2434: with 0 or 1 NOP between the
     XOUT and the XIN, the XIN returns 0 and the sum is lost; with 2 or more
     it returns the full sum. Firmware should keep the 3 NOPs the TRM asks for.
  4. BS RAM snoop mode (IDs 49/38): Broadside RAM itself (IDs 48/30) is not
     modelled in this simulator, so XOUT to 49/38 updates SUM32 without writing
     to a separate BS RAM backing store.
"""

from __future__ import annotations

from xfr.accelerator import Accelerator

# Table 6-60 / Table 6-93 broadside IDs
SUM32_RESULT_ID = 0x02      # 2: XIN sum result (Both PRU & RTU_PRU)
SUM32_PRU_SNOOP_ID = 49     # 0x31: XOUT BS RAM + SUM32 snoop (PRU)
SUM32_PRU_ONLY_ID = 47      # 0x2F: XOUT SUM32 only (PRU)
SUM32_RTU_SNOOP_ID = 38     # 0x26: XOUT BS RAM + SUM32 snoop (RTU_PRU)
SUM32_RTU_ONLY_ID = 39      # 0x27: XOUT SUM32 only (RTU_PRU)

SUM32_PRU_CORE_NAMES = frozenset({"PRU0", "PRU1"})
SUM32_RTU_CORE_NAMES = frozenset({"RTU0", "RTU1"})

SUM32_WRITE_BYTES = 32      # Table 6-94: R2-R9 always write 32 bytes
SUM32_READ_BYTES = 4        # Table 6-94: R29 always read 4 bytes


def _allowed_ids_for_core(core_name: str) -> tuple[int, ...]:
    if core_name in SUM32_PRU_CORE_NAMES:
        return (SUM32_RESULT_ID, SUM32_PRU_ONLY_ID, SUM32_PRU_SNOOP_ID)
    if core_name in SUM32_RTU_CORE_NAMES:
        return (SUM32_RESULT_ID, SUM32_RTU_ONLY_ID, SUM32_RTU_SNOOP_ID)
    raise PermissionError(
        "SUM32 is integrated on PRU0/1 and RTU_PRU0/1 only "
        "(SPRUIM2J Table 6-60 / Section 6.4.6.2.6); "
        f"core '{core_name}' has no SUM32 module"
    )


class SUM32Unit:
    """Dedicated per-core 32-bit SUM accumulator shared by its SUM32 XFR IDs."""

    def __init__(self) -> None:
        self.sum: int = 0

    def accumulate(self, data: bytes) -> None:
        """Add eight 32-bit little-endian words with end-around carry."""
        if len(data) != SUM32_WRITE_BYTES:
            raise ValueError(
                f"SUM32 requires {SUM32_WRITE_BYTES} bytes (SPRUIM2J Table 6-94); "
                f"got {len(data)}"
            )
        total = self.sum + sum(
            int.from_bytes(data[offset:offset + 4], "little")
            for offset in range(0, SUM32_WRITE_BYTES, 4)
        )
        # End-around carry, as measured on an AM2434.
        while total >> 32:
            total = (total & 0xFFFFFFFF) + (total >> 32)
        self.sum = total

    def read_and_clear(self) -> bytes:
        """Return the 32-bit SUM value (little-endian) and self-clear to 0."""
        value = self.sum
        self.sum = 0
        return value.to_bytes(SUM32_READ_BYTES, "little")

    def reset(self) -> None:
        """Reset SUM32 accumulator to power-on default (0)."""
        self.sum = 0

    def snapshot(self) -> dict:
        """Capture SUM32 accumulator state."""
        return {"sum": self.sum}

    def restore(self, state: dict) -> None:
        """Restore SUM32 accumulator state."""
        self.sum = int(state["sum"]) & 0xFFFFFFFF


class SUM32Accelerator(Accelerator):
    """Broadside interface adapter for one core's SUM32 XFR ID."""

    DEVICE_ID = SUM32_RESULT_ID

    def __init__(self, unit: SUM32Unit, device_id: int, core_name: str) -> None:
        allowed_ids = _allowed_ids_for_core(core_name)
        if device_id not in allowed_ids:
            raise ValueError(
                f"SUM32 XFR ID {device_id} (0x{device_id:02X}) is not mapped to "
                f"core '{core_name}' (SPRUIM2J Table 6-93); valid IDs: {allowed_ids}"
            )
        self.DEVICE_ID = device_id
        self.core_name = core_name
        self.unit = unit

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        if self.DEVICE_ID == SUM32_RESULT_ID:
            raise ValueError(
                "SUM32 XFR ID 2 is XIN-only for reading R29 "
                "(SPRUIM2J Table 6-93 / Table 6-94)"
            )
        if start_reg != 2 or start_byte != 0 or len(data) != SUM32_WRITE_BYTES:
            raise ValueError(
                "SUM32 XOUT must transfer 32 bytes starting at &R2.b0 "
                "(SPRUIM2J Table 6-94: R2-R9 always write 32 Bytes)"
            )
        self.unit.accumulate(data)

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        if self.DEVICE_ID != SUM32_RESULT_ID:
            raise ValueError(
                f"SUM32 write XFR ID {self.DEVICE_ID} (0x{self.DEVICE_ID:02X}) "
                "is XOUT-only; use XFR ID 2 to XIN R29 "
                "(SPRUIM2J Table 6-93 / Table 6-91)"
            )
        if start_reg != 29 or start_byte != 0 or length != SUM32_READ_BYTES:
            raise ValueError(
                "SUM32 XIN must read 4 bytes into &R29.b0 "
                "(SPRUIM2J Table 6-94: R29 always read 4 Bytes)"
            )
        return self.unit.read_and_clear()

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        raise ValueError(
            f"SUM32 XFR ID {self.DEVICE_ID} (0x{self.DEVICE_ID:02X}) "
            "does not support XCHG (SPRUIM2J Section 6.4.6.2.6)"
        )

    def reset(self) -> None:
        self.unit.reset()

    def snapshot(self) -> dict:
        """Capture the underlying SUM32 unit state."""
        return self.unit.snapshot()

    def restore(self, state: dict) -> None:
        """Restore the underlying SUM32 unit state."""
        self.unit.restore(state)


def attach_sum32(core) -> SUM32Unit | None:
    """Attach one SUM32 unit to *core* if Table 6-60 / 6.4.6.2.6 provides one."""
    if core.name not in SUM32_PRU_CORE_NAMES and core.name not in SUM32_RTU_CORE_NAMES:
        return None
    unit = SUM32Unit()
    for device_id in _allowed_ids_for_core(core.name):
        if device_id in core.capabilities.broadside_ids:
            core.accelerators[device_id] = SUM32Accelerator(unit, device_id, core.name)
    return unit
