"""SQLite (WAL) state: exact-match LLM response cache + per-call telemetry.

One file, zero infrastructure. The cache key includes the prompt hash, KB hash,
model and sampling params, so a prompt or KB edit invalidates naturally.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional


class Store:
    def __init__(self, path: Path | str | None):
        self.enabled = path is not None
        if not self.enabled:
            self.conn = sqlite3.connect(":memory:")
        else:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(p), timeout=10, check_same_thread=False)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS llm_cache(
                key TEXT PRIMARY KEY, value TEXT NOT NULL, model TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS llm_calls(
                ts REAL, run_id TEXT, purpose TEXT, ticket_id TEXT, model TEXT, status TEXT,
                latency_ms INTEGER, attempts INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER,
                reasoning_tokens INTEGER, cached_tokens INTEGER, list_cost REAL, repaired INTEGER,
                fallback INTEGER, error TEXT);
            CREATE INDEX IF NOT EXISTS ix_calls_run ON llm_calls(run_id);
            """
        )
        self.conn.commit()

    # ------------------------------------------------------------ cache
    def cache_get(self, key: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute("SELECT value FROM llm_cache WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache_put(self, key: str, value: dict[str, Any], model: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO llm_cache(key,value,model,created) VALUES(?,?,?,?)",
            (key, json.dumps(value, ensure_ascii=False), model, time.time()),
        )
        self.conn.commit()

    # ------------------------------------------------------------ telemetry
    def log_call(self, **kw: Any) -> None:
        cols = ["ts", "run_id", "purpose", "ticket_id", "model", "status", "latency_ms", "attempts",
                "prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens", "list_cost",
                "repaired", "fallback", "error"]
        kw.setdefault("ts", time.time())
        self.conn.execute(
            f"INSERT INTO llm_calls({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
            [kw.get(c) for c in cols],
        )
        self.conn.commit()

    def run_summary(self, run_id: str) -> dict[str, Any]:
        r = self.conn.execute(
            """SELECT COUNT(*), SUM(status='ok'), SUM(status='cache_hit'), SUM(status='error'),
                      SUM(prompt_tokens), SUM(completion_tokens), SUM(reasoning_tokens), SUM(cached_tokens),
                      SUM(list_cost), SUM(repaired), SUM(fallback), SUM(attempts)
               FROM llm_calls WHERE run_id=?""",
            (run_id,),
        ).fetchone()
        lat = [x[0] for x in self.conn.execute(
            "SELECT latency_ms FROM llm_calls WHERE run_id=? AND status='ok' ORDER BY latency_ms", (run_id,))]
        pct = lambda q: lat[min(len(lat) - 1, int(q * len(lat)))] if lat else None  # noqa: E731
        keys = ["calls", "ok", "cache_hits", "errors", "prompt_tokens", "completion_tokens", "reasoning_tokens",
                "cached_prompt_tokens", "list_cost_usd", "repaired_outputs", "fallback_calls", "http_attempts"]
        out = {k: (v or 0) for k, v in zip(keys, r)}
        out["list_cost_usd"] = round(out["list_cost_usd"], 6)
        out["latency_ms_p50"] = pct(0.5)
        out["latency_ms_p95"] = pct(0.95)
        by_model = self.conn.execute(
            "SELECT model, COUNT(*) FROM llm_calls WHERE run_id=? AND status='ok' GROUP BY model", (run_id,)).fetchall()
        out["calls_by_model"] = {m: c for m, c in by_model}
        return out
