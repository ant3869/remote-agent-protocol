"""How each agent has done at real work lately, read from the job history.

The history file (``AGENT_HISTORY_FILE``) already keeps every finished,
user-visible job with its verdict and finish time, and it survives restarts,
so the record is computed from it rather than kept anywhere else. Older
outcomes count for less: a quota failure last month says little about today.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from remote_agent_protocol import job_store

Rows = Callable[[], Iterable[Mapping[str, Any]]]


@dataclass(frozen=True)
class AgentRecord:
    """One agent's recent outcomes."""

    agent: str
    score: float  # decayed successes minus decayed failures
    done: int
    failed: int
    latest_ok: bool
    latest_kind: str
    latest_at: datetime

    def line(self, now: datetime) -> str:
        """E.g. '3 of its last 5 jobs done; the latest failed 20 min ago (quota)'."""
        jobs = self.done + self.failed
        head = f"{self.done} of its last {jobs} job{'s' if jobs != 1 else ''} done"
        ago = _ago((now - self.latest_at).total_seconds())
        if self.latest_ok:
            return f"{head}; the latest succeeded {ago}"
        return f"{head}; the latest failed {ago}" + (
            f" ({self.latest_kind})" if self.latest_kind else ""
        )


class TrackRecord:
    """Per-agent records computed from job-history rows."""

    def __init__(
        self,
        rows: Rows,
        *,
        half_life_days: float = 14.0,
        now: Callable[[], datetime] | None = None,
    ):
        """Initialize the record.

        Args:
            rows: Returns the job-history rows (see ``job_store.job_to_row``).
            half_life_days: Age at which an outcome counts half as much.
            now: Clock, for tests.
        """
        self._rows = rows
        self._half_life_secs = max(half_life_days, 0.01) * 86400
        self._now = now or (lambda: datetime.now(UTC))

    def records(self) -> dict[str, AgentRecord]:
        """Every agent with at least one finished job, by name."""
        now = self._now()
        outcomes: dict[str, list[tuple[datetime, bool, str]]] = {}
        for row in self._rows():
            agent = str(row.get("agent") or "")
            status = row.get("status")
            finished = _parse_time(row.get("finished_at"))
            if not agent or status not in ("done", "failed") or finished is None:
                continue
            outcomes.setdefault(agent, []).append(
                (finished, status == "done", str(row.get("failure_kind") or ""))
            )
        records = {}
        for agent, rows in outcomes.items():
            rows.sort(key=lambda outcome: outcome[0])
            score = sum(
                (1.0 if ok else -1.0)
                * 0.5 ** (max(0.0, (now - at).total_seconds()) / self._half_life_secs)
                for at, ok, _kind in rows
            )
            latest_at, latest_ok, latest_kind = rows[-1]
            records[agent] = AgentRecord(
                agent=agent,
                score=score,
                done=sum(ok for _at, ok, _kind in rows),
                failed=sum(not ok for _at, ok, _kind in rows),
                latest_ok=latest_ok,
                latest_kind="" if latest_ok else latest_kind,
                latest_at=latest_at,
            )
        return records

    def record(self, agent: str) -> AgentRecord | None:
        """``agent``'s record, or None when it has no finished jobs."""
        return self.records().get(agent)

    def score(self, agent: str) -> float:
        """``agent``'s decayed score; 0.0 without history."""
        record = self.record(agent)
        return record.score if record is not None else 0.0

    def prompt_section(self) -> str:
        """The Butler's note on who has been getting work done ('' without history)."""
        records = self.records()
        if not records:
            return ""
        now = self._now()
        lines = "; ".join(
            f"{name}: {records[name].line(now)}" for name in sorted(records, key=str.lower)
        )
        return (
            f" Recent real work by agent: {lines}. When the user doesn't name an agent,"
            " prefer one that is up and has been finishing its work."
        )


def history_source(path: str, limit: int) -> Callable[[], list[dict[str, Any]]]:
    """Rows from the job-history file at ``path``, re-read only when it changes."""
    cache: dict[str, Any] = {"key": None, "rows": []}

    def rows() -> list[dict[str, Any]]:
        if not path:
            return []
        try:
            stat = os.stat(path)
        except OSError:
            return []
        key = (stat.st_mtime_ns, stat.st_size)
        if key != cache["key"]:
            cache["key"], cache["rows"] = key, job_store.load_history(path, limit)
        return cache["rows"]

    return rows


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _ago(secs: float) -> str:
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{round(secs / 60)} min ago"
    if secs < 86400:
        hours = round(secs / 3600)
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = round(secs / 86400)
    return f"{days} day{'s' if days != 1 else ''} ago"
