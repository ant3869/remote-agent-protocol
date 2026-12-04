# Changelog

All notable changes to **Remote Agent Protocol** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Changes to the vendored Pipecat framework (`src/pipecat`) are tracked upstream;
see `docs/CHANGELOG.pipecat.md` and https://github.com/pipecat-ai/pipecat.

## [Unreleased]

## [1.22.0] - 2026-12-03

### Added

- You can hear agents at work in brain mode. A short line says what a job is doing and which
  folder it is working in, at most once every 45 seconds per job unless it is waiting on you.
  Agent-to-agent questions and room messages between agents are voiced too, so you can redirect
  a step you did not expect. Turn it off with `AGENT_ACTIVITY_VOICE=false`; the pace is
  `AGENT_ACTIVITY_GAP_SECS`.

### Fixed

- Long spoken instructions no longer vanish. The speech frontend threw away any utterance
  over 12 seconds without a word, which is why some requests took several tries. RAP now
  allows a minute (`S2S_VAD_MAX_SPEECH_MS`).
- Paths are no longer read aloud. Speech names the folder or file ("harness2", "demo.json")
  instead of every drive letter, slash and date in the path; the transcript keeps the full
  path.
- The Butler hands "open that file" or "bring up the demo" to an agent instead of saying it
  can't do that itself.

## [1.21.0] - 2026-12-03

### Added

- A room message an agent addresses to you is spoken, in that agent's voice in full mode, and
  as a relayed announcement in brain mode. Messages between agents stay silent.
- The history panel shows the agent room. Pick "Agent room" in the channel filter. Each message
  shows which job wrote it, the job it started, and why it was refused when it was. The panel
  refreshes as new room messages arrive.

## [1.20.0] - 2026-12-03

### Added

- Agents in the room can see who else is available (`room_members`): the same health, load and
  track record the Butler sees.
- Agents can hand part of their task to a peer (`room_delegate`). The same chain limits,
  elevated-agent rules and confirmation refusals apply as for room messages, plus the session's
  usual per-agent caps. The work runs in the delegator's folder, and its result comes back as a
  room reply.

## [1.19.2] - 2026-12-02

### Changed

- The Butler now visibly looks concerned when his state or reply says he is:
  his head drops and tilts, the hologram warms to amber, and every few seconds
  he looks down or knits his brow. The expression frames alone were too subtle
  to read at panel size. Good news lifts his chin with a half smile. The mood
  eases in and out over about half a second.

## [1.19.1] - 2026-12-02

### Fixed

- The Butler no longer announces the same delegation two or three times in one
  turn. Once a tool round has said what he is doing, later rounds' narration
  ("I'll check your agents...") is held back and only the final answer is
  spoken.
- The conversation transcript keeps following new messages when the live
  activity panel below it grows, and scrolling another panel no longer stops
  it following.
- The Butler portrait cuts cleanly between frames instead of cross-dissolving,
  which showed as a ghosted double exposure while he talked.

### Changed

- While speaking, the Butler shows a mild reaction between syllables when his
  reply carries concern, an apology or a failure (a furrowed brow) or good news
  (a half smile). More concern words ("afraid", "overdue", "past due",
  "urgent") are recognized.

## [1.19.0] - 2026-12-02

### Added

- In brain mode, a finished agent job is now spoken in that agent's own voice
  (`HARNESS_VOICES`), worded as the agent reporting its own work ("Hermes
  here, ..."), as full mode already did. Requires the matching
  speech-to-speech frontend, which speaks an announcement in the voice it
  carries for that one response and then returns to the persona's voice.
- Settings > Current state shows whether the agent room is on, and its port.
- With `RAP_ROOM_ENABLED=true`, the agent room's server starts with the first
  agent job and each local job gets its own room key, revoked when the job
  ends. Claude Code and Codex are pointed at the room per launch, Code Puppy
  reads the key from its environment, and Hermes and OpenClaw get it in their
  instructions; the key is blanked out of anything a job prints.
- The room's first four tools work. `room_read` shows a job the room's messages
  as quoted data, `room_send` messages Ant or another agent (starting an idle
  agent's job, or leaving mail for its next one, and never twice for the same
  `client_id`), `room_reply` answers a message sent to that agent, and
  `task_report` reports progress the same way a status line does. Messages are
  kept in their own "room" channel of the conversation store with the sending
  job recorded. A message that reads like an instruction or asks for a change
  starts no work, and neither does one sent to an elevated agent or past the
  new `AGENT_DELEGATE_MAX_DEPTH` (2) and `AGENT_DELEGATE_BUDGET` (3) limits; the
  refusal is recorded in the room. `room_members` and `room_delegate` still
  answer that they aren't available.

## [1.18.1] - 2026-12-02

### Fixed

- The voice frontend's history compaction no longer reaches the assistant as
  something you said. In brain mode it went through the same chat endpoint, so
  every compaction became a turn holding the whole transcript: a "no" in it
  quietly declined a task waiting for your go-ahead (you heard "Okay, I won't
  run it." and then got asked to confirm again), and the transcripts piled up
  in remembered history. RAP now answers that request itself.
- Codex no longer trips a refused consult at the start of every job by echoing
  the consult instructions' own example line back.
- Code Puppy no longer reports "MCP server 'rap_room' didn't start" in its
  results: the room relay starts without room settings and serves the fixed
  port.

## [1.18.0] - 2026-12-02

### Added

- The groundwork for the agent room: a loopback MCP server
  (`remote_agent_protocol/room.py`) that agent jobs will use to read the room,
  message each other, report progress and hand off work. Each job is known by a
  private key, never by anything it claims about itself. Claude Code, Codex and
  Code Puppy get the key out of sight in their environment; Hermes and
  OpenClaw run every job inside one gateway, so their job gets the key in its
  instructions and passes it with each call, and the room blanks every live key
  out of what it sends back. Not yet switched on in the app: the tools answer
  "not accepting tool calls yet" until the bridge hands keys to real jobs.
- `python -m remote_agent_protocol.room --install hermes|openclaw|code-puppy`
  adds the room to that harness's MCP config after showing the exact command
  and asking, backing up the config first; `--uninstall` removes it, and
  `--serve` runs a test instance with one key. `RAP_ROOM_PORT` (default 8791)
  sets the port.

### Fixed

- In brain mode the page says plainly when the speech-to-speech frontend isn't
  running (mic and voice off, and how to start RAP with them) instead of
  reporting an unconfirmed input mode. Three voice-stack tests no longer write
  into the real `logs/` folder.

## [1.17.0] - 2026-12-01

### Added

- Talking to an agent by name goes straight to it. "Codex, check the login
  bug", "ask Hermes to summarize my inbox" or a typed "@codex …" starts the
  task with your own words and no Butler round trip, and you hear a short
  acknowledgement. Confirmation, admission and failover work as before; if
  the task is held or refused, the Butler explains why. A request that points
  back ("Codex, do it", "same thing") still goes to the Butler, which works
  out what you meant. Clicking an agent in the side panel addresses your next
  message to it.

- Every message in an agent conversation now records who it is for and
  whether it arrived. The conversation history shows "You → codex" and
  "codex → You". A request to an agent is marked delivered once the agent
  has it, replied when its answer comes back (the answer links to it), or
  failed if it never reached the agent; a request still waiting shows
  "Awaiting reply", and one that never arrived shows "Not delivered". Saved
  conversations are upgraded on first start; older messages count as answered.

- When an agent can't take a task at all (out of quota, rate-limited, over
  capacity, signed out, no such model, or it never started), the Butler's
  task moves to the next agent that is up, and you hear one line saying
  where it went ("Hermes is out of quota, so Code Puppy has the email
  search"). Agents that answered recently come first, then idle ones, then
  the ones with the better record. It moves at most twice per task before
  asking (`BUTLER_MAX_AUTO_FAILOVERS`; `BUTLER_AUTO_FAILOVER=false` turns it
  off). Work that needs confirmation never moves on its own, and neither
  does work on Hermes or Code Puppy going to an agent that runs tools
  unattended (OpenClaw, Codex, Claude Code): that choice stays yours. If the
  failed agent reported progress, the next one is told what was already
  done.
- The Butler sees each agent's recent record, such as "3 of its last 5 jobs
  done; the latest failed 20 min ago (quota)", in its notes and in
  `list_agents`. When you don't name an agent, it prefers one that has been
  finishing its work. The record comes from the job history, so it survives
  restarts. Older outcomes count for less
  (`AGENT_TRACK_RECORD_HALF_LIFE_DAYS`, default 14).
- Eight more packaged skills written for this setup: `pick-agent` (which
  agent for which work), `keep-trying` (fail over until one works),
  `agent-trouble` (what's wrong with an agent and how to fix it),
  `check-email`, `rap-dev` (work on RAP itself, with the repo's test and
  vendoring rules), `quick-answer` (web lookup instead of an agent),
  `remember-this`, and `make-skill`.
- The assistant can create skills ("learn how I like my weekly review") and
  switch them on or off by voice. New skills are saved to `data/skills`; an
  existing one is only replaced when you say so, text that looks like a key
  is refused, and a turn that has read the web can't write one.
- Holo Jess: an animated avatar for the Jess persona in the same neon-hologram
  style as Butler, with violet/magenta glow and the same 40 frames
  (expressions, mouth shapes, blinks, materialize and glitch effects), so
  lip-sync and every reaction work for her unchanged. The avatar setting's new
  default, **Match persona**, shows Jess for Jess and Butler otherwise (a
  saved "Holo Butler" from before there was a choice moves to it). Her frames
  are drawn in SVG (`scripts/avatar/jess-portrait.mjs`) and re-rendered with
  `node scripts/avatar/render-frames.mjs`. She is drawn in detail: painted light and
  shade across the face, about seventy hair strands with a gloss band,
  textured irises with catchlights and lashes, brows drawn hair by hair, lip
  texture, jacket lapels, stitching and a pendant, and a fine hologram grain.
- Butler web lookup: "what's the weather in Leeds?", "read me this link".
  `read_page` works out of the box; `web_search` needs a Tavily or Brave
  Search key, or a SearXNG URL. Pages on your own machine or network are never
  read, even through a redirect, and once the web has been read in a turn,
  that turn can only use read-only tools -- a web page can't start a task or
  plant a memory.
- Butler memory: "remember I prefer Codex for UI work", "what do you know
  about the landing page?", "forget my coffee order". Facts are kept in the
  conversation hub's memory store, which refuses recognizable secrets, and are
  handed to agents with their work too. The newest ones sit in the Butler's
  prompt, so preferences apply without a lookup (`BUTLER_MEMORY_ENABLED`).
- Butler skills: drop a folder with a `SKILL.md` (a `name` and one-line
  `description` in frontmatter, then instructions -- the Claude Code layout)
  into `data/skills` (`BUTLER_SKILLS_DIR`) and the Butler loads it with
  `use_skill` when a request matches. Skills only direct the tools he already
  has. A `briefing` skill ships as an example ("what did I miss?"). Switch
  one off with `enabled: false` in its frontmatter or
  `BUTLER_SKILLS_DISABLED=name`, or all of them with
  `BUTLER_SKILLS_ENABLED=false`.
- Butler's mouth follows the words he is saying. The voice frontend only
  reports loudness, so the reply text (which arrives a sentence ahead of its
  audio) now picks each syllable's shape -- round for "oo"/"oh", wide for
  "ee", lips closed for m/b/p, teeth on lip for f/v, teeth for s/sh -- while
  loudness decides when each syllable starts and how wide it opens. Without a
  loudness feed the words are walked at a speaking pace. Stressed syllables
  add a small nod in place of the constant speaking jitter.
- Many tasks, one room (roadmap phase D): the Butler's tasks -- subject,
  instructions, and every agent that tried them -- are kept in
  `BUTLER_TASKS_FILE`, so "how's the email thing?" still resolves after a
  restart. "What's been going on" (`list_tasks` recent) rolls up what is
  running and what finished in the last two hours (`BUTLER_RECENT_TASK_SECS`)
  into counts and one line per task. Per-harness job caps
  (`ORCHESTRATION_HARNESS_JOB_CAPS_JSON`, e.g. `{"codex": 2}`) override the
  default of one, and the global cap default rises from 2 to 4 so several
  agents can work at once.
- Turn timing on the Stage: under Butler's caption, the voice frontend's
  phases for the last turn (transcribe, think, voice, total) and the Butler's
  own steps -- each model call and tool with its seconds, the running one
  counting live -- so a slow answer shows exactly where the time went.
- Stage layout for the Control Center (the new default): Butler large and
  centered with a live caption of what he's saying, and the conversation in a
  drawer on the right. A Stage/Console toggle in the header, `Ctrl+Shift+A`,
  or the command palette switches to the chat-first Console layout and back
  without reloading or restarting the avatar; the choice is saved across
  restarts (`ui_layout`).
- Tool-calling Butler for brain mode (`BUTLER_TOOLS_ENABLED`, off by default):
  one function-calling model on the Butler role decides every turn through
  tools -- list/check agents, start/retry/cancel tasks, task status and
  results, model switches -- and speaks only from what they return. Retries on
  another agent stay one task, confirmation and admission are enforced inside
  the tools, and a model outage falls back to the router path for that turn.
  Finished agent jobs reach the Butler as tool results, not as fake user
  turns, with only read-only tools available, so an update is narrated from
  its data and can't start work by itself.
- `python -m voice_probe butler`: a replay eval of the roadmap's acceptance
  corpus against the tool-calling Butler, in a seeded world of mock agents,
  with a scripted ideal model or the configured live model. The Butler gains
  `redirect_task` for corrections to a task already under way.
- `AGENT_DEFAULT_MODEL_TARGETS_JSON` config: pin a backend to a known-good
  `AGENT_MODEL_TARGETS` entry at startup, so a harness whose own default model
  is broken doesn't need a spoken override every session.
- `AgentJob.answered_model`, a best-effort record of which model actually
  answered a delegated job, parsed from the harness's own output where it
  prints one; surfaced in job history and the Agents panel.
- `subprocess_resolution` module centralizing backend-executable resolution
  (previously duplicated in `agent_bridge.py` and `remote_host.py`); `doctor`
  now warns when a backend resolves to an unexpected binary elsewhere on PATH.
- Model providers and role assignment (Phase C0): hold any number of
  OpenAI-compatible providers at once, with presets for OpenRouter, 9Router,
  OpenAI, Anthropic, Gemini, xAI, Groq, DeepSeek, Mistral, Together, Ollama,
  and LM Studio. API keys live only in Windows Credential Manager
  (`secret_store.py`), never in `.env`, JSON, logs, or any API response. A
  staged test pipeline (`provider_tests.py`) checks reach, auth, and catalog
  for a provider, and chat, tool-call, and JSON-mode support for a model.
  Assign an ordered fallback chain per role (Butler, Intent, Orchestration,
  Narration) from the new "Models & providers" settings section; assignments
  apply on the next turn (`llm_endpoint.get_registry()`/`role_endpoint()`).
  Existing `CLOUD_*`/`OPENROUTER_API_KEY` env config keeps working unchanged
  when no role is assigned, and a one-time "Import from .env" action can move
  it into the new registry without ever editing `.env` itself.
- Per-harness model fallback chains (`AGENT_MODEL_CHAINS_JSON`): a delegated
  job that fails with a quota, auth, or model-not-found error is relaunched on
  the agent's next configured model before it is reported as failed, and the
  model that worked is kept for later jobs. `AGENT_MODEL_TARGETS_JSON` adds
  model targets for any provider a harness supports.
- Agent health reflects real work: a finished RAP job counts as a confirmed
  response (with its latency and model), a job that fails on quota, auth, or
  an unknown model marks the agent down, and an agent busy on a RAP task is
  reported as working instead of "self-check not started". Roll calls reuse a
  response confirmed in the last `AGENT_HEALTH_FRESH_SECS` seconds.
- Brain mode now handles spoken model switches ("switch Hermes to
  OpenRouter") locally, for every configured provider, and says exactly what
  changed.
- `CLOUD_LLM_REASONING_EFFORT` config: sends `reasoning_effort` on every cloud
  chat request when set, so a thinking-capable hosted model (e.g. via
  9Router) can run at a lower effort instead of spending the same latency the
  cloud path exists to avoid. Empty (default) sends nothing. A provider that
  400s on the field gets one retry without it.

### Fixed

- "Clean up downloads" and "put my token in a file on the desktop" no longer
  go straight to an agent. Clean-up requests (clean up, clean out, clear out,
  declutter) now wait for your confirmation like other destructive work, and
  so does any task that writes or sends a password, token, API key or other
  credential somewhere. Checking a secret, or asking how to store one, still
  runs at once.
- Email checks and agent check-ups no longer stop to ask for confirmation.
  Confirmation now looks only at what a task asks for: "do not reply to,
  delete, archive, or mark anything" and "check if it is installed" no longer
  count as deleting or installing. A task that writes a token into a new file
  ("create a text file containing the token") now waits for confirmation.
- Codex no longer shows as down when it is working. Its self-check reply sat
  behind its own startup output (config warnings, MCP connection errors, hook
  lines), and RAP kept only the first part of that output, so the reply never
  counted. RAP now reads Codex's last message.
- After a restart, a Butler task from before could be mistaken for new,
  unrelated work, because agent job numbers start over with each run. Asking
  how the old task went reported the new job's state, and cancelling or
  correcting the old task could stop the new job. Old attempts now say they
  ran before the restart, and nothing acts on them.
- When an agent couldn't even start, `start_task` said it had started and
  that no result was in yet. It now says the agent couldn't start, and why.
- After an agent failed, the conversation history could say "so I'm moving it
  to Codex" when nothing moved. For the Butler's tasks, only what RAP actually
  did is recorded.
- Jobs are no longer killed for errors that belong to someone else. An agent
  that prints its prompt back (Hermes does) could be stopped as "out of quota"
  because the prompt quoted an old provider error; output that only repeats
  the prompt no longer counts as a failure.
- A task sent to an agent no longer carries that agent's conversation from
  days ago. Channel history older than six hours stays out
  (`CONVERSATION_RECENT_TURN_MAX_AGE_HOURS`), and each earlier request's own
  copy of the voice conversation isn't sent again, so old chat no longer piles
  up inside every new task.
- A job that hit a provider error, recovered, and answered is reported as the
  success it was, not as "ran into a problem I can't fix on my own".
- "Sorry, I lost my train of thought" no longer ends a turn just because a
  reasoning model spent its whole budget thinking. An empty reply is asked
  again with twice the room, the Butler has its own larger cap
  (`BUTLER_MAX_TOKENS`, default 1024), and the log now records why a reply
  came back empty.
- The Butler knows Hermes is she/her, and keeps corrections like that as
  memories.
- The Butler no longer asks permission for work it has already started, and a
  late self-check update reports only the agents it covers instead of
  repeating the answer the user just heard.
- The voice starts speaking "I'll check on that" as soon as it is said, not
  after the tools finish: the speech frontend now speaks each sentence RAP
  streams without waiting for the next one to begin (requires the matching
  speech-to-speech change).
- The voice stack stops a speech server or brain that an earlier run left
  running, and warns at startup when the speech frontend has a CPU-only
  PyTorch, which moves speech recognition and TTS onto the CPU.
- Each Butler turn now logs its tool calls and where its time went.
- The assistant no longer repeats itself within a turn: a sentence nearly the
  same as one already spoken that turn is dropped, history keeps what was
  actually said, and asking an agent for the same thing again within two
  minutes reports the task already running instead of starting a second.
- Agents that answered their self-check with any packaging -- a full stop,
  backticks, a "Done" line, a usage footer -- were reported as giving an
  unexpected response and re-checked on every question. The answer token now
  counts wherever it stands as a word of its own (an echo of the request
  still doesn't).
- Every status question re-checked every agent, even ones that had answered
  seconds earlier: the installation probe that starts a roll call replaced the
  agent's record and erased its check answer, so the freshness window never
  applied. The probe now keeps the last check outcome.
- A failed or timed-out agent job now logs why (exit code, failure kind, and
  a redacted reason) instead of only "-> failed".
- Butler's first sentence ("I'll check now, sir.") is spoken as soon as he
  says it, not after his tools finish. It waited for the next sentence, which
  only came after the agent checks -- about 16 s of silence per status
  question, and a frontend timeout when a turn ran past 20 s.
- Agents still answering their self-check when Butler replies are now
  followed up: once they have all answered, Butler tells you how they turned
  out, so "I'll let you know" is true. Named agents are checked in parallel.
- Every agent is self-checked once at startup (`AGENT_CHECK_ON_START`) and a
  confirmed answer counts for 10 minutes (`AGENT_HEALTH_FRESH_SECS`, was 2), so
  "what's the agent status?" is answered straight away instead of "still
  checking" for everyone.
- Butler no longer refuses work because every agent is still checking; an
  agent that is checking is not down.
- On Windows, saving `agent_registry.json` while another process had it open
  ("Access is denied") crashed the task recording an agent's check result.
  The save now retries briefly, and a failed save is logged instead of losing
  the result.
- A roll call no longer waits on its slowest agent: self-checks are awaited
  for `AGENT_CHECK_WAIT_SECS` (default 8) in total, and an agent still
  answering is reported as checking. A 32-second Hermes check had pushed a
  spoken status answer past the voice frontend's timeout.
- A cloud-only setup (`CLOUD_LLM_LOCAL_FALLBACK=false`) neither needs nor
  starts Ollama, and the header shows "Ollama off (cloud only)" instead of a
  failure when it isn't running.
- The Stage caption and the avatar's reply text were blanked whenever the
  voice frontend reported that a message started playing.
- The latency readouts no longer keep the previous turn's think/voice times
  when the frontend couldn't measure them for this turn.
- Butler avatar motion: a listening tilt that settles instead of snapping,
  idle glances and occasional double blinks, a pulsing eye glow while
  working, and a faint hologram sweep. The mouth follows the voice level
  directly, portrait frames dissolve in 45 ms, and the materialize/glitch
  flipbook frames cut instead of blending. The still fallback portrait behind
  the canvas is removed once the animation draws, so it no longer shows
  through the transparent frames as a second head when he moves. Art and frames are unchanged;
  reduced motion disables all of it.
- The Control Center had no favicon, which logged a 404 on every load.
- The test suite no longer reads or writes real application data: provider
  keys, the agent registry, job history, UI and s2s state, and the
  single-instance endpoint file are sandboxed per test run.
- Intent and Orchestration role assignments were saved but never used: the
  classifier and orchestration reasoning only read the legacy `CLOUD_*`
  settings. Both now try their assigned chain first, in order, then fall back
  to the local model. The role editor shows which provider and model last
  answered each role, and chain entries can be reordered.
- The Butler echoed a model's malformed tool-call arguments back to the
  provider, which rejected the whole turn; they are now replaced with `{}` in
  history and the tool reports the problem to the model.
- A job that hit a quota error looked failed while its process was still
  being stopped or its heartbeat was being cleaned up, so a cancel in that
  window was ignored and a model failover could be seen as a failure.
- A cancel that landed while a job's process was being spawned was
  overwritten, so the job was killed and recorded as failed instead of
  cancelled; a status line printed after a cancel could revive it the same
  way. Shutting down also cancels jobs that haven't spawned yet, which
  previously kept running and leaked their process.
- Every persona's system prompt now pins the character's own name (the one
  its personality gives, e.g. Bartholomew for Butler), so the model stops
  answering to or introducing itself by names it was called by mistake.
- The "Import from .env" banner in Models & providers could never appear, and
  the manual model-ID field was wiped by every re-render.

- A non-zero exit with no classified failure reason now keeps a bounded,
  redacted tail of the process's actual output in `failure_detail`, instead
  of a content-free "exit code N without reporting details".
- Agent-job completion events are now idempotent per task/attempt: a
  redelivered or replayed terminal event for an already-finished job no
  longer appends a duplicate conversation turn (fixes both a live
  duplicate-delivery burst and a restart-time backlog replay).
- Brain mode no longer persists injected scaffolding -- a control turn's
  "Application context" wrapper or a background job's `[[announce]]` relay --
  into `jess_memory.json` as if it were something Ant said; only the real
  utterance is stored, and the model-facing context is unchanged.

## [1.16.0] - 2026-09-17

### Added

- Evidence-backed live agent control plane for the five configured local
  harnesses. It probes each CLI directly, preserves stale last-known state,
  projects RAP job evidence, and emits concurrent probe activity to the
  transcript, roster, lifecycle feed, and avatar.

### Changed

- User messages appear on the right in compact bubbles, with persona and harness
  output on the left.
- Conversational corrections use existing history before task classification;
  brain control turns retain the user's original wording. Spoken summaries are
  guided to give concrete results and distinguish unknown outcomes from success.
- Compact transcript rows with inline actions, visible harness results, and a
  persistent progress row for every active harness above the message composer.
  Tool updates retain the latest explanatory progress; related persona summaries
  can be expanded without repeating the full result in the main conversation.
- Persona and harness attribution now use quieter graphite-compatible lavender
  tones and semibold labels instead of the previous heavy coral treatment.

### Fixed

- Diagnosis requests such as "figure out what's wrong with Hermes" select a
  different configured executor, unless the user explicitly directs Hermes.
- Diagnostic prose mentioning another agent's quota failure no longer triggers
  an immediate quota abort of the investigating agent.
- Failed completion relays preserve the actual cause ahead of partial output;
  empty completions are reported as unverified.
- Preserve the actual failure cause when replying to an agent consultation,
  including provider quota errors, instead of reporting only that it could not answer.
- Remove routine summary-narration announcements from the transcript.
- Butler frame delivery now uses a versioned resource URL, correct WebP media
  types, and a bounded preload deadline, so a stalled browser resource cannot
  leave the companion panel blank indefinitely.

## [1.15.0] - 2026-09-15

### Added

- Local / Cloud / Hybrid persona orchestration. Each routed turn is scored on
  measurable signals -- how much it depends on earlier turns, how many distinct
  constraints it carries, how much of a choice the harness pick was, whether a
  prior result must be interpreted -- and either resolved locally or escalated
  to a cloud reasoner. Multimodal need, a previous routing failure, or a
  low-confidence harness pick escalate regardless of score. Cloud reasoning uses
  the official github-copilot-sdk and this repo stores no token of its own.
- Dispatch admission independent of any harness's own limits: global and
  per-harness concurrency caps and duplicate-task rejection, applied immediately
  before every real dispatch and beneath the existing acknowledgement, dedup,
  and destructive-confirmation safeguards.
- Orchestration telemetry in data/orchestration_telemetry.jsonl, separate from
  persona memory, recording why each turn stayed local or escalated, which
  harness ran, and how the two reasoning paths compared.
- A "Persona orchestration" panel in the Status view: mode and quota-strategy
  controls, Copilot connect state, cloud and local provider health, and the
  recent routing decisions.
- Any OpenAI-compatible cloud endpoint can now serve the persona, the intent
  classifier, and the orchestrator's reasoning, chosen per model and tried
  before the local one. A cloud failure falls back to the local model rather
  than to silence, so an expired key costs one slow turn instead of the app.
  Off by default; set CLOUD_LLM_BASE_URL, a key, and a model to switch on.

### Added

- Shared identity colors for user, persona, and harness names and message borders;
  graphite SVG navigation/menu icons and accessible icon-only message actions.
- Speaker-attributed streaming conversation text, task cards with grouped
  progress and consultations, explicit failure/cancellation outcomes, and full
  results linked to spoken relays.
- Conversation snapshots independent of telemetry, reload/gap recovery, and
  desktop/mobile reading-position preservation with a New messages control.
- Ordered local speech delivery reporting and an authenticated external
  playback-report contract; unacknowledged external audio is labeled honestly.

### Fixed

- Voice-stack model extraction uses the application data drive instead of
  Windows Temp, avoiding a Parakeet/PyTorch startup crash when the system drive
  is full; temporary-storage setup failures are reported before launch.
- Harness speech no longer inherits the selected persona's display name, and
  clearing the conversation rejects late updates from retired source sessions.
- Agent jobs no longer abort with a false "quota exhausted" when the agent
  prints content that happens to contain provider-error wording; a line is read
  as provider status only when it is short enough to be one, or is shaped like
  an error report rather than prose.
- A job stopped by the inactivity timeout records that it timed out and names
  the budget that actually fired, rather than leaving no reason behind and
  always quoting the default timeout.
- An agent that stalls on an interactive approval prompt says so, instead of
  being reported as an unexplained silence; those menus cannot be answered from
  a headless run, so the wait was never going to end.
- Provider authentication failures are classified and relayed with the thing to
  fix, instead of being read out as raw output.
- Agents are started with a UTF-8 stdout, so one that prints a non-ASCII
  character no longer dies before it can report anything.
- A failed job always relays a reason; the spoken update no longer ends at
  "Last output:" with nothing after it.
- Starting the voice stack stops a frontend that an earlier run left running,
  which otherwise kept polling the shared mode files, held the microphone, and
  accumulated one extra process per start.
- A state or consult write that fails no longer leaves its staging file behind.
- Starting the voice stack while Remote Agent Protocol is already running now
  stops and says so, instead of closing the running instance to take its slot.
  A held single-instance lock always means a live process -- Windows releases
  it when its holder dies, crash included -- and nothing can tell an instance
  someone is using from one they walked away from, so the running app is left
  alone.
- Closing the voice-stack window now shuts its stages down. That close sends a
  console event Python does not raise as an interrupt, so the launcher's own
  cleanup was skipped and the frontend, audio client, and their loaded models
  were left running.
- The persona answers settled questions itself instead of sending them to an
  agent. The router was told its own knowledge was frozen in the past, so a
  question with a known answer became an agent job and a long wait.
- A pause mid-sentence no longer ends the turn. The frontend's own values cut
  off a hesitating speaker and gave the tail almost no chance to rejoin, so one
  sentence arrived as two and the fragment was routed on its own.
- Liveness questions asked the way people speak them ("can you check in on X
  and make sure it still works") are answered from local state. Politeness in
  front of the verb hid the question, and the check was delegated to the very
  agent being asked about, which a broken one cannot answer.
- An agent that echoes its prompt before answering keeps its answer. The echo
  latched a skip block that only one backend knew how to end, so every result
  from the others was discarded and reported as "delivered nothing".
- A relayed agent result names the request it answers. Results arrive whenever
  a job finishes, routinely a turn or two later, and without the task the
  spoken relay had no subject.
- The keyword net no longer treats a follow-up as new work. It matches on nouns
  that recur through a working session, so "wheres the list we were just
  talking about" was shipped verbatim as a fresh task to an agent with no
  referent; those turns now go to the classifier instead.
- Finished agent jobs are capped in memory. Job ids never repeat, so every job
  ever started stayed resident with up to 500 lines of its output.


## [1.14.0] - 2026-09-13

### Added

- Spoken updates about agent work are written fresh every time instead of
  repeating stock sentences. "Still working on it", heard a third time, is a
  progress bar with a voice; each line is now generated from what the job is
  actually doing, in the active persona's character. It runs on the small
  model the intent router already keeps resident, so it costs no extra VRAM
  and never queues behind the reply you are waiting on, and a missed deadline
  speaks a varied stock line rather than making audio wait. Progress
  narration is throttled on *facts* -- a job whose situation has not changed
  stays quiet, however differently it would have been worded.
- Each delegated backend speaks in its own voice (`HARNESS_VOICES`), so which
  agent finished is audible before the words register, whichever persona is
  currently front of house.
- Agents share a commons: a `_commons` folder in the agent workspace where
  they leave findings for each other and lessons for their own next run, with
  a short briefing on every dispatch pointing at it. Separate CLI processes
  stop rediscovering the same facts. Notes are written by agents, so they are
  sanitized going in and fenced as untrusted coming out, and are never pasted
  into the prompt of a backend that runs with tool approval disabled.
- Agents can ask each other a question mid-task and hear the answer read back
  in the other agent's voice (`@@JESS_CONSULT`). The limits are structural: a
  consulted agent cannot consult in turn, each job gets a fixed number of
  questions, an agent already in the chain cannot be asked again, elevated
  backends are never a target, and a question that asks for a change rather
  than an answer is refused outright.

- The Agents page has a Check now button for remote machines, so a host you have
  just woken can be re-checked without waiting for the heartbeat interval.
- The reply model is preloaded at startup, alongside the classifier that already
  was. A cold model turned one recorded turn into 67 seconds before the
  assistant made a sound; the load now happens in the background at launch.
- `voice_probe` can gate on its own score: `--baseline` compares against the
  committed `voice_probe/baseline.json` (stub 100%, live qwen2.5:3b 83%),
  `--fail-under PCT` states a bar directly, and `--update-baseline` records a
  deliberate improvement.
- Agents can live on another machine. `python -m remote_agent_protocol.remote_host`
  offers that machine's configured agents over one authenticated protocol --
  capability discovery, heartbeat, and job streaming, every request carrying a
  shared bearer token -- and this side discovers them as `<host>:<agent>`,
  delegates to them like local agents, and withdraws them from delegation while
  a host is unreachable. Configure with `AGENT_REMOTE_HOSTS_JSON`,
  `AGENT_REMOTE_TOKEN`, and `AGENT_REMOTE_HEARTBEAT_SECS`; `doctor` reports every
  configured host.
- The voice stack starts Ollama when it is not already serving, and reports the
  tail of a failed stage's log instead of only its exit code.
- The realtime client's microphone and speakers are resolved by name at launch
  (`S2S_INPUT_DEVICE`, `S2S_OUTPUT_DEVICE`) rather than by an index that
  renumbers whenever Windows gains or loses an audio device.
- A reply that ends in a question can be answered without saying the wake phrase
  again, including one the assistant starts by itself when an agent job
  finishes. `WAKE_WORD_FOLLOW_UP_SECS` sets the grace period; 0 disables it.
- Asking whether agents are there -- as a group ("ping all the agents") or one
  by name ("ping code-puppy", "is hermes up", "check Hermes availability") -- is
  answered by Remote Agent Protocol itself: which backends are
  configured, whether each can be launched here, whether its machine is
  answering, and what is running. It used to be routed to a single agent, which
  cannot see its peers and answered by guessing.
- `doctor` reports whether the intent router is enabled. With it off, only
  explicit commands and requests naming an agent are delegated, which otherwise
  looks like requests being ignored at random.
- The Agents page lists remote machines beside the agent roster: what each one
  offers, how many jobs it is running, and why it is unreachable when it is.
- Every voice picker -- session snapshot, persona editor, and settings -- has a
  Test button beside it that speaks a sample in the voice currently picked, so a
  voice can be heard before it is saved.

### Changed

- `WAKE_WORD_ACTIVE_WINDOW_SECS` now defaults to 8 seconds. At 3 the window
  routinely closed before the recognizer reported speech, so the wake phrase was
  heard and the sentence after it was dropped.
- Code Puppy delegations no longer pass `--quick-resume`. It resumes the newest
  session for the working directory's Git root and branch -- the same pool the
  human's own interactive runs write to -- so a delegated task arrived
  mid-conversation in unrelated context. Set `AGENT_BACKENDS_JSON` to opt back in.

### Fixed

- The voice stack closes a leftover run instead of refusing to start. A crashed
  or force-closed session leaves its process holding the single-instance lock,
  which the app has always cleaned up on its own next launch; the launcher's
  own check ran first and turned that into "already running -- close its
  windows", for a window nobody had. It now reclaims the slot (recorded PID
  first, then any live app process) and only refuses when something it cannot
  identify still holds the lock.
- The Agents payload no longer ships every job's raw output. One recorded
  history of 100 jobs carried 377 KB of agent chatter for jobs nobody had
  selected; the list now carries a line count and the selected job's log is
  fetched on its own (388 KB down to 83 KB).
- The status poll carries live state only. Personas, models, voices and TTS
  options were 36 KB of a 38 KB payload the browser fetched twice a second while
  you talked; they now live behind `/api/catalogs` and are refetched only when a
  version stamp changes -- 37.8 KB down to 1.6 KB per poll.
- A streamed reply announces itself the moment the stream opens rather than when
  the first sentence lands, so a realtime frontend can measure the middle of its
  latency budget (54 of 55 recorded turns had no response-start at all).
- The classifier warmup gets a budget that can actually finish a cold load
  (30s was routinely too short), warms with a realistic prompt rather than
  "hello", and is no longer capped by the per-turn budget when a caller injects
  its own classifier -- which silently left `voice_probe` runs starting cold.
- The intent classifier can no longer starve itself. A request that hits the
  timeout closes its connection, and Ollama abandons the model load it was
  waiting for; the next turn started another load that the next timeout
  abandoned again, so the model never became resident and every turn fell back
  to chat. The router now backs off after a timeout and re-warms the model once
  in the background, while the deterministic tiers keep routing. Measured on
  the project's own corpus: 60 of 131 turns timed out before, none after.
- A question about work the assistant already did ("did you check the weather
  earlier") is no longer dispatched as a new job by the semantic tier. The
  keyword tier always applied that rule; the classifier tier ignored it.
- "How long will it take me to get to work" is treated as the live lookup it is.
  It names none of the live-data words, so it reached the classifier, whose
  rewrite ("travel time to the user's workplace") was then discarded as
  unrelated to the transcript -- leaving the model to answer a routing question
  from memory. Journey questions now route deterministically, and a rewrite that
  merely inflects a spoken word ("work" -> "workplace") counts as grounded.
- A request to diagnose or repair an agent no longer goes to that same agent.
  Asked four times in one session why code-puppy was not responding, RAP asked
  code-puppy, which returned nothing every time. An explicit "have <agent> fix
  ..." still names its own executor.
- "Terminate", "kill", "shut down", and "halt" now cancel an agent, like
  "cancel" and "stop" already did. They used to fall through to delegation, so
  "terminate claude-code process" became a *task for claude-code* that sat until
  its inactivity timeout.
- "Run/send/dispatch <agent> ..." is recognised as naming the agent to use.
  Without it, "run hermes only and have it look into code puppy" was routed to
  the agent it was about rather than the one the operator named.
- A wake phrase no longer rides into the delegated task text; any "hey <name>"
  opener is stripped, not just this project's original persona name.
- Agent names survive transcription and typing better: "code papi" and "code
  claude" are recognised, and hyphenated backend ids match their spoken aliases.
- The mock agent no longer dies on a task containing a curly quote or emoji;
  Windows' console codec could not encode what speech routinely produces.
- A routing decision that reaches no tier now says why -- including that the
  classifier is disabled, timed out, or returned nothing. All three used to log
  the same "no routing tier matched".
- A spoken delegation can no longer be dropped before it reaches the agent
  bridge. The dispatch ran as an untracked asyncio task, which the garbage
  collector may collect mid-flight -- the assistant would say it had asked an
  agent while nothing ran. Background work in the brain, the lifecycle
  WebSocket's slow-client disconnect, and remote job cancellation now all keep
  strong references.
- A remote agent's output waits for its reader instead of accumulating in
  memory, and a finished remote job always reaches that reader even when the
  buffer is full.
- The voice stack refuses a second launch again. It checks the app's own
  single-instance lock, which also catches a GUI started on its own; the port
  check it used before could not see a running stack once each launch started
  picking ephemeral ports.
- `WAKE_WORD_FOLLOW_UP_SECS` now also governs the local wake gate, not just the
  external realtime client, and waking mid-window never shortens a window that
  is already open.
- Announcements left queued by an earlier run are discarded at startup instead
  of being narrated as if that agent had just finished.
- The Agents panel keeps the most recent jobs rather than every job of the
  session; active jobs are never dropped, and finished ones remain in history.
- Brain mode reports itself ready once the brain can accept requests. It also
  waited on the external microphone's acknowledgement, which that client cannot
  give until it starts -- after the brain -- so the launcher timed out on a
  healthy stack. Mic and input-mode readiness stay visible in `/health` and
  `/api/status`.
- Mic mute and input mode are published as generation-stamped commands with
  matching status files, so a restart cannot read a previous run's
  acknowledgement as its own.
- Settings saved from several browser actions at once no longer lose one of
  them: each save stages under its own name instead of sharing one temporary
  file, which Windows refused mid-replace.
- An unreachable Ollama is answered with a spoken explanation instead of a
  server error, which a realtime frontend renders as silence.
- Freeing VRAM waits longer for a busy Ollama to answer, rather than reporting a
  timeout and leaving the models resident.
- Closing a browser tab no longer logs a traceback for the request it aborted.

## [1.13.0] - 2026-08-10

### Added

- Low-VRAM brain mode (`RAP_MODE=brain`) keeps routing, confirmations,
  short-term transcript context, personas, delegation, and agent lifecycle
  while an external realtime frontend owns VAD/STT/TTS and audio devices. The
  brain is available through loopback OpenAI-compatible chat-completions routes
  in either the GUI or a headless bridge.
- `scripts\start_voice.bat` launches the GUI brain, speech server, and audio
  client in readiness order with dynamic loopback ports, a random per-launch
  bridge key, per-stage logs, a real Realtime handshake, graceful shutdown, and
  process-tree escalation only when a child refuses to stop.
- Brain-mode control and telemetry channels now cover mute, Kokoro voice,
  generation-tagged Free Talk/Wake Word requests with acknowledgement and
  rollback, avatar playback envelopes, input phases, end-to-end turn timing,
  and an immutable queue of agent-result announcements. Push To Talk and
  semantic-memory writes report their unsupported state instead of pretending
  to succeed.
- Replaced the dashboard-style web UI with a command-frame shell: compact
  destination and context rails, task-focused Control Center, Agents, Personas,
  Memory, Settings, Status, and Setup views, clearer runtime status, responsive
  layouts, and improved labels, contrast, focus, and live-region semantics.
- The bundled butler now uses a local Canvas 2D frame renderer backed by
  `runtime_512_v1` WebP frames for expression, gaze, blinking, mouth shapes,
  materialization, and glitch states. Scene-load generations prevent stale
  asynchronous loads from replacing the active avatar.
- Startup doctor checks the external frontend checkout, launchers, virtualenv,
  and configured ports in brain mode without installing, downloading, or
  launching anything.
- Added configurable Ollama residency windows (`LLM_KEEP_ALIVE` and
  `INTENT_KEEP_ALIVE`) so brain mode can trade warm latency against VRAM.

### Fixed

- Agent status questions such as "any update on the agent?" now read live job
  state instead of creating another delegated job, and completion narration can
  no longer recursively spawn work.
- Spoken cancellation accepts safe polite/corrective forms and common STT
  aliases (`codecs`, `cloud code`, `clawed code`, `claud code`) without treating
  unrelated phrases such as "stop the meeting" as agent cancellation.
- Named-agent requests and delegation markers prefer the backend the user
  actually named; placeholder markers such as `TASK`, `<task>`, and "the task"
  are rejected rather than launching junk jobs.
- Slow agent cancellation can no longer hold the brain turn lock indefinitely;
  the user receives a bounded status response while process termination
  continues in the background.
- Concurrent completed-agent announcements are queued and narrated exactly once
  instead of overwriting one another, and the regular voice path emits one
  aggregate all-agents-completed event when the active set becomes empty.
- Brain-mode audio controls fail closed and roll back visibly when the external
  frontend cannot acknowledge them; announcement speech is detached from stale
  microphone-turn identity so speculative TTS does not discard its audio.
- Wake-word mode requires consecutive positive detector frames before opening
  the microphone, reducing isolated false activations.

### Changed

- Refactored intent routing into deterministic and classifier stages while
  preserving tier order; classifier timeouts, malformed output, and leaked
  examples now degrade safely to chat.
- Split the vendored Pipecat README into `docs/README.pipecat.md`, reworked the
  root README around Remote Agent Protocol, and moved loose plans, models,
  wake-word assets, and launchers under their owning `docs/`, package, and
  `scripts/` directories.
- Started standalone project history while retaining `upstream` and the vendored
  `src/pipecat` tree for explicit framework synchronization.

### Removed

- Dropped unused Pipecat/Daily.co project boilerplate (`codecov.yml`,
  `SECURITY.md`, `MANIFEST.in`, `.readthedocs.yaml`). Pipecat contribution
  guidance now lives under `src/pipecat/`.

## [1.12.0] - 2026-07-12

### Changed

- The selected tool user is now an actual default rather than an exclusive
  route: natural one-turn addressing can target Hermes, Code Puppy, Codex, or
  Claude Code without changing that default. Voice commands can list agents,
  report the default, or deliberately change and persist it, and the Agents
  roster labels the current default.
- The animated companion avatar is now a **scanline retro holographic
  butler**: a stylized male bust with swept-back hair, a curled mustache,
  an animated diagnostic monocle, curved expressive brows, shaped lips,
  a bow tie, lapels, and jacket shoulders, rendered as a slightly
  unstable cyan hologram. Every surface carries CRT transmission
  scanlines, and a structured glitch scheduler produces micro-flickers,
  horizontal tears (shader band displacement), channel splits
  (violet/magenta echoes), transmission dropouts, point scatters,
  monocle desyncs, data fragments, and a boot-up reconstruction sweep --
  paced by assistant state (calm while speaking, stormy on error, near
  silent while sleeping) and disabled down to flicker under reduced
  motion. States now keep the figure cyan and move restrained accents
  instead of recoloring the whole avatar. The metadata now selects the richer
  `procedural-visage` fallback; conventional GLTF/procedural rigs remain
  supported by the shared avatar loader.
- Avatar expressions expanded (happy, excited, sad, angry, calm,
  skeptical, listening, sleeping) over a richer target schema (brow
  arch/asymmetry, eye squint, pupil scale, mouth roundness/asymmetry,
  monocle and glow/glitch biases). The avatar state controller adds
  `disconnected` (UI connection lost), `transcribing`, `warning`, and
  `passive` resolution, and persona profiles gain hologram tuning
  (glitch intensity, monocle activity, scanline intensity, colors).
- Avatar lip-sync's synthetic fallback is now phrase-like (syllable
  pulses, consonant closures, pauses) instead of a bare sinusoid, and
  real envelope data drives extra articulation channels (roundness,
  closure, asymmetry). Quality tiers expose visage-specific parameters
  (mote counts, glitch band limits, fragment/scatter gates).
- `window.remoteAgentAvatar` gains a development `debug` surface
  (`setState`, `setEmotion`, `setSpeaking`, `setAudioLevel`,
  `setLookTarget`, `triggerGlitch`, `setGlitchesEnabled`,
  `setReducedMotion`, `reset`, `getDiagnostics`).

### Fixed

- Agent prompts now lead with the actual task so first-block prompt hooks cannot
  discard it; spoken job-cancellation commands stop active bridge jobs locally
  instead of queuing another agent task.
- Persona and avatar style requests such as "answer angrily" stay in chat rather
  than being misrouted to a tool agent.
- One-time multimodal constraints such as "don't change code" are no longer
  persisted as durable semantic preferences.
- The avatar audio envelope stream (`/api/avatar-audio`) crashed with
  "Illegal invocation" when scheduling a reconnect in real browsers
  (bare `setTimeout` reference invoked as a method); reconnect backoff
  now works.

## [1.11.0] - 2026-07-11

### Added

- The main page now shows a live VRAM stat (used / total, GPU utilization)
  via `nvidia-smi` when an NVIDIA GPU is present, in the topbar and the
  detailed status dashboard.
- POST `/api/action` now requires a per-launch session token in a custom
  header. Without it, any webpage open in the same browser could have
  silently dispatched or approved a real delegated agent task -- the
  server had no auth of its own, and a "simple request" (`Content-Type:
  text/plain`) skips the CORS preflight a browser would otherwise block it
  with.
- The Agents panel now keeps a rolling history of resolved confirmations
  (approved/denied), including *why* each one was held -- previously that
  reasoning only existed on the live pending banner and vanished the
  moment you answered it.
- Added availability/version status checks for the Hermes and Code Puppy
  CLIs alongside the existing Codex/Claude Code checks (auth state is
  intentionally not probed for these two -- see cli_agents.py).

### Removed

- Deleted the legacy Tkinter desktop UI (`gui.py` and its five exclusive
  support modules, ~3,000 lines). It had no process-lifecycle protection
  of its own, hadn't been touched since the web control center replaced
  it, and nothing in the app referenced it anymore.

### Fixed

- Fixed an inconsistent `escapeHtml()` gap in the agent-backend status
  chips (values were server-controlled, so not exploitable, but
  inconsistent with the rest of the file).
- Hardened a vendored-tooling script (`scripts/deprecations/
  generate_removals.py`) against the same subprocess decode crash fixed
  elsewhere this cycle.

## [1.10.1] - 2026-07-11

### Fixed

- Running the test suite no longer pollutes the real runtime log
  (`data/jess_runtime.log`) with synthetic test-fixture noise. Importing the
  GUI/terminal entry points from a test file (not even running them)
  silently redirected all app logging into the real log for the rest of
  that test run, so bursts of rapid mock-agent activity and deliberately
  triggered failures ended up interleaved with real conversation history --
  reading as the app "piling answers on top of each other" when reviewed
  afterward. Tests now log to a separate `data/test_runtime.log` instead.

## [1.10.0] - 2026-07-11

### Added

- The web Control Center now includes an optional, local-first animated butler
  companion with listening, thinking, speaking, agent-work, completion, and
  error states; natural blinking, gaze, restrained idle motion, and facial
  expressions; amplitude-driven lip-sync for every TTS backend including
  Coqui; persisted quality and motion controls; safe GLB/GLTF loading; and an
  accessible static fallback when Three.js, WebGL, or a model is unavailable.
- Closing the console window (the documented way to quit -- "Close the
  window to quit") now shuts everything down cleanly instead of Windows
  force-killing the process a few seconds later. That force-kill used to
  skip the app's own cleanup entirely, leaving the voice session, any
  delegated agent subprocesses, and the Voicebox server running invisibly
  in the background until the next launch reaped them.
- The GUI and terminal entry points no longer duplicate their startup/
  shutdown logic; `python -m remote_agent_protocol` now delegates to a
  single canonical launcher.

### Fixed

- Coding-agent CLI status checks (Codex, Claude Code) no longer crash a
  background thread with `UnicodeDecodeError` when the CLI's own output
  contains a character outside the OS locale codec -- decoding is now
  pinned to UTF-8, which also fixed the same latent risk in Ollama
  model-unload and process-identity checks.

## [1.9.0] - 2026-07-11

### Added

- The app now refuses to start a second instance instead of silently running
  two side by side (or worse, the second launch killing the first, healthy
  one). A launch that loses the race prints "Remote Agent Protocol is
  already running." and exits immediately, leaving the running instance
  untouched.

## [1.8.2] - 2026-07-10

### Fixed

- Two delegated turns to the same Hermes-family agent no longer run
  concurrently. Hermes resumes one shared on-disk session per agent name, so
  overlapping turns could both touch it at once and a job could "complete"
  with a different, unrelated job's answer instead of its own. A later turn
  for the same agent now queues (shown as waiting) until the current one
  fully finishes.

## [1.8.1] - 2026-07-10

### Fixed

- The persona no longer refers to every delegated tool agent as "Hermes" --
  the gender/name note in the runtime system prompt is now only added when
  the active tool agent actually is a Hermes variant.
- The Codex tool user no longer fails immediately with "the system cannot
  find the file specified": npm-installed `.CMD` shims are now resolved to
  their real executable path before launch (Windows only launches bare
  commands as `.EXE` automatically, never `.CMD`/`.BAT`).
- The Claude Code tool user no longer hangs for the full job timeout and
  fails: headless dispatch now skips the interactive tool-permission prompt,
  which previously blocked forever with no TTY to answer it.

## [1.8.0] - 2026-07-10

### Added

- `python -m remote_agent_protocol.doctor` runs read-only startup checks --
  Python version, Ollama reachability and whether the configured chat/intent
  models are actually registered, the TTS backend, STT/TTS/wake-word package
  availability, configured audio device indices, and each agent backend's
  executable -- before you ever open the GUI.
- The web control center has a global command palette (`Ctrl+K` / `Meta+K`)
  for jumping to any panel, running runtime actions (mute, new chat, refresh
  memory, export diagnostics, start Ollama, free VRAM), or opening a persona,
  agent job, or memory row by search.
- Added status checks for the Codex and Claude Code CLIs (availability,
  version, and whether each appears authenticated).

### Changed

- The distributable wheel now includes the `remote_agent_protocol` package
  and the web UI's static assets, not just the vendored Pipecat framework;
  CI installs the `kokoro` extra and measures app coverage alongside it.

### Fixed

- Rebuilding a session no longer reissues a job ID a still-visible row in the
  Agents panel already holds.
- "Clear finished" in the Agents panel now actually deletes the persisted
  job history from disk, instead of only hiding it until the next restart.
- Fixed a set of circular symlinks in the shared Claude Code skill
  directories that silently broke skill loading from every tool integration
  except the one location the loop happened to resolve through.

## [1.7.0] - 2026-07-09

### Added

- Added a full web Agents screen with live job history, current move summaries,
  raw output inspection, backend status, and editable agent prompt templates.
- Added Coqui as an optional local TTS backend, including web controls for
  provider, model, speaker, language, and device selection.
- Added richer web runtime controls for personas, voice/model selection, wake
  behavior, memory refresh, diagnostics, Ollama/VRAM status, chat restart, and
  session reboot.

### Changed

- The application now cleans up web threads, owned Voicebox processes, PID locks,
  and loaded Ollama models more consistently when stopping or rebooting.
- Wake-word mode now reports clearer UI phases and a short follow-up window after
  the assistant speaks.

### Fixed

- Agent results no longer relay system prompts, previous conversation text,
  status-protocol guidance, or CLI startup/update banners as user-facing answers.
- Product and shopping research that is misclassified as file/app work now routes
  to the research agent instead of Code Puppy.
- Previously persisted injected agent-result memory is stripped before it is
  loaded back into the assistant context.

## [1.6.0] - 2026-07-08

### Added

- `python -m remote_agent_protocol` now opens a local web control center with
  the operational graphite UI, dense status panels, memory/setup views, live
  agent state, and the same `VoiceSession` backend.
- The shared prompt composer can bundle held voice, typed notes, links, images,
  and files into one reviewed LLM turn, with context-aware draft holding and
  optional direct delegation.
- Voice mode is now persisted and switchable between Free Talk, Wake Word, and
  Push To Talk; push-to-talk gates microphone input without rebuilding the
  pipeline.
- Local wake models under `wake_word/wake_models` are discovered automatically,
  mapped to personas, and loaded lazily only when wake mode is active.

### Changed

- VAD sensitivity is now configurable from `.env`, and the default start window
  is shorter so low-gain microphones can begin turns reliably.
- The Tk interface remains available as a fallback/reference shell, while the
  default launcher uses the web UI.

### Fixed

- Web status polling now uses cached session state instead of repeatedly
  exporting the full voice snapshot.
- Web sends now wait for the backend transcript event, avoiding duplicate user
  rows while a prompt is in flight.

## [1.5.1] - 2026-07-08

### Fixed

- Code Puppy delegations now quick-resume the latest session scoped to the
  working directory's Git root and branch, so follow-up jobs retain context.
- Hermes delegations now use single-query sessions; the bridge captures each
  backend's session ID and resumes it for follow-up jobs while leaving progress
  output visible to the host.
- Agent timeouts now measure consecutive silence instead of total wall-clock
  runtime, so active multi-step installs are not killed at the five-minute mark.
- Markerless replies such as "I am having code-puppy update..." now trigger the
  existing confirmation guard instead of claiming work that was never launched.

## [1.5.0] - 2026-07-07

### Added

- The conversation now shows a live feed of what a delegated agent is doing --
  each progress step ("code-puppy: checking for an open Command Prompt window")
  streams in as a dim line between the "task started" and "task done" markers,
  so a long job reads as a running narration instead of a silent wait. Raw
  stdout still lives in the Agents panel; only the distilled per-step action is
  surfaced in the conversation.

### Fixed

- A context-dependent follow-up question ("what is it supposed to do", "how does
  that work") is no longer turned into a bogus task. The intent classifier only
  sees the single utterance, so it used to guess at the pronoun and invent a
  task about a program literally named "it". When an ungrounded classifier
  verdict comes from a bare pronoun like that, the turn is now handed back to
  the assistant, which has the conversation (and staged agent results) to
  resolve what "it" refers to.

## [1.4.5] - 2026-07-07

### Fixed

- Agent follow-up questions are now relayed with context and only when the
  agent actually asked one. Before, any question mark in a coding agent's
  streamed reasoning (e.g. "Are you running cmd.exe?") was spoken verbatim in
  the assistant's voice, as if it were asking out of nowhere -- so the user
  couldn't tell what was being asked, and their confused reply got misrouted
  into brand-new tasks. Now only an explicitly marked question, or one the
  agent ends on, counts, and it is spoken as "Agent 'X' needs your input: ...".
  A finished job otherwise relays its result.

## [1.4.4] - 2026-07-07

### Changed

- The intent classifier's context is now capped, so it reserves far less VRAM
  and stays resident beside the voice model instead of being reloaded (and
  timing out) every turn. This lets a genuinely capable classifier co-reside
  with a 12B voice model on a 16GB GPU.
- Default classifier is now `qwen2.5:3b` (`ollama pull qwen2.5:3b`), which routes
  at 81% on the voice_probe corpus -- far better than the tiny `llama3.2:1b`
  (~49%) -- while loading at ~2.3GB, so it fits beside the 12B voice with room to
  spare. So a 16GB box can now run 12B voice smarts *and* solid routing at once.
  (The 92% `gemma-e4b-aggressive` is still too large to pair with a 12B voice;
  use it with the small-voice "Snappy" preset -- see `env.example`.)

## [1.4.3] - 2026-07-07

### Fixed

- The intent classifier no longer times out on every turn. Pairing the 5GB
  `gemma-e4b-aggressive` classifier with a 12B voice model overflowed a 16GB
  GPU: their combined loaded footprint didn't fit, so Ollama reloaded a model
  each turn and the classifier hit its timeout every time -- indirect requests
  silently fell back to chat, so the assistant appeared to restate the request
  instead of dispatching it and relaying the agent's answer. The default
  classifier is `llama3.2:1b` again, which co-resides with a 12B voice model.
- `env.example` presets now spell out the VRAM constraint: on 16GB you can pair
  a 12B voice model with the tiny classifier, or a small voice model with the
  accurate `gemma-e4b-aggressive` classifier, but not both large at once.

## [1.4.2] - 2026-07-07

### Fixed

- A single request no longer triggers the agent twice or loops the
  confirmation prompt. When the deterministic router had already dispatched or
  held a task for the turn, the assistant's own acknowledgement could carry a
  delegation marker that fired a second job -- or, for a held task, re-asked
  for confirmation on every reply in an endless loop. Delegation markers are
  now ignored on turns that are merely acknowledging or confirming an
  already-handled task, so one request maps to at most one delegation.

## [1.4.1] - 2026-07-07

### Changed

- Default voice model is now `gemma-12b-huihui` -- a 6.9GB abliterated 12B that
  replies in ~710ms and, unlike the 12GB Q8 build, stays resident alongside the
  intent classifier instead of evicting it. `gemma-e4b-max` remains the
  low-latency "snappy" option (see the preset block in `env.example`).
- Default intent classifier is now `gemma-e4b-aggressive` (was `llama3.2:1b`),
  with the per-turn budget raised to 3s. Benchmarked at 92% routing accuracy
  versus ~49% for the old default, which invented tasks from ordinary chat.
- `env.example` documents the Snappy and Quality model presets with their
  measured latency and VRAM footprint.

## [1.4.0] - 2026-07-06

### Added

- A text-driven test harness (`voice_probe`) for the routing / delegation /
  confirmation mediator. It feeds a deliberate corpus of ~130 prompts through
  the exact brain the voice path uses, scores each decision (chat / dispatch /
  confirm) against a grounded expectation, classifies every failure, and writes
  JSON, Markdown, and HTML reports. Run it with
  `python -m voice_probe run --classifier {stub|live|off}`.
- The harness can benchmark any local Ollama model as the intent classifier
  (`--model <tag> --timeout <secs>`), reporting pass rate and latency so a
  classifier can be chosen on evidence rather than guesswork.

### Changed

- The intent classifier now disables the model's hidden "thinking" pass. Some
  local models spent their whole output budget reasoning and returned nothing,
  which silently degraded every routed turn to plain chat; thinking-capable
  models now work as the classifier.

### Fixed

- The confirmation gate for destructive actions now matches whole words (with
  common inflections) instead of loose substrings. Data-loss and system
  commands that previously slipped through unconfirmed -- "empty the recycle
  bin", "kill the process", "disable the firewall", `rm` -- now correctly ask
  first, while lookalikes ("installer", "dropbox", "a new skill") no longer
  trigger a spurious confirmation.
- Asking how to do something destructive ("search the web for how to delete an
  account") is now treated as the read-only lookup it is, instead of being held
  for confirmation.

## [1.3.1] - 2026-07-06

### Fixed

- The Agents panel's "Last completed" milestone now advances on every step
  instead of freezing after the first one, and falls back to the final summary
  when a backend never reports a milestone at all.
- Delegated agents that exit by asking for permission now create a real
  confirmation. Approval relaunches the task with the original working
  directory, and repeated confirmation loops stop after two retries by default.
- Spoken completion announcements now relay the agent's actual answer instead
  of its short internal label. Delegated agents are told to keep spoken results
  brief so the useful answer is heard in one pass.

## [1.3.0] - 2026-07-06

### Added

- Multi-model wake-word persona routing discovers installed openwakeword
  models, selects the highest-confidence trigger, and applies persona/voice
  settings before releasing command audio to STT.
- A loopback-only, versioned lifecycle WebSocket at
  `ws://127.0.0.1:8765/events` broadcasts allowlisted agent metadata to local
  dashboards without exposing raw output or backpressuring voice.

### Changed

- Directly addressed agent commands now route deterministically. Delegated
  prompts include bounded untrusted conversation context, and rapid corrections
  cancel-and-replace the newest pending or active task without overlapping
  subprocess launches. Concrete coding tasks prefer Code Puppy when configured.
- Long-term memory now captures facts stated casually -- phrasings with a
  leading filler word ("well, my...") or a contraction ("I've got...") that a
  stricter prefix filter previously dropped.
- Spoken agent status updates (started, still working, finished, cancelled,
  failed) now lead with a short result summary or task label instead of reading
  the full, often long, task sentence back verbatim on every update.

### Fixed

- Delegated conversation context remains private to the agent execution prompt
  instead of leaking into lifecycle events, history, UI labels, or spoken progress.
- Completed delegated tasks now relay their actual result -- both spoken and into
  the assistant's context -- so a follow-up like "what were they?" is answered
  from the result instead of restating the original request.
- Requests that merely contain the word "code" (for example "find my validation
  code in an email") no longer get misrouted to the coding agent.
- The Agents panel live-output pane refreshes while a job runs and surfaces the
  final result on completion, so a long-running task no longer appears frozen.
- The Agents panel no longer crashes when it renders legacy task-history rows
  that predate status tracking (their null state/action previously killed the
  GUI event loop).
- Injected agent status speech (task started, still working, finished, handoff)
  now appears in the on-screen transcript. It previously bypassed the LLM text
  path, so later-stage updates were spoken aloud but never shown.
- Whisper's stock silence-hallucinations ("thank you", "thanks for watching",
  a bare "you", etc.) are dropped when they are the entire utterance, so they no
  longer trigger a spurious reply or get parsed as a command.
- An ungrounded read-only lookup the classifier invents with no connection to
  what was said (the small local model regurgitating its weather few-shot
  example is the classic case) is now discarded silently instead of prompting
  you to confirm a task you never asked for. Ungrounded *mutating* tasks still
  ask first, since a state change is worth one question.
## [1.2.0] - 2026-07-05

### Added

- Tiered intent routing keeps explicit commands, acknowledgments, and keyword
  matches on a zero-model-call path, using the resident `llama3.2:1b` model
  only for ambiguous requests with a 1.5-second fallback budget.
- Markerless agent-promise detection prevents claimed-but-unsent work from
  disappearing as an ordinary chat reply.
- Vague capability references ("there's a package that does X, I forgot the
  name, make sure we have it") are detected deterministically and shipped to
  the agent verbatim as an identify-then-install task held for spoken
  confirmation, instead of being rewritten into a generic action prompt.
- Agent scope guardrails: delegated jobs run in a neutral sandbox directory
  (`data/agent_workspace/`) instead of inheriting this repository as their
  working directory, every task carries a scope preamble telling the agent its
  cwd is not the subject of the task, and each job is checked afterwards for
  silent modifications to this application's own working tree -- flagged in
  the job history and announced out loud.

### Changed

- `env.example` now documents only Remote Agent Protocol settings, with every
  optional override disabled by default; `OLLAMA_HOST` consistently configures
  chat, memory, intent routing, model discovery, and health checks.

### Fixed

- Capability audits such as checking for missing skills now route
  deterministically in command and question form; classifier warmup gets a
  cold-start budget without increasing live-turn latency.
- Markerless promises now create a real pending confirmation instead of asking
  the LLM to correct itself, and background-task failures are logged rather
  than silently discarded.
- Agent CLIs that echo status-protocol examples or print terminal rate-limit
  errors no longer report false successful completion.
- Runtime logs and persisted agent jobs now carry full ISO timestamps, and
  silent agent subprocesses fail after five minutes instead of running forever.
- Provider quota/rate/capacity failures are classified from streaming output;
  fatal quota exhaustion is announced immediately and supports spoken OpenAI
  model switching plus an explicit one-shot retry for CodePuppy and Hermes.
- "Install" (not just "uninstall") is treated as a destructive task word, so a
  spoken request that ends up running `pip install` from a third-party source
  now holds for confirmation like any other system-mutating action.

## [1.1.0] - 2026-07-04

Project renamed to **remote-agent-protocol** (the desktop assistant persona is
still Jess) and restructured into a production-style layout.

### Changed

- Application package renamed `jess/` → `remote_agent_protocol/`; entry points
  are now `python -m remote_agent_protocol` (GUI) and
  `python -m remote_agent_protocol.terminal`.
- All runtime state moved into a gitignored `data/` directory
  (`jess_memory.json`, `jess_app_state.json`, `jess_agent_history.json`,
  `jess_qdrant/`, `persona_overrides.json`, `jess_runtime.log`, diagnostics
  bundles); existing files were migrated in place.
- Root decluttered: framework changelog → `docs/CHANGELOG.pipecat.md`,
  community-integrations guide → `docs/`, `pipecat.png` → `docs/assets/`,
  `persona_overrides.example.json` → `config/`,
  `docs/jess-voice-hub.md` → `docs/architecture.md`,
  `tests/test_jess_dashboard.py` → `tests/test_dashboard.py`.
- In-app product branding ("Remote Agent Protocol" window title and
  diagnostics header) follows the new name via `APP_NAME`.

## [1.0.0] - 2026-07-04

First versioned release as a standalone repository.

### Added

- `jess/` application package: the desktop control panel (`python -m jess`),
  terminal mode (`python -m jess.terminal`), voice session, agent bridge,
  wake-word gate, personas, transcript + semantic memory, diagnostics, and
  configuration, all previously loose top-level modules.
- `AgentBridge.shutdown()`: stops and reaps every live agent subprocess before
  the event loop closes. `VoiceSession.run()` now calls it on exit, fixing the
  "Exception ignored in BaseSubprocessTransport.__del__ / I/O operation on
  closed pipe" crash printed at exit on Windows when an agent job was still
  running.
- Project staples: `VERSION`, this changelog, `jess.__version__`.

### Changed

- Entry points: `gui.py` → `python -m jess` (or `start_gui.bat`);
  `demo_local.py` → `python -m jess.terminal` (or `start_terminal.bat`, which
  replaces `start_demo.bat`); `list_audio_devices.py` →
  `scripts/list_audio_devices.py`; `MODELS.md` → `docs/MODELS.md`.
- Configuration, state files (`jess_memory.json`, `jess_app_state.json`,
  `jess_agent_history.json`, `jess_qdrant/`), the runtime log, `.env`, and
  `persona_overrides.json` are now resolved relative to the repository root,
  so the app works from any working directory.
- Pipecat's framework changelog moved to `CHANGELOG.pipecat.md` (towncrier and
  release tooling updated accordingly).

### Removed

- Unused `AGENT_QUESTION_PROMPT` template (agent follow-up questions are spoken
  directly by the bridge; the memory-strip prefix remains so old transcripts
  still clean up).
