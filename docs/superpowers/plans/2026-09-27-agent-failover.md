# Plan: learned preference and bounded auto-failover (phase E)

**Spec:** `docs/superpowers/specs/2026-09-27-agent-failover-design.md`
**Branch:** `feat/e-agent-failover` · one commit per task · TDD

## Current state (verified 2026-09-27 on `main` @ `207d94e58`)

- `butler/tools.py` `ButlerToolbox._launch` dispatches one agent and attaches the job to a
  `TaskLedger` task. `job_event(job)` builds the `task_status`-shaped event that
  `BrainSession._announce_agent_job` stores for the announcement turn.
- `butler/ledger.py` `Attempt(job_id, agent)` has no notion of who chose the agent.
- `agent_bridge._fail_fast` marks launch failures with no `failure_kind`, so they look like
  any other failure.
- `conversation_hub.service.handle_job_event` classifies failures and emits
  `BUTLER_INTERVENTION_STARTED`. `BrainSession._relay_hub_intervention` appends the composed
  line to history for every failure.
- `job_store` rows (`AGENT_HISTORY_FILE`, bounded by `AGENT_HISTORY_MAX`) hold every
  non-internal finished job with `agent`, `status`, `failure_kind`, and `finished_at`.

## Tasks

1. **Track record.** Add `butler/track_record.py`: `TrackRecord(rows, half_life_days, now)`
   with `records()`/`record(agent)` giving the decayed score, done/failed counts, and the
   latest outcome. Add `AgentRecord.line(now)` and `history_source(path, limit)`, which
   re-reads the file only when it changes.
   Tests: `tests/test_butler_track_record.py`.
2. **Launch failures are marked.** Add `AgentJob.launch_failed`, set by `_fail_fast`.
   Test in `tests/test_agent_bridge.py`.
3. **Ledger attempts remember who chose them.** Add `Attempt.auto`, and
   `TaskLedger.attach(..., auto=)`, persisted and loaded with old files defaulting to False.
   Add `ButlerTask.auto_moves` to count the trailing automatic attempts.
   Tests: `tests/test_butler_ledger.py` (or the existing ledger tests).
4. **Toolbox failover.** Add `on_job_finished(job)`, candidate ranking, the no-escalation
   rule, the confirmation and admission checks, and the carry-forward note. Report
   `failed_to_start` from `_launch` and move from there. Add the track record to
   `list_agents` and `system_notes`.
   Tests: `tests/test_butler_failover.py`.
5. **Brain wiring.** Add config (`BUTLER_AUTO_FAILOVER`, `BUTLER_MAX_AUTO_FAILOVERS`,
   `AGENT_TRACK_RECORD_HALF_LIFE_DAYS`). `_announce_agent_job` awaits `on_job_finished`, and
   `_relay_hub_intervention` skips Butler-owned attempts.
   Tests: `tests/test_butler.py` (brain-level).
6. **Docs.** Update `CHANGELOG.md` `[Unreleased]`, `docs/architecture.md`, and `env.example`.

## Checks

`.venv\Scripts\python -m pytest` on each touched test file, plus `test_butler*.py`,
`test_brain*.py`, `test_agent_bridge.py`, and `test_job_store.py`.
`.venv\Scripts\python -m ruff check remote_agent_protocol tests`.
