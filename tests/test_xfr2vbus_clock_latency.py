"""XFR2VBUS read latency against the core clock setting, and 8-byte-aligned reads.

The numbers are from status sweeps on an AM243x LaunchPad (AM2434, ICSSG0), reading
on-chip SRAM: XOUT, one jmp, n NOPs, XIN of the status word.  ``n_done`` is the
smallest n from which every larger n (up to 95) reads 0x05, taken over 32 sweeps
per device and size (devices 0x60, 0x61, 0x64), two loads each.

    core clock, CORE_SYNC_REG[0]      4 B   32 B   64 B
    250 MHz, 1 (synchronous)          16    18     22      identical in every sweep
    200 MHz, 0 (asynchronous)         20    27     39      one 4 B sweep of 96 read 21

Not measured, so not claimed: 200 MHz synchronous, 225, 300 and 333 MHz.  The tests
below pin what the model does there (the 250 MHz synchronous numbers) so that a change
is a deliberate one.
"""

import struct

import pytest

from mem.memory_bus import MemoryBus
from simulator import Simulator
from tests.test_xfr2vbus_accelerator import VBUS_BASE, make_core, make_vbus
from xfr.xfr2vbus_accelerator import (
    AM243X_MSRAM_READ_LATENCY,
    AM243X_MSRAM_READ_LATENCY_200_ASYNC,
    RD_ID0,
    XFR2VBUSReadAccelerator,
    read_latency_cycles,
)

SIZES = (4, 32, 64)
SIZE_CODE = {4: 0, 32: 4, 64: 6}

#: MEASURED: n_done per size, 250 MHz synchronous.
MEASURED_SYNC_250 = {4: 16, 32: 18, 64: 22}
#: MEASURED: n_done per size, 200 MHz asynchronous (modal value of the sweeps).
MEASURED_ASYNC_200 = {4: 20, 32: 27, 64: 39}


def status_at(n: int, size: int, clock_mhz=None, core_sync=None, target="am243x") -> int:
    """Status word read n NOPs (plus one jmp) after the XOUT that submits a read."""
    asm = (f"    ldi r18, {SIZE_CODE[size]}\n    ldi32 r19, 0x{VBUS_BASE:X}\n"
           "    xout 96, &r18, 8\n    jmp nxt\nnxt:\n" + "    nop\n" * n
           + "    xin 96, &r18, 1\n    halt\n")
    core = make_core(asm)
    core.target = target
    if clock_mhz is not None:
        core.clock_mhz = clock_mhz
    core.core_sync = core_sync
    core.run(500)
    assert core.halted
    return core.registers.read_full(18) & 0xFF


def n_done(size: int, **kw) -> int:
    """Smallest n such that every larger n up to 95 reads 0x05 (the kit's rule)."""
    sts = [status_at(n, size, **kw) for n in range(96)]
    assert sts[-1] == 0x05
    i = len(sts) - 1
    while i > 0 and sts[i - 1] == 0x05:
        i -= 1
    return i


def sweep_dones(**kw) -> dict:
    return {size: n_done(size, **kw) for size in SIZES}


class TestLatencyFollowsClockSetting:
    def test_default_is_the_250_mhz_synchronous_behaviour(self):
        assert sweep_dones() == MEASURED_SYNC_250

    def test_250_mhz_synchronous_is_the_measured_sweep(self):
        assert sweep_dones(clock_mhz=250.0, core_sync=1) == MEASURED_SYNC_250

    def test_200_mhz_asynchronous_is_the_measured_sweep(self):
        """Fails on the old model: the core's clock and sync setting did not matter."""
        assert sweep_dones(clock_mhz=200.0, core_sync=0) == MEASURED_ASYNC_200

    def test_async_latency_table_is_n_done_plus_the_sweep_offset(self):
        # the sweep reads the status n + 2 cycles after the XOUT (XOUT, jmp, n NOPs)
        assert AM243X_MSRAM_READ_LATENCY_200_ASYNC == {s: MEASURED_ASYNC_200[s] + 2 for s in SIZES}
        assert AM243X_MSRAM_READ_LATENCY == {s: MEASURED_SYNC_250[s] + 2 for s in SIZES}

    @pytest.mark.parametrize("size", SIZES)
    def test_read_latency_cycles_selects_by_clock_and_sync(self, size):
        assert read_latency_cycles(size) == AM243X_MSRAM_READ_LATENCY[size]
        assert read_latency_cycles(size, clock_mhz=200.0, core_sync=0) == AM243X_MSRAM_READ_LATENCY_200_ASYNC[size]
        assert read_latency_cycles(size, clock_mhz=199.97, core_sync=0) == AM243X_MSRAM_READ_LATENCY_200_ASYNC[size]

    @pytest.mark.parametrize("clock,sync", [
        (200.0, 1),      # 200 MHz synchronous: not measured
        (200.0, None),   # no sync information: the default
        (225.0, 0), (225.0, 1),
        (300.0, 0), (300.0, 1),
        (333.0, 0), (333.0, 1),
        (250.0, 0),      # 250 MHz asynchronous: not measured
        (None, 0),       # no clock information
    ])
    def test_unmeasured_settings_keep_the_250_mhz_synchronous_numbers(self, clock, sync):
        """NOT MEASURED: the model does not guess a latency for these."""
        for size in SIZES:
            assert read_latency_cycles(size, clock_mhz=clock, core_sync=sync) == AM243X_MSRAM_READ_LATENCY[size]

    @pytest.mark.parametrize("size", SIZES)
    def test_async_numbers_apply_only_within_2_mhz_of_200(self, size):
        for clock in (198.5, 201.5):
            assert read_latency_cycles(size, clock_mhz=clock, core_sync=0) == AM243X_MSRAM_READ_LATENCY_200_ASYNC[size]
        for clock in (190.0, 197.5, 202.5, 210.0):
            assert read_latency_cycles(size, clock_mhz=clock, core_sync=0) == AM243X_MSRAM_READ_LATENCY[size]

    def test_am261x_keeps_the_250_mhz_synchronous_numbers(self):
        """The asynchronous points were measured on AM243x only."""
        assert status_at(16, 4, clock_mhz=200.0, core_sync=0, target="am261x") == 0x05
        assert status_at(15, 4, clock_mhz=200.0, core_sync=0, target="am261x") == 0x0B


def _sim(tmp_path, device_lines: str) -> Simulator:
    cfg = tmp_path / "memory.cfg"
    cfg.write_text("[device]\n" + device_lines + "\n[DRAM0]\nbase = 0x00000000\nsize = 0x2000\n")
    return Simulator(config_path=str(cfg))


class TestConfiguration:
    def test_core_sync_zero_at_200_mhz_reaches_every_core(self, tmp_path):
        sim = _sim(tmp_path, "target = AM243x\npru_clock_mhz = 200\ncore_sync = 0\n")
        assert {c.core_sync for c in sim.cores.values()} == {0}
        assert {c.clock_mhz for c in sim.cores.values()} == {200.0}
        core = sim.cores["pru0"]
        assert core._xfr2vbus_read_latency(32) == AM243X_MSRAM_READ_LATENCY_200_ASYNC[32]

    def test_omitted_core_sync_keeps_the_present_behaviour_even_at_200_mhz(self, tmp_path):
        """200 MHz is the simulator's default clock; it must not switch the model."""
        sim = _sim(tmp_path, "target = AM243x\npru_clock_mhz = 200\n")
        assert {c.core_sync for c in sim.cores.values()} == {None}
        assert sim.cores["pru0"]._xfr2vbus_read_latency(32) == AM243X_MSRAM_READ_LATENCY[32]

    def test_core_sync_one_keeps_the_present_behaviour(self, tmp_path):
        sim = _sim(tmp_path, "target = AM243x\npru_clock_mhz = 250\ncore_sync = 1\n")
        assert sim.cores["pru0"]._xfr2vbus_read_latency(64) == AM243X_MSRAM_READ_LATENCY[64]

    def test_clock_change_at_run_time_applies_to_the_next_read(self, tmp_path):
        sim = _sim(tmp_path, "target = AM243x\npru_clock_mhz = 250\ncore_sync = 0\n")
        core = sim.cores["pru0"]
        assert core._xfr2vbus_read_latency(4) == AM243X_MSRAM_READ_LATENCY[4]
        core.clock_mhz = 200.0
        assert core._xfr2vbus_read_latency(4) == AM243X_MSRAM_READ_LATENCY_200_ASYNC[4]

    @pytest.mark.parametrize("bad", ["2", "yes", "-1", ""])
    def test_core_sync_must_be_zero_or_one(self, tmp_path, bad):
        with pytest.raises(ValueError, match="core_sync"):
            _sim(tmp_path, f"target = AM243x\ncore_sync = {bad}\n")

    def test_core_sync_is_rejected_where_nothing_uses_it(self, tmp_path):
        with pytest.raises(ValueError, match="core_sync"):
            _sim(tmp_path, "target = AM261x\ncore_sync = 0\n")

    def test_supplied_memory_cfg_is_unchanged(self):
        sim = Simulator(config_path="memory.cfg")
        assert {c.core_sync for c in sim.cores.values()} == {None}
        assert sim.cores["pru0"]._xfr2vbus_read_latency(32) == AM243X_MSRAM_READ_LATENCY[32]


class TestEarly0x05IsNotModelled:
    """MEASURED on the chip, NOT modelled: single status reads show 0x05 before
    completion (for example at n = 5 for 4 B, n = 1, 5, 7 for 32 B at 250 MHz
    synchronous).  No single rule reproduces every measured sequence at both
    settings (docs/xfr2vbus-read-latency-clock.md), so the model keeps 0x0B until
    the data has landed.  This pins that choice."""

    @pytest.mark.parametrize("clock,sync,dones", [(250.0, 1, MEASURED_SYNC_250), (200.0, 0, MEASURED_ASYNC_200)])
    def test_status_is_in_flight_until_completion(self, clock, sync, dones):
        for size, done in dones.items():
            sts = [status_at(n, size, clock_mhz=clock, core_sync=sync) for n in range(done + 2)]
            assert sts == [0x0B] * done + [0x05, 0x05]

    def test_early_pop_returns_the_previous_read_and_consumes_nothing(self):
        """What the chip shows at an early 0x05 (data of the previous read) is what the
        model returns at every early pop; the status differs, the data does not."""
        vbus = make_vbus()
        vbus.write(VBUS_BASE, b"\x11" * 4)
        vbus.write(VBUS_BASE + 4, b"\x22" * 4)
        acc = XFR2VBUSReadAccelerator(vbus, RD_ID0)
        acc.xout(19, struct.pack("<I", VBUS_BASE))
        acc.advance(64)
        assert acc.xin(2, 4) == b"\x11" * 4
        acc.xout(19, struct.pack("<I", VBUS_BASE + 4))
        for _ in range(5):
            assert acc.xin(2, 4) == b"\x11" * 4
        acc.advance(64)
        assert acc.xin(2, 4) == b"\x22" * 4


def _pattern_vbus() -> MemoryBus:
    vbus = make_vbus()
    for k in range(0x400 // 4):
        vbus.write(VBUS_BASE + 4 * k, struct.pack("<I", 0xA5000000 | k))
    return vbus


def _read_words(size: int, offset: int) -> list[int]:
    vbus = _pattern_vbus()
    acc = XFR2VBUSReadAccelerator(vbus, RD_ID0)
    acc.xout(18, bytes([SIZE_CODE[size] | 0]))
    acc.xout(19, struct.pack("<I", VBUS_BASE + offset))
    acc.advance(100)
    return list(struct.unpack(f"<{size // 4}I", acc.xin(2, size)))


class TestEightByteAlignedReads:
    """MEASURED (LP-AM243, 2 loads, settings a and b, devices 0x60/0x61/0x64, identical
    in all): a 32 or 64 byte read at an address that is a multiple of 8 returns the
    requested words at the requested positions.  At 4 modulo 8 the first word is
    another word and the others sit one position up; those are refused."""

    @pytest.mark.parametrize("size,offsets", [
        (32, [8, 16, 24]),
        (64, [8, 16, 24, 32, 48]),
    ])
    def test_multiples_of_eight_return_the_requested_words(self, size, offsets):
        """Fails on the old model, which refused everything not aligned to the read size
        (these are the measured offsets)."""
        for off in offsets:
            first = off // 4
            assert _read_words(size, off) == [0xA5000000 | (first + i) for i in range(size // 4)], off

    def test_other_multiples_of_eight_are_accepted_by_inference(self):
        """INFERRED, not measured: the same rule further into the region."""
        for size, off in ((32, 40), (32, 0x48), (64, 0x58)):
            assert _read_words(size, off)[0] == 0xA5000000 | (off // 4)

    @pytest.mark.parametrize("size,off", [(32, 4), (32, 12), (32, 20), (32, 28), (64, 4), (64, 12), (64, 36), (64, 60)])
    def test_four_modulo_eight_is_still_refused(self, size, off):
        with pytest.raises(ValueError, match="aligned"):
            _read_words(size, off)

    @pytest.mark.parametrize("off", [1, 2, 3])
    def test_four_byte_reads_below_word_alignment_are_still_refused(self, off):
        with pytest.raises(ValueError, match="aligned"):
            _read_words(4, off)

    def test_auto_mode_still_steps_by_the_read_size(self):
        vbus = _pattern_vbus()
        acc = XFR2VBUSReadAccelerator(vbus, RD_ID0)
        acc.xout(18, bytes([SIZE_CODE[32] | 1]))
        acc.xout(19, struct.pack("<I", VBUS_BASE + 8))
        acc.advance(100)
        assert struct.unpack("<I", acc.xin(2, 4))[0] == 0xA5000000 | 2
        acc.advance(100)
        assert struct.unpack("<I", acc.xin(2, 4))[0] == 0xA5000000 | 10
