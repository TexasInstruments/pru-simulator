import itertools

import pytest

from core.preprocessor import Preprocessor


def process(lines, include_paths=None):
    return list(Preprocessor().process_text("\n".join(lines), include_paths=include_paths))


@pytest.mark.parametrize(
    "outer,inner,outer_else",
    list(itertools.product([0, 1], repeat=3)),
)
def test_two_level_conditionals(outer, inner, outer_else):
    lines = [f".if {outer}"]
    if outer_else:
        lines.append(".else")
    lines += [f".if {inner}", "LDI r1, 1", ".else", "LDI r1, 2", ".endif", ".endif", "HALT"]
    # The extra .else switches the outer branch before the inner conditional.
    outer_active = bool(outer) != bool(outer_else)
    expected = []
    if outer_active:
        expected.append("LDI r1, 1" if inner else "LDI r1, 2")
    assert process(lines) == expected + ["HALT"]


@pytest.mark.parametrize("conditions", list(itertools.product([0, 1], repeat=3)))
def test_three_level_conditionals(conditions):
    lines = [f".IF {c}" for c in conditions]
    lines += ["FLAG .set 1", "LDI r1, 1", ".ENDIF", ".ENDIF", ".ENDIF", "LDI r2, FLAG"]
    expected = ["LDI r1, 1", "LDI r2, 1"] if all(conditions) else ["LDI r2, FLAG"]
    assert process(lines) == expected


def test_inactive_branch_does_not_include_files(tmp_path):
    (tmp_path / "inc.asm").write_text("LDI r3, 3\n", encoding="utf-8")
    lines = [
        ".if 0",
        "    .if 1",
        '        .include "inc.asm"',
        "        m .macro",
        "        LDI r4, 4",
        "        .endm",
        "    .endif",
        ".else",
        "    .if 1",
        "        LDI r5, 5",
        "    .endif",
        ".endif",
    ]
    p = Preprocessor()
    assert p.process_text("\n".join(lines), include_paths=[str(tmp_path)]) == ["LDI r5, 5"]
    assert "m" not in p.macros

    active = [".if 1", ".if 1", '.include "inc.asm"', ".endif", ".endif"]
    assert process(active, [str(tmp_path)]) == ["LDI r3, 3"]


@pytest.mark.parametrize(
    "lines,expected",
    [
        ([], []),
        ([".if 1", "LDI r1, 1", ".endif"], ["LDI r1, 1"]),
        ([".if 0", "LDI r1, 1", ".else", "LDI r1, 2", ".endif"], ["LDI r1, 2"]),
        ([".if UNDEFINED", "LDI r1, 1", ".else", "LDI r1, 2", ".endif"], ["LDI r1, 2"]),
        ([".else", ".endif", "HALT"], ["HALT"]),
        (
            [".if 0", ".if 1", "LDI r1, 1", ".endif", ".endif",
             ".if 1", "LDI r1, 2", ".endif"],
            ["LDI r1, 2"],
        ),
    ],
)
def test_existing_conditional_behavior(lines, expected):
    assert process(lines) == expected


def test_source_line_numbers_are_preserved():
    lines = [".if 0", ".if 1", "NOP", ".endif", ".endif", "HALT"]
    result = Preprocessor().process_text("\n".join(lines))
    assert [(str(x), x.source_line) for x in result] == [("HALT", 6)]
