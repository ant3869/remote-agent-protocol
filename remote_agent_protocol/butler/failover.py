"""Which agent a Butler task moves to when the one it was on couldn't take it.

A move is made only for failures that mean the agent never got to work on the
task, so nothing it did needs undoing. It never widens what the user agreed
to: a task on an agent that can't run tools unattended is never moved to one
that can, because choosing such an agent is the user's call.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from remote_agent_protocol import agent_bridge
from remote_agent_protocol.control_plane.models import (
    AgentSnapshot,
    Health,
    Presence,
    ResponseState,
)

# Provider-side refusals: the model chain has already been tried by now.
MOVABLE_FAILURES = frozenset({"quota", "rate_limit", "capacity", "auth", "model_not_found"})
# Backends RAP never picks on its own.
NEVER_MOVED_TO = frozenset({"mock"})


@dataclass(frozen=True)
class Move:
    """Where a task went, or why it stayed."""

    agent: str = ""
    reason: str = ""
    # Agents tried on the way that couldn't even start.
    unstarted: tuple[str, ...] = ()


def movable(job: agent_bridge.AgentJob) -> bool:
    """Whether ``job`` failed without the agent getting to work on it."""
    return job.status == agent_bridge.STATUS_FAILED and (
        job.failure_kind in MOVABLE_FAILURES or job.launch_failed
    )


def is_elevated(name: str, elevated: Collection[str]) -> bool:
    """Whether ``name`` (or the agent a remote '<host>:<agent>' name offers) is elevated."""
    return name in elevated or name.rsplit(":", 1)[-1] in elevated


def availability(result: object, now: datetime) -> int | None:
    """0 for verified up, 1 for no current evidence, None for known to be down."""
    if not isinstance(result, AgentSnapshot) or result.is_stale(now):
        return 1
    observation = result.observation
    if (
        observation.response_state is ResponseState.FAILED
        or observation.presence in (Presence.UNREACHABLE, Presence.STOPPED)
        or observation.health in (Health.DEGRADED, Health.FAILED)
    ):
        return None
    return 0 if observation.response_state is ResponseState.RESPONDED else 1


def rank_candidates(
    names: Iterable[str],
    *,
    tried: Collection[str],
    failed_agent: str,
    snapshots: Mapping[str, object],
    busy: Collection[str],
    scores: Mapping[str, float],
    elevated: Collection[str],
    now: datetime,
) -> tuple[list[str], list[str]]:
    """Agents to try, best first, and the elevated ones held back for the user.

    Live state leads (verified up, then idle), and the track record breaks ties.
    """
    no_escalation = not is_elevated(failed_agent, elevated)
    ranked: list[tuple[int, bool, float, str]] = []
    withheld: list[str] = []
    for name in names:
        if name in tried or name in NEVER_MOVED_TO:
            continue
        state = availability(snapshots.get(name), now)
        if state is None:
            continue
        if no_escalation and is_elevated(name, elevated):
            withheld.append(name)
            continue
        ranked.append((state, name in busy, -scores.get(name, 0.0), name))
    return [row[-1] for row in sorted(ranked)], sorted(withheld)


def carry_forward(failed: agent_bridge.AgentJob, target: str, elevated: Collection[str]) -> str:
    """RAP's note to the next agent about what the failed attempt reported doing.

    Only what the failed agent itself reported, and to an elevated agent never
    its words (another agent's text is not pasted into their instructions).
    """
    if failed.launch_failed:
        return ""
    done = failed.last_completed_step.strip()
    if not done and not failed.step:
        return ""
    kind = failed.failure_kind or "an error"
    if done and not is_elevated(target, elevated):
        return (
            f"\n\nNote from RAP: an earlier attempt by {failed.agent} stopped ({kind}) after"
            f" reporting it had completed: {done[:200]}. Check whether that is already done"
            " before repeating it."
        )
    where = ""
    if failed.step:
        where = f" (step {failed.step}" + (
            f" of {failed.step_total})" if failed.step_total else ")"
        )
    return (
        f"\n\nNote from RAP: an earlier attempt by {failed.agent} stopped ({kind}) partway"
        f" through{where}. Check what is already done before repeating anything."
    )


def no_move_reason(
    *,
    moves_used: int,
    limit_reached: bool,
    tried: Iterable[str],
    withheld: Collection[str],
    gated: Collection[str],
    refusals: Collection[str],
    unstarted: Collection[str],
) -> str:
    """Why RAP left the task where it was, in one clause."""
    parts = []
    if unstarted:
        parts.append(f"{', '.join(unstarted)} couldn't start either")
    if gated:
        parts.append(f"moving it to {', '.join(gated)} would need the user's confirmation")
    if limit_reached:
        agents = ", ".join(dict.fromkeys(tried))
        plural = "s" if moves_used != 1 else ""
        parts.append(
            f"RAP already moved it automatically {moves_used} time{plural} (tried {agents})"
        )
    if withheld:
        parts.append(
            f"{', '.join(withheld)} could take it, but they run tools unattended, so only"
            " the user can choose them"
        )
    parts.extend(refusals)
    return "; ".join(parts) or "no other agent is up to take it"
