"""Provider auto-detection from the key prefix."""
import pytest

from triage.provider import OPENCODE_GO_MODEL, OPENCODE_GO_URL, resolve


@pytest.mark.parametrize("key,url_part,model", [
    ("sk-proj-abc", "api.openai.com", "gpt-4.1-mini"),
    ("sk-ant-abc", "api.anthropic.com", "claude-haiku-5-5"),
    ("sk-or-v1-abc", "openrouter.ai", "openai/gpt-4.1-mini"),
    ("gsk_abc", "api.groq.com", "llama-3.3-70b-versatile"),
    ("AIzaabc", "generativelanguage.googleapis.com", "gemini-2.5-flash"),
])
def test_distinctive_prefix_picks_provider(key, url_part, model):
    url, m, label = resolve(key, None, None)
    assert url_part in url and m == model and "from key prefix" in label


def test_env_example_defaults_count_as_unset():
    # a .env copied from .env.example still carries the OpenCode defaults
    url, m, _ = resolve("sk-proj-abc", OPENCODE_GO_URL, OPENCODE_GO_MODEL)
    assert "api.openai.com" in url and m == "gpt-4.1-mini"


def test_ambiguous_key_stays_on_opencode():
    url, m, label = resolve("sk-abc123", None, None)
    assert url == OPENCODE_GO_URL and m == OPENCODE_GO_MODEL and label == "OpenCode Go"


def test_explicit_custom_url_always_wins():
    url, m, label = resolve("sk-ant-abc", "http://localhost:11434/v1", "qwen2.5:7b")
    assert url == "http://localhost:11434/v1" and m == "qwen2.5:7b" and label.startswith("custom")


def test_explicit_model_kept_with_detected_provider():
    _, m, _ = resolve("sk-proj-abc", None, "gpt-4.1")
    assert m == "gpt-4.1"
