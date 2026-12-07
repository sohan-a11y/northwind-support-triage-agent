"""Pick the provider from the API key, so a reviewer can paste whatever key they have.

Only unambiguous key prefixes are mapped. The key is never sent anywhere to "probe"
a provider: it only ever goes to the one endpoint chosen here (or set explicitly).
A plain `sk-...` key is ambiguous (OpenCode and legacy OpenAI keys both use it), so it
keeps the OpenCode Go default; set LLM_BASE_URL / PRIMARY_MODEL to override.
"""
from __future__ import annotations

from dataclasses import dataclass

OPENCODE_GO_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_MODEL = "iceman-contributor-free"


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    model: str


# Longest / most specific prefixes first.
_BY_PREFIX: list[tuple[tuple[str, ...], Provider]] = [
    (("sk-ant-",), Provider("Anthropic", "https://api.anthropic.com/v1/", "claude-haiku-5-5")),
    (("sk-or-",), Provider("OpenRouter", "https://openrouter.ai/api/v1", "openai/gpt-4.1-mini")),
    (("sk-proj-", "sk-svcacct-", "sk-admin-"), Provider("OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini")),
    (("gsk_",), Provider("Groq", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile")),
    (("AIza",), Provider("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/",
                         "gemini-2.5-flash")),
]

DEFAULT = Provider("OpenCode Go", OPENCODE_GO_URL, OPENCODE_GO_MODEL)


def detect(api_key: str) -> Provider:
    """Provider implied by the key's prefix; OpenCode Go when the prefix is not distinctive."""
    key = (api_key or "").strip()
    for prefixes, prov in _BY_PREFIX:
        if key.startswith(prefixes):
            return prov
    return DEFAULT


def resolve(api_key: str, base_url: str | None, model: str | None) -> tuple[str, str, str]:
    """(base_url, model, label). An explicit non-default LLM_BASE_URL always wins; a .env that
    still carries the OpenCode defaults (copied from .env.example) is treated as 'not set'."""
    url_is_default = not base_url or base_url.rstrip("/") == OPENCODE_GO_URL
    model_is_default = not model or model == OPENCODE_GO_MODEL
    if not url_is_default:
        return base_url, model or OPENCODE_GO_MODEL, "custom (LLM_BASE_URL)"
    prov = detect(api_key)
    if prov is DEFAULT:
        return OPENCODE_GO_URL, model or OPENCODE_GO_MODEL, DEFAULT.name
    return prov.base_url, (prov.model if model_is_default else model), f"{prov.name} (from key prefix)"
