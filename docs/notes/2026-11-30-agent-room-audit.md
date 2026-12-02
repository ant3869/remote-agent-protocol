# Agent Room audit: where RAP stands against the "room of agents" vision

**Date:** 2026-11-30 · **Branch:** `feat/e-agent-failover` @ `fd67f225e` (11 commits ahead of `main`, unmerged)
**Inputs:** `RAP-Claude-Agent-Handoff.md` (external research handoff, treated as opinion), every
roadmap/progress note in `docs/notes/` and spec in `docs/superpowers/specs/`, the app code, the
runtime data in `data/`, and CCCC's README @ v0.4.62.
**Method limits:** the codebase-memory MCP index was unavailable this session (server failed to
connect), so this was done by direct reading. No live voice session, no live agent jobs, no CCCC
install. King's Reach War Room was not inspected.

---

## 1. Verdict

RAP has built most of the *plumbing* a room needs: a health-evidence control plane, five
adapters, per-agent durable channels, a floor manager, a task ledger with failover, async jobs,
per-agent voices, a confirmation gate, and a Butler that speaks only from tool results. That work
is solid and tested.

What it has not built is the *room itself*. Every design so far treats an agent as **a job that
Butler launches**, not as **a member of a conversation**. That one modelling choice explains
nearly every gap between today and the vision:

- Agents can't see each other's work or messages; each gets only its own channel.
- Agents can't message each other, except a one-question "consult" that by design can never
  reach Claude Code, Codex, or OpenClaw.
- In Ant's live configuration (`RAP_MODE=brain`, `BUTLER_TOOLS_ENABLED=true`), every utterance
  goes through Butler's cloud tool loop. Butler is mandatory, not optional.
- Agents have no presence on the stage: the avatar is always the front-of-house persona.

The earlier specs deferred exactly this as "Milestone 3: bounded collaboration rooms"
(`2026-09-17-persistent-agent-conversations-design.md`, Non-goals). Nobody specced Milestone 3.
Roadmap phase F ("team tasks") is the nearest thing, and it's blocked on the same trust question
this audit reaches (§5.3).

**Distance:** roughly 40–50% of the way. The foundation is done. The missing half is the
membership model: addressed messages, an agent-facing room interface, and trust rules that allow
peer messages.

---

## 2. Vision scorecard

| Vision item | Today | Grade |
|---|---|---|
| One place where all five agents are reachable | All five are configured backends with health evidence, a roster, a unified transcript and an Agents view | **Mostly there** |
| Talk to any agent directly, without a middleman | Router path: deterministic ("Hermes, …", `voice_commands.parse_delegation`). Butler path (Ant's live config): every turn is a cloud tool-loop decision; Butler rewrites the request into `start_task` instructions. No `@mention` in the composer | **Gap** |
| Several agents working at once, independently | Global cap 4, per-harness cap 1, ledger, `list_tasks` roll-up, per-task cancel/redirect (phase D) | **There** |
| Agents talk to each other | `@@JESS_CONSULT` over stdout plus file polling (`agent_bridge._handle_consult`): depth 1, budget 2, target never elevated. Only Hermes and Code Puppy can be *asked*. No shared thread; `ContextAssembler` excludes other channels; the `_commons` folder is the only shared surface | **Major gap** |
| An orchestrator, but optional | Butler is all or nothing (an env flag, brain mode only). Team tasks (phase F) not started | **Gap** |
| Butler avatar as the visual centre | Stage layout, frame avatars (Butler, Holo Jess), lip-sync from the playback envelope, turn telemetry | **There** |
| Agents visibly present | Agents have distinct voices (`HARNESS_VOICES`) but no stage presence; the "working now" strip only | **Gap** |
| Feels close to real time | Since 2026-09-27 (n=18, small sample): STT p50 3.1 s; first audio p50 13.0 s, p90 22.2 s. Butler turns (n=18 in the current log): p50 7.9 s, p90 13.2 s, max 20.5 s | **Major gap** |
| Interrupting speech doesn't kill work | Jobs are independent of speech; an interrupted reply is recorded as `interrupted` | **There** |
| Work survives restarts honestly | Ledger, channels and history persist. Jobs die with the brain process (`AgentBridge.shutdown` cancels them); old attempts are reported as "ran before the restart" | **Honest, not durable** |
| Agents dependable | Last snapshot (2026-10-02): 4 of 5 healthy; **Codex failing its self-check** (`unexpected_response` ×10). Phase A's exit and the C5 live gate are still open | **Partial** |
| Safe | Confirmation gate, elevated-backend isolation, consult limits, read-only narrowing after web reads. But the gate is a verb list: "Clean up downloads" and "put my token in a file on the desktop" dispatch without a hold (replay-eval known gaps #12 and #15) | **Partial** |

---

## 3. What exists, by layer

| Layer | Where | Notes |
|---|---|---|
| Voice (brain mode) | External `speech-to-speech` checkout; `voice_stack.py`, `openai_bridge.py`, `brain_adapter.py` | One mic owner, sentence-chunked `rap` deltas, mute/mode handshakes, an announcement queue. Barge-in belongs to the frontend |
| Voice (full mode) | `session.py`, `session_processors.py` | Local Pipecat graph. **No Butler** here; it uses the router |
| Front door | `brain.py` (`_butler_active`, `_butler_pregate`), `butler/loop.py`, `butler/tools.py` | 17 tools, skills, memory, web lookup, timing telemetry |
| Router (fallback) | `intent_router.py`, `voice_commands.py`, `orchestration/` | Explicit / gate / classifier tiers. Used when Butler is off or unavailable |
| Conversation | `conversation_hub/` (channels, turns, floor, sessions, context, results, memory, store) | One channel per agent. Floor and task ownership are separate. JSON store with atomic rewrites |
| Tasks | `butler/ledger.py`, `butler/failover.py`, `butler/track_record.py` | Task → attempts across agents, auto-failover, decayed track record |
| Execution | `agent_bridge.py` (2,540 lines), `control_plane/` | One-shot subprocesses (`claude -p`, `codex exec`, `hermes chat --query-file`, `openclaw agent --message-file`, `code-puppy -p`). Every adapter is `REHYDRATE`; Hermes alone resumes a session id inside the bridge |
| Agent↔agent | `collab.py`, `agent_bridge._handle_consult` | Commons (`findings.jsonl`, `lessons.jsonl`, `notes/`), sanitized and fenced; the consult protocol |
| UI | `web_gui.py`, `web_app/` (`app.js` 2,654 lines, `conversation.js`) | Control (stage + transcript + composer), Agents (operation queue, job detail), Personas, Memory, Status, Settings, Setup |
| Remote | `remote_protocol.py`, `remote_host.py`, `remote_client.py` | Bearer-token agent hosting across machines; one job per connection |

---

## 4. Measured this session

- **Focused tests:** `test_butler`, `test_agent_conversation_hub`, `test_conversation_floor`,
  `test_agent_consult`, `test_butler_failover`, `test_butler_eval`: **133 passed** (20 s).
- **Butler scripted replay eval** (`python -m voice_probe butler`): 100% (17/17 counted), with 2
  known gaps, #12 and #15 (confirmation). The live mode (C5 gate) has not been run.
- **Health snapshot** (`data/agent_registry.json`, 2026-10-02): Claude Code, Code Puppy, Hermes and
  OpenClaw healthy; Codex failed. The last real use was 2026-10-02.
- **Latency:** from `data/s2s_turn_timings.jsonl` and the `Butler turn` lines in
  `data/jess_runtime.log`, as quoted in §2. A Butler turn that calls a tool costs two model
  round trips, and a `check_agents` adds up to 8 s on top.

---

## 5. The structural gaps

### 5.1 Agents are jobs, not members
A one-shot CLI exists only while it has a job. It can't receive a message after launch, can't see
the room, and can't speak unless its job finishes. CCCC solves this the way this audit
recommends: **give agents tools to read and write the room (MCP)**. A one-shot agent then reads
the room when it starts and posts to it while it works, and a resident agent can also receive.
RAP's `@@JESS_STATUS`/`@@JESS_CONSULT` stdout markers are a home-made, one-way version of that
interface.

### 5.2 Butler is a mandatory middleman in the live config
With `BUTLER_TOOLS_ENABLED=true`, only the time query and a yes/no to a held task skip the model.
"Codex, check the login bug" costs a cloud round trip or two (p50 7.9 s). Butler then rewrites it
(`BUTLER_RULES`: "start_task instructions must be complete on their own; the agent sees nothing of
this conversation"). The router already parses direct address deterministically, and
`FloorManager` already has direct-address rules. Butler mode simply never consults them.

### 5.3 The trust rule blocks the agents Ant most wants talking
`AGENT_ELEVATED_BACKENDS` = {OpenClaw, Codex, Claude Code}, because they run with approvals
bypassed (`--dangerously-skip-permissions`, `--sandbox danger-full-access`). The rule "an
elevated agent never receives another agent's text" is correct for that launch mode, and it means
Claude Code and Codex can never review each other. Loosening the rule is the wrong fix. The right
one is to **stop launching them elevated**: run them with real permission policies, and route
their approval requests into the room so Ant answers them by voice or click. Claude Code's
headless `--permission-prompt-tool` can point at an MCP tool, which is the same RAP MCP server
as §5.1 (verify on the installed version). Codex can run `--sandbox workspace-write` inside the
agent workspace. Once an agent is no longer elevated, the existing consult and team-task rules
already allow it to take part. This is also the unanswered question that blocks phase F.

### 5.4 There's no message model, only turns and jobs
The hub stores turns per channel, plus task references. Nothing records *who a message was
addressed to*, *whether it was delivered*, *whether a reply was requested*, or *what it replies
to*. CCCC's split is the useful one: Send (deliver now), Send + Reply (deliver and track a reply),
and Mail (wait in the inbox), with delivered, read and replied recorded as separate facts.

### 5.5 Voice latency is the felt problem
A 13 s median to first audio doesn't feel alive, however good the orchestration is. The biggest
cheap win is structural (§5.2): an addressed turn shouldn't wait on Butler at all. After that, STT
at about 3 s per turn is worth investigating. The 2026-09-27 CPU-torch regression in the S2S venv
is the first thing to rule out; `voice_stack.cpu_only_torch_for_cuda_launcher` warns about it.

### 5.6 Agents are invisible on the stage
The avatar shows the front-of-house persona only. A room needs presence: who's speaking, who's
working, and who's waiting for Ant.

---

## 6. The handoff report: what to keep and what to correct

**Keep:** keep message, delivery, job, attempt, approval and artifact as separate states; never
replay a side effect; route user-addressed messages directly; make the orchestrator optional and
observable; keep speech interruption separate from job cancellation; start with managed sessions
and leave attaching to existing sessions for later; treat peer text as untrusted; use one mic
pipeline; measure before choosing voice components; install nothing on C:.

**Correct or sharpen:**
- "Butler is off by default, so direct routing remains" is true of the code default but false of
  Ant's live setup. Today there is no non-Butler path except turning Butler off entirely.
- Its voice plan (one ASR owner, a floor, barge-in) is largely the existing architecture already.
  The voice work that remains is latency and presence, not a pipeline redesign.
- Of the three protocols it lists, **MCP is the one that solves an observed problem here**: agent
  read/write access to the room, plus approval prompts. ACP and A2A have no current use case. That
  matches the report's own rule: adopt a protocol only for an observed problem.
- It proposes SQLite for the room. Stay on the hub's existing JSON store for the first slice,
  since the volume is small. Move to stdlib `sqlite3` only when the store's whole-file atomic
  rewrite becomes measurably slow; `conversations.json` is 191 KB today.
- It doesn't mention the elevated-backend rule. That rule is the real blocker for agent↔agent
  work (§5.3).
- The Vui install at `C:\Users\SuperHands\vui` breaks the no-C: rule. It's an experiment and not
  needed by this plan.

---

## 7. CCCC: what to take from it

CCCC (Apache-2.0, actively maintained) is a group-chat daemon for coding agents: an append-only
ledger, Send / Send + Reply / Mail delivery, `@foreman`/`@peers`/`@all`, a "Waiting for you" tab,
tracked sends with an owner, outcome and evidence, task IDs in messages, MCP tools for agents, and
managed runtimes (Claude, Codex and Hermes among them; OpenClaw and Code Puppy only as `custom`).

**Borrow the concepts:** the three delivery kinds, with delivered/read/replied as separate facts;
MCP as the agent's interface to the room; optional foreman addressing; the "Waiting for you"
queue; tracked sends (these map onto Butler's ledger tasks); `#task` references in messages.

**Don't borrow:** its bypass-approval launch defaults; Chet's one session across every group
(isolation by prompt only); its attach-to-existing-session path (its own docs call native Windows
unverified).

**Adopt it as RAP's backend?** No, not now. RAP's value is the voice front door, the Butler and
the evidence-backed control plane, all deep and tested. Putting CCCC underneath would mean two
ledgers, two lifecycles and two security models, plus an external daemon on Windows with no
coverage for OpenClaw or Code Puppy. If concept-borrowing stalls, revisit with a timeboxed spike
(install on H:, two managed agents, Windows only).

---

## 8. Plan

Each slice is a vertical piece Ant can use. Sizes are rough working sessions, not promises. Each
slice follows the repo agreement: a spec in `docs/superpowers/specs/`, then a plan, then TDD,
scoped test runs, and updates to `docs/architecture.md` and the `CHANGELOG.md`.

### Step 0: close out what's open (1–2 sessions)
1. Merge `feat/e-agent-failover` (11 commits; 1,834 app tests passed per the phase-E log).
2. Fix the confirmation gate gaps (#12 secret-to-disk, #15 "clean up") *before* adding more dispatch
   paths. Agent-to-agent messaging multiplies the ways work can start.
3. Diagnose Codex's `unexpected_response` self-check failures (a likely harness or account issue;
   follow the harness-audit method).
4. Run the C5 live gate (`python -m voice_probe butler --mode live`, three times).
5. Housekeeping (§10).

**Acceptance:** branch merged; #12 and #15 pass instead of being reported as gaps; all five agents
pass a self-check, or each failure has a named cause that Ant can act on.

### Slice 1: direct address and a message model (2–3 sessions). **Start here.**
- **Deterministic front door in Butler mode.** A turn that names an agent ("Codex, …",
  "@codex …", or an agent chip in the composer) dispatches straight through the hub with
  `explicit_agent_id`, using the same parser the router already uses. Butler handles only
  unaddressed turns and "Butler, …". An addressed turn makes no Butler model call, and its reply
  comes from the agent.
- **Message fields on hub turns:** `recipients`, `reply_to`, `delivery` (`queued` → `delivered` →
  `replied`/`failed`), and a `kind` of send, request or mail, in a schema migration
  (`conversation_hub/migrations.py`). A user message to an agent becomes a turn addressed to it.
  The job's result is its reply.
- **Room view:** a composer with agent chips and `@` completion; the transcript shows
  "You → Codex", "Codex → You", and delivery state.
- **Acceptance:** two addressed requests to two agents, back to back. Each receives only its own,
  with no duplicate dispatch, and both survive a restart. With Butler on, an addressed turn shows
  no Butler round trip in the timing telemetry, and Butler still handles "what's running?".
- **Why first:** it's what the live config lacks most, it is the largest latency win available,
  and the addressing and delivery fields are what Slice 2 needs.

### Slice 2: the RAP room MCP server (3–4 sessions). The core unlock.
- A loopback MCP server with a per-job token minted by the bridge. The token sets the sender's
  identity and carries consult depth, budget and chain, so text can't spoof a sender. Tools:
  `room_read(since)`, `room_send(to, text, kind)`, `room_reply(message_id, text)`,
  `task_report(state, note)`, plus `room_members()` and `room_delegate(...)` (§9.1).
- Configure it in each harness's launch (Claude `--mcp-config`, Codex `-c mcp_servers…`, and
  Hermes, OpenClaw and Code Puppy config). **Verify each harness's MCP support on this machine
  first.** Any harness without it keeps the stdout markers.
- Delivery to a one-shot agent: a `send` or `request` to an idle agent starts a job carrying the
  message, which is what consult does today. `mail` waits for that agent's next job. All the
  existing consult limits apply unchanged.
- Peer messages are silent by default. Only messages addressed to Ant, or that need him, are
  spoken.
- **Acceptance:** Hermes, mid-task, asks Code Puppy a question via `room_send(kind=request)`. Code
  Puppy's job answers via `room_reply`, and both appear in the room with provenance. A replayed
  `room_send` with the same id doesn't dispatch twice. A peer message containing an injected
  instruction doesn't start work or change permissions.

### Slice 3: de-elevate the coding agents (2–3 sessions). Required (decision §9, item 2).
- Launch Claude Code with a permission mode plus `--permission-prompt-tool` pointed at the room
  MCP server's `request_approval`, and Codex with `--sandbox workspace-write` in the agent
  workspace. Approvals appear in the room's "Waiting for you" queue and as one spoken line. Ant
  answers by voice or click.
- Remove de-elevated agents from `AGENT_ELEVATED_BACKENDS`. The consult and team rules then let
  them receive peer messages. Keep `-yolo` variants as explicit, opt-in backends.
- **Acceptance:** "Codex, review what Claude Code just changed." Codex receives Claude's result
  through the room and replies. A denied approval stays denied.

### Slice 4: Butler as an optional coordinator, plus team tasks (3 sessions). Roadmap phase F.
- "Butler, coordinate this" creates a ledger parent task and posts child requests to the room,
  visibly. Children reply in the room, and Butler rolls them up. With no coordinator invoked,
  nothing is coordinated.
- Answer phase F's open decisions with Slice 3's trust model: max 3 children, children on
  still-elevated agents need confirmation, and no peer text reaches an elevated agent.
- **Acceptance:** one objective split across two agents. Status rolls up, and a direct `@agent`
  still works while coordination is active.

### Slice 5: room presence on the stage (2 sessions)
- The roster becomes a strip of room members (idle, working, speaking, waiting for you) under the
  Butler avatar. The speaking member is highlighted while its harness voice plays, and the avatar
  gives a small "glance or handoff" cue when another member takes the floor. No avatar rebuild:
  reuse the existing frame avatar and lip-sync envelope.
- Add a "Waiting for you" tab, and a mute for routine chatter that still keeps the written record.

### Slice 6: latency pass (1–2 sessions, can run alongside the others)
- Baseline per stage from the existing telemetry (`s2s_turn_timings`, `butler_timing`), then:
  confirm the S2S venv is on CUDA torch, check why STT is around 3 s, and trial a faster Butler
  model or `reasoning_effort` against the replay eval. Report p50/p90 with sample sizes.
- **Target, to set with Ant after the baseline:** addressed turns acknowledged in under 2 s,
  Butler turns under 5 s at p50.

### Later, only when needed
- **Jobs that survive a brain restart:** a separate supervisor process, then reattach by job id.
  It's large, and today's honest reporting is acceptable meanwhile.
- **Resident sessions or attaching to existing terminals:** per-harness, Windows-verified only
  (Hermes ACP, Codex app-server, Claude Code). This is CCCC's experimental territory.
- **Remote access, A2A, and any protocol beyond MCP.**
- **Butler in full (local-audio) mode**, if Ant ever leaves brain mode.

---

## 9. Decisions (Ant, 2026-11-30)

1. **What Butler handles:** only turns that name no agent, plus anything said to Butler by name.
   A turn that names an agent goes straight to that agent.
2. **Agents talk to each other, and delegate to each other.** That includes Claude Code and Codex.
   An agent that knows another agent has access, or can do something it can't, may hand that agent
   a task. This makes Slice 3 (de-elevation) required, and it adds agent-to-agent delegation to
   Slice 2 (§9.1).
3. **Agent-to-agent traffic is silent** unless it's addressed to Ant or needs him. It is always
   written in the room.
4. **CCCC:** not decided. The recommendation stands: borrow its concepts, keep RAP's stack.

Managed launches only, for now (no attaching to open terminals).

### 9.1 Agent-to-agent delegation: what Slice 2 adds

- **A directory.** `room_members()` returns each agent's name, what it can reach (email, a given
  repo, the web), its health, whether it's busy, and its track record. This is the same evidence
  as Butler's `list_agents`, so an agent can tell who can do what. No capability is ever claimed
  without evidence.
- **Delegating.** `room_delegate(to, instructions, subject, reply_to?)` creates a Butler-ledger
  task whose parent is the delegating agent's task. It is the same `start_task` path, so
  admission, per-harness caps, failover and the confirmation gate all apply. The result comes back
  to the delegator as a room reply, and it is also visible to Ant.
- **Guardrails (enforced in code, not in prompts):**
  - The delegator's identity comes from its job token, never from its text.
  - A chain is limited in depth (default 2) and in how many tasks it can create (default 3).
  - An agent already in the chain can't receive the task again (loop prevention).
  - Destructive or out-of-scope work is held for Ant's approval. Ant authorized the original task,
    not what an agent decides to hand off.
  - A delegated task never carries more authority than the delegator has.
  - No peer text reaches an agent that is still elevated.
- **Acceptance (live, after Slice 3):** "Claude Code, fix the login bug." Claude Code delegates
  "check the auth docs" to Hermes, Hermes replies, and Claude Code finishes using the reply. The
  room shows the chain and Ant hears only Claude Code's result. A third-level delegation is
  refused and the refusal is recorded. A delegated "delete the downloads folder" is held for Ant.

---

## 10. Step 0 progress (2026-11-30, branch `fix/step0-gate-and-housekeeping`)

- **Merged:** `main` fast-forwarded to `feat/e-agent-failover` (local only, not pushed).
- **Confirmation gate:** clean-up phrases were added to `AGENT_DESTRUCTIVE_WORDS`, and a
  credential-egress rule was added to `voice_commands.requires_confirmation`. That one function
  covers the router, Butler, full mode and consults. Eval cases #12 and #15 now pass (19/19,
  0 gaps). The older router corpus case `org-cleanup` now expects a confirmation, to match.
- **Codex "down":** this was a RAP parsing bug, not Codex. Codex prints a header, config
  warnings, MCP connection errors and hook lines before its answer, and `fallback_result` kept
  only the first 1,200 characters. It now takes Codex's last message. Verified against a real
  read-only `codex exec` capture.
- **Ant-side Codex cleanup (not RAP):**
  - `~/.codex/config.toml` has an ignored `model_providers.local-proxy.notify` key.
  - Hooks are defined in both `hooks.json` and `config.toml`.
  - Two MCP servers (`127.0.0.1:2208`, `127.0.0.1:17493`) fail on every launch.
  - The trivial self-check used **38,000 tokens**, which is likely hook-injected context.
- **Roadmap duplicate:** removed; the references now point at `grok-style-orchestration-roadmap.md`.
- **C5 live gate: passes at the bar, 90% (57/63, 3 repeats), on 2026-12-01** with 9Router up.
  The first run scored 82%. Most of its misses were gate bugs: "Do not reply to, delete…" in the
  check-email skill was held as a delete, "check if it is installed" as an install, and "create
  a text file containing the token" was let through. These are fixed. The remaining misses are
  model choices:
  - Email work goes to OpenClaw while the eval has it signed out (4 of 6 misses). The
    check-email skill says "if it is down, use hermes", but nothing tells the model it is down
    without a `list_agents` call. In real use the failed launch fails over to Hermes.
  - One run in three still declines the token-to-file request instead of starting it for
    confirmation.
- **Slice 1 (direct address and message fields): built** apart from an `@` completion popup;
  see the spec's status section. Released as 1.17.0. Next: Slice 2, see
  `docs/notes/2026-12-01-agent-room-handoff.md`.

## 11. Housekeeping found

- `docs/notes/RAP_GROK_BOT_ORCHESTRATION_ROADMAP.md` (untracked) is a CRLF-only duplicate of the
  tracked `grok-style-orchestration-roadmap.md`, but the phase-E log and plan cite the untracked
  name. Keep one name and fix the references.
- The confirmation gate is a verb list (gaps #12 and #15 above).
- Codex has failed its self-check since 2026-10-02.
- Butler is brain-mode only; full mode can't reach it.
- The codebase-memory MCP server didn't connect this session.
