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
