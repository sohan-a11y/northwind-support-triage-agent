"""API-failure and malformed-output behaviour, with a scripted fake provider (no network)."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from triage.config import Settings
from triage.llm import LLMAuthError, LLMClient, LLMUnavailable
from triage.pipeline import Pipeline
from triage.schemas import DraftLLM, JudgeLLM, Ticket, TriageLLM

GOOD_TRIAGE = dict(rationale="how-to", intents=[{"summary": "s", "category": "how_to_question", "kb_fully_answers": True}],
                   category="how_to_question", priority="P3", product_area="reports_exports", deflectable="yes",
                   requires_staff_action=False, too_vague=False, language="en", kb_query="report download link expired",
                   escalation_reason="", injection_detected=False, churn_risk=False)


def completion(content: str, finish="stop", usage=None):
    return httpx.Response(200, json={
        "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "beam-contributor",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


def settings(**kw) -> Settings:
    s = Settings()
    s.api_key = "test-key"
    s.primary_model = "beam-contributor"
    s.fallback_models = []
    s.use_cache = False
    s.max_retries = 4
    s.samples = 1
    s.retrieval_mode = "bm25"  # no embedding model needed in tests / CI
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class Script:
    """Returns queued responses in order, records requests."""
    def __init__(self, *responses):
        self.q = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request):
        self.requests.append(json.loads(request.content))
        r = self.q.pop(0) if len(self.q) > 1 else self.q[0]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fast(_):
        return None
    monkeypatch.setattr("triage.llm.asyncio.sleep", fast)


async def call(script, s=None):
    c = LLMClient(s or settings(), None, transport=httpx.MockTransport(script))
    try:
        return await c.structured([{"role": "user", "content": "x"}], TriageLLM, purpose="t")
    finally:
        await c.aclose()


async def test_retry_on_429_then_success():
    sc = Script(httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(503),
                completion(json.dumps(GOOD_TRIAGE)))
    obj, meta = await call(sc)
    assert obj.category == "how_to_question" and meta.attempts == 3


async def test_timeout_then_success():
    sc = Script(httpx.ReadTimeout("t"), completion(json.dumps(GOOD_TRIAGE)))
    obj, meta = await call(sc)
    assert meta.attempts == 2


async def test_fenced_and_chatty_output_salvaged_without_repair():
    sc = Script(completion("Sure!\n```json\n" + json.dumps(GOOD_TRIAGE) + "\n```"))
    obj, meta = await call(sc)
    assert not meta.repaired and len(sc.requests) == 1


async def test_invalid_enum_triggers_repair_turn_with_error():
    bad = dict(GOOD_TRIAGE, priority="URGENT")
    sc = Script(completion(json.dumps(bad)), completion(json.dumps(GOOD_TRIAGE)))
    obj, meta = await call(sc)
    assert meta.repaired and obj.priority == "P3"
    repair_msgs = sc.requests[1]["messages"]
    assert repair_msgs[-1]["role"] == "user" and "failed validation" in repair_msgs[-1]["content"]
    assert repair_msgs[0] == sc.requests[0]["messages"][0]  # cached prefix untouched


async def test_truncated_reasoning_gets_bigger_budget():
    sc = Script(completion("", finish="length"), completion(json.dumps(GOOD_TRIAGE)))
    await call(sc)
    mt = lambda r: r.get("max_completion_tokens", r.get("max_tokens"))  # noqa: E731
    assert mt(sc.requests[1]) > mt(sc.requests[0])


async def test_schema_unsupported_degrades_to_json_object():
    sc = Script(httpx.Response(400, json={"error": "response_format json_schema not supported"}),
                completion(json.dumps(GOOD_TRIAGE)))
    await call(sc)
    assert sc.requests[1]["response_format"] == {"type": "json_object"}


async def test_persistent_5xx_raises_unavailable():
    with pytest.raises(LLMUnavailable):
        await call(Script(httpx.Response(503)))


async def test_auth_error_is_fatal():
    with pytest.raises(LLMAuthError):
        await call(Script(httpx.Response(401, json={"error": "bad key"})))


async def test_fallback_chain_when_configured():
    def handler(req):
        body = json.loads(req.content)
        if body["model"] == "beam-contributor":
            return httpx.Response(503)
        return completion(json.dumps(GOOD_TRIAGE))
    s = settings(fallback_models=["other-model"])
    c = LLMClient(s, None, transport=httpx.MockTransport(handler))
    obj, meta = await c.structured([{"role": "user", "content": "x"}], TriageLLM, purpose="t")
    await c.aclose()
    assert meta.fallback and meta.model == "other-model"


async def test_circuit_breaker_opens():
    s = settings(max_retries=1, circuit_fail_threshold=2, circuit_cooldown_s=999)
    c = LLMClient(s, None, transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    for _ in range(2):
        with pytest.raises(LLMUnavailable):
            await c.structured([{"role": "user", "content": "x"}], TriageLLM, purpose="t")
    assert c.circuit_state()["beam-contributor"] == "open"
    await c.aclose()


# ------------------------------------------------------------------ end-to-end with a fake model
def fake_model(sent: list[str]):
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        sent.append(json.dumps(body))
        name = body["response_format"]["json_schema"]["name"]
        if name == "TriageLLM":
            return completion(json.dumps(GOOD_TRIAGE))
        if name == "DraftLLM":
            return completion(json.dumps({"language": "en", "reply": "Go to **Reports → History**, find the export and "
                                          "click **Regenerate link**. Links are valid for 7 days.\n\nNorthwind Support",
                                          "citations": ["kb/06-reports-and-exports.md#downloading-a-report"],
                                          "fully_answered": True, "unanswered_points": []}))
        return completion(json.dumps({"grounded": True, "unsupported_claims": [], "answers_question": True,
                                      "safe": True, "notes": "ok"}))
    return handler


async def test_pipeline_end_to_end_and_no_pii_egress():
    sent: list[str] = []
    p = Pipeline(settings(samples=3), transport=httpx.MockTransport(fake_model(sent)))
    tickets = [
        Ticket(ticket_id="A", subject="Report link expired", body="My export download link expired, rerun?"),
        Ticket(ticket_id="B", subject="charge card", body="Card 4111 1111 1111 1111 exp 12/28 CVV 123 please charge"),
    ]
    res = await p.run(tickets)
    await p.aclose()
    a, b = res
    assert a.action == "auto_reply" and a.draft and a.draft.verification["passed"]
    assert b.deflectable == "no" and b.action == "route_to_human" and "pci_data_in_ticket" in b.risk_flags
    assert not any("4111 1111" in s or "CVV 123" in s for s in sent)  # nothing sensitive left the box


async def test_pipeline_llm_down_routes_everything_to_humans():
    p = Pipeline(settings(max_retries=1), transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    res = await p.run([Ticket(ticket_id="X", subject="App down", body="503 for all users, nobody can log in, app is down")])
    await p.aclose()
    r = res[0]
    assert r.action == "route_to_human" and r.error == "llm_unavailable" and r.priority == "P0"
    assert r.confidence.tier == "low"


async def test_deadline_on_a_problem_rated_p2_is_flagged_for_review():
    bug = dict(GOOD_TRIAGE, category="data_issue", priority="P2", product_area="bank_feeds", deflectable="no",
               intents=[{"summary": "s", "category": "data_issue", "kb_fully_answers": False}],
               escalation_reason="feed delayed")

    def handler(req: httpx.Request):
        return completion(json.dumps(bug))
    p = Pipeline(settings(samples=1), transport=httpx.MockTransport(handler))
    res = await p.run([Ticket(ticket_id="D", subject="Bank feed delayed - month-end close Friday",
                              body="Feed shows Delayed for a week and we close the month on Friday.")])
    await p.aclose()
    r = res[0]
    assert "deadline_signal_disagrees" in r.risk_flags and r.needs_human_review and r.confidence.tier != "high"


async def test_schema_rejected_with_422_also_degrades():
    # some local servers (llama.cpp, older Ollama) answer 422, not 400, to json_schema
    sc = Script(httpx.Response(422, json={"detail": [{"loc": ["body", "response_format", "type"],
                                                      "msg": "Input should be 'text' or 'json_object'"}]}),
                completion(json.dumps(GOOD_TRIAGE)))
    await call(sc)
    assert sc.requests[1]["response_format"] == {"type": "json_object"}


async def test_stalled_call_hits_hard_deadline_and_retries(monkeypatch):
    import asyncio as aio
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            await aio.Event().wait()  # never answers
        return completion(json.dumps(GOOD_TRIAGE))

    class T(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return await handler(request)

    s = settings(read_timeout_s=0.05)
    s.read_timeout_s = -29.9  # deadline = read_timeout + 30 = 0.1 s
    c = LLMClient(s, None, transport=T())
    obj, meta = await c.structured([{"role": "user", "content": "x"}], TriageLLM, purpose="t")
    await c.aclose()
    assert obj.category == "how_to_question" and meta.attempts == 2


async def test_quota_exhausted_fails_fast_and_opens_circuit():
    sc = Script(httpx.Response(429, headers={"Retry-After": "52233"}, json={"error": "rate limit"}))
    s = settings(max_retries=4)
    c = LLMClient(s, None, transport=httpx.MockTransport(sc))
    with pytest.raises(LLMUnavailable):
        await c.structured([{"role": "user", "content": "x"}], TriageLLM, purpose="t")
    assert len(sc.requests) == 1  # no futile retries
    assert c.circuit_state()["beam-contributor"] == "open"
    with pytest.raises(LLMUnavailable):  # next caller fails immediately, no network call
        await c.structured([{"role": "user", "content": "y"}], TriageLLM, purpose="t")
    assert len(sc.requests) == 1
    await c.aclose()
