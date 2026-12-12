"""Central configuration: taxonomy, queues, routing map and escalation thresholds.

Everything a business owner might want to tune lives here, not inside prompts
or pipeline code, so that changing a rule never requires touching the LLM layer.
"""
import os
from pathlib import Path


def _load_dotenv(path=".env"):
    """Load KEY=VALUE lines from .env before any setting below is read."""
    p = Path(path)
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# --- LLM -------------------------------------------------------------------
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
LLM_API_KEY_ENVS = ("LLM_API_KEY", "GROQ_API_KEY", "GITHUB_TOKEN")  # first one set wins
# Backup models tried in order when the main one is rate-limited or unavailable
# (free tiers are shared and often congested). Comma-separated; override in .env.
LLM_FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "LLM_FALLBACK_MODELS",
    "meta/muse-ember-1.1:free,nvidia/nemotron-3.5-super-vl:free,google/gemma-4-26b-a4b-it:free",
).split(",") if m.strip()]
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0"))
GITHUB_MODELS_FALLBACK_URL = "https://models.inference.ai.azure.com"
LLM_TIMEOUT_S = 60
LLM_MAX_RETRIES = 3

# --- Taxonomy --------------------------------------------------------------
CATEGORIES = [
    "Bug Report",
    "Feature Request",
    "Billing Issue",
    "Technical Question",
    "Incident/Outage",
]
PRIORITIES = ["Low", "Medium", "High"]
URGENCY_LEVELS = ["Low", "Medium", "High", "Critical"]

# --- Queues & routing --------------------------------------------------------
QUEUE_ENGINEERING = "Engineering"
QUEUE_PRODUCT = "Product"
QUEUE_BILLING = "Billing"
QUEUE_SUPPORT = "Technical Support"
QUEUE_ESCALATION = "Human Review (Escalation)"

ROUTING_MAP = {
    "Bug Report": QUEUE_ENGINEERING,
    "Incident/Outage": QUEUE_ENGINEERING,  # on-call; always escalated as well
    "Feature Request": QUEUE_PRODUCT,
    "Billing Issue": QUEUE_BILLING,
    "Technical Question": QUEUE_SUPPORT,
}

# --- Escalation --------------------------------------------------------------
CONFIDENCE_THRESHOLD = 0.70          # below this -> human review
BILLING_ESCALATION_AMOUNT = 500.0    # USD; see docs/architecture.md for definition
# "discrepancy": amount in dispute = highest amount - lowest amount mentioned
#                (e.g. charged $1,240 vs contract $980 -> $260 error)
# "max_amount":  amount in dispute = the largest amount mentioned (more conservative)
BILLING_ESCALATION_BASIS = os.getenv("BILLING_ESCALATION_BASIS", "discrepancy")
ALWAYS_ESCALATE_CATEGORIES = {"Incident/Outage"}

# Phrases that signal broad customer impact or risk. Matched case-insensitively
# on the raw message, independently of the LLM (defence in depth).
ESCALATION_PHRASES = [
    "outage",
    "down for all users",
    "multiple users affected",
    "everyone is affected",
    "data loss",
    "security breach",
    "breach",
    "legal action",
]
