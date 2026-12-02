# Agent room: handoff after Slice 2 step 1 (2026-12-02)

**For:** the next agent picking up the agent-room work. **Read first:** the spec
`docs/superpowers/specs/2026-12-01-room-mcp-server-design.md` (design, harness table, build
order), then `docs/notes/2026-11-30-agent-room-audit.md` §8–§10 and `AGENTS.md`. The previous
handoff (`2026-12-01-agent-room-handoff.md`) still holds for Slice 1 and the general gotchas.

## Where things stand

- **Branch:** `feat/room-mcp-spec`, released as **1.18.0**, session fixes as **1.18.1** (pushed; open a PR to `main`).
- **Done (build step 1):** `remote_agent_protocol/room.py` (loopback MCP server, `--serve`
  test instance, `--install`/`--uninstall` per harness), `room_shim.py` (stdio relay),
  `config.RAP_ROOM_PORT` (default 8791), `tests/test_room.py` (25 tests).
- **Done (build step 2, unreleased):** with `RAP_ROOM_ENABLED=true` the bridge starts
  `RoomServer` on the first local job (`AgentBridge._room_server`), issues a key per launch
  attempt (`_join_room`) and revokes it in `_launch_with_failover`'s `finally`
  (`_leave_room`); `shutdown()` stops the server. Per-job harnesses get
  `RAP_ROOM_TOKEN`/`RAP_ROOM_URL` in the child env plus `room_args` (Claude Code
  `--mcp-config`, Codex `-c mcp_servers.rap_room.*`); Hermes/OpenClaw get the key in the
  prompt. `_consume` redacts the key from every line before anything parses, stores or speaks
  it. Internal jobs (self-checks), mock and remote jobs get no key. Tests: `tests/test_room.py`.
- **Still not live:** `call_tool` is `None`, so every tool answers "The room is not accepting
  tool calls yet." Not yet run against the real harnesses with the flag on.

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

**Superseded:** step 2 is done; continue from `2026-12-02-agent-room-step3-handoff.md`.

1. ~~Wire the server and keys into the bridge.~~ Done (above). Before relying on it, run one
   job per harness with `RAP_ROOM_ENABLED=true` and check its MCP connection in the log
   (`Room MCP: job-N connected`). `--strict-mcp-config` was left off Claude Code's launch so a
   delegated Claude keeps the user's own MCP servers; add it only if they interfere.
   `call_tool` is passed nowhere yet: step 2 adds the handler to `RoomServer(...)` in
   `AgentBridge._room_server`.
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

## Live session review (2026-12-02, 00:41–01:20, brain mode)

A 40-minute spoken session with 20 jobs across five harnesses, no crash. What held up:
cross-agent relay (Codex wrote a spec, Code Puppy and Claude Code drew it), self-repair
(Code Puppy's missing pywinauto was diagnosed and installed by Codex), honest failure
reports (missing dependency, timeout with nothing saved), chat and jokes answered without
delegating, liveness answered locally, async announcements landing between turns.

Fixed after review (see CHANGELOG "Unreleased"):

- **s2s compaction became user turns.** From ~30 turns in, the frontend's compactor
  posted its "Summarize the following conversation" prompt to RAP's
  `/v1/chat/completions`; the transcript's "no" denied the held shutdown task twice
  (t21, t22). `openai_bridge.is_compaction_request` now answers it locally in both
  endpoints. Six such turns were stripped from `data/jess_memory.json` (backup
  `jess_memory.json.pre-compaction-cleanup.bak`); `data/conversations.json` still
  holds four.
- **Codex's echoed prompt** read as a consult to "the agent's name" on jobs 8, 12, 17.
- **Code Puppy's rap_room entry** failed to start on every job (no `RAP_ROOM_URL` until
  step 2), printing a startup error into job-14's result.

Still open from that session:

- **Claude Code `-p` prints nothing until it finishes**, so the 300 s inactivity timer
  is really a total timer: job-19 (detailed art) was killed at 5:00; the retry finished
  in 3:14. Fix by streaming (`--output-format stream-json --verbose` plus parsing the
  result event) rather than raising `AGENT_JOB_TIMEOUT_SECS`.
- **Codex self-check hung 5 min** at startup (job-2, 00:41–00:46).
- **OpenClaw self-check fails**: session `agent:jax:rap-self-check` is archived. Restore
  it on the OpenClaw side.
- **"Yes" approved the wrong held task once**: after "All right, do it" for the Paint
  retry, "Yes" started job-9 as an install check. Check what instructions the Butler
  held for that confirmation before changing `_butler_pregate`.
- **Code Puppy's model is unknown to RAP** ("what model is Code Puppy using?" needed a
  job); the roster lists a model for Codex only.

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
