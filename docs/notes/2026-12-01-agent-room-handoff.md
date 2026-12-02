# Agent room: handoff after Slice 1 (2026-12-01)

**For:** the next agent picking up the agent-room work. **Read first:**
`docs/notes/2026-11-30-agent-room-audit.md` (the plan: §8 slices, §9 Ant's decisions, §10
progress) and `AGENTS.md` (repo rules).

## Where things stand

- **Branch:** everything is on `main` (PR #2, released as **1.17.0**). `main` is the only branch;
  start new work on a fresh branch from it. Pre-restructure history (before the 2026-07-22 history
  restart) and an old stash live on as `archive/*` tags on `origin`. CI is green: dependency
  install, ruff, Pyright, the Python-version matrix and the Linux test run all pass.
- **Upstream Pipecat:** this repo shares no git history with `upstream/main` since the
  restructure, so `src/pipecat` can't be updated with a plain merge. Updating the vendored copy
  needs its own plan.
- **Done:** Step 0 (confirmation-gate fixes, Codex last-message parsing, roadmap references) and
  Slice 1:
  - Direct address: "Codex, …", "ask Hermes to …", or typed `@codex …` goes straight to
    `start_task` with Ant's words and no Butler model call (`brain.BrainSession._addressed_task`,
    `_send_addressed`). The Butler model runs only to explain a held, refused or failed start, and
    for referential turns ("Codex, do it"). Agent chips in the web panel prefill `@agent`.
  - Message fields on `ConversationTurn`: `recipients`, `reply_to`, `kind`
    (`send`/`request`/`mail`) and `delivery` (`queued`/`delivered`/`replied`/`failed`). Older turns
    are filled in by `conversation_hub/migrations._backfill_message_fields`. The history panel shows
    "You → codex" and an "Awaiting reply"/"Not delivered" chip on open requests.
- **Not done in Slice 1:** an `@` completion popup in the composer. `MessageKind.MAIL` exists but
  nothing produces it yet; Slice 2 is its first user.
- **Live Butler eval (C5):** 90% (57/63, 3 repeats) at the 90% bar. Remaining misses are model
  choices, listed in the audit §10. Run:
  `.venv\Scripts\python -m voice_probe butler --mode live --repeats 3 --fail-under 90`. It needs
  the 9Router proxy on `127.0.0.1:20128` (start it with `9router -n --skip-update -H 127.0.0.1 -l`).

## Next: Slice 2, the room MCP server

Spec it before building (`docs/superpowers/specs/`); the audit's §8 Slice 2 and §9.1 give the
scope and acceptance. Order that de-risks it:

1. **Check each harness's MCP support on this Windows machine** (Claude Code `--mcp-config`, Codex
   `-c mcp_servers…`, Hermes, OpenClaw, Code Puppy). Any harness without it keeps the existing
   stdout consult markers. Record what you find in the spec.
2. **Per-job token.** The bridge mints it at launch (`agent_bridge.py`, where jobs are created and
   consult depth/budget already live). Identity, chain depth (default 2), task budget (default 3)
   and the chain's members come from the token, never from message text.
3. **Loopback MCP server** with `room_read`, `room_send`, `room_reply`, `task_report`,
   `room_members`, `room_delegate`. Messages are `ConversationTurn`s using the new fields:
   `request`/`send` to an idle agent starts a job (as consult does today), `mail` waits for the
   agent's next job.
4. **`room_delegate`** goes through `ButlerToolbox.start_task`, so admission, caps, failover and
   `voice_commands.requires_confirmation` all apply. A delegated task never carries more
   authority than the delegator, and no peer text reaches an agent in
   `AGENT_ELEVATED_BACKENDS`.
5. **Silence:** peer traffic is written in the room but not spoken unless it's addressed to Ant
   or needs him.

Slice 3 (de-elevating Claude Code and Codex) is required for the live delegation acceptance
test, because both are elevated today and are kept from peer text.

## Gotchas

- **Tests:** never run bare `pytest`; `tests/` includes the vendored Pipecat suite. Scope runs, for
  example `.venv\Scripts\python -m pytest tests\test_butler.py tests\test_agent_conversation_hub.py`.
  JS: `node --test tests/js/*.test.mjs` (the directory form fails).
- **Launching for a voice test:** with `RAP_MODE=brain`, only the desktop shortcut
  (`scripts\start_voice.bat`, i.e. `voice_stack`) starts the speech-to-speech frontend that owns
  the mic and speakers. `start_gui.bat` or `python -m remote_agent_protocol` gives a working text
  chat with no mic and no voice, and while that instance runs the shortcut only reopens its tab.
  Close every RAP window first. The stack's logs are `logs/rap-brain-gui.log` and
  `logs/speech-to-speech-{server,client}.log`; a voice test that didn't refresh them never
  started the frontend.
- **CI runs on Linux.** A test of Windows-only code must pin `sys.platform` to `win32` and fake
  `ctypes.windll` with `create=True` (see `tests/test_process_guard.py`), or it fails in CI only.
- **Butler tests** turn off the narrator (`session._narrator.enable(False)`); a new fixture that
  builds a `BrainSession` needs the same, or acknowledgements wait on a narration model.
- **Confirmation gate:** `requires_confirmation` matches requested actions only.
  `_requested_actions` strips prohibitions ("do not reply to, delete…") and state checks ("if it
  is installed") first. Add new destructive verbs to `config.AGENT_DESTRUCTIVE_WORDS` and cover
  both directions in `tests/test_voice_commands.py`.
- **Conversation store schema stays at 1.** New `ConversationTurn` fields must be optional on load
  and backfilled in `migrations.py`; bumping `SCHEMA_VERSION` makes every existing store fail to
  load.
- **Never edit `src/pipecat`.** Install nothing to C:. Never change Ant's credentials or harness
  accounts; report what Ant must do instead.
- **Ant-side Codex config issues** (not RAP's to fix) are listed in the audit §10.
