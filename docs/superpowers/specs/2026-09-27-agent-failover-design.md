# Learned preference and bounded auto-failover (roadmap phase E)

**Roadmap:** `docs/notes/RAP_GROK_BOT_ORCHESTRATION_ROADMAP.md`, Phase E
**Carries out:** `2026-09-20-agent-preference-failover-design.md`, with `start_task` as the
dispatch point. That design predates the tool-calling Butler, so this document records how
each of its parts maps onto the Butler. It also records where the mapping differs.

## Outcome

When an agent can't do a Butler task at all (out of quota, rate-limited, over capacity,
signed out, no such model, or it never launched), RAP moves the task to the next suitable
agent on its own. It does this a bounded number of times and records every move. The
announcement of the failed attempt says where the task went, so the user hears one line
per switch ("Hermes is out of quota, so Code Puppy has the email search now"). When RAP
can't move the task safely, the announcement says why, and the Butler asks.

The Butler also sees each agent's recent track record, so it can prefer an agent that has
been completing work when the user doesn't name one.

## Mapping from the 2026-09-20 design

| That design | Here |
|---|---|
| `AgentSelector` ranks by live evidence, then durable history | The Butler model chooses agents for new work, seeing each agent's record in its prompt. RAP ranks failover candidates by live evidence, then load, then that record |
| `capability_outcome` records promoted into hub memory | The job history file (`AGENT_HISTORY_FILE`) already durably records each real job's agent, verdict, failure kind, and finish time. The track record is computed from it, and there is no second store |
| Keyed per (agent, capability) | Keyed per agent. Butler tasks carry no capability taxonomy, and the history's task text is wrapped in delegation context. The model does capability matching from task subjects, which it already sees |
| `TaskRetrySafety` reuses the confirmation gate | Same: a move happens only when the candidate would not need confirmation for these instructions |
| Same `task_id`, new `attempt_id` | Same Butler ledger task (`t3`), new attempt, marked `auto` |
| `BUTLER_INTERVENTION_STARTED` records the move | The hub still records its intervention event. For Butler-owned attempts, its composed line ("so I'm moving it to X") is no longer put in the history, because it named the hub's guess rather than what RAP did. The Butler's own event carries the real move |

## Which failures move

The failure must mean the agent never got to work on the task:

- `quota`, `rate_limit`, `capacity`, `auth`, `model_not_found`: provider-side refusals. The
  bridge's per-harness model chain (`AGENT_MODEL_CHAINS_JSON`) has already been tried by this
  point.
- A launch failure: the bridge could not start the process (unknown backend, remote host
  offline, missing executable). `AgentJob.launch_failed` marks these.

Anything else (the agent tried and failed, timed out, or stopped at a prompt) is reported
and not moved. That work may have done something, and the user decides what happens next.

## Conditions for a move

All of these must hold:

1. Auto-failover is on (`BUTLER_AUTO_FAILOVER`, default on) and the task has moved
   automatically fewer than `BUTLER_MAX_AUTO_FAILOVERS` times (default 2) since the user
   last directed it. A `retry_task` or `redirect_task` resets the count.
2. The failed job is the task's latest attempt. A superseded attempt that fails late moves
   nothing.
3. A candidate exists:
   - it is not already tried for this task, and it is not the `mock` backend
   - it is not known to be down: no current failed response, no unreachable or stopped
     presence, and no degraded or failed health
   - **no escalation**: if the failed agent is not an elevated backend
     (`AGENT_ELEVATED_BACKENDS`, which run tools unattended), the candidate isn't one either.
     Picking an elevated backend is the user's risk acknowledgment
     (`voice_commands.requires_confirmation`), so RAP never makes that choice for them.
   - the candidate would not need confirmation for these instructions
   - admission (caps, duplicates) accepts it

Candidates are ranked by verified-up first, then idle before busy, then track-record
score, then name.

## Carrying forward what the failed attempt reported

When the failed attempt reported progress, the next attempt's instructions get a note from
RAP. The ledger's instructions stay unchanged. For a non-elevated target, the note quotes
the last step the attempt reported completing. An elevated target is never sent another
agent's text (the commons rule), so its note gives only the step count.

## Track record

The track record is computed from the job-history rows, with cancelled and internal jobs
excluded. Each outcome is weighted by `0.5 ** (age_days / AGENT_TRACK_RECORD_HALF_LIFE_DAYS)`
(default 14). A success counts +weight and a failure -weight. A done job's verdict stands
even when it printed a provider error along the way. The file is re-read only when it
changes.

The Butler's system notes carry one line per agent with history, for example:
`hermes: 3 of its last 5 jobs done; the latest failed 20 min ago (quota)`.
`list_agents` rows carry the same line.

## Launch failures reported truthfully

A job that fails to launch fails inside the dispatch call. `start_task` used to report it as
`started ... No result yet`. It now reports `failed_to_start` with the reason, and it applies
the same move rules immediately.

## Announcement shape

The failed attempt's event is `task_status`-shaped, as in phase C3, plus:

- `failover: {agent, status: "started", attempt}`, with a summary ending "RAP moved '<subject>'
  to <agent> automatically; no result yet."
- or `failover: {status: "none", reason}`, with a summary saying why RAP didn't move it and
  that the user decides.

## Acceptance

1. A retry-safe task that fails on quota moves to the next up, non-elevated agent under the
   same Butler task. The announcement names the new agent.
2. A task whose instructions need confirmation never moves automatically.
3. Moves stop after `BUTLER_MAX_AUTO_FAILOVERS` and the announcement asks.
4. A task on a non-elevated agent never moves to an elevated one automatically.
5. An agent's failures and successes survive a restart (history file) and change which
   candidate is picked.
6. A launch failure is reported as `failed_to_start`, not `started`.
7. For Butler-owned attempts, the hub's guessed "moving it to X" line stays out of history.
