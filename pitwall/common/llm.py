"""LLM access through NVIDIA NIM with per-run token accounting.

Every call records model, prompt/completion tokens and latency into the
active run's usage ledger (a contextvar), which the evaluation harness and the
cost analysis read.
"""
from __future__ import annotations

import contextvars
import json
import re
import time
from dataclasses import dataclass, field

from openai import OpenAI

from . import config


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_seconds: float = 0.0
    by_model: dict = field(default_factory=dict)

    def add(self, model: str, p: int, c: int, secs: float) -> None:
        self.calls += 1
        self.prompt_tokens += p
        self.completion_tokens += c
        self.llm_seconds += secs
        m = self.by_model.setdefault(model, {"calls": 0, "prompt": 0, "completion": 0})
        m["calls"] += 1
        m["prompt"] += p
        m["completion"] += c

    def merge(self, other: dict) -> None:
        """Fold in a usage report from another agent (received over A2A)."""
        for model, m in (other or {}).get("by_model", {}).items():
            self.add(model, int(m.get("prompt", 0)), int(m.get("completion", 0)), 0.0)
            self.calls += int(m.get("calls", 1)) - 1
            self.by_model[model]["calls"] += int(m.get("calls", 1)) - 1
        self.llm_seconds += float((other or {}).get("llm_seconds", 0))

    def as_dict(self) -> dict:
        return {"calls": self.calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "llm_seconds": round(self.llm_seconds, 2), "by_model": self.by_model}


_usage: contextvars.ContextVar[Usage | None] = contextvars.ContextVar("pitwall_usage", default=None)


def start_usage() -> Usage:
    u = Usage()
    _usage.set(u)
    return u


def current_usage() -> Usage | None:
    return _usage.get()


_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        if not config.NVIDIA_API_KEY:
            raise RuntimeError("NVIDIA_API_KEY is not set")
        _client = OpenAI(base_url=config.NIM_BASE_URL, api_key=config.NVIDIA_API_KEY,
                         timeout=config.LLM_TIMEOUT, max_retries=1)
    return _client


class LLMError(RuntimeError):
    pass


def chat(messages: list[dict], *, max_tokens: int = 1200, temperature: float = 0.2,
         model: str | None = None) -> str:
    """One chat completion. Falls back to the alternate NIM model on failure."""
    models = [model or config.LLM_MODEL]
    if config.LLM_FALLBACK_MODEL and config.LLM_FALLBACK_MODEL not in models:
        models.append(config.LLM_FALLBACK_MODEL)
    last_err: Exception | None = None
    for m in models:
        t0 = time.time()
        try:
            r = _get_client().chat.completions.create(
                model=m, messages=messages, max_tokens=max_tokens, temperature=temperature,
                reasoning_effort=config.LLM_REASONING_EFFORT)
            text = (r.choices[0].message.content or "").strip()
            u = current_usage()
            if u is not None and r.usage is not None:
                u.add(m, r.usage.prompt_tokens or 0, r.usage.completion_tokens or 0, time.time() - t0)
            # Reasoning models sometimes wrap output in <think> blocks; drop them.
            text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
            if text:
                return text
            last_err = LLMError(f"empty completion from {m}")
        except Exception as e:  # noqa: BLE001 - try the fallback model
            last_err = e
    raise LLMError(str(last_err))


def extract_json(text: str):
    """Parse the first JSON object or array in a model reply."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError("no JSON object in model reply")


def chat_json(messages: list[dict], **kw):
    """Chat and parse JSON; one repair retry if the reply is not valid JSON."""
    reply = chat(messages, **kw)
    try:
        return extract_json(reply)
    except LLMError:
        repair = messages + [{"role": "assistant", "content": reply},
                             {"role": "user", "content": "Reply again with only the JSON, no prose."}]
        return extract_json(chat(repair, **kw))
