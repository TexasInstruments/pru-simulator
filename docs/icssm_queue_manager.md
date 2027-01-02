# ICSSM hardware queue manager (AM261x / AM263x)

The MII_RT G_CFG block (PRU address 0x33000) contains a hardware queue manager.
The simulator models it for AM261x and AM263x only (`icssm_queue_manager` in
`core/device_capabilities.py`); AM243x, AM64x and AM62x do not get it.

The queue registers are not documented in SPRUJB6. The behaviour was measured on
silicon (LP-AM261, October 2026). Offsets relative to 0x33000:

| Offset | Access | Meaning |
| --- | --- | --- |
| 0xD00 + 4q | write 32 bit | push entry onto queue q (0..31) |
| 0xD00 + 4q | read | pop the head of queue q, 0 when empty |
| 0xE00 + 4q | read | peek at the head without popping, q < 16 only |
| 0xE40 + 4q | read | 10-bit count, saturates at 1023 and never wraps |
| 0xF40 | write 32 bit | write q to reset queue q |

Queues 16..31 have no peek register: 0xE40 onwards is the count block, so
0xE00 + 4q for q >= 16 reads the count of queue q - 16.

An entry is a 16-bit, 4-byte-aligned offset into the 32 KB shared RAM. Word 0 of
a queued entry is the link: a push onto a non-empty queue writes the new entry
into word 0 of the previous tail, and a pop follows word 0 of the popped entry.
Above 1023 queued entries the count stays wrong (after 2048 pushes it reads 0
after 1023 pops, with 1025 still queued): treat a pop that returns 0 as the only
reliable empty indication.

Entry diagnostics (zero, upper bits, misaligned, outside shared RAM, already
queued) are recorded in `sim.icssm_queue_manager.diagnostics`. Set
`[device] icssm_queue_manager = strict` to raise instead. Silicon performs such a
push anyway. Firmware conventions (for example, frame queues never get a descriptor
whose word 1 is 0) are not hardware and are not checked.

Host inspection (`Simulator.memory_read`: dashboard memory panels, `mem:` run
conditions, the MCP memory tool) does not pop; at a push/pop address it shows the
head. On AM261x silicon a debugger read of that address pops. `sim.memory.read` and
PRU loads pop. `Simulator.hard_reset` empties all queues, and dashboard step-back
restores them.

## Silicon-verified versus modelled

Measured on silicon: the offsets and 32 queues, FIFO order, the word-0 link, the
peek window (q < 16), count saturation at 1023, first pop 1022 after 2048 pushes,
and count 0 after 1023 pops with 1025 queued.

Modelled but not measured: a pop follows whatever word 0 of the popped entry
holds in shared RAM (firmware never rewrites word 0 of a queued entry); other
G_CFG words read 0 and drop writes; non-word or misaligned writes to a push
address are dropped and recorded as a diagnostic; access latency is a flat
2 cycles read, 1 cycle write (silicon pop is about 7 PRU cycles, push about 6);
the strict-mode key is a simulator feature;
the effect of a device reset on the queues; the latency of a read that spans
several registers (one extra cycle per extra word).

Not modelled: arbitration between concurrent PRU/R5F accesses.
