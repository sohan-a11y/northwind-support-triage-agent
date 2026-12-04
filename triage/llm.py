"""Provider-agnostic LLM gateway (OpenAI-compatible Chat Completions over httpx).

Production concerns handled here, once, for every stage:
  * bounded concurrency (semaphore) so a 38- or 3,800-ticket file never 429-storms
  * retries with full-jitter exponential backoff, honouring Retry-After
  * per-model circuit breaker + ordered fallback chain
  * strict JSON-Schema structured output, with graceful degradation
    (json_schema -> json_object -> prompt-only) if a provider rejects it
  * 3-tier defensive parsing: validate -> salvage (fences/<think>/brace extraction)
    -> one repair turn that feeds the exact validation error back to the model
  * truncation (finish_reason=length) and empty-content handling
  * exact-match cache + telemetry (tokens, cached tokens, cost, latency) per call
  * optional fault injection (ChaosTransport) to demo all of the above live
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Type

import httpx
from pydantic import BaseModel, ValidationError

from .config import Settings
from .store import Store

# Reasoning-effort values each model accepts (verified against the live /models catalog).
EFFORT_SUPPORT = {
    "deepseek-v4.1-flash": {"low", "high", "max"},
    "hy4-flash": {"none", "high"},
    "beam-contributor": {"low", "medium", "high", "xhigh", "max"},
}
RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


class LLMUnavailable(RuntimeError):
    """Every model in the chain failed; the caller must fail closed (route to human)."""


class LLMAuthError(RuntimeError):
    """Bad/missing API key: no point trying other models on the same key."""


@dataclass
class CallMeta:
    model: str = ""
    attempts: int = 0
    latency_ms: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    repaired: bool = False
    fallback: bool = False
    cache_hit: bool = False
    degraded_format: Optional[str] = None


# ---------------------------------------------------------------- schema helpers
def strict_schema(model: Type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON Schema -> OpenAI 'strict' dialect: inline $refs, all props required,
    additionalProperties=false everywhere, no titles/defaults."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            node = {k: walk(v) for k, v in node.items() if k not in ("title", "default")}
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"].keys())
                node["additionalProperties"] = False
            return node
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(raw)


_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def salvage_json(text: str) -> Optional[str]:
    """Tier-2 parser: strip reasoning tags / markdown fences / chatter, return the first
    balanced top-level JSON object, or None."""
    if not text:
        return None
    t = _THINK.sub("", text).strip()
    m = _FENCE.search(t)
    if m:
        t = m.group(1).strip()
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            c = t[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    cand = t[start:i + 1]
                    try:
                        json.loads(cand)
                        return cand
                    except json.JSONDecodeError:
                        # common model slip: trailing commas
                        fixed = re.sub(r",\s*([}\]])", r"\1", cand)
                        try:
                            json.loads(fixed)
                            return fixed
                        except json.JSONDecodeError:
                            break
        start = t.find("{", start + 1)
    return None


def parse_into(model: Type[BaseModel], text: str) -> BaseModel:
    """Tier 1 then tier 2. Raises ValidationError / ValueError on failure."""
    try:
        return model.model_validate_json(text)
    except (ValidationError, ValueError):
        cand = salvage_json(text)
        if cand is None:
            raise ValueError("no JSON object found in model output")
        return model.model_validate_json(cand)


# ---------------------------------------------------------------- fault injection
class ChaosTransport(httpx.AsyncBaseTransport):
    """Randomly injects 429 / 503 / timeouts / malformed bodies. For resilience demos and tests."""

    def __init__(self, inner: httpx.AsyncBaseTransport, rate: float, seed: int | None = None):
        self.inner, self.rate = inner, rate
        self.rng = random.Random(seed)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.rng.random() < self.rate:
            kind = self.rng.choice(["429", "503", "timeout", "malformed", "fenced"])
            if kind == "429":
                return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "chaos: rate limited"})
            if kind == "503":
                return httpx.Response(503, json={"error": "chaos: upstream unavailable"})
            if kind == "timeout":
                raise httpx.ReadTimeout("chaos: read timeout", request=request)
            resp = await self.inner.handle_async_request(request)
            await resp.aread()
            try:
                data = json.loads(resp.content)
                content = data["choices"][0]["message"]["content"] or ""
                if kind == "malformed":
                    content = "Sure! Here is the classification: " + content[: max(1, len(content) // 2)]
                else:
                    content = "```json\n" + content + "\n```\nLet me know if you need anything else."
                data["choices"][0]["message"]["content"] = content
                return httpx.Response(resp.status_code, json=data)
            except Exception:
                return resp
        return await self.inner.handle_async_request(request)


# ---------------------------------------------------------------- client
class LLMClient:
    def __init__(self, settings: Settings, store: Store | None = None, run_id: str = "adhoc",
                 transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.store = store
        self.run_id = run_id
        base = transport or httpx.AsyncHTTPTransport(retries=0)
        if settings.chaos_rate > 0:
            base = ChaosTransport(base, settings.chaos_rate)
        self.http = httpx.AsyncClient(
            base_url=settings.base_url.rstrip("/"),
            transport=base,
            timeout=httpx.Timeout(settings.read_timeout_s, connect=settings.connect_timeout_s),
            headers={"Content-Type": "application/json"},
        )
        self.sem = asyncio.Semaphore(settings.max_concurrency)
        self._fail_streak: dict[str, int] = {}
        self._open_until: dict[str, float] = {}
        self._format_mode: dict[str, str] = {}  # model -> json_schema | json_object | prompt

    async def aclose(self) -> None:
        await self.http.aclose()

    # -- circuit breaker
    def _available(self, model: str) -> bool:
        return time.monotonic() >= self._open_until.get(model, 0.0)

    def _record(self, model: str, ok: bool) -> None:
        if ok:
            self._fail_streak[model] = 0
            return
        n = self._fail_streak.get(model, 0) + 1
        self._fail_streak[model] = n
        if n >= self.s.circuit_fail_threshold:
            self._open_until[model] = time.monotonic() + self.s.circuit_cooldown_s
            self._fail_streak[model] = 0

    def circuit_state(self) -> dict[str, str]:
        return {m: ("open" if not self._available(m) else "closed") for m in self.s.models}

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 30.0)
            except ValueError:
                pass
        return random.uniform(0, min(20.0, 1.0 * 2 ** attempt))  # full jitter

    def _payload(self, model: str, messages: list[dict], schema_model: Type[BaseModel], temperature: float,
                 max_tokens: int) -> dict[str, Any]:
        p: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        eff = self.s.reasoning_effort
        if eff and eff in EFFORT_SUPPORT.get(model, set()):
            p["reasoning_effort"] = eff
        mode = self._format_mode.get(model, "json_schema")
        if mode == "json_schema":
            p["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema_model.__name__, "strict": True, "schema": strict_schema(schema_model)}}
        elif mode == "json_object":
            p["response_format"] = {"type": "json_object"}
        return p

    def _cache_key(self, messages, schema_model, temperature, sample_idx) -> str:
        blob = json.dumps([self.s.primary_model, messages, schema_model.__name__,
                           json.dumps(strict_schema(schema_model), sort_keys=True), temperature, sample_idx,
                           self.s.reasoning_effort], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    async def structured(self, messages: list[dict], schema_model: Type[BaseModel], *, purpose: str,
                         ticket_id: str = "", temperature: float = 0.0, max_tokens: int = 1500,
                         sample_idx: int = 0, use_cache: bool | None = None) -> tuple[BaseModel, CallMeta]:
        use_cache = self.s.use_cache if use_cache is None else use_cache
        key = self._cache_key(messages, schema_model, temperature, sample_idx)
        if use_cache and self.store:
            hit = self.store.cache_get(key)
            if hit:
                meta = CallMeta(model=hit["model"], cache_hit=True)
                self.store.log_call(run_id=self.run_id, purpose=purpose, ticket_id=ticket_id, model=hit["model"],
                                    status="cache_hit", latency_ms=0, attempts=0)
                return schema_model.model_validate(hit["data"]), meta

        last_err: Exception | None = None
        if not any(self._available(m) for m in self.s.models):
            # Every circuit is open: wait for the earliest half-open probe instead of failing
            # the whole batch instantly (bounded by the cooldown).
            wait = min(self._open_until.get(m, 0.0) for m in self.s.models) - time.monotonic()
            await asyncio.sleep(max(0.0, min(wait, self.s.circuit_cooldown_s)))
        for i, model in enumerate(self.s.models):
            if not self._available(model):
                last_err = RuntimeError(f"circuit open for {model}")
                continue
            try:
                async with self.sem:
                    obj, meta = await self._call_model(model, messages, schema_model, temperature, max_tokens)
                meta.fallback = i > 0
                self._record(model, True)
                if self.store:
                    u = meta.usage
                    self.store.log_call(
                        run_id=self.run_id, purpose=purpose, ticket_id=ticket_id, model=model, status="ok",
                        latency_ms=meta.latency_ms, attempts=meta.attempts,
                        prompt_tokens=u.get("prompt_tokens"), completion_tokens=u.get("completion_tokens"),
                        reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                        cached_tokens=(u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                        list_cost=((u.get("opencode") or {}).get("list_cost")), repaired=int(meta.repaired),
                        fallback=int(meta.fallback))
                    if use_cache:
                        self.store.cache_put(key, {"model": model, "data": obj.model_dump()}, model)
                return obj, meta
            except LLMAuthError:
                raise
            except Exception as e:  # noqa: BLE001 - every failure mode falls through to the next model
                last_err = e
                self._record(model, False)
                if self.store:
                    self.store.log_call(run_id=self.run_id, purpose=purpose, ticket_id=ticket_id, model=model,
                                        status="error", error=f"{type(e).__name__}: {str(e)[:300]}")
        raise LLMUnavailable(f"all models failed for {purpose}: {last_err}")

    async def _call_model(self, model, messages, schema_model, temperature, max_tokens) -> tuple[BaseModel, CallMeta]:
        if not self.s.api_key:
            raise LLMAuthError("OPENCODE_API_KEY is not set")
        meta = CallMeta(model=model)
        headers = {"Authorization": f"Bearer {self.s.api_key}", "x-opencode-session": self.s.session_id}
        msgs = list(messages)
        repaired_once = False
        t0 = time.perf_counter()
        attempt = 0
        while attempt < self.s.max_retries:
            attempt += 1
            meta.attempts = attempt
            payload = self._payload(model, msgs, schema_model, temperature, max_tokens)
            if self._format_mode.get(model) == "prompt":
                payload["messages"] = msgs + [{"role": "user", "content":
                    "Return ONLY a JSON object matching this JSON Schema:\n" + json.dumps(strict_schema(schema_model))}]
            try:
                r = await self.http.post("/chat/completions", json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if attempt >= self.s.max_retries:
                    raise
                await asyncio.sleep(self._backoff(attempt, None))
                continue

            if r.status_code in (401, 403):
                raise LLMAuthError(f"{r.status_code} from provider (check OPENCODE_API_KEY / model access)")
            if r.status_code in RETRYABLE_STATUS:
                if attempt >= self.s.max_retries:
                    raise RuntimeError(f"HTTP {r.status_code} after {attempt} attempts")
                await asyncio.sleep(self._backoff(attempt, r.headers.get("Retry-After")))
                continue
            if r.status_code == 400 and "response_format" in r.text.lower() or (
                    r.status_code == 400 and "json_schema" in r.text.lower()):
                # provider can't do strict schemas: degrade one notch and retry immediately
                cur = self._format_mode.get(model, "json_schema")
                nxt = {"json_schema": "json_object", "json_object": "prompt"}.get(cur)
                if nxt is None:
                    raise RuntimeError(f"HTTP 400: {r.text[:200]}")
                self._format_mode[model] = nxt
                meta.degraded_format = nxt
                attempt -= 1  # free retry
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")  # non-retryable for this model

            try:
                data = r.json()
                choice = data["choices"][0]
                content = choice["message"].get("content") or ""
                finish = choice.get("finish_reason")
                meta.usage = data.get("usage") or {}
            except Exception:  # noqa: BLE001
                if attempt >= self.s.max_retries:
                    raise RuntimeError("unparseable provider envelope")
                await asyncio.sleep(self._backoff(attempt, None))
                continue

            if not content.strip() and finish == "length":
                max_tokens = min(max_tokens * 2, 8000)  # reasoning ate the budget
                continue
            try:
                obj = parse_into(schema_model, content)
                meta.latency_ms = int((time.perf_counter() - t0) * 1000)
                meta.repaired = meta.repaired or repaired_once
                return obj, meta
            except (ValidationError, ValueError) as e:
                if finish == "length":
                    max_tokens = min(max_tokens * 2, 8000)
                if not repaired_once:
                    # Tier 3: one repair turn. Error goes in a *user* turn, never the system prompt,
                    # so the cached prefix stays byte-identical.
                    repaired_once = True
                    msgs = list(messages) + [
                        {"role": "assistant", "content": content[:4000]},
                        {"role": "user", "content": "Your previous output failed validation:\n"
                                                    f"{str(e)[:1500]}\nReturn ONLY the corrected JSON object."},
                    ]
                    meta.repaired = True
                continue
        raise RuntimeError(f"{model}: no valid output after {self.s.max_retries} attempts")
