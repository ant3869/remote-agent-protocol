"""Each agent's track record of real work, read from the job history."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from remote_agent_protocol import job_store
from remote_agent_protocol.butler.track_record import TrackRecord, history_source

NOW = datetime(2026, 9, 27, 12, tzinfo=UTC)


def _row(agent: str, status: str, ago: timedelta, failure_kind: str = "") -> dict:
    return {
        "job_id": f"job-{agent}-{ago.total_seconds():.0f}",
        "agent": agent,
        "status": status,
        "failure_kind": failure_kind,
        "finished_at": (NOW - ago).isoformat(),
    }


def _record(rows: list[dict], half_life_days: float = 14.0) -> TrackRecord:
    return TrackRecord(lambda: rows, half_life_days=half_life_days, now=lambda: NOW)


def test_outcomes_decay_with_age():
    record = _record(
        [
            _row("hermes", "done", timedelta(0)),
            _row("hermes", "failed", timedelta(days=14), "quota"),
        ]
    ).record("hermes")

    assert record is not None
    assert record.score == pytest.approx(0.5)
    assert (record.done, record.failed) == (1, 1)


def test_the_verdict_counts_and_cancelled_or_unreadable_rows_do_not():
    rows = [
        # A done job that printed a provider error on the way still succeeded.
        _row("codex", "done", timedelta(hours=1), "model_not_found"),
        _row("codex", "cancelled", timedelta(minutes=30)),
        {"agent": "codex", "status": "failed", "finished_at": "not a time"},
        {"status": "failed", "finished_at": NOW.isoformat()},
    ]

    record = _record(rows).record("codex")

    assert record is not None
    assert (record.done, record.failed) == (1, 0)
    assert record.latest_ok
    assert _record(rows).records().keys() == {"codex"}


def test_the_line_says_how_many_finished_and_how_the_latest_went():
    rows = [
        _row("hermes", "done", timedelta(days=3)),
        _row("hermes", "done", timedelta(days=2)),
        _row("hermes", "done", timedelta(days=1)),
        _row("hermes", "failed", timedelta(hours=5), "auth"),
        _row("hermes", "failed", timedelta(minutes=20), "quota"),
        _row("codex", "done", timedelta(hours=3)),
    ]
    records = _record(rows)

    assert records.record("hermes").line(NOW) == (
        "3 of its last 5 jobs done; the latest failed 20 min ago (quota)"
    )
    assert records.record("codex").line(NOW) == (
        "1 of its last 1 job done; the latest succeeded 3 hours ago"
    )


def test_the_prompt_section_lists_agents_with_history_only():
    records = _record([_row("codex", "done", timedelta(days=1))])

    section = records.prompt_section()

    assert "codex: 1 of its last 1 job done; the latest succeeded 1 day ago" in section
    assert "hermes" not in section
    assert _record([]).prompt_section() == ""


def test_an_unknown_agent_scores_zero():
    records = _record([_row("codex", "failed", timedelta(0), "quota")])

    assert records.record("hermes") is None
    assert records.score("hermes") == 0.0
    assert records.score("codex") == pytest.approx(-1.0)


def test_history_source_rereads_only_when_the_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    path.write_text(json.dumps([_row("codex", "done", timedelta(0))]), encoding="utf-8")
    reads: list[str] = []
    real_load = job_store.load_history

    def counting_load(p, limit=100):
        reads.append(str(p))
        return real_load(p, limit)

    monkeypatch.setattr(job_store, "load_history", counting_load)
    rows = history_source(str(path), 100)

    first = rows()
    again = rows()
    path.write_text(
        json.dumps([_row("codex", "done", timedelta(0)), _row("hermes", "failed", timedelta(0))]),
        encoding="utf-8",
    )
    changed = rows()

    assert len(first) == 1 and again == first
    assert len(changed) == 2
    assert len(reads) == 2


def test_history_source_without_a_file_is_empty(tmp_path):
    assert history_source("", 100)() == []
    assert history_source(str(tmp_path / "missing.json"), 100)() == []
