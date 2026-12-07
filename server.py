"""HTTP service + demo UI over the same pipeline the CLI uses.

    uvicorn server:app --host 0.0.0.0 --port 8000

Endpoints
  GET  /                 demo UI
  GET  /api/health       liveness + model/circuit state + versions
  POST /api/triage       {"tickets":[{ticket fields}]}  (max 5 per call)
  GET  /api/results      the committed full run over the 38 sample tickets
  GET  /api/eval         the committed evaluation report (markdown)

Abuse controls for a public demo: per-IP token bucket, payload caps, optional
DEMO_ACCESS_TOKEN bearer check. Nothing about a request is logged except ids,
labels and timings (bodies are redacted before they reach the model anyway).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from triage.config import Settings
from triage.llm import LLMAuthError
from triage.pipeline import Pipeline
from triage.schemas import Ticket

ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Northwind Support Triage Agent", version="1.0")

_pipe: Pipeline | None = None
_lock = asyncio.Lock()
_buckets: dict[str, list[float]] = defaultdict(lambda: [10.0, time.monotonic()])
RATE_PER_MIN = float(os.environ.get("DEMO_RATE_PER_MIN", "10"))


async def pipeline() -> Pipeline:
    global _pipe
    async with _lock:
        if _pipe is None:
            s = Settings()
            s.samples = int(os.environ.get("DEMO_SAMPLES", "3"))
            if os.environ.get("VERCEL"):
                s.cache_path = Path("/tmp/triage_state.db")
                s.embed_cache_dir = Path("/tmp/models")
            _pipe = Pipeline(s)
        return _pipe


def _allow(ip: str) -> bool:
    tokens, last = _buckets[ip]
    now = time.monotonic()
    tokens = min(RATE_PER_MIN, tokens + (now - last) * RATE_PER_MIN / 60.0)
    if tokens < 1:
        _buckets[ip] = [tokens, now]
        return False
    _buckets[ip] = [tokens - 1, now]
    return True


class TicketIn(BaseModel):
    ticket_id: str = Field(default="DEMO-1", max_length=40)
    subject: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=4000)
    channel: str = Field(default="portal", max_length=20)
    customer_org: str = Field(default="Demo Co", max_length=100)
    requester: str = Field(default="Owner", max_length=100)
    created_at: str = Field(default="", max_length=40)


class TriageRequest(BaseModel):
    tickets: list[TicketIn] = Field(min_length=1, max_length=5)


@app.get("/api/health")
async def health():
    s = Settings()
    p = _pipe
    return {"status": "ok", "provider": s.provider_label, "model": s.primary_model, "fallbacks": s.fallback_models,
            "api_key_configured": bool(s.api_key),
            "retrieval": p.retrieval_label if p else None,
            "circuits": p.llm.circuit_state() if p else {}, "versions": p.versions if p else None}


@app.post("/api/triage")
async def triage(req: TriageRequest, request: Request):
    token = os.environ.get("DEMO_ACCESS_TOKEN")
    if token and request.headers.get("authorization") != f"Bearer {token}":
        raise HTTPException(401, "missing or invalid demo token")
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[0]
    if not _allow(ip):
        raise HTTPException(429, "rate limited, try again in a minute")
    tickets = [Ticket.model_validate(t.model_dump()) for t in req.tickets if (t.subject or t.body).strip()]
    if not tickets:
        raise HTTPException(422, "ticket needs a subject or body")
    p = await pipeline()
    t0 = time.perf_counter()
    try:
        results = await p.run(tickets)
    except LLMAuthError as e:
        raise HTTPException(503, f"LLM access error: {e}")
    return {"latency_ms": int((time.perf_counter() - t0) * 1000), "model": p.s.primary_model,
            "results": [r.model_dump() for r in results]}


@app.get("/api/results")
async def results():
    f = ROOT / "results" / "results.json"
    if not f.exists():
        raise HTTPException(404, "no committed run yet")
    return JSONResponse(json.loads(f.read_text(encoding="utf-8")))


@app.get("/api/eval")
async def eval_report():
    f = ROOT / "results" / "eval" / "eval_report.md"
    if not f.exists():
        raise HTTPException(404, "no eval report yet")
    return PlainTextResponse(f.read_text(encoding="utf-8"))


@app.get("/api/samples")
async def samples():
    return JSONResponse(json.loads((ROOT / "data" / "tickets.json").read_text(encoding="utf-8")))


@app.get("/")
async def index():
    return FileResponse(ROOT / "web" / "index.html")
