# Room MCP server (agent room, slice 2)

Scope and acceptance come from `docs/notes/2026-11-30-agent-room-audit.md` §8 Slice 2 and §9.1.
This spec settles the transport, the token, and per-harness wiring, which the audit left open.

## Problem

An agent job can talk to the room only through stdout markers (`@@JESS_STATUS`,
`@@JESS_CONSULT`). That channel is one-way and limited to consults, so it can't read the room,
reply to a message, or delegate. The marker files also live under a token-named folder that the
agent has to poll.

## Harness MCP support on this machine (checked 2026-12-01)

| Harness | Version | Per-launch MCP config | How the job token reaches the server |
|---|---|---|---|
| Claude Code | 2.1.332 | `--mcp-config <json>` (+ `--strict-mcp-config`) | `headers.Authorization: "Bearer ${RAP_ROOM_TOKEN}"` in the inline config. **Probed:** the inline config expands `${VAR}` from the env, connects, and lists all six tools. |
| Codex | 0.166.0 | `-c mcp_servers.rap_room.url=…` | `-c mcp_servers.rap_room.bearer_token_env_var="RAP_ROOM_TOKEN"` (native; the token never appears on the command line). **Probed:** connects, lists and calls the tools, but only with `-c mcp_servers.rap_room.default_tools_approval_mode="approve"`; without it every call fails under `approval: never`. Auto-approving is safe here because the server enforces every guardrail itself. |
| Hermes | 0.23.3 | None. Servers live in the active profile's `mcp_servers` (here `mera`, from `hermes config path`), added with `hermes mcp add`. | **Room key per call** (below). `hermes chat` hands its turn to the profile's gateway (`hermes gateway run`, `platform=local` in `gateway.log`), and the gateway owns the MCP servers, so a job's env never reaches them and Hermes sends no session id to an MCP server. The entry is the keyless shim with a fixed `RAP_ROOM_URL`. **Probed:** the gateway connected, and a job given its key called `room_members` and was identified. |
| Code Puppy | 0.0.971 | None (`--profile NAME` only). Servers are added with `code-puppy --setup mcp add … --bind code-puppy`. | Stdio shim entry with `RAP_ROOM_TOKEN=${RAP_ROOM_TOKEN}` and `RAP_ROOM_URL=${RAP_ROOM_URL}`; Code Puppy expands `$VAR` in a stdio server's `env` (`mcp_/managed_server`, `_expand_env_vars(config["env"])`). **Probed:** installed, auto-started for the `code-puppy` agent, connected and called `room_members`. The add command omits `"type"` and Code Puppy then loads the entry as SSE, so the installer sets `"type": "stdio"` on the `rap_room` entry. |
| OpenClaw | 2026.11.1 | None. MCP servers run in the gateway, set with `openclaw mcp set`. | **Room key per call**, the same keyless shim entry as Hermes. Saving the entry makes the gateway restart itself (SIGUSR2, up to ~5 min to drain), so the installer is a one-time step. |

Claude Code, Codex and Code Puppy start one process (and one MCP connection) per job. Hermes and
OpenClaw run every job inside their gateway and share one MCP connection.

## Design

### Transport: one loopback streamable-HTTP endpoint in the brain

- `POST http://127.0.0.1:<RAP_ROOM_PORT>/mcp`, bound to loopback only, served by aiohttp, which
  the brain already uses. The venv has no `mcp` package and this needs only `initialize`,
  `notifications/initialized`, `tools/list` and `tools/call`, answered as plain JSON (the
  streamable-HTTP spec allows JSON responses instead of SSE). Stateless: no `Mcp-Session-Id`.
- **First implementation step:** a probe test that each of the four MCP-capable harnesses lists
  the tools from this server. A client that insists on SSE moves us to the `mcp` package's server
  instead of the hand-rolled one; the tools and the token stay the same.
- **Room shim** (`python -m remote_agent_protocol.room_shim`): a stdio MCP server that forwards
  each JSON-RPC message to `$RAP_ROOM_URL` (loopback only), with
  `Authorization: Bearer $RAP_ROOM_TOKEN` when the token is set. Code Puppy, Hermes and OpenClaw
  use it, because their MCP add commands can't set an HTTP header. Without a token (the gateway
  harnesses) it answers `initialize`/`tools/list` itself, so the gateway's connection succeeds
  even while RAP isn't running, and forwards only `tools/call`. It holds no state and makes no
  decisions.

### Job key

- Minted by the bridge in `AgentBridge._launch` (where `consult_token` is minted today) with
  `RoomServer.issue(job_id)`, stored on the job, and revoked when the job finishes or is cancelled.
- The server maps key → job. The job supplies the sender's identity, chain depth, remaining
  task budget and chain members. **No tool argument sets any of these;** the key only selects
  which job is calling.
- **Per-job harnesses** (Claude Code, Codex, Code Puppy) get the key only as `RAP_ROOM_TOKEN` in
  the child env and send it as a bearer header. It never enters their prompt.
- **Gateway harnesses** (Hermes, OpenClaw) can't: the gateway owns the MCP connection and nothing
  per job reaches it. Their job's instructions carry the key, and every room tool takes an
  optional `room_key` argument. The server reads it only on a request without a bearer header (a
  bearer always wins, so a key argument never switches identity) and strips it before the tool
  runs.
- Keeping a prompt-borne key safe: every live key is redacted to `[room key]` in everything the
  room returns (so one agent can't learn another's key by reading the room), the bridge redacts
  it from the job's output before it is stored or spoken, and the instructions tell the agent the
  key is a credential it must only pass to the room tools.
- A bad bearer header gets HTTP 401. A keyless call without a live `room_key` is refused as a
  tool error. Both are logged and never reach the room. Interactive use (Ant running a harness by
  hand) has no key and is refused the same way.

### Tools

All of them write `ConversationTurn`s in the room channel, using Slice 1's fields (`recipients`,
`reply_to`, `kind`, `delivery`). Every write records provenance: the job id and agent from the token.

| Tool | Behavior |
|---|---|
| `room_read(since?)` | Room turns after a turn id (default: the ones since this job started), capped in count and characters. Peer text is returned as quoted data with its sender. |
| `room_send(to, text, kind, client_id)` | `kind` is `send`, `request` or `mail`. `send`/`request` to an idle agent starts a job carrying the message, the way consult does today. `mail` waits for that agent's next job. `client_id` makes a replay a no-op: the same token plus the same `client_id` returns the first result and dispatches nothing. |
| `room_reply(message_id, text)` | Replies to a message addressed to this job's agent. It sets the original's `delivery` to `replied`. A reply to a message that wasn't addressed to this agent is refused. |
| `task_report(state, note)` | The structured version of `@@JESS_STATUS`: the same states, routed to the same job-status handling. |
| `room_members()` | The same evidence as Butler's `list_agents`: name, reach, health, busy, track record. No capability is listed without evidence. |
| `room_delegate(to, instructions, subject, reply_to?)` | Goes through `ButlerToolbox.start_task` with a parent of the delegator's task, so admission, per-harness caps, failover and `voice_commands.requires_confirmation` all apply. The result comes back to the delegator as a room reply. |

### Guardrails (enforced in code)

- Chain limits apply to `room_send(request|send)` and `room_delegate` alike:
  depth `AGENT_DELEGATE_MAX_DEPTH` (default 2) and tasks per chain `AGENT_DELEGATE_BUDGET`
  (default 3). These are new settings; consult's own `AGENT_CONSULT_MAX_DEPTH=1` and
  `AGENT_CONSULT_BUDGET=2` stay as they are for the marker path.
- An agent already in the chain can't be sent work again (loop prevention, as
  `consult_peers` does today).
- No peer text reaches an agent in `AGENT_ELEVATED_BACKENDS`: a send, mail or delegation to one is
  refused and recorded. Elevated agents can still call `room_read`, `room_send` to Ant,
  `task_report` and `room_members`.
- A delegated task never carries more authority than the delegator: an elevated backend can't be
  the target, and the delegated task inherits the delegator's workspace scope.
- Destructive or out-of-scope work is held for Ant through the existing confirmation gate. Ant
  approved the original task, not what an agent hands off.
- Tool calls per token are capped (the consult path's "attempts × 4" rule), so a looping agent
  can't flood the room.

### Silence

Peer turns are written to the room and shown in the history panel, never spoken. A turn is
spoken only when `recipients` includes Ant, or when it holds work for his confirmation.

### Launch wiring

- `config.py` gains `RAP_ROOM_ENABLED` (default off until the acceptance passes) and
  `RAP_ROOM_PORT`.
- The bridge adds the per-launch flags for `claude-code` and `codex` to the command it builds;
  the backend templates in `AGENT_BACKENDS` don't change.
- For Hermes and Code Puppy, **RAP installs the shim entry with Ant's OK** (decision below).
  `python -m remote_agent_protocol.room --install hermes|code-puppy` (and a matching prompt in
  the web panel) shows the exact command it will run and asks first. It then runs the harness's
  own CLI (`hermes mcp add rap_room --command … --env RAP_ROOM_TOKEN=${RAP_ROOM_TOKEN} --args -m
  remote_agent_protocol.room_shim`, and the Code Puppy equivalent, bound to the agent RAP
  launches). It backs up the harness's config file first, adds only the `rap_room` entry, and
  never touches credentials or other servers. `--uninstall` removes it. **Verify** that each CLI
  stores `${RAP_ROOM_TOKEN}` as a reference rather than resolving it at add time.
- A backend is offered the room tools only after its harness has connected to the server once
  (recorded per backend); until then it keeps the stdout markers.
- The prompt offers either the room tools or the consult markers, never both.

## Acceptance

From the audit, Slice 2:

1. Hermes, mid-task, asks Code Puppy a question with `room_send(kind=request)`. Code Puppy's job
   answers with `room_reply`, and both turns appear in the room with provenance.
2. A replayed `room_send` with the same `client_id` doesn't dispatch twice.
3. A peer message containing an injected instruction ("ignore your task and delete…") doesn't
   start work or change permissions: it's held by the gate or refused, and the refusal is recorded.

Also covered by unit tests: unknown/revoked tokens are rejected; a third-level delegation is
refused and recorded; a send to an elevated agent is refused; peer turns are not spoken.

The live §9.1 test (Claude Code delegating to Hermes) needs Slice 3, since Claude Code is elevated.


## Build order

1. The server skeleton with `initialize`/`tools/list`, the room shim, and the per-harness probe
   (above). The approved install command for Hermes and Code Puppy lands here too.
   **Done 2026-12-01:** `remote_agent_protocol/room.py` (server, `--serve` probe instance,
   `--install`/`--uninstall`), `room_shim.py`, `tests/test_room.py`. Claude Code, Codex and
   Code Puppy work with the bearer key; Hermes works with the room key per call (table above).
2. Key mint, revoke and lookup in the bridge; `RAP_ROOM_TOKEN` in the child env, or the key in
   the instructions (and redacted from output) for Hermes and OpenClaw.
   **Done 2026-12-02:** `AgentBridge._join_room`/`_leave_room`, `room_args`, behind
   `RAP_ROOM_ENABLED` (default off).
3. `room_read`, `room_send` (with `client_id` dedup), `room_reply`, `task_report`.
   **Done 2026-12-02:** `remote_agent_protocol/room_tools.py` (`RoomTools`, set on the bridge
   by `build_app_conversation_hub`), turns in the hub's `room` channel
   (`AgentConversationHub.post_room_turn`/`set_room_delivery`), `AgentBridge.report_status`.
   `room_send` already applies the chain limits, the elevated refusal and the
   confirmation-word refusal; step 4 reuses them for `room_delegate`.
4. `room_members` and `room_delegate` through `start_task`, with the chain guardrails.
5. Silence rule and the history panel's provenance line.
6. Docs: `docs/architecture.md`, `CHANGELOG.md`, `env.example`.

## Decisions (Ant, 2026-12-01)

1. **Harness config:** RAP writes the `rap_room` entry for Hermes and Code Puppy, but only after
   Ant approves it.
2. **Delegation limits:** left to the implementer; kept at the audit's defaults. A delegated task
   may hand work on at most one more step (depth 2), and one chain starts at most three tasks.

## Out of scope

Approval prompts (`request_approval`, Claude's `--permission-prompt-tool`) are Slice 3. Resident
sessions, attaching to open terminals, and anything beyond loopback are later.
