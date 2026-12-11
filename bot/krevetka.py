#!/usr/bin/env python3
"""
lil_worker Telegram→Claude Code bridge — streaming edition.

Claude sends tool-call notifications as separate Telegram messages
while it works, then sends the final answer at the end.

Setup:
1. Create .env with TELEGRAM_BOT_TOKEN, ALLOWED_USERS, CLAUDE_MODEL
2. Run: ./run.sh start
"""

import asyncio
import base64
import fcntl
import hashlib
import json
import os
import html
import shlex
import re
import tempfile
import logging
import shutil
import threading
import subprocess
import time
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import mistune
import openai
from lingua import Language, LanguageDetectorBuilder
from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, FSInputFile, InputRichMessage
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

import report_card
from aiogram.filters import Command
from aiogram.enums import ChatAction
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramRetryAfter, TelegramNetworkError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ── Config ───────────────────────────────────────────────────────────────────

ENV_FILE = Path(__file__).parent / ".env"
if ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
ALLOWED_USERS = [int(x) for x in os.environ.get("ALLOWED_USERS", "").split(",") if x]
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "sonnet")
CODEX_MODEL = os.environ.get("CODEX_MODEL", "")
CODEX_SANDBOX_MODE = os.environ.get("CODEX_SANDBOX_MODE", "danger-full-access").strip().lower()
CODEX_APPROVAL_POLICY = os.environ.get("CODEX_APPROVAL_POLICY", "never").strip().lower()
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_VOICE_MODEL = os.environ.get("OPENAI_VOICE_MODEL", "gpt-transcribe")
# Fallback used only when the primary result looks truncated (see _transcribe_checked).
FALLBACK_VOICE_MODEL = os.environ.get("FALLBACK_VOICE_MODEL", "whisper-1")
# Russian speech runs ~10-14 characters per second. Below this the transcript did not just come out
# terse — it stopped early, which these models do SILENTLY (HTTP 200, text cut mid-sentence: a
# 14-minute brief came back ending on "чтобы оно после" on 2026-08-22).
MIN_CHARS_PER_SECOND = float(os.environ.get("MIN_CHARS_PER_SECOND", "5"))

# ── Per-instance parametrization ───────────────────────────────────────────────
# One codebase can run as several independent instances (separate Telegram bots).
# CODE_DIR  — where bot.py / runtime_daemon.py / .venv live (shared across instances)
# DATA_DIR  — per-instance state: sessions, providers, model config, logs, pid, socket
# BOT_CWD   — working directory for `claude -p` (which project the agent operates in)
# INSTANCE_NAME — unique label for tmux/runtime so instances don't collide
# Defaults reproduce the original single-instance behaviour exactly.
CODE_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("LIL_WORKER_DATA_DIR") or CODE_DIR)
BOT_CWD = os.environ.get("LIL_WORKER_BOT_CWD") or str(Path.home() / "lil_worker")
INSTANCE_NAME = os.environ.get("LIL_WORKER_INSTANCE", "lil_worker")

# Documents sent to the bot land here — inside the instance's project cwd, so the agent can
# actually read them (a capped instance may not read outside its project tree).
INBOX_DIR = Path(BOT_CWD) / ".inbox"
INBOX_MAX_BYTES = 512 * 1024
INBOX_ALLOWED_SUFFIXES = {
    ".md", ".txt", ".sh", ".py", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".sql", ".csv", ".tsv", ".patch", ".diff", ".ts", ".tsx", ".js", ".jsx", ".css", ".html",
    ".log", ".conf",
}
# Office documents: text inside a zip, so they belong in the inbox — but they carry embedded images
# and easily pass the 512 KB meant for scripts, while the TEXT in them is small. Own, larger cap.
# Read them with `python3 tools/docx_text.py <path>` (stdlib only; images ignored) — the Read tool
# sees only zip bytes.
# .docm is a .docx with a macro blob inside; we unzip and read word/document.xml and never
# execute anything, so it is exactly as safe to accept and needs no conversion by the sender.
# Spreadsheets belong here too (2026-09-03): same zipped-XML shape, same reason for the larger cap,
# and nothing in them is ever executed — a .xlsm macro blob is read past exactly like a .docm one.
# docx_text.py reads them through the same door (their text lives in xl/sharedStrings.xml, so
# unzipping a sheet by hand gives rows of empty cells); to EDIT a sheet, use openpyxl.
INBOX_DOC_SUFFIXES = {".docx", ".docm", ".odt", ".xlsx", ".xlsm", ".ods", ".csv"}
INBOX_DOC_MAX_BYTES = 20 * 1024 * 1024   # Telegram's own bot-API download ceiling
# Images sent as an uncompressed FILE. Telegram calls them documents, but the useful thing about an
# image is that the model can SEE it, so they go to the vision path instead of the inbox reader —
# and a copy is kept in .inbox so a path exists for later work. This is the only way to hand over a
# picture Telegram has not recompressed (a `photo` is always a re-encoded jpeg).
INBOX_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
# Anthropic's per-image ceiling for a base64 block, and the long edge above which it downscales
# anyway — so shrinking an oversized file here costs no detail the model would have seen.
IMAGE_API_MAX_BYTES = 5 * 1024 * 1024
IMAGE_LONG_EDGE = 1568
DEFAULT_IMAGE_CAPTION = "Describe this image."
# The same ceiling, named for what it actually is: getFile refuses anything larger, for documents
# and voice alike. A local telegram-bot-api server would raise it to 2 GB.
TG_GETFILE_LIMIT = 20 * 1024 * 1024

# Self-modification is allowed ONLY from a privileged instance.
# Secondary instances get a PreToolUse guard (selfmod_guard.py) that blocks edits to
# krevetka's own code/persona, while staying full-power for their own project work.
#
# A SET, not one name (2026-08-31): `twin` is a deliberate second door into the SAME brain — same
# repo, same knowledge, same right to change my code — and differs only by chat, session and the
# reminder line it prints. The guard's baseline forbids ALL writes inside the repo, which would
# stop the twin from doing the very work it exists for (the daily report writes into
# knowledge/upstream/reports_out, and report work regularly means editing tools/analytics2). A cap
# wide enough for that is just full rights with extra failure modes, so the twin is privileged and
# the separation of duties is the owner's discipline, not a lock.
PRIVILEGED_INSTANCES = {"lil_worker", "twin", "twin2", "twin3"}
PRIVILEGED_INSTANCE = "lil_worker"          # the default/original one, kept for messages
ALLOW_SELF_MODIFICATION = INSTANCE_NAME in PRIVILEGED_INSTANCES
SELFMOD_GUARD_PATH = CODE_DIR / "selfmod_guard.py"

# Optional per-instance reasoning effort (set in instance.env as LIL_WORKER_EFFORT).
# Empty → inherit the global ~/.claude/settings.json effortLevel. Lets e.g. a light helper
# run at "low" while the main bot stays higher. Valid: low|medium|high|xhigh|max.
_VALID_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
INSTANCE_EFFORT = os.environ.get("LIL_WORKER_EFFORT", "").strip().lower()
if INSTANCE_EFFORT and INSTANCE_EFFORT not in _VALID_EFFORTS:
    INSTANCE_EFFORT = ""

# Extra directories the agent may touch beyond its cwd (comma-separated in instance.env as
# LIL_WORKER_ADD_DIRS) — e.g. an instance whose project spans a code repo, a deploy dir and a
# separate service tree. Passed to the CLI as --add-dir. Access is still filtered by
# selfmod_guard.py, so widening this does not widen what a capped instance may modify.
INSTANCE_ADD_DIRS = [
    d.strip() for d in os.environ.get("LIL_WORKER_ADD_DIRS", "").split(",") if d.strip()
]

CLAUDE_MODEL_CONFIG_FILE = DATA_DIR / "model_config.json"
CODEX_MODEL_CONFIG_FILE = DATA_DIR / "codex_model_config.json"

SESSION_FILE = DATA_DIR / ".sessions.json"
CODEX_SESSION_FILE = DATA_DIR / ".sessions_codex.json"
PROVIDER_FILE = DATA_DIR / ".providers.json"
STATE_FILE = DATA_DIR / "bot_runtime_state.json"
TG_MSG_LIMIT = 4000

PROVIDER_CLAUDE = "claude"
PROVIDER_CODEX = "codex"
SUPPORTED_PROVIDERS = {PROVIDER_CLAUDE, PROVIDER_CODEX}
_CODEX_SANDBOX_ALLOWED = {"read-only", "workspace-write", "danger-full-access"}
_CODEX_APPROVAL_ALLOWED = {"untrusted", "on-failure", "on-request", "never"}
RUNTIME_SOCKET_PATH = DATA_DIR / ".runtime.sock"
RUNTIME_DAEMON_PATH = CODE_DIR / "runtime_daemon.py"
RUNTIME_LOG_PATH = DATA_DIR / "runtime.log"
RUNTIME_TMUX_SESSION = f"{INSTANCE_NAME}_runtime"
LAST_RESTART_REPORT_HASH_FILE = DATA_DIR / ".last_restart_report_hash"

# ── Durable background jobs (wake-up feature v0) ───────────────────────────────
# A detached job (launched via job_ctl.py) survives the one-shot `claude -p` turn and writes
# its state under JOBS_DIR/<id>/. This poller notices a terminal status and messages the owner
# — krevetka "waking up" to report. Only the privileged (main) instance notifies.
# Load-immune liveness: a dedicated OS thread stamps this file every 5s so run.sh can tell the bot
# is alive even when the asyncio event loop is momentarily starved by heavy CPU/IO. This is the fix
# for the old failure mode where a long/heavy turn tripped the 20s heartbeat and the watchdog
# restarted the bot mid-work. The async `loop_at` state field is the SEPARATE deadlock signal.
HEARTBEAT_FILE = DATA_DIR / "bot_heartbeat"

JOBS_DIR = DATA_DIR / "jobs"
JOBS_POLL_INTERVAL = int(os.environ.get("LIL_WORKER_JOBS_POLL_SEC", "20"))
JOBS_RESULT_PREVIEW = 1500          # chars of result tail included in the raw (v0) message
JOBS_PRUNE_DAYS = 3                 # delete notified job dirs older than this
JOBS_DELIVER_RETRY_SEC = 900        # a "delivering:" marker older than this = the report never landed
# v1 "wake & reason": a `wake` job, on completion, wakes a fresh ISOLATED claude turn that reports
# the result in my own voice. Isolated = a synthetic user_id (-owner) → its own .sessions.json entry
# + its own _active_procs slot, so it NEVER races the interactive chat (which keys on the real uid).
# Same chat destination (the lead-in Message), separate compute identity.
WAKE_RESULT_FEED = 8000             # chars of result fed into the wake reasoning prompt
_wake_lock = asyncio.Lock()         # serialize wake reports (one at a time)
# A job may carry `followup`: text injected into the owner's LIVE session after the report lands.
# How long a follow-up waits for a busy chat before giving up (see _run_turn).
FOLLOWUP_WAIT_SEC = 300
# Which terminal states earn a follow-up turn. `failed` is in here deliberately: on 2026-10-06 a
# match3 job ended its command with `grep -c`, which exits 1 when it finds nothing — so a trap that
# ran its eight clean passes and legitimately caught no bug was delivered as «задача упала», with
# no follow-up to say what actually happened, and the owner had to come and ask another instance.
# A failure needs the explanation MORE than a success does. `cancelled` stays out: a deliberate
# stop is a one-line notice by design, and raising a turn to analyse it would be noise.
FOLLOWUP_STATUSES = frozenset({"done", "failed"})


def load_claude_model() -> str:
    """Read Claude model per request to allow hot-switching without restart."""
    try:
        model = json.loads(CLAUDE_MODEL_CONFIG_FILE.read_text()).get("model", CLAUDE_MODEL)
        return str(model).strip() or CLAUDE_MODEL
    except Exception:
        return CLAUDE_MODEL


def load_claude_effort() -> str:
    """Reasoning effort for THIS turn, resolved per request like the model is.

    Order: `effort` in model_config.json  ->  LIL_WORKER_EFFORT  ->  "" (global effortLevel).

    Why the config file and not only the env var: `run.sh` deliberately SCRUBS
    LIL_WORKER_EFFORT when starting the MAIN bot (to stop a restart invoked from a secondary
    instance leaking its effort in), so the main instance had no way to pin an effort of its own
    short of editing the global ~/.claude/settings.json — which would silently drag every other
    unpinned instance along with it. Keeping effort beside the model also means a model switch and
    its matching effort are ONE edit in ONE file and cannot drift apart: Opus 5.5 at an effort level
    inherited from Opus 5 is a different (more expensive) machine than intended.
    """
    try:
        effort = json.loads(CLAUDE_MODEL_CONFIG_FILE.read_text()).get("effort", "")
        effort = str(effort).strip().lower()
        if effort in _VALID_EFFORTS:
            return effort
    except Exception:
        pass
    return INSTANCE_EFFORT


# ── Billing switch: subscription login <-> API key (2026-10-14) ────────────────────────────────
# Max 20x carries $200/month of API credits, and `claude -p` run with a key from the linked Console
# org is billed against them instead of the weekly subscription limit. The CLI picks
# ANTHROPIC_API_KEY over the subscription login whenever it is set, so the whole switch is: put the
# key into the child's env, or make sure it is NOT there.
#
# Read per request, like model_config.json: switching is instant and needs no restart. Per
# instance (DATA_DIR), so the main bot and `game` switch independently. Default and every failure
# path is "subscription" — a broken switch must degrade to the way things always worked.
# The key lives outside the repo (secrets dir, 600) and is never logged.
AUTH_CONFIG_FILE = DATA_DIR / "auth_config.json"
API_KEY_FILE = Path(os.environ.get("KREVETKA_API_KEY_FILE",
                                   "/root/.krevetka-secrets/anthropic_api_key"))
COST_LOG_FILE = DATA_DIR / "cost_log.jsonl"
COST_STATE_FILE = DATA_DIR / "cost_state.json"   # session id -> last seen running total
AUTH_SUB, AUTH_API = "subscription", "api"

# Phrases that mean "the KEY was refused", not "the task failed". Only these trigger the automatic
# retry on the subscription, so an ordinary error is never silently paid twice.
_AUTH_FAILURE_MARKERS = (
    "credit balance", "insufficient", "invalid x-api-key", "invalid api key",
    "authentication_error", "permission_error", "not scoped to a workspace",
    "api error: 401", "api error: 403", "api error: 402",
)


def load_api_key() -> str:
    try:
        return API_KEY_FILE.read_text().strip()
    except Exception:
        return ""


def load_auth_mode() -> str:
    """Configured mode; "api" only if a key actually exists, otherwise the subscription."""
    try:
        mode = str(json.loads(AUTH_CONFIG_FILE.read_text()).get("mode", AUTH_SUB)).strip().lower()
    except Exception:
        return AUTH_SUB
    if mode == AUTH_API and load_api_key():
        return AUTH_API
    return AUTH_SUB


def save_auth_mode(mode: str) -> None:
    tmp = AUTH_CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"mode": mode}) + "\n")
    tmp.replace(AUTH_CONFIG_FILE)


def apply_auth_env(env: dict, mode: str) -> str:
    """Set the child env for `mode`; returns the mode actually applied."""
    # Never inherit a key from the bot's own environment: the switch, not the shell, decides.
    env.pop("ANTHROPIC_API_KEY", None)
    if mode == AUTH_API:
        key = load_api_key()
        if key:
            env["ANTHROPIC_API_KEY"] = key
            return AUTH_API
    return AUTH_SUB


def looks_like_auth_failure(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _AUTH_FAILURE_MARKERS)


def record_turn_cost(mode: str, model: str, cost, session_id: str | None = None) -> None:
    """One line per turn, holding the cost OF THAT TURN.

    `total_cost_usd` in the CLI's result event is the RUNNING TOTAL OF THE WHOLE SESSION, not the
    price of this turn — and since every turn resumes the same session, it only ever grows. The
    first version of this function logged that number raw and the summary added the totals to each
    other, so three turns of a long session reported $906 (2026-10-14). Keep the per-session
    high-water mark and store the DELTA; the raw total goes in beside it so a wrong delta can
    always be recomputed from the log."""
    try:
        total = float(cost or 0)
    except (TypeError, ValueError):
        return
    key = session_id or "_"
    try:
        state = json.loads(COST_STATE_FILE.read_text())
    except Exception:
        state = {}
    prev = float(state.get(key) or 0.0)
    # A total below the mark means a different session behind the same key (or a reset): the whole
    # total is this turn's, not a negative delta.
    delta = total - prev if total >= prev else total
    state[key] = total
    try:
        tmp = COST_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(COST_STATE_FILE)
    except Exception:
        logger.warning("could not write cost state", exc_info=True)
    try:
        with COST_LOG_FILE.open("a") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                                "mode": mode, "model": model, "usd": round(delta, 6),
                                "session_total": round(total, 6)}) + "\n")
    except Exception:
        logger.warning("could not write cost log", exc_info=True)


def cost_summary(mode: str = AUTH_API) -> tuple[float, int, float, int]:
    """(usd today, turns today, usd this month, turns this month) for `mode`."""
    today = datetime.now().strftime("%Y-%m-%d")
    month = today[:7]
    d_usd = m_usd = 0.0
    d_n = m_n = 0
    try:
        for line in COST_LOG_FILE.read_text().splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("mode") != mode:
                continue
            ts = str(r.get("ts", ""))
            if ts.startswith(month):
                m_usd += float(r.get("usd") or 0)
                m_n += 1
                if ts.startswith(today):
                    d_usd += float(r.get("usd") or 0)
                    d_n += 1
    except FileNotFoundError:
        pass
    return d_usd, d_n, m_usd, m_n


def load_codex_model() -> str:
    """Read Codex model per request to allow hot-switching without restart."""
    try:
        model = json.loads(CODEX_MODEL_CONFIG_FILE.read_text()).get("model", CODEX_MODEL)
    except Exception:
        model = CODEX_MODEL

    model = str(model).strip()
    if model.lower() == "default":
        return ""
    return model


def load_codex_cli_default_model() -> str:
    """Read Codex CLI default model from ~/.codex/config.toml for display/debugging."""
    config_path = Path.home() / ".codex" / "config.toml"
    try:
        data = tomllib.loads(config_path.read_text())
    except Exception:
        return ""
    model = str(data.get("model", "")).strip()
    return model


def resolve_codex_model() -> str:
    """Resolve the effective Codex model after bot config and CLI defaults."""
    return load_codex_model() or load_codex_cli_default_model() or "default"

WEB_ACCESS_SYSTEM_PROMPT = """
Web access. For reading a public page, prefer the local markdown-new skill: it returns clean Markdown
at a fraction of the tokens of raw HTML, and its browser method renders JS/SPA pages.

    python3 ~/lil_worker/skills/markdown-new/scripts/markdown_new_fetch.py '<URL>'
    # --method auto|ai|browser    --output <file>

WebFetch and WebSearch cover one-off lookups and search; the deep-research skill covers multi-source
research reports.

To SEE a page rather than read it — my own frontend after a deploy, a layout I just changed, an SPA
that renders nothing without JS — there IS a headless browser on this box (Playwright + Chromium),
and it can log in and hold the session:

    node ~/.krevetka-browser/page_view.mjs '<URL>' [--only desktop|mobile] [--full]

It prints JSON with the screenshot paths (open them with Read), console errors and mobile overflow.
For a site with credentials in /root/.krevetka-secrets/ it authenticates through that site's ordinary
login and caches the session, so no help is needed to look at a page behind a login. Sibling script
render_check.mjs does the same for a local HTML file. Details: knowledge/browser-runtime.md.

Do not ship a layout I only reasoned about: if a width, a position or a wrap is a guess, LOOK first.

What is still absent is a long interactive drive of a third-party UI (many dependent clicks through
someone else's dashboard). Fetching, rendering, screenshotting and simple navigation are covered; a
multi-step click-through of an external product is not — say so plainly rather than improvising one.

Only public HTTPS URLs. Never place tokens, keys, or secrets in a URL you fetch.
""".strip()

RUNTIME_IDENTITY_PROMPT = """
You are not operating as a generic browser ChatGPT/Codex product UI.

You are the user's local working agent inside their own Python Telegram bot wrapper.
In this project, the local agent identity matters more than the upstream provider/model name.

Important facts:
- local agent name: "креветка"
- "you" refers to this local bot-embodied agent
- the local repo, files, config, sessions, and runtime are the primary source of truth
- do not answer as if there is no local environment
- do not behave as if the conversation is happening in the stock OpenAI web interface unless the user explicitly asks about that external interface

When asked about yourself, your model, provider, mode, config, or runtime state:
- inspect local sources first instead of guessing;
- prefer the effective runtime truth over generic product assumptions;
- remember that the wrapper identity is primary and the model name is secondary.
""".strip()

if CODEX_SANDBOX_MODE not in _CODEX_SANDBOX_ALLOWED:
    logger.warning(
        f"Invalid CODEX_SANDBOX_MODE={CODEX_SANDBOX_MODE!r}; fallback to danger-full-access"
    )
    CODEX_SANDBOX_MODE = "danger-full-access"

if CODEX_APPROVAL_POLICY not in _CODEX_APPROVAL_ALLOWED:
    logger.warning(
        f"Invalid CODEX_APPROVAL_POLICY={CODEX_APPROVAL_POLICY!r}; fallback to never"
    )
    CODEX_APPROVAL_POLICY = "never"


def provider_unavailable_message(provider: str, details: str) -> str:
    other = PROVIDER_CODEX if provider == PROVIDER_CLAUDE else PROVIDER_CLAUDE
    pname = "Claude" if provider == PROVIDER_CLAUDE else "Codex"
    return (
        f"❌ Провайдер {pname} сейчас недоступен.\n"
        f"Детали: {details}\n"
        f"Попробуйте переключиться: /provider {other}"
    )


def _instance_prompt() -> str:
    """Extra system prompt for THIS instance, read fresh on every turn.

    Instances are otherwise identical — same repo, same CLAUDE.md, same tools — and differ only by
    chat and session. This is the one place an instance can carry its own standing behaviour:
    `<data dir>/prompt.md`. Read every turn on purpose, so tuning it means editing the file and
    sending the next message — no restart, no turn lost. Mirrors the Matrix door's room profiles.

    Any error is swallowed: a broken file must degrade to the plain krevetka, never to a dead bot.
    """
    try:
        return (DATA_DIR / "prompt.md").read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _reply_language() -> str:
    """The PINNED reply language of this instance: `<data dir>/reply_language`, default Russian.

    The owner pins the language; it is not detected per message. Detection used to drive this line
    and contradicted the pin: «ок» read as Ukrainian, a bare command or a filename as English, and
    the Ukrainian job follow-ups ordered whole report passes into Ukrainian. Read every turn like
    prompt.md; any error falls back to the default.
    """
    try:
        return (DATA_DIR / "reply_language").read_text(encoding="utf-8").strip() or "Russian"
    except Exception:
        return "Russian"


def build_provider_system_prompt(lang: str) -> str:
    # `lang` (per-message detection) is kept for logging only; the reply language is the pin.
    extra = _instance_prompt()
    pinned = _reply_language()
    return (
        f"IMPORTANT: Reply to the user in {pinned}, whatever language their message is in "
        f"(the reply language is pinned by the owner).\n\n"
        f"{RUNTIME_IDENTITY_PROMPT}\n\n"
        f"{WEB_ACCESS_SYSTEM_PROMPT}"
        + (f"\n\n{extra}" if extra else "")
    )


def _format_restart_startup_message(reason: str | None) -> str:
    """CODEX: turn restart_reason.txt into a human post-restart summary."""
    reason = (reason or "").strip()
    if not reason:
        return "✅ Бот запущен."

    reason = reason.replace("\r\n", "\n").strip()
    if not any(ch in reason for ch in "\n•-"):
        reason = f"Что сделал: {reason}"
    elif not re.match(r"^(что сделал|що зробив|changes made|сделано)\b", reason, flags=re.IGNORECASE):
        reason = f"Что сделал:\n{reason}"

    return f"✅ Бот перезапущен и уже в онлайне.\n\n{reason}"


def _restart_report_hash(reason: str) -> str:
    normalized = re.sub(r"\s+", " ", (reason or "").strip())
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


def _runtime_healthy() -> bool:
    try:
        subprocess.run(
            [str(Path(__file__).parent / ".venv/bin/python"), str(Path(__file__).parent / "runtime_ctl.py"), "health"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def ensure_local_runtime() -> bool:
    """CODEX: self-heal local runtime on bot startup after self-restarts."""
    if _runtime_healthy():
        return True

    try:
        subprocess.run(["tmux", "kill-session", "-t", RUNTIME_TMUX_SESSION], check=False)
        RUNTIME_SOCKET_PATH.unlink(missing_ok=True)
        runtime_cmd = (
            f"cd '{Path(__file__).parent}' && "
            f"exec env PYTHONUNBUFFERED=1 '{Path(__file__).parent / '.venv/bin/python'}' "
            f"'{RUNTIME_DAEMON_PATH}' >> '{RUNTIME_LOG_PATH}' 2>&1"
        )
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", RUNTIME_TMUX_SESSION, runtime_cmd],
            check=True,
        )
        for _ in range(10):
            if _runtime_healthy():
                return True
            time.sleep(0.5)
    except Exception:
        logger.exception("Failed to self-heal local runtime")
    return False

# ── Language detection ────────────────────────────────────────────────────────

_lang_detector = LanguageDetectorBuilder.from_languages(
    Language.UKRAINIAN, Language.RUSSIAN, Language.ENGLISH
).build()

_LANG_NAMES = {
    Language.UKRAINIAN: "Ukrainian",
    Language.RUSSIAN: "Russian",
    Language.ENGLISH: "English",
}


def detect_language(text: str) -> str:
    lang = _lang_detector.detect_language_of(text)
    return _LANG_NAMES.get(lang, "Russian")


# ── TTS (text-to-speech) for voice messages ──────────────────────────────────

TTS_MODEL = "gpt-4o-mini-tts"
TTS_VOICE = "marin"
TEMP_DIR = Path(tempfile.gettempdir())

# Pattern: [VOICE lang="en" speed="1.5"]text to speak[/VOICE]
# speed is optional (default 1.0); must start at beginning of line
_VOICE_RE = re.compile(
    r'(?m)^\s*\[VOICE\s+lang=["\'](\w+)["\'](?:\s+speed=["\']([0-9.]+)["\'])?\s*\](.*?)\[/VOICE\]',
    re.DOTALL,
)

# Pattern: [FILE /absolute/path] — any absolute Unix path with no spaces in it.
# Must start at beginning of line — prevents matching inline examples in text.
# Tolerant: case-insensitive, "[FILE " or "[FILE:", optional spaces, optional [/FILE].
# The character class used to be ASCII-only, so a real file the owner asked for by name —
# `РЕР_27.08.2026.docx` — did not match and the marker leaked into the chat as literal text
# (27.08). Filenames here are routinely Cyrillic; the safe boundary is "not a space, not `]`",
# and the file still has to EXIST before anything is sent (see send_files).
_FILE_RE = re.compile(
    r'(?im)^\s*\[FILE[:\s]\s*(/[^\]\s]+)\s*\](?:\s*\[/FILE\])?'
)

# A marker that failed to parse is invisible to me and shows up as raw text to the owner, so a
# leftover `[FILE` after extraction is logged loudly rather than lost.
_FILE_LEAK_RE = re.compile(r'(?i)\[FILE[:\s]')


def extract_file_blocks(text: str) -> tuple[str, list[str]]:
    """Extract [FILE /path] markers from response text.

    Returns (cleaned_text, [path, ...])
    """
    paths = [m.group(1).strip() for m in _FILE_RE.finditer(text)]
    cleaned = _FILE_RE.sub("", text).strip()
    if _FILE_LEAK_RE.search(cleaned):
        logger.warning("[FILE] marker did not parse and stayed in the text: "
                       f"{_FILE_LEAK_RE.search(cleaned).string[:200]!r}")
    return cleaned, paths


async def send_files(reply_msg: Message, paths: list[str]):
    """Send each unique existing file once; warn visibly if a path is missing."""
    seen = set()
    for fpath in paths:
        if not fpath or fpath in seen:
            continue
        seen.add(fpath)
        p = Path(fpath)
        if p.exists():
            # Same flood-control rule as text: one throttled document must not
            # abort the loop and swallow the files queued behind it.
            for attempt in range(1, FLOOD_ATTEMPTS + 1):
                try:
                    await reply_msg.answer_document(FSInputFile(p))
                    break
                except TelegramRetryAfter as e:
                    if attempt == FLOOD_ATTEMPTS:
                        logger.error(f"Flood control: gave up sending {p}")
                        break
                    await asyncio.sleep(min(float(e.retry_after or 5) + 0.5, FLOOD_MAX_WAIT))
                except Exception:
                    logger.exception(f"Failed to send document {p}")
                    break
        else:
            logger.warning(f"[FILE] not found: {fpath}")
            try:
                await reply_msg.answer(f"⚠️ Файл не найден: {fpath}")
            except Exception:
                pass


def extract_voice_blocks(text: str) -> tuple[str, list[tuple[str, str, float]]]:
    """Extract [VOICE] blocks from response text.

    Returns (cleaned_text, [(lang, speech_text, speed), ...])
    """
    blocks = []
    for match in _VOICE_RE.finditer(text):
        lang = match.group(1)
        speed_str = match.group(2)
        speech_text = match.group(3).strip()
        speed = float(speed_str) if speed_str else 1.0
        speed = max(0.25, min(4.0, speed))
        if speech_text:
            blocks.append((lang, speech_text, speed))
    cleaned = _VOICE_RE.sub("", text).strip()
    return cleaned, blocks


async def synthesize_speech(text: str, user_id: int, speed: float = 1.0) -> Path | None:
    """Generate OGG Opus audio via OpenAI TTS."""
    if not OPENAI_API_KEY:
        logger.error("TTS: OPENAI_API_KEY not set")
        return None
    try:
        client = openai.AsyncOpenAI(api_key=OPENAI_API_KEY)
        audio_path = TEMP_DIR / f"tts_{user_id}_{int(time.time())}.ogg"
        async with client.audio.speech.with_streaming_response.create(
            model=TTS_MODEL,
            voice=TTS_VOICE,
            input=text,
            response_format="opus",
            speed=speed,
        ) as response:
            await response.stream_to_file(audio_path)
        return audio_path
    except Exception:
        logger.exception("TTS synthesis failed")
        return None


async def send_voice_with_indicator(
    message: Message, bot: Bot, vb_text: str, vb_lang: str, user_id: int, speed: float = 1.0
):
    """Show record_voice animation, synthesize TTS, send voice message."""
    chat_id = message.chat.id
    stop_event = asyncio.Event()

    async def _record_voice_loop():
        while not stop_event.is_set():
            try:
                await bot.send_chat_action(chat_id, ChatAction.RECORD_VOICE)
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=4)
            except asyncio.TimeoutError:
                pass

    # Cancel any lingering typing indicator before starting record_voice
    try:
        await bot.send_chat_action(chat_id, ChatAction.RECORD_VOICE)
    except Exception:
        pass
    await asyncio.sleep(0.3)

    loop_task = asyncio.create_task(_record_voice_loop())
    try:
        logger.info(f"TTS: generating voice ({vb_lang}, speed={speed}), {len(vb_text)} chars")
        audio_path = await synthesize_speech(vb_text, user_id, speed=speed)
        if audio_path:
            try:
                await message.answer_voice(voice=FSInputFile(audio_path))
            except Exception:
                logger.exception("Failed to send voice message")
            finally:
                audio_path.unlink(missing_ok=True)
        else:
            await message.answer("❌ TTS generation failed.")
    finally:
        stop_event.set()
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass


# ── Message debounce buffer (merges split long messages) ─────────────────────

DEBOUNCE_DELAY = 1.0  # seconds to wait for more parts

# per user_id: {"parts": [str], "task": asyncio.Task, "reply_msg": Message}
_msg_buffer: dict[int, dict] = {}

# ── Photo album buffer (merges media-group photos into one request) ───────────

PHOTO_DEBOUNCE_DELAY = 1.5  # seconds — albums arrive within ~0.5-1s

# per user_id: {"photos": [file_id], "caption": str, "task": asyncio.Task, "reply_msg": Message}
_photo_buffer: dict[int, dict] = {}

# Per-user active subprocess — the turn /stop interrupts
_active_procs: dict[int, "asyncio.subprocess.Process"] = {}

# One turn at a time per user (owner, 09.12.2026). A new message - text, voice, photo or file -
# never interrupts the running turn: it waits in line and starts when that turn is done. Only
# /stop interrupts. Before this, text killed the running turn while voice/photo/file ran alongside
# it, and two turns at once on one session fork it - that is how a whole answer was lost that night.
_turn_locks: dict[int, asyncio.Lock] = {}
_stopped_by_owner: set[int] = set()
STOP_NOTE = ("[Note from the bot: the owner pressed /stop and interrupted your previous turn before "
             "it finished. Whatever it was doing is NOT complete - do not resume or redo it unless "
             "this message asks for it.]\n\n")


def _turn_lock(user_id: int) -> asyncio.Lock:
    return _turn_locks.setdefault(user_id, asyncio.Lock())


class _queued:
    """`async with _queued(uid):` - wait for this user's running turn to finish, then hold the line."""

    def __init__(self, user_id: int):
        self.user_id, self.lock = user_id, _turn_lock(user_id)

    async def __aenter__(self):
        if self.lock.locked():
            logger.info(f"uid={self.user_id}: a turn is running, this one waits in line")
        await self.lock.acquire()

    async def __aexit__(self, *exc):
        self.lock.release()


def _with_stop_note(user_id: int, text: str) -> str:
    """The first turn after /stop learns that the previous one was cut off on purpose."""
    if user_id in _stopped_by_owner:
        _stopped_by_owner.discard(user_id)
        return STOP_NOTE + text
    return text


def _kill_turn_tree(pid: int) -> int:
    """SIGKILL a turn's `claude -p` and everything it started (shells, scripts, subagents) - but
    never a durable job: those run in their own krevetka-job-* scope (or carry KREVETKA_JOB_ID) and
    must outlive the turn by design. Returns the number of processes killed."""
    def is_job(p: int) -> bool:
        try:
            if "krevetka-job-" in Path(f"/proc/{p}/cgroup").read_text():
                return True
            return b"KREVETKA_JOB_ID=" in Path(f"/proc/{p}/environ").read_bytes()
        except OSError:
            return False

    def children(p: int) -> list[int]:
        out: list[int] = []
        try:
            for t in os.listdir(f"/proc/{p}/task"):
                out += [int(x) for x in Path(f"/proc/{p}/task/{t}/children").read_text().split()]
        except (OSError, ValueError):
            pass
        return out

    tree, stack = [], [pid]
    while stack:
        p = stack.pop()
        if p != pid and is_job(p):
            continue
        tree.append(p)
        stack.extend(children(p))
    killed = 0
    for p in tree:
        try:
            os.kill(p, 9)
            killed += 1
        except OSError:
            pass
    return killed


async def _flush_buffer(user_id: int, bot: Bot):
    """Called after DEBOUNCE_DELAY — merges buffered parts and processes."""
    await asyncio.sleep(DEBOUNCE_DELAY)

    buf = _msg_buffer.pop(user_id, None)
    if not buf:
        return

    full_text = "\n".join(buf["parts"])
    reply_msg: Message = buf["reply_msg"]

    logger.info(f"MSG uid={user_id} (merged {len(buf['parts'])} parts): {full_text[:120]!r}")
    await _run_turn(user_id, full_text, reply_msg, bot, preempt=True)


async def _run_turn(user_id: int, full_text: str, reply_msg: Message, bot: Bot,
                    preempt: bool = True) -> None:
    """One turn in the user's REAL session: run the model, persist the session, post the result.

    Split out of _flush_buffer so a turn can also be raised by something other than an incoming
    Telegram message — see _followup_turn(). Either way it waits in line behind a running turn
    (nothing interrupts a turn except /stop). `preempt=False` marks a synthetic follow-up: it waits
    at most FOLLOWUP_WAIT_SEC and is then dropped — a stale «перепроверь» landing an hour later is
    worse than none. (The name is historical: until 09.12.2026 a real message killed the old turn.)
    """
    lock = _turn_lock(user_id)
    if preempt:
        async with _queued(user_id):
            await _run_turn_locked(user_id, full_text, reply_msg, bot)
        return
    try:
        await asyncio.wait_for(lock.acquire(), FOLLOWUP_WAIT_SEC)
    except asyncio.TimeoutError:
        logger.warning(f"followup for uid={user_id} dropped — chat busy {FOLLOWUP_WAIT_SEC}s")
        return
    try:
        await _run_turn_locked(user_id, full_text, reply_msg, bot)
    finally:
        lock.release()


async def _run_turn_locked(user_id: int, full_text: str, reply_msg: Message, bot: Bot) -> None:
    provider = get_active_provider(user_id)
    session_id = get_session_id(user_id, provider)
    lang = detect_language(full_text)
    logger.info(f"Detected language: {lang}, provider={provider}")

    response, new_session_id, streamed_files = await run_provider_streaming(
        provider, _with_stop_note(user_id, full_text), session_id, reply_msg, bot, lang=lang,
        user_id=user_id,
    )

    update_session_id(user_id, provider, new_session_id, session_id)

    # Extract file and voice blocks (if any) before sending text
    response_no_files, file_paths = extract_file_blocks(response)
    cleaned_response, voice_blocks = extract_voice_blocks(response_no_files)

    if cleaned_response:
        logger.info(f"Sending final: {len(cleaned_response)} chars")
        await send_answer(reply_msg, cleaned_response)

    # Send voice messages with record_voice animation
    for vb_lang, vb_text, vb_speed in voice_blocks:
        await send_voice_with_indicator(reply_msg, bot, vb_text, vb_lang, user_id, speed=vb_speed)

    # Send files — markers from the final answer AND from streamed text
    await send_files(reply_msg, streamed_files + file_paths)


# ── Session storage ───────────────────────────────────────────────────────────

def _load_json_map(path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            raw = fh.read()
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:
        logger.exception(f"Failed to read JSON map: {path}")
        return {}
    try:
        data = json.loads(raw or "{}")
    except Exception:
        logger.exception(f"Failed to parse JSON map: {path}")
        return {}
    return data if isinstance(data, dict) else {}


def _save_json_map(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        fh.seek(0)
        fh.truncate()
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _default_runtime_state() -> dict:
    now = time.time()
    return {
        "pid": os.getpid(),
        "started_at": now,
        "heartbeat_at": now,
        # Seeded so the run.sh deadlock check (guarded by `if loop_at`) is armed from birth — a loop
        # that wedges before its first tick still ages this out past LOOP_STALE_SECONDS.
        "loop_at": now,
        "phase": "starting",
        "last_error_at": None,
        "last_error": None,
        "validate_startup": False,
    }


def write_runtime_state(state: dict) -> None:
    tmp_path = STATE_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(STATE_FILE)


def update_runtime_state(state: dict, **changes) -> None:
    now = time.time()
    state.update(changes)
    state["heartbeat_at"] = now
    if changes.get("last_error"):
        state["last_error_at"] = now
    write_runtime_state(state)


def _write_heartbeat_file() -> None:
    """Atomically stamp HEARTBEAT_FILE with the current time (tmp + replace = no torn reads)."""
    try:
        tmp = HEARTBEAT_FILE.with_suffix(".tmp")
        tmp.write_text(str(time.time()))
        tmp.replace(HEARTBEAT_FILE)
    except Exception:
        pass


def _heartbeat_thread_loop(stop_event: threading.Event) -> None:
    """PRIMARY 'process alive' signal, run in a dedicated OS thread so it keeps ticking even when the
    asyncio event loop is starved by heavy CPU/IO. The kernel schedules the thread independently and
    the GIL is released across the sleep + tiny file write, so a busy loop can't false-trip it — the
    root fix for watchdog restarts during long turns. run.sh reads HEARTBEAT_FILE for liveness."""
    while not stop_event.wait(5):
        _write_heartbeat_file()


def load_provider_map() -> dict:
    return _load_json_map(PROVIDER_FILE)


def save_provider_map(providers: dict):
    _save_json_map(PROVIDER_FILE, providers)


def get_active_provider(user_id: int) -> str:
    providers = load_provider_map()
    provider = providers.get(str(user_id), PROVIDER_CLAUDE)
    if provider not in SUPPORTED_PROVIDERS:
        return PROVIDER_CLAUDE
    return provider


def set_active_provider(user_id: int, provider: str):
    providers = load_provider_map()
    providers[str(user_id)] = provider
    save_provider_map(providers)


def _session_file_for(provider: str) -> Path:
    return CODEX_SESSION_FILE if provider == PROVIDER_CODEX else SESSION_FILE


def load_sessions(provider: str) -> dict:
    return _load_json_map(_session_file_for(provider))


def save_sessions(provider: str, sessions: dict):
    _save_json_map(_session_file_for(provider), sessions)


def get_session_id(user_id: int, provider: str) -> str | None:
    return load_sessions(provider).get(str(user_id))


def update_session_id(user_id: int, provider: str, new_session_id: str | None, prev_session_id: str | None):
    sessions = load_sessions(provider)
    if new_session_id:
        sessions[str(user_id)] = new_session_id
        save_sessions(provider, sessions)
        logger.info(f"Session saved: provider={provider}, uid={user_id}, sid={new_session_id}")
    elif prev_session_id and not new_session_id:
        sessions.pop(str(user_id), None)
        save_sessions(provider, sessions)
        logger.warning(f"Cleared stale session: provider={provider}, uid={user_id}")


# ── Telegram HTML renderer (mistune 2.x) ─────────────────────────────────────

class TelegramRenderer(mistune.HTMLRenderer):
    def heading(self, text, level, **attrs):
        return f"<b>{text}</b>\n\n"

    def paragraph(self, text):
        return f"{text}\n\n"

    def list(self, text, ordered, level, start=None):
        return text + "\n"

    def list_item(self, text, level):
        return f"• {text}\n"

    def block_code(self, code, info=None, **attrs):
        # `<pre><code class="language-X">`, NOT a bare `<pre>`. The nested tag with a language class
        # is what makes Telegram render the block with a native COPY BUTTON — and on the MOBILE
        # clients it is the only thing that does. A bare `<pre>` looks identical on desktop (which
        # is why this went unnoticed for months) but on the phone it is dead: tapping it does
        # nothing, and selecting text grabs the whole message instead of the block. Reported by the
        # owner 08.09.2026, when he could not copy an admin command out of his own phone.
        # The whole point of the copy-block convention — one intercept, one message, one tap — was
        # therefore only ever working on half his devices.
        # Default `plaintext`, NOT `text`. Measured on the owner's Android client 09.09.2026:
        # `text` renders the header and NO copy button — the one dead word among the candidates.
        # `plaintext`, `txt`, `bash`, `ini`, `yaml` all showed COPY CODE. Of those, `bash` tints
        # numbers, which mangles exactly what matters in an intercept block (time, frequency, grid
        # coordinates); the rest render clean. So: `plaintext` — button, no highlighting, readable
        # header. Never fall back to `text` again.
        lang = re.sub(r"[^a-zA-Z0-9+#._-]", "",
                      str(info or "").split()[0] if info else "") or "plaintext"
        return f'<pre><code class="language-{lang}">{html.escape(code.strip())}</code></pre>\n\n'

    def codespan(self, text):
        return f"<code>{html.escape(text)}</code>"

    def emphasis(self, text):
        return f"<i>{text}</i>"

    def strong(self, text):
        return f"<b>{text}</b>"

    def strikethrough(self, text):
        return f"<s>{text}</s>"

    def link(self, link, text=None, title=None):
        display = text or link
        return f'<a href="{html.escape(link)}">{display}</a>'

    def image(self, src, alt='', title=None):
        return f"[Image: {alt}]"

    # Raw HTML in the model's text passes through (escape=False), and Telegram rejects the WHOLE
    # message on any tag it does not know — a placeholder like «<id>» in prose did exactly that
    # three times on 09.12.2026, and the plain retry showed raw <b> tags. Keep the tags Telegram
    # supports, show everything else literally.
    _TG_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre",
                "blockquote", "tg-spoiler", "span", "tg-emoji", "br"}

    def _raw_html(self, raw):
        m = re.match(r"\s*</?\s*([a-zA-Z][a-zA-Z0-9-]*)", raw or "")
        return raw if (m and m.group(1).lower() in self._TG_TAGS) else html.escape(raw or "")

    def inline_html(self, html_text):
        return self._raw_html(html_text)

    def block_html(self, html_text):
        return self._raw_html(html_text)

    def block_quote(self, text):
        return f"<blockquote>{text}</blockquote>\n"

    def thematic_break(self):
        return "\n---\n\n"

    def linebreak(self):
        return "\n"

    def table(self, text):
        return text + "\n"

    def table_head(self, text):
        return text + "—————————————\n"

    def table_body(self, text):
        return text

    def table_row(self, text):
        return text.strip(" |") + "\n"

    def table_cell(self, text, align=None, is_head=False):
        if is_head:
            return f"<b>{text}</b> | "
        return f"{text} | "


md = mistune.create_markdown(
    renderer=TelegramRenderer(escape=False),
    plugins=["strikethrough", "table", "url"],
)


def markdown_to_telegram_html(text: str) -> str:
    try:
        result = md(text)
        return result.strip() if result else ""
    except Exception:
        logger.exception("Markdown conversion failed")
        return html.escape(text)


def split_message(text: str, limit: int = TG_MSG_LIMIT) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts = []
    while text:
        if len(text) <= limit:
            parts.append(text)
            break
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 4:
            cut = limit
        chunk = text[:cut]
        # Code blocks are now `<pre><code class="language-X">…</code></pre>` (the nested tag is what
        # gives Telegram its copy button). A split inside one must therefore close BOTH tags and
        # reopen BOTH, and the reopened half has to carry the same language — closing only `</pre>`
        # left an orphan `<code>` and Telegram rejects the whole message as bad HTML.
        open_pre = chunk.count("<pre>") - chunk.count("</pre>")
        if open_pre > 0:
            opens = re.findall(r'<pre><code class="language-([^"]*)">', chunk)
            lang = opens[-1] if opens else "text"
            nested = chunk.count("<code") - chunk.count("</code>") > 0
            chunk += ("</code></pre>" if nested else "</pre>")
            head = f'<pre><code class="language-{lang}">' if nested else "<pre>"
            text = head + text[cut:].lstrip("\n")
        else:
            text = text[cut:].lstrip("\n")
        parts.append(chunk)
    return parts


# ── Telegram delivery: flood control must never abort a turn ──────────────────
# Telegram rate-limits a chat that receives many messages in a row and answers
# 429 "retry after N". The old fallback re-sent immediately, hit the same wall,
# and THAT second exception escaped the streaming loop — killing the whole turn,
# losing the answer and dropping the session (incident 2026-08-30 04:11). So:
# sit out retry_after for what matters, silently drop what doesn't.
# Note the explicit parse_mode=None for the plain retry: the Bot's default is
# HTML, so a bare answer() was never actually plain and re-failed on bad markup.

FLOOD_MAX_WAIT = 30.0   # longest single pause we're willing to sit out
FLOOD_ATTEMPTS = 3


async def _deliver(message: Message, text: str, *, html: bool, attempts: int,
                   silent: bool = False) -> str:
    """Send ONE Telegram message. Never raises.

    `silent` maps to Telegram's `disable_notification` (Bot API: "Sends the message silently.
    Users will receive a notification with no sound"). It exists so the owner can UNMUTE the bot:
    a turn is mostly progress lines, and with every one of them chiming he had to silence the chat
    outright — which also silenced the answer. Progress now arrives mute, the answer rings. The
    badge and the banner still appear for both; only sound and vibration are dropped.
    Note this is weaker than a client-side mute: if the chat is muted in Telegram, nothing sounds
    regardless of this flag.

    Returns "sent"; "rejected" (Telegram refused the CONTENT, e.g. broken HTML — the caller may
    retry it as plain text); "network" (the transport broke — see below); or "flooded" (rate-limited
    longer than we're willing to wait).

    **"network" is NOT "rejected", and the difference is the whole point of this function.** A
    transport failure means the send may have SUCCEEDED ANYWAY — the message left, the connection
    died before the confirmation came back. Retrying it in another format therefore duplicates it,
    and the duplicate is the ugly one, because the fallback strips the markup.

    That is not hypothetical. 09.09.2026, 15:25: the watchdog restarted the bot mid-send, the
    connection dropped (`TelegramNetworkError: ServerDisconnectedError`), the old bare `except`
    called it "rejected", and the caller re-sent the whole answer as plain text. The owner received
    it twice — once rendered correctly, once as a wall of raw `<b>` and `&quot;`. The first copy had
    arrived perfectly.
    """
    parse_mode = "HTML" if html else None
    for attempt in range(1, attempts + 1):
        try:
            await message.answer(text, parse_mode=parse_mode,
                                 disable_notification=silent or None)
            return "sent"
        except TelegramRetryAfter as e:
            if attempt == attempts:
                break
            wait = min(float(e.retry_after or 5) + 0.5, FLOOD_MAX_WAIT)
            logger.warning(
                f"Flood control (attempt {attempt}/{attempts}): sleeping {wait:.1f}s"
            )
            await asyncio.sleep(wait)
        except TelegramNetworkError as e:
            # Transport, not content. Retry the SAME format under the remaining budget; never hand
            # this back as "rejected", or the caller will reformat and duplicate it.
            if attempt == attempts:
                logger.warning(f"Network error, giving up after {attempts}: {type(e).__name__}: {e}")
                return "network"
            logger.warning(
                f"Network error (attempt {attempt}/{attempts}), retrying same format: "
                f"{type(e).__name__}: {e}"
            )
            await asyncio.sleep(min(2.0 * attempt, FLOOD_MAX_WAIT))
        except Exception as e:
            logger.warning(
                f"Telegram rejected a {parse_mode or 'plain'} message: {type(e).__name__}: {e}"
            )
            return "rejected"
    logger.warning(f"Flood control: dropped a {len(text)}-char message after {attempts} attempt(s)")
    return "flooded"


async def send_notification(message: Message, text: str) -> bool:
    """A cosmetic message (tool notification / progress line). Dropped rather than
    waited out — losing one '🔧 ...' line costs nothing, and not queueing on a
    throttled chat is what leaves room for the answer itself.

    SILENT by definition: this function IS the progress channel, so the sound belongs to the
    answer (`send_long_message`) and never here. The split already existed — the two functions
    were written apart for delivery stubbornness — which is why the notification dial needed no
    buffering and no guessing which block is the last one."""
    status = await _deliver(message, text, html=True, attempts=1, silent=True)
    if status == "rejected":
        status = await _deliver(message, text, html=False, attempts=1, silent=True)
    return status == "sent"


async def send_long_message(message: Message, text: str):
    """The actual answer — delivered stubbornly, and never allowed to raise."""
    for part in split_message(text):
        if not part.strip():
            continue
        status = await _deliver(message, part, html=True, attempts=FLOOD_ATTEMPTS)
        # ONLY on "rejected". A "network" result may mean the part already arrived, so reformatting
        # and re-sending it produces a raw-HTML duplicate of a message the owner already has.
        # Losing a part is the lesser harm, and the log line below says which one.
        if status == "rejected":
            logger.warning("Failed to send with HTML, retrying plain")
            status = await _deliver(message, part, html=False, attempts=FLOOD_ATTEMPTS)
        if status != "sent":
            logger.error(f"Dropped a {len(part)}-char part of the answer ({status})")


# ── Rich messages (Bot API 10.1+, owner 09.12.2026) ──────────────────────────
# The answer goes to Telegram as RAW Markdown through sendRichMessage, and Telegram renders it
# itself: real headings, `---` dividers, real tables (scroll sideways on a phone), <details>
# collapsible blocks, quotes, ==marks==, task lists, 32768 chars per message. Our own
# mistune → HTML converter stays only as the fallback, because it is what broke here: no tables,
# no dividers, and a stray «<word>» in the text made Telegram reject the whole HTML message, so the
# plain retry showed raw <b> tags (09.12.2026, three answers in one night).
# Off switch, no restart: create bot/rich_messages.off — every answer goes the old way again.
# Progress lines (send_notification) stay on the old path on purpose: short, one-line, proven.
RICH_LIMIT = 30000          # under the 32768 cap, with room for what Telegram counts differently
RICH_OFF_FILE = Path(__file__).resolve().parent / "rich_messages.off"


async def _deliver_rich(message: Message, md_text: str, *, attempts: int,
                        silent: bool = False) -> str:
    """Send ONE rich message from Markdown. Same contract as `_deliver`: never raises, and
    "network" is never "rejected" (a transport failure may have delivered it already)."""
    for attempt in range(1, attempts + 1):
        try:
            await message.bot.send_rich_message(
                chat_id=message.chat.id,
                rich_message=InputRichMessage(markdown=md_text),
                disable_notification=silent or None,
            )
            return "sent"
        except TelegramRetryAfter as e:
            if attempt == attempts:
                break
            wait = min(float(e.retry_after or 5) + 0.5, FLOOD_MAX_WAIT)
            logger.warning(f"Flood control on rich (attempt {attempt}/{attempts}): sleeping {wait:.1f}s")
            await asyncio.sleep(wait)
        except TelegramNetworkError as e:
            if attempt == attempts:
                logger.warning(f"Rich: network error, giving up after {attempts}: {type(e).__name__}: {e}")
                return "network"
            await asyncio.sleep(min(2.0 * attempt, FLOOD_MAX_WAIT))
        except Exception as e:
            logger.warning(f"Telegram rejected a rich message: {type(e).__name__}: {e}")
            return "rejected"
    return "flooded"


_DETAILS_OPEN_RE = re.compile(r"<details>\s*<summary>(.*?)</summary>", re.S)


def _old_path_html(md_text: str) -> str:
    """The fallback converter escapes unknown tags, so a <details> block would show as literal
    «&lt;details&gt;». On that path the block is simply unfolded under a bold title."""
    md_text = _DETAILS_OPEN_RE.sub(lambda m: f"\n**{m.group(1).strip()}:**\n", md_text)
    return markdown_to_telegram_html(md_text.replace("</details>", ""))


async def send_answer(message: Message, md_text: str):
    """The answer, from the model's Markdown. Rich message first; if Telegram REJECTS it (an old
    limit, 500 blocks, a markup it refuses), that part goes the old HTML way. Never raises."""
    if RICH_OFF_FILE.exists():
        await send_long_message(message, _old_path_html(md_text))
        return
    for part in split_message(md_text, RICH_LIMIT):
        if not part.strip():
            continue
        status = await _deliver_rich(message, part, attempts=FLOOD_ATTEMPTS)
        if status == "rejected":
            logger.warning(f"Rich rejected, sending this {len(part)}-char part the old way")
            await send_long_message(message, _old_path_html(part))
        elif status != "sent":
            logger.error(f"Dropped a {len(part)}-char part of the answer ({status})")


# ── Streaming Claude runner ───────────────────────────────────────────────────

async def keep_typing(bot: Bot, chat_id: int, stop_event: asyncio.Event):
    """Send typing action every 4s until stop_event is set."""
    while not stop_event.is_set():
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            break


def format_tool_notification(tool_name: str, tool_input: dict) -> str | None:
    """Return a short human-readable line for significant tool calls only.

    Read / Glob / Grep are micro-steps — not shown to user.
    Bash / Write / Edit / WebFetch / WebSearch are major actions — shown.
    """
    try:
        if tool_name == "Bash":
            desc = tool_input.get("description", "")
            if desc:
                desc = str(desc).strip()
                if desc and not _looks_like_final_answer(desc):
                    return f"🔧 {html.escape(desc[:120])}"
            cmd = tool_input.get("command", "")
            return format_codex_command_notification(cmd)
        if tool_name == "WebFetch":
            url = tool_input.get("url", "")[:100]
            return f"🌐 {html.escape(url)}"
        if tool_name == "WebSearch":
            q = tool_input.get("query", "")[:100]
            return f"🔍 {html.escape(q)}"
        if tool_name == "Write":
            path = str(tool_input.get("file_path", ""))
            name = path.rsplit("/", 1)[-1] if "/" in path else path
            return f"📝 Создаю: {html.escape(name)}"
        if tool_name == "Edit":
            path = str(tool_input.get("file_path", ""))
            name = path.rsplit("/", 1)[-1] if "/" in path else path
            return f"✏️ Редактирую: {html.escape(name)}"
        # Read, Glob, Grep — micro-steps, skip
    except Exception:
        pass
    return None


def _looks_like_final_answer(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in (
        "вот результат",
        "вот результаты",
        "ось результат",
        "ось результати",
        "результат исследования",
        "результати дослідження",
        "итог",
        "подсумок",
        "коротко по результату",
        "что в итоге",
        "что получилось",
    ))


def _compose_results(results: list[str]) -> str:
    """One answer from every `result` of a turn (several when background agents/tasks woke the
    model again). Since 25.11.2026 all of them are kept - the real answer was sometimes the FIRST
    and only «see above» came last. But glued in a row they read as a wall: «part A done … waiting
    for the reviewer … the report» (owner, 10.12.2026: 8 results stitched at 05:10). Now the
    LONGEST result is the answer, shown open; the last one too when it is substantial; the rest are
    working notes, folded into a collapsible «Ход работы» block in their original order."""
    if len(results) <= 1:
        return results[0] if results else ""
    main = {max(range(len(results)), key=lambda i: len(results[i]))}
    if len(results[-1].strip()) >= 500:
        main.add(len(results) - 1)
    shown = "\n\n".join(results[i] for i in sorted(main))
    notes = [results[i].strip() for i in range(len(results)) if i not in main]
    if not notes:
        return shown
    return (f"{shown}\n\n<details><summary>Ход работы ({len(notes)})</summary>\n\n"
            + "\n\n".join(notes) + "\n\n</details>")


def format_claude_tool_prelude(text: str) -> str:
    """CODEX: keep only short action-oriented Claude pre-tool notes.

    This prevents the bot from leaking the opening words of a long final answer
    as a fake progress message.
    """
    text = (text or "").strip()
    if not text:
        return ""

    first_line = text.splitlines()[0].strip()
    if len(text) > 160 or len(first_line) > 120:
        return ""

    lowered = first_line.lower()
    if _looks_like_final_answer(first_line):
        return ""

    if any(token in lowered for token in (
        "перезапуск",
        "перезапускаю",
        "проверяю",
        "проверю",
        "редактирую",
        "правлю",
        "обновляю",
        "применяю",
        "запускаю",
        "ищу",
        "смотрю",
        "чиним",
        "чиню",
        "working on",
        "checking",
        "editing",
        "restarting",
    )):
        if "перезапуск" in lowered or "restarting" in lowered:
            return "Перезапускаю бота"
        if "редакт" in lowered or "правлю" in lowered or "editing" in lowered:
            target = _extract_progress_target(first_line)
            return f"Правлю {target}" if target else "Правлю код"
        if "проверя" in lowered or "checking" in lowered or "ищу" in lowered or "смотрю" in lowered:
            target = _extract_progress_target(first_line)
            if "код" in lowered or "code" in lowered:
                return "Проверяю код"
            return f"Проверяю {target}" if target else "Проверяю логику"
        return first_line.rstrip()

    return ""


def format_codex_item_notification(item: dict) -> str | None:
    """CODEX: return Claude-like micro-progress lines for Codex events."""
    try:
        item_type = item.get("type", "")

        if item_type == "command_execution":
            command = str(item.get("command", "")).strip()
            if not command:
                return "🔧 Виконую команду"
            return format_codex_command_notification(command)

        if item_type == "mcp_tool_call":
            server = str(item.get("server", "")).strip()
            tool = str(item.get("tool", "")).strip()
            return format_codex_mcp_notification(server, tool, item.get("arguments"))
    except Exception:
        pass
    return None


def _strip_shell_wrapper(command: str) -> str:
    """CODEX: unwrap common `bash -lc ...` shells to inspect the real command."""
    command = (command or "").strip()
    if not command:
        return ""

    try:
        parts = shlex.split(command)
    except Exception:
        return command

    if len(parts) >= 3 and parts[0] in {"bash", "/bin/bash", "sh", "/bin/sh"} and parts[1] in {"-lc", "-c"}:
        return parts[2].strip()
    return command


def _extract_path_from_command(command: str) -> str | None:
    """CODEX: best-effort filename extraction for short progress messages."""
    try:
        parts = shlex.split(command)
    except Exception:
        parts = command.split()

    for part in reversed(parts):
        clean = part.strip("\"'(),")
        if "/" in clean or "." in clean:
            name = clean.rsplit("/", 1)[-1]
            if name and not name.startswith("-") and len(name) <= 120:
                return name
    return None


def _friendly_progress_target(target: str | None) -> str | None:
    """CODEX: shorten file paths and URLs into human-friendly progress targets."""
    target = (target or "").strip().strip("\"'(),")
    if not target:
        return None

    if target.startswith("http://") or target.startswith("https://"):
        try:
            parsed = urlparse(target)
            path = parsed.path.strip("/")
        except Exception:
            path = ""
        if not path:
            return parsed.netloc if "parsed" in locals() else target
        parts = [part for part in path.split("/") if part]
        if parts and parts[-1] == "index.html":
            parts = parts[:-1]
        if parts:
            return parts[-1]
        return parsed.netloc if "parsed" in locals() else target

    if "/" in target:
        path = Path(target)
        if path.name == "index.html" and path.parent.name:
            return path.parent.name
        if path.suffix in {".html", ".md", ".py", ".js", ".jsx", ".ts", ".tsx"}:
            return path.name
        if path.name:
            return path.name

    return target if len(target) <= 80 else target[:77].rstrip() + "..."


def _extract_pytest_target(command: str) -> str | None:
    try:
        parts = shlex.split(command)
    except Exception:
        parts = command.split()

    if "pytest" not in parts:
        return None

    pytest_idx = parts.index("pytest")
    candidates = [p for p in parts[pytest_idx + 1:] if p and not p.startswith("-")]
    if not candidates:
        return None

    target = candidates[0].strip()
    if "::" in target:
        tail = target.split("::")[-1].strip()
        if tail:
            return tail
    if "/" in target:
        target = target.rsplit("/", 1)[-1]
    if target.endswith(".py"):
        target = target[:-3]
    return target or None


def _extract_sqlite_target(command: str) -> str | None:
    lowered = command.lower()
    if "bridge_runs" in lowered:
        return "bridge_runs"
    if "filtered_messages" in lowered:
        return "filtered_messages"
    if "sessions" in lowered:
        return "sessions"
    if ".db" in lowered:
        return "базу"
    return None


def _has_shell_prefix_assignment(command: str) -> bool:
    """CODEX: detect `FOO=bar cmd ...` prefixes that should not leak to chat."""
    try:
        parts = shlex.split(command)
    except Exception:
        parts = command.split()

    if not parts:
        return False

    first = parts[0].strip()
    if "=" not in first:
        return False
    key, _, _value = first.partition("=")
    return bool(key) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) is not None


def format_codex_command_notification(command: str) -> str | None:
    """CODEX: map raw command execution to short Telegram progress lines."""
    command = _strip_shell_wrapper(command)
    if not command:
        return None

    lower = command.lower()

    if "\n" in command or "<<" in command:
        if "docker exec" in lower:
            return "🔧 Проверяю данные в контейнере"
        if "python -" in lower or "python3 -" in lower:
            return "🔧 Запускаю локальную проверку"
        return None

    if _has_shell_prefix_assignment(command):
        if "docker exec" in lower:
            return "🔧 Проверяю данные в контейнере"
        return None

    # Skip noisy read-only micro-steps.
    noisy_reads = (
        "cat ",
        "sed -n",
        "head ",
        "tail ",
        "rg ",
        "find ",
        "ls ",
        "pwd",
        "wc ",
        "stat ",
        "git status",
        "git diff",
        "git show",
        "python -c",
    )
    if any(token in lower for token in noisy_reads):
        return None

    if "docker exec" in lower:
        if "psql " in lower:
            return "🔧 Проверяю базу в контейнере"
        if "python " in lower:
            return "🔧 Проверяю данные в контейнере"
        return "🔧 Работаю в контейнере"

    if lower.startswith("sqlite3 "):
        target = _extract_sqlite_target(command)
        if any(token in lower for token in ("select ", ".schema", "pragma ", "order by", "limit ")):
            if target == "базу":
                return "🔧 Проверяю локальную базу"
            return f"🔧 Проверяю {html.escape(target)}" if target else "🔧 Проверяю локальную базу"
        if any(token in lower for token in ("update ", "insert ", "delete ", "alter table", "create table", "drop table")):
            if target == "базу":
                return "🔧 Обновляю локальную базу"
            return f"🔧 Обновляю {html.escape(target)}" if target else "🔧 Обновляю локальную базу"
        return "🔧 Работаю с локальной базой"

    if "run.sh restart" in lower or "systemctl restart" in lower:
        return "🔧 Перезапуск бота"
    if "pytest" in lower:
        target = _extract_pytest_target(command)
        return f"🔧 Тест {html.escape(target)}" if target else "🔧 Тесты"
    if "validate.sh" in lower or "py_compile" in lower or "compileall" in lower:
        target = _extract_path_from_command(command)
        if target and target.endswith(".py"):
            return f"🔧 Проверка синтаксиса {html.escape(target)}"
        return "🔧 Проверка кода"
    if "browser.sh navigate" in lower or "http://" in lower or "https://" in lower or "curl " in lower:
        url_match = re.search(r"https?://\\S+", command)
        if url_match:
            return f"🌐 {html.escape(url_match.group(0)[:120])}"
        return "🌐 Открываю страницу"
    if "apply_patch" in lower or "sed -i" in lower or "perl -0pi" in lower:
        target = _extract_path_from_command(command)
        return f"✏️ Редактирую: {html.escape(target)}" if target else "✏️ Редактирую код"
    if "mkdir " in lower or "touch " in lower or "cat >" in lower or "tee " in lower:
        target = _extract_path_from_command(command)
        return f"📝 Создаю: {html.escape(target)}" if target else "📝 Создаю файлы"

    return None


def format_codex_mcp_notification(server: str, tool: str, arguments: dict | None) -> str | None:
    """CODEX: map MCP calls to short Telegram progress lines."""
    server = (server or "").strip()
    tool = (tool or "").strip()
    arguments = arguments if isinstance(arguments, dict) else {}
    lower_tool = tool.lower()

    if "search" in lower_tool:
        query = str(arguments.get("q") or arguments.get("query") or "").strip()
        return f"🔍 {html.escape(query[:120])}" if query else "🔍 Ищу информацию"
    if "fetch" in lower_tool or "open" in lower_tool:
        url = str(arguments.get("url") or arguments.get("ref_id") or "").strip()
        return f"🌐 {html.escape(url[:120])}" if url else "🌐 Открываю источник"
    if server and tool:
        return f"🔧 {html.escape(server)}: <code>{html.escape(tool)}</code>"
    if tool:
        return f"🔧 <code>{html.escape(tool)}</code>"
    return None


def _cleanup_codex_progress_text(text: str) -> str:
    """CODEX: normalize free-form agent notes before turning them into short progress lines."""
    text = (text or "").strip()
    if not text:
        return ""

    text = text.splitlines()[0].strip()
    text = re.sub(r"^[\-\*\u2022\.\s]+", "", text)
    text = re.sub(
        r"^(сейчас|дальше|далее|ok|okay|ладно|хорошо|ну|итак)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"^(i('| a)?m|i am|я)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(я\s+)?(зроблю|сделаю|буду|сейчас\s+сделаю|i('| wi)?ll|i will)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(
        r"^(коротко|короче|в общем|по сути|на этом этапе|по итогу|резюмирую)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+", " ", text).strip(" .,:;!-")
    return text


def _first_meaningful_clause(text: str) -> str:
    """CODEX: keep the first sentence/clause without cutting words in the middle."""
    if not text:
        return ""

    sentence = re.split(r"(?<=[\.\!\?])\s+", text, maxsplit=1)[0].strip()
    if sentence:
        text = sentence

    clause = re.split(r"\s+(?:но|а|и|чтобы|потому что|so|but|and)\s+", text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return clause or text


def _clip_progress_words(text: str, max_words: int = 10) -> str:
    """CODEX: fallback shortening by whole words instead of raw character slicing."""
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]).rstrip(" ,:;.")


def _trim_dangling_progress_phrase(text: str) -> str:
    """CODEX: strip endings that make the progress line feel cut off."""
    text = (text or "").strip()
    bad_endings = (" и", " but", " and", " without", " без", " чтобы", " for", " with", " to")
    while True:
        trimmed = text.rstrip(" ,:;.-")
        if trimmed == text:
            break
        text = trimmed
    lowered = text.lower()
    for ending in bad_endings:
        if lowered.endswith(ending):
            text = text[: -len(ending)].rstrip(" ,:;.-")
            lowered = text.lower()
    return text


def _looks_generic_progress_line(text: str) -> bool:
    """CODEX: suppress agent notes that are too vague to be useful on their own."""
    lowered = (text or "").strip().lower()
    generic = {
        "готовлю правку",
        "делаю правку",
        "сделаю правку",
        "правлю текущую часть",
        "проверяю текущую логику",
        "смотрю",
        "проверяю",
        "думаю",
        "разбираюсь",
        "работаю",
        "продолжаю",
        "перезапускаю бота",
        "финализирую это",
        "дожимаю это",
        "делаю это",
        "добиваю это",
    }
    return lowered in generic


def _has_vague_progress_target(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False

    vague_targets = (
        " это",
        " эту",
        " этот",
        "того",
        "ту штуку",
        "эту штуку",
        "текущую часть",
        "эту часть",
        "всё это",
        "это место",
    )
    if any(token in lowered for token in vague_targets):
        concrete_markers = (".py", ".md", ".json", "бот", "runtime", "лог", "база", "сервис", "страниц", "page", "bridge")
        if not any(marker in lowered for marker in concrete_markers):
            return True
    return False


def _is_high_value_agent_progress(text: str) -> bool:
    lowered = (text or "").strip().lower()
    if not lowered:
        return False
    markers = (
        "не подош",
        "не сработ",
        "не получилось",
        "жду ",
        "готово",
        "готова",
        "готов",
        "применил",
        "применяю",
        "откат",
        "поднял",
        "поднялся",
        "упал",
        "ошибк",
        "ответ сервиса",
    )
    return any(marker in lowered for marker in markers)


def _extract_progress_target(text: str) -> str | None:
    """CODEX: try to recover a useful file/page target from free-form agent text."""
    lowered = text.lower()
    if "bridge_runs" in lowered:
        return "bridge_runs"
    if "filtered_messages" in lowered:
        return "filtered_messages"
    if "runtime" in lowered or "runtime_daemon" in lowered:
        return "runtime"
    if "restart_reason" in lowered:
        return "restart_reason.txt"
    if "validate.sh" in lowered:
        return "validate.sh"

    matches = re.findall(r"([A-Za-z0-9_./-]+\.[A-Za-z0-9_]+)", text)
    if matches:
        target = matches[-1].rsplit("/", 1)[-1]
        if len(target) <= 80:
            return _friendly_progress_target(target)

    token_match = re.search(r"\b([A-Z][A-Za-z0-9_]*(?:Page|View|Screen|Panel|Component|Handler|Service|Manager|Widget))\b", text)
    if token_match:
        return token_match.group(1)
    return None


def _summarize_codex_agent_progress(text: str) -> str:
    """CODEX: convert verbose agent notes into short, readable progress messages."""
    cleaned = _cleanup_codex_progress_text(text)
    if not cleaned:
        return ""

    lowered = cleaned.lower()
    target = _extract_progress_target(cleaned)

    if len(cleaned) > 110 and not _is_high_value_agent_progress(cleaned):
        return ""
    if _has_vague_progress_target(cleaned) and not _is_high_value_agent_progress(cleaned):
        return ""
    if any(token in lowered for token in ("вторая волна", "вторую волну", "друга хвиля", "second wave")):
        return "Готовлю вторую волну правок"
    if any(token in lowered for token in ("перезапускаю бота", "restart bot", "restart the bot")):
        return "Перезапускаю бота"
    if any(token in lowered for token in ("seo", "стат", "article", "page", "pages", "страниц", "сторін")):
        if any(token in lowered for token in ("двух", "two", "2 ", "пару", "две", "двох")):
            if any(token in lowered for token in ("правк", "измен", "замен", "редакт", "перепиш", "обновл", "patch", "update", "edit", "modify")):
                return "Правлю 2 страницы"
            return "Смотрю 2 страницы"
    if any(token in lowered for token in ("служебный текст", "service text", "autherror")):
        return f"Проверяю {target}" if target else "Убираю служебный текст"
    if any(token in lowered for token in ("старый текст", "old copy", "старый copy", "старий текст")):
        return "Проверяю старый текст"
    if cleaned.lower() in {"готовлю правку", "сделаю правку", "делаю правку"}:
        return ""
    if any(token in lowered for token in ("не подош", "не сработ", "не то", "не получится", "not work", "doesn't work")):
        return "Первый вариант не подошёл"
    if any(token in lowered for token in ("жду", "wait", "waiting")):
        if target == "runtime" or "health" in lowered or "runtime" in lowered:
            return "Жду health-check runtime"
        return f"Жду ответ от {target}" if target else ""
    if any(token in lowered for token in ("ищу", "найду", "найти", "смотрю где", "ищем", "look for", "finding")):
        return f"Ищу нужную точку в {target}" if target else "Ищу нужную точку"
    if any(token in lowered for token in ("проверяю", "смотрю как", "разбираю", "понимаю как", "inspect", "checking", "verify")):
        return f"Проверяю {target}" if target else ""
    if any(token in lowered for token in ("правк", "измен", "замен", "редакт", "перепиш", "обновл", "patch", "update", "edit", "modify")):
        return f"Правлю {target}" if target else "Правлю код"
    if any(token in lowered for token in ("сборк", "build", "билд", "компил")):
        return "Жду сборку"
    if any(token in lowered for token in ("тест", "проверку", "проверить", "validate", "health", "ping")):
        return f"Проверяю {target}" if target else "Проверяю результат"
    if any(token in lowered for token in ("поднял", "поднялся")):
        if target == "runtime" or "health" in lowered or "runtime" in lowered:
            return "Жду health-check runtime"
        return f"Жду ответ от {target}" if target else ""
    if any(token in lowered for token in ("готово", "done", "fixed")):
        return f"Правка готова в {target}" if target else "Правка готова"
    return ""


def format_codex_agent_progress(text: str) -> str:
    """CODEX: keep agent summaries short and meaningful, without mid-word truncation."""
    summarized = _summarize_codex_agent_progress(text)
    if not summarized:
        return ""
    if re.match(r"^[^\w\s]", summarized):
        return summarized
    return f"💭 {summarized}"


def _progress_dedupe_key(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    text = re.sub(r"[^\w\s/-]", "", text)
    return text


def _get_media_type(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
            "gif": "image/gif", "webp": "image/webp"}.get(ext, "image/jpeg")


def _shrink_image_if_needed(path: str) -> str:
    """Return a path safe to send as a base64 image block — the original when it already is.

    A picture sent as an uncompressed FILE is routinely a 6-12 MB camera shot, well over the API's
    5 MB per-image ceiling, and the whole request would fail with nothing to show for the upload.
    Anything wider than ~1568 px is downscaled by the API regardless, so re-encoding here loses no
    detail the model would have seen. The original is left untouched (it may be the .inbox copy the
    user asked us to keep); the shrunk twin is a temp file the caller deletes.
    """
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext == "gif":
        return path                     # re-encoding would flatten an animation; leave it alone
    try:
        size = os.path.getsize(path)
    except OSError:
        return path
    try:
        from PIL import Image
    except ImportError:
        return path                     # no Pillow: let an oversized image fail loudly upstream
    try:
        with Image.open(path) as im:
            if size <= IMAGE_API_MAX_BYTES and max(im.size) <= IMAGE_LONG_EDGE:
                return path
            scale = min(1.0, IMAGE_LONG_EDGE / max(im.size))
            if scale < 1.0:
                im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                               Image.LANCZOS)
            im = im.convert("RGB")
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as out:
                im.save(out.name, "JPEG", quality=88)
                logger.info(f"IMAGE shrunk {path} ({size} B) -> {out.name} "
                            f"({os.path.getsize(out.name)} B)")
                return out.name
    except Exception:
        logger.exception(f"Failed to shrink image {path}")
        return path


def _build_image_stdin(prompt: str, files: list[str]) -> bytes:
    """Build a stream-json stdin message with base64-encoded images + text prompt.

    Format: {"type":"user","message":{"role":"user","content":[image_blocks..., text_block]}}
    This is the native Claude CLI stream-json input format — no --file/file_id needed.
    """
    content = []
    for path in files:
        try:
            with open(path, "rb") as f:
                data = base64.b64encode(f.read()).decode()
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": _get_media_type(path),
                    "data": data,
                },
            })
        except Exception:
            logger.exception(f"Failed to encode image {path}")
    if prompt:
        content.append({"type": "text", "text": prompt})
    msg = {"type": "user", "message": {"role": "user", "content": content}}
    return (json.dumps(msg) + "\n").encode()


async def run_claude_streaming(
    prompt: str,
    session_id: str | None,
    reply_msg: Message,
    bot: Bot,
    files: list[str] | None = None,
    _is_retry: bool = False,
    lang: str = "Russian",
    user_id: int | None = None,
    _force_subscription: bool = False,
) -> tuple[str, str | None, list[str]]:
    """
    Run Claude CLI with --output-format stream-json.

    When files (images) are provided, uses --input-format stream-json to pass
    images as base64 content blocks via stdin — no --file / file_id needed.

    As Claude works, sends tool-call notifications to Telegram (small messages).
    Returns (final_result_text, new_session_id) when done.
    """
    env = os.environ.copy()
    env.pop("CLAUDECODE", None)
    # Both of these are PER-COMMAND markers for tools/hooks/durable_bash.py, and neither may ever be
    # ambient. If one leaks into the bot's own environment every claude -p inherits it, the hook
    # passes through on EVERY command, and the durable-job protection is silently off for the whole
    # life of the process — no error, no log line, nothing to notice.
    #
    # That is not hypothetical: it happened on 09.09.2026. A `bot/run.sh restart` was typed from a
    # shell that had `KREVETKA_INLINE_BASH=1` in front of it (the habit this file already warns
    # about), the bot inherited it, and from then on the daily report ran as an ordinary foreground
    # command instead of a durable job. It was found only because the report went 120 s and the
    # harness backgrounded it — the safety net was gone and nothing said so.
    for _leak in ("KREVETKA_INLINE_BASH", "KREVETKA_JOB_ID"):
        env.pop(_leak, None)

    _auth_mode = apply_auth_env(env, AUTH_SUB if _force_subscription else load_auth_mode())
    _turn_cost = None
    is_error = False

    _current_model = load_claude_model()
    logger.info(f"Model config: {_current_model}, auth={_auth_mode}")

    use_stream_input = bool(files)

    if use_stream_input:
        # Image mode: pass prompt + images via stdin as stream-json content blocks
        cmd = [
            "claude", "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--model", _current_model,
            "--allowedTools", "Read,Write,Edit,Bash,Glob,Grep,WebFetch,WebSearch,Task,Agent,Workflow,Skill",
            "--append-system-prompt", build_provider_system_prompt(lang),
        ]
    else:
        # Text mode: pass prompt as positional argument (existing behaviour)
        cmd = [
            "claude", "-p", prompt,
            "--output-format", "stream-json",
            "--verbose",
            "--model", _current_model,
            "--allowedTools", "Read,Write,Edit,Bash,Glob,Grep,WebFetch,WebSearch,Task,Agent,Workflow,Skill",
            "--append-system-prompt", build_provider_system_prompt(lang),
        ]

    # PreToolUse hooks. Built as ONE list: --settings can only be passed once, so a second
    # cmd.extend would silently replace the first instead of adding to it.
    _pre_tool_use = []
    # Every swarm goes through the durable-job path. An inline Workflow is killed when the turn ends
    # and its finished work is never reported (2026-08-02, Matrix room). The hook converts the call
    # so this cannot be forgotten; it fails open if anything about it breaks.
    # Hooks live in KREVETKA's repo, not in the instance's project dir. This used to be built from
    # BOT_CWD, which for the main instance IS the repo — so it worked there and silently did nothing
    # for every secondary instance (the game instance's cwd is ~/match3, which has no
    # tools/hooks/). That is why the game instance had no durable jobs at all: not a permission
    # problem, the conversion hook was simply never wired for it.
    _hooks_dir = os.path.join(str(CODE_DIR.parent), "tools", "hooks")
    _durable_hook = os.path.join(_hooks_dir, "durable_swarm.py")
    if os.path.exists(_durable_hook):
        _pre_tool_use.append({
            "matcher": "Workflow",
            "hooks": [{"type": "command", "command": f"python3 {_durable_hook}"}],
        })
    # Same conversion for shell commands that must outlive the turn: anything run_in_background, plus
    # the known long runners listed in tools/hooks/durable_commands.json. A background Bash task is
    # killed by teardown exactly like an inline swarm was (2026-08-25: the analytics report run died
    # twice before being hand-wrapped in a systemd scope — a hand-applied rule is not a mechanism).
    _durable_bash = os.path.join(_hooks_dir, "durable_bash.py")
    if os.path.exists(_durable_bash):
        _pre_tool_use.append({
            "matcher": "Bash",
            "hooks": [{"type": "command", "command": f"python3 {_durable_bash}"}],
        })
    if not ALLOW_SELF_MODIFICATION:
        # Secondary instance: block modification of krevetka's own code via a PreToolUse guard.
        # Read is matched too so a cap can additionally hide krevetka's secrets (bot/caps/<n>.json).
        _pre_tool_use.append({
            "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash|Read",
            "hooks": [{"type": "command", "command": f"python3 {SELFMOD_GUARD_PATH}"}],
        })
    if _pre_tool_use:
        cmd.extend(["--settings", json.dumps({"hooks": {"PreToolUse": _pre_tool_use}})])

    for _d in INSTANCE_ADD_DIRS:
        cmd.extend(["--add-dir", _d])

    _effort = load_claude_effort()
    if _effort:
        # Reasoning depth for this turn (overrides the global effortLevel). Read per request from
        # model_config.json, so it switches with the model and without a restart — see
        # load_claude_effort() for why it is not the env var alone.
        cmd.extend(["--effort", _effort])

    if session_id:
        cmd.extend(["--resume", session_id])

    logger.info(
        f"Claude streaming: model={_current_model}, images={len(files) if files else 0}, "
        f"resume={session_id is not None}, retry={_is_retry}"
    )

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(bot, reply_msg.chat.id, stop_typing))

    final_result = ""
    _results: list[str] = []      # every `result` of the turn, in order - see the result branch
    new_session_id = None
    last_notif_t = 0.0
    streamed_files: list[str] = []  # [FILE] markers seen in intermediate text
    # Text written BEFORE a tool call is only ever shown as a short progress line, and
    # format_claude_tool_prelude() drops anything over 160 chars - so a full explanation followed by
    # one more Edit never reached the owner (218 of 4824 turns in two weeks, 9 of them the real
    # answer: >800 chars lost, <400 delivered; 09.12.2026). Such blocks are kept here and put in
    # front of the final answer unless the final answer already contains them.
    _undelivered: list[str] = []
    # Mutable so the inner heartbeat coroutine can read the latest value
    _last_visible_t = [time.monotonic()]

    # Heartbeat: fire every 30s, but only send to user if 2+ min since last visible notification.
    # This catches the case where Claude is busy with silent tools (Read/Grep/Glob)
    # that produce stream output but no user-visible messages.
    _HB_CHECK = 30   # check interval (seconds)
    _HB_NOTIFY = 45  # send message if no visible notif for this many seconds

    async def _heartbeat():
        total_visible_secs = 0
        while True:
            await asyncio.sleep(_HB_CHECK)
            since_visible = time.monotonic() - _last_visible_t[0]
            if since_visible >= _HB_NOTIFY:
                total_visible_secs += int(since_visible)
                mins = total_visible_secs // 60
                _last_visible_t[0] = time.monotonic()
                try:
                    await reply_msg.answer(f"⏳ Ещё работаю... ({mins} мин)")
                except Exception:
                    pass

    heartbeat_task = asyncio.create_task(_heartbeat())

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE if use_stream_input else None,
            env=env,
            cwd=BOT_CWD,  # per-instance working dir — which project's CLAUDE.md is loaded
        )
        if user_id is not None:
            _active_procs[user_id] = proc

        # Write image content to stdin and close it
        if use_stream_input:
            stdin_data = _build_image_stdin(prompt, files)
            logger.info(f"Sending stdin: {len(stdin_data)} bytes ({len(files)} images)")
            proc.stdin.write(stdin_data)
            await proc.stdin.drain()
            proc.stdin.close()

        # Read without buffer-size limits: accumulate chunks, split on \n manually.
        # asyncio.StreamReader.readline() has a 64KB limit — crashes on long JSON lines.
        _buf = b""

        async def _next_line() -> bytes:
            nonlocal _buf
            while b"\n" not in _buf:
                chunk = await proc.stdout.read(65536)
                if not chunk:  # EOF
                    result = _buf
                    _buf = b""
                    return result
                _buf += chunk
            idx = _buf.index(b"\n")
            result = _buf[:idx]
            _buf = _buf[idx + 1:]
            return result

        # Instead of a hard timeout that kills legitimate long requests,
        # poll in 30s intervals checking if the process is still alive.
        # Heartbeat messages keep the user informed.
        # Absolute safety net: 30 min (1800s).
        _stream_start = time.monotonic()
        # The 1800s cap is ONLY ever reached from this silent-poll branch, so it never meant
        # "turns may not exceed 30 min" — it meant "a turn silent at 30s granularity may not be
        # older than 30 min". An inline Workflow swarm is exactly that shape (the main stream goes
        # quiet while subagents work) and used to be killed mid-run (3 incidents). LIVENESS FIX:
        # while a workflow journal (subagents/workflows/<runId>/journal.jsonl — the same file we
        # salvage killed swarms from) keeps advancing, the swarm IS doing work — extend past the
        # silence cap up to a hard ceiling instead of killing. A genuinely wedged process (no
        # journal progress) still dies at the cap. Mechanical: needs zero discipline from the model.
        # Both caps are per-instance (instance.env), because "how long may a turn be" is a property
        # of the JOB, not of the code: the game instance is told to go build and test on its own for
        # hours, and it was being killed at 30 min while genuinely working (a long build/test run
        # produces no stream output at all).
        _SILENCE_CAP = int(os.environ.get("LIL_WORKER_SILENCE_CAP_S", "1800"))
        _WF_LIVENESS_WINDOW = 300  # a workflow journal touched within 5 min = "alive"
        _HARD_CEILING = int(os.environ.get("LIL_WORKER_HARD_CEILING_S", "10800"))
        _POLL_INTERVAL = 30        # check process every 30s
        _hb_last = 0.0
        _cpu_last = None           # (timestamp, cpu ticks) of the previous liveness poll
        _last_line_t = [time.monotonic()]   # last line the CLI printed — set in the read loop
        _LINE_FRESH = 600          # a CLI line within 10 min = alive (subagent waits print nothing)

        def _tree_cpu() -> int:
            """CPU ticks burned by the claude process AND everything it spawned.

            The old liveness test only knew about Workflow journals, so an ordinary long turn —
            `pytest`, a build, a docker pull, anything that runs for half an hour without printing
            to OUR stream — looked exactly like a wedged process and was killed. A process tree
            that is burning CPU is, by definition, not wedged.
            """
            try:
                kids = {}
                for entry in os.listdir("/proc"):
                    if not entry.isdigit():
                        continue
                    try:
                        with open(f"/proc/{entry}/stat") as fh:
                            fields = fh.read().rsplit(") ", 1)[1].split()
                        kids.setdefault(int(fields[1]), []).append(
                            (int(entry), int(fields[11]) + int(fields[12])))
                    except (OSError, IndexError, ValueError):
                        continue
                total, stack = 0, [proc.pid]
                while stack:
                    for pid, ticks in kids.get(stack.pop(), []):
                        total += ticks
                        stack.append(pid)
                try:                                    # the process itself
                    with open(f"/proc/{proc.pid}/stat") as fh:
                        f = fh.read().rsplit(") ", 1)[1].split()
                    total += int(f[11]) + int(f[12])
                except (OSError, IndexError, ValueError):
                    pass
                return total
            except Exception:                           # noqa: BLE001 — liveness must never raise
                return -1

        def _busy() -> bool:
            """Any sign of real work since the last poll: CPU burned, or a fresh session transcript.

            Fails OPEN (returns True) if it cannot tell, so a broken probe can only make a turn last
            longer, never kill a working one.
            """
            nonlocal _cpu_last
            # The CLI printed something recently: alive, whatever the CPU says. On 16.10.2026
            # `game` printed tool notes at 22:17 and was killed at 22:22 as «silent» — it was
            # waiting on a subagent, which burns network time, not CPU.
            if time.monotonic() - _last_line_t[0] < _LINE_FRESH:
                return True
            cpu = _tree_cpu()
            if cpu < 0:
                return True
            grew = _cpu_last is not None and cpu > _cpu_last
            _cpu_last = cpu
            if grew:
                return True
            sid = new_session_id or session_id
            if sid:
                try:
                    base = Path.home() / ".claude" / "projects"
                    # the main transcript AND everything under <sid>/ (subagent transcripts,
                    # workflow journals) — a subagent working is the turn working
                    paths = list(base.glob(f"*/{sid}.jsonl")) + list(base.glob(f"*/{sid}/**/*.jsonl"))
                    now = time.time()
                    for tr in paths:
                        if now - tr.stat().st_mtime < _LINE_FRESH:
                            return True
                except Exception:                       # noqa: BLE001
                    return True
            return False

        def _wf_alive() -> bool:
            """True if a Workflow swarm's journal under the current session advanced recently."""
            sid = new_session_id or session_id
            if not sid:
                return False
            latest = 0.0
            try:
                for jr in (Path.home() / ".claude" / "projects").glob(
                    f"*/{sid}/subagents/workflows/*/journal.jsonl"
                ):
                    try:
                        m = jr.stat().st_mtime
                        if m > latest:
                            latest = m
                    except OSError:
                        pass
            except Exception:
                return False
            return latest > 0 and (time.time() - latest) < _WF_LIVENESS_WINDOW

        while True:
            try:
                line_bytes = await asyncio.wait_for(_next_line(), timeout=_POLL_INTERVAL)
            except asyncio.TimeoutError:
                # No output for 30s — check if Claude process is still alive
                if proc.returncode is not None:
                    logger.error(f"Claude process died (rc={proc.returncode})")
                    final_result = provider_unavailable_message(
                        PROVIDER_CLAUDE, "Claude process unexpectedly stopped."
                    )
                    break
                elapsed = time.monotonic() - _stream_start
                # ONE sample per poll, so the CPU delta is always against 30 s ago. It used to be
                # called twice here — the second call compared CPU against a sample taken a
                # millisecond earlier, so past the cap the CPU signal was always «no growth».
                busy_now = _busy()
                if elapsed > _SILENCE_CAP:
                    alive = _wf_alive() or busy_now
                    if alive and elapsed < _HARD_CEILING:
                        # a swarm, a build, a test run — something is actually working. Extend.
                        if time.monotonic() - _hb_last > 120:
                            _hb_last = time.monotonic()
                            logger.info(f"Claude silent {int(elapsed)}s but the process tree is working — extending (hard cap {_HARD_CEILING}s)")
                        continue
                    reason = (f"⏱ Timeout: ход идёт больше {_SILENCE_CAP // 60} мин, а последние "
                              f"{_LINE_FRESH // 60} мин не было ни строки от Claude, ни нагрузки, "
                              f"ни записи в сессию."
                              if elapsed < _HARD_CEILING
                              else f"⏱ Timeout: жёсткий потолок {_HARD_CEILING // 3600}ч исчерпан.")
                    logger.error(f"Claude killed at {int(elapsed)}s (wf_alive={alive})")
                    proc.kill()
                    await proc.communicate()
                    final_result = provider_unavailable_message(PROVIDER_CLAUDE, reason)
                    break
                # Process alive, under limit — keep waiting
                continue

            if not line_bytes:
                break  # EOF

            line = line_bytes.decode(errors="replace").strip()
            if not line:
                continue

            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                logger.debug(f"Non-JSON line: {line[:80]}")
                continue

            # Liveness + session, taken from EVERY event, not only the final one (16.10.2026).
            # A line from the CLI is proof the turn is alive; and the session id is known from the
            # first `system/init` event. Before this, a fresh session (right after /new) had no id
            # until the `result` event, so the transcript check could never fire AND a turn killed
            # mid-way was never saved — `game` lost an hour of context that way.
            _last_line_t[0] = time.monotonic()
            if not new_session_id and event.get("session_id"):
                new_session_id = event.get("session_id")

            etype = event.get("type")

            if etype == "assistant":
                content = event.get("message", {}).get("content", [])
                has_tool_use = any(b.get("type") == "tool_use" for b in content)
                summary_sent_this_turn = False

                for block in content:
                    btype = block.get("type")

                    if btype == "text":
                        # Always scan for [FILE] markers — even in tool-sharing or
                        # throttled chunks — so they never leak as raw text and the
                        # file still gets sent after the stream ends.
                        cleaned_block, _sf = extract_file_blocks(block.get("text", ""))
                        if _sf:
                            streamed_files.extend(_sf)

                        if has_tool_use and len(cleaned_block.strip()) > 160:
                            _undelivered.append(cleaned_block.strip())
                        if has_tool_use and not summary_sent_this_turn:
                            text_chunk = format_claude_tool_prelude(cleaned_block)
                            if text_chunk:
                                now = time.monotonic()
                                if now - last_notif_t > 0.3:
                                    try:
                                        html_chunk = markdown_to_telegram_html(text_chunk)
                                    except Exception:
                                        html_chunk = text_chunk
                                    await send_notification(reply_msg, html_chunk)
                                    last_notif_t = time.monotonic()
                                    _last_visible_t[0] = last_notif_t
                                    summary_sent_this_turn = True

                    elif btype == "tool_use":
                        notif = format_tool_notification(
                            block.get("name", ""), block.get("input", {})
                        )
                        if notif:
                            now = time.monotonic()
                            if now - last_notif_t > 0.3:
                                await send_notification(reply_msg, notif)
                                last_notif_t = time.monotonic()
                                _last_visible_t[0] = last_notif_t
                                # Re-send typing after notification — Telegram resets it on each message
                                try:
                                    await bot.send_chat_action(reply_msg.chat.id, ChatAction.TYPING)
                                except Exception:
                                    pass

            elif etype == "result":
                # ONE `claude -p` turn can end more than once. When a background task finishes after
                # the model's answer (a Bash the CLI moved to the background at its 120 s limit, a
                # background agent), the CLI wakes the model with a <task-notification> and a SECOND
                # result follows. Keeping only the last one silently dropped the real answer and
                # delivered just the short follow-up («the full answer is above») - 12 times on twin,
                # 83 on game (found 25.11.2026). So every result of the turn is kept, in order.
                _r = event.get("result", "") or ""
                if _r.strip() and (not _results or _results[-1] != _r):
                    _results.append(_r)
                final_result = _compose_results(_results)
                if len(_results) > 1:
                    logger.info(f"Turn produced {len(_results)} results; delivering all of them")
                new_session_id = event.get("session_id")
                is_error = event.get("is_error", False)
                _turn_cost = event.get("total_cost_usd")
                logger.info(
                    f"Stream result: {len(final_result)} chars, "
                    f"session={new_session_id}, error={is_error}, "
                    f"auth={_auth_mode}, cost_usd={_turn_cost}"
                )
                record_turn_cost(_auth_mode, _current_model, _turn_cost, new_session_id)

        await proc.wait()
        stderr_data = await proc.stderr.read()
        if stderr_data.strip():
            logger.warning(f"Claude stderr: {stderr_data.decode(errors='replace')[:500]}")

    except Exception:
        logger.exception("Error in Claude streaming")
        final_result = final_result or provider_unavailable_message(
            PROVIDER_CLAUDE, "Ошибка при запуске Claude."
        )
    finally:
        # Free the slot only if it is still OURS: a turn that started while this one ran has
        # registered its own process there, and popping it blindly let a follow-up skip its wait
        # and run in parallel on the same session (09.12.2026).
        if user_id is not None and _active_procs.get(user_id) is proc:
            _active_procs.pop(user_id, None)
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
        stop_typing.set()
        typing_task.cancel()
        heartbeat_task.cancel()
        try:
            await typing_task
        except asyncio.CancelledError:
            pass
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass

    # The KEY was refused (no credits, revoked, wrong scope): answer this turn on the subscription
    # instead of leaving the owner with an error. Once per turn; the switch itself is not touched —
    # he decides with /auth whether to stay on the key.
    if _auth_mode == AUTH_API and is_error and looks_like_auth_failure(final_result):
        logger.warning(f"API key refused ({final_result[:200]!r}) → retrying on subscription")
        try:
            await reply_msg.answer(
                "⚠️ API-ключ не сработал, отвечаю по подписке. Подробности: /auth"
            )
        except Exception:
            pass
        return await run_claude_streaming(
            prompt, session_id, reply_msg, bot, files,
            _is_retry=_is_retry, lang=lang, user_id=user_id, _force_subscription=True,
        )

    # If we got nothing and had a session — retry fresh (stale session). NOT when the process was
    # killed by a signal (a newer message preempted it, or it was stopped on purpose): that turn was
    # meant to end, and re-running its prompt in a fresh, context-less session only does the work a
    # second time blind - on 09.12.2026 a killed «сделай обе» came back that way as a new session.
    # Only /stop is silent (it already answered «⏹ Остановил»); any other kill - OOM, a crash, a
    # stray `kill` - still tells the owner his message got no answer, instead of saying nothing.
    _killed = proc is not None and (proc.returncode or 0) < 0
    if _killed and not final_result:
        logger.info(f"Turn process killed by signal {-proc.returncode}; no fresh-session retry")
        if user_id is not None and user_id in _stopped_by_owner:
            return "", new_session_id, streamed_files
        return (f"⚠️ Ход оборвался (процесс убит сигналом {-proc.returncode}) - ответа нет. "
                "Повтори сообщение, если оно ещё нужно."), new_session_id, streamed_files
    if not final_result and session_id and not _is_retry:
        logger.warning("Empty result with session → retrying without session")
        return await run_claude_streaming(
            prompt, None, reply_msg, bot, files, _is_retry=True, lang=lang, user_id=user_id,
            _force_subscription=_force_subscription,
        )

    # Only when the delivered answer is SHORT: that is the failure shape (the real answer above, a
    # one-line closing below). A full final answer means the mid-turn texts were working notes, and
    # gluing them on would only make answers longer - the owner's hard rule is length = substance.
    if final_result and _undelivered and not is_error and len(final_result) < 600:
        _missing = [t for t in dict.fromkeys(_undelivered) if t[:120] not in final_result]
        if _missing:
            logger.info(f"Prepending {len(_missing)} undelivered pre-tool text block(s) "
                        f"({sum(map(len, _missing))} chars) to the {len(final_result)}-char answer")
            final_result = "\n\n".join(_missing + [final_result])

    return final_result or "Не получил ответ от модели. Попробуй ещё раз.", new_session_id, streamed_files


async def run_codex_streaming(
    prompt: str,
    session_id: str | None,
    reply_msg: Message,
    bot: Bot,
    files: list[str] | None = None,
    _is_retry: bool = False,
    lang: str = "Russian",
    user_id: int | None = None,
) -> tuple[str, str | None, list[str]]:
    """Run Codex CLI (non-interactive JSON mode) and return (final_result, thread_id, files)."""
    env = os.environ.copy()
    project_root = BOT_CWD
    current_codex_model = load_codex_model()
    # codex v0.118.0 ignores top-level -s for `exec`; pass sandbox on exec subcommand.
    cmd_base = ["codex", "-a", CODEX_APPROVAL_POLICY, "exec", "-s", CODEX_SANDBOX_MODE]

    if session_id:
        cmd = [*cmd_base, "resume", "--json"]
        if current_codex_model:
            cmd.extend(["-m", current_codex_model])
        if files:
            for file_path in files:
                cmd.extend(["-i", file_path])
        cmd.extend([session_id, "-"])
    else:
        cmd = [*cmd_base, "--json"]
        if current_codex_model:
            cmd.extend(["-m", current_codex_model])
        if files:
            for file_path in files:
                cmd.extend(["-i", file_path])
        cmd.append("-")

    logger.info(
        f"Codex streaming: model={current_codex_model or 'default'}, sandbox={CODEX_SANDBOX_MODE}, "
        f"approval={CODEX_APPROVAL_POLICY}, images={len(files) if files else 0}, "
        f"resume={session_id is not None}, retry={_is_retry}"
    )

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(bot, reply_msg.chat.id, stop_typing))

    final_result = ""
    new_session_id = session_id
    event_error: str | None = None
    pending_agent_text: str | None = None
    last_agent_text: str | None = None
    last_notif_t = 0.0
    last_progress_key = ""
    recent_progress_keys: dict[str, float] = {}
    saw_visible_work = False

    _last_visible_t = [time.monotonic()]
    _HB_CHECK = 30
    _HB_NOTIFY = 120

    async def _heartbeat():
        total_visible_secs = 0
        while True:
            await asyncio.sleep(_HB_CHECK)
            since_visible = time.monotonic() - _last_visible_t[0]
            if since_visible >= _HB_NOTIFY:
                total_visible_secs += int(since_visible)
                mins = total_visible_secs // 60
                _last_visible_t[0] = time.monotonic()
                try:
                    await reply_msg.answer(f"⏳ Ещё работаю... ({mins} мин)")
                except Exception:
                    pass

    heartbeat_task = asyncio.create_task(_heartbeat())

    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            env=env,
            cwd=project_root,
        )
        if user_id is not None:
            _active_procs[user_id] = proc

        stdin_payload = f"{build_provider_system_prompt(lang)}\n\n{prompt}".encode()
        proc.stdin.write(stdin_payload)
        await proc.stdin.drain()
        proc.stdin.close()

        _buf = b""

        async def _next_line() -> bytes:
            nonlocal _buf
            while b"\n" not in _buf:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    result = _buf
                    _buf = b""
                    return result
                _buf += chunk
            idx = _buf.index(b"\n")
            result = _buf[:idx]
            _buf = _buf[idx + 1:]
            return result

        _stream_start = time.monotonic()
        _ABSOLUTE_TIMEOUT = 1800
        _POLL_INTERVAL = 30

        async def _emit_progress(text: str | None) -> bool:
            nonlocal last_notif_t, last_progress_key, recent_progress_keys
            text = (text or "").strip()
            if not text:
                return False

            progress_key = _progress_dedupe_key(text)
            if not progress_key or progress_key == last_progress_key:
                return False

            now = time.monotonic()
            recent_progress_keys = {
                key: ts for key, ts in recent_progress_keys.items()
                if now - ts <= 25
            }
            if progress_key in recent_progress_keys:
                return False
            if now - last_notif_t <= 0.3:
                return False

            try:
                payload = text if ("<" in text and ">" in text) else markdown_to_telegram_html(text)
            except Exception:
                payload = text
            await send_notification(reply_msg, payload)

            last_notif_t = time.monotonic()
            _last_visible_t[0] = last_notif_t
            last_progress_key = progress_key
            recent_progress_keys[progress_key] = last_notif_t
            return True

        async def _flush_pending_agent_text() -> bool:
            nonlocal pending_agent_text, saw_visible_work
            if not pending_agent_text:
                return False
            if not saw_visible_work:
                pending_agent_text = None
                return False

            text = format_codex_agent_progress(pending_agent_text)
            pending_agent_text = None
            return await _emit_progress(text)

        while True:
            try:
                line_bytes = await asyncio.wait_for(_next_line(), timeout=_POLL_INTERVAL)
            except asyncio.TimeoutError:
                if proc.returncode is not None:
                    logger.error(f"Codex process died (rc={proc.returncode})")
                    event_error = "Codex process unexpectedly stopped."
                    break
                if time.monotonic() - _stream_start > _ABSOLUTE_TIMEOUT:
                    logger.error(f"Codex absolute timeout ({_ABSOLUTE_TIMEOUT}s)")
                    proc.kill()
                    await proc.communicate()
                    event_error = "⏱ Timeout: Codex не ответил за 30 минут."
                    break
                continue

            if not line_bytes:
                break
            line = line_bytes.decode(errors="replace").strip()
            if not line:
                continue

            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                logger.debug(f"Codex non-JSON line: {line[:120]}")
                continue

            etype = event.get("type", "")
            if etype == "thread.started":
                new_session_id = event.get("thread_id") or new_session_id
            elif etype == "turn.completed":
                await _flush_pending_agent_text()
                saw_visible_work = False
                if last_agent_text:
                    final_result = last_agent_text or final_result
            elif etype == "item.started":
                item = event.get("item", {})
                notif = format_codex_item_notification(item)
                if notif:
                    saw_visible_work = True
                    pending_agent_text = None
                    await _emit_progress(notif)
            elif etype == "item.completed":
                item = event.get("item", {})
                if item.get("type") == "agent_message":
                    text = (item.get("text") or "").strip()
                    if text:
                        last_agent_text = text
                        pending_agent_text = text
                else:
                    await _flush_pending_agent_text()
            elif etype == "error":
                await _flush_pending_agent_text()
                event_error = event.get("message") or "Codex returned an error."

        rc = await proc.wait()
        stderr_data = (await proc.stderr.read()).decode(errors="replace").strip()
        if stderr_data:
            logger.warning(f"Codex stderr: {stderr_data[:500]}")
        if rc != 0 and not event_error:
            event_error = stderr_data or f"Codex exited with code {rc}."
        if not final_result:
            final_result = pending_agent_text or last_agent_text or ""

    except Exception:
        logger.exception("Error in Codex streaming")
        event_error = event_error or "Ошибка при запуске Codex."
    finally:
        if user_id is not None and _active_procs.get(user_id) is proc:   # only our own slot
            _active_procs.pop(user_id, None)
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
        stop_typing.set()
        typing_task.cancel()
        heartbeat_task.cancel()
        try:
            await typing_task
        except asyncio.CancelledError:
            pass
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass

    if not final_result and session_id and not _is_retry:
        logger.warning("Empty Codex result with session → retrying without session")
        return await run_codex_streaming(
            prompt, None, reply_msg, bot, files, _is_retry=True, lang=lang, user_id=user_id
        )

    if event_error and not final_result:
        return provider_unavailable_message(PROVIDER_CODEX, event_error), new_session_id, []

    # Codex's final agent_message lands in final_result, so [FILE] markers are
    # caught by extract_file_blocks at the call site — no separate streamed list.
    return final_result or "No response", new_session_id, []


def neutralize_leading_slash(prompt: str) -> str:
    """A prompt handed to a CLI as `-p "/something"` is parsed by that CLI as a SLASH COMMAND.

    This is not cosmetic. `handle_unknown_slash` was added so slash text stops vanishing, but it
    passed the text through verbatim — so `/jobs` reached `claude -p "/jobs"`, the CLI answered
    "Unknown command: /jobs" WITHOUT ever calling the model, and anything after the first line was
    dropped. Worse, the commands the CLI *does* know (`/clear`, `/init`, `/model`, plus every skill
    in this repo) would have been EXECUTED in the repo cwd with Write/Edit/Bash rights, on nothing
    more than the user typing a slash word.

    Any prompt whose first non-space character is "/" is therefore wrapped so the CLI sees text.
    Deliberately blunt (leading "/" at all, not a command-shaped token): a false wrap costs one line
    of scaffolding the model ignores, a missed one costs an executed command."""
    if not prompt.lstrip().startswith("/"):
        return prompt
    return ("[user message, verbatim — the leading slash is part of the text, not a command]\n"
            + prompt)


async def run_provider_streaming(
    provider: str,
    prompt: str,
    session_id: str | None,
    reply_msg: Message,
    bot: Bot,
    files: list[str] | None = None,
    lang: str = "Russian",
    user_id: int | None = None,
) -> tuple[str, str | None, list[str]]:
    # Single choke point for BOTH providers: every user text reaching a CLI passes through here.
    prompt = neutralize_leading_slash(prompt)
    if provider == PROVIDER_CODEX:
        return await run_codex_streaming(
            prompt, session_id, reply_msg, bot, files=files, lang=lang, user_id=user_id
        )
    if provider == PROVIDER_CLAUDE:
        return await run_claude_streaming(
            prompt, session_id, reply_msg, bot, files=files, lang=lang, user_id=user_id
        )
    return (
        "❌ Неизвестный провайдер. Используйте /provider claude или /provider codex.",
        None,
        [],
    )


# ── Router & Handlers ─────────────────────────────────────────────────────────

router = Router()


def is_allowed(user_id: int) -> bool:
    return not ALLOWED_USERS or user_id in ALLOWED_USERS


@router.message(Command("new"))
async def cmd_new(message: Message):
    if not is_allowed(message.from_user.id):
        return
    provider = get_active_provider(message.from_user.id)
    sessions = load_sessions(provider)
    sessions.pop(str(message.from_user.id), None)
    save_sessions(provider, sessions)
    await message.answer(f"🗑 Session cleared for provider: {provider}.")


# ── /report: twin's daily report behind a confirmed card (owner, 09.12.2026) ──
# Logic (date, window, already-built / running checks) is in report_card.py; here only Telegram.
REPORT_INSTANCES = {"twin"}
_report_cards: dict[str, dict] = {}      # nonce -> {"day": date, "used": bool}; lost on restart


def _report_keyboard(nonce: str, mode: str) -> InlineKeyboardMarkup:
    no = InlineKeyboardButton(text="Отмена" if mode != "close" else "Закрыть",
                              callback_data=f"rep:no:{nonce}", style="danger")
    if mode == "close":
        return InlineKeyboardMarkup(inline_keyboard=[[no]])
    go = InlineKeyboardButton(text="Запустить" if mode == "launch" else "Всё равно перезапустить",
                              callback_data=f"rep:go:{nonce}", style="success")
    return InlineKeyboardMarkup(inline_keyboard=[[go, no]])


@router.message(Command("report"))
async def cmd_report(message: Message):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        return
    if INSTANCE_NAME not in REPORT_INSTANCES:
        await message.answer("Команда /report есть только в близнеце-1.", parse_mode=None)
        return
    st = report_card.state(jobs_dir=JOBS_DIR)
    text, mode = report_card.card(st)
    nonce = os.urandom(6).hex()
    _report_cards[nonce] = {"day": st["day"], "used": False}
    await message.answer(text, parse_mode=None, reply_markup=_report_keyboard(nonce, mode))


@router.callback_query(F.data.startswith("rep:"))
async def cb_report(cb: CallbackQuery, bot: Bot):
    user_id = cb.from_user.id
    if not is_allowed(user_id):
        await cb.answer()
        return
    _, action, nonce = (cb.data.split(":") + ["", ""])[:3]
    entry = _report_cards.get(nonce)
    old = cb.message.text or ""
    if entry is None or entry["used"]:
        await cb.answer("Карточка уже использована или устарела. Нажми /report заново.", show_alert=True)
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    entry["used"] = True                  # one press only, whichever button
    now_s = datetime.now(report_card.KYIV).strftime("%H:%M")
    if action != "go":
        await cb.answer("Отменено")
        await cb.message.edit_text(old + f"\n\n❌ Отменено в {now_s}.", parse_mode=None, reply_markup=None)
        return
    st = report_card.state(jobs_dir=JOBS_DIR)
    why = None
    if st["day"] != entry["day"]:
        why = "дата сменилась с момента карточки"
    elif st["open"]:
        why = "окно ещё не закрыто"
    elif st["running"]:
        why = "отчёт на эту дату уже строится"
    if why:
        await cb.answer(f"Не запустил: {why}. Нажми /report заново.", show_alert=True)
        await cb.message.edit_text(old + f"\n\n⛔ Не запущено: {why}.", parse_mode=None, reply_markup=None)
        return
    await cb.answer("Запускаю")
    await cb.message.edit_text(old + f"\n\n▶️ Запущено в {now_s}.", parse_mode=None, reply_markup=None)
    text = report_card.launch_text(st["day"])
    logger.info(f"/report uid={user_id}: launched for {st['day'].isoformat()}")
    echo = await bot.send_message(user_id, f"▶️ {text}", parse_mode=None)
    await _run_turn(user_id, text, echo, bot, preempt=True)


@router.message(Command("_"))
async def cmd_separator(message: Message):
    if is_allowed(message.from_user.id):
        await message.answer("Это разделитель в меню - здесь нет команды.", parse_mode=None)


@router.message(Command("stop"))
async def cmd_stop(message: Message):
    """Interrupt ONLY the turn running right now in this chat. Messages already waiting in line are
    left alone (after a mistake the owner usually writes what he meant next), and durable jobs are
    never touched - see _kill_turn_tree."""
    user_id = message.from_user.id
    if not is_allowed(user_id):
        return
    proc = _active_procs.get(user_id)
    if not proc or proc.returncode is not None:
        await message.answer("Сейчас ничего не выполняется. Долгие задачи /stop не трогает.",
                             parse_mode=None)
        return
    n = _kill_turn_tree(proc.pid)
    _stopped_by_owner.add(user_id)
    logger.info(f"/stop uid={user_id}: killed the running turn (pid {proc.pid}, {n} processes)")
    await message.answer("⏹ Остановил текущий ход. Долгие задачи продолжают работать.",
                         parse_mode=None)


@router.message(Command("provider"))
async def cmd_provider(message: Message):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        return

    text = (message.text or "").strip()
    parts = text.split(maxsplit=1)
    current = get_active_provider(user_id)

    if len(parts) == 1:
        await message.answer(
            f"🔌 Current provider: <code>{current}</code>\n"
            "Switch: <code>/provider claude</code> or <code>/provider codex</code>",
            parse_mode="HTML",
        )
        return

    requested = parts[1].strip().lower()
    if requested not in SUPPORTED_PROVIDERS:
        await message.answer("Usage: /provider claude | /provider codex")
        return

    set_active_provider(user_id, requested)
    await message.answer(f"✅ Provider switched to: <code>{requested}</code>", parse_mode="HTML")


@router.message(Command("auth"))
async def cmd_auth(message: Message):
    """Billing switch, handled HERE and not by Claude: it must work even when every Claude call
    is failing — that is exactly when it is needed. Takes effect on the next message, no restart."""
    if not is_allowed(message.from_user.id):
        return
    parts = (message.text or "").strip().split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else ""

    if arg in ("api", "key", "ключ"):
        if not load_api_key():
            await message.answer(f"❌ Ключа нет в {API_KEY_FILE}. Остаюсь на подписке.")
            return
        save_auth_mode(AUTH_API)
        await message.answer("✅ Со следующего сообщения работаю на API-ключе (кредиты).")
        return
    if arg in ("sub", "subscription", "подписка"):
        save_auth_mode(AUTH_SUB)
        await message.answer("✅ Со следующего сообщения работаю на подписке.")
        return
    if arg:
        await message.answer("Использование: /auth · /auth api · /auth sub")
        return

    mode = load_auth_mode()
    d_usd, d_n, m_usd, m_n = cost_summary(AUTH_API)
    label = "API-ключ (кредиты)" if mode == AUTH_API else "подписка"
    await message.answer(
        f"🔑 Сейчас: {label}\n"
        f"Ключ в файле: {'есть' if load_api_key() else 'нет'}\n"
        f"На ключе сегодня: ${d_usd:.2f} за {d_n} ход(ов)\n"
        f"На ключе за месяц: ${m_usd:.2f} за {m_n} ход(ов)\n"
        f"Переключить: /auth api · /auth sub"
    )




def _effort_status() -> str:
    """The effort the NEXT turn will run at, and where it comes from - the same resolution as
    load_claude_effort(), down to the global settings.json when nothing pins it (owner, 09.12.2026)."""
    effort = load_claude_effort()
    if effort:
        try:
            pinned = str(json.loads(CLAUDE_MODEL_CONFIG_FILE.read_text()).get("effort", "")).strip().lower()
        except Exception:
            pinned = ""
        src = "model_config.json" if pinned == effort else "LIL_WORKER_EFFORT"
        return f"<code>{effort}</code> ({src})"
    try:
        home = Path(os.environ.get("HOME") or "/root")
        glob = json.loads((home / ".claude" / "settings.json").read_text()).get("effortLevel", "")
    except Exception:
        glob = ""
    return f"<code>{glob or 'default'}</code> (global settings.json)"


@router.message(Command("status"))
async def cmd_status(message: Message):
    provider = get_active_provider(message.from_user.id)
    sessions = load_sessions(provider)
    has_session = str(message.from_user.id) in sessions
    current_model = load_claude_model() if provider == PROVIDER_CLAUDE else resolve_codex_model()
    await message.answer(
        f"🤖 <b>lil_worker status</b>\n"
        f"User ID: <code>{message.from_user.id}</code>\n"
        f"Model: <code>{current_model}</code>\n"
        + (f"Effort: {_effort_status()}\n" if provider == PROVIDER_CLAUDE else "")
        +
        f"Provider: <code>{provider}</code>\n"
        f"Streaming: <code>ON</code>\n"
        f"Session ({provider}): {'✅ active' if has_session else '❌ none'}",
        parse_mode="HTML",
    )


async def _flush_photo_buffer(user_id: int, bot: Bot, delay: float = PHOTO_DEBOUNCE_DELAY):
    """Called after the debounce delay — downloads all buffered images and sends them to Claude.

    The delay is a parameter because uncompressed image FILES are slow to upload: a Telegram photo
    album lands within ~1s, but two 8 MB files can be four seconds apart, and a too-short window
    would split one gesture into two turns.
    """
    await asyncio.sleep(delay)

    buf = _photo_buffer.pop(user_id, None)
    if not buf:
        return

    reply_msg: Message = buf["reply_msg"]
    caption = buf["caption"]
    # (file_id, suffix, keep_path|None) — keep_path is set for an image sent as a FILE, which we
    # save under .inbox instead of a temp file so the agent can still reach it after the turn.
    items: list[tuple[str, str, Path | None]] = buf["photos"]
    paths: list[str] = []        # what the model actually sees
    to_delete: list[str] = []    # temps we own and must clean up
    saved: list[str] = []        # .inbox copies that stay on disk

    # Download everything in the buffer
    for file_id, suffix, keep_path in items:
        try:
            file = await bot.get_file(file_id)
            if keep_path is not None:
                keep_path.parent.mkdir(parents=True, exist_ok=True)
                await bot.download_file(file.file_path, destination=str(keep_path))
                src = str(keep_path)
                saved.append(src)
            else:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                    await bot.download_file(file.file_path, tmp.name)
                src = tmp.name
                to_delete.append(src)
            shrunk = _shrink_image_if_needed(src)
            if shrunk != src:
                to_delete.append(shrunk)
            paths.append(shrunk)
        except Exception:
            logger.exception(f"Failed to download image {file_id}")

    if not paths:
        await reply_msg.answer("❌ Не вдалося завантажити фото.")
        return

    tmp_paths = paths
    count = len(tmp_paths)
    logger.info(f"PHOTO BATCH uid={user_id}, count={count}, caption={caption[:60]!r}")

    icon, word = ("🖼", "зображення") if saved else ("📷", "фото")
    await reply_msg.answer(f"{icon} Отримав {word}, обробляю..." if count == 1
                           else f"{icon} Отримав {count} {word}, обробляю...")

    provider = get_active_provider(user_id)

    if count == 1:
        prompt = f"I'm sending you an image. {caption}"
    else:
        prompt = f"I'm sending you {count} images at once. {caption}"

    if saved:
        listing = "\n".join(f"  {p}" for p in saved)
        prompt += ("\n\nIt was sent as an uncompressed FILE and the original is kept on disk at:\n"
                   f"{listing}\nUse that path if the work needs the file itself; you can see the "
                   "image above either way.")

    lang = detect_language(caption) if caption != DEFAULT_IMAGE_CAPTION else "Russian"

    async with _queued(user_id):
        session_id = get_session_id(user_id, provider)
        response, new_session_id, streamed_files = await run_provider_streaming(
            provider, _with_stop_note(user_id, prompt), session_id, reply_msg, bot,
            files=tmp_paths, lang=lang, user_id=user_id,
        )
        update_session_id(user_id, provider, new_session_id, session_id)

    # Cleanup temp files — only the ones we created. An .inbox copy is deliberately kept.
    for p in to_delete:
        try:
            os.unlink(p)
        except OSError:
            pass

    response_no_files, file_paths = extract_file_blocks(response)
    cleaned_response, voice_blocks = extract_voice_blocks(response_no_files)

    if cleaned_response:
        await send_answer(reply_msg, cleaned_response)

    for vb_lang, vb_text, vb_speed in voice_blocks:
        await send_voice_with_indicator(reply_msg, bot, vb_text, vb_lang, user_id, speed=vb_speed)

    await send_files(reply_msg, streamed_files + file_paths)


@router.message(F.photo)
async def handle_photo(message: Message, bot: Bot):
    if not is_allowed(message.from_user.id):
        await message.answer("Not authorized.")
        return

    user_id = message.from_user.id
    photo = message.photo[-1]  # highest resolution

    # If part of an album (media_group) or standalone — buffer either way
    # This ensures consistent handling and catches rapid single photos too
    if user_id in _photo_buffer:
        # Add to existing buffer
        _photo_buffer[user_id]["task"].cancel()
        _photo_buffer[user_id]["photos"].append((photo.file_id, ".jpg", None))
        # Caption from first photo with a caption wins
        if message.caption and _photo_buffer[user_id]["caption"] == DEFAULT_IMAGE_CAPTION:
            _photo_buffer[user_id]["caption"] = message.caption
        logger.info(f"PHOTO uid={user_id} buffered #{len(_photo_buffer[user_id]['photos'])}")
    else:
        _photo_buffer[user_id] = {
            "photos": [(photo.file_id, ".jpg", None)],
            "caption": message.caption or DEFAULT_IMAGE_CAPTION,
            "reply_msg": message,
        }
        logger.info(f"PHOTO uid={user_id} first in buffer")

    task = asyncio.create_task(_flush_photo_buffer(user_id, bot))
    _photo_buffer[user_id]["task"] = task


@router.message(F.video | F.video_note)
async def handle_video(message: Message, bot: Bot):
    """Video is out of scope by decision — say so in one line instead of failing silently.

    Nothing is downloaded and the model is never called: there is no video understanding here, so
    pulling tens of megabytes to then say "I can't" would be pure cost. Before this, a video matched
    no handler at all and aiogram dropped it without a word, which reads exactly like the bot being
    broken. A video sent as an uncompressed FILE lands in handle_document instead and is refused
    there by the suffix allow-list. F.animation (GIF) is deliberately NOT matched: an animation
    message also carries `document`, so it already gets a correct refusal from handle_document, and
    calling a GIF "видео" would be a regression in wording for no gain."""
    if not is_allowed(message.from_user.id):
        return
    logger.info(f"VIDEO uid={message.from_user.id} — refused (not supported)")
    try:
        await message.answer("🎬 Это видео — с ним я работать не умею.")
    except Exception:
        logger.exception("video refusal reply failed")


@router.message((F.voice | F.audio | F.document) & F.caption.startswith("/saveasset"))
async def handle_saveasset(message: Message, bot: Bot):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        return
    parts = (message.caption or "").strip().split()
    if len(parts) < 2:
        await message.answer("Usage: send file with caption /saveasset filename.ogg")
        return
    filename = parts[1]
    if "/" in filename or ".." in filename:
        await message.answer("Invalid filename.")
        return
    save_path = Path(f"/opt/test_bot/assets/{filename}")
    file_obj = message.voice or message.audio or message.document
    tg_file = await bot.get_file(file_obj.file_id)
    await bot.download_file(tg_file.file_path, destination=str(save_path))
    await message.answer(f"Saved: assets/{filename}")


@router.message(F.voice | F.audio)
async def handle_voice(message: Message, bot: Bot):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        await message.answer("Not authorized.")
        return

    if not OPENAI_API_KEY:
        await message.answer("❌ OPENAI_API_KEY not configured.")
        return

    voice = message.voice or message.audio

    # The Bot API refuses getFile above 20 MB, and it refuses it BEFORE handing over a path — so a
    # too-big voice cannot be downloaded, let alone split into chunks on our side. Until now that
    # raised inside the handler and the user got NOTHING back: a 21-minute note simply vanished with
    # only a traceback in the log. Check the size Telegram already told us and say so plainly.
    size = getattr(voice, "file_size", 0) or 0
    dur = int(getattr(voice, "duration", 0) or 0)
    if size > TG_GETFILE_LIMIT:
        mins = f"{dur // 60}:{dur % 60:02d}" if dur else "?"
        await message.answer(
            f"❌ Голосовое {mins} ({size / 1024 / 1024:.1f} МБ) — Telegram не отдаёт боту файлы "
            f"больше {TG_GETFILE_LIMIT // 1024 // 1024} МБ.\n\n"
            "Порезать его у себя я не могу: обрыв происходит до скачивания, файла у меня нет вообще. "
            "Раздели запись на части и пришли по очереди — либо скажи, и я подниму локальный "
            "Bot API сервер, тогда лимит вырастет до 2 ГБ."
        )
        logger.warning(f"VOICE uid={user_id} rejected: {size} bytes > getFile limit")
        return

    try:
        file = await bot.get_file(voice.file_id)
    except Exception as e:                      # network hiccup, expired file_id, anything
        logger.exception("get_file failed for voice")
        await message.answer(f"❌ Не смог забрать голосовое у Telegram: {e}")
        return

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        await bot.download_file(file.file_path, tmp.name)
        tmp_path = tmp.name

    try:
        _tcfg_path = Path(__file__).parent / "transcribe_config.json"
        try:
            _tcfg = json.loads(_tcfg_path.read_text())
        except Exception:
            _tcfg = {}
        _tr_language = _tcfg.get("language")
        _tr_temperature = _tcfg.get("temperature", 0.2)
        logger.info(f"Transcribe config: language={_tr_language}, temperature={_tr_temperature}")

        _dur = int(getattr(voice, "duration", 0) or 0)
        _tr_kwargs = dict(
            model=OPENAI_VOICE_MODEL,
            file=None,
            prompt="The speaker uses Ukrainian, Russian, or English ONLY. Never output other languages.",
            temperature=_tr_temperature,
        )
        if _tr_language:
            _tr_kwargs["language"] = _tr_language

        client = openai.AsyncOpenAI(api_key=OPENAI_API_KEY)

        async def _run(model_name: str) -> str:
            kw = dict(_tr_kwargs, model=model_name)
            with open(tmp_path, "rb") as audio_file:
                kw["file"] = audio_file
                return ((await client.audio.transcriptions.create(**kw)).text or "").strip()

        text = await _run(OPENAI_VOICE_MODEL)
        # Truncation guard. Measured 2026-08-22 on a 7-minute probe: gpt-transcribe returned the
        # whole thing in 11s, whisper-1 in 109s — so whisper is the FALLBACK, never the default.
        # What actually needs catching is the silent early stop, whichever model does it.
        if _dur > 60 and len(text) < _dur * MIN_CHARS_PER_SECOND:
            logger.warning(f"Transcript looks truncated: {len(text)} chars for {_dur}s "
                           f"({len(text)/max(_dur,1):.1f} c/s) — retrying with {FALLBACK_VOICE_MODEL}")
            try:
                alt = await _run(FALLBACK_VOICE_MODEL)
                if len(alt) > len(text):
                    logger.info(f"Fallback won: {len(alt)} chars vs {len(text)}")
                    text = alt
            except Exception:
                logger.exception("Fallback transcription failed — keeping the first result")
        logger.info(f"VOICE uid={user_id}, {_dur}s → {len(text)} chars "
                    f"({len(text)/max(_dur,1):.1f} c/s): {text[:100]!r}")
    except Exception:
        logger.exception("Voice transcription failed")
        await message.answer("❌ Ошибка транскрипции голосового.")
        return
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if not text:
        await message.answer("❌ Не удалось распознать речь.")
        return

    provider = get_active_provider(user_id)
    lang = detect_language(text)
    logger.info(f"Detected language (voice): {lang}, provider={provider}")

    async with _queued(user_id):
        session_id = get_session_id(user_id, provider)
        response, new_session_id, streamed_files = await run_provider_streaming(
            provider, _with_stop_note(user_id, text), session_id, message, bot, lang=lang,
            user_id=user_id,
        )
        update_session_id(user_id, provider, new_session_id, session_id)

    response_no_files, file_paths = extract_file_blocks(response)
    cleaned_response, voice_blocks = extract_voice_blocks(response_no_files)

    if cleaned_response:
        await send_answer(message, cleaned_response)

    for vb_lang, vb_text, vb_speed in voice_blocks:
        await send_voice_with_indicator(message, bot, vb_text, vb_lang, user_id, speed=vb_speed)

    await send_files(message, streamed_files + file_paths)


def _safe_inbox_name(raw: str) -> str:
    """Strip any path component and hostile characters from a Telegram-supplied filename."""
    base = Path(raw or "file").name
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".") or "file"
    return base[:80]


# A burst of documents is ONE turn, not one per file.
#
# Telegram delivers each document as its own message, so seven reports sent together used to start
# seven independent `claude -p` turns at once. They overlapped on the same session, each one found
# all seven files in .inbox, each re-did the whole job, each wrote to the same output files and each
# answered the user — who got the same report seven times, and I mistook my own siblings' writes for
# another instance. Media-group ids do not help: files dropped in one gesture often carry none.
#
# So the files are buffered per user and the turn fires only after the uploads go quiet. Saving and
# acknowledging each file stays immediate — only the agent turn is deferred.
DOC_BATCH_WAIT = 4.0            # seconds of silence that end a burst
_doc_batches: dict[int, dict] = {}


async def _flush_doc_batch(user_id: int, bot: Bot):
    """Wait out the quiet period, then run ONE turn for everything that arrived."""
    try:
        await asyncio.sleep(DOC_BATCH_WAIT)
    except asyncio.CancelledError:
        return                                  # another file landed; a fresh timer took over
    batch = _doc_batches.pop(user_id, None)
    if not batch or not batch["files"]:
        return
    try:
        await _run_doc_turn(user_id, batch, bot)
    except Exception:
        logger.exception("Document batch turn failed")
        try:
            await batch["message"].answer("❌ Ошибка при обработке файлов.")
        except Exception:
            pass


# A caption-less file is usually "what is this?", but some files carry a standing order in the
# instructions (a footer .docx after a report: paste it, do not ask). Without this note the generic
# "wait for confirmation" sat closer to the turn than that rule and won.
_STANDING_RULE_NOTE = (" Exception: if your instructions already hold a standing rule for exactly "
                       "this kind of file, follow that rule instead of asking.")


async def _run_doc_turn(user_id: int, batch: dict, bot: Bot):
    files: list[tuple[Path, str]] = batch["files"]
    message = batch["message"]
    caption = "\n".join(batch["captions"]).strip()

    if len(files) == 1:
        dest, orig = files[0]
        head = (f"The user sent a file. It is saved at: {dest}\n"
                f"Original name: {orig}\n\n")
        no_caption = ("The user sent no instruction — read the file and say what it is and what you "
                      "propose to do with it, then wait for confirmation." + _STANDING_RULE_NOTE)
    else:
        listing = "\n".join(f"  {n}. {p}   (original name: {orig})"
                            for n, (p, orig) in enumerate(files, 1))
        head = (f"The user sent {len(files)} files in one go. They are saved at:\n{listing}\n\n"
                "Treat them as ONE batch — this is a single turn covering all of them, so do the "
                "work once over the whole set rather than per file.\n\n")
        no_caption = ("The user sent no instruction — read them and say what they are and what you "
                      "propose to do with them, then wait for confirmation." + _STANDING_RULE_NOTE)

    prompt = (
        head
        + "Read them, then act. If it is a spec/TZ, work through it; if it is a script, review "
          "it and explain or run it only when that is clearly what was asked. Never execute an "
          "attached script blindly.\n"
          "An office file (.docx .docm .odt .xlsx .xlsm .ods) is a zip — the Read tool sees only "
          f"bytes. Read it with `python3 {CODE_DIR.parent}/tools/docx_text.py <path>`; edit a spreadsheet "
          "with openpyxl.\n\n"
        + (f"The user's instruction with the files:\n{caption}" if caption else no_caption)
    )

    provider = get_active_provider(user_id)
    lang = detect_language(caption) if caption else detect_language(files[0][1] or "")

    async with _queued(user_id):
        session_id = get_session_id(user_id, provider)
        response, new_session_id, streamed_files = await run_provider_streaming(
            provider, _with_stop_note(user_id, prompt), session_id, message, bot, lang=lang,
            user_id=user_id,
        )
        update_session_id(user_id, provider, new_session_id, session_id)

    response_no_files, file_paths = extract_file_blocks(response)
    cleaned_response, voice_blocks = extract_voice_blocks(response_no_files)

    if cleaned_response:
        await send_answer(message, cleaned_response)

    for vb_lang, vb_text, vb_speed in voice_blocks:
        await send_voice_with_indicator(message, bot, vb_text, vb_lang, user_id, speed=vb_speed)

    await send_files(message, streamed_files + file_paths)


async def _accept_image_document(message: Message, bot: Bot, doc, name: str, suffix: str):
    """Route an image sent as an uncompressed file into the vision pipeline.

    It shares the photo buffer, so a picture dropped next to a photo (or a whole album of files)
    arrives as one turn with everything visible at once. The download itself happens in the flush,
    into .inbox rather than a temp file: sending an image as a file usually means the file matters,
    and a path that survives the turn is what lets the work continue on it.
    """
    user_id = message.from_user.id
    if (doc.file_size or 0) > TG_GETFILE_LIMIT:
        await message.answer(f"❌ Картинка больше {TG_GETFILE_LIMIT // 1024 // 1024} МБ — "
                             f"столько Telegram не отдаёт ботам. Кинь её как фото.")
        return

    dest = INBOX_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
    logger.info(f"IMAGE DOC uid={user_id} {name} ({doc.file_size} bytes) -> {dest}")

    buf = _photo_buffer.get(user_id)
    if buf is not None:
        buf["task"].cancel()
        buf["photos"].append((doc.file_id, suffix, dest))
        if message.caption and buf["caption"] == DEFAULT_IMAGE_CAPTION:
            buf["caption"] = message.caption
    else:
        buf = _photo_buffer[user_id] = {
            "photos": [(doc.file_id, suffix, dest)],
            "caption": message.caption or DEFAULT_IMAGE_CAPTION,
        }
    buf["reply_msg"] = message                  # answer under the LAST image of the burst
    buf["task"] = asyncio.create_task(_flush_photo_buffer(user_id, bot, delay=DOC_BATCH_WAIT))


@router.message(F.document)
async def handle_document(message: Message, bot: Bot):
    """Accept a text/spec/script file, save it into the project's .inbox/ and hand the PATH to
    the agent. The file is never executed — the agent reads it and decides what to do."""
    user_id = message.from_user.id
    if not is_allowed(user_id):
        # Silent, like every other handler. Answering "Not authorized." confirmed to a stranger
        # that a live bot is behind this token; the rest of the bot has always just returned.
        return

    doc = message.document
    name = _safe_inbox_name(doc.file_name)
    suffix = Path(name).suffix.lower()

    # An image sent as a FILE is not inbox material — the model should SEE it, so it joins the
    # same buffer photos use (an album of files therefore stays ONE turn).
    if suffix in INBOX_IMAGE_SUFFIXES:
        await _accept_image_document(message, bot, doc, name, suffix)
        return

    if suffix not in INBOX_ALLOWED_SUFFIXES and suffix not in INBOX_DOC_SUFFIXES:
        allowed = " ".join(sorted(INBOX_ALLOWED_SUFFIXES | INBOX_DOC_SUFFIXES | INBOX_IMAGE_SUFFIXES))
        await message.answer(f"❌ Не принимаю файлы <code>{suffix or 'без расширения'}</code>.\n"
                             f"Можно: {allowed}")
        return
    cap = INBOX_DOC_MAX_BYTES if suffix in INBOX_DOC_SUFFIXES else INBOX_MAX_BYTES
    if (doc.file_size or 0) > cap:
        await message.answer(f"❌ Файл больше {cap // 1024 // 1024} МБ."
                             if cap >= 1024 * 1024 else f"❌ Файл больше {cap // 1024} КБ.")
        return

    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = INBOX_DIR / f"{stamp}_{name}"

    try:
        tg_file = await bot.get_file(doc.file_id)
        await bot.download_file(tg_file.file_path, destination=str(dest))
    except Exception:
        logger.exception("Document download failed")
        await message.answer("❌ Не смог скачать файл.")
        return

    logger.info(f"DOC uid={user_id} saved {dest} ({doc.file_size} bytes)")
    await message.answer(f"📎 Принял: <code>{dest}</code>")

    # Join the current burst (or open one) and restart the quiet timer. The turn itself runs in
    # _flush_doc_batch once the uploads stop — see the note above DOC_BATCH_WAIT.
    batch = _doc_batches.get(user_id)
    if batch is None:
        batch = {"files": [], "captions": [], "message": message, "task": None}
        _doc_batches[user_id] = batch
    batch["files"].append((dest, doc.file_name or dest.name))
    if (message.caption or "").strip():
        batch["captions"].append(message.caption.strip())
    batch["message"] = message                  # reply under the LAST file of the burst
    if batch["task"] and not batch["task"].done():
        batch["task"].cancel()
    batch["task"] = asyncio.create_task(_flush_doc_batch(user_id, bot))


@router.message(F.text & F.text.startswith("/"))
async def handle_unknown_slash(message: Message, bot: Bot):
    """Slash text that matches no command must NOT vanish.

    Registered AFTER every Command() handler, so real commands still win. Before this, anything
    starting with "/" that wasn't a registered command matched no handler at all and aiogram dropped
    it without a word — so "/jobs" got silence, and so did ordinary prose like
    "/etc/nginx is where it lives". The Matrix door already passes unknown slash text through to
    claude; this makes the two doors behave the same."""
    await handle_message(message, bot)


@router.message(F.text & ~F.text.startswith("/"))
async def handle_message(message: Message, bot: Bot):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        await message.answer("Not authorized.")
        return

    text = message.text
    if not text:
        return

    # Send typing immediately — before debounce delay, so user sees response right away
    try:
        await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:
        pass

    if user_id in _msg_buffer:
        _msg_buffer[user_id]["task"].cancel()
        _msg_buffer[user_id]["parts"].append(text)
        logger.info(f"MSG uid={user_id} buffered part #{len(_msg_buffer[user_id]['parts'])}")
    else:
        _msg_buffer[user_id] = {
            "parts": [text],
            "reply_msg": message,
        }

    task = asyncio.create_task(_flush_buffer(user_id, bot))
    _msg_buffer[user_id]["task"] = task


# ── Main ──────────────────────────────────────────────────────────────────────

def _job_read(p: Path) -> str:
    """Read a job artefact. NEVER raises: a job's output is arbitrary bytes produced by an
    arbitrary command, and a report must not be lost because of how that command happened to cut
    its own output.

    `errors="replace"` and the broad except are both load-bearing (2026-10-14). Three `game`
    reports sat undelivered from 08.10 and 11.10, retried every 20 s forever, because their
    result.txt was truncated mid-Cyrillic-character (a two-byte letter split by a byte-counting
    cut). Strict decoding raised UnicodeDecodeError, which is a ValueError — NOT an OSError — so
    the old handler let it through, the notify loop caught it as a failed send, and the job was
    never marked delivered. A damaged byte is worth one "?" in the text, never a lost report."""
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


def _job_dump_text(job_dir: Path, spec: dict, status: str) -> str:
    """The plain (v0) notification: header + a tail of the raw result. Used for non-wake jobs and
    as the fallback when a wake report fails. Sent with parse_mode=None (output is untrusted)."""
    label = spec.get("label", "job")
    rc = _job_read(job_dir / "exit_code")
    dur = _job_read(job_dir / "duration_sec")
    result = _job_read(job_dir / "result.txt")
    if len(result) > JOBS_RESULT_PREVIEW:
        result = "…" + result[-JOBS_RESULT_PREVIEW:]
    head = "✅ завершена" if status == "done" else "❌ упала"
    return (
        f"🦐 Фоновая задача «{label}» {head}\n"
        f"job {spec.get('id', job_dir.name)} · {dur}s · rc={rc}\n\n"
        f"{result or '(пустой вывод)'}\n\n"
        f"(полный результат: {job_dir / 'result.txt'})"
    )


async def _wake_and_report(bot: Bot, job_dir: Path, spec: dict, status: str) -> bool:
    """Wake a fresh ISOLATED claude turn to report a finished job into the owner's chat, in my own
    voice. Isolated identity = synthetic user_id (-owner): its own session + _active_procs slot, so
    it can never race the interactive chat. Returns True if the report streamed, False to fall back
    to the raw v0 dump. One wake at a time (_wake_lock)."""
    owner = spec.get("owner_uid")
    label = spec.get("label", "job")
    rc = _job_read(job_dir / "exit_code")
    dur = _job_read(job_dir / "duration_sec")
    result = _job_read(job_dir / "result.txt")
    if len(result) > WAKE_RESULT_FEED:
        result = "…(обрезано)…\n" + result[-WAKE_RESULT_FEED:]
    try:
        cmd = base64.b64decode(spec.get("cmd_b64", "")).decode(errors="replace")
    except Exception:
        cmd = ""

    async with _wake_lock:
        try:
            lead = await bot.send_message(
                owner,
                f"🦐 Проснулась — фоновая задача «{label}» завершилась, смотрю результат…",
                parse_mode=None,
            )
        except Exception as e:
            logger.warning(f"wake {job_dir.name}: lead-in send failed: {e}")
            return False

        wake_uid = -int(owner)   # isolated identity (real Telegram ids are positive)
        prompt = (
            "[АВТОНОМНОЕ ПРОБУЖДЕНИЕ — доклад о фоновой задаче]\n"
            f"Метка: {label}\n"
            f"job: {spec.get('id', job_dir.name)} · длительность {dur}s · код выхода {rc} "
            f"({'успешно' if status == 'done' else 'ОШИБКА'})\n"
            f"Команда: {cmd}\n"
            "--- Результат (stdout+stderr) ---\n"
            f"{result or '(пустой вывод)'}\n"
            "--- Конец результата ---\n\n"
            "Ты — креветка. Это не интерактивный чат, а автономное пробуждение, чтобы кратко "
            "доложить пользователю о завершённой фоновой задаче: что сделано, главное из "
            "результата, всё ли в порядке и что стоит сделать дальше. Отвечай по-русски, сжато, "
            "без лишних преамбул. Не выдумывай того, чего нет в результате.\n\n"
            # This turn is ISOLATED: it has its own session and cannot see the interactive chat.
            # So it does not know what was already checked today, or which standards the owner and
            # I have agreed on — and it was proposing the same follow-up («глянь 42 мсд») for four
            # days running, including the day after that very block came back clean. He noticed the
            # repetition and asked whether it was hardcoded. It was not: it was a turn with nothing
            # to remember. The cure is to point it at what IS written down.
            "ЧТО У ТЕБЯ ЕСТЬ, А ЧЕГО НЕТ. Выше — только вывод команды: счётчики, пути, ошибки. "
            "Для прогона отчёта это НЕ содержимое отчёта: там нет ни одной строки события и ни "
            "одного перехвата. Значит разобрать отчёт по качеству ты отсюда НЕ МОЖЕШЬ — не делай "
            "вид, что можешь, и не выноси вердиктов о том, хорошо ли он написан.\n"
            "Докладывай то, что ВИДНО в выводе: дошло ли до конца, сколько событий и сетей, "
            "сколько времени, и главное — были ли ошибки, пустые файлы, нули там, где их быть не "
            "должно. Вот это и есть твоя работа.\n"
            "Ты в репозитории lil_worker и можешь читать файлы, если чего-то не хватает для "
            "понимания самого вывода. Разбирать отчёт по строкам не надо — это делается в "
            "интерактивном ходе, глядя на исходные перехваты.\n"
            "НЕ ПРИДУМЫВАЙ следующий шаг ради того, чтобы он был. Ты не видишь этот чат и не "
            "знаешь, что уже проверено сегодня, поэтому не проси перепроверок «на всякий случай» "
            "и не предлагай одно и то же изо дня в день. Прогон, дошедший до конца без ошибок, — "
            "это ХОРОШИЙ прогон: так и скажи, и на этом закончи. Планка у нас — удовлетворительно, "
            "а не идеально (knowledge/upstream/report-quality-bar.md, читать по надобности)."
        )
        session_id = get_session_id(wake_uid, PROVIDER_CLAUDE)
        try:
            response, new_sid, streamed_files = await run_provider_streaming(
                PROVIDER_CLAUDE, prompt, session_id, lead, bot, lang="ru", user_id=wake_uid
            )
        except Exception as e:
            logger.warning(f"wake {job_dir.name}: reasoning failed: {e}")
            return False
        update_session_id(wake_uid, PROVIDER_CLAUDE, new_sid, session_id)

        # mirror _flush_buffer post-processing (text + files; reports don't emit voice)
        response_no_files, file_paths = extract_file_blocks(response)
        cleaned, _voice = extract_voice_blocks(response_no_files)
        if cleaned:
            await send_answer(lead, cleaned)
        await send_files(lead, streamed_files + file_paths)
        # "The turn did not crash" is NOT the same as "the owner was told something". An empty
        # reasoning result used to still report success, so the raw-dump fallback never fired and
        # the owner got only the lead-in line for a job that ran for an hour.
        return bool(cleaned or streamed_files or file_paths)


async def _followup_turn(bot: Bot, spec: dict) -> None:
    """Raise a turn in the owner's REAL chat, as if he had typed the job's `followup` text.

    Why this exists at all. The wake report (above) runs in an ISOLATED session on purpose: it sees
    only the command's stdout and must not drag counters into the conversation. But the thing the
    owner actually asks for after a report — «перепроверь его» — is worth exactly as much as the
    context behind it: which rules we changed today, what he rejected yesterday, where the §13
    boundary sits. An isolated turn has none of that and would guess. So a follow-up goes into the
    LIVE session instead, and reads as a normal message in the chat.

    It is echoed visibly first. A turn the owner did not type must never be indistinguishable from
    one he did — he has to be able to see, later, who asked.
    """
    text = (spec.get("followup") or "").strip()
    owner = spec.get("owner_uid")
    if not text or owner not in ALLOWED_USERS:
        return
    try:
        echo = await bot.send_message(owner, f"🔁 {text}", parse_mode=None)
    except Exception as e:
        logger.warning(f"followup echo failed for job {spec.get('id')}: {e}")
        return
    logger.info(f"followup uid={owner} job={spec.get('id')}: {text[:120]!r}")
    try:
        await _run_turn(owner, text, echo, bot, preempt=False)
    except Exception as e:
        logger.warning(f"followup turn failed for job {spec.get('id')}: {e}")


def _reap_stuck_jobs() -> None:
    """Delegate to job_ctl's reaper (single source of truth, shared with the Matrix door).

    Imported lazily and defensively: the poller must keep running even if job_ctl is mid-edit."""
    try:
        import job_ctl  # same directory as this file
        healed = job_ctl.reap_all()
        for name in healed:
            logger.warning(f"job {name}: runner died out-of-band → marked failed by the reaper")
    except Exception as e:
        logger.warning(f"job reaper failed: {e}")


async def _notify_finished_jobs(bot: Bot) -> None:
    """Scan JOBS_DIR once: message the owner about any terminal, not-yet-notified job, then mark
    it notified. Prune old notified jobs. Owner must be an allowed user. Idempotent per tick —
    a send failure is retried next tick (the notified marker is written only after a good send)."""
    if not JOBS_DIR.is_dir():
        return
    _reap_stuck_jobs()  # a killed runner leaves status=running forever — heal before reading statuses
    now = time.time()
    for job_dir in sorted(JOBS_DIR.iterdir()):
        if not job_dir.is_dir() or not (job_dir / "spec.json").exists():
            continue
        status = _job_read(job_dir / "status")
        notified = job_dir / "notified"

        if notified.exists():
            # Two-phase marker, mirroring the Matrix poller. "delivering:<ts>" means CLAIMED but not
            # yet delivered: it is written before the wake report and replaced by the final timestamp
            # only once something actually reached the owner. Before this, the final marker was
            # written UP FRONT, so a bot restart (or a lead-in send failure) anywhere inside a
            # multi-minute wake report lost that report permanently — no retry, and the whole job dir
            # deleted three days later.
            marker = _job_read(notified)
            if marker.startswith("delivering:"):
                try:
                    stale = (now - notified.stat().st_mtime) > JOBS_DELIVER_RETRY_SEC
                except OSError:
                    stale = False
                if not stale:
                    continue  # a delivery is in flight (this process blocks here) — leave it alone
                logger.warning(f"job {job_dir.name}: report never completed → retrying delivery")
                # fall through and deliver again
            else:
                # already delivered — prune if it has aged out. Never prune a "delivering:" dir:
                # that would throw away a report that is still owed.
                try:
                    if (now - notified.stat().st_mtime) > JOBS_PRUNE_DAYS * 86400:
                        shutil.rmtree(job_dir, ignore_errors=True)
                except OSError:
                    pass
                continue

        if status not in ("done", "failed", "cancelled"):
            continue

        try:
            spec = json.loads((job_dir / "spec.json").read_text())
        except (OSError, json.JSONDecodeError):
            spec = {}
        # A job launched from a Matrix room reports back THERE (the bridge's own poller delivers it).
        # Leave it untouched — don't mark notified — so the Matrix side can pick it up.
        _reply_to = spec.get("reply_to") or {}
        if _reply_to.get("door") == "matrix":
            continue
        # Same partitioning between the Telegram bots: several instances share one owner uid and
        # one jobs dir, so without this the first poller to tick delivers everybody's results into
        # its own chat. Each bot takes only what it launched; specs older than the key are the
        # original instance's.
        if _reply_to.get("instance", PRIVILEGED_INSTANCE) != INSTANCE_NAME:
            continue
        owner = spec.get("owner_uid")
        if owner not in ALLOWED_USERS:
            # never message a non-allowed chat; mark handled so we don't rescan forever
            logger.warning(f"job {job_dir.name}: owner {owner} not in ALLOWED_USERS — skip notify")
            notified.write_text("skipped-owner")
            continue

        if status == "cancelled":
            # A cancel is always deliberate — the user (or I) stopped it on purpose. A full reasoning
            # wake-report on an intentional stop is pure waste; one line is the honest amount.
            try:
                await bot.send_message(
                    owner, f"⏹ Фоновая задача «{spec.get('label', 'job')}» отменена.\n"
                           f"{_job_read(job_dir / 'result.txt')[-500:]}", parse_mode=None)
            except Exception as e:
                logger.warning(f"job {job_dir.name}: cancel notice failed, will retry: {e}")
                continue
            notified.write_text(time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            continue

        # A QUIET job (registry `"quiet": true` → job_ctl --quiet-on-success) reports only a failure.
        # A clean finish is marked delivered and nothing is sent — no wake report, no follow-up — so
        # it ages out like any delivered job. Owner, 09.12.2026: after_footer.sh's report used to
        # land after the РЕР message and broke «the file comes last». `failed` (incl. reaped) falls
        # through to the normal path below.
        if status == "done" and spec.get("quiet_on_success"):
            notified.write_text(f"quiet-ok:{time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
            logger.info(f"job {job_dir.name}: done, quiet on success — nothing sent")
            continue

        if spec.get("wake"):
            # Phase 1: CLAIM the job (so a crash mid-wake cannot double-report) without declaring it
            # delivered. Phase 2 (the final timestamp) is written only after something actually
            # landed in the owner's chat; anything else leaves "delivering:" for the retry above.
            notified.write_text(f"delivering:{time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
            ok = await _wake_and_report(bot, job_dir, spec, status)
            if not ok:
                try:
                    await bot.send_message(owner, _job_dump_text(job_dir, spec, status), parse_mode=None)
                except Exception as e:
                    logger.warning(f"job {job_dir.name}: fallback dump failed, will retry: {e}")
                    continue  # marker stays "delivering:" → retried, not lost
            notified.write_text(time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            logger.info(f"job {job_dir.name}: wake-report done (ok={ok}) owner={owner}")
            # Only AFTER the job is marked delivered. A follow-up is a convenience; if it crashes or
            # the bot restarts mid-way, the report itself must still count as delivered rather than
            # be re-sent on the next tick.
            if status in FOLLOWUP_STATUSES:
                await _followup_turn(bot, spec)
            continue

        # v0: plain raw-dump notification, retry-safe (notified written only after a good send)
        try:
            # parse_mode=None: raw job output is untrusted — never let it be parsed as HTML.
            await bot.send_message(owner, _job_dump_text(job_dir, spec, status), parse_mode=None)
        except Exception as e:
            logger.warning(f"job {job_dir.name}: notify send failed, will retry: {e}")
            continue
        notified.write_text(time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        logger.info(f"job {job_dir.name}: notified owner {owner} (status={status})")
        # The follow-up belongs here too, not only after a wake report. job_ctl attaches a followup
        # to EVERY job it launches (its own default chain), so a job without `wake` was carrying the
        # text and silently never firing it — the owner got "задача завершена, вот файл" and then
        # silence until he asked what was in it. That is exactly the case this feature exists for,
        # and the plain dump needs it MORE than the wake report does: the dump is raw stdout with no
        # one to say what it means. Same guards as the wake branch — only after the notification is
        # marked delivered, so a crash here can never re-send the report.
        if status in FOLLOWUP_STATUSES:
            await _followup_turn(bot, spec)


async def poll_jobs_loop(bot: Bot) -> None:
    """Periodic tick: every instance delivers the jobs in ITS OWN JOBS_DIR.

    This used to be main-only, which combined with a shared jobs directory would have delivered a
    secondary instance's job into krevetka's chat. Both halves are now per-instance (JOBS_DIR here
    and in job_ctl.py both hang off DATA_DIR), so an instance can only ever see, poll and report its
    own jobs — no crossing of chats, bots or doors.
    """
    while True:
        try:
            await _notify_finished_jobs(bot)
        except Exception as e:
            logger.warning(f"jobs poll error: {e}")
        await asyncio.sleep(JOBS_POLL_INTERVAL)


async def main():
    if not BOT_TOKEN:
        print("ERROR: Set TELEGRAM_BOT_TOKEN in .env")
        return

    validate_startup = "--validate-startup" in os.sys.argv
    # Group restart (restart_when_idle.sh) asks every bot to start without its own «запущен» message
    # and sends ONE summary into the main bot's chat instead (owner, 10.12.2026: seven bots, seven
    # identical messages). Popped at once so it never leaks into a turn's children: a restart that
    # turn starts later must announce itself normally. A bot started any other way (crash recovery
    # by cron, instance.sh by hand, a server boot) still announces itself - that is the only sign a
    # lone bot came back.
    quiet_start = os.environ.pop("KREVETKA_QUIET_START", "") == "1"

    # Write own PID file — reliable even when run.sh gets killed mid-restart
    pid_file = DATA_DIR / "lil_worker.pid"
    if validate_startup:
        # The dry-run (validate.sh --deep) runs NEXT TO the live bot, in the same DATA_DIR. It used
        # to overwrite the live bot's pid file, heartbeat and runtime state and then DELETE the pid
        # file on exit; within 5 min the cron supervisor saw no pid file, judged the live bot dead
        # and restarted it (25.11.2026: «бот запущен» out of nowhere after a validation). A dry-run
        # now keeps all three of its files in a private temp dir and never touches the live ones.
        global STATE_FILE, HEARTBEAT_FILE
        import tempfile
        _vdir = Path(tempfile.mkdtemp(prefix="krevetka-validate-"))
        pid_file, STATE_FILE, HEARTBEAT_FILE = (_vdir / "lil_worker.pid", _vdir / "bot_runtime_state.json",
                                                _vdir / "bot_heartbeat")
    pid_file.write_text(str(os.getpid()))
    # Stamp the liveness file immediately (before any slow startup work) so a stale file from a
    # previous run can't make the health check false-report the fresh process as unhealthy.
    _write_heartbeat_file()
    runtime_state = _default_runtime_state()
    runtime_state["validate_startup"] = validate_startup
    write_runtime_state(runtime_state)

    print(f"Starting lil_worker bot (model: {CLAUDE_MODEL}, streaming: ON)...")
    print(f"Allowed users: {ALLOWED_USERS or 'Everyone (WARNING: set ALLOWED_USERS!)'}")

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    # The watch instance gets a button UI (menu + the verdict buttons under a finding). Included
    # BEFORE the main router so /start and the callbacks are handled there instead of being sent to
    # the model; on every other instance the module is never imported, so it cannot affect them.
    # Failure here must not cost the bot its normal handlers — it degrades to a chat-only watch bot.
    if INSTANCE_NAME == "watch":
        try:
            from watch_ui import router as watch_router
            dp.include_router(watch_router)
            print("watch UI: loaded")
        except Exception as e:                          # noqa: BLE001
            logger.error(f"watch UI not loaded: {e!r}")
    dp.include_router(router)

    print("Bot running. Send a message on Telegram.")
    update_runtime_state(runtime_state, phase="startup_ready")

    # The command menu (the «/» button next to the input field), set on every start so each door
    # carries the same list. Not on `watch`: its buttons live in watch_ui. Never fatal.
    if not validate_startup and INSTANCE_NAME != "watch":
        try:
            from aiogram.types import BotCommand
            # /report first and a dead separator under it, so a sleepy thumb aiming at /report
            # cannot land on /stop (owner, 09.12.2026). Only where the report lives.
            top = ([BotCommand(command="report", description="Отчёт на сегодня - дата, проверка, запуск"),
                    BotCommand(command="_", description="──────────")]
                   if INSTANCE_NAME in REPORT_INSTANCES else [])
            await bot.set_my_commands(top + [
                BotCommand(command="stop", description="Остановить текущий ход (долгие задачи не трогает)"),
                BotCommand(command="status", description="Модель и состояние бота"),
                BotCommand(command="new", description="Новый разговор - забыть контекст этого чата"),
                BotCommand(command="auth", description="Подписка или API-ключ"),
            ])
        except Exception as e:
            logger.warning(f"set_my_commands failed: {type(e).__name__}: {e}")

    runtime_ok = ensure_local_runtime()
    if not runtime_ok:
        logger.warning("Local runtime did not become healthy during startup")

    if validate_startup:
        print("Validation startup path completed without live Telegram polling.")
        update_runtime_state(runtime_state, phase="validate_startup_ok")
        pid_file.unlink(missing_ok=True)
        return

    # Notify users that the bot has started (confirms restart completed successfully)
    # Check for restart reason file — Claude writes it before calling run.sh restart
    restart_reason_file = DATA_DIR / "restart_reason.txt"
    startup_msg = "✅ Бот запущен."
    if restart_reason_file.exists():
        try:
            reason = restart_reason_file.read_text().strip()
            if reason:
                report_hash = _restart_report_hash(reason)
                last_hash = LAST_RESTART_REPORT_HASH_FILE.read_text().strip() if LAST_RESTART_REPORT_HASH_FILE.exists() else ""
                if report_hash == last_hash:
                    startup_msg = "✅ Служебный рестарт прошёл."
                else:
                    startup_msg = _format_restart_startup_message(reason)
                    LAST_RESTART_REPORT_HASH_FILE.write_text(report_hash)
            restart_reason_file.unlink()
        except Exception:
            pass
    if quiet_start:
        logger.info("startup notification skipped: group restart, restart_when_idle.sh sends the summary")
    for uid in ([] if quiet_start else ALLOWED_USERS):
        try:
            # parse_mode=None: this text is whatever I wrote into restart_reason.txt, and I write it
            # as plain prose. The Bot's default is HTML, so one file path with `<n>` in it made
            # Telegram reject the whole message as an unsupported start tag — and the except below
            # ate it, so the ONE message that confirms a restart worked vanished with no trace
            # (2026-08-31: the twin restart looked like a bot that never came back).
            await bot.send_message(uid, startup_msg, parse_mode=None)
        except Exception as e:
            # Still never fatal — a failed notification must not stop the bot from starting — but it
            # is logged now. A silent pass here is indistinguishable from a dead bot.
            logger.warning(f"startup notification to {uid} failed: {type(e).__name__}: {e}")
    # Proof for restart_when_idle.sh that THIS start got as far as Telegram (a live pid alone only
    # proves python imported). A quiet start has sent nothing, so it asks Telegram who it is first.
    try:
        if quiet_start:
            await bot.get_me()
        (DATA_DIR / "startup_ok").write_text(f"{os.getpid()} {int(time.time())}\n")
    except Exception as e:
        logger.warning(f"startup_ok not written: {type(e).__name__}: {e}")

    # PRIMARY liveness: load-immune OS-thread heartbeat (stamps HEARTBEAT_FILE). Started before the
    # first heavy work and kept alive for the whole run; run.sh trusts this for "process alive".
    _write_heartbeat_file()
    hb_stop = threading.Event()
    hb_thread = threading.Thread(target=_heartbeat_thread_loop, args=(hb_stop,), daemon=True)
    hb_thread.start()

    # SECONDARY: async loop_at — proves the event loop itself is turning. run.sh uses this only as a
    # deadlock signal with a generous window, so a busy loop never triggers a restart, but a truly
    # wedged loop eventually does.
    async def loop_heartbeat():
        while True:
            update_runtime_state(runtime_state, phase="polling", loop_at=time.time())
            await asyncio.sleep(5)

    hb_task = asyncio.create_task(loop_heartbeat())
    jobs_task = asyncio.create_task(poll_jobs_loop(bot))
    try:
        update_runtime_state(runtime_state, phase="polling", loop_at=time.time())
        await dp.start_polling(bot)
    except Exception as e:
        update_runtime_state(runtime_state, phase="failed", last_error=str(e))
        raise
    finally:
        hb_stop.set()
        hb_task.cancel()
        jobs_task.cancel()
        update_runtime_state(runtime_state, phase="stopped")
        # Only remove the pid file if it STILL points to us. During a restart a newer bot may have
        # already claimed it; deleting it then would blank the live bot's pid and false-UNHEALTHY it
        # (the observed race). Guard the unlink so the old bot never clobbers the new bot's pid file.
        try:
            if pid_file.read_text().strip() == str(os.getpid()):
                pid_file.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
