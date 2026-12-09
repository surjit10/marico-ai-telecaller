"""Provider adapters behind a single interface: chat(system, messages, tools) -> LLMReply.

The provider is selected in .env (LLM_PROVIDER=groq|gemini|anthropic). The agent keeps history in one
OpenAI-style format; each adapter converts it on the way in and out:

  {"role": "user", "content": str}
  {"role": "assistant", "content": str | None, "tool_calls": [{"id", "name", "arguments": dict}],
   "_anthropic_content": [...]}            # raw Claude blocks, replayed unchanged (thinking blocks)
  {"role": "tool", "tool_call_id": str, "name": str, "content": str}
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from app import config


class LLMError(Exception):
    def __init__(self, kind: str, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind          # rate_limit | connection | auth | bad_request | other
        self.retry_after = retry_after    # seconds until a rate-limited model can be used again, if known


def retry_seconds(message: str) -> float | None:
    """Wait time in a provider's rate-limit message: Groq "try again in 1m2.5s" / "6.2s" / "450ms",
    Gemini "retryDelay": "23s"."""
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", message or "")
    if m:
        secs = float(m.group(2)) / (1000 if m.group(3) == "ms" else 1)
        return secs + 60 * int(m.group(1) or 0)
    m = re.search(r'"retryDelay":\s*"([\d.]+)s"', message or "")
    return float(m.group(1)) if m else None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMReply:
    text: str
    tool_calls: list[ToolCall]
    assistant_message: dict
    usage: dict = field(default_factory=dict)
    latency_ms: int = 0
    provider: str = ""
    model: str = ""


def _parse_args(raw: str | dict | None) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {"__invalid_json__": raw}


# --------------------------------------------------------------------------- Groq (free tier)
class GroqLLM:
    provider = "groq"

    def __init__(self, model: str | None = None, api_key: str | None = None, key_no: int = 1):
        key = api_key or config.GROQ_API_KEY
        if not key:
            raise LLMError("auth", "GROQ_API_KEY is not set. Create a free key at console.groq.com and put it in .env")
        from groq import Groq
        # max_retries=0: on a rate limit the agent moves to the next model instead of waiting in the SDK
        self.client = Groq(api_key=key, max_retries=0, timeout=30)
        self.model = model or config.DEFAULT_MODELS["groq"]
        self.key_no = key_no                # which Groq key (for logs); each key has its own rate limits
        if key_no > 1:
            self.provider = f"groq#{key_no}"

    def _model_extras(self) -> dict:
        if "gpt-oss" in self.model:
            return {"reasoning_effort": config.LLM_EFFORT, "include_reasoning": False}
        if "qwen" in self.model:
            return {"reasoning_format": "hidden"}
        return {}

    @staticmethod
    def _to_openai(system: str, messages: list[dict]) -> list[dict]:
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("_openai_tool_calls"):      # replay provider-native calls unchanged (Gemini signatures)
                    msg["tool_calls"] = m["_openai_tool_calls"]
                elif m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": tc["id"], "type": "function",
                                          "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}
                                         for tc in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def chat(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        import groq
        payload = {
            "model": self.model,
            "messages": self._to_openai(system, messages),
            "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["parameters"]}} for t in tools],
            "tool_choice": "auto",
            "max_completion_tokens": 1024,
        }
        extras = self._model_extras()
        t0 = time.perf_counter()
        resp = None
        for attempt in range(3):
            try:
                resp = self.client.chat.completions.create(**payload, **extras)
                break
            except groq.RateLimitError as exc:
                # No waiting here: the agent moves straight to the next model and rests this one (agent._chat)
                raise LLMError("rate_limit", f"Groq rate limit ({self.model}): {str(exc)[:200]}",
                               retry_after=retry_seconds(str(exc))) from exc
            except groq.AuthenticationError as exc:
                raise LLMError("auth", f"Groq key rejected: {exc}") from exc
            except groq.APIConnectionError as exc:
                raise LLMError("connection", f"Groq connection error: {exc}") from exc
            except groq.BadRequestError as exc:
                msg = str(exc)
                if extras and "reasoning" in msg:          # model does not accept the reasoning params
                    extras = {}
                    continue
                if "tool_use_failed" in msg and attempt == 0:  # malformed tool call -> one retry
                    continue
                raise LLMError("bad_request", f"Groq bad request: {msg[:300]}") from exc
            except groq.APIStatusError as exc:
                raise LLMError("other", f"Groq error {exc.status_code}: {exc}") from exc
        if resp is None:
            raise LLMError("bad_request", "Groq could not produce a valid tool call")
        latency = int((time.perf_counter() - t0) * 1000)
        msg = resp.choices[0].message
        calls = [ToolCall(tc.id, tc.function.name, _parse_args(tc.function.arguments)) for tc in (msg.tool_calls or [])]
        text = (msg.content or "").strip()
        assistant = {"role": "assistant", "content": text or None,
                     "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls]}
        usage = {"input_tokens": getattr(resp.usage, "prompt_tokens", 0),
                 "output_tokens": getattr(resp.usage, "completion_tokens", 0)}
        return LLMReply(text, calls, assistant, usage, latency, self.provider, self.model)


# --------------------------------------------------------------------------- Gemini (free tier, backup)
class GeminiLLM:
    """Google Gemini through its OpenAI-compatible endpoint (plain httpx, no extra SDK)."""
    provider = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

    def __init__(self, model: str | None = None, api_key: str | None = None, key_no: int = 1):
        key = api_key or config.GEMINI_API_KEY
        if not key:
            raise LLMError("auth", "GEMINI_API_KEY is not set in .env")
        import httpx
        self.http = httpx.Client(timeout=30, headers={"Authorization": f"Bearer {key}"})
        self.model = model or config.DEFAULT_MODELS["gemini"]
        self.key_no = key_no
        if key_no > 1:
            self.provider = f"gemini#{key_no}"

    def chat(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        import httpx
        msgs = GroqLLM._to_openai(system, messages)
        for m in msgs:
            # Gemini 3 requires a thought signature on every past function call. Calls made by another model
            # (e.g. Groq before a fallback) have none, so Google's documented placeholder is sent.
            for tc in m.get("tool_calls") or []:
                tc.setdefault("extra_content", {"google": {"thought_signature": "skip_thought_signature_validator"}})
        payload = {
            "model": self.model,
            "messages": msgs,
            "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["parameters"]}} for t in tools],
            "tool_choice": "auto",
            "reasoning_effort": config.LLM_EFFORT if config.LLM_EFFORT in ("low", "medium", "high") else "low",
        }
        t0 = time.perf_counter()
        try:
            r = self.http.post(self.URL, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError("connection", f"Gemini connection error: {exc}") from exc
        if r.status_code == 429:
            raise LLMError("rate_limit", f"Gemini rate limit: {r.text[:200]}", retry_after=retry_seconds(r.text))
        if r.status_code in (401, 403):
            raise LLMError("auth", f"Gemini key rejected: {r.text[:200]}")
        if r.status_code >= 400:
            raise LLMError("bad_request" if r.status_code < 500 else "other", f"Gemini {r.status_code}: {r.text[:300]}")
        data = r.json()
        latency = int((time.perf_counter() - t0) * 1000)
        msg = data["choices"][0]["message"]
        raw_calls = msg.get("tool_calls") or []
        calls = [ToolCall(tc.get("id") or f"call_{i}", tc["function"]["name"], _parse_args(tc["function"].get("arguments")))
                 for i, tc in enumerate(raw_calls)]
        for c, raw in zip(calls, raw_calls):
            raw.setdefault("id", c.id)
        text = (msg.get("content") or "").strip()
        assistant = {"role": "assistant", "content": text or None,
                     "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls],
                     "_openai_tool_calls": raw_calls or None}
        u = data.get("usage") or {}
        usage = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}
        return LLMReply(text, calls, assistant, usage, latency, self.provider, self.model)


# --------------------------------------------------------------------------- Anthropic (paid)
class AnthropicLLM:
    provider = "anthropic"
    _FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2")

    def __init__(self, model: str | None = None):
        if not config.ANTHROPIC_API_KEY:
            raise LLMError("auth", "ANTHROPIC_API_KEY is not set in .env")
        import anthropic
        self.client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY, max_retries=1, timeout=30)
        self.model = model or config.DEFAULT_MODELS["anthropic"]

    @staticmethod
    def _to_anthropic(messages: list[dict]) -> list[dict]:
        out: list[dict] = []

        def push(role: str, blocks: list[dict]) -> None:
            if out and out[-1]["role"] == role:          # API needs alternating roles -> merge
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": list(blocks)})

        for m in messages:
            if m["role"] == "assistant":
                if m.get("_anthropic_content"):
                    blocks = m["_anthropic_content"]
                else:
                    blocks = ([{"type": "text", "text": m["content"]}] if m.get("content") else []) + [
                        {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]}
                        for tc in m.get("tool_calls") or []]
                push("assistant", blocks or [{"type": "text", "text": "..."}])
            elif m["role"] == "tool":
                push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}])
            else:
                push("user", [{"type": "text", "text": m["content"]}])
        return out

    def chat(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        import anthropic
        kwargs = {
            "model": self.model, "max_tokens": 2048, "system": system,
            "messages": self._to_anthropic(messages),
            "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                      for t in tools],
            "output_config": {"effort": config.LLM_EFFORT},
        }
        t0 = time.perf_counter()
        try:
            if self.model.startswith(self._FALLBACK_MODELS):
                # server-side fallback: if a safety classifier declines, the API retries on a fallback model
                resp = self.client.beta.messages.create(**kwargs, betas=["server-side-fallback-2026-07-01"],
                                                        fallbacks="default")
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.RateLimitError as exc:
            raise LLMError("rate_limit", f"Anthropic rate limit: {exc}") from exc
        except anthropic.AuthenticationError as exc:
            raise LLMError("auth", f"Anthropic key rejected: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("connection", f"Anthropic connection error: {exc}") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError("bad_request", f"Anthropic bad request: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError("other", f"Anthropic error {exc.status_code}: {exc}") from exc
        latency = int((time.perf_counter() - t0) * 1000)

        if resp.stop_reason == "refusal":
            text = "Maaf kijiye, is baare mein main madad nahi kar paunga. Main aapko sales team se callback dilwa deta hoon."
            assistant = {"role": "assistant", "content": text, "tool_calls": []}
            return LLMReply(text, [], assistant, {}, latency, self.provider, self.model)

        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        text = " ".join(b.text for b in resp.content if b.type == "text").strip()
        assistant = {"role": "assistant", "content": text or None,
                     "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls],
                     "_anthropic_content": [b.model_dump(mode="json", exclude_none=True) for b in resp.content]}
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
                 "cache_read_input_tokens": getattr(resp.usage, "cache_read_input_tokens", 0) or 0}
        return LLMReply(text, calls, assistant, usage, latency, self.provider, self.model)


# --------------------------------------------------------------------------- scripted (tests, no API key)
class ScriptedLLM:
    """Replays a list of steps; each step is (text, [(tool_name, args), ...]) or a callable(messages)->step."""
    provider = "scripted"
    model = "scripted"

    def __init__(self, steps: list):
        self.steps = list(steps)
        self.calls = 0

    def chat(self, system: str, messages: list[dict], tools: list[dict]) -> LLMReply:
        if not self.steps:
            text, tool_specs = "Dhanyavaad ji.", []
        else:
            step = self.steps.pop(0)
            text, tool_specs = step(messages) if callable(step) else step
        self.calls += 1
        calls = [ToolCall(f"call_{self.calls}_{i}", name, args) for i, (name, args) in enumerate(tool_specs)]
        assistant = {"role": "assistant", "content": text or None,
                     "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls]}
        return LLMReply(text or "", calls, assistant, {}, 0, self.provider, self.model)


ADAPTERS: dict[str, Callable[[str | None], object]] = {"groq": GroqLLM, "gemini": GeminiLLM,
                                                        "anthropic": AnthropicLLM}


def make_llm(provider: str | None = None, model: str | None = None):
    provider = (provider or config.LLM_PROVIDER).lower()
    if provider not in ADAPTERS:
        raise LLMError("other", f"Unknown LLM_PROVIDER '{provider}'. Use one of {list(ADAPTERS)}")
    chosen_model = model or (config.LLM_MODEL if provider == config.LLM_PROVIDER else "") or None
    return ADAPTERS[provider](chosen_model)


def make_fallback_chain() -> list:
    """Fallback models, tried in order when the primary is rate-limited or unavailable.

    Each Groq model has its own per-minute token budget, so rotating models increases free-tier capacity.
    Configure with LLM_FALLBACK_CHAIN="gemini:gemini-3.5-flash-lite,groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b".
    """
    specs = [s.strip() for s in config.LLM_FALLBACK_CHAIN.split(",") if s.strip()]
    if not specs and config.LLM_FALLBACK_PROVIDER:
        specs = [f"{config.LLM_FALLBACK_PROVIDER}:{config.LLM_FALLBACK_MODEL}"]
    chain = []
    extra_keys = list(enumerate(config.GROQ_KEYS, start=1))[1:]
    # the primary model on the other Groq keys comes first: same quality, separate rate limits
    if config.LLM_PROVIDER == "groq":
        chain += [GroqLLM(config.LLM_MODEL or None, api_key=k, key_no=n) for n, k in extra_keys]
    for spec in specs:
        provider, _, model = spec.partition(":")
        provider = provider.strip().lower()
        try:
            if provider == "groq":            # each fallback Groq model on every key
                chain += [GroqLLM(model.strip() or None, api_key=k, key_no=n)
                          for n, k in enumerate(config.GROQ_KEYS, start=1)]
            elif provider == "gemini":        # and each Gemini model on every Gemini key
                chain += [GeminiLLM(model.strip() or None, api_key=k, key_no=n)
                          for n, k in enumerate(config.GEMINI_KEYS, start=1)]
            else:
                chain.append(ADAPTERS[provider](model.strip() or None))
        except (LLMError, KeyError):
            continue                       # skip providers without a key or with an unknown name
    return chain
