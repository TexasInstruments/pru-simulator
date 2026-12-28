def test_bit_suffix():
    from simulator import Simulator
    s = Simulator()
    assert not s.load('pru0', 'set r30.t5\nclr r30.t5\nhalt')
    s.step('pru0')
    assert s.registers('pru0')[30] == 32
    s.step('pru0')
    assert s.registers('pru0')[30] == 0
