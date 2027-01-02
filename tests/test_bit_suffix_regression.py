import pytest

from core.disassembler import disassemble_word
from core.parser import Parser
from simulator import Simulator


@pytest.mark.parametrize('register', ['r30', 'R30'])
@pytest.mark.parametrize('suffix', ['t5', 'T5'])
def test_bit_suffix(register, suffix):
    s = Simulator()
    assert not s.load('pru0', f'set {register}.{suffix}\nclr {register}.{suffix}\nhalt')
    s.step('pru0')
    assert s.registers('pru0')[30] == 32
    s.step('pru0')
    assert s.registers('pru0')[30] == 0


# clpru/dispru 2.3.3 words, assembled independently. See the fixture README.
@pytest.mark.parametrize("source, word", [
    ("set r30.t5", 0x1F05FEFE),
    ("clr r31.t31", 0x1D1FFFFF),
    ("set r1, r2.t5", 0x1F05E2E1),
    ("clr r1.w1, r31.t7", 0x1D07FFA1),
    ("set r1.b2.t31", 0x1F1F4141),
    ("clr r1.w1, r2.b3.t31", 0x1D1F62A1),
    ("clr r1.b2, r2.w1, r3.b3", 0x1C63A241),
    ("set r1.w2, r2.b1, 31", 0x1F1F22C1),
    ("qbbc end, r1.b2, r2.w1", 0xC8A24101),
])
def test_clpru_bit_operand_encodings(source, word):
    parsed = Parser().parse_text(source + "\nend: halt")[0]
    decoded = disassemble_word(word, 0)
    assert parsed.opcode == decoded.opcode
    # Branch labels are resolved source objects, disassembly uses immediates.
    start = 1 if parsed.opcode.startswith("QB") else 0
    assert parsed.operands[start:] == decoded.operands[start:]


@pytest.mark.parametrize("opcode", ["set", "clr"])
@pytest.mark.parametrize("field, shift, width", [("b0", 0, 8), ("b3", 24, 8),
                                              ("w0", 0, 16), ("w1", 8, 16), ("w2", 16, 16)])
def test_field_suffix_preserves_other_register_bits(opcode, field, shift, width):
    sim = Simulator()
    assert sim.load("pru0", f"{opcode} r1.{field}.t5\nhalt") == []
    initial = 0x12345678
    sim.cores["pru0"].registers.write_full(1, initial)
    sim.step("pru0")
    mask = 1 << (shift + 5)
    expected = initial | mask if opcode == "set" else initial & ~mask
    assert sim.registers("pru0")[1] == expected
    assert sim.cores["pru0"].counters.cycles == 1


def test_register_bit_positions_use_low_five_bits():
    # SPRUIJ2 SET/CLR and QBBS/QBBC operations use the low five bit-index bits.
    sim = Simulator()
    source = """ldi r2, 255
set r1, r1, r2.b0
qbbs high, r1, r2.w0
ldi r4, 99
high: qbbc bad, r1, r2
clr r1, r1, r2
qbbc clear, r1, r2
ldi r4, 98
clear: set r1.b2.t5
qbbs done, r1.b2, 5
ldi r4, 97
done: halt
bad: ldi r4, 96
halt"""
    assert sim.load("pru0", source) == []
    sim.cores["pru0"].run(max_steps=20)
    assert sim.cores["pru0"].halted
    assert sim.registers("pru0")[1] == 1 << 21
    assert sim.registers("pru0")[4] == 0
    assert sim.cores["pru0"].counters.cycles == 9


@pytest.mark.parametrize("bit", range(32))
def test_r31_suffix_reaches_command_write_hook(bit, monkeypatch):
    sim = Simulator()
    commands = []
    port = sim.cores["pru0"].io_port
    monkeypatch.setattr(port, "read_r31", lambda: 0)
    monkeypatch.setattr(port, "write_r31", commands.append)
    assert sim.load("pru0", f"set r31.t{bit}\nclr r31.t{bit}\nhalt") == []
    sim.step("pru0", count=2)
    # With a zero source, SET writes one bit and CLR writes zero (SPRUIJ2).
    assert commands == [1 << bit, 0]
    assert sim.cores["pru0"].counters.cycles == 2


def test_explicit_fields_zero_extend_source_and_truncate_destination():
    sim = Simulator()
    assert sim.load("pru0", "clr r1.b2, r2.w1, r3.b3\nhalt") == []
    registers = sim.cores["pru0"].registers
    registers.write_full(1, 0x12345678)
    registers.write_full(2, 0x00FF0000)
    registers.write_full(3, 0x08000000)
    sim.step("pru0")
    # R2.w1 = 0xFF00; clearing bit 8 gives 0xFE00. Its low byte is zero;
    # only R1.b2 changes (SPRUIJ2 CLR, register-field example).
    assert sim.registers("pru0")[1] == 0x12005678


@pytest.mark.parametrize("source", [
    "set r1", "clr r1, 5", "set r1.t5, r2.t6", "set r1.t5, r2, 5",
    "clr r1, r2.t5, 5", "set r1, r2, r3.t5", "set r32.t5",
    "clr r1.t32", "set r1, r32, 1", "set r1.b4.t5", "clr r1.w3.t5",
    "qbbs r1, r2, 5", "qbbc end, r2", "qbbs end, r2.t5, 1",
    "qbbs end, r31.t5", "qbbc end, r1.b2.t5", "set r1,, r2.t5",
    "set r1, r2, 32", "clr r1, r2, 32", "qbbs end, r2, 32", "qbbc end, r2, 32",
])
def test_illegal_bit_forms_fail_at_load(source):
    errors = Simulator().load("pru0", source + "\nend: halt")
    assert errors and "line 1" in errors[0]
