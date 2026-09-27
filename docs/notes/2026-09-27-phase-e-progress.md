# Phase E (learned preference and bounded auto-failover): progress log

**Date:** 2026-09-27 · **Branch:** `feat/e-agent-failover`, from `main` @ `207d94e58`
**Roadmap:** `docs/notes/RAP_GROK_BOT_ORCHESTRATION_ROADMAP.md`
**Spec / plan:** `docs/superpowers/specs/2026-09-27-agent-failover-design.md`,
`docs/superpowers/plans/2026-09-27-agent-failover.md`

## Roadmap state

| Phase | State |
|---|---|
| A. Workers that work | Done in code. Exit still needs credentials and quota (see `2026-09-25-harness-audit.md`) |
| B. Transcript/dispatch fixes | Done |
| C. Tool-calling Butler | Done. `BUTLER_TOOLS_ENABLED` still defaults off until the live replay eval passes (C5) |
| D. Many tasks, one room | Done |
| E. Preference and auto-failover | **Done on this branch** |
| F. Team tasks | Not started. Needs decisions, see below |

## What phase E does

- **Auto-failover.** When a Butler task's current attempt fails without the agent getting to
  work (quota, rate limit, capacity, sign-in, unknown model, or no process started), RAP
  starts the same task on the next suitable agent. The announcement of the failure says
  where the task went. Moves are capped at `BUTLER_MAX_AUTO_FAILOVERS` (default 2) since
  the user last chose an agent, and an agent that couldn't even start doesn't count
  toward the cap. Work that needs confirmation never moves. A task never moves from a
  non-elevated agent (Hermes, Code Puppy) to an elevated one (OpenClaw, Codex, Claude
  Code). If the failed agent reported progress, the next one gets RAP's note on it, and
  an elevated agent gets only the step number.
- **Track record.** Each agent's decayed success record comes from the job history file,
  so it survives restarts. It appears in the Butler's notes and `list_agents`, and it
  breaks ties between failover candidates.
- **Deviation from the 2026-09-20 design:** the record is kept per agent, not per
  (agent, capability). Butler tasks carry no capability taxonomy, so the model matches
  work to agents from the record and its own skills (`pick-agent`).

## Bugs found on the way (all with regression tests)

- **Recycled job ids after a restart.** Bridge job ids start over with each run, while
  the Butler ledger persists. An old task's attempt `job-1` matched the new run's
  unrelated `job-1`: `task_status` reported it, and `cancel_task`/`redirect_task` could
  stop it. Attempts now carry their run id.
- **`start_task` said "started" for a job that never launched.** It now says
  `failed_to_start`, with the reason.
- **The hub's recovery line put a false claim in history.** It said "so I'm moving it to
  codex" when nothing moved. For Butler-owned attempts, that line stays out.
- **The suite read the developer's `.env`.** Five tests failed on this machine because of
  local overrides (wake-word window, a localhost model gateway). `RAP_ENV_FILE` is now
  empty under pytest.
- **A roll-call test race.** The fake probe and the ingested event shared one Windows
  clock tick, so the probe replaced the newer evidence. Three tests failed whenever the
  file ran alone.
- **A stale assertion.** A test still looked for the Hermes pronoun note's old wording.

## Tests

- Every app-layer test file (87 files; the vendored Pipecat suite is excluded) was run
  twice. Before the fixes above: 1826 passed, 6 failed. After: 1834 passed, 0 failed
  (12 min).
- Scripted Butler replay eval: 100% (17/17 counted, 2 known gaps, unchanged).
- `ruff check remote_agent_protocol tests` is clean.

## What Ant must do

1. Phase A exit: fix credentials and quota per the harness audit, then try "check all the
   agents".
2. C5 gate: run `python -m voice_probe butler --mode live` three times (it uses your
   Butler model, so it costs tokens). If it scores at least 90% with no failures on #1,
   #3, #5, #8, or #13, turn on `BUTLER_TOOLS_ENABLED`.
3. Try it live: give a task to an agent that is out of quota. You should hear where it
   moved.
4. Merge `feat/e-agent-failover`.

## Phase F: decisions needed before building

The roadmap's working agreement says to stop before changes that touch elevated-backend
rules or consult limits, and team tasks are built on both:

1. **Timing.** The roadmap says "only after single-agent work is solid", and the Phase A
   exit and the C5 gate are both still open. Build F now, or after those?
2. **Results into an elevated lead.** Another agent's text is never pasted into an
   elevated backend's prompt. Should an elevated lead read its children's results from the
   commons files, or should team leads be non-elevated only?
3. **Limits.** Maximum children per team task (proposed: 3). Should a child on an
   elevated agent need confirmation when the user named only a non-elevated lead?
