"""Unit tests for CRCAccelerator (device_id=1, CRC-16/CRC-32 broadside accelerator).

Register map per AM64x/AM243x TRM Table 6-429: R25=CRC_CFG(W),
R27=CRC_DATA_8_BFLIP(R), R28=CRC_SEED(W)/CRC_DATA_32_BFLIP(R),
R29=CRC_DATA(RW, read resets crc_reg to the seed state).
"""

import struct
import zlib

import pytest

from core.registers import RegisterFile
from xfr.crc_accelerator import CRCAccelerator, _POLY_CRC16_MOD, _POLY_CRC16_STD, _POLY_CRC32


def _rtl_crc(data: bytes, poly: int, width: int, init: int,
             msb_first_data: bool = False) -> int:
    """Reference CRC as the RTL holds it: an MSB-first (non-reflected) shift
    register with the normal polynomial, each byte fed LSB first (or MSB
    first, as CRC-16 CCITT mode does on silicon)."""
    mask = (1 << width) - 1
    crc = init
    order = range(7, -1, -1) if msb_first_data else range(8)
    for byte in data:
        for i in order:
            feedback = ((crc >> (width - 1)) ^ (byte >> i)) & 1
            crc = (crc << 1) & mask
            if feedback:
                crc ^= poly
    return crc


def _reverse_bits(value: int, width: int) -> int:
    result = 0
    for i in range(width):
        if value & (1 << i):
            result |= 1 << (width - 1 - i)
    return result


FRAME = bytes.fromhex("DEADBEEFCAFEBABE")


@pytest.fixture
def crc():
    """Fresh CRCAccelerator wired to a fresh RegisterFile."""
    regs = RegisterFile()
    return CRCAccelerator(regs), regs


# ---------------------------------------------------------------------------
# CRC_CFG (xout R25)
# ---------------------------------------------------------------------------

class TestConfig:
    def test_default_mode_is_crc16_standard(self, crc):
        c, _ = crc
        assert c.crc32_mode is False
        assert c.mod_en is False

    def test_cfg_sets_crc32_mode(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))
        assert c.crc32_mode is True

    def test_cfg_sets_mod_en(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x04]))
        assert c.crc32_mode is False
        assert c.mod_en is True

    def test_cfg_auto_seeds_crc16_to_zero(self, crc):
        c, _ = crc
        c.seed = 0x1234
        c.crc_reg = 0x1234
        c.xout(25, bytes([0x00]))
        assert c.seed == 0x0000
        assert c.crc_reg == 0x0000

    def test_cfg_auto_seeds_crc32_to_all_ones(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))
        assert c.seed == 0xFFFFFFFF
        assert c.crc_reg == 0xFFFFFFFF


# ---------------------------------------------------------------------------
# CRC_SEED (xout R28)
# ---------------------------------------------------------------------------

class TestSeed:
    def test_seed_write_overrides_seed_and_crc_reg(self, crc):
        c, _ = crc
        c.xout(28, struct.pack("<I", 0xBEEF))
        assert c.seed == 0xBEEF
        assert c.crc_reg == 0xBEEF

    def test_seed_masked_to_16_bits_in_crc16_mode(self, crc):
        c, _ = crc
        c.xout(28, struct.pack("<I", 0xDEADBEEF))
        assert c.crc_reg == 0xBEEF

    def test_seed_full_32_bits_in_crc32_mode(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))       # select CRC-32
        c.xout(28, struct.pack("<I", 0xDEADBEEF))
        assert c.crc_reg == 0xDEADBEEF

    def test_seed_2byte_write_accepted_in_crc16_mode(self, crc):
        c, _ = crc
        c.xout(28, struct.pack("<H", 0xABCD))
        assert c.seed == 0xABCD
        assert c.crc_reg == 0xABCD

    def test_seed_short_data_ignored(self, crc):
        c, _ = crc
        c.crc_reg = 0x1111
        c.seed = 0x1111
        c.xout(28, bytes(1))            # 1-byte write -> no seed update
        assert c.crc_reg == 0x1111
        assert c.seed == 0x1111

        c.xout(25, bytes([0x01]))       # CRC-32 mode
        c.xout(28, struct.pack("<H", 0x1234))  # 2-byte write in CRC-32 -> ignored
        assert c.crc_reg == 0xFFFFFFFF
        assert c.seed == 0xFFFFFFFF


# ---------------------------------------------------------------------------
# CRC_DATA writes (xout R29) and correctness vs. reference implementation
# ---------------------------------------------------------------------------

class TestDataWriteCorrectness:
    def test_crc16_standard_byte_at_a_time(self, crc):
        c, _ = crc
        for b in FRAME:
            c.xout(29, bytes([b]))
        expected = _rtl_crc(FRAME, _POLY_CRC16_STD, 16, 0x0000)
        assert c.crc_reg == expected

    def test_crc16_mod_byte_at_a_time(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x04]))       # select mod polynomial
        for b in FRAME:
            c.xout(29, bytes([b]))
        expected = _rtl_crc(FRAME, _POLY_CRC16_MOD, 16, 0x0000, msb_first_data=True)
        assert c.crc_reg == expected

    def test_crc32_word_at_a_time(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))       # select CRC-32
        for i in range(0, len(FRAME), 4):
            c.xout(29, FRAME[i:i + 4])
        expected = _rtl_crc(FRAME, _POLY_CRC32, 32, 0xFFFFFFFF)
        assert c.crc_reg == expected

    def test_crc32_bflip_matches_zlib_crc32_after_final_complement(self, crc):
        """CRC_DATA is the non-reflected register with no final XOR, so the
        32-bit flip (R28 read) complemented equals the textbook CRC-32."""
        c, _ = crc
        c.xout(25, bytes([0x01]))
        for b in FRAME:
            c.xout(29, bytes([b]))
        bflip = struct.unpack("<I", c.xin(28, 4))[0]
        assert (bflip ^ 0xFFFFFFFF) == zlib.crc32(FRAME)

    @pytest.mark.parametrize("width", [1, 2])
    def test_crc16_mod_matches_hardware_on_example_frame(self, crc, width):
        """Measured on AM243x silicon: CCITT mode feeds each byte MSB first
        (plain CRC-16/XMODEM), 0x3684 for byte and half-word writes alike."""
        c, _ = crc
        c.xout(25, bytes([0x04]))
        for i in range(0, len(FRAME), width):
            c.xout(29, FRAME[i:i + width])
        assert struct.unpack("<I", c.xin(29, 4))[0] == 0x3684

    def test_crc16_matches_hardware_on_example_frame(self, crc):
        """Measured on AM243x silicon: crc_example.asm Pass 1 reads 0xC9D7."""
        c, _ = crc
        for i in range(0, len(FRAME), 2):
            c.xout(29, FRAME[i:i + 2])
        assert struct.unpack("<I", c.xin(29, 4))[0] == 0xC9D7

    def test_illegal_length_write_is_ignored(self, crc):
        c, _ = crc
        c.xout(29, bytes([0x01]))
        before = c.crc_reg
        c.xout(29, bytes(3))            # not 1/2/4 bytes -> no documented error bit; ignored
        assert c.crc_reg == before


# ---------------------------------------------------------------------------
# Width invariance: 1x4-byte, 2x2-byte, 4x1-byte writes must converge
# ---------------------------------------------------------------------------

class TestWidthInvariance:
    def test_crc16_standard_byte_vs_halfword_vs_word(self, crc):
        results = []
        for step in (1, 2, 4):
            c = CRCAccelerator(RegisterFile())
            for i in range(0, len(FRAME), step):
                c.xout(29, FRAME[i:i + step])
            results.append(c.crc_reg)
        assert results[0] == results[1] == results[2]

    def test_crc32_byte_vs_word(self, crc):
        results = []
        for step in (1, 4):
            c = CRCAccelerator(RegisterFile())
            c.xout(25, bytes([0x01]))
            for i in range(0, len(FRAME), step):
                c.xout(29, FRAME[i:i + step])
            results.append(c.crc_reg)
        assert results[0] == results[1]


# ---------------------------------------------------------------------------
# Destructive read of CRC_DATA (xin R29) vs. non-resetting bit-flip mirrors
# ---------------------------------------------------------------------------

class TestDestructiveRead:
    def test_reading_crc_data_resets_to_default_seed(self, crc):
        c, _ = crc
        for b in FRAME:
            c.xout(29, bytes([b]))
        assert c.crc_reg != 0
        c.xin(29, 2)
        assert c.crc_reg == 0x0000

    def test_reading_crc_data_resets_to_custom_seed(self, crc):
        c, _ = crc
        c.xout(28, struct.pack("<I", 0xABCD))
        for b in FRAME:
            c.xout(29, bytes([b]))
        c.xin(29, 2)
        assert c.crc_reg == 0xABCD

    def test_reading_crc_data_returns_value_before_reset(self, crc):
        c, _ = crc
        for b in FRAME:
            c.xout(29, bytes([b]))
        expected = c.crc_reg
        result = c.xin(29, 2)
        assert struct.unpack("<H", result)[0] == expected

    def test_reading_bflip_mirrors_does_not_reset(self, crc):
        c, _ = crc
        for b in FRAME:
            c.xout(29, bytes([b]))
        before = c.crc_reg
        c.xin(27, 4)
        c.xin(28, 4)
        assert c.crc_reg == before


# ---------------------------------------------------------------------------
# Bit-flip mirror registers: CRC_DATA_8_BFLIP (R27) / CRC_DATA_32_BFLIP (R28)
# ---------------------------------------------------------------------------

class TestBitFlipMirrors:
    def test_8bit_bflip_reverses_each_byte_independently(self, crc):
        c, _ = crc
        c.crc_reg = 0x12345678
        result = struct.unpack("<I", c.xin(27, 4))[0]
        expected = (
            _reverse_bits(0x12, 8) << 24 |
            _reverse_bits(0x34, 8) << 16 |
            _reverse_bits(0x56, 8) << 8 |
            _reverse_bits(0x78, 8)
        )
        assert result == expected

    def test_32bit_bflip_reverses_the_full_word(self, crc):
        c, _ = crc
        c.crc_reg = 0x12345678
        result = struct.unpack("<I", c.xin(28, 4))[0]
        assert result == _reverse_bits(0x12345678, 32)

    def test_crc16_32bflip_puts_reversed_value_in_upper_half(self, crc):
        """For CRC16, only CRC_DATA_32_BFLIP[31:16] are valid per the TRM."""
        c, _ = crc
        c.crc_reg = 0xC9D7                  # 16-bit CRC value, upper 16 bits are 0
        result = struct.unpack("<I", c.xin(28, 4))[0]
        assert result & 0xFFFF == 0          # lower half stays 0
        assert (result >> 16) == _reverse_bits(0xC9D7, 16)


# ---------------------------------------------------------------------------
# xchg, unknown registers, and reset()
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_xchg_returns_zeros(self, crc):
        c, _ = crc
        assert c.xchg(29, bytes([0x01])) == bytes(1)

    def test_xin_unknown_start_reg_returns_zeros(self, crc):
        c, _ = crc
        assert c.xin(10, 4) == bytes(4)
        assert c.xin(26, 4) == bytes(4)     # R26 is unused/reserved

    def test_reset_clears_all_state(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))       # CRC-32
        c.xout(28, struct.pack("<I", 0xDEAD))
        c.xout(29, bytes([0x01, 0x02, 0x03, 0x04]))
        c.reset()
        assert c.crc32_mode is False
        assert c.mod_en is False
        assert c.seed == 0
        assert c.crc_reg == 0


# ---------------------------------------------------------------------------
# Multi-register bursts and sub-register start_byte offsets
# ---------------------------------------------------------------------------

class TestBurstsAndStartByte:
    def test_xout_burst_r25_to_r29_sets_cfg_seed_and_feeds_data(self, crc):
        c, _ = crc
        seed = 0x12345678
        chunk = FRAME[:4]
        burst = (
            struct.pack("<I", 0x01) +   # R25: CRC_CFG (CRC-32)
            bytes(4) +                  # R26: reserved
            bytes(4) +                  # R27: read-only
            struct.pack("<I", seed) +   # R28: CRC_SEED
            chunk                       # R29: CRC_DATA
        )
        c.xout(25, burst)
        expected = _rtl_crc(chunk, _POLY_CRC32, 32, seed)
        assert c.crc32_mode is True
        assert c.seed == seed
        assert c.crc_reg == expected

    def test_xout_burst_r28_to_r29_with_halfword_data_in_crc16(self, crc):
        c, _ = crc
        seed = 0xBEEF
        chunk = FRAME[:2]
        burst = struct.pack("<I", seed) + chunk
        c.xout(28, burst)
        expected = _rtl_crc(chunk, _POLY_CRC16_STD, 16, seed)
        assert c.seed == seed
        assert c.crc_reg == expected

    def test_xin_burst_r25_to_r29_returns_all_output_regs_and_resets(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))
        c.xout(29, FRAME[:4])
        expected_crc = c.crc_reg
        expected_8bflip = c._data_8_bflip()
        expected_32bflip = c._data_32_bflip()

        raw = c.xin(25, 20)
        r25, r26, r27, r28, r29 = struct.unpack("<5I", raw)
        assert r25 == 0
        assert r26 == 0
        assert r27 == expected_8bflip
        assert r28 == expected_32bflip
        assert r29 == expected_crc
        assert c.crc_reg == 0xFFFFFFFF  # R29 read reset crc_reg to seed

    def test_xin_respects_nonzero_start_byte(self, crc):
        c, _ = crc
        c.xout(25, bytes([0x01]))
        c.xout(29, FRAME[:4])
        expected = c.crc_reg
        upper_half = struct.unpack("<H", c.xin(29, 2, start_byte=2))[0]
        assert upper_half == (expected >> 16)
        assert c.crc_reg == 0xFFFFFFFF

    def test_xout_burst_starting_mid_register_handles_following_regs(self, crc):
        c, _ = crc
        seed = 0xCAFE
        chunk = FRAME[:2]
        # Start at R27.b2 (2 read-only bytes), then R28 (4-byte seed), then R29.w0 (2 bytes).
        burst = bytes(2) + struct.pack("<I", seed) + chunk
        c.xout(27, burst, start_byte=2)
        expected = _rtl_crc(chunk, _POLY_CRC16_STD, 16, seed)
        assert c.seed == seed
        assert c.crc_reg == expected

    def test_burst_past_r29_raises_without_mutating_state(self, crc):
        c, _ = crc
        c.xout(28, struct.pack("<I", 0x1234))
        c.xout(29, FRAME[:2])
        before = c.snapshot()

        with pytest.raises(ValueError, match="R29.b3"):
            c.xout(25, bytes([0x01]) + bytes(23))
        assert c.snapshot() == before

        with pytest.raises(ValueError, match="R29.b3"):
            c.xin(25, 24)
        assert c.snapshot() == before

    @pytest.mark.parametrize("start_reg,start_byte,data", [
        (29, 2, bytes([0xDE, 0xAD])),      # r29.w2
        (29, 1, bytes([0xDE])),            # r29.b1
        (28, 2, bytes([0x34, 0x12])),      # r28.w2
        (28, 1, bytes([0x34])),            # r28.b1
        (28, 2, bytes(6)),                 # burst from r28.b2 spilling into r29
    ])
    def test_xout_nonzero_byte_offset_on_r28_or_r29_raises_without_mutating_state(
        self, crc, start_reg, start_byte, data
    ):
        c, _ = crc
        c.xout(28, struct.pack("<I", 0x1234))
        c.xout(29, FRAME[:2])
        before = c.snapshot()

        with pytest.raises(ValueError, match=f"R{start_reg}\\.b{start_byte}"):
            c.xout(start_reg, data, start_byte=start_byte)
        assert c.snapshot() == before
