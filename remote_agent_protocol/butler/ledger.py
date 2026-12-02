"""What the user asked for, independent of which agent is currently doing it.

A Butler task outlives its attempts: "have Codex try" after Hermes failed is a
second attempt at the same task, so "how's the email thing?" still finds it.
Given a file, the ledger also outlives a restart. Confirmation holds do not:
the confirmation they wait on belongs to the session that raised it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from loguru import logger

_MAX_TASKS = 50
# Bridge job ids start over with each process, so an attempt is only known by
# its job id within the run that started it.
RUN_ID = uuid.uuid4().hex[:12]


@dataclass
class Attempt:
    """One dispatch of a task to one agent."""

    job_id: str
    agent: str
    # RAP moved the task here after the previous agent couldn't take it,
    # rather than the user or the model choosing this agent.
    auto: bool = False
    # The process run that started it ('' when saved before runs were kept).
    run: str = ""
    # False when no process could be started for it: nothing was attempted.
    started: bool = True


@dataclass
class ButlerTask:
    """A user-level request and every attempt made at it."""

    task_id: str
    subject: str
    instructions: str
    created_at: float = field(default_factory=time.time)
    attempts: list[Attempt] = field(default_factory=list)
    # Set while the latest attempt waits on the user's approval.
    held_token: str | None = None
    held_agent: str = ""

    @property
    def latest(self) -> Attempt | None:
        """The most recent attempt, if any was dispatched."""
        return self.attempts[-1] if self.attempts else None

    @property
    def auto_moves(self) -> int:
        """How many times RAP has moved this task since an agent was last chosen for it.

        A move to an agent that couldn't even start doesn't count: no work was
        tried there.
        """
        moves = 0
        for attempt in reversed(self.attempts):
            if not attempt.auto:
                break
            moves += attempt.started
        return moves


class TaskLedger:
    """Butler tasks, newest last, bounded, optionally kept in a JSON file."""

    def __init__(self, path: str | Path | None = None, *, run_id: str = RUN_ID) -> None:
        """Load the tasks saved at ``path``, or start empty.

        Args:
            path: JSON file to keep the ledger in. None keeps it in memory only.
            run_id: This process's run; attempts from other runs are history,
                never matched to a live job.
        """
        self._path = Path(path) if path else None
        self._run_id = run_id
        self._tasks: dict[str, ButlerTask] = {}
        self._counter = 0
        self._load()

    def is_live(self, attempt: Attempt) -> bool:
        """Whether ``attempt`` was started in this run, so its job id means its job."""
        return attempt.run == self._run_id

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            tasks = [_task_from_dict(row) for row in raw.get("tasks", [])]
            counter = int(raw.get("counter", 0))
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            logger.warning(f"Ignoring unreadable Butler task ledger {self._path}: {exc}")
            return
        self._tasks = {task.task_id: task for task in tasks[-_MAX_TASKS:]}
        numbered = [int(t.task_id[1:]) for t in tasks if re.fullmatch(r"t\d+", t.task_id)]
        self._counter = max([counter, *numbered])

    def _save(self) -> None:
        if self._path is None:
            return
        rows = []
        for task in self._tasks.values():
            row = asdict(task)
            row["held_token"], row["held_agent"] = None, ""
            rows.append(row)
        tmp = self._path.with_name(self._path.name + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps({"version": 1, "counter": self._counter, "tasks": rows}, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self._path)
        except OSError as exc:
            # Losing the ledger file costs subject lookups after a restart,
            # never the running session.
            logger.warning(f"Could not save the Butler task ledger: {exc}")
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    def create(self, subject: str, instructions: str) -> ButlerTask:
        """Record a new task and return it."""
        self._counter += 1
        task = ButlerTask(
            task_id=f"t{self._counter}",
            subject=subject.strip() or _subject_from(instructions),
            instructions=instructions.strip(),
        )
        self._tasks[task.task_id] = task
        while len(self._tasks) > _MAX_TASKS:
            self._tasks.pop(next(iter(self._tasks)))
        self._save()
        return task

    def attach(self, task_id: str, job_id: str, agent: str, *, auto: bool = False) -> None:
        """Record that ``job_id`` on ``agent`` is the latest attempt at ``task_id``.

        ``auto`` marks an attempt RAP started on its own after a failure.
        """
        task = self._tasks.get(task_id)
        if task is None:
            return
        task.attempts.append(Attempt(job_id=job_id, agent=agent, auto=auto, run=self._run_id))
        task.held_token = None
        task.held_agent = ""
        self._save()

    def mark_unstarted(self, task_id: str, job_id: str) -> None:
        """Record that ``job_id``'s process never started, so the attempt did nothing."""
        task = self._tasks.get(task_id)
        if task is None:
            return
        for attempt in task.attempts:
            if attempt.job_id == job_id and self.is_live(attempt):
                attempt.started = False
        self._save()

    def amend(self, task_id: str, instructions: str) -> None:
        """Replace ``task_id``'s instructions, e.g. with a user's correction added."""
        task = self._tasks.get(task_id)
        if task is not None:
            task.instructions = instructions
            self._save()

    def hold(self, task_id: str, token: str, agent: str) -> None:
        """Mark ``task_id`` as waiting on confirmation ``token`` for ``agent``."""
        task = self._tasks.get(task_id)
        if task is not None:
            task.held_token = token
            task.held_agent = agent

    def release(self, token: str) -> ButlerTask | None:
        """Clear a confirmation hold; returns the task that held it."""
        for task in self._tasks.values():
            if task.held_token == token:
                task.held_token = None
                task.held_agent = ""
                return task
        return None

    def task_for_token(self, token: str) -> ButlerTask | None:
        """The task waiting on confirmation ``token``."""
        return next((t for t in self._tasks.values() if t.held_token == token), None)

    def get(self, task_id: str) -> ButlerTask | None:
        """A task by id."""
        return self._tasks.get(task_id)

    def by_job(self, job_id: str) -> ButlerTask | None:
        """The task that this run's job ``job_id`` is an attempt of."""
        return next(
            (
                t
                for t in self._tasks.values()
                if any(a.job_id == job_id and self.is_live(a) for a in t.attempts)
            ),
            None,
        )

    def newest_first(self) -> list[ButlerTask]:
        """All tasks, newest first."""
        return list(reversed(self._tasks.values()))

    def resolve(self, reference: str | None) -> ButlerTask | None:
        """Find a task by id, by attempt job id, or by words from its subject.

        No reference means the newest task -- "how's it going?" is about the
        last thing asked for.
        """
        tasks = self.newest_first()
        if not tasks:
            return None
        ref = (reference or "").strip()
        if not ref:
            return tasks[0]
        lowered = ref.lower()
        if lowered in self._tasks:
            return self._tasks[lowered]
        if (by_job := self.by_job(ref)) is not None:
            return by_job
        words = {w for w in re.findall(r"[a-z0-9]+", lowered) if len(w) > 2}
        if not words:
            return None
        best, best_score = None, 0
        for task in tasks:
            haystack = set(re.findall(r"[a-z0-9]+", f"{task.subject} {task.instructions}".lower()))
            score = len(words & haystack)
            if score > best_score:
                best, best_score = task, score
        return best


def _task_from_dict(row: dict) -> ButlerTask:
    attempts = [
        Attempt(
            job_id=str(a["job_id"]),
            agent=str(a["agent"]),
            auto=bool(a.get("auto", False)),
            run=str(a.get("run", "")),
            started=bool(a.get("started", True)),
        )
        for a in row["attempts"]
    ]
    return ButlerTask(
        task_id=str(row["task_id"]),
        subject=str(row["subject"]),
        instructions=str(row["instructions"]),
        created_at=float(row["created_at"]),
        attempts=attempts,
    )


def _subject_from(instructions: str) -> str:
    words = instructions.split()
    return " ".join(words[:8]) + ("..." if len(words) > 8 else "")
