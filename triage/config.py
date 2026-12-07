"""Runtime configuration. Everything comes from env vars (optionally a local .env file).

Secrets are only ever read from the environment; nothing here is logged.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


DOTENV_PATH = ROOT / ".env"
DOTENV_KEYS: set[str] = set()  # names whose value actually came from .env (not already in the environment)
_DOTENV_KEYS = DOTENV_KEYS


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (no dependency). Never overrides real env vars."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k not in os.environ:
            os.environ[k] = v
            DOTENV_KEYS.add(k)


def key_source() -> str:
    """Where the API key in use came from, for error messages (never the key itself)."""
    if os.environ.get("LLM_API_KEY"):
        return f"{DOTENV_PATH} (LLM_API_KEY)" if "LLM_API_KEY" in DOTENV_KEYS else "the LLM_API_KEY environment variable"
    if os.environ.get("OPENCODE_API_KEY"):
        return "the OPENCODE_API_KEY environment variable / .env"
    return "nowhere (no key set)"


_load_dotenv(DOTENV_PATH)


def _env(name: str, default: str) -> str:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


@dataclass
class Settings:
    # Any OpenAI-compatible provider: LLM_API_KEY + LLM_BASE_URL + PRIMARY_MODEL.
    # OPENCODE_API_KEY is still accepted for the default OpenCode Go endpoint.
    api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", os.environ.get("OPENCODE_API_KEY", "")))
    base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "https://opencode.ai/inference/go/openai/v1"))
    primary_model: str = field(default_factory=lambda: _env("PRIMARY_MODEL", "iceman-contributor-free"))
    fallback_models: list[str] = field(
        default_factory=lambda: [m.strip() for m in os.environ.get("FALLBACK_MODELS", "").split(",") if m.strip()]
    )
    max_concurrency: int = field(default_factory=lambda: int(_env("LLM_MAX_CONCURRENCY", "4")))
    reasoning_effort: str = field(default_factory=lambda: _env("LLM_REASONING_EFFORT", "low"))
    connect_timeout_s: float = 5.0
    read_timeout_s: float = field(default_factory=lambda: float(_env("LLM_READ_TIMEOUT", "90")))
    max_retries: int = 4  # per model
    circuit_fail_threshold: int = 3
    circuit_cooldown_s: float = 20.0
    session_id: str = field(default_factory=lambda: _env("LLM_SESSION_ID", "northwind-triage-v1"))

    # pipeline
    samples: int = 3  # self-consistency passes for Stage A
    sample_temperature: float = 0.7
    triage_kb_mode: str = "full"  # full | retrieved  (KB inside triage prompt)
    # context for drafting: hybrid (BM25 + dense, RRF) | bm25 | dense | full_kb
    retrieval_mode: str = field(default_factory=lambda: _env("RETRIEVAL_MODE", "hybrid"))
    top_k: int = 4
    embed_model: str = field(default_factory=lambda: _env(
        "EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"))
    embed_cache_dir: Path = field(default_factory=lambda: Path(_env("EMBED_CACHE_DIR", str(ROOT / ".cache" / "models"))))
    use_judge: bool = True
    use_cache: bool = True
    cache_path: Path = field(default_factory=lambda: Path(_env("TRIAGE_CACHE", str(ROOT / ".cache" / "state.db"))))
    chaos_rate: float = 0.0  # fault injection for resilience demos

    data_dir: Path = ROOT / "data"
    kb_dir: Path = ROOT / "data" / "kb"
    prompts_dir: Path = ROOT / "prompts"
    provider_label: str = ""

    def __post_init__(self) -> None:
        # Provider follows the key unless LLM_BASE_URL names a different endpoint (see provider.py).
        from .provider import resolve
        self.base_url, self.primary_model, self.provider_label = resolve(
            self.api_key, os.environ.get("LLM_BASE_URL"), os.environ.get("PRIMARY_MODEL"))

    def key_hint(self) -> str:
        """Safe description of the key in use (never the key itself): where it came from,
        its length and a short hash, so two machines' keys can be compared."""
        if not self.api_key:
            return "no key set"
        name = "LLM_API_KEY" if os.environ.get("LLM_API_KEY") else "OPENCODE_API_KEY"
        src = f"{ROOT / '.env'}" if name in _DOTENV_KEYS else f"the {name} environment variable"
        fp = hashlib.sha256(self.api_key.encode()).hexdigest()[:8]
        return f"from {src}, length {len(self.api_key)}, fingerprint {fp}"

    @property
    def models(self) -> list[str]:
        out = [self.primary_model]
        out += [m for m in self.fallback_models if m not in out]
        return out
