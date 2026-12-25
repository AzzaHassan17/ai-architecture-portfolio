"""Settings for the PoC. Everything that changes model behaviour is pinned here,
so a change shows up in code review instead of happening silently."""
import os
from datetime import date
from pathlib import Path

POC_DIR = Path(__file__).resolve().parent.parent
POLICY_DIR = POC_DIR / "data" / "policies"
ORDERS_FILE = POC_DIR / "data" / "orders.json"
STATE_DIR = POC_DIR / ".state"
INDEX_FILE = STATE_DIR / "index.json"
DB_FILE = STATE_DIR / "assistant.db"

# Pinned versions. Bumping EMBEDDER forces a full re-index (see ingest.py).
EMBEDDER = "char-trigram-tfidf@1"   # stand-in for a multilingual embedding model
CHUNKER = "heading-aware@2"
PROMPT_VERSION = "refund-assistant-prompt@3"

# Generator models per provider. Overridable, but the default is a fixed model name.
MODELS = {
    "groq": os.getenv("GROQ_MODEL", "llama-3.1-8b-instant"),
    "gemini": os.getenv("GEMINI_MODEL", "gemini-2.0-flash"),
    "ollama": os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
}

# Judge models are pinned separately. The judge must come from a different model family than
# the generator (Groq and Ollama both default to Llama, so a Llama judge would be rejected).
JUDGE_MODELS = {
    "gemini": os.getenv("JUDGE_GEMINI_MODEL", "gemini-2.0-flash"),
    "groq": os.getenv("JUDGE_GROQ_MODEL", "llama-3.3-70b-versatile"),
    "ollama": os.getenv("JUDGE_OLLAMA_MODEL", "qwen2.5:7b"),
}


def model_family(model):
    """'llama-3.1-8b-instant' -> 'llama', 'gemini-2.0-flash' -> 'gemini', 'qwen2.5:7b' -> 'qwen'."""
    import re
    return re.match(r"[a-z]+", model.split("/")[-1].lower()).group(0)


# Frozen clock so refund-window answers (and the evals) stay reproducible.
TODAY = date.fromisoformat(os.getenv("POC_TODAY", "2026-12-25"))

# Retrieval and memory knobs
TOP_K = 4
# Relevance gate: below both thresholds we say the policies don't cover the question.
MIN_BM25 = 3.0         # only matters for questions with no topic hint
MIN_COSINE = 0.25
RECENT_TURNS = 4            # kept word for word; older turns are folded into a summary
COMPACT_AFTER_TOKENS = 600  # older history is summarised once it passes this size (keeps history under ~900)
LLM_TIMEOUT_S = 20
TOOL_TIMEOUT_MS = 300       # tool calls slower than this count as failed
DAILY_TOKEN_CAP = 200_000   # per customer per day, enforced in the LLM Gateway
