"""Room MCP server skeleton and its stdio shim."""

import asyncio
import io
import json

import pytest
import pytest_asyncio

from remote_agent_protocol import room, room_shim


def _rpc(method, msg_id=1, **params):
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}


@pytest_asyncio.fixture
async def served(aiohttp_client):
    calls = []

    async def call_tool(job_id, name, arguments):
        calls.append((job_id, name, arguments))
        return f"ok from {job_id}"

    server = room.RoomServer(0, call_tool=call_tool, version="1.2.3")
    client = await aiohttp_client(server.app())
    token = server.issue("job-7")
    return server, client, token, calls


async def _post(client, token, body):
    return await client.post(
        room.ROOM_PATH, json=body, headers={"Authorization": f"Bearer {token}"}
    )


@pytest.mark.asyncio
async def test_initialize_echoes_a_known_protocol_version(served):
    _, client, token, _ = served
    resp = await _post(client, token, _rpc("initialize", protocolVersion="2025-06-18"))
    result = (await resp.json())["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"] == {"name": "rap-room", "version": "1.2.3"}
    assert "tools" in result["capabilities"]


@pytest.mark.asyncio
async def test_unknown_protocol_version_gets_the_newest(served):
    _, client, token, _ = served
    resp = await _post(client, token, _rpc("initialize", protocolVersion="1999-01-01"))
    assert (await resp.json())["result"]["protocolVersion"] == room.PROTOCOL_VERSIONS[0]


@pytest.mark.asyncio
async def test_tools_list_names_the_six_room_tools(served):
    _, client, token, _ = served
    tools = (await (await _post(client, token, _rpc("tools/list"))).json())["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "room_read", "room_send", "room_reply", "task_report", "room_members", "room_delegate",
    }  # fmt: skip
    # No tool lets the caller say who it is: identity comes from the token.
    for tool in tools:
        assert not {"job_id", "agent", "sender", "from"} & set(tool["inputSchema"]["properties"])


@pytest.mark.asyncio
async def test_notification_is_accepted_without_a_body(served):
    _, client, token, _ = served
    resp = await _post(client, token, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert resp.status == 202
    assert await resp.text() == ""


@pytest.mark.asyncio
async def test_tool_call_carries_the_tokens_job(served):
    _, client, token, calls = served
    body = _rpc("tools/call", name="room_read", arguments={"since": "t1", "job_id": "forged"})
    result = (await (await _post(client, token, body)).json())["result"]
    assert result == {"content": [{"type": "text", "text": "ok from job-7"}], "isError": False}
    assert calls[0][0] == "job-7"


@pytest.mark.asyncio
async def test_unknown_tool_is_a_protocol_error(served):
    _, client, token, calls = served
    reply = await (await _post(client, token, _rpc("tools/call", name="rm_rf"))).json()
    assert reply["error"]["code"] == -32602
    assert calls == []


@pytest.mark.asyncio
async def test_tool_failure_is_reported_as_a_tool_error(aiohttp_client):
    async def boom(job_id, name, arguments):
        raise RuntimeError("store offline")

    server = room.RoomServer(0, call_tool=boom)
    client = await aiohttp_client(server.app())
    token = server.issue("j")
    reply = await (await _post(client, token, _rpc("tools/call", name="room_members"))).json()
    assert reply["result"]["isError"] is True
    assert "store offline" in reply["result"]["content"][0]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["Bearer nope", "Bearer ${RAP_ROOM_TOKEN}", "Basic x"])
async def test_unknown_token_is_rejected(served, header):
    _, client, _, calls = served
    resp = await client.post(
        room.ROOM_PATH,
        json=_rpc("tools/call", name="room_read"),
        headers={"Authorization": header},
    )
    assert resp.status == 401
    assert calls == []


async def _keyless(client, body):
    return await (await client.post(room.ROOM_PATH, json=body)).json()


@pytest.mark.asyncio
async def test_keyless_client_can_list_but_not_call_without_a_key(served):
    _, client, _, calls = served
    assert "result" in await _keyless(client, _rpc("initialize", protocolVersion="2025-06-18"))
    assert len((await _keyless(client, _rpc("tools/list")))["result"]["tools"]) == 6
    for arguments in ({}, {"room_key": "guess"}, {"room_key": 7}):
        reply = await _keyless(client, _rpc("tools/call", name="room_read", arguments=arguments))
        assert reply["result"]["isError"] is True
    assert calls == []


@pytest.mark.asyncio
async def test_room_key_argument_identifies_a_gateway_job(served):
    server, client, _, calls = served
    key = server.issue("hermes-job")
    body = _rpc("tools/call", name="room_send", arguments={"room_key": key, "to": "ant"})
    reply = await _keyless(client, body)
    assert reply["result"]["isError"] is False
    assert calls == [("hermes-job", "room_send", {"to": "ant"})]


@pytest.mark.asyncio
async def test_bearer_token_wins_over_a_room_key_argument(served):
    server, client, token, calls = served
    other = server.issue("someone-else")
    await _post(client, token, _rpc("tools/call", name="room_read", arguments={"room_key": other}))
    assert calls == [("job-7", "room_read", {})]


@pytest.mark.asyncio
async def test_live_keys_are_redacted_from_tool_results(aiohttp_client):
    server = room.RoomServer(0)
    leaked = server.issue("victim")
    mine = server.issue("caller")

    async def echo(job_id, name, arguments):
        return f"peer said: use {leaked} and {mine}"

    server._call_tool = echo
    client = await aiohttp_client(server.app())
    reply = await (await _post(client, mine, _rpc("tools/call", name="room_read"))).json()
    assert reply["result"]["content"][0]["text"] == "peer said: use [room key] and [room key]"


@pytest.mark.asyncio
async def test_revoked_token_is_rejected(served):
    server, client, token, _ = served
    server.revoke(token)
    assert (await _post(client, token, _rpc("tools/list"))).status == 401


@pytest.mark.asyncio
async def test_malformed_body_is_rejected(served):
    _, client, token, _ = served
    resp = await client.post(
        room.ROOM_PATH, data=b"{not json", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status == 400
    batch = await _post(client, token, [_rpc("ping")])
    assert batch.status == 400


@pytest.mark.asyncio
async def test_shim_forwards_lines_with_the_bearer_token():
    server = room.RoomServer(0)
    await server.start()
    try:
        token = server.issue("job-9")
        stdin = io.BytesIO(
            b"\n".join(
                json.dumps(m).encode()
                for m in (
                    _rpc("initialize", protocolVersion="2025-06-18"),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    _rpc("tools/list", msg_id=2),
                )
            )
        )
        stdout = io.BytesIO()
        await asyncio.to_thread(room_shim.serve, stdin, stdout, server.url, token)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
        assert [r["id"] for r in replies] == [1, 2]
        assert len(replies[1]["result"]["tools"]) == 6
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_shim_reports_a_rejected_token_against_the_callers_id():
    server = room.RoomServer(0)
    await server.start()
    try:
        line = json.dumps(_rpc("tools/list", msg_id=5)).encode()
        reply = json.loads(await asyncio.to_thread(room_shim.forward, line, server.url, "wrong"))
        assert reply["id"] == 5
        assert "token" in reply["error"]["message"]
    finally:
        await server.stop()


def test_shim_refuses_a_non_loopback_url(monkeypatch):
    monkeypatch.setenv("RAP_ROOM_URL", "http://example.com/mcp")
    assert room_shim.main() == 2


def test_shim_with_an_unexpanded_url_serves_keyless_on_the_fixed_port(monkeypatch):
    """A job RAP didn't give room env (any job before the bridge wires it) still
    starts the shim; otherwise Code Puppy prints a startup failure into the result."""
    monkeypatch.setenv("RAP_ROOM_URL", "${RAP_ROOM_URL}")
    monkeypatch.setenv("RAP_ROOM_TOKEN", "${RAP_ROOM_TOKEN}")
    served = {}
    monkeypatch.setattr(
        room_shim, "serve", lambda _i, _o, url, token: served.update(url=url, token=token)
    )

    assert room_shim.main() == 0
    assert served == {"url": room._gateway_url(), "token": ""}


def test_install_commands_store_env_references_not_values(monkeypatch):
    monkeypatch.setenv("RAP_ROOM_TOKEN", "secret-value")
    for harness in room.HARNESSES:
        joined = " ".join(room.install_command(harness))
        assert "secret-value" not in joined
        assert "remote_agent_protocol.room_shim" in joined
    assert "${RAP_ROOM_TOKEN}" in " ".join(room.install_command("code-puppy"))
    assert room.install_command("hermes", remove=True) == ["hermes", "mcp", "remove", "rap_room"]
    assert room.install_command("openclaw", remove=True) == ["openclaw", "mcp", "unset", "rap_room"]
    with pytest.raises(ValueError):
        room.install_command("codex")


def test_keyless_shim_answers_the_handshake_without_the_room():
    dead = "http://127.0.0.1:9/mcp"  # nothing listens here
    init = room_shim.forward(json.dumps(_rpc("initialize")).encode(), dead, "")
    assert json.loads(init)["result"]["serverInfo"]["name"] == "rap-room"
    tools = room_shim.forward(json.dumps(_rpc("tools/list", msg_id=2)).encode(), dead, "")
    assert len(json.loads(tools)["result"]["tools"]) == 6
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert room_shim.forward(json.dumps(note).encode(), dead, "") == b""
    call = room_shim.forward(json.dumps(_rpc("tools/call", msg_id=3)).encode(), dead, "")
    assert "unreachable" in json.loads(call)["error"]["message"]


@pytest.mark.asyncio
async def test_keyless_shim_forwards_calls_with_the_room_key():
    server = room.RoomServer(0)
    await server.start()
    try:
        key = server.issue("openclaw-job")
        line = json.dumps(
            _rpc("tools/call", name="room_members", arguments={"room_key": key})
        ).encode()
        reply = json.loads(await asyncio.to_thread(room_shim.forward, line, server.url, ""))
        assert reply["result"]["content"][0]["text"] == "The room is not accepting tool calls yet."
    finally:
        await server.stop()


def test_gateway_entries_carry_a_fixed_url_and_no_token():
    for harness in room.GATEWAY_HARNESSES:
        joined = " ".join(room.install_command(harness))
        assert "RAP_ROOM_TOKEN" not in joined
        assert room._gateway_url() in joined
    entry = json.loads(room.install_command("openclaw")[-1])
    assert entry["args"] == ["-m", "remote_agent_protocol.room_shim"]


def test_code_puppy_entry_is_marked_stdio_and_others_are_left_alone(tmp_path):
    path = tmp_path / "mcp_servers.json"
    path.write_text(
        json.dumps({"mcp_servers": {"rap_room": {"command": "py"}, "other": {"url": "u"}}})
    )
    room._mark_stdio(path)
    servers = json.loads(path.read_text())["mcp_servers"]
    assert servers == {"rap_room": {"command": "py", "type": "stdio"}, "other": {"url": "u"}}


def test_install_asks_before_changing_anything(monkeypatch, tmp_path):
    ran = []
    (tmp_path / "config.yaml").write_text("x: 1\n")
    monkeypatch.setattr(room.shutil, "which", lambda name: f"C:/bin/{name}.exe")
    monkeypatch.setattr(room.subprocess, "run", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(room, "_config_files", lambda h, exe: [tmp_path / "config.yaml"])
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert room.run_install("hermes", remove=False, assume_yes=False) == 1
    assert ran == []
    assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]
