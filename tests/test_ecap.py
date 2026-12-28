"""ICSS eCAP register checks: SPRUIM2J 14.3.6.1.6, Tables 14-10436..10469."""
import pytest

from perif.ecap import Ecap


def wr(ecap, offset, value, size=4):
    ecap.write(offset, value.to_bytes(size, "little"))


def rd(ecap, offset, size=4):
    return int.from_bytes(ecap.read(offset, size), "little")


def test_reset_and_read_only():
    e = Ecap()
    assert rd(e, 0x28) == 0x60000
    assert rd(e, 0x5c) == 0x44d22100
    for off in (0, 4, 8, 12, 16, 20, 0x2c, 0x30, 0x34):
        assert rd(e, off) == 0
    wr(e, 0x5c, 0)
    assert rd(e, 0x5c) == 0x44d22100
    wr(e, 0x18, 0xffffffff)
    assert rd(e, 0x18) == 0


def test_byte_lanes_and_reserved_bits():
    e = Ecap()
    wr(e, 1, 0x123456, 3)
    assert rd(e, 0) == 0x12345600
    wr(e, 0x28, 0xffffffff)
    assert rd(e, 0x28) == 0x06f7ffff  # SWSYNC/REARM read zero, FILTER read-only
    wr(e, 0x2c, 0xffffffff)
    assert rd(e, 0x2c) == 0xfe


def test_force_clear_and_global_interrupt_hook():
    e = Ecap()
    pulses = []
    e.on_interrupt = lambda: pulses.append(True)
    wr(e, 0x34, 2)
    assert rd(e, 0x2e, 2) == 2
    wr(e, 0x2c, 2, 2)
    assert rd(e, 0x2e, 2) == 3
    assert len(pulses) == 1
    wr(e, 0x34, 2)
    assert len(pulses) == 1
    wr(e, 0x30, 3)
    assert rd(e, 0x2e, 2) == 0
    wr(e, 0x34, 2)
    assert len(pulses) == 2
    assert rd(e, 0x30) == rd(e, 0x34) == 0
    wr(e, 0x2e, 0xffff, 2)
    assert rd(e, 0x2e, 2) == 3
