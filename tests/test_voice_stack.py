"""One-command voice stack: discovery, ordering, and readiness gating."""

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from remote_agent_protocol import config as cfg
from remote_agent_protocol import voice_stack


@pytest.fixture(autouse=True)
def _no_running_instance(monkeypatch):
    """Answer the launcher's single-instance guard for every test in this file.

    Whether this machine happens to be running the app is never what these
    tests are about, but it would otherwise decide their outcome. The same goes
    for a developer .env that makes the brain cloud-only: the shipped default
    keeps the local fallback, and the tests that need cloud-only say so.
    """
    monkeypatch.setattr(voice_stack.process_guard, "instance_is_running", lambda: False)
    monkeypatch.setattr(cfg, "CLOUD_LLM_LOCAL_FALLBACK", True)


def test_frontend_is_found_next_to_this_repo(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_HOME", "")
    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path / "remote-agent-protocol")
    sibling = tmp_path / "speech-to-speech"
    sibling.mkdir()

    assert voice_stack.resolve_s2s_home() == sibling


def test_explicit_s2s_home_wins_over_the_sibling(monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(cfg, "S2S_HOME", str(elsewhere))

    assert voice_stack.resolve_s2s_home() == elsewhere


def test_missing_frontend_reports_none_rather_than_a_bad_path(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_HOME", str(tmp_path / "nope"))

    assert voice_stack.resolve_s2s_home() is None


def test_incomplete_frontend_checkout_is_itemized(tmp_path):
    (tmp_path / "run-rap-brain.cmd").write_text("", encoding="utf-8")

    missing = voice_stack.missing_frontend_pieces(tmp_path)

    assert missing == ["run-realtime-client.cmd", ".venv"]


def test_complete_frontend_checkout_reports_nothing_missing(tmp_path):
    for name in ("run-rap-brain.cmd", "run-realtime-client.cmd"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / ".venv").mkdir()

    assert voice_stack.missing_frontend_pieces(tmp_path) == []


def test_dynamic_stack_ports_are_distinct(monkeypatch):
    ports = iter([41001, 41001, 41002])
    monkeypatch.setattr(voice_stack, "free_loopback_port", lambda: next(ports))

    assert voice_stack.select_stack_ports() == (41001, 41002)


def test_explicit_stack_ports_reach_every_stage(tmp_path):
    stages = voice_stack.build_stages(tmp_path, bridge_port=41001, ws_port=41002)
    server_args = stages[1].args
    client_args = stages[2].args

    assert server_args[server_args.index("--ws_port") + 1] == "41002"
    assert (
        server_args[server_args.index("--responses_api_base_url") + 1]
        == "http://127.0.0.1:41001/v1"
    )
    assert client_args[client_args.index("--port") + 1] == "41002"
    assert (
        client_args[client_args.index("--avatar-envelope-url") + 1]
        == "http://127.0.0.1:41001/api/avatar-envelope"
    )


def test_child_environment_advertises_selected_dynamic_ports(monkeypatch):
    monkeypatch.setenv("S2S_BRIDGE_PORT", "old")
    monkeypatch.setenv("S2S_WS_PORT", "old")

    env = voice_stack.child_env(
        bridge_port=41001, ws_port=41002, bridge_api_key="per-launch-secret"
    )

    assert env["RAP_MODE"] == "brain"
    assert env["S2S_BRIDGE_PORT"] == "41001"
    assert env["S2S_WS_PORT"] == "41002"
    assert env["S2S_BRIDGE_API_KEY"] == "per-launch-secret"


def test_children_extract_models_on_the_data_drive(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path / "data")
    for key in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(key, "full-system-drive")

    env = voice_stack.child_env()

    expected = str((cfg.DATA_DIR / "stack-tmp").resolve())
    assert (cfg.DATA_DIR / "stack-tmp").is_dir()
    for key in ("TMP", "TEMP", "TMPDIR"):
        assert env[key] == expected
        assert os.environ[key] == "full-system-drive"


def test_stages_start_brain_then_server_then_client(tmp_path):
    stages = voice_stack.build_stages(tmp_path)

    assert [stage.name for stage in stages] == [
        "RAP brain + GUI",
        "speech-to-speech server",
        "speech-to-speech client",
    ]
    # Every stage owns a real boundary: brain health, server listener, then
    # client audio streams plus a confirmed realtime WebSocket session.
    assert all(stage.ready is not None for stage in stages)


def test_client_readiness_uses_a_rap_owned_file(tmp_path):
    client = voice_stack.build_stages(tmp_path)[2]

    assert client.ready_file == (cfg.DATA_DIR / "s2s_client.ready").resolve()
    assert client.args[client.args.index("--ready-file") + 1] == str(client.ready_file)


def test_client_ready_file_requires_valid_ready_json(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_stack, "process_is_running", lambda pid: pid == 123)
    path = tmp_path / "client.ready"
    probe = voice_stack.file_ready(path)

    assert probe() is False
    path.write_text("garbage", encoding="utf-8")
    assert probe() is False
    path.write_text('{"ready": false, "pid": 123}', encoding="utf-8")
    assert probe() is False
    path.write_text('{"ready": true, "pid": 123}', encoding="utf-8")
    assert probe() is True


def test_client_ready_file_rejects_a_dead_pid(monkeypatch, tmp_path):
    path = tmp_path / "client.ready"
    path.write_text('{"ready": true, "pid": 123}', encoding="utf-8")
    monkeypatch.setattr(voice_stack, "process_is_running", lambda _pid: False)

    assert voice_stack.file_ready(path)() is False


def test_spawn_removes_a_stale_ready_file(monkeypatch, tmp_path):
    ready_file = tmp_path / "client.ready"
    ready_file.write_text('{"ready": true, "pid": 1}', encoding="utf-8")
    # Stale means its process is gone, so nothing is there to be reaped.
    monkeypatch.setattr(voice_stack, "process_is_running", lambda _pid: False)
    stage = voice_stack.Stage(
        name="client",
        args=["client"],
        cwd=tmp_path,
        ready_file=ready_file,
    )
    observed = []

    def popen(*_args, **_kwargs):
        observed.append(ready_file.exists())
        return _FakeProcess()

    monkeypatch.setattr(voice_stack.subprocess, "Popen", popen)

    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path)  # keep the real logs/ intact
    voice_stack._spawn(stage, {})

    assert observed == [False]


def test_server_start_allows_time_for_model_loading(tmp_path):
    stages = voice_stack.build_stages(tmp_path)

    assert stages[1].ready_timeout > stages[0].ready_timeout


def test_children_are_forced_into_brain_mode(monkeypatch):
    monkeypatch.setenv("RAP_MODE", "full")

    assert voice_stack.child_env()["RAP_MODE"] == "brain"


def test_port_probe_tracks_a_real_listener():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    probe = voice_stack.port_open("127.0.0.1", port)
    try:
        assert probe() is True
    finally:
        listener.close()

    assert probe() is False


def test_realtime_probe_waits_for_its_pipeline_slot_to_return_idle(monkeypatch):
    websocket_calls = []

    class Connection:
        def __enter__(self):
            websocket_calls.append("connect")
            return self

        def __exit__(self, *_args):
            return None

        def recv(self, timeout=None):
            assert timeout == 2.0
            return '{"type":"session.created","session":{"id":"session-1"}}'

    class Response:
        def __init__(self, state):
            self.state = state
            self.status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            in_use = 0 if self.state == "idle" else 1
            return json.dumps(
                {"in_use": in_use, "units": [{"index": 0, "state": self.state}]}
            ).encode()

    pool_states = iter(["draining", "idle"])
    monkeypatch.setattr(voice_stack, "websocket_connect", lambda *_a, **_k: Connection())
    monkeypatch.setattr(
        voice_stack.urllib.request,
        "urlopen",
        lambda *_a, **_k: Response(next(pool_states)),
    )
    probe = voice_stack.realtime_ready(
        "ws://127.0.0.1:8767/v1/realtime",
        "http://127.0.0.1:8767/v1/pool",
    )

    assert probe() is False
    assert probe() is True
    assert websocket_calls == ["connect"]


def test_http_probe_tracks_a_real_endpoint():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    probe = voice_stack.http_ok(f"http://127.0.0.1:{port}/health")
    try:
        assert probe() is True
    finally:
        server.shutdown()
        server.server_close()

    assert probe() is False


def test_run_stack_uses_dynamic_ports_instead_of_legacy_collisions(monkeypatch, tmp_path):
    home = _kokoro_frontend(tmp_path, launcher_text="--tts pocket")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack, "select_stack_ports", lambda: (41001, 41002))
    monkeypatch.setattr(
        voice_stack,
        "occupied_ports",
        lambda bridge_port=None, ws_port=None: [],
    )
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: None)
    spawned = []

    def spawn(stage, env):
        spawned.append((stage, env))
        return _FakeProcess(exit_code=1)

    monkeypatch.setattr(voice_stack, "_spawn", spawn)

    assert voice_stack.run_stack() == 1
    assert spawned[0][1]["S2S_BRIDGE_PORT"] == "41001"
    assert spawned[0][1]["S2S_WS_PORT"] == "41002"


def _ollama_that_starts_on_demand(monkeypatch, *, tags_once_started):
    """Report Ollama as down until start_ollama() is called, then serving."""
    state = {"running": False, "started_on": None}

    def tags(*_args):
        return list(tags_once_started) if state["running"] else None

    def start(address, timeout=90.0):
        state["running"] = True
        state["started_on"] = address
        return True

    monkeypatch.setattr(voice_stack, "ollama_tags", tags)
    monkeypatch.setattr(voice_stack, "start_ollama", start)
    return state


def test_a_stopped_ollama_is_started_rather_than_reported(monkeypatch):
    state = _ollama_that_starts_on_demand(
        monkeypatch, tags_once_started=[f"{cfg.LLM_MODEL}:latest"]
    )

    assert voice_stack.ensure_llm_backend() is None
    assert state["started_on"] == "localhost:11434"


def test_an_ollama_that_will_not_start_is_reported(monkeypatch):
    monkeypatch.setattr(voice_stack, "ollama_tags", lambda *_args: None)
    monkeypatch.setattr(voice_stack, "start_ollama", lambda *_args, **_kwargs: False)

    problem = voice_stack.ensure_llm_backend()

    assert problem is not None and "Could not start Ollama" in problem


def test_a_remote_ollama_is_never_started_locally(monkeypatch):
    monkeypatch.setattr(cfg, "OLLAMA_HOST", "http://192.168.1.50:11434")
    monkeypatch.setattr(voice_stack, "ollama_tags", lambda *_args: None)
    monkeypatch.setattr(
        voice_stack,
        "start_ollama",
        lambda *_args, **_kwargs: pytest.fail("started a server for another machine"),
    )

    assert "not this machine" in (voice_stack.ensure_llm_backend() or "")


def test_a_custom_local_port_is_where_ollama_gets_bound(monkeypatch):
    monkeypatch.setattr(cfg, "OLLAMA_HOST", "http://127.0.0.1:11500")

    assert voice_stack.local_ollama_address() == "127.0.0.1:11500"


def test_an_unregistered_chat_model_is_reported_before_launching(monkeypatch):
    monkeypatch.setattr(voice_stack, "ollama_tags", lambda *_args: ["something-else:latest"])

    problem = voice_stack.ensure_llm_backend()

    assert problem is not None and cfg.LLM_MODEL in problem


def test_a_serving_ollama_with_the_chat_model_is_left_alone(monkeypatch):
    monkeypatch.setattr(voice_stack, "ollama_tags", lambda *_args: [f"{cfg.LLM_MODEL}:latest"])
    monkeypatch.setattr(
        voice_stack,
        "start_ollama",
        lambda *_args, **_kwargs: pytest.fail("restarted an Ollama that was already serving"),
    )

    assert voice_stack.ensure_llm_backend() is None


_DEVICE_TABLE = {
    "default": [1, 6],
    "devices": [
        {"index": 1, "name": "Microphone (Lenovo Performance Audio)", "inputs": 2, "outputs": 0},
        {"index": 6, "name": "Speakers (Realtek(R) Audio)", "inputs": 0, "outputs": 8},
        {"index": 46, "name": "Microphone (Steam Streaming Microphone)", "inputs": 8, "outputs": 0},
    ],
}


def test_an_unconfigured_microphone_falls_back_to_the_system_default():
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "", capture=True) == 1


def test_a_microphone_is_matched_by_name_not_by_remembered_index():
    index = voice_stack.resolve_audio_device(_DEVICE_TABLE, "steam streaming", capture=True)

    assert index == 46


def test_a_valid_literal_index_is_honoured():
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "46", capture=True) == 46


def test_a_literal_index_must_exist_and_support_the_requested_direction():
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "999", capture=True) is None
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "6", capture=True) is None
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "1", capture=False) is None


def test_a_named_device_that_is_gone_resolves_to_nothing():
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "yeti", capture=True) is None


def test_a_microphone_is_never_matched_against_an_output_only_device():
    assert voice_stack.resolve_audio_device(_DEVICE_TABLE, "realtek", capture=True) is None


def test_the_client_is_told_which_devices_to_open(tmp_path):
    client = voice_stack.build_stages(tmp_path, input_device=1, output_device=6)[2].args

    assert client[client.index("--input-device") + 1] == "1"
    assert client[client.index("--output-device") + 1] == "6"


def test_unresolved_devices_leave_the_frontends_own_choice_alone(tmp_path):
    client = voice_stack.build_stages(tmp_path)[2].args

    assert "--input-device" not in client and "--output-device" not in client


def test_speakers_are_left_alone_unless_explicitly_configured(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_INPUT_DEVICE", "")
    monkeypatch.setattr(cfg, "S2S_OUTPUT_DEVICE", "")
    monkeypatch.setattr(voice_stack, "audio_devices", lambda _home: _DEVICE_TABLE)

    assert voice_stack.select_audio_devices(tmp_path) == (1, None)


def test_configured_speakers_are_resolved_too(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_INPUT_DEVICE", "lenovo")
    monkeypatch.setattr(cfg, "S2S_OUTPUT_DEVICE", "realtek")
    monkeypatch.setattr(voice_stack, "audio_devices", lambda _home: _DEVICE_TABLE)

    assert voice_stack.select_audio_devices(tmp_path) == (1, 6)


def test_an_unreadable_device_table_defers_to_the_frontend(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_stack, "audio_devices", lambda _home: None)

    assert voice_stack.select_audio_devices(tmp_path) == (None, None)


def test_run_stack_refuses_to_launch_without_a_reachable_brain_backend(monkeypatch, tmp_path):
    home = _kokoro_frontend(tmp_path, launcher_text="--tts pocket")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: "Ollama is not answering")
    spawned = []
    monkeypatch.setattr(voice_stack, "_spawn", lambda *a: spawned.append(a))

    assert voice_stack.run_stack() == 2
    assert spawned == []


def test_a_failed_stage_reports_the_tail_of_its_own_log(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path)
    log = tmp_path / "logs" / "speech-to-speech-server.log"
    log.parent.mkdir()
    log.write_text("loading models\nopenai.InternalServerError: 500\n", encoding="utf-8")

    excerpt = voice_stack.log_excerpt("speech-to-speech server")

    assert "openai.InternalServerError: 500" in excerpt


def test_a_missing_stage_log_still_points_at_where_it_should_be(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path)

    assert "speech-to-speech-server.log" in voice_stack.log_excerpt("speech-to-speech server")


def test_run_stack_explains_a_missing_frontend(monkeypatch):
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: None)
    spawned = []
    monkeypatch.setattr(voice_stack, "_spawn", lambda *a: spawned.append(a))

    assert voice_stack.run_stack() == 2
    assert spawned == []


class _FakeProcess:
    def __init__(self, exit_code=None):
        self.returncode = exit_code
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


def test_a_stage_that_exits_while_publishing_ready_is_not_accepted(tmp_path):
    stage = voice_stack.Stage(
        name="client",
        args=[],
        cwd=tmp_path,
        ready=lambda: True,
    )

    class ExitsDuringProbe(_FakeProcess):
        def __init__(self):
            super().__init__()
            self.polls = iter([None, 1])

        def poll(self):
            self.returncode = next(self.polls)
            return self.returncode

    assert voice_stack._await_ready(stage, ExitsDuringProbe()) is False


def test_a_stage_that_dies_before_ready_stops_the_launch(monkeypatch, tmp_path):
    for name in ("run-rap-brain.cmd", "run-realtime-client.cmd"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: tmp_path)
    # Independent of whether a real stack happens to be running on this machine.
    monkeypatch.setattr(voice_stack, "occupied_ports", lambda *_args: [])
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: None)

    spawned = []

    def fake_spawn(stage, env):
        # The brain never comes up, so nothing downstream should be launched.
        process = _FakeProcess(exit_code=1)
        spawned.append(stage.name)
        return process

    monkeypatch.setattr(voice_stack, "_spawn", fake_spawn)

    assert voice_stack.run_stack() == 1
    assert spawned == ["RAP brain + GUI"]


def test_shutdown_uses_soft_stop_before_force(monkeypatch, tmp_path):
    calls = []
    stage = voice_stack.Stage(
        name="brain",
        args=[],
        cwd=tmp_path,
        stop=lambda: calls.append("soft-stop") or True,
    )
    process = _FakeProcess()

    def wait(timeout=None):
        calls.append(("wait", timeout))
        process.returncode = 0
        return 0

    process.wait = wait
    monkeypatch.setattr(voice_stack, "_force_process_tree", lambda _process: calls.append("force"))

    voice_stack._shutdown([(stage, process)])

    assert calls == ["soft-stop", ("wait", 10)]
    assert process.terminated is False


def test_windows_force_stop_targets_the_entire_process_tree(monkeypatch):
    calls = []

    class Process:
        pid = 4242

        def terminate(self):
            raise AssertionError("taskkill tree path was not used")

    class Result:
        returncode = 0

    monkeypatch.setattr(voice_stack.sys, "platform", "win32")
    monkeypatch.setattr(
        voice_stack.subprocess,
        "run",
        lambda args, **kwargs: calls.append((args, kwargs)) or Result(),
    )

    voice_stack._force_process_tree(Process())

    assert calls[0][0] == ["taskkill", "/PID", "4242", "/T", "/F"]
    assert calls[0][1]["timeout"] == 15


def test_shutdown_force_kills_tree_when_no_soft_stop_exists(monkeypatch, tmp_path):
    stage = voice_stack.Stage(name="server", args=[], cwd=tmp_path)
    process = _FakeProcess()
    forced = []
    monkeypatch.setattr(voice_stack, "_force_process_tree", forced.append)

    voice_stack._shutdown([(stage, process)])

    assert forced == [process]
    assert process.terminated is False


def test_shutdown_stops_children_in_reverse_order(monkeypatch, tmp_path):
    stages = [voice_stack.Stage(name=f"stage-{index}", args=[], cwd=tmp_path) for index in range(3)]
    processes = [_FakeProcess() for _ in stages]
    forced = []
    monkeypatch.setattr(voice_stack, "_force_process_tree", forced.append)

    voice_stack._shutdown(list(zip(stages, processes)))

    assert forced == list(reversed(processes))


@pytest.mark.parametrize("already_exited", [0, 3])
def test_shutdown_leaves_already_exited_children_alone(tmp_path, already_exited):
    stage = voice_stack.build_stages(tmp_path)[0]
    process = _FakeProcess(exit_code=already_exited)

    voice_stack._shutdown([(stage, process)])

    assert process.terminated is False


def test_server_receives_authoritative_network_and_brain_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_WS_PORT", 9777)
    monkeypatch.setattr(cfg, "S2S_BRIDGE_PORT", 9888)
    monkeypatch.setattr(cfg, "S2S_BRIDGE_API_KEY", "secret")
    monkeypatch.setattr(cfg, "S2S_BRIDGE_MODEL", "rap-test-model")

    args = voice_stack.build_stages(tmp_path)[1].args

    assert args[args.index("--ws_host") + 1] == "127.0.0.1"
    assert args[args.index("--ws_port") + 1] == "9777"
    assert args[args.index("--responses_api_base_url") + 1] == "http://127.0.0.1:9888/v1"
    # =value, not a separate token: a token-urlsafe API key can start with
    # "-", which argparse would otherwise mistake for a new flag.
    assert "--responses_api_api_key=secret" in args
    assert args[args.index("--model_name") + 1] == "rap-test-model"


def test_a_bridge_api_key_starting_with_a_dash_is_never_split_from_its_flag(tmp_path):
    """secrets.token_urlsafe's alphabet includes "-"; a token starting with
    one must still parse as this flag's value, not look like a new flag.
    """
    dashy_key = "-looks-like-a-flag-but-is-really-the-random-token"

    server_args = voice_stack.build_stages(tmp_path, bridge_api_key=dashy_key)[1].args
    client_args = voice_stack.build_stages(tmp_path, bridge_api_key=dashy_key)[2].args

    assert f"--responses_api_api_key={dashy_key}" in server_args
    assert f"--avatar-envelope-api-key={dashy_key}" in client_args
    assert f"--turn-timing-api-key={dashy_key}" in client_args
    assert f"--input-state-api-key={dashy_key}" in client_args


def test_server_streams_sentence_by_sentence_for_realtime_speech(tmp_path):
    # The upstream default batches 3 sentences before TTS starts speaking;
    # a voice assistant that waits three sentences is not a voice assistant.
    args = voice_stack.build_stages(tmp_path)[1].args

    assert args[args.index("--stream_batch_sentences") + 1] == "1"


def test_client_receives_a_timing_file_for_latency_forensics(tmp_path):
    args = voice_stack.build_stages(tmp_path)[2].args

    expected = str((cfg.DATA_DIR / "s2s_turn_timings.jsonl").resolve())
    assert args[args.index("--timing-file") + 1] == expected


def test_each_stage_logs_to_its_own_file():
    path = voice_stack.stage_log_path("speech-to-speech server")

    assert path.name == "speech-to-speech-server.log"
    assert path.parent.name == "logs"


def test_client_receives_the_announce_file_for_agent_summaries(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_ANNOUNCE_FILE", str(tmp_path / "announce.json"))

    args = voice_stack.build_stages(tmp_path)[2].args

    assert args[args.index("--announce-file") + 1] == str(tmp_path / "announce.json")


def test_client_receives_authoritative_paths_not_the_scripts_hardcoded_ones(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "S2S_MIC_MUTE_FILE", str(tmp_path / "mute.flag"))
    monkeypatch.setattr(cfg, "S2S_VOICE_FILE", str(tmp_path / "voice.txt"))
    monkeypatch.setattr(cfg, "S2S_BRIDGE_PORT", 9999)
    monkeypatch.setattr(cfg, "S2S_WS_PORT", 9777)
    monkeypatch.setattr(cfg, "S2S_BRIDGE_API_KEY", "secret")

    args = voice_stack.build_stages(tmp_path)[2].args

    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "9777"
    assert args[args.index("--external-voice-file") + 1] == str(tmp_path / "voice.txt")
    assert args[args.index("--external-mute-file") + 1] == str(tmp_path / "mute.flag")
    assert (
        args[args.index("--avatar-envelope-url") + 1] == "http://127.0.0.1:9999/api/avatar-envelope"
    )
    assert "--avatar-envelope-api-key=secret" in args
    assert args[args.index("--input-state-url") + 1] == "http://127.0.0.1:9999/api/input-state"
    assert "--input-state-api-key=secret" in args


def _kokoro_frontend(tmp_path, launcher_text="--tts kokoro"):
    (tmp_path / "run-rap-brain.cmd").write_text(launcher_text, encoding="utf-8")
    (tmp_path / "run-realtime-client.cmd").write_text("", encoding="utf-8")
    venv = tmp_path / ".venv/Scripts"
    venv.mkdir(parents=True)
    return tmp_path


def test_kokoro_requirements_are_skipped_for_other_tts_backends(tmp_path):
    _kokoro_frontend(tmp_path, launcher_text="--tts pocket")

    assert voice_stack.missing_kokoro_requirements(tmp_path) == []


def test_kokoro_requirements_are_skipped_when_no_venv_python(tmp_path):
    _kokoro_frontend(tmp_path)

    # No python.exe to probe with, so report nothing rather than a false alarm.
    assert voice_stack.missing_kokoro_requirements(tmp_path) == []


def test_kokoro_gaps_are_reported_from_the_frontend_venv(tmp_path, monkeypatch):
    home = _kokoro_frontend(tmp_path)
    (home / ".venv/Scripts/python.exe").write_text("", encoding="utf-8")

    class Result:
        stdout = "kokoro en_core_web_sm"

    monkeypatch.setattr(voice_stack.subprocess, "run", lambda *a, **k: Result())

    assert voice_stack.missing_kokoro_requirements(home) == ["kokoro", "en_core_web_sm"]


def test_a_satisfied_kokoro_venv_reports_no_gaps(tmp_path, monkeypatch):
    home = _kokoro_frontend(tmp_path)
    (home / ".venv/Scripts/python.exe").write_text("", encoding="utf-8")

    class Result:
        stdout = " "

    monkeypatch.setattr(voice_stack.subprocess, "run", lambda *a, **k: Result())

    assert voice_stack.missing_kokoro_requirements(home) == []


def test_missing_spacy_model_stops_the_launch_with_the_real_cause(tmp_path, monkeypatch, caplog):
    home = _kokoro_frontend(tmp_path)
    (home / ".venv/Scripts/python.exe").write_text("", encoding="utf-8")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack, "missing_kokoro_requirements", lambda h: ["en_core_web_sm"])
    spawned = []
    monkeypatch.setattr(voice_stack, "_spawn", lambda *a: spawned.append(a))

    assert voice_stack.run_stack() == 2
    assert spawned == []


def test_occupied_ports_names_whatever_is_already_listening(monkeypatch):
    monkeypatch.setattr(cfg, "S2S_BRIDGE_PORT", 8788)
    monkeypatch.setattr(cfg, "S2S_WS_PORT", 8767)
    monkeypatch.setattr(
        voice_stack,
        "port_open",
        lambda host, port: lambda: port == 8767,
    )

    assert voice_stack.occupied_ports() == [("speech-to-speech server", 8767)]


def test_a_free_machine_reports_no_occupied_ports(monkeypatch):
    monkeypatch.setattr(
        voice_stack,
        "port_open",
        lambda host, port: lambda: False,
    )

    assert voice_stack.occupied_ports() == []


def test_a_launch_refuses_while_another_instance_holds_the_slot(monkeypatch, tmp_path):
    # Windows releases the mutex when its holder dies, crash included, so a held
    # lock is always a live process -- never leftover state. An instance someone
    # walked away from and one they are using run the same command line, so
    # taking the slot means killing a working app. Refuse and let them close it.
    home = _kokoro_frontend(tmp_path, launcher_text="--tts pocket")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: None)
    monkeypatch.setattr(voice_stack.process_guard, "instance_is_running", lambda: True)
    monkeypatch.setattr(
        voice_stack.process_guard,
        "reclaim_instance_slot",
        lambda *a, **k: pytest.fail("a live instance must never be reclaimed"),
    )
    spawned = []
    monkeypatch.setattr(
        voice_stack, "_spawn", lambda stage, env: spawned.append(stage.name) or _FakeProcess(1)
    )

    assert voice_stack.run_stack() == 2
    assert spawned == [], "nothing may be started while another instance holds the slot"


def test_a_second_launch_refuses_instead_of_duplicating(monkeypatch, tmp_path):
    # Each launch picks ephemeral ports, so a port probe can only ever report
    # "free"; the app's own single-instance lock is what knows it is up.
    home = _kokoro_frontend(tmp_path, launcher_text="--tts pocket")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack.process_guard, "instance_is_running", lambda: True)
    # A slot that cannot be reclaimed means a genuinely running app.
    monkeypatch.setattr(voice_stack.process_guard, "reclaim_instance_slot", lambda: False)
    spawned = []
    monkeypatch.setattr(voice_stack, "_spawn", lambda *a: spawned.append(a))

    assert voice_stack.run_stack() == 2
    assert spawned == []


def test_a_clear_machine_proceeds_past_the_instance_guard(monkeypatch, tmp_path):
    home = _kokoro_frontend(tmp_path, launcher_text="--tts pocket")
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: home)
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: None)
    spawned = []

    def fake_spawn(stage, env):
        spawned.append(stage.name)
        return _FakeProcess(exit_code=1)

    monkeypatch.setattr(voice_stack, "_spawn", fake_spawn)

    voice_stack.run_stack()
    assert spawned == ["RAP brain + GUI"]


# Seven frontend instances were found alive at once on 2026-09-14, one per
# stack start since the day before, each still holding the microphone.


def test_a_frontend_left_by_an_earlier_run_is_stopped_before_starting_a_new_one(
    monkeypatch, tmp_path
):
    ready = tmp_path / "s2s_client.ready"
    ready.write_text(json.dumps({"pid": 4242, "ready": True}), encoding="utf-8")
    killed: list[list[str]] = []
    monkeypatch.setattr(voice_stack.sys, "platform", "win32")
    monkeypatch.setattr(voice_stack, "process_is_running", lambda pid: pid == 4242)
    monkeypatch.setattr(
        voice_stack.subprocess, "run", lambda args, **kw: killed.append(args) or None
    )

    reaped = voice_stack.reap_previous_stage(ready)

    assert reaped == 4242
    # /T as well: the frontend spawns an audio child that outlives it.
    assert killed and "4242" in killed[0] and "/T" in killed[0]


def _server_stage(tmp_path):
    return voice_stack.Stage(
        name="speech-to-speech server",
        args=[str(tmp_path / "run-rap-brain.cmd"), "--ws_port", "5"],
        cwd=tmp_path,
        pid_file=tmp_path / "s2s_server.pid",
    )


class _LaunchedProcess(_FakeProcess):
    pid = 5151


def test_a_server_left_by_an_earlier_run_is_stopped_and_this_one_recorded(monkeypatch, tmp_path):
    """2026-09-27 01:36: the 00:57 run's speech server was still up at 01:24 with its
    own CPU copies of Parakeet and Kokoro, slowing the new run's transcription;
    nothing recorded it, so nothing could stop it."""
    stage = _server_stage(tmp_path)
    stage.pid_file.write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    killed: list[list[str]] = []
    monkeypatch.setattr(voice_stack, "process_is_running", lambda pid: pid == 4242)
    monkeypatch.setattr(
        voice_stack,
        "process_command_line",
        lambda pid: 'cmd.exe /c ""H:\\s2s\\run-rap-brain.cmd" --ws_port 8767"',
    )
    monkeypatch.setattr(voice_stack.sys, "platform", "win32")
    monkeypatch.setattr(
        voice_stack.subprocess, "run", lambda args, **kw: killed.append(args) or None
    )
    monkeypatch.setattr(voice_stack.subprocess, "Popen", lambda *a, **k: _LaunchedProcess())

    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path)  # keep the real logs/ intact
    voice_stack._spawn(stage, {})

    assert killed and "4242" in killed[0] and "/T" in killed[0]
    assert json.loads(stage.pid_file.read_text(encoding="utf-8"))["pid"] == 5151


def test_a_recorded_pid_now_owned_by_another_program_is_left_alone(monkeypatch, tmp_path):
    stage = _server_stage(tmp_path)
    stage.pid_file.write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    monkeypatch.setattr(voice_stack, "process_is_running", lambda pid: True)
    monkeypatch.setattr(voice_stack, "process_command_line", lambda pid: "notepad.exe")
    monkeypatch.setattr(
        voice_stack.subprocess, "run", lambda *a, **k: pytest.fail("killed an unrelated pid")
    )
    monkeypatch.setattr(voice_stack.subprocess, "Popen", lambda *a, **k: _LaunchedProcess())

    monkeypatch.setattr(voice_stack, "REPO_ROOT", tmp_path)  # keep the real logs/ intact
    voice_stack._spawn(stage, {})


def test_the_server_and_brain_stages_record_their_pids(tmp_path):
    brain, server, _client = voice_stack.build_stages(tmp_path)

    assert brain.pid_file == (cfg.DATA_DIR / "rap_brain.pid").resolve()
    assert server.pid_file == (cfg.DATA_DIR / "s2s_server.pid").resolve()


def _frontend_with_torch(tmp_path, *, launcher_device, cuda_line):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "run-rap-brain.cmd").write_text(
        f"speech-to-speech.exe --parakeet_tdt_device {launcher_device} ^\n", encoding="utf-8"
    )
    torch_dir = tmp_path / ".venv/Lib/site-packages/torch"
    torch_dir.mkdir(parents=True)
    (torch_dir / "version.py").write_text(
        f"__version__ = '2.11.0'\n{cuda_line}\n", encoding="utf-8"
    )
    return tmp_path


def test_a_cpu_only_torch_under_a_cuda_launcher_is_caught(tmp_path):
    """logs/speech-to-speech-server.log 2026-09-27: "CUDA requested but not available.
    Falling back to CPU" -- a uv sync had swapped in PyPI's CPU-only wheel, and
    every reply's transcription took ~3 s instead of a fraction of one."""
    home = _frontend_with_torch(
        tmp_path, launcher_device="cuda", cuda_line="cuda: Optional[str] = None"
    )

    assert voice_stack.cpu_only_torch_for_cuda_launcher(home) is True


def test_a_cuda_torch_or_a_cpu_launcher_is_fine(tmp_path):
    cuda_build = _frontend_with_torch(
        tmp_path / "a", launcher_device="cuda", cuda_line="cuda: Optional[str] = '12.8'"
    )
    cpu_launcher = _frontend_with_torch(
        tmp_path / "b", launcher_device="cpu", cuda_line="cuda: Optional[str] = None"
    )

    assert voice_stack.cpu_only_torch_for_cuda_launcher(cuda_build) is False
    assert voice_stack.cpu_only_torch_for_cuda_launcher(cpu_launcher) is False
    assert voice_stack.cpu_only_torch_for_cuda_launcher(tmp_path / "missing") is False


def test_a_dead_pid_in_the_handshake_file_is_left_alone(monkeypatch, tmp_path):
    ready = tmp_path / "s2s_client.ready"
    ready.write_text(json.dumps({"pid": 4242, "ready": True}), encoding="utf-8")
    monkeypatch.setattr(voice_stack, "process_is_running", lambda pid: False)
    monkeypatch.setattr(
        voice_stack.subprocess, "run", lambda *a, **k: pytest.fail("killed a dead pid")
    )

    assert voice_stack.reap_previous_stage(ready) is None


def test_a_missing_or_unreadable_handshake_file_is_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(
        voice_stack.subprocess, "run", lambda *a, **k: pytest.fail("nothing to kill")
    )
    assert voice_stack.reap_previous_stage(tmp_path / "absent.ready") is None

    garbled = tmp_path / "garbled.ready"
    garbled.write_text("not json at all", encoding="utf-8")
    assert voice_stack.reap_previous_stage(garbled) is None


# A second launch used to take the single-instance slot by killing whatever
# held it, which on 2026-09-15 terminated a healthy running stack mid-session.


def _preflight_ok(monkeypatch, tmp_path):
    """Get run_stack past its environment checks so the guard is what decides."""
    monkeypatch.setattr(voice_stack, "resolve_s2s_home", lambda: tmp_path)
    monkeypatch.setattr(voice_stack, "missing_frontend_pieces", lambda _home: [])
    monkeypatch.setattr(voice_stack, "missing_kokoro_requirements", lambda _home: [])
    monkeypatch.setattr(voice_stack, "ensure_llm_backend", lambda: None)


def test_the_launcher_tears_the_stack_down_when_its_window_closes(monkeypatch, tmp_path):
    """Closing the window skips `finally`, so the handler has to do the work."""
    _preflight_ok(monkeypatch, tmp_path)
    monkeypatch.setattr(voice_stack.process_guard, "instance_is_running", lambda: False)
    monkeypatch.setattr(voice_stack, "select_stack_ports", lambda: (1, 2))
    monkeypatch.setattr(voice_stack, "select_audio_devices", lambda _home: (None, None))
    monkeypatch.setattr(voice_stack, "child_env", lambda **_kw: {"TEMP": str(tmp_path)})

    handlers: list = []
    monkeypatch.setattr(
        voice_stack.process_guard, "install_close_handler", lambda cb: handlers.append(cb)
    )
    shutdowns: list[int] = []
    monkeypatch.setattr(voice_stack, "_shutdown", lambda started: shutdowns.append(len(started)))
    # One stage that reports itself as never becoming ready, so run_stack
    # returns promptly instead of supervising forever.
    stage = voice_stack.Stage(name="client", args=["x"], cwd=tmp_path)
    monkeypatch.setattr(voice_stack, "build_stages", lambda *a, **k: [stage])
    monkeypatch.setattr(voice_stack, "_spawn", lambda *a, **k: _FakeProcess())
    monkeypatch.setattr(voice_stack, "_await_ready", lambda *a, **k: False)

    voice_stack.run_stack()

    assert handlers, "the launcher must register a close handler"
    # The finally already ran once; the handler firing afterwards must not
    # start a second teardown of the same stages.
    handlers[0]()
    assert shutdowns == [1], f"expected exactly one teardown, got {shutdowns}"


def test_rap_owns_the_voice_turn_vad_thresholds(monkeypatch, tmp_path):
    """RAP overrides the frontend's VAD defaults for responsive voice turns.

    Its launcher keeps the last duplicate, so RAP must forward every setting
    that protects brief post-wake commands and pauses inside longer requests.
    """
    monkeypatch.setattr(cfg, "S2S_VAD_MIN_SPEECH_MS", 384)
    monkeypatch.setattr(cfg, "S2S_VAD_MIN_SPEECH_CONTINUATION_MS", 192)
    monkeypatch.setattr(cfg, "S2S_VAD_MIN_SILENCE_MS", 1234)
    monkeypatch.setattr(cfg, "S2S_VAD_SPECULATIVE_REOPEN_MS", 999)
    monkeypatch.setattr(cfg, "S2S_VAD_UNANSWERED_REOPEN_MS", 4321)
    monkeypatch.setattr(cfg, "S2S_VAD_MAX_SPEECH_MS", 55555)

    stages = voice_stack.build_stages(
        tmp_path,
        bridge_port=1,
        ws_port=2,
        bridge_api_key="k",
        input_device=None,
        output_device=None,
    )
    args = next(s for s in stages if "server" in s.name).args
    for flag, expected in (
        ("--min_speech_ms", "384"),
        ("--min_speech_continuation_ms", "192"),
        ("--min_silence_ms", "1234"),
        ("--speculative_reopen_ms", "999"),
        ("--unanswered_reopen_ms", "4321"),
        ("--max_speech_ms", "55555"),
    ):
        assert flag in args, f"{flag} is not forwarded, so the launcher's own value wins"
        assert args[args.index(flag) + 1] == expected


def test_a_long_spoken_request_is_not_discarded():
    """The launcher's 12 s cap threw away whole 13-16 s instructions on 2026-12-03."""
    assert cfg.S2S_VAD_MAX_SPEECH_MS >= 45000


def test_reopen_windows_are_not_shorter_than_the_end_of_turn_wait():
    """A tail that arrives after the turn closed has to be able to rejoin it."""
    assert cfg.S2S_VAD_SPECULATIVE_REOPEN_MS >= cfg.S2S_VAD_MIN_SILENCE_MS * 0.5
    assert cfg.S2S_VAD_UNANSWERED_REOPEN_MS >= cfg.S2S_VAD_SPECULATIVE_REOPEN_MS


def test_a_cloud_only_brain_neither_needs_nor_starts_ollama(monkeypatch):
    started = []
    monkeypatch.setattr(voice_stack.llm_endpoint, "cloud_only_enabled", lambda *_a: True)
    monkeypatch.setattr(voice_stack, "ollama_tags", lambda *_args: None)
    monkeypatch.setattr(voice_stack, "start_ollama", lambda address: started.append(address))

    assert voice_stack.ensure_llm_backend() is None
    assert started == []
