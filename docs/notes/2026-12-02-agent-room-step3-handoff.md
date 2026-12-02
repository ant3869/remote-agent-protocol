# Agent room: handoff before build step 3 (2026-12-02)

**For:** the next agent picking up the agent-room work. **Read first:** the spec
`docs/superpowers/specs/2026-12-01-room-mcp-server-design.md` ("Tools", "Guardrails",
"Silence", "Build order"). The earlier handoff `2026-12-02-agent-room-handoff.md` still holds
for the harness table, the OpenClaw state, the session review and the gotchas; this note
replaces its "Next" section.

## Where things stand

- **Branch:** `feat/room-mcp-spec`. 1.18.0 (room server, shim, installer) and 1.18.1 (fixes
  from the 00:41–01:20 live session) are pushed. No PR to `main` yet.
- **Uncommitted, tests green:** build step 2, the room keys in the bridge, logged under
  CHANGELOG "Unreleased". Commit it before starting step 3 (ask Ant first; he approves every
  commit and push).
- **Off by default.** `RAP_ROOM_ENABLED=false`. With it on, the bridge starts `RoomServer` on
  the first local job, every tool call is authenticated, and every tool answers "The room is
  not accepting tool calls yet." because no handler is passed.

## How step 2 works (`remote_agent_protocol/agent_bridge.py`)

| Piece | What it does |
|---|---|
| `AgentBridge._room_server()` | Starts `RoomServer(cfg.RAP_ROOM_PORT)` once, under a lock. If the port is taken it warns once and jobs run without the room. |
| `_join_room(job, executable)` | Issues a key per launch attempt. Harness is picked by executable name (`_ROOM_ENV_HARNESSES` = claude, codex, code-puppy; `_ROOM_KEY_IN_PROMPT` = hermes, openclaw). Returns the prompt note, extra args and child env. Internal, mock and remote jobs get nothing. |
| `room_args(executable, url)` | Claude Code: `--mcp-config` JSON with `Bearer ${RAP_ROOM_TOKEN}`. Codex: `-c mcp_servers.rap_room.{url, bearer_token_env_var, default_tools_approval_mode="approve"}`. The key is never on the command line. |
| `_leave_room(job)` | Revokes the key. Runs in `_launch_with_failover`'s `finally`, so every attempt and terminal path cleans up. |
| `_consume` | Replaces the job's key with `[room key]` in each line before it is parsed, stored, emitted or spoken. |
| `shutdown()` | Stops the server. |

Tests: `tests/test_room.py` (30), including an end-to-end job that prints its env key and
status, a gateway job reading its prompt file, and the flag-off path.

## Before building on it: verify live (not done yet)

With `RAP_ROOM_ENABLED=true`, run one small job per harness and check
`data/jess_runtime.log` for `Room MCP: job-N connected` and the agent's own tool list:

- Claude Code and Codex: connected per launch through `room_args`.
- Code Puppy: its installed stdio entry expands `${RAP_ROOM_TOKEN}`/`${RAP_ROOM_URL}` from
  the job env.
- Hermes: the key is in the prompt, and a `room_members` call with `room_key` should reach
  the server.
- OpenClaw: still blocked on the jax session (see the earlier handoff).

`--strict-mcp-config` is deliberately not passed to Claude Code, so a delegated Claude keeps
the user's own MCP servers. Add it only if those servers interfere.

## Next: build step 3 (spec "Build order" 3)

**Done later on 2026-12-02** (uncommitted): `room_tools.py`, `tests/test_room_tools.py` (12).
The room is its own `room` channel. Not done yet: auto-posting a finished peer job's result as
the reply when it never called `room_reply`, the prompt offer, and live checks per harness.

Implement `room_read`, `room_send` (with `client_id` dedup), `room_reply` and `task_report`.

1. **Handler plumbing.** `RoomServer(port, call_tool=…)` takes
   `async (job_id, tool, arguments) -> str`. The bridge owns the server, but the turns live in
   the conversation hub (`conversation_hub/service.py`, built by
   `build_app_conversation_hub`, used by `brain.py` and `session.py`). Give `AgentBridge` a
   setter or constructor argument for the handler and pass it into `RoomServer` in
   `_room_server`. Don't import the hub into the bridge.
2. **Turns.** Write `ConversationTurn.new(...)` (`conversation_hub/models.py:204`) with
   Slice 1's `recipients`, `reply_to`, `kind` (`MessageKind`) and `delivery` (`Delivery`).
   Record provenance (job id and agent) from the token's job in `metadata`, never from
   arguments. There is no room channel yet; the hub has one channel per agent
   (`_get_or_create_channel`). Decide whether the room is its own channel id and say why in
   the code.
3. **`task_report`** maps onto the existing `_apply_status` path, so it behaves exactly like a
   `@@JESS_STATUS` line.
4. **`room_send` dedup**: the same job plus the same `client_id` returns the first result and
   dispatches nothing.
5. **Peer text is data.** `room_read` returns quoted text with its sender, capped by count and
   characters.

Then do spec steps 4–6:

- `room_members` and `room_delegate` through `ButlerToolbox.start_task`.
- `AGENT_DELEGATE_MAX_DEPTH=2` and `AGENT_DELEGATE_BUDGET=3`; refuse elevated targets.
- The silence rule and the history-panel provenance line.
- Docs.

Offer the room tools in the prompt only to a backend whose harness has connected once, and
never alongside the consult markers.

## Still open from the live session (unchanged)

- Claude Code `-p` prints nothing until it finishes, so the 300 s inactivity timer acts as a
  total timer. Fix by streaming (`--output-format stream-json --verbose`), not by raising
  `AGENT_JOB_TIMEOUT_SECS`.
- Codex's startup self-check hung for 5 minutes.
- OpenClaw's self-check session `agent:jax:rap-self-check` is archived. That's an OpenClaw-side
  fix; ask Ant before touching OpenClaw's config.
- "Yes" once approved the wrong held task (job-9). Find out which instructions the Butler held
  before changing `_butler_pregate`.
- RAP doesn't know which model Code Puppy runs.
- `data/conversations.json` still holds four compaction prompts. `data/jess_memory.json` was
  cleaned; the backup is `data/jess_memory.json.pre-compaction-cleanup.bak`.

## Working rules here

- Tests: `.venv/Scripts/python -m pytest tests/test_<x>.py`, scoped to the touched files. Never
  run the bare suite: it collects the roughly 4,100 vendored Pipecat tests.
- Run `ruff check` and `ruff format --check` on every touched file.
- The GateGuard hook asks for facts (importers, affected API, data shape, Ant's verbatim
  instruction) before the first Bash command and before the first edit of each file.
