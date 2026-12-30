"""Memory region model with latency-aware stall counting."""

import random


class CoreSyncDesyncError(ValueError):
    """A PRU read of a CORE_SYNC-timed region after CORE_SYNC_REG bit 0 was cleared.

    Subclasses ValueError so the PRU core records it as an ordinary LBBO/LBCO
    fault; tools that only bound cycles (headless runner) can tell it apart.
    """


class MemoryRegion:
    """A named memory region with configurable read/write latency and jitter."""

    def __init__(
        self,
        name: str,
        base_addr: int,
        size: int,
        read_latency: int,
        write_latency: int,
        jitter: int = 0,
        misaligned_write_penalty: int = 0,
        per_word_latency: int = 1,
        line_bytes: int = 0,
        line_cross_fit: int = 0,
        line_readers: tuple[str, ...] = (),
        sync_read_latency: int | None = None,
        sync_per_word_latency: int | None = None,
    ):
        self.name = name
        self.base_addr = base_addr
        self.size = size
        self.read_latency = read_latency
        self.write_latency = write_latency
        self.jitter = jitter
        # Extra cycles for a write that starts off a 4-byte boundary AND spans
        # two or more words. ICSS-local RAM (DRAM0/1, Shared RAM) charges 1 on
        # silicon (LP-AM261 ICSSM and LP-AM243 ICSSG); MSRAM charges 0.
        self.misaligned_write_penalty = misaligned_write_penalty
        # Cycles charged for each 32-bit word after the first of a burst read.
        # 1 is the original model; LP-AM261 MSRAM measures 9 at the SDK's
        # 225 MHz ICSSM clock and 10 with the ICSSM clock on SYS_CLK.
        self.per_word_latency = per_word_latency
        # Read timing while ICSS CFG CORE_SYNC_REG bit 0 is set (mem/core_sync.py).
        # Both or neither: a region without them ignores CORE_SYNC.
        if (sync_read_latency is None) != (sync_per_word_latency is None):
            raise ValueError(
                f"region '{name}': set both sync_read_latency and "
                "sync_per_word_latency, or neither")
        if sync_read_latency is not None and (sync_read_latency < 0
                                              or sync_per_word_latency < 0):
            raise ValueError(f"region '{name}': sync latencies must be nonnegative")
        self.sync_read_latency = sync_read_latency
        self.sync_per_word_latency = sync_per_word_latency
        # The simulator attaches its CoreSyncRegisterRegion here when the
        # region has sync timing; None means always use the base timing.
        self.core_sync = None
        if line_bytes < 0 or line_bytes % 4:
            raise ValueError("line_bytes must be zero or a positive multiple of 4")
        if line_cross_fit < 0:
            raise ValueError("line_cross_fit must be nonnegative")
        self.line_bytes = line_bytes
        # Constant of an empirical fit, not an additive extra: the stalls added
        # to a line-crossing read are line_cross_fit - W1//2, where W1 is the
        # number of 32-bit words read from the first line, clamped at zero. The
        # value 13 reproduces LP-AM243 MSRAM for line_bytes = 64 and
        # per_word_latency = 1 only.
        self.line_cross_fit = line_cross_fit
        # Empty means all readers; configured names (stored lower case, matched
        # case-insensitively) limit the empirical model to measured cores.
        # Requests without a core name then keep base timing.
        self.line_readers = tuple(name.lower() for name in line_readers)
        self._data = bytearray(size)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _check_bounds(self, addr: int, length: int) -> None:
        """Raise ValueError if [addr, addr+length) is not fully inside this region."""
        if addr < self.base_addr or (addr + length) > (self.base_addr + self.size):
            raise ValueError(
                f"Address range 0x{addr:08X}+{length} is out of bounds for "
                f"region '{self.name}' "
                f"[0x{self.base_addr:08X}, 0x{self.base_addr + self.size:08X})"
            )

    def _word_count(self, addr: int, length: int) -> int:
        """Return the number of 32-bit words touched by [addr, addr+length)."""
        first_word = (addr >> 2) << 2          # align down to 4-byte boundary
        last_addr = addr + length - 1
        last_word = (last_addr >> 2) << 2      # align down to 4-byte boundary
        return ((last_word - first_word) >> 2) + 1

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def contains(self, addr: int) -> bool:
        """Return True if *addr* falls within this region."""
        return self.base_addr <= addr < (self.base_addr + self.size)

    def read(self, addr: int, length: int) -> bytes:
        """Read *length* bytes starting at absolute address *addr*."""
        self._check_bounds(addr, length)
        local = addr - self.base_addr
        return bytes(self._data[local : local + length])

    def write(self, addr: int, data: bytes) -> None:
        """Write *data* bytes starting at absolute address *addr*."""
        self._check_bounds(addr, len(data))
        local = addr - self.base_addr
        self._data[local : local + len(data)] = data

    def _read_timing(self, addr: int, requester: str | None = None) -> tuple[int, int]:
        """Return (read_latency, per_word_latency) for the current CORE_SYNC state."""
        sync = self.core_sync
        if sync is None or self.sync_read_latency is None:
            return self.read_latency, self.per_word_latency
        if sync.desynced:
            if requester is None:
                # Host, debugger, UI and XFR reads: the silicon evidence covers
                # only the PRU's own OCP read, so keep them working (base timing)
                # and let the user inspect memory after the fault.
                return self.read_latency, self.per_word_latency
            # LP-AM261 silicon: the PRU hangs on its next MSRAM read and only a
            # power cycle recovers it. Fault the read instead of hanging.
            raise CoreSyncDesyncError(
                f"read at 0x{addr:08X} in region '{self.name}' after CORE_SYNC_REG "
                "bit 0 was cleared once set: on silicon this read never completes "
                "and the board needs a power cycle (hard_reset() clears the model)")
        if sync.sync_enabled:
            return self.sync_read_latency, self.sync_per_word_latency
        return self.read_latency, self.per_word_latency

    def deterministic_read_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        """Return the jitter-free stall cycles for a read of *length* bytes at *addr*."""
        self._check_bounds(addr, length)
        words = self._word_count(addr, length)
        read_latency, per_word_latency = self._read_timing(addr, requester)
        stalls = read_latency + (words - 1) * per_word_latency
        if (self.line_bytes and self.line_cross_fit and 0 < length <= self.line_bytes
                and (not self.line_readers
                     or (requester is not None and requester.lower() in self.line_readers))):
            boundary = (addr // self.line_bytes + 1) * self.line_bytes
            if addr + length > boundary:
                first_words = self._word_count(addr, boundary - addr)
                # LP-AM243 PRU0, issue #69: with per_word_latency=1 this is
                # read_latency + 14 + (W2-1) + (W1-1)//2. Only bursts up to
                # one line in length were measured; do not extrapolate further.
                stalls += max(0, self.line_cross_fit - first_words // 2)
        return stalls

    def calc_read_stalls(self, addr: int, length: int, *, requester: str | None = None) -> int:
        """Return the number of stall cycles for a read of *length* bytes at *addr*."""
        stalls = self.deterministic_read_stalls(addr, length, requester=requester)
        return stalls + random.randint(0, self.jitter)

    def calc_write_stalls(self, addr: int, length: int) -> int:
        """Return the number of stall cycles for a write of *length* bytes at *addr*."""
        self._check_bounds(addr, length)
        words = self._word_count(addr, length)
        stalls = self.write_latency + (words - 1)
        if addr & 3 and words >= 2:
            stalls += self.misaligned_write_penalty
        return stalls
