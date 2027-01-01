"""Tests for attaching the MCP server to a running PRU Simulator UI instance (#110)."""

import inspect
import pytest
from fastapi.testclient import TestClient

import ui.server as srv
from mcp_server.server import (
    PRUSimulatorMCP,
    RemotePRUSimulatorMCP,
    _parse_cli_args,
    build_server,
)
from simulator import Simulator


@pytest.fixture
def live_client(monkeypatch):
    sim = Simulator()
    monkeypatch.setattr(srv, "sim", sim)
    monkeypatch.setattr(srv, "_device_api", PRUSimulatorMCP(config_path=srv.config_path, simulator=sim))
    monkeypatch.setattr(srv, "_execution_owner", None)
    monkeypatch.setattr(srv, "_execution_mode", None)
    monkeypatch.setattr(srv, "_execution_cores", ["pru0"])
    srv._clear_history()
    with TestClient(srv.app) as client:
        yield client, sim


def _testclient_transport(client: TestClient):
    def transport(method: str, path: str, body: dict) -> tuple[int, dict]:
        resp = client.request(method, path, json=body)
        return resp.status_code, resp.json()
    return transport


def test_mcp_tools_endpoint_reports_live_simulator_metadata(live_client):
    client, sim = live_client
    resp = client.get("/mcp/tools")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["processor"] == sim.target
    assert data["cores"] == list(sim.cores)
    assert "pru_load" in data["tools"]
    assert "pru_registers" in data["tools"]
    assert "pru_status" in data["tools"]
    assert all(not name.startswith("_") for name in data["tools"])


def test_remote_proxy_mirrors_local_tool_surface_and_signatures(live_client):
    client, _ = live_client
    local = PRUSimulatorMCP(config_path="nonexistent.cfg")
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))

    local_methods = {
        name: inspect.signature(method)
        for name, method in inspect.getmembers(local, predicate=inspect.ismethod)
        if not name.startswith("_")
    }
    remote_methods = {
        name: inspect.signature(method)
        for name, method in inspect.getmembers(remote, predicate=inspect.ismethod)
        if not name.startswith("_")
    }
    assert set(remote_methods) == set(local_methods)
    for name, sig in local_methods.items():
        assert remote_methods[name] == sig


def test_remote_proxy_shares_live_simulator_state_and_broadcasts_to_ui_tabs(live_client):
    client, sim = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))

    with client.websocket_connect("/ws") as ws:
        # UI loads a program; attached MCP reads it from the same simulator.
        ws.send_json({"action": "load", "core": "pru0", "source": "ldi r0, 7\nadd r0, r0, 5\nhalt"})
        loaded = ws.receive_json()
        assert loaded["type"] == "state"
        assert len(loaded["instructions"]) == 3

        status = remote.pru_status()
        assert status["cores"]["pru0"]["pc"] == 0
        assert status["cores"]["pru0"]["halted"] is False

        # Attached MCP steps the live simulator; UI observer receives the live state update.
        step_res = remote.pru_step(core="pru0", count=2)
        assert step_res["pc"] == 2
        assert sim.cores["pru0"].registers.read_full(0) == 12
        assert remote.pru_registers(core="pru0")["r0"] == "0x0000000c"

        seen_pru0 = None
        for _ in range(len(sim.cores)):
            msg = ws.receive_json()
            if msg.get("type") == "state" and msg.get("core") == "pru0":
                seen_pru0 = msg
        assert seen_pru0 is not None
        assert seen_pru0["pc"] == 2
        assert seen_pru0["registers"][0] == "0x0000000C"


def test_read_only_mcp_call_does_not_stop_active_ui_run_but_mutating_call_does(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    assert remote.pru_load(source="add r0, r0, 1\nqba 0", core="pru0")["success"] is True

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "start_execution", "mode": "run"})
        assert ws.receive_json()["running"] is True

        # Read-only queries keep the UI run active.
        assert remote.pru_status()["cores"]["pru0"]["pc"] == 0
        assert remote.pru_gpio_drive_mask(core="pru0") == {"core": "pru0", "drive_mask": 0}
        assert srv._execution_owner is not None

        # Mutating tool stops the active run and notifies the tab.
        remote.pru_step(core="pru0", count=1)
        assert srv._execution_owner is None
        stopped = False
        for _ in range(1 + len(srv.sim.cores)):
            msg = ws.receive_json()
            if msg.get("type") == "execution" and msg.get("running") is False:
                stopped = True
        assert stopped is True


def test_mcp_call_error_handling_and_validation(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))

    # Unknown tool -> 404
    assert client.post("/mcp/call", json={"tool": "no_such_tool", "arguments": {}}).status_code == 404
    # Private attribute -> 422
    assert client.post("/mcp/call", json={"tool": "_elf_metadata", "arguments": {}}).status_code == 422
    # Non-dict arguments -> 422
    assert client.post("/mcp/call", json={"tool": "pru_status", "arguments": []}).status_code == 422
    # Exceptions from tools propagate with matching types on the remote proxy
    with pytest.raises(KeyError):
        remote.pru_step(core="no_such_core", count=1)
    with pytest.raises(ValueError):
        remote.pru_step(core="pru0", count=True)
    with pytest.raises(ValueError):
        RemotePRUSimulatorMCP("ftp://127.0.0.1:8000")


def test_build_server_in_attach_mode_registers_all_tools(live_client, monkeypatch):
    client, _ = live_client
    server = build_server(
        attach_url="http://127.0.0.1:8000",
        transport=_testclient_transport(client),
    )
    assert server is not None
    # Verify CLI parsing supports both --attach and PRU_SIMULATOR_URL.
    args = _parse_cli_args(["--attach", "http://127.0.0.1:8000"])
    assert args.attach == "http://127.0.0.1:8000"
    monkeypatch.setenv("PRU_SIMULATOR_URL", "http://127.0.0.1:9000")
    env_args = _parse_cli_args([])
    assert env_args.attach == "http://127.0.0.1:9000"


def test_attach_rejects_server_side_elf_path_and_vcd_traversal(live_client, tmp_path):
    client, _ = live_client
    # Remote proxy rejects local ELF paths before reading any file or calling the transport.
    calls = []
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("do-not-upload", encoding="utf-8")
    remote = RemotePRUSimulatorMCP(
        "http://127.0.0.1:8000",
        transport=lambda *args: calls.append(args) or (200, {"ok": True, "result": {}}),
    )
    with pytest.raises(ValueError, match="b64"):
        remote.pru_elf_load(core="pru0", path=str(secret_file))
    assert calls == []

    # Direct HTTP request with server-side ELF path is also rejected.
    resp = client.post("/mcp/call", json={"tool": "pru_elf_load", "arguments": {"path": "/etc/passwd"}})
    assert resp.status_code == 400
    assert resp.json()["error_type"] == "ValueError"

    # VCD export rejects absolute paths and parent traversal.
    for bad_path in ("/tmp/escape.vcd", "../escape.vcd", "sub/../../escape.vcd"):
        resp = client.post(
            "/mcp/call",
            json={"tool": "pru_vcd_export", "arguments": {"path": bad_path, "max_steps": 1}},
        )
        assert resp.status_code == 400
        assert resp.json()["error_type"] == "ValueError"


def test_attach_elf_load_updates_only_target_core_and_preserves_session(live_client):
    import base64
    from pathlib import Path

    elf_fixture = Path(__file__).parents[1] / "references" / "pru_encoding_test.out"
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    b64 = base64.b64encode(elf_fixture.read_bytes()).decode("ascii")

    # Populate PRU0 with a program, register value, breakpoint, and attached device.
    assert remote.pru_load(source="ldi r0, 9\nnop\nhalt", core="pru0")["success"] is True
    remote.pru_step(core="pru0", count=1)
    remote.pru_breakpoint(core="pru0", address=2)
    remote.pru_device_attach(profile="ssi_encoder", core="pru0", config={"clock_pin": 2, "data_pin": 3})

    with client.websocket_connect("/ws") as ws:
        res = remote.pru_elf_load(core="pru1", b64=b64)
        assert res["success"] is True
        assert res["entry"] is not None
        assert len(res["sections"]) > 0

        # PRU1 has the loaded ELF; PRU0 and attached devices remain intact.
        loaded_len = len(srv.sim.cores["pru1"].instructions)
        assert loaded_len > 0
        assert remote.pru_disassemble(core="pru1")["program_length"] == loaded_len
        assert len(srv.sim.cores["pru0"].instructions) == 3
        assert srv.sim.cores["pru0"].breakpoints == {2}
        assert srv.sim.cores["pru0"].registers.read_full(0) == 9
        assert len(srv.sim.device_bus.devices) == 1

        seen = {}
        for _ in range(len(srv.sim.cores)):
            msg = ws.receive_json()
            if msg.get("type") == "state":
                seen[msg["core"]] = msg
        assert len(seen["pru1"]["instructions"]) == loaded_len
        assert len(seen["pru0"]["instructions"]) == 3
        assert seen["pru0"]["breakpoints"] == [2]


def test_attach_requires_json_content_type(live_client):
    client, _ = live_client
    resp = client.post(
        "/mcp/call",
        content='{"tool": "pru_status", "arguments": {}}',
        headers={"Content-Type": "text/plain", "Origin": "https://evil.example"},
    )
    assert resp.status_code == 415


def test_attach_enforces_per_call_step_caps(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    assert remote.pru_load(source="add r0, r0, 1\nqba 0", core="pru0")["success"] is True

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "start_execution", "mode": "run"})
        assert ws.receive_json()["running"] is True

        with pytest.raises(ValueError, match="caps pru_step"):
            remote.pru_step(core="pru0", count=srv.MCP_ATTACH_MAX_STEPS + 1)
        with pytest.raises(ValueError, match="caps pru_run_until"):
            remote.pru_run_until(core="pru0", max_steps=srv.MCP_ATTACH_MAX_STEPS + 1)
        with pytest.raises(ValueError, match="caps pru_run_until"):
            remote.pru_run_until(core="pru0", max_cycles=50)  # default max_steps=10000 > 1000
        # Rejected calls must not interrupt the active browser run.
        assert srv._execution_owner is not None

        # A bounded max_cycles call within the cap succeeds.
        res = remote.pru_run_until(core="pru0", max_cycles=10, max_steps=100)
        assert res["reason"] == "budget_exceeded"

    # Default pru_run_until() (max_cycles=0, max_steps=10000) and explicit max_cycles=0 succeed.
    assert remote.pru_load(source="ldi r0, 1\nhalt", core="pru0")["success"] is True
    assert remote.pru_run_until(core="pru0")["reason"] == "halted"
    remote.pru_reset(core="pru0")
    assert remote.pru_run_until(core="pru0", max_cycles=0)["reason"] == "halted"


def test_attach_gpio_drive_mask_respects_device_output_leases(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    remote.pru_device_attach(profile="ssi_encoder", core="pru0", config={"clock_pin": 2, "data_pin": 3})

    # Changing an unleased pin (bit 5) succeeds.
    before = remote.pru_gpio_drive_mask(core="pru0")["drive_mask"]
    updated = remote.pru_gpio_drive_mask(core="pru0", mask=before | (1 << 5))
    assert updated["drive_mask"] & (1 << 5)

    # Flipping a device-leased output pin (data_pin=3 is driven by device, so core must not drive it) fails.
    with pytest.raises(ValueError, match="owned"):
        remote.pru_gpio_drive_mask(core="pru0", mask=before ^ (1 << 3))


def test_attach_enforces_i2c_and_device_pin_overlap_in_both_orders(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))

    # Order 1: generic device on pins 0/1 blocks legacy I2C attach.
    attached = remote.pru_device_attach(
        profile="ssi_encoder", core="pru0", config={"clock_pin": 0, "data_pin": 1}
    )
    with pytest.raises(ValueError, match="legacy I2C"):
        remote.pru_i2c_attach(core="pru0", enabled=True)
    remote.pru_device_detach(device_name=attached["device"]["name"])

    # Order 2: legacy I2C blocks generic device driving pin 0 or 1.
    remote.pru_i2c_attach(core="pru0", enabled=True)
    with pytest.raises(ValueError, match="legacy I2C"):
        remote.pru_device_attach(
            profile="ssi_encoder", core="pru0", config={"clock_pin": 0, "data_pin": 1}
        )
    # Disabling legacy I2C still works.
    assert remote.pru_i2c_attach(core="pru0", enabled=False)["success"] is True


def test_malformed_mutating_mcp_call_preserves_active_browser_run(live_client):
    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    assert remote.pru_load(source="add r0, r0, 1\nqba 0", core="pru0")["success"] is True

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "start_execution", "mode": "run"})
        assert ws.receive_json()["running"] is True

        # Missing required arg (pru_load without source) returns 400 and does NOT stop the run.
        resp = client.post("/mcp/call", json={"tool": "pru_load", "arguments": {}})
        assert resp.status_code == 400
        assert resp.json()["error_type"] == "TypeError"
        assert srv._execution_owner is not None


def test_failed_vcd_export_after_stepping_syncs_observers(live_client, monkeypatch):
    import pathlib

    client, _ = live_client
    remote = RemotePRUSimulatorMCP("http://127.0.0.1:8000", transport=_testclient_transport(client))
    assert remote.pru_load(source="add r0, r0, 1\nqba 0", core="pru0")["success"] is True

    def fail_write_bytes(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(pathlib.Path, "write_bytes", fail_write_bytes)
    with client.websocket_connect("/ws") as ws:
        with pytest.raises(OSError, match="disk full"):
            remote.pru_vcd_export(path="trace.vcd", core="pru0", max_steps=5)
        assert srv.sim.cores["pru0"].counters.cycles > 0

        seen_pru0 = None
        for _ in range(len(srv.sim.cores)):
            msg = ws.receive_json()
            if msg.get("type") == "state" and msg.get("core") == "pru0":
                seen_pru0 = msg
        assert seen_pru0 is not None
        assert seen_pru0["cycles"] == srv.sim.cores["pru0"].counters.cycles
