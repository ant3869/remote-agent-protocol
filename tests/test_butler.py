"""Tool-calling Butler: tools enforce the rules, the loop speaks from tool results."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import aiohttp
import pytest

from remote_agent_protocol import agent_bridge, brain, llm_endpoint, personas
from remote_agent_protocol import config as cfg
from remote_agent_protocol.butler import (
    ButlerLoop,
    ButlerToolbox,
    ButlerUnavailable,
    DispatchOutcome,
    TaskLedger,
)
from remote_agent_protocol.control_plane import AgentControlPlane
from remote_agent_protocol.control_plane.adapters.fake import FakeAgentAdapter
from remote_agent_protocol.control_plane.models import (
    Activity,
    AgentObservation,
    Evidence,
    Health,
    Presence,
)
from tests.butler_fakes import (
    Call,
    Fail,
    FakeBridge,
    FakeDispatcher,
    FakeModel,
    Say,
    ServedModel,
    last_user,
    tool_results,
)


def _observation(agent_id: str) -> AgentObservation:
    now = datetime.now(UTC)
    return AgentObservation(
        agent_id=agent_id,
        display_name=agent_id,
        harness=agent_id,
        machine="Main PC",
        presence=Presence.REACHABLE,
        activity=Activity.IDLE,
        health=Health.HEALTHY,
        capabilities=frozenset(),
        evidence=(Evidence("fake", now, "Responded."),),
        observed_at=now,
        expires_at=now + timedelta(seconds=60),
    )


async def _plane_with_recent_answers(*names: str) -> AgentControlPlane:
    """A control plane whose agents all finished real work moments ago."""
    plane = AgentControlPlane(
        {n: FakeAgentAdapter(n, probe=_observation(n), discover=_observation(n)) for n in names}
    )
    for name in names:
        await plane.ingest_bridge_event(
            {
                "type": "agent_job",
                "event": "finished",
                "job_id": f"seed-{name}",
                "agent": name,
                "status": "done",
                "elapsed_secs": 2.0,
            }
        )
    return plane


def _toolbox(
    bridge, plane, dispatcher, *, confirm_words=("delete",), refuse=None, ledger=None, moves=0
):
    held: dict[str, tuple[str, str]] = {}

    def hold(agent, task):
        token = f"confirm-{len(held) + 1}"
        held[token] = (agent, task)
        return token

    box = ButlerToolbox(
        bridge=bridge,
        control_plane=plane,
        ledger=ledger if ledger is not None else TaskLedger(),
        dispatch=dispatcher,
        admit=lambda agent, task: refuse,
        needs_confirmation=lambda agent, task: any(w in task.lower() for w in confirm_words),
        hold_confirmation=hold,
        drop_confirmation=lambda token: held.pop(token, None) is not None,
        aliases={"code puppy": "code-puppy", "claude": "claude-code"},
        fresh_for_secs=120,
        auto_failovers=moves,
    )
    return box, held


# -- toolbox -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_check_agents_reports_evidence_and_starts_nothing():
    bridge = FakeBridge(("hermes", "codex"))
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers("hermes", "codex"), dispatcher)

    result = await box.call("check_agents", "{}")

    assert dispatcher.calls == []
    assert "hermes: Up (responded in 2s" in result["summary"]
    assert "codex: Up" in result["summary"]


@pytest.mark.asyncio
async def test_start_then_retry_keeps_one_task_across_agents():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers("hermes"), dispatcher)

    started = await box.call(
        "start_task",
        {
            "agent": "Hermes",
            "instructions": "Search email for school news",
            "subject": "school email",
        },
    )
    bridge.jobs["job-1"].status = agent_bridge.STATUS_FAILED
    bridge.jobs["job-1"].failure_detail = "quota exhausted"
    retried = await box.call("retry_task", {"agent": "codex"})

    assert started["status"] == "started" and started["task"] == "t1"
    assert retried["status"] == "started" and retried["task"] == "t1"
    assert dispatcher.calls == [
        ("hermes", "Search email for school news"),
        ("codex", "Search email for school news"),
    ]
    status = await box.call("task_status", {"task": "school"})
    assert status["agent"] == "codex"
    assert status["earlier_attempts"] == "hermes"


@pytest.mark.asyncio
async def test_a_destructive_task_is_held_not_started():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, held = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)

    result = await box.call(
        "start_task",
        {"agent": "codex", "instructions": "Delete old files in Downloads", "subject": "clean up"},
    )

    assert result["status"] == "needs_confirmation"
    assert dispatcher.calls == []
    assert list(held.values()) == [("codex", "Delete old files in Downloads")]
    status = await box.call("task_status", "{}")
    assert status["status"] == "awaiting_confirmation"
    cancelled = await box.call("cancel_task", "{}")
    assert cancelled["status"] == "cancelled" and held == {}


@pytest.mark.asyncio
async def test_admission_refusal_is_reported_and_nothing_is_sent():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(
        bridge, await _plane_with_recent_answers(), dispatcher, refuse="hermes is at its cap"
    )

    result = await box.call(
        "start_task", {"agent": "hermes", "instructions": "x y z", "subject": "x"}
    )

    assert result["status"] == "refused"
    assert "at its cap" in result["summary"]
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_unknown_agents_and_bad_arguments_come_back_as_results():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    unknown = await box.call("start_task", {"agent": "jarvis", "instructions": "a", "subject": "a"})
    bad_json = await box.call("task_status", "{not json")
    no_tool = await box.call("delete_everything", "{}")

    assert "no agent called 'jarvis'" in unknown["error"]
    assert "not valid JSON" in bad_json["error"]
    assert "no tool named" in no_tool["error"]


@pytest.mark.asyncio
async def test_aliases_list_tasks_cancel_and_model_switch():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)
    await box.call(
        "start_task", {"agent": "code puppy", "instructions": "fix tests", "subject": "fix tests"}
    )
    bridge.add_job("job-9", "hermes", "a job started from the GUI")

    active = await box.call("list_tasks", {"scope": "active"})
    cancelled = await box.call("cancel_task", {"task": "fix tests"})
    switched = await box.call("set_agent_model", {"agent": "hermes", "provider": "OpenRouter"})
    unsupported = await box.call("set_agent_model", {"agent": "codex", "provider": "openrouter"})

    assert dispatcher.calls[0][0] == "code-puppy"
    assert {row["task"] for row in active["tasks"]} == {"t1", "job-9"}
    assert cancelled["status"] == "cancelled" and bridge.cancelled == ["job-1"]
    assert switched["summary"] == "hermes will use OpenRouter Flash from its next task."
    assert unsupported["status"] == "unsupported"


@pytest.mark.asyncio
async def test_recent_tasks_roll_up_running_and_recently_finished_work():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    await box.call(
        "start_task", {"agent": "hermes", "instructions": "draft the email", "subject": "email"}
    )
    now = datetime.now().astimezone()
    bridge.add_job(
        "job-old",
        "codex",
        "rename the files",
        status=agent_bridge.STATUS_DONE,
        finished_at=(now - timedelta(hours=5)).isoformat(),
    )
    bridge.add_job(
        "job-new",
        "codex",
        "fix the landing page",
        status=agent_bridge.STATUS_DONE,
        finished_at=(now - timedelta(minutes=12)).isoformat(),
    )
    bridge.add_job(
        "job-bad",
        "code-puppy",
        "update the docs",
        status=agent_bridge.STATUS_FAILED,
        finished_at=(now - timedelta(minutes=3)).isoformat(),
    )

    recent = await box.call("list_tasks", {"scope": "recent"})
    active = await box.call("list_tasks", {"scope": "active"})

    assert {row["task"] for row in recent["tasks"]} == {"t1", "job-new", "job-bad"}
    assert recent["summary"].startswith("1 running, 1 finished, 1 failed in the last 2 hours.")
    assert "(12 min ago)" in recent["summary"]
    assert [row["task"] for row in active["tasks"]] == ["t1"]
    assert active["summary"].startswith("1 running. t1 'email' on hermes: running")


def test_tasks_and_their_subjects_survive_a_restart(tmp_path):
    path = tmp_path / "butler_tasks.json"
    ledger = TaskLedger(path)
    task = ledger.create("email", "draft the email to Sam")
    ledger.attach(task.task_id, "job-1", "hermes")
    ledger.attach(task.task_id, "job-2", "codex")
    held = ledger.create("cleanup", "delete old logs")
    ledger.hold(held.task_id, "confirm-1", "codex")
    ledger.amend(task.task_id, "draft the email to Sam\n\nCorrection from the user: cc Alex")

    restored = TaskLedger(path)

    again = restored.resolve("how is the email thing")
    assert again is not None and again.task_id == "t1"
    assert [(a.job_id, a.agent) for a in again.attempts] == [
        ("job-1", "hermes"),
        ("job-2", "codex"),
    ]
    assert again.instructions.endswith("cc Alex")
    # A confirmation belongs to the session that raised it.
    assert restored.get("t2").held_token is None
    assert restored.create("next", "something else").task_id == "t3"


def test_an_unreadable_ledger_file_starts_empty(tmp_path):
    path = tmp_path / "butler_tasks.json"
    path.write_text("{not json", encoding="utf-8")

    ledger = TaskLedger(path)

    assert ledger.newest_first() == []
    assert ledger.create("x", "y").task_id == "t1"


@pytest.mark.asyncio
async def test_after_a_restart_a_recycled_job_id_is_never_an_old_tasks_attempt(tmp_path):
    """Bridge job ids start over with each process; the ledger outlives it."""
    path = tmp_path / "butler_tasks.json"
    before = TaskLedger(path, run_id="run-a")
    task = before.create("email", "search email for school news")
    before.attach(task.task_id, "job-1", "hermes")
    after = TaskLedger(path, run_id="run-b")
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(
        bridge, await _plane_with_recent_answers("codex"), dispatcher, ledger=after, moves=2
    )
    # This process's own job-1: unrelated work that then hits a quota.
    recycled = bridge.add_job("job-1", "codex", "unrelated new work")

    status = await box.call("task_status", {"task": "email"})
    cancelled = await box.call("cancel_task", {"task": "email"})
    recycled.status = agent_bridge.STATUS_FAILED
    recycled.failure_kind = "quota"
    event = await box.on_job_finished(recycled)

    assert after.by_job("job-1") is None
    assert status["status"] == "unknown" and "before RAP restarted" in status["summary"]
    assert cancelled["status"] == "not_running" and bridge.cancelled == []
    assert dispatcher.calls == [] and "failover" not in event
    assert after.get("t1").attempts[0].agent == "hermes"


def test_automatic_moves_count_only_since_the_user_last_chose_an_agent(tmp_path):
    path = tmp_path / "butler_tasks.json"
    ledger = TaskLedger(path)
    task = ledger.create("email", "search email")
    ledger.attach(task.task_id, "job-1", "hermes")
    ledger.attach(task.task_id, "job-2", "code-puppy", auto=True)
    assert task.auto_moves == 1
    ledger.attach(task.task_id, "job-3", "codex")
    assert task.auto_moves == 0
    ledger.attach(task.task_id, "job-4", "claude-code", auto=True)

    restored = TaskLedger(path).get("t1")

    assert [a.auto for a in restored.attempts] == [False, True, False, True]
    assert restored.auto_moves == 1


def test_a_ledger_saved_before_automatic_moves_still_loads(tmp_path):
    path = tmp_path / "butler_tasks.json"
    row = {
        "task_id": "t1",
        "subject": "s",
        "instructions": "i",
        "created_at": 1.0,
        "attempts": [{"job_id": "job-1", "agent": "hermes"}],
    }
    path.write_text(json.dumps({"version": 1, "counter": 1, "tasks": [row]}), encoding="utf-8")

    task = TaskLedger(path).get("t1")

    assert task is not None and task.attempts[0].auto is False


@pytest.mark.asyncio
async def test_get_result_returns_the_full_result():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)
    await box.call("start_task", {"agent": "hermes", "instructions": "find it", "subject": "find"})
    job = bridge.jobs["job-1"]
    job.status, job.result, job.summary = agent_bridge.STATUS_DONE, "A" * 5000, "found it"

    result = await box.call("get_result", "{}")

    assert len(result["result"]) == 4000
    assert result["summary"].startswith("hermes finished: found it")


# -- loop ----------------------------------------------------------------------------


async def _run_loop(model: FakeModel, box, *, extra_endpoints=(), rounds=5, on_timing=None):
    async with ServedModel(model) as endpoint, aiohttp.ClientSession() as http:
        loop = ButlerLoop(
            toolbox=box,
            endpoints=lambda: (*extra_endpoints, endpoint),
            http=lambda: http,
            max_rounds=rounds,
            on_timing=on_timing,
        )
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}]
        return "".join([piece async for piece in loop.run(messages)])


@pytest.mark.asyncio
async def test_the_loop_runs_tools_and_speaks_from_their_results():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers("hermes"), FakeDispatcher(bridge))

    def model_brain(messages, tools_offered):
        results = tool_results(messages)
        if not results:
            return Call(("check_agents", {}))
        return Say(f"Here you go: {results[-1]['summary']}")

    model = FakeModel(model_brain)
    reply = await _run_loop(model, box)

    assert reply.startswith("Here you go: hermes: Up")
    assert model.requests[0]["tools"], "tools must be offered"
    assistant_call = model.requests[1]["messages"][-2]
    assert assistant_call["tool_calls"][0]["function"]["name"] == "check_agents"


@pytest.mark.asyncio
async def test_the_turn_timeline_names_each_model_call_and_tool_with_its_seconds():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers("hermes"), FakeDispatcher(bridge))

    def model_brain(messages, tools_offered):
        return Say("done") if tool_results(messages) else Call(("check_agents", {}))

    snapshots: list[dict] = []
    await _run_loop(FakeModel(model_brain), box, on_timing=snapshots.append)

    assert [s["active"]["kind"] for s in snapshots if s["active"]] == ["model", "tool", "model"]
    final = snapshots[-1]
    assert final["done"] is True and final["active"] is None
    assert [(step["kind"], step["label"] == "check_agents") for step in final["steps"]] == [
        ("model", False),
        ("tool", True),
        ("model", False),
    ]
    assert all(step["secs"] >= 0 for step in final["steps"])
    assert final["elapsed"] >= sum(step["secs"] for step in final["steps"]) - 0.05


@pytest.mark.asyncio
async def test_a_dead_endpoint_before_any_effect_hands_off_to_the_next():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    dead = llm_endpoint.Endpoint(base_url="http://127.0.0.1:9/v1", model="x", cloud=True)

    reply = await _run_loop(
        FakeModel(lambda m, t: Say("Hello there.")), box, extra_endpoints=(dead,)
    )

    assert reply == "Hello there."


@pytest.mark.asyncio
async def test_every_endpoint_failing_first_raises_unavailable():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    with pytest.raises(ButlerUnavailable):
        await _run_loop(FakeModel(lambda m, t: Fail()), box)


@pytest.mark.asyncio
async def test_a_failure_after_a_tool_ran_ends_with_what_the_tools_said():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)

    def model_brain(messages, tools_offered):
        if not tool_results(messages):
            return Call(("start_task", {"agent": "hermes", "instructions": "do x", "subject": "x"}))
        return Fail()

    reply = await _run_loop(FakeModel(model_brain), box)

    assert len(dispatcher.calls) == 1, "the dispatch must not be repeated elsewhere"
    assert reply == "hermes has started 'x' (task t1). No result yet."


@pytest.mark.asyncio
async def test_an_empty_reply_is_asked_again_with_more_room():
    """jess_runtime.log 2026-09-27 01:30: "Hermes is a girl..." got "Sorry, I lost my
    train of thought." -- a reasoning model can spend its whole token cap thinking and
    stream nothing, which is not an answer worth speaking."""
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    answers = iter([Say(""), Say("Noted, she's Hermes to me.")])
    model = FakeModel(lambda messages, tools_offered: next(answers))

    reply = await _run_loop(model, box)

    assert reply == "Noted, she's Hermes to me."
    assert len(model.requests) == 2
    assert model.requests[1]["max_tokens"] > model.requests[0]["max_tokens"]


@pytest.mark.asyncio
async def test_a_reply_that_stays_empty_still_ends_the_turn_honestly():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    model = FakeModel(lambda messages, tools_offered: Say(""))

    reply = await _run_loop(model, box)

    assert reply == "Sorry, I lost my train of thought."
    assert len(model.requests) == 2, "one retry, not a loop"


@pytest.mark.asyncio
async def test_narration_after_the_first_spoken_line_is_not_spoken_again():
    """jess_memory.json 2026-12-02 19:44: "I'll have Hermes triage your email for you.
    I'll check your agents to arrange that email triage. OpenClaw's down, so I'll have
    Hermes triage it instead. Underway, sir..." -- every tool round's preamble was spoken."""
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    rounds = iter(
        [
            Call(("list_tasks", {}), text="I'll have Hermes do it."),
            Call(("list_tasks", {}), text="I'll check your agents first."),
            Say("Underway, sir."),
        ]
    )

    reply = await _run_loop(FakeModel(lambda m, t: next(rounds)), box)

    assert reply == "I'll have Hermes do it. Underway, sir."


@pytest.mark.asyncio
async def test_the_last_round_offers_no_tools_so_the_model_must_answer():
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    def model_brain(messages, tools_offered):
        return Call(("list_tasks", {})) if tools_offered else Say("Nothing is running.")

    model = FakeModel(model_brain)
    reply = await _run_loop(model, box, rounds=2)

    assert reply == "Nothing is running."
    assert "tools" not in model.requests[-1]


# -- brain integration ---------------------------------------------------------------


@pytest.fixture
def butler_session(monkeypatch):
    monkeypatch.setattr(cfg, "MEMORY_ENABLED", False)
    monkeypatch.setattr(cfg, "BUTLER_TOOLS_ENABLED", True)
    session = brain.BrainSession(personas.PERSONAS[0])
    dispatched: list[tuple[str, str]] = []

    async def fake_dispatch(agent, instructions):
        dispatched.append((agent, instructions))
        job_id = f"job-b{len(dispatched)}"
        session._bridge._jobs[job_id] = agent_bridge.AgentJob(
            job_id=job_id, agent=agent, task=instructions
        )
        return DispatchOutcome(job_id, agent)

    session._butler._toolbox._dispatch = fake_dispatch
    session._butler._toolbox._admit = lambda agent, task: None
    session._narrator.enable(False)
    return session, dispatched


async def _turn(session, model: FakeModel, text: str) -> str:
    async with ServedModel(model) as endpoint, aiohttp.ClientSession() as http:
        session._http = http
        session._butler._endpoints = lambda: (endpoint,)
        pieces = [str(p) async for p in session.complete_stream(text)]
        session._http = None
        return "".join(pieces)


@pytest.mark.asyncio
async def test_the_butler_is_told_how_to_refer_to_hermes(butler_session):
    """2026-09-27 01:29: "Uh Hermes is a girl. Can you refer to her as her?" -- the
    note existed, but only the router path's prompt carried it."""
    session, _ = butler_session
    model = FakeModel(lambda messages, tools_offered: Say("Sure."))

    await _turn(session, model, "hello")

    system = model.requests[0]["messages"][0]["content"]
    assert "hermes" in session._bridge.backend_names()
    assert "she/her" in system


@pytest.mark.asyncio
async def test_brain_status_questions_use_tools_and_never_dispatch(butler_session):
    session, dispatched = butler_session

    def model_brain(messages, tools_offered):
        if not tool_results(messages):
            return Call(("list_tasks", {"scope": "active"}))
        return Say(tool_results(messages)[-1]["summary"])

    reply = await _turn(session, FakeModel(model_brain), "Check for any active agents.")

    assert reply == "Nothing is running."
    assert dispatched == []


@pytest.mark.asyncio
async def test_brain_resolves_have_codex_do_it_to_the_earlier_task(butler_session):
    session, dispatched = butler_session

    def model_brain(messages, tools_offered):
        said = last_user(messages)
        results = tool_results(messages)
        if results:
            return Say(results[-1]["summary"])
        if said.startswith("Search my emails"):
            return Call(
                (
                    "start_task",
                    {
                        "agent": "hermes",
                        "instructions": "Search the user's email for news about Miles' school.",
                        "subject": "school email search",
                    },
                )
            )
        return Call(("retry_task", {"task": "school email", "agent": "codex"}))

    model = FakeModel(model_brain)
    first = await _turn(session, model, "Search my emails for news related to Miles' school.")
    second = await _turn(session, model, "Have Codex do it.")

    assert "hermes has started 'school email search'" in first
    assert "codex has started 'school email search' (task t1)" in second
    assert [agent for agent, _ in dispatched] == ["hermes", "codex"]
    assert dispatched[1][1] == "Search the user's email for news about Miles' school."
    history = [m["content"] for m in session._messages]
    assert history[0] == "Search my emails for news related to Miles' school."
    assert not any("tool" in str(m.get("role")) for m in session._messages)


@pytest.mark.asyncio
async def test_brain_holds_a_destructive_task_and_yes_sends_it(butler_session, monkeypatch):
    session, dispatched = butler_session
    confirmed: list[tuple[str, str]] = []

    async def fake_confirmed(token, agent, task, cwd):
        confirmed.append((agent, task))

    monkeypatch.setattr(session, "_dispatch_confirmed", fake_confirmed)

    def model_brain(messages, tools_offered):
        results = tool_results(messages)
        if results:
            return Say("That changes files, so please confirm first.")
        return Call(
            (
                "start_task",
                {
                    "agent": "codex",
                    "instructions": "Delete everything in Downloads",
                    "subject": "d",
                },
            )
        )

    first = await _turn(session, FakeModel(model_brain), "Clean up downloads.")
    reply = await _turn(session, FakeModel(lambda m, t: Say("unused")), "yes")
    for task in list(session._tasks):
        await task

    assert "confirm" in first
    assert dispatched == []
    assert reply == "Sending it to codex now."
    assert confirmed == [("codex", "Delete everything in Downloads")]


@pytest.mark.asyncio
async def test_brain_falls_back_to_the_router_when_the_model_is_down(butler_session, monkeypatch):
    session, _ = butler_session
    legacy: list[str] = []

    async def legacy_turn(text, llm_content):
        legacy.append(text)
        session._direct_reply = "router path reply"
        return "[control]"

    monkeypatch.setattr(session, "_turn_content", legacy_turn)

    reply = await _turn(session, FakeModel(lambda m, t: Fail()), "what's a good dog name?")

    assert legacy == ["what's a good dog name?"]
    assert reply == "router path reply"


@pytest.mark.asyncio
async def test_brain_answers_plain_chat_without_tools(butler_session):
    session, dispatched = butler_session

    reply = await _turn(
        session,
        FakeModel(lambda m, t: Say("How about Sunny?")),
        "What's a good name for a golden retriever?",
    )

    assert reply == "How about Sunny?"
    assert dispatched == []
    assert json.dumps(session._messages[-1]) == json.dumps(
        {"role": "assistant", "content": "How about Sunny?"}
    )


# -- agent events (C3) ----------------------------------------------------------------


async def _finish_job(session, job_id="job-e1", agent="hermes", status="done", **fields):
    job = agent_bridge.AgentJob(
        job_id=job_id, agent=agent, task="Search email for school news", status=status, **fields
    )
    job._t0 = 0.0
    job.secs = 12.0
    await session._announce_agent_job(job)
    return job


def _no_model(messages, tools_offered):
    raise AssertionError("an addressed, self-contained request must not reach the Butler model")


@pytest.mark.asyncio
async def test_an_addressed_request_goes_straight_to_the_agent_in_ants_words(butler_session):
    session, dispatched = butler_session
    model = FakeModel(_no_model)

    reply = await _turn(session, model, "Codex, check the Login bug in AuthService.")

    assert dispatched == [("codex", "check the Login bug in AuthService")]
    assert model.requests == []
    assert "codex" in reply.lower()
    assert session._messages[-2]["content"] == "Codex, check the Login bug in AuthService."


@pytest.mark.asyncio
async def test_two_addressed_requests_each_reach_their_own_agent(butler_session):
    session, dispatched = butler_session
    model = FakeModel(_no_model)

    await _turn(session, model, "Codex, check the login bug.")
    await _turn(session, model, "ask hermes to summarize my inbox")

    assert dispatched == [("codex", "check the login bug"), ("hermes", "summarize my inbox")]


@pytest.mark.asyncio
async def test_an_addressed_destructive_request_is_held_and_the_butler_says_so(butler_session):
    session, dispatched = butler_session

    def model_brain(messages, tools_offered):
        return Say(tool_results(messages)[-1]["summary"])

    model = FakeModel(model_brain)
    reply = await _turn(session, model, "Codex, clean up downloads.")

    assert dispatched == []
    assert session._pending_confirmations
    assert "confirms" in reply
    assert tool_results(model.requests[0]["messages"])[-1]["status"] == "needs_confirmation"
    assert "start_task" not in json.dumps(model.requests[0].get("tools") or [])


@pytest.mark.asyncio
async def test_a_held_request_is_still_explained_when_the_model_is_down(butler_session):
    session, dispatched = butler_session

    reply = await _turn(session, FakeModel(lambda m, t: Fail()), "Codex, clean up downloads.")

    assert dispatched == []
    assert len(session._pending_confirmations) == 1
    assert "confirms" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Codex, do it.", "Have Codex try that.", "Codex, same thing."])
async def test_an_addressed_request_that_points_back_goes_to_the_butler(butler_session, text):
    session, dispatched = butler_session
    model = FakeModel(lambda m, t: Say("Which task do you mean?"))

    reply = await _turn(session, model, text)

    assert len(model.requests) == 1
    assert dispatched == []
    assert reply == "Which task do you mean?"


@pytest.mark.asyncio
@pytest.mark.parametrize("voices, speaks_as", [({"hermes": "am_liam"}, True), ({}, False)])
async def test_an_agent_with_its_own_voice_reports_in_its_own_words(
    butler_session, monkeypatch, voices, speaks_as
):
    session, _ = butler_session
    monkeypatch.setattr(cfg, "HARNESS_VOICES", voices)
    await _finish_job(session, result="Two events.")
    seen: dict = {}

    def model_brain(messages, tools_offered):
        seen["system"] = messages[0]["content"]
        return Say("Hermes here: two events.")

    await _turn(session, FakeModel(model_brain), "[[announce]] [id=job-e1:done] [Agent job update]")

    assert ('"hermes here"' in seen["system"]) is speaks_as


@pytest.mark.asyncio
async def test_a_finished_job_reaches_the_butler_as_a_tool_result(butler_session):
    session, dispatched = butler_session
    await _finish_job(session, result="Two events: a bake sale Oct 3 and picture day Oct 9.")
    seen: dict = {}

    def model_brain(messages, tools_offered):
        seen["tail"] = messages[-2:]
        seen["roles"] = [m["role"] for m in messages]
        return Say("Hermes found two school events: the bake sale and picture day.")

    model = FakeModel(model_brain)
    reply = await _turn(session, model, "[[announce]] [id=job-e1:done] [Agent job update: ...]")

    assert reply == "Hermes found two school events: the bake sale and picture day."
    call, result = seen["tail"]
    assert (
        call["role"] == "assistant" and call["tool_calls"][0]["function"]["name"] == "task_status"
    )
    event = json.loads(result["content"])
    assert event["event"] == "agent_finished" and "bake sale" in event["result"]
    assert "[[announce]]" not in json.dumps(seen["roles"])
    offered = {tool["function"]["name"] for tool in model.requests[0]["tools"]}
    assert "start_task" not in offered and "task_status" in offered
    assert not any("[[announce]]" in str(m.get("content")) for m in session._messages)
    assert dispatched == []


@pytest.mark.asyncio
async def test_an_event_turn_cannot_start_work(butler_session):
    session, dispatched = butler_session
    await _finish_job(session, job_id="job-e2", status="failed", failure_detail="quota")

    def model_brain(messages, tools_offered):
        results = tool_results(messages)
        if len(results) == 1:
            return Call(("start_task", {"agent": "codex", "instructions": "x", "subject": "x"}))
        return Say(results[-1]["summary"])

    reply = await _turn(session, FakeModel(model_brain), "[[announce]] [id=job-e2:failed] [..]")

    assert dispatched == []
    assert reply == "start_task is not available right now."


@pytest.mark.asyncio
async def test_a_task_that_hit_quota_moves_and_its_announcement_says_where(butler_session):
    session, dispatched = butler_session
    started = await session._butler_toolbox.call(
        "start_task",
        {"agent": "hermes", "instructions": "Search email for school news", "subject": "email"},
    )
    job = session._bridge.get("job-b1")
    job.status = agent_bridge.STATUS_FAILED
    job.failure_kind = "quota"
    job.failure_detail = "Gemini 429: quota exhausted"

    await session._announce_agent_job(job)

    assert started["status"] == "started"
    moved_to = dispatched[-1][0]
    assert len(dispatched) == 2 and moved_to != "hermes"
    assert moved_to not in cfg.AGENT_ELEVATED_BACKENDS
    event = session._agent_events["job-b1:failed"]
    assert event["failover"] == {"agent": moved_to, "status": "started", "attempt": 2}
    assert f"RAP moved 'email' to {moved_to} automatically" in event["summary"]


def test_failover_follows_its_settings(monkeypatch):
    monkeypatch.setattr(cfg, "MEMORY_ENABLED", False)
    monkeypatch.setattr(cfg, "BUTLER_MAX_AUTO_FAILOVERS", 3)
    on = brain.BrainSession(personas.PERSONAS[0])
    monkeypatch.setattr(cfg, "BUTLER_AUTO_FAILOVER", False)
    off = brain.BrainSession(personas.PERSONAS[0])

    assert on._butler_toolbox._auto_failovers == 3
    assert off._butler_toolbox._auto_failovers == 0


@pytest.mark.asyncio
async def test_the_hubs_guessed_reassignment_stays_out_of_history_for_butler_tasks(
    butler_session, monkeypatch
):
    session, _ = butler_session
    await session._butler_toolbox.call(
        "start_task", {"agent": "hermes", "instructions": "Search email", "subject": "email"}
    )
    attempts = {"hub-1": "job-b1", "hub-2": "job-elsewhere"}
    monkeypatch.setattr(
        session._conversation_hub,
        "task",
        lambda task_id: SimpleNamespace(agent_id="hermes", attempt_id=attempts[task_id]),
    )
    guess = {"recovery_kind": "reassign", "candidate_agent_id": "codex"}

    await session._relay_hub_intervention({"task_id": "hub-1", "data": guess, "detail": "quota"})
    butler_owned = [m for m in session._messages if "moving it to codex" in str(m["content"])]
    await session._relay_hub_intervention({"task_id": "hub-2", "data": guess, "detail": "quota"})
    other = [m for m in session._messages if "moving it to codex" in str(m["content"])]

    assert butler_owned == []
    assert len(other) == 1


@pytest.mark.asyncio
async def test_an_unknown_announcement_keeps_the_narration_path(butler_session):
    session, _ = butler_session

    assert session._butler_active("[[announce]] [id=job-404:done] [Agent job update]") is False
    assert session._butler_active("hello") is True


@pytest.mark.asyncio
async def test_redirect_stops_the_attempt_and_relaunches_with_the_correction():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)
    await box.call(
        "start_task",
        {"agent": "hermes", "instructions": "Search email subjects", "subject": "mail"},
    )

    result = await box.call("redirect_task", {"instruction": "Search the body, since August."})

    assert bridge.cancelled == ["job-1"]
    assert result["status"] == "started" and result["task"] == "t1"
    agent, instructions = dispatcher.calls[-1]
    assert agent == "hermes"
    assert instructions.endswith("Correction from the user: Search the body, since August.")


@pytest.mark.asyncio
async def test_the_butler_sends_reasoning_effort_and_retries_without_it_on_a_400(monkeypatch):
    from aiohttp import web

    monkeypatch.setattr(cfg, "CLOUD_LLM_REASONING_EFFORT", "low")
    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    class PickyModel(FakeModel):
        """Rejects reasoning_effort the way some providers do, then answers without it."""

        async def handle(self, request):
            body = await request.json()
            self.requests.append(body)
            if "reasoning_effort" in body:
                return web.Response(status=400, text="unknown field: reasoning_effort")
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            chunk = {"choices": [{"delta": {"content": "Hello."}}]}
            await response.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
            await response.write_eof()
            return response

    model = PickyModel(lambda m, t: Say("unused"))
    reply = await _run_loop(model, box)

    assert reply == "Hello."
    assert model.requests[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in model.requests[1]


@pytest.mark.asyncio
async def test_malformed_tool_arguments_never_reach_the_provider_again():
    """A provider rejects history with non-JSON arguments; the loop must send valid JSON."""
    from aiohttp import web

    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    class StrictModel(FakeModel):
        async def handle(self, request):
            body = await request.json()
            self.requests.append(body)
            for message in body["messages"]:
                for call in message.get("tool_calls") or ():
                    try:
                        json.loads(call["function"]["arguments"])
                    except ValueError:
                        return web.Response(status=400, text="`arguments` must be valid JSON")
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if len(self.requests) == 1:
                call = {
                    "index": 0,
                    "id": "c1",
                    "function": {"name": "list_tasks", "arguments": "{bro"},
                }
                chunks = [{"choices": [{"delta": {"tool_calls": [call]}}]}]
            else:
                result = json.loads(body["messages"][-1]["content"])
                chunks = [{"choices": [{"delta": {"content": result["summary"]}}]}]
            for chunk in chunks:
                await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response

    model = StrictModel(lambda m, t: Say("unused"))
    reply = await _run_loop(model, box)

    assert reply == "The arguments for list_tasks were not valid JSON."
    echoed = model.requests[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"]
    assert echoed == "{}"


def _collect(*deltas):
    from remote_agent_protocol.butler.loop import _Round

    current = _Round()
    for delta in deltas:
        current.add_tool_delta(delta)
    return [(c["name"], c["arguments"]) for c in current.tool_calls.values()]


def _fn_delta(index=None, call_id=None, name=None, arguments=None):
    delta = {"function": {k: v for k, v in (("name", name), ("arguments", arguments)) if v}}
    if index is not None:
        delta["index"] = index
    if call_id:
        delta["id"] = call_id
    return delta


def test_parallel_calls_numbered_by_index_stay_separate():
    assert _collect(
        _fn_delta(0, "a", "check_agents", "{}"),
        _fn_delta(1, "b", "list_tasks", '{"scope"'),
        _fn_delta(1, None, None, ': "active"}'),
    ) == [("check_agents", "{}"), ("list_tasks", '{"scope": "active"}')]


def test_parallel_calls_all_sent_as_index_zero_are_split_by_id():
    assert _collect(
        _fn_delta(0, "a", "check_agents", "{}"),
        _fn_delta(0, "b", "list_tasks", "{}"),
    ) == [("check_agents", "{}"), ("list_tasks", "{}")]


def test_continuations_without_an_index_extend_the_latest_call():
    assert _collect(
        _fn_delta(None, "a", "start_task", '{"agent": '),
        _fn_delta(None, None, None, '"codex"}'),
    ) == [("start_task", '{"agent": "codex"}')]


def test_history_arguments_are_strict_json():
    from remote_agent_protocol.butler.loop import _normalized_arguments

    assert _normalized_arguments('{"a": NaN}') == "{}"
    assert _normalized_arguments(' {"agent" :  "codex"} ') == '{"agent": "codex"}'
    assert _normalized_arguments("[1, 2]") == "{}"
    assert _normalized_arguments("") == "{}"


@pytest.mark.asyncio
async def test_text_before_and_after_a_tool_call_keeps_a_space():
    """'I'll check now, sir.' then the answer must not run together as 'sir.Claude'."""
    from aiohttp import web

    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))

    class Chatty(FakeModel):
        async def handle(self, request):
            body = await request.json()
            self.requests.append(body)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if len(self.requests) == 1:
                call = {
                    "index": 0,
                    "id": "c1",
                    "function": {"name": "list_tasks", "arguments": "{}"},
                }
                chunks = [
                    {"choices": [{"delta": {"content": "I'll check now, sir."}}]},
                    {"choices": [{"delta": {"tool_calls": [call]}}]},
                ]
            else:
                chunks = [{"choices": [{"delta": {"content": "Nothing is running."}}]}]
            for chunk in chunks:
                await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response

    reply = await _run_loop(Chatty(lambda m, t: Say("unused")), box)

    assert reply == "I'll check now, sir. Nothing is running."


@pytest.mark.asyncio
async def test_what_the_model_says_before_its_tools_run_is_released_before_they_run():
    """'I'll check now, sir.' was held until check_agents finished (09-27 00:21, 16 s)."""
    from aiohttp import web

    bridge = FakeBridge()
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), FakeDispatcher(bridge))
    released_before_tool: list[str] = []
    seen: list[str] = []
    original = box.call

    async def watching_call(name, arguments):
        released_before_tool.append("".join(seen))
        return await original(name, arguments)

    box.call = watching_call

    class Chatty(FakeModel):
        async def handle(self, request):
            body = await request.json()
            self.requests.append(body)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if len(self.requests) == 1:
                call = {
                    "index": 0,
                    "id": "c1",
                    "function": {"name": "list_tasks", "arguments": "{}"},
                }
                chunks = [
                    {"choices": [{"delta": {"content": "I'll check now, sir."}}]},
                    {"choices": [{"delta": {"tool_calls": [call]}}]},
                ]
            else:
                chunks = [{"choices": [{"delta": {"content": "Nothing is running."}}]}]
            for chunk in chunks:
                await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response

    async with (
        ServedModel(Chatty(lambda m, t: Say("unused"))) as endpoint,
        aiohttp.ClientSession() as http,
    ):
        loop = ButlerLoop(toolbox=box, endpoints=lambda: (endpoint,), http=lambda: http)
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}]
        async for piece in loop.run(messages):
            seen.append(piece)

    assert released_before_tool == ["I'll check now, sir. "]
    assert "".join(seen) == "I'll check now, sir. Nothing is running."


def test_a_turn_does_not_say_the_same_sentence_twice():
    """09-27 01:03: 'I'll ask Code Puppy what he can do for you' spoken three times."""
    from remote_agent_protocol.brain import _drop_repeats

    said: list[str] = []
    first = _drop_repeats("I'll ask Code Puppy what he can do for you, handsome. ", said)
    second = _drop_repeats(
        "I'll ask Code Puppy what he can do for you. I've got Code Puppy on it. ", said
    )
    third = _drop_repeats("Got it. I'll ask code puppy what he can do for you! ", said)

    assert first == "I'll ask Code Puppy what he can do for you, handsome. "
    assert second == "I've got Code Puppy on it. "
    assert third == "Got it. "


@pytest.mark.asyncio
async def test_starting_the_same_request_again_reports_the_task_already_running():
    bridge = FakeBridge()
    dispatcher = FakeDispatcher(bridge)
    box, _ = _toolbox(bridge, await _plane_with_recent_answers(), dispatcher)
    args = {
        "agent": "code puppy",
        "instructions": "Tell the user what tasks you can complete for them.",
        "subject": "Code Puppy capabilities",
    }

    first = await box.call("start_task", args)
    second = await box.call(
        "start_task", {**args, "instructions": "Tell the user what tasks you can complete."}
    )
    other = await box.call(
        "start_task",
        {"agent": "code puppy", "instructions": "Fix the failing tests", "subject": "tests"},
    )

    assert len(dispatcher.calls) == 2, "the repeat was not dispatched; the new request was"
    assert second["summary"].startswith("Already started:") and second["task"] == first["task"]
    assert other["task"] != first["task"]
