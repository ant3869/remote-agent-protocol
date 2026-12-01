"""Voice command parsing -- deterministic delegation triggers.

Why this exists: the LLM will happily *say* "sure, I'll send that to Hermes"
while dispatching absolutely nothing (see gui_boot.log, 17:27, the Great File
That Never Was). Task dispatch must be code, not vibes. This module spots
imperative delegation phrases in the user's transcript BEFORE the LLM sees
them, so the session can actually start the job.

Pure functions only -- no pipecat imports, fully unit-testable.
"""

import functools
import re
from collections.abc import Iterable

# Leading fluff we tolerate before the actual command verb.
_FILLERS = (
    "hey jess",
    "jess",
    "listen to me",
    "okay",
    "ok",
    "so",
    "please",
    "can you",
    "could you",
    "would you",
    "will you",
)

# Imperative verbs that start a delegation. Question forms ("did you ask...",
# "is hermes...") never survive filler-stripping into one of these, which is
# exactly how we avoid false positives on chatter ABOUT agents.
# "run"/"send"/"dispatch" earned their place from live sessions: "run hermes
# only and have it look into code puppy" was parsed as no delegation at all,
# so the request went to the agent it was ABOUT rather than the one named
# (jess_agent_history 2026-08-12 01:53).
_VERBS = ("ask", "tell", "have", "get", "use", "run", "send", "dispatch")

_TRAILING_PUNCTUATION = ".!?,;: "

# The host supplies its local clock in the persona context on every turn, so
# asking for it does not require a slow or failure-prone tool-agent round trip.
# Keep this deliberately anchored: "what time does the store open?" is a
# lookup, while "what time is it?" is a question about the host clock.
_LOCAL_RUNTIME_TIME_QUERY_RE = re.compile(
    r"(?:what(?:'s| is)?|tell me|(?:can|could|would|will) you tell me|do you know|give me)\s+"
    r"(?:(?:what\s+)?(?:the\s+)?)?"
    r"(?:(?:current|local|today'?s)\s+)?(?:time|date|day)"
    r"(?:\s+(?:is\s+it|it\s+is))?(?:\s+right\s+now|\s+today)?"
)

# Implicit delegation: no agent named, but the request is clearly "go DO a
# thing in the real world", not chat. Two tiers keep false positives out:
#   * standalone verbs -- inherently imply web/system action, no keyword needed
#   * action verbs     -- only delegate when paired with a real-world keyword
# so "write me a poem" stays with Jess but "write a file on my desktop" ships.
_STANDALONE_VERBS = (
    "search for",
    "search the web",
    "search online",
    "look up",
    "google",
    "browse",
    "download",
    "install",
    "uninstall",
    "back up",
    "backup",
)
_ACTION_VERBS = (
    "write",
    "create",
    "make",
    "save",
    "put",
    "find",
    "check",
    "delete",
    "remove",
    "move",
    "copy",
    "rename",
    "organize",
    "organise",
    "clean",
    "run",
    "execute",
    "open",
    "list",
    "search",
)
# Live-data tier: information that is ALWAYS stale in the model (it has no
# internet), so any request framed around these nouns must delegate -- even
# question forms, which the question guard would otherwise keep as chat.
# ("Give me the storm forecast for Bentonville" got a confidently invented
# forecast, jess_runtime.log 2026-07-04 23:26. Never again.) Past-tense
# openers ("did you check the weather") still stay chat: they ask about
# history, not for data.
_LIVE_DATA_KEYWORDS = (
    "weather",
    "forecast",
    "temperature",
    "humidity",
    "news",
    "headline",
    "price",
    "stock",
    "traffic",
)
_LIVE_REQUEST_WORDS = (
    "give",
    "get",
    "tell",
    "show",
    "check",
    "find",
    "look",
    "fetch",
    "pull",
    "grab",
    "read",
    "update",
    "what",
    "what's",
    "whats",
    "how",
    "how's",
    "hows",
    "when",
    "where",
)
_PAST_QUESTION_STARTS = ("did", "was", "were", "has", "had", "have", "does", "do", "am")
_PAST_TIME_WORDS = frozenset({"earlier", "yesterday", "before", "already", "last", "ago"})

# Travel duration is live data that names none of the live-data nouns: "how long
# will it take me to get to work" has no "traffic" or "weather" in it, so it
# reached the classifier, which invented "calculate travel time to the user's
# workplace" -- discarded as ungrounded, leaving the model to answer a routing
# question from memory. Recognised deterministically instead.
_TRAVEL_DURATION_RE = re.compile(
    # A named travel duration, a journey verb, or a destination. Not "how long
    # is this going to take you", which asks about the work in hand.
    r"\b(?:travel|drive|driving|commute) time\b|\beta\b"
    r"|\bhow (?:long|far)\b[^.?]*\b(?:drive|driving|walk|commute|traffic)\b"
    r"|\bhow long\b[^.?]*\bto get (?:to|there)\b"
)

# The persona has no access to anything -- no internet, no files, no accounts
# -- so any question about access ("do you have access to my email?") can
# only be answered by the tool agent checking real state, never by the
# model guessing. Unlike the live-data tier, this ignores _PAST_QUESTION_STARTS
# entirely: "do you have access..." and "have you got access..." both open
# with words in that list, but neither is asking about history.
# (jess_runtime.log 2026-07-06 01:57 -- answered from the model's own head
# instead of checking. Never again.)
_ACCESS_WORDS = ("access", "accessing", "accessed", "accesses")

# Singular forms only -- matching strips a trailing "s" from each word, so
# "repositories"/"files"/"downloads" all land. (Lesson learned the hard way:
# "Find trending GitHub repositories" sailed straight past the old list and
# Jess INVENTED five repos. See gui_boot.log 18:29. Never again.)
# Nouns that mean an installable/enablable capability, not an end task.
_CAPABILITY_NOUNS = (
    "skill",
    "package",
    "plugin",
    "plug-in",
    "tool",
    "library",
    "extension",
    "addon",
    "add-on",
    "module",
    "dependency",
    "mcp",
    "cli",
    "utility",
    "app",
    "application",
    "program",
)
_CAPABILITY_STATE_KEYWORDS = ("installed", "uninstalled", "missing", "enabled", "disabled")

_TASK_KEYWORDS = (
    "file",
    "folder",
    "desktop",
    "drive",
    "disk",
    "email",
    "inbox",
    "mail",
    "web",
    "internet",
    "online",
    "website",
    "browser",
    "download",
    "document",
    "repo",
    "repository",
    "repositorie",
    "github",
    "gitlab",
    "git",
    "code",
    "script",
    *_CAPABILITY_NOUNS,
    "computer",
    "pc",
    "system",
    "schedule",
    "calendar",
    "zip",
    "url",
    "link",
    "site",
    "page",
    "news",
    "weather",
    "trending",
    "stock",
    "price",
    # Live/location lookups -- "find the closest fireworks stand" is a
    # real-world task, not chat, even though nothing filesystem-y is named.
    "direction",
    "map",
    "route",
    "address",
    "location",
    "place",
    "nearby",
    "closest",
    "nearest",
    "store",
    "shop",
    "restaurant",
    "cafe",
    "station",
    "hotel",
    "flight",
    "ticket",
)


def _strip_fillers(lowered: str) -> str:
    changed = True
    while changed:
        changed = False
        for filler in _FILLERS:
            if lowered.startswith(filler + " ") or lowered.startswith(filler + ","):
                lowered = lowered[len(filler) :].lstrip(", ")
                changed = True
        # Any wake phrase, not just this project's original persona name:
        # the transcript keeps it ('hey jarvis. run hermes...'), and it used
        # to ride along into the task text handed to the agent.
        stripped = re.sub(r"^hey\s+\w+[.,!]*\s+", "", lowered)
        if stripped != lowered:
            lowered = stripped.lstrip(", ")
            changed = True
    # Whisper-style transcripts commonly put a hesitation between the command
    # verb and its object ("check uh the status of Hermes").  For command
    # matching it carries no meaning, but leaving it in breaks otherwise
    # anchored local-control grammar and sends a health question to the LLM.
    lowered = re.sub(r"\b(?:uh|um|erm|er|ah)\b", "", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def is_local_runtime_time_query(text: str) -> bool:
    """True when the user asks for the host's current time, date, or day.

    The pattern is intentionally a full utterance match, so questions about a
    shop's hours, travel time, or an event date continue to use live lookup.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    lowered = re.sub(r"^please\s+", "", lowered)
    return _LOCAL_RUNTIME_TIME_QUERY_RE.fullmatch(lowered) is not None


def agent_selection_constraints(text: str, aliases: dict[str, str]) -> tuple[set[str], bool]:
    """Return excluded backends and whether an unspecified alternative was requested."""
    lowered = re.sub(r"[-_]+", " ", text.lower())
    excluded = set()
    for alias, backend in aliases.items():
        name = re.escape(alias)
        if re.search(
            rf"\b(?:not|except|excluding|other than|instead of|anything but)\s+"
            rf"(?:the\s+)?{name}\b|"
            rf"\b(?:do not|don't|dont|never)\s+(?:use|ask|tell|choose|pick|send|give|assign)"
            rf"\b[^.!?;]{{0,45}}\b{name}\b",
            lowered,
        ):
            excluded.add(backend)
    different = bool(
        re.search(
            r"\b(?:(?:a\s+)?different\s+agent|another\s+agent|(?:someone|somebody|anyone)\s+else)\b",
            lowered,
        )
    )
    return excluded, different


def needs_agent_selection(text: str, backends: dict, aliases: dict[str, str]) -> bool:
    """Whether coordinator clarification is needed before selecting an executor."""
    excluded, different = agent_selection_constraints(text, aliases)
    if not excluded and not different:
        return False
    explicit = parse_delegation(text, backends, aliases)
    if explicit and explicit[0] not in excluded:
        return False
    return named_backend(text, backends, aliases) is None


def _transposed_edit_distance(a: str, b: str) -> int:
    """Levenshtein distance with adjacent transpositions counted as one edit.

    No third-party dependency for one narrow use: catching a common
    speech-to-text mis-transcription of an agent's name (e.g. "hemres" for
    "hermes", a single adjacent-letter swap) that an exact word-boundary
    match cannot, without also catching a genuinely different word like
    "codexes" (two insertions from "codex", not a transposition).
    """
    prev2: list[int] | None = None
    prev1 = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev1[j] + 1, curr[j - 1] + 1, prev1[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                curr[j] = min(curr[j], prev2[j - 2] + 1)
        prev2, prev1 = prev1, curr
    return prev1[len(b)]


def _fuzzy_named_backend(
    lowered: str, backends: dict, aliases: dict[str, str], excluded: set[str]
) -> str | None:
    """Catch a transcription slip that ``named_backend``'s exact match cannot (e.g. "hemres" for "hermes").

    Deliberately narrow: single-word aliases only (a phrase like "code
    puppy" has too many ways to garble to fuzzy-match safely), a length
    floor on both sides (a one-edit match on a very short word is
    coincidence, not recognition), and no guess at all when more than one
    alias ties -- a wrong guess here would silently dispatch to the wrong
    agent, exactly the failure mode this module exists to prevent.
    """
    words = re.findall(r"[a-z0-9]+", lowered)
    candidates: set[str] = set()
    for alias, backend in aliases.items():
        if " " in alias or len(alias) < 5 or backend not in backends or backend in excluded:
            continue
        for word in words:
            if len(word) >= 5 and _transposed_edit_distance(word, alias) <= 1:
                candidates.add(backend)
                break
    return candidates.pop() if len(candidates) == 1 else None


def named_backend(text: str, backends: dict, aliases: dict[str, str]) -> str | None:
    """Return a positively named backend, excluding negated agent references.

    ``parse_delegation`` only understands rigid command grammars; this is the
    looser complement for tiers that already decided *something* should run and
    only need to know WHICH agent the user actually named ("maybe code puppy
    could fix it"). Longest alias first so "code puppy" beats "puppy", and
    word boundaries so "codexes" never summons codex.
    """
    lowered = re.sub(r"[-_]+", " ", text.lower())
    excluded, _ = agent_selection_constraints(text, aliases)
    for alias in sorted(aliases, key=len, reverse=True):
        if not re.search(rf"\b{re.escape(alias)}\b", lowered):
            continue
        backend = aliases[alias]
        if backend in backends and backend not in excluded:
            return backend
    return _fuzzy_named_backend(lowered, backends, aliases, excluded)


def parse_delegation(
    text: str,
    backends: dict,
    aliases: dict[str, str],
) -> tuple[str, str] | None:
    """Return (backend_name, task) if ``text`` is a spoken delegation command.

    Grammar (case-insensitive):
        [filler...] <ask|tell|have|get> <agent-alias> [to] <task>

    Returns None for anything else -- questions about agents, chit-chat,
    unknown agents, or empty tasks all fall through to the normal LLM path.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))

    # Direct address is common in speech ("Code Puppy, write the tests"). The
    # comma is deliberate: without it, status chatter such as "Hermes is still
    # working" would become an accidental command. "@alias" is the typed form,
    # where the agent's own id ("@code-puppy") works too.
    targets = {**{name: name for name in backends}, **aliases}
    for alias in sorted(targets, key=len, reverse=True):
        prefix = next((p for p in (f"{alias},", f"@{alias} ") if lowered.startswith(p)), None)
        if prefix is None:
            continue
        backend = targets[alias]
        task = lowered[len(prefix) :].strip(_TRAILING_PUNCTUATION)
        if re.match(r"^(?:are|is|did|have) you\b", task) and re.search(
            r"\b(?:working|done|finished|complete)\b", task
        ):
            return None
        if backend in backends and task:
            return backend, task
        return None

    verb = next((v for v in _VERBS if lowered.startswith(v + " ")), None)
    if verb is None:
        return None
    rest = lowered[len(verb) :].lstrip()

    # Longest alias first so "laptop hermes" wins over "hermes".
    for alias in sorted(aliases, key=len, reverse=True):
        if rest == alias or rest.startswith(alias + " "):
            backend = aliases[alias]
            if backend not in backends:
                return None
            task = rest[len(alias) :].strip()
            if task == "to":
                task = ""
            elif task.startswith("to "):
                task = task[3:]
            task = task.strip(_TRAILING_PUNCTUATION)
            return (backend, task) if task else None
    return None


def model_provider_aliases(providers: Iterable[str]) -> dict[str, str]:
    """Spoken forms of provider keys: "openrouter" is also "open router".

    Speech-to-text splits compound brand names unpredictably, so each key is
    accepted as written, with separators as spaces, and with a leading
    "open" split off.
    """
    spoken: dict[str, str] = {}
    for provider in providers:
        key = provider.strip().lower()
        if not key:
            continue
        spaced = re.sub(r"[-_.]+", " ", key)
        for form in {key, spaced, re.sub(r"^open(?=\w)", "open ", spaced)}:
            spoken.setdefault(form, provider)
    return spoken


def parse_model_switch(
    text: str, aliases: dict[str, str], providers: Iterable[str] = ("openai",)
) -> tuple[str | None, str, bool] | None:
    """Parse a spoken provider/model switch, optionally naming an agent.

    ``providers`` are the provider keys configured in AGENT_MODEL_TARGETS;
    only those are recognized, so a switch can't name a target that doesn't
    exist.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    if not re.search(r"\b(?:change|switch|use)\b", lowered):
        return None
    provider_aliases = model_provider_aliases(providers)
    provider = next(
        (
            provider_aliases[spoken]
            for spoken in sorted(provider_aliases, key=len, reverse=True)
            if re.search(rf"\b{re.escape(spoken)}\b", lowered)
        ),
        None,
    )
    if provider is None:
        return None
    agent = next(
        (
            aliases[alias]
            for alias in sorted(aliases, key=len, reverse=True)
            if re.search(rf"\b{re.escape(alias)}\b", lowered)
        ),
        None,
    )
    retry = bool(re.search(r"\b(?:retry|rerun|try again|run again)\b", lowered))
    return agent, provider, retry


def is_retry_request(text: str) -> bool:
    """True for a short command to rerun the last recoverable agent task."""
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    return bool(
        re.fullmatch(
            r"(?:retry|rerun|try|run)(?: (?:that|the))?(?: (?:task|request))?(?: again)?",
            lowered,
        )
    )


def parse_agent_control(
    text: str, backends: dict, aliases: dict[str, str]
) -> tuple[str, str | None] | None:
    """Parse local commands that inspect or change agent orchestration."""
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    if lowered in {"list agents", "list my agents", "what agents are available"}:
        return "list", None
    if lowered in {
        "what is my default agent",
        "what's my default agent",
        "which agent is default",
    }:
        return "get_default", None
    match = re.fullmatch(r"(?:make|set|use) (.+?) (?:as )?my default agent", lowered)
    if match:
        backend = aliases.get(match.group(1))
        if backend in backends:
            return "set_default", backend
    return None


def parse_agent_cancel(text: str, aliases: dict[str, str]) -> tuple[str | None, bool] | None:
    """Parse a command to cancel active delegated work, optionally by agent."""
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    # Spoken cancels rarely lead with the verb ("No, just cancel...", "I want
    # you to cancel..."); peel the polite/corrective preamble before anchoring.
    lowered = re.sub(
        r"^(?:no[,.! ]+|please[, ]+|just[, ]+|i (?:want|need) you to[, ]+"
        r"|(?:can|could|would) you(?: please)?[, ]+)+",
        "",
        lowered,
    )
    # The executor wrapper does not change ownership of cancellation. RAP
    # cancels the referenced work itself, even when asked to use another agent.
    names = "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
    wrapper = re.match(
        rf"^(?:then\s+)?(?:use|ask|tell|have|get)\s+"
        rf"(?:(?:an?\s+)?(?:other|different)\s+agent|another\s+agent|{names})\s+"
        rf"(?:to\s+)?(?P<command>(?:cancel|stop|abort|terminate|halt)\b.*)$",
        lowered,
    )
    if wrapper:
        lowered = wrapper.group("command")
    # "Terminate" and "kill" are how an operator talks about a process, and
    # they used to fall through to delegation: "terminate claude-code process"
    # became a *task for claude-code*, which sat there until its inactivity
    # timeout (jess_agent_history 2026-08-08 19:20, 19:32).
    if not re.match(r"^(?:cancel|stop|abort|end|terminate|kill|halt|shut ?down|quit)\b", lowered):
        return None
    # Aliases are spoken forms ("code puppy"); the same name is often typed as
    # the backend id ("code-puppy"). Match either.
    lowered = re.sub(r"[-_]+", " ", lowered)
    agent = next(
        (
            aliases[alias]
            for alias in sorted(aliases, key=len, reverse=True)
            if re.search(rf"\b{re.escape(alias)}\b", lowered)
        ),
        None,
    )
    all_jobs = bool(re.search(r"\b(?:all|every|everything)\b", lowered))
    has_work_noun = bool(re.search(r"\b(?:agent|job|task|process)(?:es|s)?\b", lowered))
    if agent is None and not has_work_noun:
        # Bare follow-ups are normal speech after the user already named work:
        # "cancel it", "stop them", or even "no, cancel. cancel that". Accept
        # only pronoun/filler residue; a meaningful object such as "the meeting"
        # remains ordinary chat rather than becoming an accidental agent kill.
        residue = re.sub(
            r"\b(?:cancel|stop|abort|end|terminate|kill|halt|shut ?down|quit)\b", " ", lowered
        )
        residue = re.sub(r"[^a-z0-9]+", " ", residue)
        residue = re.sub(
            r"\b(?:it|that|this|them|those|these|all|every|everything|of|the|now|please|just)\b",
            " ",
            residue,
        )
        if residue.strip():
            return None
    return agent, all_jobs


# "Are they there?" asked about the agents as a group. Deliberately separate
# from a progress question: this is about which backends can take work at all,
# not about what any of them is currently doing.
_ROLLCALL_VERBS = re.compile(
    r"\b(?:ping|roll ?call|check(?: on| in with)?|test|reach|contact|poll"
    r"|online|offline|available|responding|respond|reachable|alive|up|working|ready|status)\b"
)
_ROLLCALL_SCOPE = re.compile(r"\b(?:all|every|each|which|what|who|any of)\b")
_AGENT_NOUNS = re.compile(r"\b(?:agents?|backends?|bots?|helpers?|machines?)\b")
_DIAGNOSTIC_TERMS = re.compile(
    r"\b(?:diagnostic|diagnose|broken|busy|pinging|rate[ -]?limited|quota|capacity|"
    r"authentication|auth|needs? updating|updated|update needed|available update|"
    r"full (?:agent )?(?:status|report))\b"
)
_ACTUAL_RESPONSE_TERMS = re.compile(
    r"\b(?:actually respond(?:ing)?|actual response|confirm (?:an )?response|"
    r"self[ -]?check)\b"
)
_OPENCLAW_AUTH_TERMS = re.compile(
    r"\b(?:re[ -]?auth(?:enticate|entication)?|auth(?:enticate|entication)?|"
    r"log[ -]?in|sign[ -]?in)\b"
)
_COMMAND_REQUEST_TERMS = re.compile(r"\b(?:command|line|what|which|how|run)\b")

# This command is verified against the installed OpenClaw CLI.  ``--force``
# is intentionally absent: reauthentication should not remove an existing
# profile unless the operator explicitly asks to replace it.
OPENCLAW_OPENAI_REAUTH_GUIDANCE = (
    "Run `openclaw models auth login --provider openai --device-code`. "
    "If you need to replace a stuck or cached profile, append `--force`."
)


# Liveness asked about one named agent: the agent is the *object* of the check,
# not the one doing it. "Ping code-puppy" is this; "have code-puppy ping the
# server" is not, and the difference is whether anything follows the name.
# The wrapping people put in front of a spoken request. Stripped before the
# liveness patterns run, which anchor on the verb and cannot see past it.
_POLITE_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay|so|well|now)\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?"
    r"|please\s+"
    r"|i(?:'d like|d like| want| need)(?:\s+you)?\s+to\s+"
    r"|all\s+i\s+want(?:ed)?(?:\s+you)?\s+to\s+do\s+is\s+"
    r"|just\s+"
    r"|go\s+(?:ahead\s+and\s+)?"
    r")+"
)
_LIVENESS_NOUNS = r"(?:availability|status|response|responsiveness|activity|health|state)"
_LIVENESS_STATES = (
    # "running" is how people actually ask this out loud, and its absence sent
    # "tell me if it was running" to an agent instead of answering it here.
    r"(?:online|offline|up|alive|awake|available|responding|responsive|working"
    r"|running|live|ok|okay|ready|there|active|functioning|operational)"
)
_LIVENESS_QUALIFIER = r"(?:\s+(?:correctly|properly|normally|as\s+expected))?"


def parse_agent_rollcall(text: str, aliases: dict[str, str]) -> tuple[str | None] | None:
    """Parse "are the agents there?", for all of them or one by name.

    Returns a one-tuple holding the named agent (or None for every agent), or
    None when this is not a liveness question at all.

    Every one of these used to be delegated. An agent cannot see its peers and
    cannot meaningfully report on itself, so the job either returned nothing or
    hung until its inactivity timeout -- the largest single group of failed jobs
    in this project's history. RAP can answer it directly, so it does.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    # Spoken aliases are written as words ("code puppy") but the same name is
    # typed as the backend id ("code-puppy"); match either.
    lowered = re.sub(r"[-_]+", " ", lowered)
    # Nobody says "ping openclaw" out loud; they ask for it. The patterns below
    # anchor on the verb, so politeness in front of it hid the question, and the
    # check was delegated to the very agent being asked about -- which a broken
    # one cannot answer (jess_runtime.log 2026-09-15T06:42).
    lowered = _POLITE_LEAD.sub("", lowered).strip()
    if not lowered:
        return None
    excluded, different = agent_selection_constraints(text, aliases)
    if (excluded or different) and re.match(r"^(?:ping|check|test|poll)\b", lowered):
        if _AGENT_NOUNS.search(lowered):
            return (None,)
    if _AGENT_NOUNS.search(lowered) and _ROLLCALL_SCOPE.search(lowered):
        if _ROLLCALL_VERBS.search(lowered):
            return (None,)
        return None
    # "Check if Hermes and OpenClaw are currently working" is a status read
    # about two peers, not an instruction for either peer to investigate the
    # other.  Use the full roll call here; this parser intentionally returns
    # one target or the all-agents sentinel, and the coordinator owns the
    # evidence for every configured harness.
    named_agents = {
        aliases[alias] for alias in aliases if re.search(rf"\b{re.escape(alias)}\b", lowered)
    }
    multi_target_liveness = re.fullmatch(
        rf"(?:(?:is|are)\s+|check(?:\s+(?:if|whether))?\s+|"
        rf"(?:tell me|let me know)(?:\s+(?:if|whether))?\s+)"
        rf".+?(?:\s+(?:is|are))?(?:\s+(?:still|currently))?\s+{_LIVENESS_STATES}"
        rf"{_LIVENESS_QUALIFIER}",
        lowered,
    )
    if len(named_agents) > 1 and multi_target_liveness:
        return (None,)
    for alias in sorted(aliases, key=len, reverse=True):
        name = re.escape(alias)
        patterns = (
            # A trailing "and confirm response" is still just the ping asked
            # politely; anything else after the name is real work for it.
            rf"^(?:ping|check(?: on| in on| in with| up on)?|look in on|test|poll"
            rf"|reach|contact)\s+(?:the\s+)?{name}"
            rf"(?:'s)?(?:\s+{_LIVENESS_NOUNS})*"
            # "and make sure it still works" is the same question restated, not
            # a second errand -- the usual way people ask for a liveness check.
            rf"(?:\s+and\s+(?:confirm|report|tell me|let me know|see|make sure)\b.*)?$",
            rf"^(?:is|are)\s+(?:the\s+)?{name}\s+(?:still\s+)?{_LIVENESS_STATES}"
            rf"{_LIVENESS_QUALIFIER}$",
            rf"^check\s+(?:if|whether)\s+(?:the\s+)?{name}\s+(?:is\s+)?"
            rf"(?:still\s+)?{_LIVENESS_STATES}{_LIVENESS_QUALIFIER}$",
            rf"^(?:tell me|let me know)\s+(?:if|whether)\s+(?:the\s+)?{name}\s+"
            rf"(?:is|was)\s+(?:still\s+)?{_LIVENESS_STATES}\b.*$",
            rf"^{name}(?:'s)?\s+{_LIVENESS_NOUNS}$",
            rf"^check\s+(?:the\s+)?{_LIVENESS_NOUNS}(?:\s+{_LIVENESS_NOUNS})*\s+(?:of|for|on)\s+"
            rf"(?:the\s+)?{name}$",
        )
        if any(re.fullmatch(pattern, lowered) for pattern in patterns):
            return (aliases[alias],)
    return None


def is_agent_liveness_followup(text: str) -> bool:
    """Recognize a correction of the immediately preceding liveness request.

    This is deliberately context-free: callers must require a remembered
    named target before acting on it.  That lets "check again" remain a RAP
    control-plane request without turning an unrelated later sentence into a
    health check.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    lowered = re.sub(r"[-_]+", " ", lowered)
    lowered = re.sub(r"[,;]+", " ", lowered)
    lowered = re.sub(r"\s+", " ", lowered).strip()
    return any(
        re.fullmatch(pattern, lowered) is not None
        for pattern in (
            r"(?:please\s+)?(?:check|test|try|verify|confirm)(?:\s+(?:it|that|them))?\s+again",
            r"(?:no\s+)?(?:i\s+)?(?:need|want)\s+(?:you|rap|the\s+(?:app|system))\s+to\s+"
            r"(?:check|test|verify|confirm)\b.*",
            r"(?:(?:jesus\s+christ|no)\s+)*(?:you|rap|the\s+(?:app|system))\s+"
            r"(?:do|check|test|verify)(?:\s+(?:it|that|them))?",
        )
    )


def is_agent_response_check_followup(text: str) -> bool:
    """Whether a short follow-up asks what the remembered response check means.

    Callers must pair this with a named liveness target. It keeps questions
    such as "is it returning an all-clear?" grounded in RAP's recorded state
    instead of asking the chat model to interpret it.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    lowered = re.sub(r"[-_]+", " ", lowered)
    lowered = re.sub(r"[,;]+", " ", lowered)
    lowered = re.sub(r"\s+", " ", lowered).strip()
    return any(
        re.fullmatch(pattern, lowered) is not None
        for pattern in (
            r"(?:what does (?:that|it) mean|what does that tell (?:us|you)|explain (?:that|it))",
            r"(?:is|are) (?:it|they|the check) (?:still )?(?:in (?:the )?process|running|pending)\b.*",
            r"(?:is|are) (?:it|they|the check)\b.*(?:returning|all clear|response)\b.*",
        )
    )


def parse_agent_diagnostic(text: str, aliases: dict[str, str]) -> tuple[str | None, bool] | None:
    """Parse an evidence request before it can become delegated work.

    The boolean asks RAP to start a harmless fixed-response self-check.  A
    normal diagnostic refreshes installation and RAP-job evidence only; it
    never implies a harness replied to a real prompt.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    lowered = re.sub(r"[-_]+", " ", lowered)
    lowered = _POLITE_LEAD.sub("", lowered).strip()
    if not lowered:
        return None
    # Explicit delegation grammar wins over diagnostic words inside the task.
    # This covers both "Ask Codex ..." and direct address such as
    # "Codex, diagnose why the server is not responding" without duplicating
    # the canonical parser's alias/verb rules here.
    configured = {backend: None for backend in aliases.values()}
    if parse_delegation(text, configured, aliases) is not None:
        return None
    named = next(
        (
            aliases[alias]
            for alias in sorted(aliases, key=len, reverse=True)
            if re.search(rf"\b{re.escape(alias)}\b", lowered)
        ),
        None,
    )
    actual_response = bool(_ACTUAL_RESPONSE_TERMS.search(lowered))
    diagnostic = bool(_DIAGNOSTIC_TERMS.search(lowered))
    if not (actual_response or diagnostic):
        return None
    if named is None and not _AGENT_NOUNS.search(lowered):
        return None
    return named, actual_response


def is_openclaw_auth_command_request(text: str, aliases: dict[str, str]) -> bool:
    """Whether the user wants the local OpenClaw sign-in command, not a probe.

    An authentication word is otherwise a useful diagnostic signal, but a
    request for the *command* to sign in must stay local.  Treating it as a
    health check both avoids the answer and can launch an unrelated agent job.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    lowered = re.sub(r"[-_]+", " ", lowered)
    names = [
        alias
        for alias, backend in aliases.items()
        if backend == "openclaw" and re.search(rf"\b{re.escape(alias)}\b", lowered)
    ]
    return bool(
        names and _OPENCLAW_AUTH_TERMS.search(lowered) and _COMMAND_REQUEST_TERMS.search(lowered)
    )


_STATUS_PHRASES = re.compile(
    r"\b(?:update on|status|progress|how far along|any update"
    r"|how(?:'s| is) (?:it|that) (?:going|coming)"
    r"|how many\b[^.?!]{0,30}\b(?:running|active|working|going|left)"
    r"|(?:is|are)\b[^.?!]{0,20}\b(?:anything|any(?:one)?)\b[^.?!]{0,20}\b(?:still\s+)?"
    r"(?:running|active|working))\b"
)


def parse_agent_status(text: str, aliases: dict[str, str]) -> tuple[str | None] | None:
    """Parse a spoken request for progress on delegated work.

    Returns a one-tuple carrying the named agent (or None for "any"), or None
    when the utterance is not a status question. Live sessions showed these
    being treated as brand-new tasks, spawning a job per polite follow-up.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    # A direct question about a named agent's work is a local status read, not
    # a request to send that agent more work. Keep it outside the broader
    # status phrase gate so natural wording such as "What is Hermes working
    # on?" cannot fall through to semantic delegation.
    for alias in sorted(aliases, key=len, reverse=True):
        name = re.escape(alias)
        if re.fullmatch(
            rf"(?:what(?:'s| is)?|tell me)\s+(?:the\s+)?{name}\s+"
            rf"(?:currently\s+)?working\s+on",
            lowered,
        ):
            return (aliases[alias],)
    if re.fullmatch(r"how\s+far\s+along\s+is\s+it", lowered):
        return (None,)
    if not _STATUS_PHRASES.search(lowered):
        return None
    agent = next(
        (
            aliases[alias]
            for alias in sorted(aliases, key=len, reverse=True)
            if re.search(rf"\b{re.escape(alias)}\b", lowered)
        ),
        None,
    )
    if agent is None and not re.search(r"\b(?:agent|job|task)s?\b", lowered):
        return None
    return (agent,)


def parse_agent_redirect(text: str, aliases: dict[str, str]) -> str | None:
    """Return the destination agent for a request to move the active RAP job."""
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    excluded, _ = agent_selection_constraints(text, aliases)
    for alias in sorted(aliases, key=len, reverse=True):
        if aliases[alias] in excluded:
            continue
        name = re.escape(alias)
        if re.search(
            rf"(?:^|[.!?;]\s*)(?:redirect|move|transfer|give|send|assign)\s+"
            rf"(?:(?:that|this|the\s+current)\s+"
            rf"(?:task|job|work)|it)\s+(?:over\s+)?to\s+(?:the\s+)?{name}(?:$|[.!?;])",
            lowered,
        ):
            return aliases[alias]
    return None


def parse_task_correction(text: str) -> str | None:
    """Return a correction aimed at the newest pending or active agent task."""
    lowered = text.strip().lower().rstrip(_TRAILING_PUNCTUATION)
    prefixes = ("wait", "actually", "instead", "no")
    prefix = next(
        (
            item
            for item in prefixes
            if lowered == item or lowered.startswith((item + " ", item + ","))
        ),
        None,
    )
    if prefix is None:
        return None
    correction = lowered[len(prefix) :].lstrip(", ")
    if prefix == "no" and correction.startswith(("i don't", "i dont", "that's", "thats")):
        return None
    directive_words = ("use", "do", "make", "change", "switch", "instead", "don't", "do not")
    if not correction or not any(word in correction for word in directive_words):
        return None
    return correction


# First words that mean "question / statement about the past", never a command.
# Checked AFTER filler-stripping, so "can you find..." still delegates while
# "did you find..." stays chat.
_QUESTION_STARTS = (
    "did",
    "do",
    "does",
    "is",
    "are",
    "was",
    "were",
    "am",
    "what",
    "what's",
    "whats",
    "when",
    "where",
    "who",
    "why",
    "how",
    "which",
    "has",
    "have",
    "had",
    "should",
    "would",
    "could",
    "will",
)


def parse_implicit_task(text: str) -> str | None:
    """Return the task text if ``text`` is an unaddressed real-world command.

    Verbs and keywords are matched ANYWHERE in the utterance (word-boundary
    safe), because spoken commands come with endless preambles -- "go and find
    me...", "I want you to check..." (the old starts-with approach missed
    "Go and find me the top 5 trending github repos", gui_boot.log 18:39).
    A question-word guard on the FIRST word keeps chat as chat:
    "did you write the file yet?" -> None. Live-data requests are the one
    exception -- "what's the weather?" is a lookup, not a conversation.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    if not lowered:
        return None
    first = lowered.split(" ", 1)[0]

    # A statement about the user's own future work isn't an instruction to an
    # agent, even when it contains action/task keywords.
    if first in {"i", "i'm", "im"} and "going to" in lowered:
        return None

    padded = f" {lowered.replace(',', ' ').replace('.', ' ')} "
    words: set[str] = set()
    for w in padded.split():
        words.add(w)  # raw form -- keeps irregulars like "news" intact
        if w.endswith("s"):
            words.add(w[:-1])  # naive singular -- catches files/repos/etc.

    # Current machine capability state is real-world data even when phrased as
    # a question ("are any useful skills missing?"). It never belongs to chat.
    if words & set(_CAPABILITY_NOUNS) and words & set(_CAPABILITY_STATE_KEYWORDS):
        return lowered

    if words & set(_ACCESS_WORDS):
        return lowered

    if (
        first not in _PAST_QUESTION_STARTS
        and words & set(_LIVE_DATA_KEYWORDS)
        and words & set(_LIVE_REQUEST_WORDS)
    ):
        return lowered

    if first not in _PAST_QUESTION_STARTS and _TRAVEL_DURATION_RE.search(lowered):
        return lowered

    if first in _QUESTION_STARTS:
        return None
    if any(f" {phrase} " in padded for phrase in _STANDALONE_VERBS):
        return lowered
    if words & set(_ACTION_VERBS) and words & set(_TASK_KEYWORDS):
        return lowered
    return None


# ---------------------------------------------------------------------------
# Vague capability references -- "there's a package that does X, I don't
# remember what it's called, make sure we have it". The user means a specific
# installable thing they can't name; any rewrite into a plain action task
# destroys exactly that. (The YouTube-skill request became the generic task
# "Enable YouTube video watching on the computer" and the agent went off
# editing this repo for five minutes, jess_runtime.log 2026-07-05 12:35.
# Never again.)
# ---------------------------------------------------------------------------

# Phrases that signal the user cannot produce the exact name.
_NAME_UNCERTAINTY_PHRASES = (
    "don't remember",
    "dont remember",
    "can't remember",
    "cant remember",
    "don't recall",
    "dont recall",
    "can't recall",
    "cant recall",
    "forgot the name",
    "forget the name",
    "forgot its name",
    "forgot what",
    "forget what",
    "what it's called",
    "what its called",
    "what it was called",
    "what's it called",
    "whats it called",
    "not sure what",
    "not sure of the name",
    "no idea what",
    "no clue what",
    "i think it's called",
    "i think its called",
    "might be called",
    "called something like",
)


def is_past_reference(text: str) -> bool:
    """Whether this asks about work already done, rather than for new work.

    "Did you check the weather earlier", "did you ask hermes about the logs",
    "do you remember what I told you yesterday" -- all of these describe a real
    task, so a classifier reading the words alone answers agent_task and spawns
    a job for something the user was only asking about. The keyword tier has
    always applied this rule (_PAST_QUESTION_STARTS); this exposes it so the
    semantic tier can respect it too.

    Two deliberate exceptions, both cases where the same opener is a live check
    rather than a memory: asking about access ("do you have access to my
    email") and about installed capabilities ("do we have the yt-dlp package").
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    if not lowered:
        return False
    if lowered.split(" ", 1)[0] not in _PAST_QUESTION_STARTS:
        return False
    padded = f" {lowered.replace(',', ' ').replace('.', ' ')} "
    words = set(padded.split())
    if words & set(_ACCESS_WORDS):
        return False
    if words & set(_CAPABILITY_NOUNS) and words & set(_CAPABILITY_STATE_KEYWORDS):
        return False
    # The opener alone is not enough: "does the printer work" is a real check
    # somebody has to go and perform. What makes this a memory is that it asks
    # the assistant about its own past turn, or names a past moment.
    return bool(words & {"you", "your", "we"} or words & _PAST_TIME_WORDS)


def parse_capability_request(text: str) -> str | None:
    """Return the utterance verbatim if it names a capability only by description.

    Fires only when BOTH signals are present: a capability noun ("package",
    "skill", "plugin", ...) and a name-uncertainty phrase ("I forgot the
    name", "not sure what it's called", ...). Requests that name the thing
    outright ("install yt-dlp") don't match and take the normal routing path;
    neither does chat that is merely forgetful ("I saw a movie, can't
    remember what it's called").
    """
    stripped = text.strip()
    lowered = _strip_fillers(stripped.lower().rstrip(_TRAILING_PUNCTUATION))
    if not lowered:
        return None
    if not any(phrase in lowered for phrase in _NAME_UNCERTAINTY_PHRASES):
        return None
    words: set[str] = set()
    for w in lowered.replace(",", " ").replace(".", " ").split():
        words.add(w)
        if w.endswith("s"):
            words.add(w[:-1])  # naive singular, same trick as the keyword net
    if words & set(_CAPABILITY_NOUNS):
        return stripped
    return None


# Words that make up pure acknowledgments and reactions. An utterance of up to
# three of these ("thank you", "okay cool", "haha nice") is small talk by
# construction -- the intent router skips its classifier call entirely, which
# keeps the most common voice turns on the fast path.
_SMALLTALK_WORDS = {
    "thanks",
    "thank",
    "you",
    "okay",
    "ok",
    "cool",
    "nice",
    "great",
    "awesome",
    "sweet",
    "perfect",
    "yeah",
    "yep",
    "yes",
    "no",
    "nope",
    "nah",
    "sure",
    "haha",
    "lol",
    "wow",
    "whoa",
    "hi",
    "hello",
    "hey",
    "bye",
    "goodbye",
    "goodnight",
    "morning",
    "huh",
    "what",
    "why",
    "really",
    "seriously",
    "right",
    "alright",
    "fine",
    "good",
    "sorry",
    "oops",
    "hmm",
    "oh",
    "ah",
}


def is_smalltalk(text: str) -> bool:
    """True for short pure acknowledgments/reactions ("thank you", "what?").

    Deliberately conservative: at most three words and EVERY word must be in
    the small-talk lexicon, so "thank you for the forecast" and "okay do the
    thing" never match and still reach the real routing tiers.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    words = _WORD_RE.findall(lowered)
    return 0 < len(words) <= 3 and all(word in _SMALLTALK_WORDS for word in words)


# Stock phrases Whisper (and similar STT models) are known to hallucinate out
# of silence, room noise, or a clipped/interrupted turn -- captioning-corpus
# artifacts (video outros, subscribe prompts) rather than anything the user
# said. Matched against the FULL utterance (after filler-stripping), never a
# substring, so a genuine "thanks for watching that show with me" is untouched.
_STT_HALLUCINATION_PHRASES = {
    "thank you",
    "thank you for watching",
    "thanks for watching",
    "thank you so much for watching",
    "please subscribe",
    "subscribe",  # "please subscribe" minus the stripped "please" filler
    "don't forget to subscribe",
    "like and subscribe",
    "subscribe to my channel",
    "see you in the next video",
    "see you next time",
    "thanks for listening",
    "bye bye",
    "the end",
    "you",
}


def looks_like_stt_noise(text: str) -> bool:
    """True for a transcript that is very likely STT noise, not real speech.

    Two independent signals, either of which means there was nothing to act
    on: the whole utterance is one of a known set of hallucinated stock
    phrases (STT models recite these out of silence/room noise instead of
    returning nothing), or filler-stripping left no actual words at all (pure
    punctuation/breath sounds). Checked before the utterance ever reaches the
    intent classifier or any delegation parser -- there is no reading of
    "nothing" that should become a task.
    """
    lowered = _strip_fillers(text.strip().lower().rstrip(_TRAILING_PUNCTUATION))
    if not lowered:
        return True
    if lowered in _STT_HALLUCINATION_PHRASES:
        return True
    return not _WORD_RE.findall(lowered)


# Instructional / research framing around a destructive verb. "How to delete an
# account", "search the web for how to uninstall X", "what happens if I wipe the
# disk" are read-only lookups -- the agent researches, it does not destroy -- so
# a destructive word appearing inside one must NOT force a confirmation.
_INFORMATIONAL_LOOKUP_RE = re.compile(
    r"\b(?:how\s+to|how\s+(?:do|can|would|should|might)\s+(?:i|you|we)|"
    r"what\s+(?:happens|would\s+happen)\s+if|ways?\s+to|"
    r"guide\s+(?:to|on|for)|tutorial\s+(?:on|for)|learn\s+(?:how\s+)?to|"
    r"instructions?\s+(?:to|for|on|about))\b",
    re.IGNORECASE,
)


@functools.lru_cache(maxsize=8)
def _destructive_pattern(destructive_words: tuple[str, ...]) -> re.Pattern | None:
    """Compile the destructive vocabulary into one whole-word matcher.

    Matches each verb as a whole word with common inflections
    (delete/deletes/deleted/deleting) so imperative, past, and plural forms all
    trip -- but never a word that merely embeds the stem (skill, storm, dropbox,
    installer). Multi-word entries ("shut down") allow flexible whitespace.
    """
    parts = [re.escape(word.strip().lower()).replace(r"\ ", r"\s+") for word in destructive_words]
    parts = [part for part in parts if part]
    if not parts:
        return None
    return re.compile(r"\b(?:" + "|".join(parts) + r")(?:s|es|ed|d|ing)?\b", re.IGNORECASE)


# A credential named alongside a verb that puts it somewhere (a file, a note, a
# message). Reading or checking a secret is fine; writing it out is held,
# because a leaked token can't be unleaked.
_SECRET_RE = re.compile(
    r"\b(?:tokens?|api[\s_-]?keys?|passwords?|passphrases?|secrets?|credentials?|"
    r"private[\s_-]?keys?|ssh[\s_-]?keys?|access[\s_-]?keys?)\b",
    re.IGNORECASE,
)
_SECRET_EGRESS_RE = re.compile(
    r"\b(?:write|writes|writing|wrote|written|save|saves|saved|saving|put|puts|putting|"
    r"copy|copies|copied|copying|paste|pasted|pasting|store|stores|stored|storing|"
    r"export|exports|exported|exporting|send|sends|sent|sending|post|posts|posted|posting|"
    r"upload|uploads|uploaded|uploading|email|emails|emailed|emailing|share|shares|shared|"
    r"sharing|create|creates|created|creating)\b",
    re.IGNORECASE,
)

# Words that name an action without asking for it. A prohibition drops one verb,
# or a list only when it ends in "or" ("do not reply to, delete, or mark"), so
# "don't stop until you delete it" and "do not wait, delete the files" keep their
# real request. A state asked about ("check if X is installed") drops only up to
# its participle.
_VERB = r"[a-z]+(?:\s+(?:to|from|on))?"
_PROHIBITED_VERBS_RE = re.compile(
    rf"\b(?:do\s+not|don't|never)\s+(?:{_VERB}(?:,\s*{_VERB})*,?\s+(?:or|nor)\s+{_VERB}|{_VERB})"
)
_STATE_QUESTION_RE = re.compile(
    r"\b(?:if|whether)\s+[^,.;:()]*?\b(?:is|are|was|were|has\s+been|have\s+been)\s+"
    r"(?:not\s+|already\s+|still\s+)?[a-z]+e?d\b"
)


def _requested_actions(lowered: str) -> str:
    """``lowered`` without the actions it forbids or only asks about."""
    return _STATE_QUESTION_RE.sub(" ", _PROHIBITED_VERBS_RE.sub(" ", lowered))


def _moves_a_secret(task: str) -> bool:
    return bool(_SECRET_RE.search(task) and _SECRET_EGRESS_RE.search(task))


def requires_confirmation(
    backend: str,
    task: str,
    *,
    destructive_words: tuple[str, ...] = (),
) -> bool:
    """Whether an auto-parsed delegation must be confirmed before it runs.

    Picking a backend IS the risk acknowledgment -- an elevated backend (e.g.
    ``openclaw``, which auto-approves its own shell/file writes) no longer
    forces confirmation on top of that. The one remaining trigger is a
    *destructive* task: its text names a ``destructive_words`` verb like
    "delete"/"format"/"uninstall", regardless of which backend runs it --
    a false "needs confirming" costs one spoken sentence; a false "just do
    it" can wipe a folder.

    Two refinements keep this both safe and un-annoying:

    * Whole-word matching (see :func:`_destructive_pattern`) means a data-loss
      verb like "empty the recycle bin" or "kill the process" now trips, while
      lookalikes ("skill", "installer", "dropbox") no longer produce a spurious
      gate.
    * An *instructional* request about a destructive action ("how to delete an
      account") is a read-only lookup and is not gated -- unless the utterance
      itself opens with the destructive imperative ("delete everything, here's
      how"), which is a real command.

    Independently of the vocabulary, a task that writes or sends a credential
    somewhere ("put my token in a file") is held too. Actions a task forbids
    ("do not delete anything") or only asks about ("check if it is installed")
    are not requests and never trip the gate.
    """
    pattern = _destructive_pattern(tuple(destructive_words))
    lowered = (task or "").lower().strip()
    requested = _requested_actions(lowered)
    destructive = pattern is not None and pattern.search(requested) is not None
    if not destructive and not _moves_a_secret(requested):
        return False
    first_word = lowered.split(" ", 1)[0] if lowered else ""
    opens_with_action = bool(
        (pattern is not None and pattern.match(first_word)) or _SECRET_EGRESS_RE.match(first_word)
    )
    if _INFORMATIONAL_LOOKUP_RE.search(lowered) and not opens_with_action:
        return False
    return True


# Short replies that resolve a pending confirmation. Denials are checked FIRST
# and win ties ("okay no" -> deny), because the safe bias is to NOT run.
_DENY_WORDS = {
    "no",
    "nope",
    "cancel",
    "cancelled",
    "canceled",
    "stop",
    "deny",
    "denied",
    "abort",
    "aborted",
}
_DENY_PHRASES = ("don't", "do not", "never mind", "nevermind", "forget it")
_APPROVE_WORDS = {
    "yes",
    "yeah",
    "yep",
    "yup",
    "sure",
    "confirm",
    "confirmed",
    "approve",
    "approved",
    "proceed",
    "okay",
    "ok",
}
_APPROVE_PHRASES = ("do it", "go ahead", "please do", "sounds good", "go for it")
_APPROVE_OVERRIDES = ("no, do it", "no do it", "no, do that", "no do that", "want you to do that")
_WORD_RE = re.compile(r"[a-z']+")


def classify_confirmation_reply(text: str) -> str | None:
    """Classify a short reply to a pending confirmation.

    Returns ``"approve"``, ``"deny"``, or ``None`` when the utterance isn't a
    yes/no at all (so it falls through to Jess as normal conversation). Denials
    are matched before approvals so a hedged "yeah, no, cancel that" stops.
    """
    lowered = text.strip().lower().rstrip(_TRAILING_PUNCTUATION)
    if not lowered:
        return None
    if any(phrase in lowered for phrase in _APPROVE_OVERRIDES):
        return "approve"
    words = set(_WORD_RE.findall(lowered))
    if words & _DENY_WORDS or any(phrase in lowered for phrase in _DENY_PHRASES):
        return "deny"
    if words & _APPROVE_WORDS or any(phrase in lowered for phrase in _APPROVE_PHRASES):
        return "approve"
    return None
