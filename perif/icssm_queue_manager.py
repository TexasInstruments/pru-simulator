"""ICSSM hardware queue manager (QM) in the MII_RT G_CFG block (AM261x / AM263x).

Source of the behaviour.  The AM261x TRM (SPRUJB6) maps the block
``PR1_MII_RT_G_CFG_REGS_G`` at 0x4803_3000 for ICSSM0 (address table, ICSSM0
row; the PRU local address is 0x33000), but its register descriptions do not
document the queue registers below.  Their behaviour was measured on silicon
(LP-AM261, October 2026): push/pop/peek/count/reset offsets, the word-0 link,
FIFO order and the count saturating at 1023.  No TRM table is cited for any
offset in this file; none exists in SPRUJB6.  One rule is a modelling choice
and was not measured: a pop follows whatever word 0 of the popped entry holds
in shared RAM at pop time (firmware never rewrites word 0 of a queued entry).

Behaviour (offsets are relative to the G_CFG base, 0x33000):

* 32 queues.  A 32-bit write of an entry to 0xD00 + 4q pushes it onto queue q.
* A read of 0xD00 + 4q pops the head and returns it, or 0 when q is empty.
* An entry is a 16-bit, 4-byte-aligned offset into the 32 KB shared RAM.
  Word 0 of the entry is the queue link while the entry is queued: a push onto
  a non-empty queue makes the QM write the new entry into word 0 of the
  previous tail, and a pop follows word 0 of the popped entry to find the
  next head.
* The 10-bit count at 0xE40 + 4q saturates at 1023 and does not wrap.  Once
  saturated it is wrong for good: after 2048 pushes the first pop reads 1022
  and the count reads 0 after 1023 pops with 1025 entries still queued.
  Pop on empty is the only reliable empty indication.
* The peek register at 0xE00 + 4q returns the head without popping, for
  q < 16 only.  Higher queues have none: 0xE40 onwards is the count block.
* A 32-bit write of q to 0xF40 resets queue q (queue emptied, count 0).

Not modelled: concurrent access arbitration between the PRUs and the R5F
(none lost or duplicated on silicon), access latency beyond a flat 2-cycle read
and 1-cycle write like the other ICSS-local registers (silicon pop is about 7
PRU cycles, push about 6), and every other word of the G_CFG block (reads 0,
writes dropped; not measured on silicon).

Host inspection (``Simulator.memory_read``: memory panels, run conditions,
memory tools) does not pop; it shows the head at a push/pop address.  This is a
simulator convenience: on AM261x silicon a debugger read of that address pops.

``Simulator.hard_reset`` empties all queues (simulator reset behaviour; the
effect of a device reset on the queue manager was not measured).

Entry diagnostics.  The model records, and in strict mode raises on, pushes of
an entry that is zero, has bits above 15, is not 4-byte aligned, lies outside
the shared RAM, or is already queued.  Silicon performs the push regardless;
the diagnostics catch firmware bugs.  Firmware conventions (for example a rule
that frame queues never get a descriptor whose word 1 is 0) are not hardware
and are not checked here.
"""

import struct
from functools import partial

from mem.regions import MemoryRegion

QM_BASE = 0x00033000
QM_SIZE = 0x1000
NUM_QUEUES = 32
PEEK_QUEUES = 16
COUNT_MAX = 1023

PUSH_POP_OFFSET = 0xD00   # + 4q, measured on silicon (not in SPRUJB6)
PEEK_OFFSET = 0xE00       # + 4q, q < 16
COUNT_OFFSET = 0xE40      # + 4q
RESET_OFFSET = 0xF40


class QueueManagerError(ValueError):
    """Raised in strict mode for an invalid queue-manager access."""


class QueueManager:
    """The queue state machine, independent of the bus."""

    def __init__(self, shared_read32, shared_write32, shared_size: int,
                 strict: bool = False):
        self._rd = shared_read32      # offset -> int, 0 outside the RAM
        self._wr = shared_write32     # offset, value
        self.shared_size = shared_size
        self.strict = strict
        self.reset_all()

    def reset_all(self) -> None:
        self._q = [[] for _ in range(NUM_QUEUES)]   # entries, FIFO order
        self._head = [0] * NUM_QUEUES               # head as the QM tracks it
        self._cnt = [0] * NUM_QUEUES
        self._queued = {}                           # entry -> queues holding it
        self.diagnostics: list[str] = []

    def snapshot(self) -> dict:
        """State held outside shared RAM, for the dashboard's step-back."""
        return {"q": [list(q) for q in self._q], "head": list(self._head),
                "cnt": list(self._cnt),
                "queued": {e: list(qs) for e, qs in self._queued.items()},
                "diagnostics": list(self.diagnostics)}

    def restore(self, snap: dict) -> None:
        self._q = [list(q) for q in snap["q"]]
        self._head = list(snap["head"])
        self._cnt = list(snap["cnt"])
        self._queued = {e: list(qs) for e, qs in snap["queued"].items()}
        self.diagnostics[:] = snap["diagnostics"]

    def _release(self, e: int, qi: int) -> None:
        """Forget one occurrence of entry *e* in queue *qi*."""
        queues = self._queued[e]
        queues.remove(qi)
        if not queues:
            del self._queued[e]

    def _diag(self, msg: str) -> None:
        if self.strict:
            raise QueueManagerError(msg)
        self.diagnostics.append(msg)

    def push(self, qi: int, val: int) -> None:
        e = val & 0xFFFF
        if val >> 16:
            self._diag(f"push q{qi} {val:#x}: upper bits set")
        if e == 0:
            self._diag(f"push q{qi}: entry 0")
        if e & 3:
            self._diag(f"push q{qi} {e:#x}: not 4 byte aligned")
        if e >= self.shared_size:
            self._diag(f"push q{qi} {e:#x}: outside the shared RAM")
        if e in self._queued:
            self._diag(f"push q{qi} {e:#x}: already queued in q{self._queued[e][0]}")
        q = self._q[qi]
        if q:
            self._wr(q[-1] & ~3, e)      # link into word 0 of the previous tail
        else:
            self._head[qi] = e
        q.append(e)
        self._queued.setdefault(e, []).append(qi)
        self._cnt[qi] = min(self._cnt[qi] + 1, COUNT_MAX)

    def pop(self, qi: int) -> int:
        q = self._q[qi]
        if not q:
            return 0
        r = self._head[qi]
        # r differs from the listed entry only after a link was rewritten.
        self._release(q.pop(0), qi)
        # follow word 0 of the popped entry to the next head
        self._head[qi] = (self._rd(r & ~3) & 0xFFFF) if q else 0
        self._cnt[qi] = max(self._cnt[qi] - 1, 0)
        return r

    def head(self, qi: int) -> int:
        """What the next pop of *qi* returns, without popping (any queue)."""
        return self._head[qi] if self._q[qi] else 0

    def peek(self, qi: int) -> int:
        return self.head(qi) if qi < PEEK_QUEUES else 0

    def count(self, qi: int) -> int:
        return self._cnt[qi]

    def reset_queue(self, qi: int) -> None:
        for e in self._q[qi]:
            self._release(e, qi)
        self._q[qi] = []
        self._head[qi] = 0
        self._cnt[qi] = 0

    def depth(self, qi: int) -> int:
        """Entries really queued (differs from count() above 1023)."""
        return len(self._q[qi])

    def items(self, qi: int) -> list[int]:
        return list(self._q[qi])


def _shared_read32(region: MemoryRegion, off: int) -> int:
    if 0 <= off <= region.size - 4:
        return struct.unpack_from("<I", region._data, off)[0]
    return 0


def _shared_write32(region: MemoryRegion, off: int, value: int) -> None:
    if 0 <= off <= region.size - 4:
        struct.pack_into("<I", region._data, off, value & 0xFFFFFFFF)


class QueueManagerRegion(MemoryRegion):
    """MII_RT G_CFG window at 0x33000 backed by a QueueManager."""

    def __init__(self, shared_region: MemoryRegion, strict: bool = False):
        super().__init__("ICSSM_QUEUE_MANAGER", QM_BASE, QM_SIZE, 2, 1, 0)
        self._sh = shared_region
        # partial, not closures: deepcopy of the simulator must rebind these to
        # the copied shared RAM.
        self.qm = QueueManager(partial(_shared_read32, shared_region),
                               partial(_shared_write32, shared_region),
                               shared_region.size, strict)

    def _word_read(self, off: int, pop: bool = True) -> int:
        if PUSH_POP_OFFSET <= off < PUSH_POP_OFFSET + 4 * NUM_QUEUES:
            qi = (off - PUSH_POP_OFFSET) // 4
            return self.qm.pop(qi) if pop else self.qm.head(qi)
        if PEEK_OFFSET <= off < PEEK_OFFSET + 4 * PEEK_QUEUES:
            return self.qm.peek((off - PEEK_OFFSET) // 4)
        if COUNT_OFFSET <= off < COUNT_OFFSET + 4 * NUM_QUEUES:
            return self.qm.count((off - COUNT_OFFSET) // 4)
        return 0

    def read(self, addr: int, length: int) -> bytes:
        return self._read(addr, length, pop=True)

    def inspect(self, addr: int, length: int) -> bytes:
        return self._read(addr, length, pop=False)

    def _read(self, addr: int, length: int, pop: bool) -> bytes:
        self._check_bounds(addr, length)
        out = bytearray()
        a = addr
        while a < addr + length:
            w = a & ~3
            b = struct.pack("<I", self._word_read(w - self.base_addr, pop))
            out += b[a - w: min(4, a - w + (addr + length - a))]
            a = w + 4
        return bytes(out[:length])

    def write(self, addr: int, data: bytes) -> None:
        self._check_bounds(addr, len(data))
        o = addr - self.base_addr
        in_push = PUSH_POP_OFFSET <= o < PUSH_POP_OFFSET + 4 * NUM_QUEUES
        if len(data) == 4 and o % 4 == 0 and in_push:
            self.qm.push((o - PUSH_POP_OFFSET) // 4, struct.unpack("<I", data)[0])
        elif len(data) == 4 and o == RESET_OFFSET:
            v = struct.unpack("<I", data)[0]
            if v < NUM_QUEUES:
                self.qm.reset_queue(v)
        elif in_push:
            self.qm._diag(f"non-word write to queue {(o - PUSH_POP_OFFSET) // 4}")

    def calc_read_stalls(self, addr: int, length: int, *, requester=None) -> int:
        return self.read_latency + self._word_count(addr, length) - 1
