"""Remote Agent Protocol -- all user-facing settings live here.

Edit this file (or .env, for anything read via ``_env``) to swap models,
voices, personality, and VAD sensitivity. No need to touch application code.
"""

import getpass
import json
import os
from pathlib import Path

from loguru import logger

# Repository root (the directory that holds .env and VERSION). Anchoring
# paths here keeps `python -m remote_agent_protocol` working from any CWD.
_ROOT = Path(__file__).resolve().parent.parent
# All runtime state (conversation memory, vector store, app state, job
# history, logs, diagnostics) lives under data/ -- gitignored as a whole.
DATA_DIR = _ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _env(name: str, default: str) -> str:
    """Read simple KEY=value overrides from environment or .env.

    ``RAP_ENV_FILE`` names a file to read instead of the repository's .env;
    set empty, no file is read (the test suite does this).
    """
    value = os.getenv(name)
    if value:
        return value
    env_file = os.getenv("RAP_ENV_FILE")
    path = _ROOT / ".env" if env_file is None else Path(env_file) if env_file else None
    if path is not None and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, raw = stripped.split("=", 1)
            if key.strip() == name:
                return raw.strip().strip('"').strip("'")
    return default


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean env/.env flag with friendly values."""
    raw = _env(name, "true" if default else "false").strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def _env_int_or_none(name: str) -> int | None:
    """Read an optional integer env/.env value; blank/missing means None."""
    raw = _env(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _parse_string_map(raw: str, name: str) -> dict[str, str]:
    """Parse an optional JSON object whose keys and values are strings."""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise ValueError(f"{name} must be a JSON object of string values")
    return value


def _parse_float_map(raw: str, name: str) -> dict[str, float]:
    """Parse an optional JSON object whose keys are strings and values are numbers."""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, (int, float)) and not isinstance(item, bool)
        for key, item in value.items()
    ):
        raise ValueError(f"{name} must be a JSON object of numeric values")
    return {key: float(item) for key, item in value.items()}


def _parse_host_map(raw: str, name: str) -> dict[str, dict[str, str]]:
    """Parse an optional JSON object of remote-host entries.

    Shape: ``{"laptop": {"url": "http://10.0.0.5:8790", "token": "..."}}``. The
    token may be omitted to fall back to the shared ``AGENT_REMOTE_TOKEN``.
    """
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(value, dict) or not all(
        isinstance(key, str)
        and isinstance(entry, dict)
        and isinstance(entry.get("url"), str)
        and entry.get("url", "").strip()
        and all(isinstance(item, str) for item in entry.values())
        for key, entry in value.items()
    ):
        raise ValueError(f"{name} must be a JSON object of {{'url': ..., 'token': ...}} entries")
    return value


def _parse_command_map(raw: str, name: str) -> dict[str, list[str]]:
    """Parse an optional JSON object of non-empty subprocess argument lists."""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(value, dict) or not all(
        isinstance(key, str)
        and isinstance(command, list)
        and command
        and all(isinstance(part, str) and part for part in command)
        for key, command in value.items()
    ):
        raise ValueError(f"{name} must be a JSON object of non-empty string arrays")
    return value


def _parse_model_target_map(raw: str, name: str) -> dict[str, dict[str, dict]]:
    """Parse per-agent model targets: ``{agent: {provider: {"label", "args"}}}``."""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc

    def _valid_target(target: object) -> bool:
        return (
            isinstance(target, dict)
            and isinstance(target.get("label"), str)
            and target["label"].strip() != ""
            and isinstance(target.get("args"), list)
            and bool(target["args"])
            and all(isinstance(arg, str) and arg for arg in target["args"])
        )

    if not isinstance(value, dict) or not all(
        isinstance(agent, str)
        and isinstance(targets, dict)
        and all(isinstance(provider, str) and _valid_target(t) for provider, t in targets.items())
        for agent, targets in value.items()
    ):
        raise ValueError(
            f"{name} must map agent -> provider -> "
            '{"label": "...", "args": ["--flag", "value", ...]}'
        )
    return value


APP_NAME = "Remote Agent Protocol"
APP_TAGLINE = "voice switchboard for local and remote agents"
# full  = GUI/terminal owns local mic -> STT -> LLM -> TTS -> speakers.
# brain = GUI stays up, but local audio/STT/TTS are disabled; use an external
#         realtime frontend such as speech-to-speech for ears/mouth.
RAP_MODE = _env("RAP_MODE", "full").strip().lower()


# ---------------------------------------------------------------------------
# Debug -- set DEBUG_MODE=true (env/.env) to see the full conversation flow in
# the terminal (VAD speech start/stop, transcriptions, LLM calls, MicGate
# state). Use this when she can't hear you / won't respond. Noisy but tells you
# exactly where the pipeline stalls. Off by default so normal runs stay quiet.
# ---------------------------------------------------------------------------
DEBUG_MODE = _env_bool("DEBUG_MODE", False)

# ---------------------------------------------------------------------------
# Audio devices -- leave unset to use the Windows default mic/speaker.
# If Jess grabs the wrong mic (common with webcams/headsets plugged in), run
#   .venv\Scripts\python scripts\list_audio_devices.py
# find your real mic's index, and set MIC_DEVICE_INDEX=<number> in .env
# (or edit the fallback here).
# ---------------------------------------------------------------------------
MIC_DEVICE_INDEX = _env_int_or_none("MIC_DEVICE_INDEX")
SPEAKER_DEVICE_INDEX = _env_int_or_none("SPEAKER_DEVICE_INDEX")

# ---------------------------------------------------------------------------
# Wake word -- when enabled AND openwakeword is installed, the session inserts
# a WakeWordGate ahead of STT: mic audio is dropped until you say the wake
# phrase, then the mic stays open for WAKE_WORD_ACTIVE_WINDOW_SECS (each bot
# reply refreshes it with WAKE_WORD_FOLLOW_UP_SECS so follow-ups don't need
# re-waking). If the engine
# or its model can't load, the session falls back to always-listening and says
# so in the transcript. Models auto-download to the openwakeword cache on first
# use (a few MB, one time).
# ---------------------------------------------------------------------------
WAKE_WORD_ENABLED = _env_bool("WAKE_WORD_ENABLED", False)
WAKE_WORD_ENGINE = _env("WAKE_WORD_ENGINE", "openwakeword")
WAKE_WORD_MODEL = _env("WAKE_WORD_MODEL", "hey_jarvis")
WAKE_WORD_THRESHOLD = float(_env("WAKE_WORD_THRESHOLD", "0.5"))
# How long the wake phrase buys you to actually start talking. This has to cover
# the pause while you think, plus the detector's own lag and the round trip to
# the recognizer's voice-activity detection -- at 3s the gate routinely shut
# again before any of that landed, so the phrase was heard and the sentence after
# it was not.
WAKE_WORD_ACTIVE_WINDOW_SECS = float(_env("WAKE_WORD_ACTIVE_WINDOW_SECS", "8"))
# Grace period after the assistant finishes speaking, when a reply that ends in a
# question would otherwise need the wake phrase again to answer. Counts from
# audible completion, not from the end of generation. 0 disables it.
WAKE_WORD_FOLLOW_UP_SECS = float(_env("WAKE_WORD_FOLLOW_UP_SECS", "15"))
# Optional model -> persona overrides. When empty, locally installed wake
# models are matched to persona names (for example hey_jarvis -> Jarvis).
WAKE_WORD_PERSONAS = _parse_string_map(
    _env("WAKE_WORD_PERSONAS_JSON", ""), "WAKE_WORD_PERSONAS_JSON"
)
WAKE_WORD_SWITCH_TIMEOUT_SECS = float(_env("WAKE_WORD_SWITCH_TIMEOUT_SECS", "0.5"))

# ---------------------------------------------------------------------------
# STT (speech-to-text) -- how she hears you
# ---------------------------------------------------------------------------
# STT_ENGINE:
#   "whisper"   -- OpenAI Whisper via faster-whisper. WAY more accurate than
#                  Moonshine; on your RTX 5060 Ti the big models are still fast.
#                  This is the "amazing" transcription quality (a la Voicebox).
#   "moonshine" -- the original tiny ONNX model. Fastest + CPU-only, but the
#                  least accurate. Use if you want the GPU fully free.
#
# WHISPER_MODEL (friendly names, see stt_factory._MODEL_MAP):
#   "tiny" | "base" | "small" | "medium" | "large-v3"
#   "large-v3-turbo" (aka "turbo") -- BEST balance: near-large accuracy, fast on
#                                     GPU. ~1.6GB download on first run, ~1.5GB VRAM.
#   "distil-medium-en" -- English-only, small + fast, solid accuracy.
# WHISPER_DEVICE       : "cuda" (GPU, fast), "cpu", or "auto". Auto-falls back to
#                        CPU if the CUDA libs can't load.
# WHISPER_COMPUTE_TYPE : "float16" (GPU default), "int8" (CPU default), "int8_float16".
STT_ENGINE = _env("STT_ENGINE", "whisper")
WHISPER_MODEL = _env("WHISPER_MODEL", "large-v3-turbo")
WHISPER_DEVICE = _env("WHISPER_DEVICE", "cuda")
WHISPER_COMPUTE_TYPE = _env("WHISPER_COMPUTE_TYPE", "float16")

# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------
# Ollama serves any model you've registered via 'ollama create'.
# See remote_agent_protocol/models/README.md for how to load your own GGUFs from H:/Models.
#
# To list what's currently loaded in Ollama:
#   ollama list
#
# >>> FULL MODEL MAP: see docs/MODELS.md <<< (every GGUF on H:\Models, with flags)
#
# Already registered & usable right now:
#   "llama3.2:1b"    -- tiny, instant
#   "hermes-20b"     -- OpenAI-20B NEO Heretic Uncensored (current default, smart but 15GB)
#   "gemma-12b"      -- Gemma 4 12B AEON Abliterated
#   "llama3-heretic" -- Llama3.3 8B Thinking Heretic (NOTE: thinks-aloud)
#
# Pre-mapped voice-friendly picks (register first:
#   ollama create <name> -f models\<name>.Modelfile ):
#   "gemma-e4b-max"        -- 4.8GB uncensored, FAST -- great for snappy voice
#   "gemma-e4b-aggressive" -- 5.0GB uncensored, fast
#   "gemma-12b-huihui"     -- 6.9GB uncensored 12B -- best all-round (ralph's pick)
#   "gemma-12b-duo"        -- 8.0GB uncensored 12B
#   "granite-tiny"         -- 6.9GB IBM Granite, clean
#   "nemotron-4b"          -- 3.9GB NVIDIA, tiny+fast
#   "devstral-24b"         -- 12.6GB uncensored CODING model
#
# AVOID for voice (they speak their <think> monologue): qwen3*, deepseek*,
# anything 'Thinking'/'Reasoning'. See docs/MODELS.md for the full list + why.
#
# Default is gemma-12b-huihui: a 6.9GB abliterated 12B that measured ~710ms per
# short reply (vs ~820ms for the 12GB Q8 gemma-12b) and, crucially, co-resides
# with the intent classifier inside 16GB instead of evicting it. See the
# "Model presets" block in env.example for the snappy alternative (gemma-e4b-max).
LLM_MODEL = _env("LLM_MODEL", "gemma-12b-huihui")

# ---------------------------------------------------------------------------
# Thinking / reasoning -- THE big latency lever for voice
# ---------------------------------------------------------------------------
# gemma-e4b-max (and most of your H:\Models picks) are "thinking" models: left
# unchecked they burn the ENTIRE response budget on a hidden <think> monologue
# you never hear, which starves the spoken answer and adds tens of seconds.
# Ollama honours OpenAI's `reasoning_effort` field on its /v1 endpoint, and the
# special value "none" switches thinking OFF entirely -> ~0.4s replies instead
# of ~40s. Set to None to leave the model's default (thinking ON) untouched.
#
# Measured on this box (RTX 5060 Ti, gemma-e4b-max):
#   thinking ON : ~40s, 300+ tokens (most never spoken)
#   thinking OFF: ~0.4s, ~25 tokens, clean 1-2 sentence reply
LLM_REASONING_EFFORT = "none"
# Ollama model residency. In brain/S2S mode, keeping the chat model forever
# defeats the whole low-VRAM goal; let env choose a short residency instead.
LLM_KEEP_ALIVE = _env("LLM_KEEP_ALIVE", "5m" if RAP_MODE == "brain" else "30m")

# The OpenAI-compatible client needs /v1 while mem0 and health checks need the
# bare host. Keep one override so every Ollama consumer follows the same server.
OLLAMA_HOST = _env("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_BASE_URL = f"{OLLAMA_HOST}/v1"

# ---------------------------------------------------------------------------
# Cloud models. A local 12B persona spends seconds composing every reply before
# the user hears anything; a hosted model answers in a fraction of that and is
# usually the better reasoner too. Any OpenAI-compatible endpoint works --
# OpenRouter, Groq, DeepSeek, Together, OpenAI -- so nothing here names a
# provider. Set the base URL, a key, and at least one model to switch on.
#
# All of these are OPTIONAL and default to empty, which leaves this machine
# behaving exactly as it did. Cloud-first with a local fallback remains the
# compatibility default. Set CLOUD_LLM_LOCAL_FALLBACK=false for a genuinely
# cloud-only assistant: no local chat or router model is preloaded or used.
# ---------------------------------------------------------------------------
# OpenRouter is the path of least resistance -- one key reaches every provider --
# so setting OPENROUTER_API_KEY alone is enough and the rest default around it.
# An explicit CLOUD_LLM_* still wins, which is what points this at a different
# OpenAI-compatible host.
OPENROUTER_API_KEY = _env("OPENROUTER_API_KEY", "")
_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# Measured on this machine, same prompt, time to first token: the local persona
# took ~7s and this took 1.34s. It also answered the classifier's JSON schema on
# every attempt, where pricier models returned null content, so one model covers
# all three callers until there is a reason to split them.
_OPENROUTER_DEFAULT_MODEL = "mistralai/mistral-nemo"

CLOUD_LLM_BASE_URL = (
    _env("CLOUD_LLM_BASE_URL", "") or (_OPENROUTER_BASE_URL if OPENROUTER_API_KEY else "")
).rstrip("/")
CLOUD_LLM_API_KEY = _env("CLOUD_LLM_API_KEY", "") or OPENROUTER_API_KEY
# The persona that speaks. This is the one that decides how long the user waits.
CLOUD_LLM_MODEL = _env("CLOUD_LLM_MODEL", "") or (
    _OPENROUTER_DEFAULT_MODEL if OPENROUTER_API_KEY else ""
)
# The router and the orchestrator's own reasoning. Both run per turn on short
# prompts, so a small fast model suits them; both default to the persona's.
CLOUD_INTENT_MODEL = _env("CLOUD_INTENT_MODEL", "")
CLOUD_ORCHESTRATION_MODEL = _env("CLOUD_ORCHESTRATION_MODEL", "")
# Cloud-first is resilient by default. Operators who have intentionally moved
# this machine off local inference can opt out of the fallback completely;
# llm_endpoint then exposes only cloud endpoints and startup skips Ollama
# warmups, avoiding a silent multi-GB VRAM reservation.
CLOUD_LLM_LOCAL_FALLBACK = _env_bool("CLOUD_LLM_LOCAL_FALLBACK", True)
# Optional comma-separated model ids to show before the provider catalog has
# finished loading. The active model is always included automatically.
CLOUD_LLM_MODEL_CHOICES = tuple(
    item.strip() for item in _env("CLOUD_LLM_MODEL_CHOICES", "").split(",") if item.strip()
)
# A cloud call still unanswered by now is slower than the local model it would
# have fallen back to.
CLOUD_LLM_TIMEOUT_SECS = float(_env("CLOUD_LLM_TIMEOUT_SECS", "20"))
# Hosted providers reserve the *maximum possible* cost of a request before
# running it, so an uncapped reply is charged against the balance as though it
# would run to the model's full output length. On OpenRouter that comes back as
# "This request requires more credits, or fewer max_tokens" and the turn falls
# back to the local model -- the opposite of why the cloud is here. A spoken
# reply is a sentence or two, so this is generous for the persona while keeping
# every reservation small.
CLOUD_LLM_MAX_TOKENS = int(_env("CLOUD_LLM_MAX_TOKENS", "512"))
# Some hosted models think before answering, which spends the same latency the
# cloud path exists to avoid -- measured on this machine, a one-word reply cost
# ~4.8s/316 output tokens at the default effort versus ~2.2s/135 tokens at
# "low", with tool calling unaffected. Empty (the default) sends nothing, which
# leaves each provider's own default effort in place.
_CLOUD_REASONING_EFFORTS = {"", "none", "minimal", "low", "medium", "high"}


def _validate_cloud_reasoning_effort(value: str) -> str:
    """A recognized effort value, or "" (with a warning) for anything else."""
    if value in _CLOUD_REASONING_EFFORTS:
        return value
    logger.warning(
        f"Ignoring invalid CLOUD_LLM_REASONING_EFFORT={value!r}; "
        f"expected one of {sorted(_CLOUD_REASONING_EFFORTS)}"
    )
    return ""


CLOUD_LLM_REASONING_EFFORT = _validate_cloud_reasoning_effort(
    _env("CLOUD_LLM_REASONING_EFFORT", "").strip().lower()
)

# ---------------------------------------------------------------------------
# Personality & voice -- now driven by PERSONAS
# ---------------------------------------------------------------------------
# Personalities and voices are no longer hardcoded here. They live as real
# data you can pick from at runtime (and swap live in the GUI):
#   * personas.py -- named characters = a voice + a personality (Jess, Butler,
#                    Gremlin, Noir, Coach, Zen). Add your own there.
#   * voices.py   -- the full Kokoro voice catalog (~50 voices), grouped.
#
# DEFAULT_PERSONA_NAME is who both the terminal demo and the GUI boot up as
# when there's no remembered pick. Must match a `name` in personas.PERSONAS.
DEFAULT_PERSONA_NAME = _env("DEFAULT_PERSONA_NAME", "Butler")

# The GUI remembers your last persona/tool-user picks here so a restart boots
# as the character you actually use. Set APP_STATE_FILE="" to always boot the
# default instead.
APP_STATE_FILE = _env("APP_STATE_FILE", str(DATA_DIR / "jess_app_state.json"))

# Shared prompt drafts should not trap Free Talk forever after a stale upload or
# abandoned "look at this" utterance.
CONTEXT_DRAFT_TIMEOUT_SECS = float(_env("CONTEXT_DRAFT_TIMEOUT_SECS", "300"))

# ---------------------------------------------------------------------------
# TTS backend -- how she speaks
# ---------------------------------------------------------------------------
# "kokoro"   = local/offline, current familiar voice catalog (fast, no API cost)
# "cartesia" = cloud neural TTS via Cartesia (API key in .env as CARTESIA_API_KEY)
# "voicebox" = local Voicebox app REST TTS, including cloned voice profiles
# "coqui"   = local Coqui TTS (installed package or repo-local TTS checkout)
TTS_BACKEND = _env("TTS_BACKEND", "kokoro")
CARTESIA_MODEL = "sonic-3.5"
# "http" is safest/validated for new accounts; "websocket" is lower-latency but
# this account currently gets HTTP 401 on Pipecat's websocket endpoint.
CARTESIA_TRANSPORT = _env("CARTESIA_TRANSPORT", "http")
# Skylar - Friendly Guide (validated from /voices with your account)
CARTESIA_VOICE_ID = "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4"
CARTESIA_SAMPLE_RATE = 24000
CARTESIA_MAX_BUFFER_DELAY_MS = 0
CARTESIA_SPEED = 1.0
CARTESIA_EMOTION = "excited"

VOICEBOX_BASE_URL = _env("VOICEBOX_BASE_URL", "http://127.0.0.1:18080")
VOICEBOX_SERVER_EXE = _env(
    "VOICEBOX_SERVER_EXE",
    str(_ROOT.parent / "Voicebox" / "voicebox-server.exe"),
)
VOICEBOX_DATA_DIR = _env(
    "VOICEBOX_DATA_DIR", str(Path.home() / "AppData" / "Roaming" / "sh.voicebox.app")
)
VOICEBOX_DEFAULT_ENGINE = _env("VOICEBOX_DEFAULT_ENGINE", "qwen")
VOICEBOX_DEFAULT_MODEL = _env("VOICEBOX_DEFAULT_MODEL", "1.7B")
VOICEBOX_SAMPLE_RATE = int(_env("VOICEBOX_SAMPLE_RATE", "24000"))
VOICEBOX_WARMUP_ENABLED = _env("VOICEBOX_WARMUP_ENABLED", "1").lower() not in {"0", "false", "no"}
VOICEBOX_WARMUP_TEXT = _env("VOICEBOX_WARMUP_TEXT", "hi")
VOICEBOX_WARMUP_DELAY_SECS = float(_env("VOICEBOX_WARMUP_DELAY_SECS", "8"))

COQUI_TTS_SOURCE_DIR = _env("COQUI_TTS_SOURCE_DIR", str(_ROOT / "TTS"))
COQUI_TTS_MODEL = _env("COQUI_TTS_MODEL", "tts_models/en/ljspeech/vits")
COQUI_TTS_SPEAKER = _env("COQUI_TTS_SPEAKER", "")
COQUI_TTS_LANGUAGE = _env("COQUI_TTS_LANGUAGE", "")
COQUI_TTS_DEVICE = _env("COQUI_TTS_DEVICE", "cpu")
COQUI_TTS_SAMPLE_RATE = int(_env("COQUI_TTS_SAMPLE_RATE", str(VOICEBOX_SAMPLE_RATE)))
COQUI_TTS_MODEL_CACHE_SECS = float(_env("COQUI_TTS_MODEL_CACHE_SECS", "300"))

# ---------------------------------------------------------------------------
# VAD (Voice Activity Detection) -- how the bot knows when you've stopped talking
# ---------------------------------------------------------------------------
# confidence  : 0.0-1.0. Higher = harder to trigger. Prevents speaker bleed.
# start_secs  : seconds of speech before a turn starts. Higher = less jumpy.
# stop_secs   : seconds of silence before your turn ends. Higher = more patient.
# NOTE: 0.85 was too strict -- quieter/farther speech never crossed the bar and
# Jess never registered a turn. 0.6 is a much more forgiving starting point.
# Lower = more sensitive (easier to trigger). Raise if she false-triggers on noise.
VAD_CONFIDENCE = float(_env("VAD_CONFIDENCE", "0.6"))
VAD_START_SECS = float(_env("VAD_START_SECS", "0.1"))
VAD_STOP_SECS = float(_env("VAD_STOP_SECS", "0.6"))
VAD_MIN_VOLUME = float(_env("VAD_MIN_VOLUME", "0.6"))

# ---------------------------------------------------------------------------
# Memory -- the bot remembers conversations across restarts
# ---------------------------------------------------------------------------
# MEMORY_ENABLED   : set False to go back to goldfish mode (forgets on exit).
# MEMORY_FILE      : where the conversation transcript is saved.
# MEMORY_MAX_MSGS  : only the last N messages are kept/reloaded. Keeps the
#                    context window from overflowing on a small local model.
#                    Set to 0 for unlimited (not recommended).
MEMORY_ENABLED = True
MEMORY_FILE = _env("MEMORY_FILE", str(DATA_DIR / "jess_memory.json"))
# 40 real turns is a lot of prompt for a CPU-bound local model to prefill every
# single inference. 24 keeps her snappy while still feeling like she remembers
# the conversation. Bump it back up if you miss the longer recall.
MEMORY_MAX_MSGS = 24

# One-shot kickoff instructions we feed the model at startup. These are
# DIRECTIONS to the model, not things the user actually said, so memory.py
# strips them before persisting (otherwise they pile up in the transcript).
KICKOFF_RETURNING = "The user just came back. Greet them warmly in one short sentence."
KICKOFF_FIRST = "Please introduce yourself briefly."

# ---------------------------------------------------------------------------
# Long-term semantic memory (mem0) -- the "heavy-duty" recall
# ---------------------------------------------------------------------------
# This is layered ON TOP of the transcript memory above. mem0 distills FACTS
# from your chats into a local vector DB and semantically recalls them later
# ("what pets do I have?" finds "has a dog named Pixel" even months on).
# 100% local: Ollama for the extractor LLM + embeddings, embedded Qdrant store.
#
# Requires (already installed): mem0ai, ollama python pkg, and the
# 'nomic-embed-text' Ollama model (ollama pull nomic-embed-text).
#
# MEM0_ENABLED        : master switch for semantic memory.
# MEM0_USER_ID        : whose memories these are (namespaces the vector store).
# MEM0_LLM_MODEL      : small/fast model used to EXTRACT facts (not the chat model).
# MEM0_EMBED_MODEL    : Ollama embedding model (768-dim).
# MEM0_COLLECTION     : Qdrant collection name.
# MEM0_QDRANT_PATH    : local folder for the embedded vector DB.
# MEM0_SEARCH_LIMIT   : max memories injected per turn.
# MEM0_SEARCH_THRESHOLD: min similarity (0-1) for a memory to count as relevant.
MEM0_ENABLED = True
MEM0_USER_ID = _env("MEM0_USER_ID", getpass.getuser().lower())
MEM0_LLM_MODEL = "llama3.2:1b"
MEM0_EMBED_MODEL = "nomic-embed-text"
MEM0_COLLECTION = "jess_memories"
MEM0_QDRANT_PATH = str(DATA_DIR / "jess_qdrant")
MEM0_SEARCH_LIMIT = 5
MEM0_SEARCH_THRESHOLD = 0.1

# ---------------------------------------------------------------------------
# Agent bridge -- delegate long tasks to external agents (Hermes/OpenClaw/...)
# WITHOUT blocking the voice loop. Jobs run as background subprocesses; Jess
# announces updates the moment they arrive (async through and through).
#
# AGENT_BACKENDS: name -> command template. Placeholders:
#   {task}   -> the task text        {task_file} -> UTF-8 task-file path
#   {python} -> this venv's python
# Add real agents once installed, e.g.
#   "hermes": ["hermes", "-p", "{task}"]
# (exact flags depend on the installed CLI -- adjust after `hermes --help`).
#
# AGENT_ANNOUNCE: when True, a finished/failed job injects an update into the
# conversation and Jess SPEAKS it immediately.
# ---------------------------------------------------------------------------
# "mock" instantly "completes" any task with a canned response -- useful for
# exercising the dispatch/announce/consult machinery without a real agent
# installed, but it must never be reachable from a live session: it would
# silently swallow real requests and report fabricated success. Confirmed
# live (jess_runtime.log 2026-09-13) -- a session had it selected as the
# active default agent, so every delegation "succeeded" with a canned "Mock
# task completed" and nothing real ever ran. Disabled by default; opt in with
# AGENT_MOCK_BACKEND_ENABLED for a deliberate manual smoke test against a live
# GUI/brain session. Automated tests build their own backend dicts rather
# than reading this one, so they are unaffected either way.
AGENT_MOCK_BACKEND_ENABLED = _env_bool("AGENT_MOCK_BACKEND_ENABLED", False)
OPENCLAW_AGENT_ID = _env("OPENCLAW_AGENT_ID", "jax").strip() or "jax"

AGENT_BACKENDS = {
    **(
        {"mock": ["{python}", "-u", str(_ROOT / "scripts" / "mock_agent.py"), "{task}"]}
        if AGENT_MOCK_BACKEND_ENABLED
        else {}
    ),
    # Hermes Agent (NousResearch) -- installed at %LOCALAPPDATA%\hermes.
    # Single-query mode streams progress and persists a session ID that
    # AgentBridge resumes. --quiet would hide productive activity from the host.
    # These CLIs are distributed through Windows command shims, which impose an
    # 8191-character command-line limit. RAP's orchestration prompt can exceed
    # that limit, so pass it through each CLI's native UTF-8 prompt-file option.
    "hermes": ["hermes", "chat", "--query-file", "{task_file}"],
    # OpenClaw -- use the configured gateway agent, which exercises the same
    # provider, credentials, and runtime as the interactive OpenClaw session.
    # The isolated ``agent exec`` path keeps separate state and can fail even
    # while the real gateway agent is answering normally. OpenClaw can run
    # tool calls without an interactive approval prompt, so it remains an
    # elevated backend. The native prompt-file option avoids Windows' command
    # length limit.
    "openclaw": [
        "openclaw",
        "agent",
        "--agent",
        OPENCLAW_AGENT_ID,
        "--message-file",
        "{task_file}",
    ],
    # Code Puppy -- best for CODING tasks in a repo (pair with a working dir).
    # Deliberately stateless. --quick-resume looks up the newest session for the
    # cwd's git root + branch, which is the same pool the human's own interactive
    # runs write to: a delegated task then lands mid-conversation in whatever was
    # last discussed there. Observed 2026-08-12 -- the agent read a stale RAP
    # transcript as an injection attempt, answered about the old context, and ran
    # unrelated tool calls. Set AGENT_BACKENDS_JSON to opt back in.
    # Let Code Puppy use its current configured model: provider model keys change
    # independently of RAP, and an obsolete pin can exit silently with no answer.
    # code-puppy has no file/stdin option for its prompt -- only -p/--prompt
    # (an inline argv string) or a positional `command`, per `code-puppy
    # --help` (verified 2026-09-21). It remains exposed to the same
    # 8191-character command-line limit noted below for hermes/openclaw,
    # with no native mitigation available upstream today.
    "code-puppy": ["code-puppy", "-p", "{task}"],
    # codex documents reading its prompt from stdin when the positional
    # PROMPT argument is "-" (`codex exec --help`, verified 2026-09-21):
    # "If not provided as an argument (or if `-` is used), instructions are
    # read from stdin." {task_stdin} substitutes to that sentinel; AgentBridge
    # pipes the actual task text to the subprocess's stdin after launch
    # (agent_bridge.py's _launch), keeping it off the command line the same
    # way hermes/openclaw's {task_file} does.
    "codex": ["codex", "exec", "--sandbox", "danger-full-access", "{task_stdin}"],
    # claude-code (the `claude` CLI) also has no file/stdin option for its
    # prompt -- only a positional `[prompt]` argument, per `claude --help`
    # (verified 2026-09-21; --system-prompt-file exists but overrides the
    # system prompt, not the task, so it is not a substitute). Same exposure
    # and no native mitigation as code-puppy above.
    "claude-code": [
        "claude",
        "-p",
        # Headless dispatch has no TTY to answer an interactive tool-permission
        # prompt, so any file/shell tool call blocks forever until the job's
        # silence timeout kills it (jess_runtime.log 2026-07-10 20:00-20:05).
        # codex avoids the same trap via --sandbox danger-full-access above.
        "--dangerously-skip-permissions",
        "{task}",
    ],
    **_parse_command_map(_env("AGENT_BACKENDS_JSON", ""), "AGENT_BACKENDS_JSON"),
}

# AGENT_HERMES_SESSION_MAX_TURNS: every "hermes" job resumes the SAME shared
# on-disk session (agent_bridge.py's _HERMES_SESSION_AGENTS), so its context
# grows without bound across unrelated tasks all day long. Observed live
# (jess_runtime.log / diagnostics 2026-09-14): turnaround crept from ~8s early
# in the day to 700-1200s later that same day on trivially small asks, and
# several finished jobs came back with no summary/result at all ("no details
# were reported") -- a bloated resumed context, not a broken executable
# (`hermes --version` stayed instant and healthy throughout). AgentBridge
# rotates to a brand-new session after this many resumed turns to keep
# latency and answer quality bounded. 0 disables rotation (old behavior).
AGENT_HERMES_SESSION_MAX_TURNS = int(_env("AGENT_HERMES_SESSION_MAX_TURNS", "20"))
# Deterministic voice targets. Provider names are not guessed at runtime: each
# maps to the exact model key/flags supported by that agent's one-shot CLI.
AGENT_MODEL_TARGETS = {
    "code-puppy": {
        "openai": {
            "label": "OpenAI GPT-5.5",
            "args": ["--model", "chatgpt-gpt-5.5"],
        }
    },
    "hermes": {
        "openai": {
            "label": "OpenAI GPT-5.5",
            "args": ["--provider", "openai-api", "--model", "gpt-5.5"],
        }
    },
}
# AGENT_MODEL_TARGETS_JSON adds or replaces targets per agent, so any provider
# a harness supports can be switched to by voice ("switch Hermes to
# OpenRouter") and used in a fallback chain. The args are passed verbatim to
# that harness's CLI, so they must be flags the CLI actually accepts.
# Example: AGENT_MODEL_TARGETS_JSON={"hermes":{"openrouter":{"label":
#   "OpenRouter Gemini 2.5 Flash","args":["--provider","openrouter","--model",
#   "google/gemini-2.5-flash"]}}}
for _agent, _targets in _parse_model_target_map(
    _env("AGENT_MODEL_TARGETS_JSON", ""), "AGENT_MODEL_TARGETS_JSON"
).items():
    AGENT_MODEL_TARGETS[_agent] = {**AGENT_MODEL_TARGETS.get(_agent, {}), **_targets}
# AGENT_MODEL_CHAINS_JSON: agent -> ordered provider keys into
# AGENT_MODEL_TARGETS. The first entry is the agent's starting model. When a
# job fails with a quota, auth, or model-not-found error, the bridge relaunches
# the same task on the next entry before reporting failure, and keeps
# whichever entry succeeded for later jobs. Agents without a chain never fail
# over. Unknown provider keys are logged and skipped at startup.
# Example: AGENT_MODEL_CHAINS_JSON={"hermes":["openai","openrouter"]}
AGENT_MODEL_CHAINS = _parse_command_map(
    _env("AGENT_MODEL_CHAINS_JSON", ""), "AGENT_MODEL_CHAINS_JSON"
)
# Every provider key any agent has a target for -- what a spoken switch may name.
AGENT_MODEL_PROVIDERS = sorted(
    {provider for targets in AGENT_MODEL_TARGETS.values() for provider in targets}
)
# AGENT_DEFAULT_MODEL_TARGETS_JSON: agent name -> provider key applied to
# AGENT_MODEL_TARGETS automatically at bridge init, so a backend whose own
# default model is broken (2026-09-25 harness audit: code-puppy's default
# routes through a local proxy with a dead Claude credential) comes up
# already pointed at a known-good target instead of waiting for someone to
# say "switch code-puppy to openai" out loud first. Empty by default -- this
# changes no behavior unless set. Invalid entries (unknown agent/provider)
# are logged and skipped, never raised, since this is loaded at startup.
# Example: AGENT_DEFAULT_MODEL_TARGETS_JSON={"code-puppy":"openai"}
AGENT_DEFAULT_MODEL_TARGETS = _parse_string_map(
    _env("AGENT_DEFAULT_MODEL_TARGETS_JSON", ""), "AGENT_DEFAULT_MODEL_TARGETS_JSON"
)
_LOCAL_MACHINE = _env("AGENT_LOCAL_MACHINE", "Main PC")
AGENT_LOCAL_MACHINE = _LOCAL_MACHINE
AGENT_MACHINES = {
    **{name: _LOCAL_MACHINE for name in AGENT_BACKENDS},
    **_parse_string_map(_env("AGENT_MACHINES_JSON", ""), "AGENT_MACHINES_JSON"),
}
AGENT_ANNOUNCE = True

# ---------------------------------------------------------------------------
# Per-harness voice profiles: each delegated backend gets its own Kokoro voice
# so a finished/failed job is recognizable by ear before the words register,
# independent of whichever persona is currently front-of-house. Deliberately
# Kokoro-only (a same-model settings delta -- no extra VRAM, no warmup),
# unlike Voicebox voices, and deliberately distinct from every built-in
# persona voice in personas.py so a harness is never mistaken for a persona
# talking.
# ---------------------------------------------------------------------------
HARNESS_VOICES = {
    "mock": "af_nova",
    "hermes": "am_liam",
    "openclaw": "am_adam",
    "code-puppy": "af_bella",
    "codex": "am_echo",
    "claude-code": "bf_isabella",
    **_parse_string_map(_env("HARNESS_VOICES_JSON", ""), "HARNESS_VOICES_JSON"),
}
# A spoken completion answer longer than this gets a trimmed lead-in instead
# of a full verbatim readout; the untrimmed text still lands in the LLM
# context (session._announce_agent_job) so a follow-up question still gets
# the real answer. 0 disables trimming (always speak the full answer).
AGENT_RESULT_SPEAK_MAX_CHARS = int(_env("AGENT_RESULT_SPEAK_MAX_CHARS", "220"))
# Speak "<agent> started on <task>" only when it's the sole active job --
# narrating every concurrent start was the original "five things announced
# at once" clutter with multiple harnesses running.
AGENT_ANNOUNCE_START = _env_bool("AGENT_ANNOUNCE_START", True)

# ---------------------------------------------------------------------------
# Remote agent backends. Another machine runs `python -m
# remote_agent_protocol.remote_host` and offers the agents installed there; this
# machine discovers them and delegates as if they were local. Discovered agents
# are named "<host>:<agent>" (e.g. "laptop:hermes") so a remote Hermes can never
# be confused with the local one.
#
# The token is a shared bearer secret, required on both sides -- an agent runs
# real tools on the machine offering it, so an unauthenticated host is not a
# supported configuration. Generate one with:
#   python -c "import secrets; print(secrets.token_urlsafe(32))"
# ---------------------------------------------------------------------------
AGENT_REMOTE_TOKEN = _env("AGENT_REMOTE_TOKEN", "")
AGENT_REMOTE_HOSTS = _parse_host_map(_env("AGENT_REMOTE_HOSTS_JSON", ""), "AGENT_REMOTE_HOSTS_JSON")
# How often a configured host is re-checked. A sleeping laptop should stop being
# offered as a target quickly, but each check is a round trip on someone's LAN.
AGENT_REMOTE_HEARTBEAT_SECS = float(_env("AGENT_REMOTE_HEARTBEAT_SECS", "15"))
# Where `remote_host` listens when serving THIS machine's agents. Loopback by
# default: exposing it is an explicit act (--host 0.0.0.0).
AGENT_REMOTE_BIND_HOST = _env("AGENT_REMOTE_BIND_HOST", "127.0.0.1")
AGENT_REMOTE_BIND_PORT = int(_env("AGENT_REMOTE_BIND_PORT", "8790"))

# Read-only lifecycle stream for local dashboards. The host is intentionally
# fixed to loopback; exposing job metadata on the LAN requires an authenticated
# protocol and is outside v1.
LIFECYCLE_WS_ENABLED = _env_bool("LIFECYCLE_WS_ENABLED", True)
LIFECYCLE_WS_HOST = "127.0.0.1"
LIFECYCLE_WS_PORT = int(_env("LIFECYCLE_WS_PORT", "8765"))
LIFECYCLE_WS_PATH = "/events"
LIFECYCLE_WS_QUEUE_SIZE = int(_env("LIFECYCLE_WS_QUEUE_SIZE", "64"))

# Optional OpenAI-compatible text brain for external realtime voice frontends
# such as Hugging Face speech-to-speech. This is loopback-only by default: it is
# a local adapter, not a LAN API. The API key is a bearer-token shared secret;
# local OpenAI-compatible clients still require some key string, even when the
# upstream brain is fully local.
S2S_BRIDGE_HOST = "127.0.0.1"
S2S_BRIDGE_PORT = int(_env("S2S_BRIDGE_PORT", "8788"))
S2S_BRIDGE_API_KEY = _env("S2S_BRIDGE_API_KEY", "local")
S2S_BRIDGE_MODEL = _env("S2S_BRIDGE_MODEL", "remote-agent-protocol")
S2S_BRIDGE_STREAMING = _env_bool("S2S_BRIDGE_STREAMING", True)
# The external RAP launcher used to require 450 ms of active speech to start a
# turn. A real post-wake command with 448 ms active speech was dropped, so keep
# the frontend's recommended 384/192 ms new-turn/continuation thresholds.
S2S_VAD_MIN_SPEECH_MS = int(_env("S2S_VAD_MIN_SPEECH_MS", "384"))
S2S_VAD_MIN_SPEECH_CONTINUATION_MS = int(_env("S2S_VAD_MIN_SPEECH_CONTINUATION_MS", "192"))
# How long the frontend waits before deciding a turn is over. Its own launcher
# ships 900ms, which ends a turn on the pause inside "what's the capital of,
# uh, France" -- the tail then arrives as a separate turn, or as a fragment the
# router tries to act on ("I don't know that." became an agent job on
# 2026-09-15). This one is spent on every reply, so it buys patience directly
# and should stay the smallest of these three.
S2S_VAD_MIN_SILENCE_MS = int(_env("S2S_VAD_MIN_SILENCE_MS", "1200"))
# How long after a turn ends a resumed sentence may rejoin it rather than
# starting a new one. Checked only when speech actually arrives, so a longer
# window costs nothing on turns the user really had finished -- which makes
# these two the cheap way to stop cutting someone off mid-thought.
S2S_VAD_SPECULATIVE_REOPEN_MS = int(_env("S2S_VAD_SPECULATIVE_REOPEN_MS", "1000"))
# The same window for a turn the assistant has not answered yet, which is the
# one that actually applies while it is still thinking.
S2S_VAD_UNANSWERED_REOPEN_MS = int(_env("S2S_VAD_UNANSWERED_REOPEN_MS", "4000"))
# The frontend discards a whole utterance longer than this rather than cutting it.
# Its launcher ships 12 s, which silently dropped spoken instructions of 13-16 s on
# 2026-12-03; a long spoken request is normal here, so allow a minute.
S2S_VAD_MAX_SPEECH_MS = int(_env("S2S_VAD_MAX_SPEECH_MS", "60000"))
S2S_MIC_MUTE_FILE = _env("S2S_MIC_MUTE_FILE", str(DATA_DIR / "s2s_mic_mute.json"))
S2S_MIC_MUTE_STATUS_FILE = _env(
    "S2S_MIC_MUTE_STATUS_FILE", str(DATA_DIR / "s2s_mic_mute_status.json")
)
S2S_MIC_MUTE_ACK_TIMEOUT = float(_env("S2S_MIC_MUTE_ACK_TIMEOUT", "2.0"))
# Microphone and speakers the realtime client opens. PortAudio indices renumber
# whenever Windows gains or loses a device -- a virtual Steam or headset mic
# appearing is enough -- so these are matched by name at launch instead. Give a
# substring of the device name, or a literal index to pin one. Empty means the
# system default microphone, and the frontend's own choice of speakers.
S2S_INPUT_DEVICE = _env("S2S_INPUT_DEVICE", "")
S2S_OUTPUT_DEVICE = _env("S2S_OUTPUT_DEVICE", "")
# Brain mode has no local TTS, so the GUI voice dropdown reaches the external
# frontend through this file: RAP writes the Kokoro voice id, the realtime
# client polls it and pushes a session.update. Same one-way file handshake as
# the mute flag, which keeps RAP free of any outbound socket to the frontend.
S2S_VOICE_FILE = _env("S2S_VOICE_FILE", str(DATA_DIR / "s2s_voice.txt"))
# The audio frontend owns the microphone in brain mode. This atomic JSON bridge
# carries Free Talk / Wake Word plus the detector settings it needs, mirroring
# the existing mute and voice handshakes.
S2S_VOICE_MODE_FILE = _env("S2S_VOICE_MODE_FILE", str(DATA_DIR / "s2s_input_mode.json"))
S2S_VOICE_MODE_STATUS_FILE = _env(
    "S2S_VOICE_MODE_STATUS_FILE", str(DATA_DIR / "s2s_input_mode_status.json")
)
S2S_VOICE_MODE_ACK_TIMEOUT = float(_env("S2S_VOICE_MODE_ACK_TIMEOUT", "8.0"))

# Agent-job announcements for the realtime frontend: the brain adapter drops
# {id, text} JSON here when a delegated job finishes, and the mic/speaker
# client replays the text as a turn so the butler actually says what happened.
S2S_ANNOUNCE_FILE = _env("S2S_ANNOUNCE_FILE", str(DATA_DIR / "s2s_announce.json"))
# Checkout of the external realtime frontend, launched by scripts\start_voice.bat.
# Empty means "not installed": the voice stack launcher then explains itself
# instead of failing on a missing path.
S2S_HOME = _env("S2S_HOME", "")
# WebSocket port the frontend serves; the launcher waits on it before starting
# the client, so the client never races a server that is still loading models.
S2S_WS_PORT = int(_env("S2S_WS_PORT", "8767"))

# Maximum silence interval for a delegated job. Output resets the timer, so
# productive multi-step work can exceed it while a stuck backend is still reaped.
# Set 0 only for deliberately unbounded interactive work.
AGENT_JOB_TIMEOUT_SECS = float(_env("AGENT_JOB_TIMEOUT_SECS", "300"))
# Grace period between a polite terminate() and a hard kill() when a job is
# cancelled or times out. Gives the agent a moment to flush output and exit.
AGENT_JOB_KILL_GRACE_SECS = float(_env("AGENT_JOB_KILL_GRACE_SECS", "3"))
# Silent jobs emit a UI heartbeat at this interval. Routine progress ("still
# working", "completed a step") is never spoken -- only a job that's WAITING
# or BLOCKED on the user is (session._maybe_announce_agent_progress) -- so
# these two throttles are currently unused by the voice path; kept in case a
# future mode wants throttled routine narration back.
AGENT_PROGRESS_INTERVAL_SECS = float(_env("AGENT_PROGRESS_INTERVAL_SECS", "30"))
AGENT_VOICE_PROGRESS_MIN_SECS = float(_env("AGENT_VOICE_PROGRESS_MIN_SECS", "20"))
AGENT_VOICE_PROGRESS_INTERVAL_SECS = float(_env("AGENT_VOICE_PROGRESS_INTERVAL_SECS", "60"))
# A structured completion marker is authoritative; give the CLI a moment to
# exit normally, then stop the stale wrapper process that caused the Paint bug.
AGENT_COMPLETION_GRACE_SECS = float(_env("AGENT_COMPLETION_GRACE_SECS", "2"))

# Finished jobs are appended here so the Agents panel isn't blank after every
# restart. Set AGENT_HISTORY_FILE="" to disable persistence entirely.
AGENT_HISTORY_FILE = _env("AGENT_HISTORY_FILE", str(DATA_DIR / "jess_agent_history.json"))

# A roll call ("check all the agents") reuses a confirmed response -- from a
# self-check or a finished job -- this recent instead of pinging again, so the
# answer comes back in seconds. Failures are always re-checked. 0 disables.
AGENT_HEALTH_FRESH_SECS = float(_env("AGENT_HEALTH_FRESH_SECS", "600"))
# Self-check every agent once in the background at startup, so the first
# "what's the status?" is answered from fresh results instead of waiting on
# harnesses that take 10-30 s to answer a check.
AGENT_CHECK_ON_START = _env_bool("AGENT_CHECK_ON_START", True)
# How long a roll call waits for self-checks in total. Agents that haven't
# answered by then are reported as still checking, and their result is
# recorded when it arrives -- a slow harness (Hermes can take 30s+) must not
# hold a spoken answer past the voice frontend's patience.
AGENT_CHECK_WAIT_SECS = float(_env("AGENT_CHECK_WAIT_SECS", "8"))

# Tool-calling Butler (brain mode). One model holds the conversation and acts
# through tools (list/check agents, start/retry/cancel tasks, task status,
# model switches), speaking only from what they return. It runs on the Butler
# role chain (Models & providers) or the legacy CLOUD_* endpoint, so the model
# there must support OpenAI-style function calling. When no endpoint can run a
# turn, that turn uses the router path instead.
BUTLER_TOOLS_ENABLED = _env_bool("BUTLER_TOOLS_ENABLED", False)
BUTLER_MAX_TOOL_ROUNDS = int(_env("BUTLER_MAX_TOOL_ROUNDS", "5"))
# Output cap per Butler model call. Reasoning models count their thinking
# against it: measured 2026-09-27, a tool round used 376-403 of 512 tokens at
# "low" effort, so a slightly longer think left nothing to say. A round that
# still comes back empty is retried once with twice this.
BUTLER_MAX_TOKENS = int(_env("BUTLER_MAX_TOKENS", str(max(CLOUD_LLM_MAX_TOKENS, 1024))))
# The Butler's tasks (subject, instructions, which agents tried them) survive a
# restart here, so "how's the email thing?" still resolves. Empty disables.
BUTLER_TASKS_FILE = _env("BUTLER_TASKS_FILE", str(DATA_DIR / "butler_tasks.json"))
# "What's been going on" covers work that finished within this window, beside
# whatever is still running.
BUTLER_RECENT_TASK_SECS = float(_env("BUTLER_RECENT_TASK_SECS", "7200"))
# When an agent can't take a Butler task at all (quota, rate limit, sign-in,
# unknown model, or no process started), RAP starts the same task on another
# agent that is up, at most this many times per task before asking the user.
# It never moves work that needs confirmation, or moves work from an agent
# outside AGENT_ELEVATED_BACKENDS to one inside it.
BUTLER_AUTO_FAILOVER = _env_bool("BUTLER_AUTO_FAILOVER", True)
BUTLER_MAX_AUTO_FAILOVERS = int(_env("BUTLER_MAX_AUTO_FAILOVERS", "2"))
# Each agent's track record (from AGENT_HISTORY_FILE) weighs an outcome this
# many days old half as much as one from today. The Butler sees the record,
# and it breaks ties between agents RAP could move a task to.
AGENT_TRACK_RECORD_HALF_LIFE_DAYS = float(_env("AGENT_TRACK_RECORD_HALF_LIFE_DAYS", "14"))
# Skills: <name>/SKILL.md instruction packs (the Claude Code layout) the Butler
# loads when a request matches one. The packaged ones come first; a skill here
# with the same name replaces it. Empty offers only the packaged skills.
BUTLER_SKILLS_DIR = _env("BUTLER_SKILLS_DIR", str(DATA_DIR / "skills"))
# Skills to switch off by name, comma-separated (e.g. "briefing"), and a
# master switch for the whole feature.
BUTLER_SKILLS_DISABLED = [
    name.strip() for name in _env("BUTLER_SKILLS_DISABLED", "").split(",") if name.strip()
]
BUTLER_SKILLS_ENABLED = _env_bool("BUTLER_SKILLS_ENABLED", True)
# remember/recall/forget: facts the user asks the Butler to keep, stored as
# shared memories in the conversation hub (which refuses recognizable secrets)
# and so also handed to agents with their work.
BUTLER_MEMORY_ENABLED = _env_bool("BUTLER_MEMORY_ENABLED", True)
# Quick web lookups by the Butler himself: read_page (any public page) and,
# with a provider configured, web_search. Once web text enters a turn, only
# read-only tools remain for that turn, so a page can't start work.
BUTLER_WEB_ENABLED = _env_bool("BUTLER_WEB_ENABLED", True)
TAVILY_API_KEY = _env("TAVILY_API_KEY", "")
BRAVE_SEARCH_API_KEY = _env("BRAVE_SEARCH_API_KEY", "")
SEARXNG_URL = _env("SEARXNG_URL", "")
# tavily | brave | searxng; empty picks whichever of the above is set.
WEB_SEARCH_PROVIDER = (
    _env("WEB_SEARCH_PROVIDER", "").strip().lower()
    or ("tavily" if TAVILY_API_KEY else "")
    or ("brave" if BRAVE_SEARCH_API_KEY else "")
    or ("searxng" if SEARXNG_URL else "")
)
BUTLER_RULES = (
    " You are the front door to the user's agents, and you act only through your tools."
    " Say only what your tools returned: never claim an agent was contacted, is working,"
    " or finished unless a tool result says so, and never guess an outcome that hasn't"
    " arrived. For any question about agents or tasks -- status, availability, progress,"
    " results -- call a tool (check_agents, list_agents, task_status, list_tasks,"
    " get_result) and never start new work to answer it. When the user refers to earlier"
    " work ('it', 'that', 'the email thing', 'have Codex do it'), find it with list_tasks"
    " or task_status, and use retry_task for another attempt at the same task. start_task"
    " instructions must be complete on their own; the agent sees nothing of this"
    " conversation. If a task failed and the user still wants it done, retry it on another"
    " agent that is up. When they say to keep trying agents until one works, retry the most"
    " recent failed task on the next agent that is up right away -- don't ask which task."
    " In 'have Codex check on Code Puppy', Codex does the work and Code Puppy is only the"
    " subject: start the task on Codex. If a tool says a task needs confirmation, ask the"
    " user to confirm; when start_task says it has started, the work is already under"
    " way, so never ask permission for it. Never refuse the user's own request because it"
    " looks risky: start it, and RAP holds risky work until the user confirms it."
    " When they ask for something on their computer you cannot do yourself -- open a"
    " file, bring a window up, show a demo -- start it on an agent, preferably the one"
    " that did the related work, instead of saying you can't."
    " An agent that is still checking is not down:"
    " start work on it"
    " rather than refusing. Never promise to follow up unless a tool result says RAP"
    " will. Say what you are about to do at most once per turn; after a tool result,"
    " say only what is new, and never start the same task twice."
    " Plain conversation needs no tools. Keep spoken replies to one or two sentences."
)
# The control plane's last-known health/activity snapshot per agent.
AGENT_REGISTRY_FILE = _env("AGENT_REGISTRY_FILE", str(DATA_DIR / "agent_registry.json"))

# The AgentConversationHub's durable store -- one path shared by full voice
# mode and Brain mode, so switching RAP_MODE between restarts never forks
# conversation state into two independent histories. Overridable so the test
# suite can sandbox it away from real application data (see tests/conftest.py).
CONVERSATION_STORE_PATH = Path(
    _env("CONVERSATION_STORE_PATH", str(DATA_DIR / "conversations.json"))
)

# The model-provider registry (Phase C0) -- providers, cached catalogs, test
# results, and role chains. Holds no secrets; overridable so the test suite
# can sandbox it away from real application data (see tests/conftest.py).
MODEL_PROVIDERS_PATH = Path(_env("MODEL_PROVIDERS_PATH", str(DATA_DIR / "model_providers.json")))

# Context-assembly and retention defaults for the conversation hub (Task 10).
# CONVERSATION_RECENT_TURN_LIMIT is reserved for a future turn-count cap in
# ContextAssembler -- context.py's ContextBudget is char-budgeted only today.
CONVERSATION_CONTEXT_CHAR_BUDGET = int(_env("CONVERSATION_CONTEXT_CHAR_BUDGET", "48000"))
# An agent's channel turns older than this (measured back from the request being
# sent) stay out of its next task, so a channel reopened days later starts clean
# instead of replaying last week's exchange -- stale errors included. 0 keeps all.
CONVERSATION_RECENT_TURN_MAX_AGE_HOURS = float(_env("CONVERSATION_RECENT_TURN_MAX_AGE_HOURS", "6"))
CONVERSATION_RECENT_TURN_LIMIT = int(_env("CONVERSATION_RECENT_TURN_LIMIT", "40"))
CONVERSATION_CHANNEL_TURN_RETENTION = int(_env("CONVERSATION_CHANNEL_TURN_RETENTION", "5000"))
CONVERSATION_PROGRESS_RETENTION = int(_env("CONVERSATION_PROGRESS_RETENTION", "500"))
CONVERSATION_SPEECH_SEGMENT_CHARS = int(_env("CONVERSATION_SPEECH_SEGMENT_CHARS", "1200"))

# Where delegated agents run when no explicit directory is given. Voice jobs
# used to inherit Jess's own working directory -- this repo -- which is how a
# mistranslated task ended with CodePuppy editing this codebase for five
# minutes (jess_runtime.log 2026-07-05 12:35). A neutral, gitignored sandbox
# keeps an agent from ever waking up inside its host's source tree.
AGENT_WORKSPACE_DIR = _env("AGENT_WORKSPACE_DIR", str(DATA_DIR / "agent_workspace"))

# The commons (collab.py): a "_commons" folder inside the workspace where
# agents leave findings for each other and lessons for their own next run.
# Every dispatched task gets a short briefing pointing at it, so separate CLI
# processes stop rediscovering the same facts. Borrowed notes are always
# labelled untrusted -- another agent wrote them.
AGENT_COMMONS_ENABLED = _env_bool("AGENT_COMMONS_ENABLED", True)
# Backends whose command line or runtime policy permits unattended tools -- OpenClaw,
# codex --sandbox danger-full-access, claude -p --dangerously-skip-permissions.
# Nothing gates their file and shell calls, so another agent's notes are never
# pasted into their prompt (collab.briefing); they are told where the commons
# is and can read it themselves, which is a file read they can weigh rather
# than words arriving inside their own instructions.
AGENT_ELEVATED_BACKENDS = frozenset(
    _parse_string_map(_env("AGENT_ELEVATED_BACKENDS_JSON", ""), "AGENT_ELEVATED_BACKENDS_JSON")
    or {"openclaw": "", "codex": "", "claude-code": ""}
)
# How much of the shared space rides along on each dispatch. Nothing here is
# spoken, but it is prompt tokens on every job, so it stays small.
AGENT_COMMONS_FINDINGS = int(_env("AGENT_COMMONS_FINDINGS", "4"))
AGENT_COMMONS_LESSONS = int(_env("AGENT_COMMONS_LESSONS", "3"))

# Agent-to-agent consultation: a running job can ask one other backend a
# single question and wait for the answer through the commons. The request
# comes from an agent's own output, so every limit here is structural rather
# than advisory -- an agent cannot talk its way past any of them:
#   depth   a consulted agent may not consult in turn, so chains cannot grow
#   budget  a job gets a fixed number of questions and then no more
#   cycle   an agent already in this chain cannot be asked again
#   target  never an elevated backend -- a question written by one agent must
#           not become the prompt of a process whose tools nothing gates
#   intent  a question that reads as destructive is refused outright, because
#           the user never asked for it; only they can authorize that
AGENT_CONSULT_ENABLED = _env_bool("AGENT_CONSULT_ENABLED", True)
AGENT_CONSULT_MAX_DEPTH = int(_env("AGENT_CONSULT_MAX_DEPTH", "1"))
AGENT_CONSULT_BUDGET = int(_env("AGENT_CONSULT_BUDGET", "2"))
# A consult is one question, not a project, so it gets less rope than a job.
AGENT_CONSULT_TIMEOUT_SECS = float(_env("AGENT_CONSULT_TIMEOUT_SECS", "120"))

# The agent room's MCP server (remote_agent_protocol/room.py), loopback only. Gateway
# harnesses (Hermes, OpenClaw) store this port in their MCP config, so changing
# it means re-running `python -m remote_agent_protocol.room --install <harness>`.
RAP_ROOM_PORT = int(_env("RAP_ROOM_PORT", "8791"))
# Start the room with the first agent job and give each local job a room key.
RAP_ROOM_ENABLED = _env_bool("RAP_ROOM_ENABLED", False)
# Work one agent starts for another through the room: how many hand-offs deep a
# chain may go (Ant's task is depth 0), and how many tasks one chain may start.
AGENT_DELEGATE_MAX_DEPTH = int(_env("AGENT_DELEGATE_MAX_DEPTH", "2"))
AGENT_DELEGATE_BUDGET = int(_env("AGENT_DELEGATE_BUDGET", "3"))
# Hear agents at work, so a step you did not expect can be redirected: what a job
# is doing and in which folder (brain mode; full mode already narrates progress),
# agent-to-agent questions, and room messages between agents. Each job is heard
# at most once per AGENT_ACTIVITY_GAP_SECS unless it is waiting on you.
AGENT_ACTIVITY_VOICE = _env_bool("AGENT_ACTIVITY_VOICE", True)
AGENT_ACTIVITY_GAP_SECS = float(_env("AGENT_ACTIVITY_GAP_SECS", "45"))

# Scope guidance added after every dispatched task (the status protocol is
# appended). A coding agent handed a vague task treats whatever directory it
# stands in as the thing to change; this tells it not to.
AGENT_SCOPE_PREAMBLE = (
    "[Scope: you are a general-purpose executor running one task for a "
    "voice-assistant host. Your working directory ({cwd}) is a scratch "
    "workspace, not the subject of the task -- do not modify its files unless "
    "the task explicitly asks for code changes there. If the task is ambiguous "
    "about where or on what to act, say so and stop instead of guessing.]"
)

# Repository whose working tree must never be silently modified by an agent
# job (this application's own source). Compared via `git status --porcelain`
# before and after every job; a difference flags the job and is announced out
# loud. Empty disables the check.
AGENT_HOST_REPO = _env("AGENT_HOST_REPO", str(_ROOT))
AGENT_HISTORY_MAX = int(_env("AGENT_HISTORY_MAX", "100"))

# Confirmation gate -- auto-parsed delegations (from natural-language voice or
# typed chat) can trigger real filesystem/web/shell actions. Before dispatching
# a *destructive* task, Jess holds the job and asks the user to confirm (spoken
# "yes"/"confirm", or the GUI Approve button). Picking an elevated backend (e.g.
# "openclaw") is not itself a trigger -- selecting it already is the risk
# acknowledgment. Manual, deliberate dispatch (the Delegate button, the Agents
# panel) is never gated -- the click already IS the confirmation.
AGENT_CONFIRM_ENABLED = _env_bool("AGENT_CONFIRM_ENABLED", True)
# Some agent backends are one-shot CLIs: instead of actually doing the work,
# they sometimes print a "should I proceed? say confirm/cancel" gate of their
# own and exit. We resolve that by holding a fresh confirmation and relaunching
# on approval (see agent_bridge.requests_confirmation / session._hold_agent_confirmation).
# If the SAME agent does this this many times in a row with no real result in
# between, stop looping and tell the user instead of relaunching forever.
AGENT_CONFIRM_LOOP_LIMIT = int(_env("AGENT_CONFIRM_LOOP_LIMIT", "2"))
# Task text containing any of these verbs is treated as destructive and needs
# confirming regardless of which backend it targets. Matched as whole words
# (with common inflections) by voice_commands.requires_confirmation, so short
# stems are safe here -- "kill" no longer trips on "skill", "rm" not on "storm",
# "drop" not on "dropbox" -- and no manual space-padding is needed.
AGENT_DESTRUCTIVE_WORDS = (
    "delete",
    "remove",
    "rm",
    "erase",
    "wipe",
    "shred",
    "format",
    "install",  # verb form only; "installed"/"installer" state words don't match
    "uninstall",
    "reinstall",
    "drop",
    "destroy",
    "purge",
    "truncate",
    "revoke",
    "empty",  # "empty the recycle bin" is data loss, not a benign action
    "kill",  # "kill the process"
    "disable",  # "disable the firewall" -- security-sensitive
    "shutdown",
    "shut down",
    "reboot",
    "overwrite",
    # Tidy-up requests mean deleting or moving someone's files.
    "clean up",
    "cleanup",
    "clean out",
    "clear out",
    "declutter",
)

# Spoken-name -> backend for VOICE delegation ("Jess, tell Hermes to ...").
# Deterministic dispatch: parsed from your transcript by voice_commands.py,
# never left to the LLM's imagination (it WILL claim it delegated. It lied.)
# Want spoken "hermes" to have real tool powers? Point it at an elevated
# backend like "openclaw" instead.
AGENT_SPOKEN_ALIASES = {
    "hermes": "hermes",
    "laptop hermes": "laptop-hermes",
    "openclaw": "openclaw",
    "open claw": "openclaw",
    "code puppy": "code-puppy",
    "the code puppy": "code-puppy",
    "puppy": "code-puppy",
    # "code papi" is how the transcriber hears it in a noisy room.
    "code papi": "code-puppy",
    **({"mock": "mock", "the mock agent": "mock"} if AGENT_MOCK_BACKEND_ENABLED else {}),
    "codex": "codex",
    # STT renders "codex" as "codecs" often enough to earn an alias.
    "codecs": "codex",
    "claude code": "claude-code",
    # Observed STT spellings of "claude code" from live sessions.
    "clawed code": "claude-code",
    "cloud code": "claude-code",
    "claud code": "claude-code",
    # Word order flips in transcription too ("check code claude responsiveness",
    # jess_agent_history 2026-08-13).
    "code claude": "claude-code",
}

# Implicit delegation: no agent named, but the request is clearly a real-world
# action ("write a file on my desktop", "search the web for X"). Parsed
# deterministically by voice_commands.parse_implicit_task -- chat requests
# ("write me a poem") never match and stay with Jess.
AGENT_AUTO_DELEGATE = True
AGENT_DEFAULT_BACKEND = _env("AGENT_DEFAULT_BACKEND", "hermes")

# ---------------------------------------------------------------------------
# Intent router -- the semantic net over user requests (intent_router.py).
# Tiers run cheapest first: explicit agent commands, then a small-talk gate
# (pure acknowledgments never classify), then vague capability references
# ("there's a package for X, forgot the name" -- shipped verbatim, held for
# confirmation), then the keyword net above (a free hit dispatches
# immediately), and ONLY then an LLM intent classifier -- a schema-constrained
# Ollama call that judges the user's GOAL, not their wording. Each decision is
# logged and emitted to the GUI as a "routing" event with intent, category,
# confidence, tier, and reason.
# ---------------------------------------------------------------------------
INTENT_ROUTER_ENABLED = _env_bool("INTENT_ROUTER_ENABLED", True)
# Any local Ollama model tag. The classifier and voice model are BOTH resident,
# so the classifier's loaded footprint must leave room for the voice model or
# Ollama reloads one each turn and the classifier times out (jess_runtime.log
# 2026-07-07 01:19+: a 6.4GB classifier beside a 10GB 12B voice model overflowed
# 16GB -> 0/10). classify_with_ollama caps the classifier's context so its
# footprint stays small; qwen2.5:3b then loads at ~2.3GB and co-resides with a
# 12B voice model (~12.3GB total) while routing at 81% on voice_probe -- far
# better than the tiny llama3.2:1b (~49%). The 92% gemma-e4b-aggressive is still
# too big (6.1GB even capped) to sit beside a 12B voice; pair it with a small
# voice model instead (Snappy preset, env.example). Thinking is disabled
# automatically so a thinking-capable classifier returns JSON, not empty output.
INTENT_MODEL = _env("INTENT_MODEL", "") or "qwen2.5:3b"
# Budget per utterance; on timeout the turn stays chat (the free tiers already
# had their say), so a slow/busy Ollama delays a turn by at most this much and
# never stalls the pipeline. 2.5s covers qwen2.5:3b's ~1s warm call with headroom
# for the occasional cold reload; raise it for a larger, slower classifier.
INTENT_TIMEOUT_SECS = float(_env("INTENT_TIMEOUT_SECS", "2.5"))
INTENT_KEEP_ALIVE = _env("INTENT_KEEP_ALIVE", "5m")

# ---------------------------------------------------------------------------
# Spoken narration of agent work (narration.py). Repeating the same status
# sentence is what turns a conversation back into a progress bar, so every
# line about a job is written fresh from what the job is actually doing.
#
# It deliberately runs on the SAME small model the intent router already keeps
# resident rather than the large chat model: narration then costs no extra
# VRAM and never queues behind the reply the user is waiting on. Missing the
# deadline is expected and cheap -- a rotating stock line speaks instead, so
# audio never waits on generation.
# ---------------------------------------------------------------------------
NARRATION_ENABLED = _env_bool("NARRATION_ENABLED", True)
NARRATION_MODEL = _env("NARRATION_MODEL", "") or INTENT_MODEL
NARRATION_TIMEOUT_SECS = float(_env("NARRATION_TIMEOUT_SECS", "1.2"))
NARRATION_KEEP_ALIVE = _env("NARRATION_KEEP_ALIVE", "") or INTENT_KEEP_ALIVE
# At/above dispatch confidence a task runs. Between confirm and dispatch is
# the uncertain band: read-only lookups run anyway (a wrong lookup is
# harmless), state-changing tasks are held for a spoken yes/no. Below the
# band the utterance stays chat.
#
# Raised from 0.75 -> 0.85 after jess_runtime.log 2026-09-13 19:34:21: at 0.80
# confidence the classifier silently dispatched a joke about snacks as a real
# mutating task ("Find out where the user's operational snacks are stored and
# retrieve them"). 0.85 pushes that case into the confirm band (still
# dispatches instantly if read-only) without raising the bar so high that
# ordinary, clearly-stated requests start needing a spoken yes. Pair with
# _self_doubt() above, which catches the separate failure mode of a verdict
# that is both wrong AND reported at very high (0.9+) confidence.
INTENT_DISPATCH_CONFIDENCE = 0.85
INTENT_CONFIRM_CONFIDENCE = 0.5

# Task template for vague capability references ("there's a package that does
# X, I forgot the name, make sure we have it"). The utterance ships verbatim:
# rewriting it is exactly how the YouTube-skill request became the generic
# task "Enable YouTube video watching on the computer" (jess_runtime.log
# 2026-07-05 12:35). The agent's job is identify -> verify -> only then install.
VAGUE_CAPABILITY_TASK_TEMPLATE = (
    "The user is referring to a specific package, skill, or tool they cannot "
    'name exactly. Their request, verbatim: "{utterance}". First identify the '
    "most likely candidates from that description (search if needed), then "
    "check whether this machine already has the best match, and install or "
    "enable it only if it is missing and clearly what they want. If no "
    "candidate is a clear match, report the options back instead of guessing. "
    "Do NOT reinterpret this as a request to perform the end task yourself. "
    "The capability may belong to the tool agent itself (a plugin, skill, or "
    "MCP server) rather than to any codebase -- check your own extension "
    "mechanisms first."
)

# LLM-driven fallback delegation. The deterministic parsers above can't cover
# every phrasing, so the persona is also told (LLM_DELEGATE_STYLE) to embed
# [[delegate: task]] in its reply whenever the user needs live information or a
# real-world action it can't perform. LLMDelegateTap strips the marker from the
# spoken text and dispatches the task through the same confirmation gate --
# dispatch still happens in code, the LLM only gets to *request* it.
AGENT_LLM_DELEGATE = _env_bool("AGENT_LLM_DELEGATE", True)
LLM_DELEGATE_STYLE = (
    " You have no internet access and cannot see files, apps, or live data "
    "yourself; a tool agent does real-world work for you. The ONLY way to "
    "engage it is to end your reply with a marker shaped like "
    "[[delegate: TASK]], where you replace TASK with the actual job in your "
    "own words -- for example, [[delegate: look up tonight's weather in "
    "Dallas]] or [[delegate: list the files in the project folder]]. Never "
    "write TASK, 'clear task description', or any other placeholder inside the "
    "marker: a marker without a real, specific task is discarded and nothing "
    "runs. Saying you are checking, dispatching, "
    "summoning, or verifying something does NOTHING unless that same reply "
    "carries the marker. When the user wants live information (weather, news, "
    "prices, places, directions, sports results) or an action you cannot do, "
    "never invent an answer and never pretend work is happening: say in one "
    "short sentence that you're sending it to your agent, and include the "
    "marker. If something cannot be done, say so plainly instead of promising."
    " Do not infer gender from tool-agent names; Hermes/hermes is "
    "female. For other tool agents, use their name or neutral 'agent' unless "
    "the user has given you a specific preference."
)

# Nouns the persona may use for its tool agent (backend names and spoken
# aliases are matched too). If an LLM reply pairs one of these with a
# dispatch-style verb but carries no [[delegate: ...]] marker, nothing was
# actually sent -- the session holds the original request as a real pending
# confirmation instead of trusting a second LLM response to emit the marker.
AGENT_PROMISE_NOUNS = ("agent", "bat computer")

# Appended to the system prompt and refreshed on every user turn so the model
# knows the real date/time (it has no clock) and who its tool agent is.
# {hermes_note} is only filled in when the current tool agent is actually a
# Hermes variant -- it used to be unconditional text, so the persona called
# every backend "Hermes" no matter which agent (mock, codex, claude-code...)
# was actually selected (jess_runtime.log 2026-07-10).
RUNTIME_CONTEXT_TEMPLATE = (
    "\n\nCurrent local date and time: {now}. Your tool agent is '{agent}'.{hermes_note}"
)
HERMES_GENDER_NOTE = " Hermes is female: refer to her as she/her, never he/him."

# What the LLM is told INSTEAD of your raw command once the job is actually
# dispatched -- so her acknowledgment is truthful, short, and in-character.
DELEGATION_ACK_PROMPT = (
    "[Voice delegation dispatched -- you just sent this task to agent "
    "'{agent}': {task}. Tell the user in ONE short sentence that it's "
    "running and you'll speak up when it finishes.]"
)
# Used instead of DELEGATION_ACK_PROMPT when the conversation hub has not yet
# picked a target agent (evidence-based selection happens after the ack is
# already spoken) -- so the ack never claims a specific agent it can't name yet.
DELEGATION_ACK_PENDING_SELECTION_PROMPT = (
    "[Voice delegation dispatched -- you just sent this task: {task}. RAP is "
    "finding the right agent for it now. Tell the user in ONE short sentence "
    "that it's being sent and you'll speak up once an agent is on it.]"
)
# How the update is handed to the LLM. Keep it short so the spoken reply is short.
AGENT_UPDATE_PROMPT = (
    "[Background task update -- relay this to the user in ONE short sentence, "
    "in your own voice: {update}]"
)
# Spoken when a delegation is HELD for confirmation instead of dispatched.
DELEGATION_CONFIRM_PROMPT = (
    "[A delegation needs the user's confirmation before it runs -- it could change "
    "files or the system. In ONE short sentence, tell them you're about to have "
    "agent '{agent}' do this: {task} -- and ask them to say 'confirm' to proceed or "
    "'cancel' to stop.]"
)
AGENT_CONFIRM_APPROVED_PROMPT = (
    "[The user confirmed. In ONE short sentence, tell them agent '{agent}' is now "
    "running the task and you'll speak up when it finishes.]"
)
AGENT_CONFIRM_DENIED_PROMPT = (
    "[The user cancelled the delegation to agent '{agent}'. Acknowledge in ONE short "
    "sentence that you did NOT run it.]"
)
# Task strings that mean the model parroted a prompt example instead of naming
# a real task; markers carrying one of these are ignored rather than dispatched.
DELEGATION_PLACEHOLDER_TASKS = (
    "clear task description",
    "task",
    "task description",
    "...",
    # Smaller models copy the prompt's slot name straight into the marker.
    "TASK",
    "<task>",
    "the task",
    "your task",
    "specific task",
    "actual job",
)

# Marker that prefixes every memory block mem0 injects into the context. Shared
# by mem0_setup.py (which writes it) and memory.py (which strips stale copies on
# save) so the two can never drift apart. Without the strip, mem0 stacks a fresh
# block onto the context every turn and it bloats the prompt into oblivion.
MEM0_MEMORY_HEADER = "Here's what I remember about you from past chats:"

# Stable prefixes of every one-shot bracketed instruction the app injects into
# the context (delegation acks, agent updates/questions, confirmation flow).
# memory.py strips messages with these prefixes on save; anything injected via
# a template above MUST be covered here or it piles up in jess_memory.json
# across restarts. Enforced by tests/test_memory_strip.py.
EPHEMERAL_PROMPT_PREFIXES = (
    "[Voice delegation dispatched",
    "[Result returned by agent",
    "[Background task update",
    "[A background agent needs the user's input",
    "[A delegation needs the user's confirmation",
    "[The user confirmed.",
    "[The user cancelled the delegation",
    "[Correction --",
    "[Agent model control:",
    "[Not dispatched --",
    # brain.py's BrainSession.ANNOUNCE_PREFIX: a finished/failed background
    # job with no speaker of its own is relayed back through the ordinary
    # text-turn pipeline as a synthetic "[[announce]] [id=...] [Agent job
    # update: ...]" prompt so the persona can summarize it out loud. It is
    # never something Ant said and must not linger in memory as if it were
    # (2026-09-25 Phase B3: these were being persisted as fake user turns).
    "[[announce]]",
)

# ---------------------------------------------------------------------------
# Persona orchestration -- Local / Cloud / Local+Cloud (orchestration/).
# The persona is a dispatcher: this controls whether ORCHESTRATION REASONING
# itself (which harness to trust, how to interpret an ambiguous result) may
# escalate to a cloud model, on top of the existing local intent_router/
# AgentBridge dispatch pipeline above -- it never replaces that pipeline.
# Modes:
#   "local"  -- orchestration reasoning never leaves this machine.
#   "cloud"  -- prefer cloud reasoning (via the official GitHub Copilot SDK)
#               whenever it's available and authenticated; falls back to
#               local automatically otherwise.
#   "hybrid" -- local-first, escalating to cloud only when the risk score
#               crosses ORCHESTRATION_CLOUD_THRESHOLD or a hard trigger
#               fires (see orchestration/orchestrator.py). RECOMMENDED
#               DEFAULT: local stays free/instant for ordinary turns, cloud
#               only engages when local orchestration is genuinely unsure.
# ---------------------------------------------------------------------------
ORCHESTRATION_MODE = _env("ORCHESTRATION_MODE", "hybrid").strip().lower()
if ORCHESTRATION_MODE not in {"local", "cloud", "hybrid"}:
    raise ValueError(f"ORCHESTRATION_MODE must be local|cloud|hybrid, got {ORCHESTRATION_MODE!r}")
# Per-persona override, e.g. {"Jarvis": "hybrid"}. Any persona not listed
# falls back to ORCHESTRATION_MODE.
ORCHESTRATION_PERSONA_MODES = _parse_string_map(
    _env("ORCHESTRATION_PERSONA_MODES_JSON", ""), "ORCHESTRATION_PERSONA_MODES_JSON"
)
# TUNABLE HEURISTIC weights, not an authoritative formula -- see
# orchestration/risk.py. Must sum to ~1.0 (validated when the orchestrator is
# constructed). Override individual factors via JSON, e.g.
# {"context_dependency": 0.25}; factors not listed keep their default below.
# Every factor is measured per turn (see orchestration/risk.py) -- a constant
# would hold weight while expressing nothing, which is what previously kept
# scores bunched near the floor.
_ORCHESTRATION_RISK_WEIGHT_OVERRIDES = _parse_float_map(
    _env("ORCHESTRATION_RISK_WEIGHTS_JSON", ""), "ORCHESTRATION_RISK_WEIGHTS_JSON"
)
ORCHESTRATION_RISK_WEIGHTS = {
    "context_dependency": 0.22,
    "constraint_complexity": 0.20,
    "harness_selection_uncertainty": 0.18,
    "result_interpretation_need": 0.15,
    "sequential_coordination": 0.12,
    "routing_disagreement": 0.08,
    "multimodal_capability_need": 0.03,
    "previous_routing_failure": 0.02,
    **_ORCHESTRATION_RISK_WEIGHT_OVERRIDES,
}
# score <= this -> local. score >= ORCHESTRATION_CLOUD_THRESHOLD -> cloud.
# Between the two (hybrid mode only): local unless a hard trigger fires.
ORCHESTRATION_LOCAL_THRESHOLD = float(_env("ORCHESTRATION_LOCAL_THRESHOLD", "0.39"))
ORCHESTRATION_CLOUD_THRESHOLD = float(_env("ORCHESTRATION_CLOUD_THRESHOLD", "0.65"))
# Below this routing confidence, harness selection is a hard trigger for
# cloud reasoning in hybrid mode ("harness-selection confidence < .75").
ORCHESTRATION_HARNESS_CONFIDENCE_FLOOR = float(
    _env("ORCHESTRATION_HARNESS_CONFIDENCE_FLOOR", "0.75")
)
# Concurrency / loop protection -- independent of any one harness's own
# limits, and independent of what a harness's own output claims.
ORCHESTRATION_GLOBAL_JOB_CAP = int(_env("ORCHESTRATION_GLOBAL_JOB_CAP", "4"))
ORCHESTRATION_HARNESS_JOB_CAP = int(_env("ORCHESTRATION_HARNESS_JOB_CAP", "1"))
# Per-harness overrides of the cap above, e.g. {"codex": 2}. Hermes keeps its
# own one-session lock whatever this says.
ORCHESTRATION_HARNESS_JOB_CAPS = {
    agent: int(cap)
    for agent, cap in _parse_float_map(
        _env("ORCHESTRATION_HARNESS_JOB_CAPS_JSON", ""), "ORCHESTRATION_HARNESS_JOB_CAPS_JSON"
    ).items()
}
# economy | balanced | performance | cloud_preferred -- see orchestration/quota.py.
# RECOMMENDED DEFAULT (already the default below): "balanced" -- pairs with
# ORCHESTRATION_MODE=hybrid above for the recommended Hybrid + Balanced setup.
ORCHESTRATION_QUOTA_STRATEGY = _env("ORCHESTRATION_QUOTA_STRATEGY", "balanced").strip().lower()
if ORCHESTRATION_QUOTA_STRATEGY not in {"economy", "balanced", "performance", "cloud_preferred"}:
    raise ValueError(
        "ORCHESTRATION_QUOTA_STRATEGY must be economy|balanced|performance|cloud_preferred, "
        f"got {ORCHESTRATION_QUOTA_STRATEGY!r}"
    )
# Small local model used for ORCHESTRATION REASONING itself (not the voice
# chat model) -- defaults to the already-resident intent classifier model to
# preserve this repo's co-residency VRAM discipline (see INTENT_MODEL above).
ORCHESTRATION_REASONING_MODEL = _env("ORCHESTRATION_REASONING_MODEL", "") or INTENT_MODEL
ORCHESTRATION_TELEMETRY_FILE = _env(
    "ORCHESTRATION_TELEMETRY_FILE", str(DATA_DIR / "orchestration_telemetry.jsonl")
)

# ---------------------------------------------------------------------------
# GitHub Copilot -- the cloud reasoning provider, via the OFFICIAL
# `github-copilot-sdk` package (pip install github-copilot-sdk; GA
# 2026-06-02). RAP does not implement its own OAuth/device-flow and stores no
# token itself: authentication is entirely the SDK's own -- by default it
# reuses "GitHub signed-in user" credentials from `copilot auth login`
# (stored by the CLI in the OS keychain). Set COPILOT_GITHUB_TOKEN / GH_TOKEN
# / GITHUB_TOKEN (the SDK's own env vars, auto-detected by the SDK) to
# override; RAP never reads or forwards a token itself.
# ---------------------------------------------------------------------------
# Capability name -> exact model id, overriding the doc-confirmed defaults in
# orchestration/providers/copilot.py (e.g. {"reasoning": "gpt-5.1"}).
COPILOT_MODEL_MAP = _parse_string_map(_env("COPILOT_MODEL_MAP_JSON", ""), "COPILOT_MODEL_MAP_JSON")
# "low" | "medium" | "high" | "xhigh" | "max", only for models that support
# it (see CopilotProvider.list_models()); empty leaves the SDK's own default.
COPILOT_REASONING_EFFORT = _env("COPILOT_REASONING_EFFORT", "")
