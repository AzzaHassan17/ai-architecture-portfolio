"""LLM Gateway: the only place that talks to model providers.

    gateway.generate(purpose, messages, tools=None, budget=None) -> GenerateResult(text, provider, model, usage)

The caller names a *purpose* ("answer", "summary", "judge") and never a vendor.
The gateway:
  * redacts PII from every message again at the boundary (defence in depth),
  * maps the purpose to a pinned model per provider (judge models are pinned separately),
  * enforces a token budget per request and a daily cap per tenant (customer),
  * retries a provider once, then fails over to the next one,
  * logs every call (provider, model, latency, tokens).
`tools` is passed through to OpenAI-compatible providers (Groq), which is the hook
for Round 2 agents. Standard library only (urllib).
"""
import json
import os
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field

from . import config, guardrails


class NoProviderAvailable(RuntimeError):
    pass


class BudgetExceeded(NoProviderAvailable):
    pass


@dataclass
class GenerateResult:
    text: str
    provider: str
    model: str
    usage: dict = field(default_factory=dict)


def _post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=config.LLM_TIMEOUT_S) as r:
        return json.loads(r.read())


def _groq(model, messages, budget, tools):
    body = {"model": model, "messages": messages, "max_tokens": budget["max_tokens"],
            "temperature": budget["temperature"]}
    if tools:
        body["tools"] = tools
    msg = _post("https://api.groq.com/openai/v1/chat/completions", body,
                {"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"})["choices"][0]["message"]
    return msg.get("content") or json.dumps(msg.get("tool_calls", []))


def _gemini(model, messages, budget, tools):
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in messages if m["role"] != "system"]
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
           f"?key={os.environ['GEMINI_API_KEY']}")
    out = _post(url, {"contents": contents, "systemInstruction": {"parts": [{"text": system}]},
                      "generationConfig": {"temperature": budget["temperature"],
                                           "maxOutputTokens": budget["max_tokens"]}})
    return out["candidates"][0]["content"]["parts"][0]["text"]


def _ollama(model, messages, budget, tools):
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    out = _post(f"{host}/api/chat", {"model": model, "messages": messages, "stream": False,
                                     "options": {"temperature": budget["temperature"],
                                                 "num_predict": budget["max_tokens"]}})
    return out["message"]["content"]


PROVIDERS = {"groq": _groq, "gemini": _gemini, "ollama": _ollama}


def _ollama_up():
    try:
        urllib.request.urlopen(os.getenv("OLLAMA_HOST", "http://localhost:11434") + "/api/tags", timeout=1)
        return True
    except (urllib.error.URLError, OSError):
        return False


def _tokens(text):
    return int(len(text.split()) * 1.3) + 1


class LLMGateway:
    def __init__(self, simulate_outage=False):
        forced = os.getenv("LLM_PROVIDER")            # groq | gemini | ollama | offline
        if forced:
            chain = [] if forced == "offline" else [forced]
        else:
            chain = [p for p, ok in (("groq", os.getenv("GROQ_API_KEY")), ("gemini", os.getenv("GEMINI_API_KEY")),
                                     ("ollama", _ollama_up())) if ok]
        self.chain = [] if simulate_outage else chain
        self.spent = defaultdict(int)                 # tokens per tenant (resets daily in production)
        self.log = []

    @property
    def available(self):
        return bool(self.chain)

    def generate(self, purpose, messages, tools=None, budget=None, tenant="default", avoid_family=None):
        budget = {"max_tokens": 350, "temperature": 0.1, **(budget or {})}
        messages = [{**m, "content": guardrails.redact(m["content"])[0]} for m in messages]
        prompt_tokens = sum(_tokens(m["content"]) for m in messages)
        if self.spent[tenant] + prompt_tokens + budget["max_tokens"] > config.DAILY_TOKEN_CAP:
            raise BudgetExceeded(f"daily token cap reached for {tenant}")

        models = config.JUDGE_MODELS if purpose == "judge" else config.MODELS
        chain = [p for p in self.chain if config.model_family(models[p]) != avoid_family]
        for provider in chain:
            for attempt in (1, 2):                    # retry once, then fail over to the next provider
                t0 = time.perf_counter()
                try:
                    text = PROVIDERS[provider](models[provider], messages, budget, tools).strip()
                except Exception as e:  # network error, rate limit, bad key
                    self.log.append({"purpose": purpose, "provider": provider, "attempt": attempt, "ok": False,
                                     "error": str(e)[:120]})
                    continue
                usage = {"prompt_tokens": prompt_tokens, "completion_tokens": _tokens(text)}
                self.spent[tenant] += sum(usage.values())
                self.log.append({"purpose": purpose, "provider": provider, "model": models[provider],
                                 "ms": round((time.perf_counter() - t0) * 1000), "ok": True, **usage})
                return GenerateResult(text, provider, models[provider], usage)
        raise NoProviderAvailable(f"no LLM provider reachable for '{purpose}'")
