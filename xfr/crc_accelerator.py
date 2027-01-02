"""PRU ICSSG CRC16/32 broadside accelerator (device_id=1).

Hardware reference: AM64x/AM243x TRM (SPRUIM2H) Section 6.4.6.2.2.1
"PRU and CRC16/32 Interface", Table 6-429 "CRC Register to PRU Port
Mapping". Same fixed broadside window as the MAC accelerator (R25-R29;
see xfr/mac_accelerator.py) -- the window is shared hardware, selected
per-device by the XIN/XOUT device_id, not a per-accelerator range.

Register mapping:
  R25  CRC_CFG              W(4, byte0 used): bit0=CRC32_ENABLE,
                             bit2=CRC16_MOD_ENABLE. Auto-(re)initializes
                             the seed to the mode default (0x0000_0000 for
                             CRC16, 0xFFFF_FFFF for CRC32) and loads
                             crc_reg from it.
  R26  (unused/reserved -- not part of the documented mapping)
  R27  CRC_DATA_8_BFLIP      R: same byte order as CRC_DATA, each byte's
                             8 bits individually mirrored. No auto reset.
  R28  CRC_SEED              W(4, or W(2) in CRC16 mode): overrides the
                             seed value and reloads crc_reg from it.
                             1/3-byte writes and 2-byte CRC32 writes are
                             currently ignored pending silicon check (TC8).
       CRC_DATA_32_BFLIP     R: full 32-bit mirror of CRC_DATA (bit0<->bit31,
                             etc). No auto reset.
  R29  CRC_DATA              W(1/2/4): pushes data through the engine; a
                             session must use one fixed width throughout.
                             R(1/2/4): current CRC value (crc_out), LSB
                             first -- and, per the TRM, this READ resets
                             crc_reg back to the CRC_SEED state.

Multi-register XOUT/XIN bursts across R25-R29 are split into per-register
slices. Transfers extending past R29.b3 and XOUT writes starting at a
nonzero byte offset inside R28 or R29 raise ValueError before changing
accelerator state.

The RTL bit-reverses each data word and feeds it into an MSB-first
(non-reflected) shift register using the normal polynomials, so data is
consumed LSB-first per byte but crc_reg -- and the CRC_DATA read -- is NOT
reflected. The conventional reflected value (e.g. zlib CRC-32 before its
final complement) is what CRC_DATA_32_BFLIP returns. Verified on AM243x
silicon: DE AD BE EF CA FE BA BE reads 0xC9D7 (CRC-16, half-word writes)
and 0x383AD48D (CRC-32, word writes).
CRC-16 CCITT ("mod") mode is the exception: it feeds each byte MSB first,
giving plain CRC-16/XMODEM (0x3684 for that frame on AM243x silicon, for
byte and half-word writes alike). In every mode, 1/2/4-byte writes are
equivalent to one per-byte update loop.
"""

import struct

from core.registers import RegisterFile
from xfr.accelerator import Accelerator

# Normal (MSB-first) polynomials
_POLY_CRC16_STD = 0x8005       # x^16+x^15+x^2+1
_POLY_CRC16_MOD = 0x1021       # x^16+x^12+x^5+1
_POLY_CRC32     = 0x04C11DB7   # IEEE 802.3


def _reverse_bits(value: int, width: int) -> int:
    result = 0
    for i in range(width):
        if value & (1 << i):
            result |= 1 << (width - 1 - i)
    return result


class CRCAccelerator(Accelerator):
    """CRC-16 (standard/mod) and CRC-32 accelerator for PRU ICSSG."""

    DEVICE_ID = 1

    def __init__(self, register_file: RegisterFile) -> None:
        self._regs = register_file
        self.crc32_mode: bool = False
        self.mod_en: bool = False
        self.seed: int = 0
        self.crc_reg: int = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _width_mask(self) -> int:
        return 0xFFFFFFFF if self.crc32_mode else 0xFFFF

    def _mode_default_seed(self) -> int:
        return 0xFFFFFFFF if self.crc32_mode else 0x0000

    def _poly(self) -> int:
        if self.crc32_mode:
            return _POLY_CRC32
        return _POLY_CRC16_MOD if self.mod_en else _POLY_CRC16_STD

    def _update_byte(self, byte: int) -> None:
        poly = self._poly()
        mask = self._width_mask()
        top = 31 if self.crc32_mode else 15
        crc = self.crc_reg
        # Silicon: CCITT mode feeds each byte MSB first (plain CRC-16/XMODEM).
        msb_first = self.mod_en and not self.crc32_mode
        for i in (range(7, -1, -1) if msb_first else range(8)):
            feedback = ((crc >> top) ^ (byte >> i)) & 1
            crc = (crc << 1) & mask
            if feedback:
                crc ^= poly
        self.crc_reg = crc

    def _data_8_bflip(self) -> int:
        """Same byte order as crc_reg, each byte's bits individually mirrored."""
        result = 0
        for byte_index in range(4):
            byte = (self.crc_reg >> (byte_index * 8)) & 0xFF
            result |= _reverse_bits(byte, 8) << (byte_index * 8)
        return result

    def _data_32_bflip(self) -> int:
        """Full 32-bit mirror of crc_reg (bit0<->bit31, etc)."""
        return _reverse_bits(self.crc_reg, 32)

    @staticmethod
    def _reg_slices(start_reg: int, start_byte: int, length: int) -> list[tuple[int, int, int, int]]:
        """Split a broadside transfer into per-register (reg, byte_off, pos, take) slices."""
        abs_byte = start_reg * 4 + start_byte
        if length > 0 and abs_byte + length > 30 * 4:
            raise ValueError("CRC broadside transfer may not extend past R29.b3")
        slices = []
        pos = 0
        while pos < length:
            reg = abs_byte // 4
            byte_off = abs_byte % 4
            take = min(4 - byte_off, length - pos)
            slices.append((reg, byte_off, pos, take))
            pos += take
            abs_byte += take
        return slices

    # ------------------------------------------------------------------
    # Accelerator interface
    # ------------------------------------------------------------------

    def xout(self, start_reg: int, data: bytes, start_byte: int = 0) -> None:
        slices = self._reg_slices(start_reg, start_byte, len(data))
        for reg, byte_off, _pos, _take in slices:
            if reg in (28, 29) and byte_off != 0:
                raise ValueError(
                    f"CRC broadside write to R{reg}.b{byte_off} must start at byte 0"
                )

        for reg, byte_off, pos, take in slices:
            chunk = data[pos:pos + take]
            if reg == 25 and byte_off == 0 and take >= 1:
                ctrl = chunk[0]
                self.crc32_mode = bool(ctrl & 0x01)
                self.mod_en = bool(ctrl & 0x04)
                self.seed = self._mode_default_seed()
                self.crc_reg = self.seed

            elif reg == 28:
                if take == 4:
                    raw = struct.unpack_from("<I", chunk, 0)[0]
                elif take == 2 and not self.crc32_mode:
                    raw = struct.unpack_from("<H", chunk, 0)[0]
                else:
                    # 1/3-byte seeds and 2-byte CRC-32 seeds stay ignored;
                    # silicon behavior is unverified and tracked in TC8.
                    continue
                self.seed = raw & self._width_mask()
                self.crc_reg = self.seed

            elif reg == 29 and take in (1, 2, 4):
                for byte in chunk:
                    self._update_byte(byte)

    def xin(self, start_reg: int, length: int, start_byte: int = 0) -> bytes:
        out = bytearray(length)
        for reg, byte_off, pos, take in self._reg_slices(
            start_reg, start_byte, length
        ):
            if reg == 27:
                full4 = struct.pack("<I", self._data_8_bflip())
                out[pos:pos + take] = full4[byte_off:byte_off + take]

            elif reg == 28:
                full4 = struct.pack("<I", self._data_32_bflip())
                out[pos:pos + take] = full4[byte_off:byte_off + take]

            elif reg == 29:
                full4 = struct.pack("<I", self.crc_reg)
                out[pos:pos + take] = full4[byte_off:byte_off + take]
                self.crc_reg = self.seed  # destructive read, per the TRM

        return bytes(out)

    def xchg(self, start_reg: int, data: bytes, start_byte: int = 0) -> bytes:
        # XCHG has no documented semantic for the CRC hardware
        return bytes(len(data))

    def reset(self) -> None:
        self.crc32_mode = False
        self.mod_en = False
        self.seed = 0
        self.crc_reg = 0

    def snapshot(self) -> dict:
        return {"crc32_mode": self.crc32_mode, "mod_en": self.mod_en,
                "seed": self.seed, "crc_reg": self.crc_reg}

    def restore(self, state: dict) -> None:
        self.crc32_mode = state["crc32_mode"]
        self.mod_en = state["mod_en"]
        self.seed = state["seed"]
        self.crc_reg = state["crc_reg"]
