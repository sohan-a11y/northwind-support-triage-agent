"""Explain why a key / provider / model combination does not work, and what to set instead.

Used by `python run.py --check`, before a run (fast key check) and after an authentication error.
The key is only ever sent to the vendor its format belongs to (oc_... keys to opencode.ai,
sk-... keys to api.openai.com) and is never printed.
"""
from __future__ import annotations

import re

import httpx

from .config import ROOT, Settings

# (label, base url, key prefix that belongs to this vendor)
KNOWN_PROVIDERS = [
    ("OpenCode Go", "https://opencode.ai/inference/go/openai/v1", "oc_"),
    ("OpenCode Zen", "https://opencode.ai/zen/v1", "oc_"),
    ("OpenAI", "https://api.openai.com/v1", "sk-"),
]
PREFERRED_MODELS = ("iceman-contributor-free", "gpt-4.1-mini")


def _headers(base: str, key: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {key}"}
    if "opencode.ai" in base:
        h["x-opencode-session"] = "northwind-triage-diagnose"
    return h


def probe(base: str, key: str, client: httpx.Client) -> dict:
    """GET {base}/models: the cheapest call that proves the key is accepted."""
    try:
        r = client.get(base.rstrip("/") + "/models", headers=_headers(base, key))
    except httpx.HTTPError as e:
        return {"status": None, "models": None, "error": f"{type(e).__name__}: {str(e)[:150]}"}
    models = None
    if r.status_code == 200:
        try:
            models = [m["id"] for m in r.json().get("data", []) if isinstance(m, dict) and "id" in m]
        except Exception:  # noqa: BLE001 - provider answered with something unexpected
            models = None
    return {"status": r.status_code, "models": models, "error": None}


def chat_probe(base: str, key: str, model: str, client: httpx.Client) -> tuple[int | None, str]:
    """One tiny completion, to catch model-access problems a /models listing doesn't show."""
    try:
        r = client.post(base.rstrip("/") + "/chat/completions", headers=_headers(base, key),
                        json={"model": model, "messages": [{"role": "user", "content": "Reply with: ok"}],
                              "max_tokens": 64})
        return r.status_code, r.text[:300]
    except httpx.HTTPError as e:
        return None, f"{type(e).__name__}: {str(e)[:150]}"


def _dotenv_key() -> str:
    p = ROOT / ".env"
    if not p.exists():
        return ""
    m = re.search(r"^LLM_API_KEY=(.*)$", p.read_text(encoding="utf-8-sig"), re.M)
    return m.group(1).strip().strip('"').strip("'") if m else ""


def _suggest_model(models: list[str] | None) -> str:
    for m in PREFERRED_MODELS:
        if models and m in models:
            return m
    return models[0] if models else "<a model id from your provider>"


def diagnose(s: Settings, *, chat: bool = False, client: httpx.Client | None = None) -> tuple[bool, list[str]]:
    """Returns (ok, lines). `chat=True` also makes one tiny completion call."""
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(15.0, connect=6.0))
    try:
        return _diagnose(s, chat, client)
    finally:
        if own:
            client.close()


def _diagnose(s: Settings, chat: bool, client: httpx.Client) -> tuple[bool, list[str]]:
    out = [f"Provider: {s.base_url}", f"Model:    {s.primary_model}", f"Key:      {s.key_hint()}"]
    if not s.api_key:
        out += ["", "PROBLEM: no API key is set.",
                "FIX: put it on the LLM_API_KEY= line of .env (copy .env.example to .env), or run setup.ps1 / setup.sh."]
        return False, out

    # a key set outside .env silently beats the one in .env
    env_file_key = _dotenv_key()
    if env_file_key and env_file_key != s.api_key:
        out += ["", "NOTE: the key in .env is different from the one in use. A key set in your environment "
                    "(LLM_API_KEY / OPENCODE_API_KEY) overrides .env.",
                "      Remove it:  PowerShell  Remove-Item Env:LLM_API_KEY  and  "
                "[Environment]::SetEnvironmentVariable('LLM_API_KEY',$null,'User')  (then open a new window);  "
                "bash  unset LLM_API_KEY"]

    r = probe(s.base_url, s.api_key, client)
    if r["status"] is None:
        out += ["", f"PROBLEM: cannot reach {s.base_url} ({r['error']}).",
                "FIX: check the internet connection, VPN or proxy, and that LLM_BASE_URL is correct."]
        return False, out

    if r["status"] in (401, 403):
        out += ["", f"PROBLEM: {s.base_url} rejected the key (HTTP {r['status']})."]
        found = []
        for label, base, prefix in KNOWN_PROVIDERS:
            if base.rstrip("/") == s.base_url.rstrip("/") or not s.api_key.startswith(prefix):
                continue
            alt = probe(base, s.api_key, client)
            if alt["status"] == 200:
                found.append((label, base, alt["models"]))
        if found:
            label, base, models = found[0]
            out += [f"The same key IS accepted by {label}. Your key belongs to that provider, so set:",
                    f"    LLM_BASE_URL={base}", f"    PRIMARY_MODEL={_suggest_model(models)}"]
            if models:
                out.append("    models your key can use: " + ", ".join(models[:12]))
            out.append("(put these lines in .env or in your environment, then run again)")
        else:
            out += ["No provider matching this key's format accepts it. Common reasons:",
                    "  - the key was revoked, expired or copied with a wrong character (chat apps change _ and -); "
                    "create a new key in your provider's console and paste it again;",
                    "  - the key belongs to a different provider than LLM_BASE_URL: set LLM_BASE_URL and PRIMARY_MODEL "
                    "to that provider's values (README, \"Run with your own key / model\");",
                    "  - for OpenCode: the account needs the Go plan, and the free model needs the privacy opt-in "
                    "(console > settings > privacy)."]
        return False, out

    if r["status"] != 200:
        out += ["", f"NOTE: {s.base_url}/models answered HTTP {r['status']}; continuing with a direct model call."]

    models = r["models"]
    if models and s.primary_model not in models:
        out += ["", f"PROBLEM: model '{s.primary_model}' is not offered to this key.",
                f"FIX: set PRIMARY_MODEL to one of: {', '.join(models[:15])}"]
        return False, out

    if chat:
        code, text = chat_probe(s.base_url, s.api_key, s.primary_model, client)
        if code != 200:
            out += ["", f"PROBLEM: a test call to model '{s.primary_model}' failed (HTTP {code}): {text}"]
            low = text.lower()
            if code in (401, 403) or "train" in low or "privacy" in low:
                out.append("FIX: the key has no access to this model. For OpenCode free models, allow data use under "
                           "console > settings > privacy, or pick another PRIMARY_MODEL.")
            elif code == 429:
                out.append("FIX: rate limited. Wait a minute and run again, or use another PRIMARY_MODEL.")
            elif code == 404:
                out.append("FIX: the model id was not found at this provider; check PRIMARY_MODEL.")
            return False, out

    out += ["", "OK: the key, provider and model work."]
    return True, out
