"""Tests for crc_example.asm via PRUSimulatorMCP."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mcp_server.server import PRUSimulatorMCP

FRAME = bytes.fromhex("DEADBEEFCAFEBABE")


def _rtl_crc(data: bytes, poly: int, width: int, init: int) -> int:
    """Reference CRC as the RTL holds it: each byte fed LSB-first into an
    MSB-first (non-reflected) shift register with the normal polynomial."""
    mask = (1 << width) - 1
    crc = init
    for byte in data:
        for i in range(8):
            feedback = ((crc >> (width - 1)) ^ (byte >> i)) & 1
            crc = (crc << 1) & mask
            if feedback:
                crc ^= poly
    return crc


class TestCrcExample:
    def setup_method(self):
        self.mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
        with open("source/crc_example.asm") as f:
            self.src = f.read()

    def test_assembles(self):
        result = self.mcp.pru_load(self.src, core="pru0")
        assert result["success"] is True
        assert result["errors"] == []

    def test_crc16_and_crc32_results(self):
        """Run both passes and check the final registers against a reference
        reflected-CRC implementation over the same 8-byte frame."""
        assert self.mcp.pru_load(self.src, core="pru0")["success"]
        run = self.mcp.pru_run_until(core="pru0", max_steps=2000)
        assert run["reason"] == "halted"

        regs = self.mcp.pru_registers(core="pru0")

        expected_crc16 = _rtl_crc(FRAME, 0x8005, 16, 0x0000)
        expected_crc32 = _rtl_crc(FRAME, 0x04C11DB7, 32, 0xFFFFFFFF)

        assert int(regs["r10"], 16) == expected_crc16 == 0xC9D7  # measured on silicon
        assert int(regs["r11"], 16) == expected_crc32 == 0x383AD48D  # measured on silicon

    def test_crc16_result_is_width_invariant(self):
        """Byte-wide and half-word-wide feeding of the same frame must agree.

        The example only exercises the half-word-wide path (see the .asm
        header comment for why the byte-wide "CRC8" path is out of scope),
        but the accelerator itself must still be width-invariant -- verify
        that directly against the CRCAccelerator model.
        """
        from core.registers import RegisterFile
        from xfr.crc_accelerator import CRCAccelerator

        byte_wide = CRCAccelerator(RegisterFile())
        for b in FRAME:
            byte_wide.xout(29, bytes([b]))

        assert self.mcp.pru_load(self.src, core="pru0")["success"]
        self.mcp.pru_run_until(core="pru0", max_steps=2000)
        halfword_wide_result = int(self.mcp.pru_registers(core="pru0")["r10"], 16)

        assert byte_wide.crc_reg == halfword_wide_result


class TestCrcBurstAssembly:
    def test_xout_and_xin_bursts_match_single_register_transfers(self):
        burst_src = """
            zero  &r0, 120
            ldi   r25, 0x01
            ldi32 r28, 0x12345678
            ldi32 r29, 0xEFBEADDE
            xout  1, &r25, 20
            nop
            nop
            xin   1, &r27, 12
            mov   r10, r27
            mov   r11, r28
            mov   r12, r29
            halt
        """
        single_src = """
            zero  &r0, 120
            ldi   r25, 0x01
            xout  1, &r25, 1
            ldi32 r28, 0x12345678
            xout  1, &r28, 4
            ldi32 r29, 0xEFBEADDE
            xout  1, &r29, 4
            nop
            nop
            xin   1, &r27, 4
            mov   r10, r27
            xin   1, &r28, 4
            mov   r11, r28
            xin   1, &r29, 4
            mov   r12, r29
            halt
        """

        mcp_burst = PRUSimulatorMCP(config_path="nonexistent.cfg")
        assert mcp_burst.pru_load(burst_src, core="pru0")["success"]
        assert mcp_burst.pru_run_until(core="pru0", max_steps=100)["reason"] == "halted"
        burst_regs = mcp_burst.pru_registers(core="pru0")

        mcp_single = PRUSimulatorMCP(config_path="nonexistent.cfg")
        assert mcp_single.pru_load(single_src, core="pru0")["success"]
        assert mcp_single.pru_run_until(core="pru0", max_steps=100)["reason"] == "halted"
        single_regs = mcp_single.pru_registers(core="pru0")

        expected = _rtl_crc(FRAME[:4], 0x04C11DB7, 32, 0x12345678)
        assert int(burst_regs["r12"], 16) == expected
        for reg in ("r10", "r11", "r12"):
            assert burst_regs[reg] == single_regs[reg]

    def test_nonzero_byte_offset_write_to_r29_raises_in_assembly(self):
        src = """
            zero  &r0, 120
            ldi   r25, 0x00
            xout  1, &r25, 4
            ldi32 r29, 0xADDE0000
            xout  1, &r29.w2, 2
            halt
        """
        mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
        assert mcp.pru_load(src, core="pru0")["success"]
        with pytest.raises(ValueError, match=r"R29\.b2"):
            mcp.pru_run_until(core="pru0", max_steps=100)
