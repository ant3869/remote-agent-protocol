# Agent room: handoff after Slice 2 step 1 (2026-12-02)

**For:** the next agent picking up the agent-room work. **Read first:** the spec
`docs/superpowers/specs/2026-12-01-room-mcp-server-design.md` (design, harness table, build
order), then `docs/notes/2026-11-30-agent-room-audit.md` §8–§10 and `AGENTS.md`. The previous
handoff (`2026-12-01-agent-room-handoff.md`) still holds for Slice 1 and the general gotchas.

## Where things stand

- **Branch:** `feat/room-mcp-spec`, released as **1.18.0** (pushed; open a PR to `main`).
- **Done (build step 1):** `remote_agent_protocol/room.py` (loopback MCP server, `--serve`
  test instance, `--install`/`--uninstall` per harness), `room_shim.py` (stdio relay),
  `config.RAP_ROOM_PORT` (default 8791), `tests/test_room.py` (25 tests).
- **Not wired into the app yet.** Nothing starts `RoomServer`, the bridge mints no keys, and
  `call_tool` is `None`, so every tool answers "The room is not accepting tool calls yet."

## How identity works (the part that changed during this session)

Each job gets a secret key from `RoomServer.issue(job_id)`; the key alone says who is calling,
and the job (not any argument) supplies identity, depth, budget and chain.

- **Per-job harnesses** (Claude Code, Codex, Code Puppy) start one process and one MCP connection
  per job, so the key goes in the child env as `RAP_ROOM_TOKEN` and is sent as a bearer header. It
  never enters their prompt.
- **Gateway harnesses** (Hermes, OpenClaw) run every job inside a long-lived gateway that owns
  the MCP connection; no job env and no session id reach the MCP server. Their job gets the key
  in its instructions and passes it as the `room_key` argument (every tool has it). The server
  reads `room_key` only when there's no bearer header (a bearer always wins), strips it before
  the tool runs, and redacts every live key to `[room key]` in everything it returns.
- The keyless shim answers `initialize`/`tools/list` itself, so a gateway's connection succeeds
  even when RAP isn't running (otherwise Hermes parks a failed server with up to 10 min backoff).

## Harness status on this machine

| Harness | Room entry | Probed |
|---|---|---|
| Claude Code | per-launch `--mcp-config` (bridge adds it in step 2) | lists all six tools; `${RAP_ROOM_TOKEN}` expands from env |
| Codex | per-launch `-c mcp_servers.rap_room.*` incl. `default_tools_approval_mode="approve"` (without it every call fails under `approval: never`) | lists and calls |
| Code Puppy | installed in `~/.code_puppy/mcp_servers.json`, bound to agent `code-puppy` | auto-starts, calls `room_members` |
| Hermes | installed in the active profile `mera` (`hermes config path`) | gateway connects; a job given its key called `room_members` |
| OpenClaw | installed in `~/.openclaw/openclaw.json` | see "OpenClaw" below |

## Next: build step 2 onward (spec "Build order")

1. **Wire the server and keys into the bridge.** Start `RoomServer(cfg.RAP_ROOM_PORT, call_tool=…)`
   with the brain (add `RAP_ROOM_ENABLED`, default off, when it actually gates this; it was
   removed as unused). In `AgentBridge._launch`: `issue()` per job, revoke on every terminal path
   (the token dict is otherwise an unbounded per-job leak). Per-job harnesses: set
   `RAP_ROOM_TOKEN`/`RAP_ROOM_URL` in the child env and add Claude Code's `--mcp-config` /
   Codex's `-c` flags to the built command. Gateway harnesses: put the key in the instructions
   ("credential, pass only as `room_key`") and **redact it from the job's stdout, summary and
   history** before anything is stored or spoken.
2. `room_read`, `room_send` (`client_id` dedup), `room_reply`, `task_report` over
   `ConversationTurn` with Slice 1's fields.
3. `room_members`, `room_delegate` through `ButlerToolbox.start_task`, chain guardrails
   (`AGENT_DELEGATE_MAX_DEPTH=2`, `AGENT_DELEGATE_BUDGET=3`), elevated-target refusal.
4. Silence rule, history provenance line, then docs (`docs/architecture.md`, README features).
5. Offer room tools only to a backend whose harness has connected once; otherwise keep the
   consult markers. Never offer both in one prompt.

Acceptance 1 (Hermes asks Code Puppy) runs as written now that Hermes has the tools.

## OpenClaw

The `rap_room` entry is installed (only that key was added; checked against the backup) and the
gateway is healthy again after the restart below. **The end-to-end call is not yet probed:**
`openclaw agent --agent jax --message-file …` fails before any tool runs with *Requested agent
harness "codex" does not support openrouter/openai/gpt-6-luna-pro*. That model isn't in
`openclaw.json` (defaults are `9router/ds/deepseek-v4-pro` with fallbacks), so it's likely a
model pinned on jax's session: an Ant-side setting, not RAP's to change. `openclaw mcp probe`
can't run while the gateway owns the state. Once jax runs, probe it the way Hermes was probed:
`python -m remote_agent_protocol.room --serve` (prints `RAP_ROOM_TOKEN`), then ask the agent to
call `room_members` with that value as `room_key`; the expected answer is "The room is not
accepting tool calls yet."

## Gotchas found this session

- **OpenClaw restarts its gateway on any `mcp.servers` change** (SIGUSR2). This session's restart
  hung mid-drain: process alive, nothing listening on 19001, and `openclaw gateway restart`
  refused ("Gateway identity unavailable"). Recovery: wait for the old process to exit, then
  `schtasks /Run /TN "OpenClaw Gateway"`; it listens after ~40 s and takes a while longer to
  answer. Ask Ant before changing OpenClaw's config again.
- **Hermes:** `hermes chat` runs inside the profile's gateway (`platform=local` in
  `~/AppData/Local/hermes/profiles/mera/logs/gateway.log`). `hermes mcp add` connects first and
  then asks "Enable all tools? [Y/n]"; the installer needs stdin `y` (`echo y | … --install
  hermes --yes`). MCP stderr goes to `…/mera/logs/mcp-stderr.log`.
- **Code Puppy 0.0.971:** `--setup mcp add --command` omits `"type"` and the entry then loads as
  SSE; the installer sets `"type": "stdio"` (`room._mark_stdio`).
- **Codebase Memory** indexes this repo as `H-Program-Files-oss-remote-agent-protocol`. Hermes's
  source is indexed as `C-Users-SuperHands-AppData-Local-hermes-hermes-agent`, but the fast index
  skips its `tools/` folder (where the MCP client lives).
- Backups left by the installer: `*.rap-room-<stamp>.bak` next to each harness config, plus three
  stray copies of the unused `~/.hermes/config.yaml` from before the profile-path fix.
