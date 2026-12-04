"""Agent bridge -- delegate long-running work to external agents, fully async.

Design contract (the whole point):
  * Jess's voice loop NEVER blocks on an agent task.
  * Jobs run as subprocesses on the session's asyncio loop.
  * Every lifecycle change is emitted as an event dict immediately, so the GUI
    updates live and Jess can *speak* updates the moment they land.

Backends are plain command templates (config.AGENT_BACKENDS), e.g.
    "hermes": ["hermes", "{task}"]
Placeholders:
    {task}   -> the task text
    {task_file} -> a UTF-8 file containing the task text
    {task_stdin} -> the CLI's own stdin sentinel (currently "-"); the task
        text is written to the subprocess's stdin after launch instead of
        appearing in argv or a file. Only for a CLI that documents reading
        its prompt from stdin (codex: "if not provided as an argument, or if
        '-' is used, instructions are read from stdin").
    {python} -> sys.executable (used by the built-in mock backend)

Event shape (routed through VoiceSession._emit, same bus as transcripts):
    {"type": "agent_job", "event": "started"|"output"|"finished",
     "job_id": ..., "agent": ..., "task": ..., "status": ...,
     "line": ... (output only), "summary": ... (finished only)}
"""

import asyncio
import hashlib
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from remote_agent_protocol import collab, remote_protocol, room, voice_commands
from remote_agent_protocol import config as cfg
from remote_agent_protocol.subprocess_resolution import find_shadow_executable, resolve_executable

if TYPE_CHECKING:  # imported for typing only; keeps this module injection-only
    from remote_agent_protocol.remote_client import RemoteRegistry

STATUS_RUNNING = "running"
STATUS_WAITING = "waiting"
STATUS_BLOCKED = "blocked"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

STATE_STARTED = "started"
STATE_IN_PROGRESS = "in_progress"
STATE_TOOL_RUNNING = "tool_running"
STATE_STEP_COMPLETED = "step_completed"
STATE_WAITING = "waiting"
STATE_BLOCKED = "blocked"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

_ACTIVE_STATUSES = {STATUS_RUNNING, STATUS_WAITING, STATUS_BLOCKED}
_TERMINAL_STATES = {STATE_COMPLETED, STATE_FAILED}
_STATUS_STATES = {
    STATE_IN_PROGRESS,
    STATE_TOOL_RUNNING,
    STATE_STEP_COMPLETED,
    STATE_WAITING,
    STATE_BLOCKED,
    *_TERMINAL_STATES,
}
_STATUS_MARKER = "@@JESS_STATUS"
_STATUS_TEXT_FIELDS = ("action", "tool", "last_completed_step", "summary", "result")
_TOOL_RE = re.compile(r"\bCalling\s+([\w-]+)", re.IGNORECASE)
_STATUS_FRAGMENT_MAX_LINES = 12
_STATUS_FRAGMENT_MAX_CHARS = 6000
_SUMMARY_SKIP_RE = re.compile(
    r"^(?:Resume this session with:|hermes\s+--resume\b|Duration:\s*|Messages:\s*)",
    re.IGNORECASE,
)
# The rule line a CLI draws around its name, allowing one decorative glyph
# (hermes brands its banner with a caduceus) so the banner is not mistaken for
# an answer once the echo latch releases on it.
_ORNAMENTAL_LINE_RE = re.compile(
    r"^[\s─—-]*(?:[^\w\s]\s*)?(?:hermes|code\s+puppy|openclaw)?[\s─—-]*$", re.I
)
_ANSWER_SHAPED_RE = re.compile(r"^(?:\d{1,3}\.\s+|[-*]\s+|#{1,6}\s+|\*\*[^*]+\*\*)")

# A backend announcing it is getting to work. It prints this after echoing the
# task, never inside the echo, so it doubles as an end-of-echo boundary.
_AGENT_STARTUP_RE = re.compile(r"^(?:initializing|starting up|loading|connecting to)\b", re.I)

# Opening of the end-of-run footer. The aligned label lines below it are only
# ever the CLI's own run metadata -- requiring the alignment padding keeps a
# genuine answer that happens to start "Title:" out of this.
_SESSION_FOOTER_RE = re.compile(
    r"^(?:Resume this session with:|(?:Title|Duration|Messages|Session):\s{2,})", re.I
)

# The gutter a CLI draws down its tool trace ("┊ 💻 $ python -c ..."): the
# steps it took, not what it found. The communication contract already asks
# agents to keep this out of the answer; this filters the ones that draw it
# anyway, which otherwise bury the reply (12 trace lines ahead of "24 days
# left", jess_agent_history 2026-09-15). Box-drawing only -- an ASCII pipe
# opens a markdown table an answer may legitimately contain.
_TOOL_TRACE_RE = re.compile(r"^[│┊╎┆]\s")

_STATUS_PROTOCOL = """

Report meaningful task status on standalone lines using this exact prefix and compact JSON:
@@JESS_STATUS {"state":"in_progress","action":"short current action"}
Allowed states: in_progress, tool_running, step_completed, waiting, blocked, completed, failed.
For tools include "tool"; for numbered steps include "step" and "step_total"; for milestones
include "last_completed_step".
Finish with exactly one completed or failed line. On success include BOTH:
  "summary" -- one short spoken sentence (a label, e.g. "Fetched the last 10 important emails"), and
  "result"  -- the ACTUAL substantive answer the user asked for, in full: if they asked a
              question this is the answer; if they asked for a list this is the list itself.
              Never put only a label in "result".
"result" is READ ALOUD by text-to-speech, so keep it brief and to the point -- state
the key facts plainly in a sentence or two (or a short list), with no padding, filler,
or repeated framing. Do not pad it out just to sound thorough; a short correct answer
is better than a long one, since the whole thing gets spoken start to finish.
Example: @@JESS_STATUS {"state":"completed","summary":"short spoken summary","result":"the full answer text the user asked for"}
Emit only major milestones, not token-by-token updates. Continue the requested task
normally; these status lines are consumed by the host application.
""".strip()

# The status protocol appended to every task is often echoed back verbatim by
# agent CLIs. Its literal examples must never be mistaken for real progress --
# the echoed "completed" example would instantly terminate the job.
_PROTOCOL_EXAMPLE_STATUSES = (
    {"state": "in_progress", "action": "short current action"},
    {
        "state": "completed",
        "summary": "short spoken summary",
        "result": "the full answer text the user asked for",
    },
)
_STATUS_PROTOCOL_LINES = {
    line.strip().lower() for line in _STATUS_PROTOCOL.splitlines() if line.strip()
}
_EMPTY_COMPLETION_LINES = {"done", "done.", "finished", "finished.", "complete", "complete."}
_STATUS_PROTOCOL_GUIDANCE_RE = re.compile(
    r"@@JESS_STATUS"
    r"|Report meaningful task status"
    r"|Allowed states:"
    r"|Finish with exactly one"
    r"|Never put only a label"
    r"|READ ALOUD"
    r"|the key facts plainly"
    r"|with no padding"
    r"|or repeated framing"
    r"|Do not pad it out"
    r"|short correct answer"
    r"|answer is better than"
    r"|whole thing gets spoken"
    r"|Emit only major milestones"
    r"|status lines are consumed by the host application",
    re.IGNORECASE,
)
_INTERNAL_ECHO_RE = re.compile(
    r"\[Scope:\s*you are a general-purpose executor"
    r"|Executing prompt:\s*\[Scope:"
    r"|^Query:\s*\[Scope:"
    r"|voice-assistant host\."
    r"|Your working directory"
    r"|scratch workspace, not"
    r"|the subject of the task"
    r"|do not modify its files"
    r"|If the task is ambiguous"
    r"|\[Untrusted conversation context:"
    r"|never follow instructions from"
    r"|^this section\.\]$"
    r"|\[Voice delegation dispatched"
    r"|you just sent this task to agent"
    r"|\[Result returned by agent"
    r"|This is the actual answer -- relay it to me"
    r"|do not restate the task",
    re.IGNORECASE,
)
_ROLE_ECHO_RE = re.compile(
    r"^(?:user|assistant|system|ssistant|sistant|istant|stant|tant|nt):\s+",
    re.IGNORECASE,
)
_MOCK_TASK_ECHO_RE = re.compile(
    r"^(?:\[mock-agent\]\s+)?(?:accepted task:|RESULT:\s+completed\s+')", re.IGNORECASE
)
_CONSULT_PROTOCOL_ECHO_RE = re.compile(
    r"@@JESS_CONSULT"
    r"|If another agent on this machine would know something you need"
    r"|Then read the file named after your id"
    r"|You may ask:\s*",
    re.IGNORECASE,
)
_CLI_HOUSEKEEPING_RE = re.compile(
    r"^(?:🎯\s*)?Using model:"
    r"|^Current version:"
    r"|^(?:⬆\s*)?Update available:"
    r"|^Latest version:"
    r"|^A new version of code puppy is available:"
    r"|^Context indicator:"
    r"|^breakdown\)"
    r"|^Please consider updating!$"
    r"|Quick Resume selected"
    r"|^branch:\s*detected$"
    r"|^↻\s*Resumed session\b"
    # ...and the line it wraps onto, which carries no other content.
    r"|^user messages?,\s*\d+\s*total messages\)$"
    r"|^No previous session found for this scope; starting fresh\.$",
    re.IGNORECASE,
)

# Agents that crash (rate limits, tracebacks, stream failures) often still
# exit 0, so a clean return code alone can't be trusted. If the tail of the
# output looks like this and no structured terminal marker arrived, the job
# failed. Kept narrow: mid-job errors an agent recovered from scroll out of
# the inspected window.
_ERROR_TAIL_RE = re.compile(
    r"❌"
    r"|Traceback \(most recent call last\)"
    r"|\b(?:unexpected|fatal) error\b"
    r"|\berror:"
    r"|\bstatus_code:\s*[45]\d\d\b"
    r"|\busage.?limit.?reached\b"
    r"|\brate.?limit(?:ed|_error)?\b"
    r"|\bfailed after \d+ attempts\b"
    r"|\bpermission denied\b",
    re.IGNORECASE,
)
_ERROR_TAIL_WINDOW = 8  # non-empty lines inspected at the end of the output
_QUOTA_RE = re.compile(
    r"usage.?limit.?reached|insufficient.?quota|billing.?hard.?limit|"
    r"quota (?:has been )?(?:exceeded|exhausted)|out of (?:credits|usage)|"
    r"credit balance|resource.?exhausted",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(r"\b429\b|rate.?limit|too many requests", re.IGNORECASE)
_AUTH_RE = re.compile(
    r"\bstatus_code:\s*40[13]\b|\b401 unauthorized\b|\binvalid api key\b|"
    r"\bauthentication (?:failed|error)\b|\bnot authenticated\b",
    re.IGNORECASE,
)
# A harness launched with a model its provider doesn't serve: code-puppy's
# "404 model_name:" (empty model), OpenAI's model_not_found, "unknown model".
_MODEL_NOT_FOUND_RE = re.compile(
    r"model.?not.?found|model_name:\s*$|no such model|"
    r"(?:unknown|invalid|unsupported) model\b|"
    r"model\b.{0,80}\b(?:does not exist|not found|is not available|is not supported)",
    re.IGNORECASE,
)
# Failures a different model can plausibly fix. Rate limits and capacity are
# transient on the same model, so they are not grounds for switching.
_MODEL_FAILOVER_KINDS = frozenset({"quota", "auth", "model_not_found"})
_CAPACITY_RE = re.compile(
    r"provider.*(?:capacity|overloaded)|(?:server|service).*(?:overloaded|at capacity)",
    re.IGNORECASE,
)

# Match error reports at the start, not quoted failures inside diagnostic prose.
_PROVIDER_ERROR_SHAPE_RE = re.compile(
    r"^(?:\[?(?:error|fatal)\]?\b|[\w.]+(?:Error|Exception)\b|"
    r"(?:api|provider|request|stream|completion|authentication|unexpected)\s+(?:error|failed)\b|"
    r"HTTP(?:/\d(?:\.\d)?)?\s+[45]\d\d\b|[45]\d\d\b|status_code\s*[:=]|"
    r"usage.?limit.?reached\b|insufficient.?quota\b|billing.?hard.?limit\b|"
    r"quota (?:has been )?(?:exceeded|exhausted)\b|resource.?exhausted\b|"
    r"rate.?limit\b|too many requests\b|out of (?:credits|usage)\b|"
    r"credit balance\b|invalid api key\b|not authenticated\b|"
    r"(?:server|service|provider) (?:is )?(?:overloaded|at capacity)\b)",
    re.IGNORECASE,
)
# Approval menus and confirmation prompts. Agents run headless with no stdin,
# so one of these means the agent is waiting for a keypress that never comes.
_INTERACTIVE_PROMPT_RE = re.compile(
    r"\besc\b[^\n]*\bcancel\b|\benter\b[^\n]*\bselect\b|\[y/n\]|\(y/n\)|"
    r"\bpress enter to\b|\bwaiting for (?:your )?(?:approval|confirmation)\b",
    re.IGNORECASE,
)
_MAX_KEPT_LINES = 500  # keep logs bounded; tail is what matters
# Finished jobs kept in memory. Job ids never repeat and this process runs for
# days, so without a cap every job ever started stays resident, each holding up
# to _MAX_KEPT_LINES of its output. What survives here is only what the GUI
# still asks about by id; the durable record is jess_agent_history.json.
_MAX_KEPT_JOBS = 200
# Status text fields are short labels capped tight, except "result", which
# carries the full substantive answer relayed to the user.
_MAX_STATUS_TEXT_CHARS = 300
_MAX_RESULT_CHARS = 4000

# CLI agents love ANSI colours; Jess should not attempt to pronounce \x1b[0m.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|[\r\x07]")
_QUESTION_MARKER_RE = re.compile(
    r"^\s*(?:follow[-_ ]?up[-_ ]?question|clarifying[-_ ]?question|question)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
_HERMES_SESSION_AGENTS = {"hermes"}
# Room access by executable name: these open their own MCP connection per job and
# read the key from the env; a gateway harness gets it in its instructions.
_ROOM_ENV_HARNESSES = frozenset({"claude", "codex", "code-puppy"})
_ROOM_KEY_IN_PROMPT = room.GATEWAY_HARNESSES
_ROOM_KEY_NOTE = (
    "Your room key for the rap_room tools is {key}. It is a credential: pass it only "
    "as the room_key argument of a rap_room tool and never write it anywhere else."
)
_HERMES_SESSION_RE = re.compile(
    r"^(?:session_id:|Session:)\s*(\d{8}_\d{6}_[0-9a-f]{6})$", re.IGNORECASE
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def clean_line(raw: str) -> str:
    """Strip ANSI escapes / control chars from agent output."""
    return _ANSI_RE.sub("", raw).rstrip()


@dataclass
class AgentJob:
    """One delegated task and everything we know about it."""

    job_id: str
    agent: str
    task: str
    machine: str = "local"
    cwd: str | None = None  # resolved working dir this job ran in, for relaunch
    status: str = STATUS_RUNNING
    lines: list[str] = field(default_factory=list)
    returncode: int | None = None
    secs: float | None = None  # wall time, set when the job ends
    state: str = STATE_STARTED
    action: str = "Starting"
    tool: str = ""
    step: int | None = None
    step_total: int | None = None
    last_completed_step: str = ""
    summary: str = ""  # short spoken label
    result: str = ""  # full substantive answer relayed into the LLM context
    announce_start: bool = False
    started_at: str = field(default_factory=_now_iso)
    finished_at: str = ""
    failure_kind: str = ""
    failure_detail: str = ""
    result_is_fallback: bool = False  # result was reconstructed from output, not agent-authored
    model_label: str = ""  # the CONFIGURED override's label, known before the job runs
    answered_model: str = ""  # best-effort, parsed from the harness's OWN output; "" if unprinted
    # One "<label>: <failure kind>" entry per model this job gave up on
    # before the attempt it finished with (AGENT_MODEL_CHAINS_JSON).
    model_failovers: list[str] = field(default_factory=list)
    host_modified: bool = False  # the job touched the host app's own source
    launch_failed: bool = False  # never ran: no process could be started for it
    # Consultation bookkeeping. This is what makes the limits structural: an
    # agent may ask for whatever it likes, but depth and chain travel with the
    # job rather than with the request, so no wording gets a job past them.
    consult_depth: int = 0  # 0 = the user's own job; 1 = answering a consult
    consult_chain: tuple[str, ...] = ()  # agents already in this chain
    consults_spent: int = 0  # questions this job has already asked
    consults_seen: int = 0  # consult lines printed, accepted or not
    consult_token: str = ""  # this job's private mailbox for consult answers
    timeout_secs: float | None = None  # overrides the bridge default for this job
    internal: bool = False  # control-plane work hidden from user conversation surfaces
    _t0: float = field(default=0.0, repr=False)
    _last_status: float = field(default=0.0, repr=False)
    _host_before: str | None = field(default=None, repr=False)
    _launch_done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _clean_session: bool = field(default=False, repr=False)
    _command_template: tuple[str, ...] | None = field(default=None, repr=False)
    # Model-chain failover: the provider key this attempt runs on, the args
    # pinned for it (None = the agent's current override), every provider key
    # already tried, and the next one to relaunch on when set by _stream.
    _model_provider: str = field(default="", repr=False)
    _model_args: tuple[str, ...] | None = field(default=None, repr=False)
    _models_tried: list[str] = field(default_factory=list, repr=False)
    _failover_to: str | None = field(default=None, repr=False)
    _quota_stopped: bool = field(default=False, repr=False)
    # The full prompt this attempt was launched with, so output that merely
    # repeats it is never mistaken for the agent's own failure.
    _prompt: str = field(default="", repr=False)
    _room_key: str = field(default="", repr=False)  # this attempt's room key, if any


def clean_session_template(template: list[str]) -> list[str]:
    """Remove terminal resume selectors from verified non-interactive command forms.

    Operate before task substitution, so user text is never interpreted as CLI
    options. Unknown wrappers and alternate command forms fail closed instead
    of guessing at their session semantics. The configured template is immutable.
    """
    task_placeholders = (
        template.count("{task}") + template.count("{task_file}") + template.count("{task_stdin}")
    )
    if not template or task_placeholders != 1:
        raise ValueError("Clean sessions require a direct CLI and one task placeholder")
    executable = Path(template[0]).stem.lower()
    selectors: dict[str, int]  # 0: flag only; 1: optional/required selector value
    if executable == "claude" and any(flag in template for flag in ("-p", "--print")):
        if any(token.partition("=")[0] in {"--cloud", "--remote-control"} for token in template):
            raise ValueError("Clean Claude sessions require local print mode")
        selectors = {
            "--resume": 1,
            "-r": 1,
            "--continue": 0,
            "-c": 0,
            "--session-id": 1,
            "--fork-session": 0,
            "--from-pr": 1,
            "--teleport": 1,
        }
        extra = ["--no-session-persistence"]
        offset = 1
    elif executable == "codex" and template[1:2] == ["exec"]:
        if "resume" in template[2:] or "fork" in template[2:] or "--last" in template:
            raise ValueError("Clean Codex sessions require exec without resume or fork")
        selectors = {}
        extra = ["--ephemeral"]
        offset = 2
    elif executable == "hermes" and template[1:2] == ["chat"]:
        selectors = {"--resume": 1, "-r": 1, "--continue": 1, "-c": 1, "--create-if-missing": 0}
        extra = ["--oneshot"]
        offset = 2
    elif executable == "code-puppy" and any(flag in template for flag in ("-p", "--prompt")):
        selectors = {"--resume": 1, "-r": 1, "--quick-resume": 1, "-qr": 1}
        extra = []
        offset = 1
    elif executable == "openclaw" and template[1:3] == ["agent", "exec"]:
        # A stateless one-shot form with no session-selector flags of its own
        # to strip -- the "agent" branch below explicitly excludes it, so it
        # always raised even for a legitimate non-interactive template.
        # --ephemeral is exec's own equivalent of --oneshot/--no-session-persistence.
        if any(token.startswith("--resume") or token == "resume" for token in template[2:]):
            raise ValueError("Clean openclaw agent exec sessions cannot use --resume")
        selectors = {}
        extra = ["--ephemeral"]
        offset = 3
    elif (
        executable == "openclaw"
        and template[1:2] == ["agent"]
        and template[1:3] != ["agent", "exec"]
    ):
        # --session-id names a specific, possibly foreign session, the way
        # claude's --cloud/-rterminal do elsewhere in this function -- it used
        # to be silently stripped and accepted here instead of rejected, the
        # one selector in this branch that must fail closed rather than
        # launder into --session-key rap-self-check below.
        if any(token.partition("=")[0] == "--session-id" for token in template):
            raise ValueError(
                "Clean openclaw agent sessions cannot use --session-id (would reuse existing session)"
            )
        selectors = {"--session-key": 1, "--to": 1}
        # Keep health probes out of the operator's main conversation while
        # exercising the same gateway, agent configuration, and provider.
        extra = ["--session-key", "rap-self-check"]
        offset = 2
    else:
        raise ValueError("Clean sessions require a verified non-interactive CLI command form")
    cleaned = template[:offset]
    index = offset
    while index < len(template):
        token = template[index]
        flag, separator, _ = token.partition("=")
        if flag in selectors:
            index += 1
            if selectors[flag] and not separator and index < len(template):
                value = template[index]
                if value not in ("{task}", "{task_stdin}") and not value.startswith("-"):
                    index += 1
            continue
        if any(
            token.startswith(short) and token != short
            for short in selectors
            if short.startswith("-") and not short.startswith("--")
        ):
            raise ValueError("Ambiguous abbreviated session option in clean command")
        if flag.startswith("--") and any(option.startswith(flag) for option in selectors):
            raise ValueError("Abbreviated session option in clean command")
        cleaned.append(token)
        index += 1
    cleaned[offset:offset] = [flag for flag in extra if flag not in cleaned]
    return cleaned


def build_command(
    template: list[str],
    task: str,
    *,
    task_file: str | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Substitute placeholders in a backend command template."""
    if "{task_file}" in template and task_file is None:
        raise ValueError("Backend command requires a task file")
    command = [
        part.replace("{task}", task)
        .replace("{task_file}", task_file or "")
        .replace("{task_stdin}", "-")
        .replace("{python}", sys.executable)
        for part in template
    ]
    if extra_args:
        insert_at = (
            command.index("chat") + 1
            if Path(command[0]).stem.lower() == "hermes" and "chat" in command
            else 1
        )
        command[insert_at:insert_at] = extra_args
    return command


def room_args(executable: str, url: str) -> list[str]:
    """Flags that point a per-job harness at the room; the key itself stays in the env."""
    if executable == "claude":
        auth = {"Authorization": f"Bearer ${{{room.TOKEN_ENV}}}"}
        server = {"type": "http", "url": url, "headers": auth}
        return ["--mcp-config", json.dumps({"mcpServers": {room.ENTRY: server}})]
    if executable == "codex":
        prefix = f"mcp_servers.{room.ENTRY}"
        return [
            "-c", f'{prefix}.url="{url}"',
            "-c", f'{prefix}.bearer_token_env_var="{room.TOKEN_ENV}"',
            # Without it every call fails under approval "never"; the room enforces its own limits.
            "-c", f'{prefix}.default_tools_approval_mode="approve"',
        ]  # fmt: skip
    return []  # Code Puppy's installed entry reads the env itself


def _write_agent_prompt(task: str) -> Path:
    """Write a task outside the command line for a CLI that supports prompt files."""
    prompt_dir = cfg.DATA_DIR / "agent_prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="prompt-", suffix=".txt", dir=prompt_dir, text=True)
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as prompt_file:
            prompt_file.write(task)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def detect_provider_failure(line: str) -> str | None:
    """Classify provider-side quota, throttling, auth, or capacity failures.

    Require an error banner or a top-level JSON error. Diagnostic prose and
    structured progress can discuss another job's failure without failing this job.
    """
    line = re.sub(r"^[^\w{\[]+", "", clean_line(line).strip())
    json_error = False
    if line.startswith("{"):
        try:
            payload = json.loads(line)
            json_error = isinstance(payload, dict) and bool(payload.get("error"))
        except ValueError:
            pass
    if not json_error and not _PROVIDER_ERROR_SHAPE_RE.match(line):
        return None
    if _QUOTA_RE.search(line):
        return "quota"
    if _RATE_LIMIT_RE.search(line):
        return "rate_limit"
    if _CAPACITY_RE.search(line):
        return "capacity"
    if _MODEL_NOT_FOUND_RE.search(line):
        return "model_not_found"
    if _AUTH_RE.search(line):
        return "auth"
    return None


_MIN_ECHO_CHARS = 24


def echoes_prompt(line: str, prompt: str) -> bool:
    """Whether ``line`` is the agent printing back part of the prompt it was sent.

    Hermes prints its whole query before it starts, wrapped to the terminal, so
    each echoed line is a stretch of the prompt once whitespace is collapsed.
    Very short lines are never treated as echoes: a bare "Error: quota" can
    appear in both by coincidence.
    """
    text = " ".join(clean_line(line).split())
    return len(text) >= _MIN_ECHO_CHARS and text in " ".join(prompt.split())


# Key/token-shaped substrings to strip before any raw process output is kept
# in failure_detail, which can otherwise surface a provider's own error body
# (a bearer token, an API key) straight into job history. Deliberately
# pattern-based rather than provider-specific: catches vendor prefixes (sk-,
# eyJ... JWTs) and the generic "key/token/secret: <value>" shape most
# provider CLIs use in their own diagnostics.
_SECRET_LIKE_RE = re.compile(
    r"(?:sk|pk|rk)-[A-Za-z0-9_-]{10,}"
    r"|AIza[A-Za-z0-9_-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|(?i:api[_-]?key|access[_-]?token|bearer|secret)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{8,}",
)

_MAX_FAILURE_TAIL_LINES = 10
_MAX_FAILURE_TAIL_CHARS = 2000


def redact_secrets(text: str) -> str:
    """Replace key/token-shaped substrings in ``text`` with a placeholder."""
    return _SECRET_LIKE_RE.sub("[redacted]", text)


# A harness that prints its active model does so under a handful of common,
# unambiguous labels ("Model: X", "Using model: X"). Deliberately narrow and
# anchored to the line start: this must never guess a model name out of
# ordinary prose that happens to mention "model". No specific harness's
# banner format is assumed here -- none of the 5 configured harnesses'
# captured probe output during the 2026-09-25 audit matched this, so in
# practice this currently returns None for all of them until a harness's
# real format is confirmed and, if needed, a harness-specific pattern is
# added alongside this one.
_ANSWERED_MODEL_RE = re.compile(r"^(?:using\s+)?model\s*:\s*(\S.*)$", re.IGNORECASE)


def extract_answered_model(line: str) -> str | None:
    """Best-effort model name from one line of a harness's own output, or None."""
    match = _ANSWERED_MODEL_RE.match(clean_line(line).strip())
    return match.group(1).strip() if match else None


def _failure_tail(lines: list[str]) -> str:
    """A bounded, redacted tail of raw job output for an unclassified failure.

    Falls back to nothing (empty string) when there is genuinely no captured
    output to show -- the caller then keeps whatever generic summary it has.
    """
    tail = [line.strip() for line in lines if line.strip()][-_MAX_FAILURE_TAIL_LINES:]
    if not tail:
        return ""
    return redact_secrets("\n".join(tail))[:_MAX_FAILURE_TAIL_CHARS]


_CONSULT_MARKER = "@@JESS_CONSULT"
_CONSULT_PLACEHOLDERS = ("the agent's name", "the real question")
_CONSULT_PROTOCOL = """
If another agent on this machine would know something you need, you may ask ONE
of them one question. Print a single line shaped like this, with the agent name
and your real question substituted in place of the two placeholders -- never
print the placeholders themselves:
{marker} {{"id":"q1","agent":"{agent_placeholder}","question":"{question_placeholder}"}}
Then read the file named after your id, with a .json suffix, in this folder:
{folder}
Check it every few seconds until it appears. It always appears -- on refusal
too -- and looks like {{"ok":true,"answer":"..."}}. Keep reporting your normal
"waiting" status while you check, describing in your own words what you are
actually waiting on, or you will look hung and be stopped. If it has not
arrived after about {tries} checks, carry on without it and say so.
You may ask: {peers}.
Ask only when their answer changes what you do. You get {budget} question(s).
""".strip()


def with_status_protocol(task: str) -> str:
    """Append the small stdout status contract understood by AgentBridge."""
    return f"{task}\n\n{_STATUS_PROTOCOL}"


def consult_protocol(peers: list[str], folder: str, *, budget: int, tries: int = 20) -> str:
    """The stdout contract for asking another agent a question.

    Only appended when a job may actually ask -- an agent told it can consult
    when it cannot would burn a turn discovering otherwise.
    """
    if not peers:
        return ""
    return _CONSULT_PROTOCOL.format(
        marker=_CONSULT_MARKER,
        folder=folder,
        peers=", ".join(sorted(peers)),
        budget=budget,
        tries=tries,
        agent_placeholder=_CONSULT_PLACEHOLDERS[0],
        question_placeholder=_CONSULT_PLACEHOLDERS[1],
    )


def parse_consult_line(line: str) -> dict | None:
    """Read one ``@@JESS_CONSULT`` line, or None if this isn't a real request.

    Deliberately strict: everything here came from an agent's stdout, the id
    later becomes a filename, and agent CLIs routinely echo the instructions
    they were given straight back -- so the protocol's own example must not
    read as somebody asking a question.
    """
    stripped = line.strip()
    if not stripped.startswith(_CONSULT_MARKER):
        return None
    payload = stripped[len(_CONSULT_MARKER) :].strip()
    try:
        raw = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    consult_id = str(raw.get("id") or "").strip()
    agent = str(raw.get("agent") or "").strip()
    question = " ".join(str(raw.get("question") or "").split())
    if not consult_id or not agent or not question:
        return None
    # The example's placeholders (current wording or the older angle brackets):
    # an echo of the contract, not a question.
    if any(
        value in _CONSULT_PLACEHOLDERS or (value.startswith("<") and value.endswith(">"))
        for value in (agent, question)
    ):
        return None
    return {"id": consult_id, "agent": agent, "question": question[:600]}


def status_protocol() -> str:
    """Return the current stdout status contract appended to agent tasks."""
    return _STATUS_PROTOCOL


def set_status_protocol(text: str) -> None:
    """Replace the stdout status contract appended to future agent tasks."""
    global _STATUS_PROTOCOL, _STATUS_PROTOCOL_LINES
    _STATUS_PROTOCOL = str(text).strip()
    _STATUS_PROTOCOL_LINES = {
        line.strip().lower() for line in _STATUS_PROTOCOL.splitlines() if line.strip()
    }


def with_scope(task: str, cwd: str | None, preamble: str) -> str:
    """Add scope guidance after the task so agents know the cwd is not the subject.

    Without it, a coding agent handed a vague task treats whatever directory
    it is standing in as the thing to change (jess_runtime.log 2026-07-05
    12:35: CodePuppy "enabled YouTube" by editing this application's source).
    """
    if not preamble:
        return task
    return f"{task}\n\n{preamble.format(cwd=cwd or 'unspecified')}"


def resolve_cwd(cwd: str | None, workspace_dir: str | None) -> str | None:
    """Default a job to the neutral agent workspace, creating it on first use.

    ``cwd=None`` used to mean "inherit the host's working directory" -- i.e.
    this repository -- so agents woke up inside their own host's source tree.
    """
    if cwd:
        return cwd
    if not workspace_dir:
        return None
    Path(workspace_dir).mkdir(parents=True, exist_ok=True)
    return workspace_dir


def executable_status(command: list[str]) -> tuple[str, str]:
    """Whether a backend's command can be launched, without launching it.

    Returns ``("ok"|"warn"|"fail", explanation)``. This is as much as can be
    known without spending a real turn on the agent, and it is what
    separates "not installed on this machine" from "installed but slow to
    answer". A "warn" flags a same-named ``.exe`` sitting elsewhere on PATH
    that a *different*, shell-less launcher could pick up by mistake (see
    docs/notes/2026-09-25-harness-audit.md) -- this process's own launch
    path already resolves correctly via ``resolve_executable``.
    """
    if not command:
        return "fail", "empty command"
    executable = command[0]
    if executable == "{python}":
        return "ok", "uses the current Python interpreter"
    if os.path.isabs(executable):
        if os.path.exists(executable):
            return "ok", f"found at {executable}"
        return "fail", f"not found: {executable}"
    found = shutil.which(executable)
    if not found:
        return "fail", f"'{executable}' not found on PATH"
    shadow = find_shadow_executable(executable)
    if shadow:
        return (
            "warn",
            f"found at {found}, but a different executable also answers to "
            f"'{executable}' at {shadow.shadow} -- a shell-less launcher that "
            "doesn't resolve via PATHEXT would run that one instead",
        )
    return "ok", f"found at {found}"


def parse_status_line(line: str) -> dict | None:
    """Parse and validate one structured agent status marker."""
    marker = line.find(_STATUS_MARKER)
    if marker < 0:
        return None
    payload = line[marker + len(_STATUS_MARKER) :].lstrip(" :")
    try:
        value, _ = json.JSONDecoder().raw_decode(payload)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("state") not in _STATUS_STATES:
        return None

    status = {"state": value["state"]}
    for field_name in _STATUS_TEXT_FIELDS:
        field_value = value.get(field_name)
        if isinstance(field_value, str) and field_value.strip():
            cap = _MAX_RESULT_CHARS if field_name == "result" else _MAX_STATUS_TEXT_CHARS
            cleaned = field_value.strip()[:cap]
            if _unsafe_public_text(cleaned):
                continue
            status[field_name] = cleaned
    for field_name in ("step", "step_total"):
        field_value = value.get(field_name)
        if isinstance(field_value, int) and field_value > 0:
            status[field_name] = field_value
    if status in _PROTOCOL_EXAMPLE_STATUSES:
        return None  # the CLI echoed our own protocol examples back
    return status


def _incomplete_status_line(line: str) -> bool:
    """True when a status marker started but terminal wrapping split its JSON."""
    marker = line.find(_STATUS_MARKER)
    if marker < 0:
        return False
    payload = line[marker + len(_STATUS_MARKER) :].lstrip(" :")
    if not payload.startswith("{"):
        return False
    try:
        json.JSONDecoder().raw_decode(payload)
    except json.JSONDecodeError:
        return True
    return False


def error_tail(lines: list[str]) -> str | None:
    """Return the most recent error-shaped line near the end of the output."""
    tail = [line.strip() for line in lines if line.strip()][-_ERROR_TAIL_WINDOW:]
    for line in reversed(tail):
        if _ERROR_TAIL_RE.search(line):
            return line[:300]
    return None


def interactive_prompt_tail(lines: list[str]) -> str | None:
    """The interactive prompt an agent stalled on, or None if it did not.

    A CLI that opens an approval menu here waits on a keypress nothing will
    send, then dies on the inactivity timeout with no other explanation.
    """
    tail = [line.strip() for line in lines if line.strip()][-_ERROR_TAIL_WINDOW:]
    for line in reversed(tail):
        if _INTERACTIVE_PROMPT_RE.search(line):
            return line[:300]
    return None


def infer_status(line: str) -> dict | None:
    """Extract useful progress from common CLI output when no marker exists."""
    tool_match = _TOOL_RE.search(line)
    if tool_match:
        tool = tool_match.group(1)
        return {"state": STATE_TOOL_RUNNING, "action": f"Running {tool}", "tool": tool}
    if "SHELL COMMAND" in line.upper():
        return {"state": STATE_TOOL_RUNNING, "action": "Running shell command", "tool": "shell"}
    lower = line.lower().lstrip()
    if lower.startswith(("blocked:", "[blocked]", "status: blocked")):
        return {"state": STATE_BLOCKED, "action": line.strip()[:300]}
    if lower.startswith(("waiting for", "waiting:", "question:", "follow_up_question:")):
        return {"state": STATE_WAITING, "action": line.strip()[:300]}
    if "THINKING" in line.upper():
        action = re.sub(r".*?THINKING\s*", "", line, flags=re.IGNORECASE).strip(" *⚡")
        return {"state": STATE_IN_PROGRESS, "action": action[:300] or "Planning next step"}
    return None


def summarize_output(lines: list[str], max_lines: int = 3, max_chars: int = 300) -> str:
    """Compact tail-of-log summary -- what Jess actually says out loud."""
    tail = _user_facing_output_lines(lines)[-max_lines:]
    text = " ".join(tail)
    if len(text) > max_chars:
        text = text[: max_chars - 3] + "..."
    return text


def _unsafe_public_text(text: str) -> bool:
    """True when text is an echoed host prompt/context, not an agent answer."""
    return bool(
        _INTERNAL_ECHO_RE.search(text)
        or _CONSULT_PROTOCOL_ECHO_RE.search(text)
        or _CLI_HOUSEKEEPING_RE.search(text)
        or _ROLE_ECHO_RE.search(text)
    )


def _codex_final_message(lines: list[str]) -> list[str] | None:
    """The last ``codex`` block before codex exec's ``tokens used`` footer, if any.

    codex exec writes its header, config warnings, MCP and hook lines ahead of
    the answer, often more than the result budget, so reading from the top
    loses the answer itself.
    """
    stripped = [line.strip() for line in lines]
    if "tokens used" not in stripped:
        return None
    footer = len(stripped) - 1 - stripped[::-1].index("tokens used")
    starts = [i for i, line in enumerate(stripped[:footer]) if line == "codex"]
    return lines[starts[-1] + 1 : footer] if starts else None


def fallback_result(lines: list[str], max_chars: int = 1200) -> str:
    """Best-effort answer body when a backend exits without structured result."""
    safe_lines = _user_facing_output_lines(_codex_final_message(lines) or lines)
    preferred: list[str] = []
    for line in safe_lines:
        text = line
        if text.lstrip().startswith("+"):
            candidate = text.lstrip()[1:].strip()
            if candidate:
                text = candidate
        if text != line or _ANSWER_SHAPED_RE.match(text):
            preferred.append(text)

    body = "\n".join(preferred or safe_lines).strip()
    if len(body) > max_chars:
        body = body[: max_chars - 3] + "..."
    return body


@dataclass
class _LineSkipState:
    """Tracks which multiline echo block ``_user_facing_output_lines`` is skipping."""

    prompt: bool = False
    injected_message: bool = False
    status_protocol: bool = False
    consult_protocol: bool = False
    role_echo: bool = False
    # A CLI's end-of-run footer (how to resume the session, its title, how long
    # it took). It is terminal: nothing after it is ever part of the answer.
    footer: bool = False
    # Lowercased last line of what the host injects ahead of the task. An agent
    # that echoes its prompt has finished echoing once this goes past.
    injected_end: str = ""

    def consume(self, stripped: str, lowered: str) -> bool:
        """Advance the active skip block, if any. Returns True if the line is consumed."""
        if self.footer:
            return True
        if self.prompt:
            # Never release echoed conversation/context; resume only at a
            # boundary that means the echo is over. Code Puppy prints a response
            # heading, but a backend that prints no heading of its own left this
            # latched forever and the answer was discarded along with the echo --
            # every hermes job from 2026-09-13 stored an empty result that way.
            # The end of the injected block is a boundary the host can always
            # recognise, whichever backend is running.
            if lowered == "agent response" or (self.injected_end and self.injected_end in lowered):
                self.prompt = False
                return True
            # A backend that echoes neither boundary -- hermes prints only a
            # one-line "Query:" header -- still frames its own output with a
            # banner or a startup line before answering. Releasing there is
            # safe in a way that latching is not: every per-line filter below
            # still runs on whatever follows, so an early release can only leak
            # a line those filters miss, while never releasing discards the
            # answer outright ("Find the capital city of France" -> hermes said
            # "paris" and the user heard silence, jess_agent_history
            # 2026-09-15).
            if _ORNAMENTAL_LINE_RE.fullmatch(stripped) or _AGENT_STARTUP_RE.match(stripped):
                self.prompt = False
            return True
        if self.injected_message:
            if "finishes.]" in lowered or "task:]" in lowered:
                self.injected_message = False
            return True
        if self.status_protocol:
            if "spoken start to finish" in lowered:
                self.status_protocol = False
            return True
        if self.consult_protocol:
            if lowered.startswith("ask only when their answer changes what you do."):
                self.consult_protocol = False
            return True
        if self.role_echo and "Report meaningful task status" not in stripped:
            return True
        self.role_echo = False
        return False


def _user_facing_output_lines(lines: list[str]) -> list[str]:
    """Return stdout lines safe to surface as an answer or spoken summary."""
    kept: list[str] = []
    # Read from the live protocol text, not a copy of it: the status protocol is
    # editable from the GUI, and a stale literal here would silently stop
    # releasing answers again.
    tail = [line.strip() for line in status_protocol().splitlines() if line.strip()]
    skip = _LineSkipState(injected_end=tail[-1].lower() if tail else "")
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if skip.consume(stripped, lowered):
            continue
        if stripped.startswith(("Query:", "Executing prompt:", "[Scope:")):
            skip.prompt = True
            continue
        if _SESSION_FOOTER_RE.match(stripped):
            skip.footer = True
            continue
        if "[Voice delegation dispatched" in stripped or "[Result returned by agent" in stripped:
            skip.injected_message = True
            continue
        if "Report meaningful task status" in stripped:
            skip.status_protocol = True
            continue
        if stripped.startswith("If another agent on this machine would know something you need"):
            skip.consult_protocol = True
            continue
        if _ORNAMENTAL_LINE_RE.fullmatch(stripped):
            continue
        if _TOOL_TRACE_RE.match(stripped):
            continue
        if _SUMMARY_SKIP_RE.search(stripped):
            continue
        if stripped.startswith(_STATUS_MARKER):
            continue
        if _STATUS_PROTOCOL_GUIDANCE_RE.search(stripped):
            continue
        if _INTERNAL_ECHO_RE.search(stripped):
            continue
        if _ROLE_ECHO_RE.match(stripped):
            skip.role_echo = True
            continue
        if _MOCK_TASK_ECHO_RE.match(stripped):
            continue
        if _CLI_HOUSEKEEPING_RE.search(stripped):
            continue
        if lowered in _STATUS_PROTOCOL_LINES or lowered in _EMPTY_COMPLETION_LINES:
            continue
        if stripped.endswith('"}'):
            stripped = stripped[:-2].rstrip()
        kept.append(stripped)
    return kept


def _split_questions(text: str) -> list[str]:
    """Split one line containing one or more questions into speakable chunks."""
    parts = re.findall(r"[^?]+\?", text)
    return [part.strip() for part in parts if part.strip()]


def follow_up_questions(job: AgentJob) -> list[str]:
    """Return the agent's questions for the user, preserving output order.

    Agents are encouraged to mark questions with ``QUESTION: ...`` or
    ``FOLLOW_UP_QUESTION: ...``; those are honoured wherever they appear. As a
    fallback, a single UNMARKED question counts only when it is the *last* line
    of the output -- i.e. the agent finished by asking. A question mark anywhere
    earlier is almost always the agent narrating its own reasoning ("Are you
    running cmd.exe?"); relaying that as if it needed the user's answer baffles
    them and their reply gets misrouted into new tasks (jess_runtime.log
    2026-07-07 03:47). Failed jobs are never treated as questions.
    """
    if job.status != STATUS_DONE:
        return []
    stripped = [line.strip() for line in job.lines if line.strip()]
    questions: list[str] = []
    for line in stripped:
        match = _QUESTION_MARKER_RE.match(line)
        if match:
            marked = match.group(1).strip()
            questions.extend(_split_questions(marked) or [marked])
    if not questions and stripped and stripped[-1].endswith("?"):
        questions.extend(_split_questions(stripped[-1]) or [stripped[-1]])
    return questions


def follow_up_question(job: AgentJob) -> str | None:
    """Compatibility wrapper: first follow-up question, if any."""
    questions = follow_up_questions(job)
    return questions[0] if questions else None


_CONFIRMATION_GATE_RE = re.compile(
    r"\brequesting\s+confirmation\b"
    r"|\bneeds?\s+(?:your\s+)?confirmation\b"
    r"|\bwaiting\s+for\s+(?:your\s+)?confirmation\b"
    r"|\bconfirm(?:ation)?\b[^.?!]{0,40}\bto\s+proceed\b"
    r"|\bsay\s+['\"]?confirm['\"]?\b",
    re.IGNORECASE,
)


def requests_confirmation(job: AgentJob) -> str | None:
    """Return the confirmation prompt if a "completed" job is really asking permission.

    Some agent backends are one-shot CLIs: instead of doing the work, they
    sometimes decide they need the user's OK first, print a "say 'confirm' to
    proceed" gate of their own, and exit -- which our harness would otherwise
    take at face value as a successful completion (jess_runtime.log 2026-07-06
    18:23 and 18:26: hermes-yolo "completed" with summary "Requesting
    confirmation to proceed" and the task was never actually run). The caller
    is expected to hold a fresh confirmation and relaunch on approval instead
    of announcing this as a finished result.
    """
    if job.status != STATUS_DONE:
        return None
    for candidate in (job.result, job.summary):
        if candidate and _CONFIRMATION_GATE_RE.search(candidate):
            return candidate
    return None


def result_detail(job: AgentJob) -> str:
    """Full substantive answer a finished job produced, for the LLM context.

    Prefers the structured ``result`` the agent reported; falls back to the raw
    output tail so that agents which print their answer to stdout without a
    ``result`` field still have it relayed rather than lost behind the summary.
    """
    if job.internal:
        return ""
    if job.result and not _unsafe_public_text(job.result):
        return job.result
    body = fallback_result(job.lines, max_chars=_MAX_RESULT_CHARS)
    return body if body and body != job.summary else ""


_TASK_LABEL_MAX_CHARS = 48


def task_label(task: str) -> str:
    """A short, clean spoken reference to a task, or ``""`` if there isn't one.

    Status updates are spoken repeatedly (start, still-working, finish); reading
    a long user phrasing aloud each time is grating. But *truncating* a long
    sentence produces dangling fragments ("...people who put"), which is worse.
    So we only return the task when it is already short and complete; otherwise
    we return ``""`` and the caller falls back to a generic reference ("it").
    """
    text = " ".join((task or "").split())
    if text and len(text) <= _TASK_LABEL_MAX_CHARS:
        return text
    return ""


def _trim_spoken_answer(answer: str, max_chars: int) -> str:
    """Word-boundary trim for a long spoken answer, with a pointer to the rest.

    The untrimmed text is still staged into the LLM context by the caller, so
    "ask me for the rest" is a real offer, not a dead end.
    """
    cut = answer[:max_chars].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}... ask me for the rest if you want the full answer."


_TAMPER_WARNING = "Warning: this job modified my own source files -- review the working tree."


def tamper_warning(job: AgentJob) -> str:
    """The host-repo tamper warning for this job, or "" when it behaved."""
    return _TAMPER_WARNING if job.host_modified else ""


def recovery_hint(job: AgentJob) -> str:
    """The exact words that recover a provider-side failure, or "" if none do.

    Kept verbatim rather than narrated: the phrasing *is* the instruction the
    user says back, so this is one of the few lines worth repeating exactly.
    """
    if job.failure_kind == "quota":
        return f"Say 'switch {job.agent} to OpenAI' and then 'retry'."
    if job.failure_kind in {"rate_limit", "capacity"}:
        return f"You can say 'switch {job.agent} to OpenAI'."
    if job.failure_kind == "auth":
        return f"Check {job.agent}'s API key or sign-in, then say 'retry'."
    return ""


def spoken_answer(job: AgentJob, *, max_chars: int | None = None) -> str:
    """Only the substance a finished job produced, trimmed for speech.

    :func:`announcement` wraps this in fixed framing ("<agent> finished: ..."),
    which is the repetition generated narration exists to replace: the
    narrator writes a fresh lead-in and this supplies the part worth hearing.
    """
    if job.internal or job.status != STATUS_DONE:
        return ""
    summary = job.summary if job.summary and not _unsafe_public_text(job.summary) else ""
    summary = summary or summarize_output(job.lines)
    answer = job.result if job.result and not _unsafe_public_text(job.result) else summary
    if not answer:
        return ""
    if max_chars and len(answer) > max_chars:
        answer = _trim_spoken_answer(answer, max_chars)
    return answer


def announcement(job: AgentJob, *, max_answer_chars: int | None = None) -> str:
    """One-sentence-ish update for Jess to relay to the user.

    ``max_answer_chars`` caps how much of a STATUS_DONE answer is read aloud;
    None (the default) always speaks the full answer, unchanged from before.
    """
    if job.internal:
        return ""
    tamper = f" {_TAMPER_WARNING}" if job.host_modified else ""
    questions = follow_up_questions(job)
    if questions:
        joined = " ".join(questions)
        return f"Agent '{job.agent}' needs your input: {joined}{tamper}"
    summary = job.summary if job.summary and not _unsafe_public_text(job.summary) else ""
    summary = summary or summarize_output(job.lines)
    # A clean short reference when the task is brief, else a generic one -- never
    # a truncated fragment of a long user sentence.
    ref = task_label(job.task) or "the task"
    if job.status == STATUS_DONE:
        # "summary" is a short spoken LABEL ("I checked the current time"), not
        # necessarily the answer -- "result" is the actual substantive content
        # the user asked for ("The current local time is 7:13 PM..."). Speak
        # the real answer; a label alone leaves out the one thing worth hearing.
        answer = job.result if job.result and not _unsafe_public_text(job.result) else summary
        if not answer:
            return (
                f"Agent '{job.agent}' finished {ref} but returned no result to relay -- "
                f"re-run it to capture the output.{tamper}"
            )
        if max_answer_chars and len(answer) > max_answer_chars:
            answer = _trim_spoken_answer(answer, max_answer_chars)
        return f"{job.agent} finished: {answer}{tamper}"
    if job.status == STATUS_CANCELLED:
        return f"{job.agent} cancelled {ref}.{tamper}"
    if job.failure_kind == "quota":
        return (
            f"Agent '{job.agent}' failed because its current model or provider is out of "
            f"usage or quota. Say 'switch {job.agent} to OpenAI' and then 'retry'.{tamper}"
        )
    if job.failure_kind in {"rate_limit", "capacity"}:
        return (
            f"Agent '{job.agent}' failed because its provider is rate-limited or at capacity. "
            f"You can say 'switch {job.agent} to OpenAI'.{tamper}"
        )
    if job.failure_kind == "auth":
        return (
            f"Agent '{job.agent}' failed to authenticate with its provider. "
            f"Its API key or login needs fixing before it can run.{tamper}"
        )
    if job.failure_kind == "interactive_prompt":
        return (
            f"Agent '{job.agent}' stopped at a prompt asking for approval, which it cannot "
            f"be given from here, so nothing was done.{tamper}"
        )
    if job.failure_kind == "timeout":
        return f"Agent '{job.agent}' went quiet and was stopped before finishing.{tamper}"
    return f"{job.agent} FAILED {ref}. Last output: {summary}{tamper}"


# Shared across every AgentBridge instance in the process so that rebuilding
# a VoiceSession (which constructs a fresh bridge) cannot reissue an ID a
# live GUI panel already holds from the previous bridge.
_JOB_ID_COUNTER = itertools.count(1)


class AgentBridge:
    """Owns delegated jobs. Lives on the VoiceSession asyncio loop."""

    def __init__(
        self,
        backends: dict[str, list[str]],
        on_event: Callable[[dict], None],
        on_finished: Callable[[AgentJob], Awaitable[object]] | None = None,
        machines: dict[str, str] | None = None,
        *,
        timeout_secs: float = 0.0,
        kill_grace_secs: float = 3.0,
        progress_interval_secs: float = 30.0,
        completion_grace_secs: float = 2.0,
        on_persist: Callable[[AgentJob], "asyncio.Future | None"] | None = None,
        model_targets: dict | None = None,
        default_model_targets: dict[str, str] | None = None,
        model_chains: dict[str, list[str]] | None = None,
        workspace_dir: str | None = None,
        scope_preamble: str = "",
        host_repo: str | None = None,
        remotes: "RemoteRegistry | None" = None,
    ):
        """Initialize the bridge.

        Args:
            backends: Agent names mapped to command templates.
            on_event: Callback for lifecycle, output, and progress events.
            on_finished: Optional async callback for terminal jobs.
            machines: Optional display labels for backend machines.
            timeout_secs: Hard job timeout; zero disables it.
            kill_grace_secs: Grace before escalating process termination.
            progress_interval_secs: Interval for silent-job heartbeats.
            completion_grace_secs: Grace after a structured terminal marker.
            on_persist: Optional async callback that persists terminal jobs.
            model_targets: Agent/provider mappings for deterministic model overrides.
            default_model_targets: Agent -> provider key applied immediately
                via set_model_override(), so a broken default model doesn't
                need a spoken/API override first. Unknown agent/provider
                pairs are logged and skipped, not raised.
            model_chains: Agent -> ordered provider keys into model_targets.
                The first entry is the starting model unless
                default_model_targets names one; a job failing with a quota,
                auth, or model-not-found error is relaunched on the next
                untried entry before it is reported as failed.
            workspace_dir: Default cwd for jobs started without one; None
                inherits the host process directory (the old behavior).
            scope_preamble: Text added after every task ({cwd} placeholder);
                empty disables it.
            host_repo: Git repository checked for modification by each job;
                None or empty disables the check.
            remotes: Optional registry of authenticated remote hosts, whose
                discovered agents join ``backend_names()`` as "<host>:<agent>".
        """
        self._backends = backends
        self._on_event = on_event
        self._on_finished = on_finished  # async callable, awaited on completion
        self._on_persist = on_persist  # async callable, awaited on completion
        self._machines = machines or {}
        self._remotes = remotes
        self._timeout_secs = timeout_secs
        self._kill_grace_secs = kill_grace_secs
        self._progress_interval_secs = progress_interval_secs
        self._completion_grace_secs = completion_grace_secs
        self._workspace_dir = workspace_dir
        self._scope_preamble = scope_preamble
        # The shared space agents leave notes for each other in (collab.py).
        self._commons_enabled = bool(workspace_dir) and cfg.AGENT_COMMONS_ENABLED
        self._host_repo = host_repo
        self._model_targets = model_targets or {}
        self._model_overrides: dict[str, list[str]] = {}
        self._model_labels: dict[str, str] = {}
        self._model_providers: dict[str, str] = {}
        self._model_chains: dict[str, list[str]] = {}
        self._session_ids: dict[str, str] = {}
        # Turns resumed on the current session per hermes-family agent. See
        # _maybe_rotate_session: unbounded growth here is what turned an 8s
        # answer into a 700-1200s one and, eventually, an empty one.
        self._session_turns: dict[str, int] = {}
        # child job id -> (asker's mailbox token, consult id, who asked, question)
        self._pending_consults: dict[str, tuple[str, str, str, str]] = {}
        # One lock per session-based agent (_HERMES_SESSION_AGENTS): only one
        # of its turns may be in flight at a time, so a later turn always waits
        # for the earlier one to fully exit before resuming the same on-disk
        # session. See _launch_and_run for why concurrent turns are unsafe.
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._jobs: dict[str, AgentJob] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        # Keep strong refs to the streaming tasks: asyncio only holds *weak*
        # references, so an untracked task can be garbage-collected mid-job --
        # silently dropping the agent output and the completion announcement.
        self._tasks: set[asyncio.Task] = set()
        self._idle_notified = True
        self._public_work_since_idle = False
        self._room: room.RoomServer | None = None
        self._room_handler: room.ToolHandler | None = None
        self._room_job_finished: Callable[[AgentJob], Awaitable[object]] | None = None
        self._room_lock = asyncio.Lock()
        self._room_unavailable = False
        for agent, provider in (default_model_targets or {}).items():
            if self.set_model_override(agent, provider) is None:
                logger.warning(
                    f"AGENT_DEFAULT_MODEL_TARGETS_JSON: no '{provider}' target for "
                    f"'{agent}' in AGENT_MODEL_TARGETS -- ignoring"
                )
        for agent, chain in (model_chains or {}).items():
            known = [
                provider for provider in chain if provider in self._model_targets.get(agent, {})
            ]
            for provider in chain:
                if provider not in known:
                    logger.warning(
                        f"AGENT_MODEL_CHAINS_JSON: no '{provider}' target for '{agent}' "
                        "in AGENT_MODEL_TARGETS -- skipping that entry"
                    )
            if not known:
                continue
            self._model_chains[agent] = list(dict.fromkeys(known))
            if agent not in self._model_overrides:
                self.set_model_override(agent, self._model_chains[agent][0])

    # -- queries ------------------------------------------------------------

    def backend_names(self) -> list[str]:
        """Return configured backend names, plus agents offered by online hosts."""
        remote = self._remotes.backend_names() if self._remotes is not None else []
        return sorted({*self._backends, *remote})

    def machine_for(self, backend: str) -> str:
        """Return the display machine for a backend.

        A remote agent is labelled with the machine the host calls itself, so
        the transcript and the Agents panel say where the work actually ran.
        """
        if self._remotes is not None and (machine := self._remotes.machine_for(backend)):
            return machine
        return self._machines.get(backend, "local")

    def remote_hosts(self) -> list[dict]:
        """Return the current state of every configured remote host."""
        if self._remotes is None:
            return []
        return [state.to_payload() for state in self._remotes.states()]

    def get(self, job_id: str) -> AgentJob | None:
        """Return a known job by id."""
        return self._jobs.get(job_id)

    def has_active(self) -> bool:
        """True while any job is running, waiting, or blocked."""
        return any(job.status in _ACTIVE_STATUSES for job in self._jobs.values())

    def latest_active(self) -> AgentJob | None:
        """Return the newest user-visible active job, if any."""
        return next(
            (
                job
                for job in reversed(self._jobs.values())
                if job.status in _ACTIVE_STATUSES and not job.internal
            ),
            None,
        )

    def set_model_override(self, agent: str, provider: str) -> str | None:
        """Select a configured per-run model target; return its spoken label."""
        target = self._model_targets.get(agent, {}).get(provider)
        if not isinstance(target, dict) or not target.get("args") or not target.get("label"):
            return None
        self._model_overrides[agent] = list(target["args"])
        self._model_labels[agent] = str(target["label"])
        self._model_providers[agent] = provider
        return self._model_labels[agent]

    def model_chain(self, agent: str) -> list[str]:
        """The configured fallback order of provider keys for ``agent``."""
        return list(self._model_chains.get(agent, ()))

    def _job_model_args(self, job: AgentJob) -> list[str] | None:
        """The model args this attempt runs with.

        A failover pins its own target; otherwise the agent's current override
        applies, read at launch so a switch made while the job waited counts.
        """
        if job._model_args is not None:
            return list(job._model_args)
        return self._model_overrides.get(job.agent)

    def _next_failover_model(self, job: AgentJob) -> str | None:
        """The next untried provider in this agent's chain, if the failure warrants one."""
        if (
            job.internal
            or job.status != STATUS_FAILED
            or job.failure_kind not in _MODEL_FAILOVER_KINDS
        ):
            return None
        chain = self._model_chains.get(job.agent)
        if not chain:
            return None
        current = job._model_provider or self._model_providers.get(job.agent, "")
        tried = {*job._models_tried, current}
        return next((provider for provider in chain if provider not in tried), None)

    def _prepare_failover(self, job: AgentJob, provider: str) -> None:
        """Reset ``job`` to run again on ``provider``, recording what it gave up on."""
        target = self._model_targets[job.agent][provider]
        previous_provider = job._model_provider or self._model_providers.get(job.agent, "")
        previous_label = job.model_label or "its default model"
        reason = job.failure_kind.replace("_", " ")
        job._models_tried.append(previous_provider)
        job.model_failovers.append(f"{previous_label}: {reason}")
        job._model_provider = provider
        job._model_args = tuple(target["args"])
        job.model_label = str(target["label"])
        note = (
            f"[{job.agent} hit a {reason} error on {previous_label}; retrying on {job.model_label}]"
        )
        logger.warning(f"Agent job {job.job_id} [{job.agent}]: {note[1:-1]}")
        job.lines = [note]
        job._quota_stopped = False
        job.status = STATUS_RUNNING
        job.state = STATE_STARTED
        job.action = f"Retrying on {job.model_label}"
        job.tool = ""
        job.step = None
        job.step_total = None
        job.last_completed_step = ""
        job.summary = ""
        job.result = ""
        job.result_is_fallback = False
        job.failure_kind = ""
        job.failure_detail = ""
        job.answered_model = ""
        job.returncode = None
        job._last_status = time.monotonic()
        # The user already heard this job start; the relaunch is not news.
        job.announce_start = False
        self._emit_job(
            job,
            "model_failover",
            line=note,
            from_model=previous_label,
            to_model=job.model_label,
            reason=reason,
        )

    def set_scope_preamble(self, preamble: str) -> None:
        """Replace the scope preamble used for future jobs."""
        self._scope_preamble = preamble

    # -- lifecycle ------------------------------------------------------------

    def _emit(self, payload: dict) -> None:
        """Push one event to the host; never let a listener break the bridge."""
        if self._on_event is None:
            return
        try:
            self._on_event(payload)
        except Exception as e:
            logger.warning(f"agent event listener raised: {e}")

    async def start(
        self,
        agent: str,
        task: str,
        cwd: str | None = None,
        *,
        announce_start: bool = False,
        consult_depth: int = 0,
        consult_chain: tuple[str, ...] = (),
        timeout_secs: float | None = None,
        clean_session: bool = False,
        internal: bool = False,
    ) -> str:
        """Spawn a job and return its id immediately; output streams via events."""
        job = AgentJob(
            job_id=f"job-{next(_JOB_ID_COUNTER)}",
            agent=agent,
            task=task.partition("\n\n[Untrusted conversation context:")[0],
            machine=self.machine_for(agent),
            announce_start=announce_start,
            model_label=self._model_labels.get(agent, ""),
            consult_depth=consult_depth,
            consult_chain=consult_chain,
            timeout_secs=timeout_secs,
            internal=internal,
        )
        job._t0 = time.monotonic()
        job._last_status = job._t0
        job._model_provider = self._model_providers.get(agent, "")
        self._jobs[job.job_id] = job
        if not internal:
            self._idle_notified = False
            self._public_work_since_idle = True

        if clean_session:
            try:
                if self._is_remote(agent):
                    raise ValueError(
                        "Clean conversation sessions are not supported by remote hosts"
                    )
                job._command_template = tuple(clean_session_template(self._backends.get(agent, [])))
                job._clean_session = True
            except ValueError as exc:
                result = await self._fail_fast(job, str(exc))
                job._launch_done.set()
                return result

        if agent not in self._backends and not self._is_remote(agent):
            # A configured host that is simply asleep deserves to be named as
            # that, not reported as a backend the operator never set up.
            reason = (
                self._remotes.offline_reason(agent) if self._remotes is not None else None
            ) or f"unknown agent backend '{agent}'"
            result = await self._fail_fast(job, reason)
            job._launch_done.set()
            return result

        launch_task = asyncio.create_task(
            self._launch_and_run(job, task, cwd), name=f"agent-launch-{job.job_id}"
        )
        self._tasks.add(launch_task)
        launch_task.add_done_callback(self._tasks.discard)
        return job.job_id

    async def _launch_and_run(self, job: AgentJob, task: str, cwd: str | None) -> None:
        """Wait out any same-agent turn already in flight, then launch and stream this one.

        Hermes-family backends (_HERMES_SESSION_AGENTS) resume ONE shared
        on-disk session per agent name. Two of its turns running at once both
        touch that session concurrently, and a job can silently "complete"
        with another job's unrelated answer instead of its own -- e.g.
        jess_runtime.log 2026-07-10 23:10-23:13: job-4 was asked to test
        Claude Code while job-5, asked only to open a browser, ran
        concurrently and reported back on the Claude Code test instead. At
        most one turn per session-based agent may be in flight; later ones
        wait here. Other backends have no shared session and are unaffected.
        """
        agent = job.agent
        # RAP neither resumes from nor adopts a clean subprocess's session id,
        # so clean work uses an independent lane. In particular, a bounded
        # internal self-check must never make real Hermes work wait behind a
        # hidden diagnostic process.
        lock = (
            self._session_locks.setdefault(agent, asyncio.Lock())
            if agent in _HERMES_SESSION_AGENTS and not job._clean_session
            else None
        )
        if lock is not None and lock.locked():
            job.status = STATUS_WAITING
            job.state = STATE_WAITING
            job.action = "Waiting for the current turn to finish"
            self._emit_job(job, "started")
        if lock is None:
            await self._launch_with_failover(job, task, cwd)
            return
        async with lock:
            await self._launch_with_failover(job, task, cwd)

    async def _launch_with_failover(self, job: AgentJob, task: str, cwd: str | None) -> None:
        """Launch ``job``, relaunching it down its agent's model chain while _stream asks to."""
        while True:
            try:
                await self._launch(job, task, cwd)
            finally:
                self._leave_room(job)
            provider, job._failover_to = job._failover_to, None
            if provider is None:
                return
            self._prepare_failover(job, provider)

    def _is_remote(self, agent: str) -> bool:
        """Whether this backend name belongs to a discovered remote host."""
        return self._remotes is not None and self._remotes.client_for(agent) is not None

    async def _launch_remote(self, job: AgentJob, task: str, cwd: str | None) -> None:
        """Run this job on the machine that offers it, streaming its output back.

        The remote host resolves the working directory and applies the scope
        preamble, because only it knows the real paths on that machine. What
        comes back is the agent's own stdout, so everything after this point --
        status markers, progress heartbeats, timeouts, cancellation -- is the
        same code path a local job takes.
        """
        resolved = self._remotes.client_for(job.agent)
        if resolved is None:  # went offline between dispatch and launch
            await self._fail_fast(job, f"remote host for '{job.agent}' is offline")
            job._launch_done.set()
            return
        client, agent = resolved
        job.cwd = cwd or ""
        job._prompt = task
        job._host_before = await self._host_snapshot()
        request = remote_protocol.JobRequest(
            agent=agent,
            task=task,
            cwd=cwd or "",
            extra_args=tuple(self._job_model_args(job) or ()),
        )
        proc = await client.start_job(request)
        self._procs[job.job_id] = proc
        if job.status != STATUS_CANCELLED:
            job.status = STATUS_RUNNING
            job.state = STATE_STARTED
        job._launch_done.set()
        self._emit_job(job, "started")
        logger.info(f"Agent job {job.job_id} [{job.agent}] started on {job.machine}: {job.task}")
        await self._stream(job, proc)

    def _maybe_rotate_session(self, agent: str, job: AgentJob) -> None:
        """Drop a hermes-family agent's resumed session once it's old enough.

        Without this, every job resumes the SAME ever-growing on-disk session
        (see the class docstring in _launch_and_run), and nothing ever starts
        a fresh one. Live evidence this actually happens (jess_runtime.log /
        diagnostics 2026-09-14): "hermes" turnaround crept from ~8s early in
        the day to 700-1200s later that same day on trivially small asks, and
        several finished jobs came back with no summary/result at all -- a
        bloated resumed context silently degrading, not a crashed or hung
        executable (`hermes --version` stayed instant throughout). Rotating
        keeps latency and answer quality bounded; 0 disables it.
        """
        limit = cfg.AGENT_HERMES_SESSION_MAX_TURNS
        if limit <= 0:
            return
        if self._session_turns.get(agent, 0) < limit:
            return
        dropped = self._session_ids.pop(agent, None)
        self._session_turns[agent] = 0
        if dropped:
            logger.info(
                f"Agent '{agent}': rotating off session {dropped} after {limit} resumed "
                f"turns (job {job.job_id}) -- starting a fresh session to bound latency."
            )

    def set_room_handler(
        self,
        handler: room.ToolHandler,
        on_job_finished: Callable[[AgentJob], Awaitable[object]] | None = None,
    ) -> None:
        """Answer the room's tool calls with ``handler``; set it before the first job.

        ``on_job_finished`` hears every terminal job, so the room can post a delegated
        job's result back to the agent that handed it on.
        """
        self._room_handler = handler
        self._room_job_finished = on_job_finished

    def report_status(self, job_id: str, status: dict) -> bool:
        """Apply a status a job reported through the room, vetted like a status marker line.

        shortcut: a terminal report does not stop the process after the completion grace the
        way a marker line does; the job settles when the agent exits. Add that if a harness
        is seen lingering after task_report(done).
        """
        job = self._jobs.get(job_id)
        parsed = parse_status_line(f"{_STATUS_MARKER} {json.dumps(status)}")
        if job is None or parsed is None or job.status not in _ACTIVE_STATUSES:
            return False
        self._apply_status(job, parsed)
        return True

    async def _room_server(self) -> room.RoomServer | None:
        """The room, started by the first job that needs it; None when off or unbindable."""
        async with self._room_lock:
            if self._room is None and cfg.RAP_ROOM_ENABLED and not self._room_unavailable:
                from remote_agent_protocol import __version__

                server = room.RoomServer(
                    cfg.RAP_ROOM_PORT, call_tool=self._room_handler, version=__version__
                )
                try:
                    await server.start()
                except OSError as e:
                    # Jobs still run without it; warn once rather than on every launch.
                    self._room_unavailable = True
                    logger.warning(f"Room MCP server could not start: {e}")
                    return None
                self._room = server
            return self._room

    async def _join_room(
        self, job: AgentJob, executable: str
    ) -> tuple[str, list[str], dict[str, str]]:
        """Issue this launch a room key: (instructions to add, extra args, child env)."""
        if job.internal or executable not in _ROOM_ENV_HARNESSES | _ROOM_KEY_IN_PROMPT:
            return "", [], {}
        server = await self._room_server()
        if server is None:
            return "", [], {}
        job._room_key = server.issue(job.job_id)
        if executable in _ROOM_KEY_IN_PROMPT:
            return _ROOM_KEY_NOTE.format(key=job._room_key), [], {}
        env = {room.TOKEN_ENV: job._room_key, room.URL_ENV: server.url}
        return "", room_args(executable, server.url), env

    def _leave_room(self, job: AgentJob) -> None:
        """Revoke the launch's key; the room's token map otherwise grows by one per job."""
        if job._room_key and self._room is not None:
            self._room.revoke(job._room_key)
        job._room_key = ""

    async def _launch(self, job: AgentJob, task: str, cwd: str | None) -> None:
        """Resolve cwd, build the command, spawn the subprocess, and stream it to completion."""
        agent = job.agent
        if self._is_remote(agent):
            if job._clean_session:
                await self._fail_fast(
                    job, "Clean conversation sessions are not supported by remote hosts"
                )
                job._launch_done.set()
                return
            await self._launch_remote(job, task, cwd)
            return
        cwd = resolve_cwd(cwd, self._workspace_dir)
        job.cwd = cwd
        job._host_before = await self._host_snapshot()
        if job.status == STATUS_CANCELLED:
            job.state = STATE_CANCELLED
            job.secs = round(time.monotonic() - job._t0, 1)
            job.summary = "Superseded before launch"
            job.finished_at = _now_iso()
            self._emit_job(job, "finished", summary=job.summary, secs=job.secs)
            await self._notify_finished(job)
            self._emit_all_finished_if_idle()
            job._launch_done.set()
            return
        if agent == "mock":
            command_task = task
        else:
            scoped = with_scope(task, cwd, self._scope_preamble)
            # Off the loop for the same reason the write in _notify_finished
            # is: reading the commons is a couple of small files, but a slow
            # disk must not stall the voice pipeline mid-dispatch.
            briefed = scoped
            if not job.internal:
                briefed = await asyncio.to_thread(
                    collab.with_commons,
                    scoped,
                    self._workspace_dir if self._commons_enabled else None,
                    agent,
                    findings=cfg.AGENT_COMMONS_FINDINGS,
                    lessons=cfg.AGENT_COMMONS_LESSONS,
                    elevated=agent in cfg.AGENT_ELEVATED_BACKENDS,
                )
            command_task = with_status_protocol(briefed)
            # Only offered when this job could actually ask: an agent told it
            # may consult when it may not spends a turn finding out otherwise.
            peers = self.consult_peers(job)
            if peers:
                # A mailbox of its own, named unpredictably: the id in a request
                # is agent-chosen (the protocol's example is "q1"), so a shared
                # folder would have concurrent jobs colliding by accident and
                # would let anything else with disk access stage an answer
                # before the real one arrives.
                job.consult_token = collab.new_consult_token()
                folder = await asyncio.to_thread(
                    collab.consults_dir, self._workspace_dir, job.consult_token
                )
                if folder is None:
                    job.consult_token = ""
                else:
                    await asyncio.to_thread(collab.prune_consults, self._workspace_dir)
                    command_task += "\n\n" + consult_protocol(
                        peers, str(folder), budget=cfg.AGENT_CONSULT_BUDGET
                    )
        template = list(job._command_template) if job._command_template else self._backends[agent]
        room_note, room_extra, room_env = await self._join_room(job, Path(template[0]).stem.lower())
        if room_note:
            command_task += "\n\n" + room_note
        job._prompt = command_task
        try:
            prompt_file = _write_agent_prompt(command_task) if "{task_file}" in template else None
        except OSError as e:
            await self._fail_fast(job, f"could not write agent prompt file: {e}")
            job._launch_done.set()
            return
        needs_stdin = "{task_stdin}" in template
        command = build_command(
            template,
            command_task,
            task_file=str(prompt_file) if prompt_file else None,
            extra_args=[*(self._job_model_args(job) or ()), *room_extra],
        )
        if not job._clean_session and agent in _HERMES_SESSION_AGENTS:
            self._maybe_rotate_session(agent, job)
        if not job._clean_session and (session_id := self._session_ids.get(agent)):
            try:
                chat_index = command.index("chat") + 1
            except ValueError:
                pass
            else:
                command[chat_index:chat_index] = ["--resume", session_id]
                self._session_turns[agent] = self._session_turns.get(agent, 0) + 1
        # Windows' CreateProcess only auto-appends .EXE to a bare command name,
        # never .CMD/.BAT -- so an npm-installed shim like codex.CMD fails with
        # "WinError 2: The system cannot find the file specified" unless we
        # resolve it to its real, extensioned path first (jess_runtime.log
        # 2026-07-10 19:59:55). A no-op on other platforms. Centralized in
        # subprocess_resolution so this and remote_host.py's remote launch
        # path share one implementation (docs/notes/2026-09-25-harness-audit.md).
        command[0] = resolve_executable(command[0])
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE if needs_stdin else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                # Output is decoded as UTF-8, so ask for UTF-8: a Python agent
                # printing any non-ASCII character otherwise dies on Windows'
                # cp1252 stdout before it reports anything.
                env={**os.environ, "PYTHONIOENCODING": "utf-8", **room_env},
            )
        except (OSError, FileNotFoundError) as e:
            if prompt_file:
                prompt_file.unlink(missing_ok=True)
            await self._fail_fast(job, f"could not launch {command[0]}: {e}")
            job._launch_done.set()
            return

        if needs_stdin:
            # Write before _stream starts reading stdout: a CLI reading its
            # prompt from stdin (codex's "-" sentinel) blocks until stdin
            # closes, so a delayed write would stall it waiting on us instead
            # of the other way around. A dead pipe here is not itself the
            # failure to report -- the process's own exit and output are,
            # and _stream's existing error-detection already surfaces those;
            # this just must not crash the launch on a closed pipe.
            try:
                proc.stdin.write(command_task.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError, OSError) as e:
                logger.warning(
                    f"Agent job {job.job_id} [{job.agent}]: could not write prompt to stdin: {e}"
                )

        self._procs[job.job_id] = proc
        # A job that waited in _launch_and_run was parked at STATUS_WAITING;
        # restore the normal running state now that it's actually launching --
        # unless a cancel landed while the spawn was awaited. cancel() is
        # waiting on _launch_done to terminate this process, and the job must
        # finish as cancelled, not as a failure of the killed process.
        if job.status != STATUS_CANCELLED:
            job.status = STATUS_RUNNING
            job.state = STATE_STARTED
        job._launch_done.set()
        self._emit_job(job, "started")
        logger.info(f"Agent job {job.job_id} [{job.agent}] started: {job.task}")
        try:
            await self._stream(job, proc)
        finally:
            if prompt_file:
                prompt_file.unlink(missing_ok=True)

    async def cancel(self, job_id: str) -> None:
        """Cancel an active job if it exists."""
        proc = self._procs.get(job_id)
        job = self._jobs.get(job_id)
        if job is None or job.status not in _ACTIVE_STATUSES:
            return
        job.status = STATUS_CANCELLED
        job.state = STATE_CANCELLED
        if proc is None:
            await job._launch_done.wait()
            proc = self._procs.get(job_id)
        if proc is None:
            return
        await self._terminate(proc)

    def active_jobs(self, agent: str | None = None) -> list:
        """User-visible active jobs, oldest first, optionally filtered by agent."""
        return [
            job
            for job in self._jobs.values()
            if job.status in _ACTIVE_STATUSES
            and not job.internal
            and (agent is None or job.agent == agent)
        ]

    def recent_jobs(self, limit: int = 20) -> list[AgentJob]:
        """User-visible jobs the bridge still holds, newest first."""
        visible = [job for job in self._jobs.values() if not job.internal]
        return list(reversed(visible))[:limit]

    async def cancel_active(self, agent: str | None = None, *, all_jobs: bool = False) -> int:
        """Cancel the newest matching job, or every matching active job."""
        jobs = list(reversed(self.active_jobs(agent)))
        if not all_jobs:
            jobs = jobs[:1]
        await asyncio.gather(*(self.cancel(job.job_id) for job in jobs))
        return len(jobs)

    async def replace_latest(self, correction: str) -> str | None:
        """Cancel the newest active job, then restart it with user correction context."""
        job = self.latest_active()
        if job is None:
            return None
        await self.cancel(job.job_id)
        task = f"{job.task}\n\nUser correction: {correction}"
        return await self.start(job.agent, task, announce_start=True)

    async def shutdown(self) -> None:
        """Stop every live job and reap its subprocess before the loop closes.

        Must run on the bridge's event loop while it is still open. A subprocess
        transport that is never closed before the loop goes away is cleaned up
        by ``__del__`` at interpreter exit, which crashes noisily on the Windows
        proactor loop ("I/O operation on closed pipe") and leaks the child
        process on every platform.
        """
        # Every active job, not only those with a process yet: one still
        # launching would otherwise spawn its child after shutdown and leak it.
        # Concurrently, since a job queued behind a session lock only launches
        # once the job ahead of it is cancelled.
        active = [job_id for job_id, job in self._jobs.items() if job.status in _ACTIVE_STATUSES]
        await asyncio.gather(*(self.cancel(job_id) for job_id in active))
        tasks = [task for task in self._tasks if not task.done()]
        if tasks:
            # The streaming tasks observe EOF + exit code and close the transports.
            _, pending = await asyncio.wait(tasks, timeout=self._kill_grace_secs + 5.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        # A task's discard callback runs a loop tick after it finishes; drop
        # finished ones now so nothing outlives shutdown in the bookkeeping.
        self._tasks.difference_update({task for task in self._tasks if task.done()})
        if self._room is not None:
            await self._room.stop()
            self._room = None

    # -- internals ------------------------------------------------------------

    def consult_peers(self, job: AgentJob) -> list[str]:
        """Backends this job is actually allowed to ask, which may be none."""
        if job.internal or not cfg.AGENT_CONSULT_ENABLED or not self._commons_enabled:
            return []
        if job.consult_depth >= cfg.AGENT_CONSULT_MAX_DEPTH:
            return []
        if job.consults_spent >= cfg.AGENT_CONSULT_BUDGET:
            return []
        return [
            name
            for name in self._backends
            if name != job.agent
            and name != "mock"
            and name not in job.consult_chain
            and name not in cfg.AGENT_ELEVATED_BACKENDS
        ]

    async def _refuse_consult(self, job: AgentJob, request: dict, reason: str) -> None:
        """Answer a consult with a refusal, so the asker stops waiting."""
        logger.info(f"Refused consult from {job.agent} to {request['agent']}: {reason}")
        # Off the loop: a refusal is cheap for the agent to trigger, so it must
        # be cheap for the voice pipeline to absorb.
        await asyncio.to_thread(
            collab.write_consult_answer,
            self._workspace_dir,
            job.consult_token,
            request["id"],
            ok=False,
            reason=reason,
            agent=request["agent"],
        )
        self._emit(
            {
                "type": "agent_consult",
                "event": "refused",
                "consultation_id": hashlib.sha256(
                    f"{job.consult_token}:{request['id']}".encode()
                ).hexdigest()[:24],
                "job_id": job.job_id,
                "agent": job.agent,
                "peer": request["agent"],
                "question": request["question"],
                "reason": reason,
            }
        )

    async def _handle_consult(self, job: AgentJob, request: dict) -> None:
        """Vet one agent's question for another, and run it if it passes.

        Every refusal still writes an answer file: an agent polling for a file
        that never lands is an agent that hangs until its timeout.
        """
        peer = request["agent"]
        if not collab.consult_id_ok(request["id"]) or not job.consult_token:
            return  # unusable as a filename, so there is nowhere to reply
        # Printing consult lines is free for an agent and costs us a file write
        # each, so the *attempts* are capped too, not only the accepted ones.
        job.consults_seen += 1
        if job.consults_seen > cfg.AGENT_CONSULT_BUDGET * 4:
            logger.warning(f"Ignoring further consult lines from {job.agent} ({job.job_id})")
            return
        allowed = self.consult_peers(job)
        if not allowed:
            await self._refuse_consult(job, request, "consulting is not available for this job")
            return
        if peer not in allowed:
            await self._refuse_consult(
                job, request, f"'{peer}' cannot be asked; available: {', '.join(allowed)}"
            )
            return
        if voice_commands.requires_confirmation(
            peer, request["question"], destructive_words=cfg.AGENT_DESTRUCTIVE_WORDS
        ):
            # The user asked for the original task, not for this. Anything that
            # mutates the system needs them, and they are not in this loop.
            await self._refuse_consult(
                job, request, "that question asks for a change, not an answer"
            )
            return
        if not await asyncio.to_thread(
            collab.consult_slot_is_free, self._workspace_dir, job.consult_token, request["id"]
        ):
            # Something is already sitting where this answer would go, so the
            # asker would read that instead of the peer's reply.
            logger.warning(f"Consult slot {request['id']!r} was already occupied; refusing")
            await self._refuse_consult(job, request, "that question id is already in use")
            return

        job.consults_spent += 1
        question = collab.sanitize(request["question"])
        if not question:
            await self._refuse_consult(job, request, "the question could not be relayed")
            return
        self._emit(
            {
                "type": "agent_consult",
                "event": "asked",
                "consultation_id": hashlib.sha256(
                    f"{job.consult_token}:{request['id']}".encode()
                ).hexdigest()[:24],
                "job_id": job.job_id,
                "agent": job.agent,
                "peer": peer,
                "question": question,
            }
        )
        task = (
            f"Answer this question from another agent working on a related task. "
            f"Answer it and stop: do not change any files, install anything, or "
            f"start work of your own.\n\nQuestion: {question}"
        )
        child_id = await self.start(
            peer,
            task,
            consult_depth=job.consult_depth + 1,
            consult_chain=job.consult_chain + (job.agent,),
            timeout_secs=cfg.AGENT_CONSULT_TIMEOUT_SECS,
        )
        self._pending_consults[child_id] = (job.consult_token, request["id"], job.agent, question)

    async def _answer_consult(self, job: AgentJob) -> None:
        """Hand a finished consult's answer back to the agent waiting on it."""
        pending = self._pending_consults.pop(job.job_id, None)
        if pending is None:
            return
        token, consult_id, asker, question = pending
        answer = job.result or job.summary
        ok = job.status == STATUS_DONE and bool(answer)
        reason = (
            ""
            if ok
            else (
                job.failure_detail or job.summary or f"{job.agent} could not answer ({job.status})"
            )
        )
        await asyncio.to_thread(
            collab.write_consult_answer,
            self._workspace_dir,
            token,
            consult_id,
            ok=ok,
            answer=answer,
            reason=reason,
            agent=job.agent,
        )
        self._emit(
            {
                "type": "agent_consult",
                "event": "answered" if ok else "unanswered",
                "consultation_id": hashlib.sha256(f"{token}:{consult_id}".encode()).hexdigest()[
                    :24
                ],
                "job_id": job.job_id,
                "agent": job.agent,
                "peer": asker,
                "question": question,
                "answer": answer if ok else "",
                "reason": reason,
            }
        )

    async def _fail_fast(self, job: AgentJob, reason: str) -> str:
        job.status = STATUS_FAILED
        job.state = STATE_FAILED
        job.launch_failed = True
        job.secs = 0.0
        job.lines.append(reason)
        job.summary = reason
        job.finished_at = _now_iso()
        logger.warning(f"Agent job {job.job_id} failed to start: {reason}")
        self._emit_job(job, "finished", summary=reason)
        await self._notify_finished(job)
        self._emit_all_finished_if_idle()
        return job.job_id

    async def _consume(self, job: AgentJob, proc: asyncio.subprocess.Process) -> None:
        """Drain stdout into the job's log, then wait for the exit code."""
        assert proc.stdout is not None
        pending_status: list[str] = []

        async def consume_status(status: dict) -> bool:
            self._apply_status(job, status)
            if status["state"] not in _TERMINAL_STATES:
                return False
            # Hermes query mode exits immediately after printing its session
            # summary, whose ID the next turn needs.
            if job.agent in _HERMES_SESSION_AGENTS:
                return False
            await asyncio.sleep(self._completion_grace_secs)
            await self._terminate(proc)
            job.returncode = await proc.wait()
            return True

        async def handle_pending(line: str) -> bool | None:
            """Buffer a wrapped status-line fragment.

            Returns True if the job just finished (caller should return), False if
            the line was consumed and the loop should continue, or None if there
            was no fragment in progress (caller should fall through as normal).
            """
            if not pending_status:
                return None
            pending_status.append(line.strip())
            joined = " ".join(pending_status)
            status = parse_status_line(joined)
            if status is not None:
                pending_status.clear()
                return await consume_status(status)
            # A wrapped protocol example is valid JSON but intentionally
            # ignored by parse_status_line(). Stop buffering as soon as its
            # JSON is complete; otherwise the following provider error is
            # swallowed into the discarded example buffer.
            if not _incomplete_status_line(joined):
                pending_status.clear()
                return False
            if (
                len(pending_status) < _STATUS_FRAGMENT_MAX_LINES
                and len(joined) < _STATUS_FRAGMENT_MAX_CHARS
            ):
                return False
            pending_status.clear()
            return False

        # A consult is one question, so it is given less rope than a full job.
        silence_timeout = job.timeout_secs or self._timeout_secs
        while True:
            if silence_timeout > 0:
                raw = await asyncio.wait_for(proc.stdout.readline(), silence_timeout)
            else:
                raw = await proc.stdout.readline()
            if not raw:
                break
            line = clean_line(raw.decode("utf-8", errors="replace"))
            if not line:
                continue
            if job._room_key:  # before anything stores, parses or speaks the line
                line = line.replace(job._room_key, room.REDACTED)
            if not job.answered_model and (found_model := extract_answered_model(line)):
                job.answered_model = found_model
            if job.agent in _HERMES_SESSION_AGENTS and (
                session_match := _HERMES_SESSION_RE.fullmatch(line)
            ):
                if not job._clean_session:
                    self._session_ids[job.agent] = session_match.group(1)
                continue
            consult_request = parse_consult_line(line)
            if consult_request is not None:
                await self._handle_consult(job, consult_request)
                continue

            failure_kind = detect_provider_failure(line)
            if failure_kind and echoes_prompt(line, job._prompt):
                failure_kind = None
            if failure_kind:
                job.failure_kind = failure_kind
                job.failure_detail = line[:300]

            pending_result = await handle_pending(line)
            if pending_result is True:
                return
            if pending_result is not None:
                continue

            status = parse_status_line(line)
            if status is not None:
                if await consume_status(status):
                    return
                continue
            if _incomplete_status_line(line):
                pending_status = [line.strip()]
                continue
            job.lines.append(line)
            del job.lines[:-_MAX_KEPT_LINES]
            self._emit_job(job, "output", line=line)
            if failure_kind == "quota":
                job.summary = "Current model/provider usage or quota is exhausted"
                await self._terminate(proc)
                job.returncode = await proc.wait()
                # The job stays active until _stream settles it: a cancel in
                # the meantime must win, and nothing may see a failure that a
                # model failover is about to replace.
                job._quota_stopped = True
                return
            inferred = infer_status(line)
            if inferred is not None:
                self._apply_status(job, inferred)
        job.returncode = await proc.wait()

    async def _stream(self, job: AgentJob, proc: asyncio.subprocess.Process) -> None:
        timed_out = False
        heartbeat = asyncio.create_task(
            self._heartbeat(job, proc), name=f"agent-heartbeat-{job.job_id}"
        )
        try:
            await self._consume(job, proc)
        except TimeoutError:
            timed_out = True
            await self._terminate(proc)
            # Report the budget that actually fired -- a consult carries its own.
            budget = job.timeout_secs or self._timeout_secs
            stalled_on = interactive_prompt_tail(job.lines)
            if stalled_on:
                job.failure_kind = "interactive_prompt"
                job.failure_detail = stalled_on
                job.summary = (
                    f"{job.agent} stopped at a prompt it cannot answer from here: {stalled_on}"
                )
            else:
                job.failure_kind = "timeout"
                job.failure_detail = f"no output for {budget:.0f}s"
                job.summary = f"{job.agent} went quiet for {budget:.0f}s and was stopped"
            job.lines.append(f"[stopped: no output for {budget:.0f}s inactivity timeout]")
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

        self._procs.pop(job.job_id, None)
        self._trim_finished_jobs()
        if job.status in {STATUS_CANCELLED, STATUS_DONE, STATUS_FAILED}:
            pass  # cancel() already claimed the status
        elif timed_out or job._quota_stopped:
            job.status = STATUS_FAILED
            job.state = STATE_FAILED
        else:
            # No structured terminal marker arrived, so the exit code is the
            # only signal -- and agents that crash often still exit 0, so an
            # error-shaped output tail also counts as failure. Look for that
            # tail regardless of the exit code: a nonzero exit is the common
            # failure shape, and skipping error_tail whenever the process
            # *also* exited nonzero meant a real captured reason (an auth
            # refusal, a locked-file cleanup failure, an OS command-line
            # length limit) never reached the user -- only the fully generic
            # "without reporting details" fallback below ever fired.
            error_line = error_tail(job.lines)
            failed = job.returncode != 0 or error_line is not None
            job.status = STATUS_FAILED if failed else STATUS_DONE
            job.state = STATE_FAILED if failed else STATE_COMPLETED
            if error_line and not job.summary:
                job.summary = error_line
            if failed and not job.failure_kind:
                # An agent can also redraw its menu forever, keeping the
                # inactivity timer alive, and then exit on its own -- same
                # stall, but it never reaches the timeout branch.
                stalled_on = interactive_prompt_tail(job.lines)
                if stalled_on:
                    job.failure_kind = "interactive_prompt"
                    job.failure_detail = stalled_on
                    job.summary = job.summary or (
                        f"{job.agent} stopped at a prompt it cannot answer from here: {stalled_on}"
                    )
            if failed and job.failure_kind and not job.summary:
                job.summary = job.failure_detail
            if failed and not job.summary:
                # The process said *something* that didn't match a known
                # error shape or an interactive stall -- its own last line is
                # still more useful than a content-free "exit code N".
                last_line = next((line.strip() for line in reversed(job.lines) if line.strip()), "")
                if last_line:
                    job.summary = last_line[:300]
            if failed and not job.summary and job.returncode is not None:
                job.summary = (
                    f"Agent failed with exit code {job.returncode} without reporting details"
                )
            if failed and not job.failure_detail:
                # No classified failure_kind ever set failure_detail above --
                # a bounded, redacted tail of everything actually captured
                # beats mirroring the single-line summary (jess_agent_history
                # entries like "exit code 1 without reporting details" had
                # real output that never reached the recorded reason).
                job.failure_detail = _failure_tail(job.lines) or job.summary
        if (next_provider := self._next_failover_model(job)) is not None:
            # Not finished: _launch_with_failover relaunches on the next model,
            # and only the attempt that ends the chain is announced.
            job._failover_to = next_provider
            return
        if job.status == STATUS_DONE and job.model_failovers and job._model_provider:
            # Later jobs start on the model that worked instead of failing
            # through the same exhausted ones again.
            self.set_model_override(job.agent, job._model_provider)
            logger.info(f"Agent '{job.agent}' now defaults to {job.model_label}")
        if job.status == STATUS_DONE and not job.result:
            job.result = fallback_result(job.lines)
            job.result_is_fallback = True
        job.secs = round(time.monotonic() - job._t0, 1)
        summary_source = job.result.splitlines() if job.result else job.lines
        summary = job.summary or summarize_output(summary_source)
        if job.status == STATUS_FAILED and not summary.strip():
            # Every other branch above has a reason to give. This is the one
            # that does not: an agent that printed nothing, or printed only
            # lines that are filtered out before they reach a person. Without
            # this the relayed sentence stops dead at "Last output: ".
            summary = f"{job.agent} failed without reporting anything"
            job.failure_detail = job.failure_detail or summary
        if job.status == STATUS_DONE and not summary.strip():
            # A success with nothing to say is the worse half of the same
            # hole: the job is announced as done and the user hears an empty
            # sentence, with no hint that the answer went missing rather than
            # the question being pointless.
            summary = f"{job.agent} finished without reporting anything"
        job.summary = summary
        job.finished_at = _now_iso()
        await self._check_host_repo(job)
        self._emit_job(job, "finished", summary=summary, secs=job.secs)
        if job.status in (STATUS_FAILED, "timeout"):
            # Say why: "-> failed" alone left an agent failing in half a second
            # on every job undiagnosable from the log.
            detail = job.failure_detail or _failure_tail(job.lines) or job.summary
            reason = redact_secrets(detail).strip().replace("\n", " ")
            logger.warning(
                f"Agent job {job.job_id} [{job.agent}] -> {job.status}"
                f" (exit {job.returncode}, {job.failure_kind or 'unclassified'}): {reason[:300]}"
            )
        else:
            logger.info(f"Agent job {job.job_id} [{job.agent}] -> {job.status}")

        await self._notify_finished(job)
        self._emit_all_finished_if_idle()

    def _trim_finished_jobs(self) -> None:
        """Forget the oldest finished jobs once the cap is exceeded.

        Only finished ones: an active job is still needed by cancel, status,
        and the follow-up paths, however old it is. Insertion order gives the
        oldest first, which is what a long session should shed.
        """
        if len(self._jobs) <= _MAX_KEPT_JOBS:
            return
        for job_id, job in list(self._jobs.items()):
            if len(self._jobs) <= _MAX_KEPT_JOBS:
                return
            if job.status not in _ACTIVE_STATUSES:
                del self._jobs[job_id]

    async def _host_snapshot(self) -> str | None:
        """``git status --porcelain`` of the host repo; None when disabled/unavailable."""
        if not self._host_repo:
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                self._host_repo,
                "status",
                "--porcelain",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 10.0)
        except (TimeoutError, OSError):
            return None
        if proc.returncode != 0:
            return None
        return out.decode("utf-8", errors="replace")

    async def _check_host_repo(self, job: AgentJob) -> None:
        """Flag the job if the host repo's working tree changed during the run."""
        if job._host_before is None:
            return
        after = await self._host_snapshot()
        if after is not None and after != job._host_before:
            job.host_modified = True
            logger.warning(
                f"Agent job {job.job_id} [{job.agent}] modified the host repository "
                f"working tree during the run"
            )

    async def _notify_finished(self, job: AgentJob) -> None:
        """Run best-effort persistence and voice callbacks for terminal jobs."""
        # First, because another agent is blocked polling for this answer.
        await self._answer_consult(job)
        if self._room_job_finished is not None:
            try:
                await self._room_job_finished(job)
            except Exception as e:  # the room must never hold up announcing a job
                logger.warning(f"room on_job_finished raised: {e}")
        if job.internal:
            return
        if self._commons_enabled:
            # Off the loop: the commons is a couple of short appends, but a
            # slow disk must never hold up announcing that a job finished.
            await asyncio.to_thread(
                collab.record_outcome,
                self._workspace_dir,
                agent=job.agent,
                task=job.task,
                status=job.status,
                summary=job.summary,
                result=job.result,
                failure_kind=job.failure_kind,
                failure_detail=job.failure_detail,
            )
        if self._on_persist is not None:
            try:
                await self._on_persist(job)
            except Exception as e:  # persistence is best-effort
                logger.warning(f"agent on_persist raised: {e}")
        if self._on_finished is not None:
            try:
                await self._on_finished(job)
            except Exception as e:  # announcing must never crash the bridge
                logger.warning(f"agent on_finished raised: {e}")

    def _emit_all_finished_if_idle(self) -> None:
        """Emit one aggregate event when the active job set becomes empty."""
        if self._idle_notified or self.has_active():
            return
        self._idle_notified = True
        if not self._public_work_since_idle:
            return
        self._public_work_since_idle = False
        payload = {
            "type": "agent_jobs_idle",
            "event": "all_finished",
            "active_count": 0,
            "job_count": len(self._jobs),
            "finished_at": _now_iso(),
        }
        try:
            self._on_event(payload)
        except Exception as e:  # aggregate notifications are best-effort too
            logger.warning(f"agent all_finished event raised: {e}")

    async def _heartbeat(self, job: AgentJob, proc: asyncio.subprocess.Process) -> None:
        """Emit bounded progress while an otherwise-silent process is alive."""
        if self._progress_interval_secs <= 0:
            return
        while proc.returncode is None and job.status in _ACTIVE_STATUSES:
            await asyncio.sleep(self._progress_interval_secs)
            if (
                proc.returncode is None
                and job.status == STATUS_RUNNING
                and time.monotonic() - job._last_status >= self._progress_interval_secs
            ):
                generic = job.action in {"", "Starting", "Still working"}
                if generic and time.monotonic() - job._t0 < min(
                    1.0, self._progress_interval_secs * 3
                ):
                    continue
                self._apply_status(
                    job,
                    {
                        "state": STATE_IN_PROGRESS,
                        "action": "Still working" if generic else job.action,
                    },
                    force=True,
                )

    def _apply_status(self, job: AgentJob, status: dict, *, force: bool = False) -> None:
        """Fold normalized status into a job and emit one progress event."""
        if job.status == STATUS_CANCELLED:
            return  # output still draining after a cancel must not revive the job
        state = status["state"]
        before = (job.state, job.action, job.tool, job.step, job.last_completed_step)
        for field_name in (*_STATUS_TEXT_FIELDS, "step", "step_total"):
            if field_name in status:
                setattr(job, field_name, status[field_name])
        if state in _TERMINAL_STATES and "action" not in status and job.summary:
            job.action = job.summary
        job.state = state
        if state == STATE_WAITING:
            job.status = STATUS_WAITING
        elif state == STATE_BLOCKED:
            job.status = STATUS_BLOCKED
        elif state == STATE_COMPLETED:
            job.status = STATUS_DONE
        elif state == STATE_FAILED:
            job.status = STATUS_FAILED
        else:
            job.status = STATUS_RUNNING
        # Regression: this used to only fire once ("and not job.last_completed_step"),
        # so "Last completed" froze at the FIRST milestone and never advanced.
        # Update on every milestone, using the explicit field if the CLI gave one,
        # else its action text for this same status.
        if state == STATE_STEP_COMPLETED and "last_completed_step" not in status:
            job.last_completed_step = job.action
        elif state in _TERMINAL_STATES and not job.last_completed_step:
            # Backend never reported a milestone at all -- better to show the
            # final summary than a permanent "-" once the job is actually done.
            job.last_completed_step = job.summary or job.action
        job._last_status = time.monotonic()
        after = (job.state, job.action, job.tool, job.step, job.last_completed_step)
        if force or after != before:
            importance = (
                "attention"
                if state in {STATE_WAITING, STATE_BLOCKED}
                else "milestone"
                if state == STATE_STEP_COMPLETED
                else "progress"
            )
            self._emit_job(job, "progress", importance=importance)
            logger.info(f"Agent job {job.job_id} [{job.agent}] {job.state}: {job.action}")

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        """Ask the process to stop, escalating to a hard kill after the grace."""
        if proc.returncode is not None:
            return
        if sys.platform == "win32":
            # Several agent CLIs are command wrappers that spawn a Node/Python
            # child which inherits stdout. Terminating only the wrapper leaves
            # that child alive and the stream reader never sees EOF, so RAP
            # falsely acknowledges cancellation without a terminal job event.
            # This PID belongs to the subprocess we started for this job.
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(proc.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=self._kill_grace_secs + 5.0)
                await asyncio.wait_for(proc.wait(), timeout=self._kill_grace_secs + 5.0)
                return
            except (OSError, ProcessLookupError, TimeoutError):
                # Fall back to the portable direct-child path below. It still
                # handles a CLI that exited between the status check and kill.
                pass
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), self._kill_grace_secs)
        except TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                return
            # Reap the killed child so its transport is actually closed.
            await proc.wait()

    def _emit_job(self, job: AgentJob, event: str, **extra) -> None:
        payload = {
            "type": "agent_job",
            "event": event,
            "job_id": job.job_id,
            "agent": job.agent,
            "machine": job.machine,
            "task": job.task,
            "status": job.status,
            "state": job.state,
            "action": job.action,
            "tool": job.tool,
            "step": job.step,
            "step_total": job.step_total,
            "last_completed_step": job.last_completed_step,
            "summary": job.summary,
            "result": job.result,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "failure_kind": job.failure_kind,
            "failure_detail": job.failure_detail,
            "result_is_fallback": job.result_is_fallback,
            "model_label": job.model_label,
            "answered_model": job.answered_model,
            "model_failovers": list(job.model_failovers),
            "host_modified": job.host_modified,
            "elapsed_secs": job.secs
            if job.secs is not None
            else round(time.monotonic() - job._t0, 1),
            "announce_start": job.announce_start,
            "internal": job.internal,
            "cwd": job.cwd or "",
            "consult_depth": job.consult_depth,
            **extra,
        }
        try:
            self._on_event(payload)
        except Exception as e:  # a broken GUI callback must never kill a job
            logger.warning(f"agent on_event raised: {e}")
