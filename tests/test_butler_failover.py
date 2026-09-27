"""Bounded auto-failover: RAP moves a task when an agent couldn't take it at all."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from remote_agent_protocol import agent_bridge
from remote_agent_protocol.butler import ButlerToolbox, DispatchOutcome, TaskLedger, TrackRecord
from remote_agent_protocol.control_plane import AgentControlPlane
from remote_agent_protocol.control_plane.adapters.fake import FakeAgentAdapter
from remote_agent_protocol.control_plane.models import (
    Activity,
    AgentObservation,
    Evidence,
    Health,
    Presence,
)
from tests.butler_fakes import FakeBridge, FakeDispatcher

INSTRUCTIONS = "Search the user's email for news about Miles' school."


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


async def _plane(up=(), down=()) -> AgentControlPlane:
    """Agents that just finished real work (up) or just failed on quota (down)."""
    names = (*up, *down)
    plane = AgentControlPlane(
        {n: FakeAgentAdapter(n, probe=_observation(n), discover=_observation(n)) for n in names}
    )
    for name in names:
        failed = name in down
        await plane.ingest_bridge_event(
            {
                "type": "agent_job",
                "event": "finished",
                "job_id": f"seed-{name}",
                "agent": name,
                "status": "failed" if failed else "done",
                "failure_kind": "quota" if failed else "",
                "elapsed_secs": 2.0,
            }
        )
    return plane


def _box(
    bridge,
    plane,
    dispatcher,
    *,
    elevated=(),
    moves=2,
    confirm_words=("delete",),
    refuse=None,
    history=(),
    needs=None,
):
    return ButlerToolbox(
        bridge=bridge,
        control_plane=plane,
        ledger=TaskLedger(),
        dispatch=dispatcher,
        admit=refuse or (lambda agent, task: None),
        needs_confirmation=needs
        or (lambda agent, task: any(w in task.lower() for w in confirm_words)),
        hold_confirmation=lambda agent, task: "confirm-1",
        drop_confirmation=lambda token: True,
        aliases={},
        track_record=TrackRecord(lambda: list(history)),
        auto_failovers=moves,
        elevated=frozenset(elevated),
    )


async def _start(box, agent="hermes", instructions=INSTRUCTIONS):
    return await box.call(
        "start_task", {"agent": agent, "instructions": instructions, "subject": "school email"}
    )


def _fail(bridge, job_id, kind="quota", **fields):
    job = bridge.jobs[job_id]
    job.status = agent_bridge.STATUS_FAILED
    job.failure_kind = kind
    job.failure_detail = f"{kind}: provider refused"
    for name, value in fields.items():
        setattr(job, name, value)
    return job


@pytest.mark.asyncio
async def test_a_quota_failure_moves_the_task_to_the_next_agent_that_is_up():
    bridge = FakeBridge(("hermes", "code-puppy", "codex"))
    dispatcher = FakeDispatcher(bridge)
    plane = await _plane(up=("hermes", "code-puppy", "codex"))
    box = _box(bridge, plane, dispatcher, elevated=("codex",))
    await _start(box)

    event = await box.on_job_finished(_fail(bridge, "job-1"))

    assert dispatcher.calls[-1] == ("code-puppy", INSTRUCTIONS)
    assert event["failover"] == {"agent": "code-puppy", "status": "started", "attempt": 2}
    assert event["status"] == "failed" and event["agent"] == "hermes"
    assert "RAP moved 'school email' to code-puppy automatically" in event["summary"]
    task = box.ledger.get("t1")
    assert [(a.agent, a.auto) for a in task.attempts] == [("hermes", False), ("code-puppy", True)]
    status = await box.call("task_status", {})
    assert status["agent"] == "code-puppy" and status["earlier_attempts"] == "hermes"


@pytest.mark.asyncio
async def test_a_non_elevated_agent_never_hands_off_to_an_elevated_one():
    bridge = FakeBridge(("hermes", "codex", "claude-code"))
    dispatcher = FakeDispatcher(bridge)
    plane = await _plane(up=("hermes", "codex", "claude-code"))
    box = _box(bridge, plane, dispatcher, elevated=("codex", "claude-code"))
    await _start(box)

    event = await box.on_job_finished(_fail(bridge, "job-1"))

    assert len(dispatcher.calls) == 1
    assert event["failover"]["status"] == "none"
    assert "claude-code, codex could take it" in event["failover"]["reason"]
    assert "only the user can choose them" in event["summary"]


@pytest.mark.asyncio
async def test_an_elevated_agent_hands_off_by_live_state_then_track_record():
    bridge = FakeBridge(("codex", "claude-code", "hermes"))
    dispatcher = FakeDispatcher(bridge)
    plane = await _plane(up=("codex", "claude-code", "hermes"))
    now = datetime.now(UTC)
    history = [
        {"agent": "hermes", "status": "done", "finished_at": now.isoformat()},
        {"agent": "claude-code", "status": "failed", "finished_at": now.isoformat()},
    ]
    box = _box(bridge, plane, dispatcher, elevated=("codex", "claude-code"), history=history)
    await _start(box, agent="codex")

    await box.on_job_finished(_fail(bridge, "job-1", kind="rate_limit"))

    assert dispatcher.calls[-1][0] == "hermes"


@pytest.mark.asyncio
async def test_down_tried_and_mock_agents_are_skipped_and_unverified_ones_are_last():
    bridge = FakeBridge(("hermes", "code-puppy", "mock", "openclaw", "zeta"))
    dispatcher = FakeDispatcher(bridge)
    # code-puppy failed its last job; openclaw has no evidence; zeta is up.
    plane = await _plane(up=("hermes", "zeta"), down=("code-puppy",))
    box = _box(bridge, plane, dispatcher)
    await _start(box)

    await box.on_job_finished(_fail(bridge, "job-1", kind="auth"))
    await box.on_job_finished(_fail(bridge, "job-2", kind="auth"))

    assert [agent for agent, _ in dispatcher.calls] == ["hermes", "zeta", "openclaw"]


@pytest.mark.asyncio
async def test_a_busy_agent_comes_after_an_idle_one():
    bridge = FakeBridge(("hermes", "alpha", "beta"))
    dispatcher = FakeDispatcher(bridge)
    plane = await _plane(up=("hermes", "alpha", "beta"))
    box = _box(bridge, plane, dispatcher)
    bridge.add_job("job-other", "alpha", "something else")
    await _start(box)

    await box.on_job_finished(_fail(bridge, "job-1"))

    assert dispatcher.calls[-1][0] == "beta"


@pytest.mark.asyncio
async def test_work_that_needs_confirmation_never_moves_on_its_own():
    bridge = FakeBridge(("hermes", "code-puppy"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(bridge, await _plane(up=("hermes", "code-puppy")), dispatcher)
    # Approved earlier, so it ran; a move would skip that approval.
    task = box.ledger.create("cleanup", "Delete old files in Downloads")
    bridge.add_job("job-9", "hermes", task.instructions)
    box.ledger.attach(task.task_id, "job-9", "hermes")

    event = await box.on_job_finished(_fail(bridge, "job-9"))

    assert dispatcher.calls == []
    assert "confirm" in event["failover"]["reason"]


@pytest.mark.asyncio
async def test_moves_stop_at_the_limit_until_the_user_chooses_again():
    bridge = FakeBridge(("hermes", "code-puppy", "openclaw", "zeta"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(
        bridge, await _plane(up=("hermes", "code-puppy", "openclaw", "zeta")), dispatcher, moves=1
    )
    await _start(box)

    await box.on_job_finished(_fail(bridge, "job-1"))
    stopped = await box.on_job_finished(_fail(bridge, "job-2"))
    await box.call("retry_task", {"agent": "hermes"})
    moved_again = await box.on_job_finished(_fail(bridge, "job-3"))

    assert [agent for agent, _ in dispatcher.calls] == [
        "hermes",
        "code-puppy",
        "hermes",
        "openclaw",
    ]
    assert stopped["failover"]["status"] == "none"
    assert "already moved it automatically 1 time" in stopped["failover"]["reason"]
    assert "Ask the user" in stopped["summary"]
    assert moved_again["failover"]["agent"] == "openclaw"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["", "timeout", "interactive_prompt"])
async def test_a_failure_after_real_work_is_reported_not_moved(kind):
    bridge = FakeBridge(("hermes", "code-puppy"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(bridge, await _plane(up=("hermes", "code-puppy")), dispatcher)
    await _start(box)

    event = await box.on_job_finished(_fail(bridge, "job-1", kind=kind))

    assert len(dispatcher.calls) == 1
    assert "failover" not in event


@pytest.mark.asyncio
async def test_nothing_moves_when_failover_is_off_or_the_attempt_was_superseded():
    bridge = FakeBridge(("hermes", "code-puppy", "codex"))
    dispatcher = FakeDispatcher(bridge)
    plane = await _plane(up=("hermes", "code-puppy", "codex"))
    off = _box(bridge, plane, dispatcher, moves=0)
    await _start(off)
    assert "failover" not in await off.on_job_finished(_fail(bridge, "job-1"))

    box = _box(bridge, plane, dispatcher)
    await _start(box)
    await box.call("retry_task", {"agent": "codex"})
    late = await box.on_job_finished(_fail(bridge, "job-2"))

    assert "failover" not in late
    assert [agent for agent, _ in dispatcher.calls] == ["hermes", "hermes", "codex"]


@pytest.mark.asyncio
async def test_an_admission_refusal_skips_to_the_next_candidate():
    bridge = FakeBridge(("hermes", "code-puppy", "openclaw"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(
        bridge,
        await _plane(up=("hermes", "code-puppy", "openclaw")),
        dispatcher,
        refuse=lambda agent, task: "at its cap" if agent == "code-puppy" else None,
    )
    await _start(box)

    await box.on_job_finished(_fail(bridge, "job-1"))

    assert dispatcher.calls[-1][0] == "openclaw"


@pytest.mark.asyncio
async def test_progress_is_carried_forward_but_never_as_text_to_an_elevated_agent():
    bridge = FakeBridge(("codex", "hermes", "claude-code"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(
        bridge,
        await _plane(up=("codex", "hermes", "claude-code")),
        dispatcher,
        elevated=("codex", "claude-code"),
    )
    await _start(box, agent="codex")
    progress = {"last_completed_step": "Read the 40 newest emails", "step": 2, "step_total": 5}

    await box.on_job_finished(_fail(bridge, "job-1", **progress))
    to_elevated = dispatcher.calls[-1]
    await box.on_job_finished(_fail(bridge, "job-2", **progress))
    to_plain = dispatcher.calls[-1]

    assert to_elevated[0] == "claude-code"
    assert "step 2 of 5" in to_elevated[1] and "40 newest" not in to_elevated[1]
    assert to_plain[0] == "hermes"
    assert "Read the 40 newest emails" in to_plain[1]
    assert box.ledger.get("t1").instructions == INSTRUCTIONS


class LaunchFailingDispatcher(FakeDispatcher):
    """Agents in ``broken`` fail inside the dispatch call, as the bridge's fail-fast does."""

    def __init__(self, bridge, broken):
        super().__init__(bridge)
        self.broken = set(broken)
        self.box: ButlerToolbox | None = None
        self.announced: list = []

    async def __call__(self, agent, instructions):
        outcome = await super().__call__(agent, instructions)
        if agent in self.broken:
            job = self.bridge.jobs[outcome.job_id]
            job.status = agent_bridge.STATUS_FAILED
            job.launch_failed = True
            job.summary = f"remote host for '{agent}' is offline"
            if self.box is not None:
                # The bridge announces a fail-fast job before dispatch returns.
                self.announced.append(await self.box.on_job_finished(job))
        return DispatchOutcome(outcome.job_id, agent)


@pytest.mark.asyncio
async def test_a_launch_failure_is_reported_truthfully_and_moved_at_once():
    bridge = FakeBridge(("hermes", "code-puppy", "openclaw"))
    dispatcher = LaunchFailingDispatcher(bridge, broken={"hermes", "code-puppy"})
    plane = await _plane(up=("hermes", "code-puppy", "openclaw"))
    box = _box(bridge, plane, dispatcher)
    dispatcher.box = box

    result = await _start(box)

    assert result["status"] == "started" and result["agent"] == "openclaw"
    assert result["moved_from"] == "hermes"
    assert "hermes couldn't start" in result["summary"]
    assert "code-puppy couldn't start either" in result["summary"]
    assert [agent for agent, _ in dispatcher.calls] == ["hermes", "code-puppy", "openclaw"]
    # The tool result says all of this; no separate announcement repeats it.
    assert dispatcher.announced == [None, None]

    stuck = _box(bridge, plane, LaunchFailingDispatcher(bridge, broken={"hermes"}), moves=0)
    reported = await _start(stuck)
    assert reported["status"] == "failed_to_start"
    assert "is offline" in reported["summary"]


@pytest.mark.asyncio
async def test_list_agents_and_system_notes_carry_the_track_record():
    bridge = FakeBridge(("hermes",))
    now = datetime.now(UTC)
    history = [
        {
            "agent": "hermes",
            "status": "failed",
            "failure_kind": "quota",
            "finished_at": now.isoformat(),
        }
    ]
    box = _box(bridge, await _plane(up=("hermes",)), FakeDispatcher(bridge), history=history)

    listed = await box.call("list_agents", {})

    assert "0 of its last 1 job done; the latest failed just now (quota)" in listed["summary"]
    assert "Recent real work by agent: hermes:" in box.system_notes()


@pytest.mark.asyncio
async def test_an_agent_that_cannot_start_does_not_use_up_a_move():
    bridge = FakeBridge(("hermes", "code-puppy", "openclaw"))
    dispatcher = LaunchFailingDispatcher(bridge, broken={"code-puppy"})
    box = _box(bridge, await _plane(up=("hermes", "code-puppy", "openclaw")), dispatcher, moves=1)
    dispatcher.box = box
    await _start(box)

    event = await box.on_job_finished(_fail(bridge, "job-1"))

    assert [agent for agent, _ in dispatcher.calls] == ["hermes", "code-puppy", "openclaw"]
    assert event["failover"]["agent"] == "openclaw"
    assert "after code-puppy couldn't start" in event["summary"]
    assert box.ledger.get("t1").auto_moves == 1


@pytest.mark.asyncio
async def test_a_candidate_that_would_need_confirmation_is_passed_over():
    bridge = FakeBridge(("codex", "claude-code", "hermes"))
    dispatcher = FakeDispatcher(bridge)
    box = _box(
        bridge,
        await _plane(up=("codex", "claude-code", "hermes")),
        dispatcher,
        elevated=("codex", "claude-code"),
        needs=lambda agent, task: agent == "claude-code",
    )
    await _start(box, agent="codex")

    await box.on_job_finished(_fail(bridge, "job-1"))

    assert dispatcher.calls[-1][0] == "hermes"
