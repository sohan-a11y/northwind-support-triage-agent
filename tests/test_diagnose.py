"""Key / provider diagnosis: explains a rejected key and never prints it. No network."""
import httpx

from triage.config import Settings
from triage.diagnose import diagnose

KEY = "oc_sk_" + "a" * 45  # fake, 51 chars
GO = "https://opencode.ai/inference/go/openai/v1"
ZEN = "https://opencode.ai/zen/v1"


def settings(monkeypatch, key=KEY, base=GO, model="iceman-contributor-free"):
    monkeypatch.setenv("LLM_API_KEY", key)
    s = Settings()
    s.base_url, s.primary_model = base, model
    return s


def client(routes):
    """routes: {url prefix: (status, json)}; anything else -> 404."""
    def handler(req: httpx.Request) -> httpx.Response:
        for prefix, (code, body) in routes.items():
            if str(req.url).startswith(prefix):
                return httpx.Response(code, json=body)
        return httpx.Response(404, json={})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_working_key_is_ok(monkeypatch):
    c = client({GO + "/models": (200, {"data": [{"id": "iceman-contributor-free"}]})})
    ok, lines = diagnose(settings(monkeypatch), client=c)
    assert ok and "OK" in lines[-1]


def test_key_for_another_opencode_product_gets_exact_fix(monkeypatch):
    c = client({GO + "/models": (401, {}), ZEN + "/models": (200, {"data": [{"id": "some-model"}]})})
    ok, lines = diagnose(settings(monkeypatch), client=c)
    text = "\n".join(lines)
    assert not ok and f"LLM_BASE_URL={ZEN}" in text and "PRIMARY_MODEL=some-model" in text


def test_rejected_everywhere_explains_and_never_prints_the_key(monkeypatch):
    c = client({GO + "/models": (401, {}), ZEN + "/models": (401, {})})
    ok, lines = diagnose(settings(monkeypatch), client=c)
    text = "\n".join(lines)
    assert not ok and "rejected the key" in text and KEY not in text


def test_model_not_offered(monkeypatch):
    c = client({GO + "/models": (200, {"data": [{"id": "other"}]})})
    ok, lines = diagnose(settings(monkeypatch), client=c)
    assert not ok and "PRIMARY_MODEL" in "\n".join(lines)


def test_openai_key_is_never_sent_to_opencode_alternates(monkeypatch):
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(401, json={})
    c = httpx.Client(transport=httpx.MockTransport(handler))
    ok, _ = diagnose(settings(monkeypatch, key="sk-proj-" + "b" * 40), client=c)
    assert not ok and not any("opencode.ai/zen" in u for u in seen)


def test_no_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    s = Settings()
    s.api_key = ""
    ok, lines = diagnose(s, client=client({}))
    assert not ok and "no API key" in "\n".join(lines)
