"""
MultiAgency Task-Routing Bot — configuration.

Everything an operator might want to change lives here or in the .env file.
Nothing secret is hardcoded: the bot token and admin IDs come from the
environment (see .env.example).
"""

import os

from dotenv import load_dotenv

load_dotenv()  # reads .env from the project root if present

# --- Required: the bot token from @BotFather -------------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

# --- Required: Telegram user IDs of admins, comma-separated ----------------
# e.g.  ADMIN_IDS=123456789,987654321
ADMIN_IDS: set[int] = {
    int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x
}

# --- SQLite database file ---------------------------------------------------
DB_PATH = os.environ.get("DB_PATH", "multiagency.db")

# --- Conversation-state file (keeps in-progress flows across restarts) ------
STATE_PATH = os.environ.get("STATE_PATH", "bot_state.pickle")

# --- Contributor roles ------------------------------------------------------
# key  -> stored in the database and used in callback data (keep short, no ":")
# label -> what contributors see on buttons and in messages
# You can add/remove roles here freely; existing profiles keep working.
ROLES: dict[str, str] = {
    "video": "🎬 Video editing",
    "writing": "✍️ Writing",
    "design": "🎨 Design",
    "amplify": "📣 Post-making / Amplification",
    "research": "🔎 Research",
    "community": "🤝 Community",
}

# Role that receives amplification hand-offs when an admin routes an
# accepted piece onward. Must be a key in ROLES.
AMPLIFY_ROLE = os.environ.get("AMPLIFY_ROLE", "amplify")

# --- Contributor tiers -------------------------------------------------------
# Contributors climb tiers by getting work accepted. TIERS[n] = (name, minimum
# accepted tasks to reach it). Order low → high; the first entry must need 0.
# Tasks can require a minimum tier; admins toggle the whole system at runtime
# with /tiers on|off (the switch is stored in the database).
TIERS: list[tuple[str, int]] = [
    ("🌱 New", 0),
    ("⭐ Proven", int(os.environ.get("TIER_PROVEN_AT", "3"))),
    ("🏆 Core", int(os.environ.get("TIER_CORE_AT", "10"))),
]

# Whether the tier system starts enabled on a fresh database
# (afterwards the /tiers command controls it).
TIERS_DEFAULT_ON = os.environ.get("TIERS_DEFAULT_ON", "true").lower() == "true"


# --- Agentic layer (NEAR AI Cloud + Claude) ---------------------------------
# The agent watches the coordination group, reasons (via Claude, hosted on
# NEAR AI Cloud) about what work is worth doing, and drafts structured tasks
# for an admin to approve. Everything here is optional: with no API key the
# bot runs exactly as before, minus the agent.

# NEAR AI Cloud API key. Leave blank to disable the agent entirely.
NEAR_AI_API_KEY = os.environ.get("NEAR_AI_API_KEY", "").strip()

# NEAR AI Cloud is OpenAI-compatible. Override if the endpoint changes.
NEAR_AI_BASE_URL = os.environ.get(
    "NEAR_AI_BASE_URL", "https://cloud-api.near.ai/v1"
).rstrip("/")

# The Claude model NEAR AI Cloud exposes for the agent's reasoning.
NEAR_AI_MODEL = os.environ.get("NEAR_AI_MODEL", "anthropic/claude-sonnet-4-5").strip()

# The coordination group the agent watches (a negative chat id, e.g.
# -1001234567890). Get it by adding the bot to the group and checking the
# logs, or forward a group message to @userinfobot. Without it the agent
# still handles /draft on demand but won't observe on its own.
_coord = os.environ.get("COORD_GROUP_ID", "").strip()
COORD_GROUP_ID = int(_coord) if _coord.lstrip("-").isdigit() else None

# How the observer paces itself:
#   after this many fresh group messages, it considers whether a task is due…
AGENT_OBSERVE_EVERY = int(os.environ.get("AGENT_OBSERVE_EVERY", "12"))
#   …but never proposes more often than this (minutes) — keeps it non-spammy.
AGENT_MIN_INTERVAL_MIN = int(os.environ.get("AGENT_MIN_INTERVAL_MIN", "45"))


def agent_enabled() -> bool:
    """The agent's reasoning is available only when a key is configured."""
    return bool(NEAR_AI_API_KEY)


def tier_for(accepted_count: int) -> int:
    """Tier index a contributor with this many accepted tasks sits at."""
    tier = 0
    for i, (_name, needed) in enumerate(TIERS):
        if accepted_count >= needed:
            tier = i
    return tier


def validate() -> None:
    """Fail fast with a clear message if the environment is incomplete."""
    problems = []
    if not BOT_TOKEN:
        problems.append("BOT_TOKEN is not set (get one from @BotFather).")
    if not ADMIN_IDS:
        problems.append("ADMIN_IDS is not set (comma-separated Telegram user IDs).")
    if AMPLIFY_ROLE not in ROLES:
        problems.append(f"AMPLIFY_ROLE '{AMPLIFY_ROLE}' is not a key in ROLES.")
    if problems:
        raise SystemExit(
            "Configuration error:\n  - " + "\n  - ".join(problems)
            + "\nSee .env.example and the README."
        )
