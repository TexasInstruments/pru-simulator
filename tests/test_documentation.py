"""Keep executable examples and the MCP tool reference in sync with the API."""

import inspect
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

from mcp_server.server import build_server


ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs/python_api.md").read_text(encoding="utf-8")
BLOCKS = re.findall(r"^```(\w*)\n(.*?)^```", GUIDE, re.M | re.S)


def test_python_guide_contains_only_executable_python_blocks():
    assert BLOCKS
    assert all(language == "python" for language, _ in BLOCKS)


@pytest.mark.parametrize("code", [code for _, code in BLOCKS],
                         ids=[f"example-{i + 1}" for i in range(len(BLOCKS))])
def test_python_guide_examples(code, monkeypatch):
    monkeypatch.chdir(ROOT)
    exec(compile(code, "docs/python_api.md", "exec"), {"__name__": "__main__"})


def test_mcp_tool_table_matches_registered_methods(monkeypatch):
    registered = {}

    class RecordingServer:
        def __init__(self, name):
            pass

        def add_tool(self, method, *, name, description):
            registered[name] = [
                param.name if param.default is param.empty else f"{param.name}={param.default!r}"
                for param in inspect.signature(method).parameters.values()]

    monkeypatch.setitem(sys.modules, "mcp.server", SimpleNamespace(MCPServer=RecordingServer))
    build_server()
    assert registered
    guide = (ROOT / "docs/mcp_server.md").read_text(encoding="utf-8")
    table = guide.split("## Tool Reference", 1)[1].split("\n---", 1)[0]
    rows = re.findall(r"^\| `(pru_\w+)` \| ([^|]*) \|", table, re.M)
    assert len(rows) == len(dict(rows)), "duplicate tool table rows"
    assert {name: re.findall(r"`([^`]*)`", params) for name, params in rows} == registered

    readme = (ROOT / "readme.md").read_text(encoding="utf-8")
    assert "docs/mcp_server.md" in readme
    for name in registered:
        assert f"`{name}`" in readme, f"{name} missing from readme.md"


def test_mcp_documented_run_conditions_and_address_units():
    from mcp_server.server import PRUSimulatorMCP

    guide = (ROOT / "docs/mcp_server.md").read_text(encoding="utf-8")
    normalized = " ".join(guide.split())
    assert "Instruction locations (`pru_disassemble` and `pru_breakpoint*`) are instruction word addresses" in normalized
    assert "`pru_memory`, `mem:ADDR!=V` conditions" in normalized
    assert "use byte addresses" in normalized

    cond_block = guide.split("`pru_run_until` accepts ", 1)[1].split(".", 1)[0]
    documented = re.findall(r"`([^`]+)`", cond_block)
    assert documented
    sample_values = {
        "halt": "halt",
        "cycles>N": "cycles>0",
        "reg:rN==V": "reg:r0==0",
        "mem:ADDR!=V": "mem:0!=0",
        "pin:N==V": "pin:0==0",
        "gpi:N==V": "gpi:0==0",
        "gpo:N==V": "gpo:0==0",
    }
    mcp = PRUSimulatorMCP(config_path="nonexistent.cfg")
    mcp.pru_load("halt")
    for form in documented:
        assert form in sample_values, f"Unexpected condition form in docs: {form}"
        mcp.pru_run_until(condition=sample_values[form], max_steps=0)


def test_python_guide_documents_halted_task_ring_idle_cycles():
    normalized = " ".join(GUIDE.split())
    assert "busy XFR2TR task ring" in normalized
    assert "without retiring an instruction" in normalized
