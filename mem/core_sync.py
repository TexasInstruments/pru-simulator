"""ICSS CFG CORE_SYNC_REG (C4 + 0x3C, PRU-local 0x0002603C).

Bit 0 CORE_VBUSP_SYNC_EN tells the ICSS that its core clock is synchronous to
the VBUSP interface clock, which removes the clock-domain crossing on reads
from PRU to SoC memory. The register is in cslr_icss_m.h / cslr_icss_g.h;
the AM261x TRM (SPRUJB6B) does not describe it. The ICSSG TRM says to set it
when CORE_CLK has to run synchronous to ICLK.

Measured on LP-AM261 E2 (ICSSM0 PRU0, 2026-12-18), core clock on SYS_CLK
(250 MHz on that 500 MHz-grade part):

* MSRAM LBBO cost drops from 1 + 21 + 10/word (22 / 52 / 92 / 172 cycles for
  4 / 16 / 32 / 64 B) to 1 + 13 + 1/word (14 / 17 / 21 / 29 cycles).
* MSRAM SBBO cost is unchanged (5 / 9 / 17 cycles for 16 / 32 / 64 B).
* Clearing the bit after it was set hangs PRU0 on its next MSRAM LBBO; only a
  power cycle recovered the board. This happened with the core clock left on
  SYS_CLK and with it moved back to the SDK's 225 MHz DPLL_ETH clock.

The simulator models this per region: a region with ``sync_read_latency`` and
``sync_per_word_latency`` in its config section switches to that read timing
while the bit is set, and faults reads once the bit has been cleared after
being set. Regions without those keys never look at the register.
"""

from mem.regions import MemoryRegion

CORE_SYNC_ADDR = 0x0002603C
CORE_VBUSP_SYNC_EN = 0x1

# _data layout: bytes 0..3 hold the register word, byte 4 latches "cleared
# after set". Keeping the latch in _data means step-back snapshots (which save
# every region's _data) restore it together with the register.
# NOTE: len(_data) is 5 while size is 4; anything that copies or compares
# _data must use the whole buffer, not _data[:size], or the latch is lost.
#
# After a desync only PRU (LBBO/LBCO) reads fault. Host, debugger, UI and XFR
# reads carry no requester and keep base timing, so memory stays inspectable;
# silicon evidence covers only the PRU's own read.
_LATCH = 4


class CoreSyncRegisterRegion(MemoryRegion):
    """ICSS CFG CORE_SYNC_REG; only bit 0 is implemented, other bits read 0."""

    def __init__(self):
        super().__init__("ICSS_CORE_SYNC", CORE_SYNC_ADDR, 4, 2, 1, 0)
        self._data = bytearray(5)

    @property
    def value(self) -> int:
        return int.from_bytes(self._data[0:4], "little")

    @property
    def sync_enabled(self) -> bool:
        """True while CORE_VBUSP_SYNC_EN is set and the bus has not been desynced."""
        return bool(self.value & CORE_VBUSP_SYNC_EN) and not self.desynced

    @property
    def desynced(self) -> bool:
        """True once the bit has been cleared after being set, until a hard reset."""
        return bool(self._data[_LATCH])

    def read(self, addr: int, length: int) -> bytes:
        self._check_bounds(addr, length)
        local = addr - self.base_addr
        return bytes(self._data[local : local + length])

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, length=len(data))
        local = addr - self.base_addr
        word = bytearray(self._data[0:4])
        word[local : local + len(data)] = data
        new = int.from_bytes(word, "little") & CORE_VBUSP_SYNC_EN
        if self.value & CORE_VBUSP_SYNC_EN and not new:
            self._data[_LATCH] = 1
        self._data[0:4] = new.to_bytes(4, "little")

    def reset(self) -> None:
        """Hardware reset: register back to 0 and the desync latch cleared."""
        self._data[:] = bytes(len(self._data))
