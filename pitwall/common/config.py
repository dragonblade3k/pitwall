"""Runtime configuration, read once from the environment."""
import os
import re


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


ROLE = _env("PITWALL_ROLE", "strategist")  # strategist | telemetry | rules

# LLM (NVIDIA NIM, OpenAI compatible)
NIM_BASE_URL = _env("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
NVIDIA_API_KEY = _env("NVIDIA_API_KEY")
LLM_MODEL = _env("LLM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
LLM_FALLBACK_MODEL = _env("LLM_FALLBACK_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
LLM_TIMEOUT = float(_env("LLM_TIMEOUT", "90"))
# Nemotron models think by default and can spend the whole token budget on hidden reasoning.
LLM_REASONING_EFFORT = _env("LLM_REASONING_EFFORT", "none")

# A2A peers (strategist calls these) and the shared bearer token every agent requires
TELEMETRY_URL = _env("TELEMETRY_URL", "http://127.0.0.1:8101")
RULES_URL = _env("RULES_URL", "http://127.0.0.1:8102")
PUBLIC_URL = _env("PUBLIC_URL")  # this service's own base URL, advertised in its agent card
A2A_TOKEN = _env("A2A_TOKEN")

# Data
OPENF1_BASE = "https://api.openf1.org/v1"
CACHE_DIR = _env("PITWALL_CACHE_DIR", os.path.join(os.path.dirname(__file__), "..", "..", "data", "openf1_cache"))

# Persistence: "firestore" in the cloud, "local" (JSON file) for tests and offline runs
STORE_BACKEND = _env("STORE_BACKEND", "local")
LOCAL_STORE_PATH = _env("LOCAL_STORE_PATH", os.path.join(os.path.dirname(__file__), "..", "..", "data", "local_store.json"))
GCP_PROJECT = _env("GOOGLE_CLOUD_PROJECT")

# Web UI and publishing
UI_PASSWORD = _env("UI_PASSWORD")          # race control (admin) login, also used by the evaluation harness
# Team accounts: JSON {"Ferrari": "<password>", ...} from Secret Manager. Each team signs in to its own pit wall.
try:
    import json as _json
    TEAM_PASSWORDS = {k: v for k, v in _json.loads(_env("TEAM_PASSWORDS") or "{}").items() if v}
except ValueError:
    TEAM_PASSWORDS = {}
TEAM_ACCOUNTS = [t for t in _env("TEAM_ACCOUNTS", "Red Bull Racing;Ferrari;Mercedes;McLaren;Aston Martin;Alpine;Williams;"
                                                  "RB;Kick Sauber;Haas F1 Team").split(";") if t]
# Alternative to a JSON of passwords: one secret suffix; each team's password is its name (lower case, letters
# and digits only) followed by the suffix. The suffix itself only ever lives in Secret Manager.
TEAM_PASSWORD_SUFFIX = _env("TEAM_PASSWORD_SUFFIX")
if not TEAM_PASSWORDS and TEAM_PASSWORD_SUFFIX:
    TEAM_PASSWORDS = {t: re.sub(r"[^a-z0-9]", "", t.lower()) + TEAM_PASSWORD_SUFFIX for t in TEAM_ACCOUNTS}
TELEGRAM_ENGINEER_TEAM = _env("TELEGRAM_ENGINEER_TEAM", "Ferrari")   # the team whose race engineer groups exist
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ALLOWLIST = [c for c in re.split(r"[;,]", _env("TELEGRAM_CHAT_ALLOWLIST")) if c]
# One channel per race engineer: car 1 (lower race number of the team in that race), then car 2.
TELEGRAM_ENGINEER_CHATS = [c for c in re.split(r"[;,]", _env("TELEGRAM_ENGINEER_CHATS")) if c]
APPROVAL_SECRET = _env("APPROVAL_SECRET", A2A_TOKEN or "dev-only-secret")

# Guardrail limits
MAX_RUNS_PER_HOUR = int(_env("MAX_RUNS_PER_HOUR", "20"))
# Public demo: anyone can open a guest pit wall. Guests never publish to Telegram, their data expires,
# and their full AI calls are capped per guest and across all guests per day (the only part that uses LLM quota).
GUEST_MODE = _env("GUEST_MODE", "1") == "1"
GUEST_RUNS_PER_HOUR = int(_env("GUEST_RUNS_PER_HOUR", "5"))
GUEST_RUNS_PER_DAY = int(_env("GUEST_RUNS_PER_DAY", "50"))
GUEST_TTL_DAYS = int(_env("GUEST_TTL_DAYS", "2"))
SHOWCASE_URL = _env("SHOWCASE_URL", "https://dragonblade3k.github.io/pitwall/")
MAX_PLAN_ITERATIONS = int(_env("MAX_PLAN_ITERATIONS", "3"))
MAX_RAG_ROUNDS = int(_env("MAX_RAG_ROUNDS", "3"))
