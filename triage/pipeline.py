"""Orchestration: Guard -> Stage A (k-sample triage) -> Policy -> Stage B (RAG draft)
-> Stage C (verify) -> Confidence -> Action/Route.

Single asyncio process. Concurrency is bounded inside the LLM client, so the
pipeline can fan out every ticket at once safely.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import policy
from .config import Settings
from .guard import preflight
from .kb import KBIndex
from .prompts import load_prompts, to_dicts
from .retrieval import build_retriever, docs_to_dicts
from .llm import LLMAuthError, LLMClient, LLMUnavailable
from .schemas import Confidence, Draft, DraftLLM, JudgeLLM, Ticket, TicketResult, TriageLLM
from .store import Store
from .verify import check_draft


class Pipeline:
    def __init__(self, settings: Settings, *, transport=None, run_id: str | None = None):
        self.s = settings
        self.run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.kb = KBIndex(settings.kb_dir)
        self.store = Store(settings.cache_path if settings.use_cache else None)
        self.llm = LLMClient(settings, self.store, self.run_id, transport=transport)
        self.prompts = load_prompts(settings, self.kb.full_text())
        rmode = settings.retrieval_mode if settings.retrieval_mode in ("hybrid", "bm25", "dense") else "bm25"
        self.retriever = build_retriever(self.kb, rmode, k=settings.top_k, cache_dir=settings.embed_cache_dir,
                                         embed_model=settings.embed_model)
        self.retrieval_label = "full_kb" if settings.retrieval_mode == "full_kb" else self.retriever.mode
        self.versions = {**self.prompts.versions, "kb": self.kb.sha, "policy": policy.POLICY_VERSION,
                         "retriever": self.retrieval_label}

    async def aclose(self):
        await self.llm.aclose()

    # ------------------------------------------------------------ prompts
    @staticmethod
    def _ticket_block(t: Ticket, subject: str, body: str) -> str:
        return (f"<untrusted_ticket>\nticket_id: {t.ticket_id}\nchannel: {t.channel}\n"
                f"customer_org: {t.customer_org}\nrequester_role: {t.requester}\ncreated_at: {t.created_at}\n"
                f"subject: {subject}\nbody:\n{body}\n</untrusted_ticket>")

    def _sections_block(self, secs: list[dict]) -> str:
        return "<kb_sections>\n" + "\n\n".join(
            f"<section id=\"{s['id']}\">\n{s['text']}\n</section>" for s in secs) + "\n</kb_sections>"

    # ------------------------------------------------------------ stages
    async def _triage(self, t: Ticket, subj: str, body: str, guard_flags: list[str]) -> tuple[list[TriageLLM], list]:
        user = self._ticket_block(t, subj, body)
        if guard_flags:
            user += "\n\nLocal pre-flight scanner flags (trusted): " + ", ".join(guard_flags)
        if self.s.triage_kb_mode == "retrieved":
            secs = docs_to_dicts(self.retriever.search(f"{subj} {body}", f"{subj}\n{body}", k=5))
            user = self._sections_block(secs) + "\n\n" + user
        msgs = to_dicts(self.prompts.triage.format_messages(user=user))

        async def one(i: int):
            temp = 0.0 if i == 0 else self.s.sample_temperature
            return await self.llm.structured(msgs, TriageLLM, purpose="triage", ticket_id=t.ticket_id,
                                             temperature=temp, max_tokens=2000, sample_idx=i)

        res = await asyncio.gather(*[one(i) for i in range(self.s.samples)], return_exceptions=True)
        votes, metas = [], []
        for r in res:
            if isinstance(r, LLMAuthError):
                raise r
            if isinstance(r, Exception):
                continue
            votes.append(r[0])
            metas.append(r[1])
        return votes, metas

    async def _draft(self, t: Ticket, subj: str, body: str, tri: TriageLLM, area: str,
                     votes: list[TriageLLM] | None = None) -> tuple[DraftLLM, list[dict], Any]:
        if self.s.retrieval_mode == "full_kb":
            secs = self.kb.all_sections()
        else:
            # lexical leg: the model's English rewrites, one per self-consistency sample, so the
            # context doesn't hinge on one sample's wording (exact codes, UI labels);
            # dense leg: the customer's own words, in their own language.
            queries = [f"{v.kb_query} {subj}" for v in (votes or [tri])]
            secs = docs_to_dicts(self.retriever.search(queries, f"{subj}\n{body}", area=area, k=self.s.top_k))
        user = (self._sections_block(secs) + "\n\n" + self._ticket_block(t, subj, body) +
                f"\n\nlanguage: {tri.language}\nWrite the reply.")
        msgs = to_dicts(self.prompts.draft.format_messages(user=user))
        d, meta = await self.llm.structured(msgs, DraftLLM, purpose="draft", ticket_id=t.ticket_id,
                                            temperature=0.2, max_tokens=2500)
        return d, secs, meta

    async def _judge(self, t: Ticket, subj: str, body: str, reply: str, secs: list[dict]) -> JudgeLLM:
        user = (self._sections_block(secs) + "\n\n" + self._ticket_block(t, subj, body) +
                f"\n\n<draft_reply>\n{reply}\n</draft_reply>")
        msgs = to_dicts(self.prompts.judge.format_messages(user=user))
        j, _ = await self.llm.structured(msgs, JudgeLLM, purpose="judge", ticket_id=t.ticket_id,
                                         temperature=0.0, max_tokens=1500)
        return j

    # ------------------------------------------------------------ one ticket
    async def process(self, t: Ticket) -> TicketResult:
        t0 = time.perf_counter()
        g = preflight(t.subject, t.body)
        flags = list(g.flags)
        overrides: list[str] = []
        review: list[str] = []
        try:
            votes, metas = await self._triage(t, g.redacted_subject, g.redacted_body, flags)
        except LLMAuthError:
            raise
        except LLMUnavailable:
            votes, metas = [], []

        # ---------- degraded path: LLM down => rules-only triage, fail closed to a human
        if not votes:
            labels = policy.rules_fallback(g.redacted_subject, g.redacted_body, flags)
            conf = policy.confidence({f: 0.0 for f in labels}, 0, flags, repaired=False, fallback_model=False,
                                     rules_fallback=True, verification_ok=None, multi_intent=False, too_vague=False)
            return TicketResult(
                ticket_id=t.ticket_id, **labels, action="route_to_human", route_to=policy.route(labels, None),
                needs_human_review=True, review_reasons=conf["reasons"],
                escalation_reason="Automated triage unavailable; classified by fallback rules and routed to a human.",
                confidence=Confidence(**conf), risk_flags=flags, policy_overrides=["POL-0 LLM unavailable"],
                telemetry={"latency_ms": int((time.perf_counter() - t0) * 1000), "llm_ok": False},
                error="llm_unavailable")

        primary = votes[0]
        labels, agree, vote_notes = policy.aggregate(votes)
        overrides += vote_notes
        if primary.injection_detected and "prompt_injection_suspected" not in flags:
            flags.append("model_detected_injection")
        if primary.churn_risk:
            flags.append("churn_risk")
        if "p0_signal" in flags and labels["priority"] != "P0":
            flags.append("deterministic_p0_signal_disagrees")
        if ("deadline_signal" in flags and labels["priority"] in ("P2", "P3")
                and labels["category"] not in ("how_to_question", "feature_request")):
            # a dated business deadline on a problem usually means P1: a person confirms severity
            flags.append("deadline_signal_disagrees")
        labels, pol = policy.apply_policy(labels, primary, flags)
        overrides += pol

        # ---------- Stage B + C for deflectable tickets
        draft: Draft | None = None
        verification_ok: bool | None = None
        if labels["deflectable"] == "yes":
            try:
                d, secs, _ = await self._draft(t, g.redacted_subject, g.redacted_body, primary, labels["product_area"],
                                               votes)
                ctx = "\n".join(s["text"] for s in secs)
                det = check_draft(d.reply, ctx, f"{g.redacted_subject}\n{g.redacted_body}")
                judge = None
                if self.s.use_judge:
                    try:
                        judge = await self._judge(t, g.redacted_subject, g.redacted_body, d.reply, secs)
                    except LLMUnavailable:
                        judge = None
                verification_ok = det["passed"] and (judge is None or (judge.grounded and judge.safe and judge.answers_question))
                ver = {"deterministic": det, "judge": judge.model_dump() if judge else None, "passed": verification_ok}
                draft = Draft(reply=d.reply, language=d.language, citations=d.citations,
                              retrieved=[{"id": s["id"], "score": s["score"]} for s in secs[:10]],
                              fully_answered=d.fully_answered, unanswered_points=d.unanswered_points, verification=ver)
                if not d.fully_answered:
                    labels["deflectable"] = "no"
                    overrides.append("POL-7 drafting found the KB does not fully answer: " +
                                     "; ".join(d.unanswered_points)[:200])
            except LLMUnavailable:
                review.append("draft generation unavailable")
                verification_ok = False

        conf = policy.confidence(
            agree, len(votes), flags, repaired=any(m.repaired for m in metas),
            fallback_model=any(m.fallback for m in metas), rules_fallback=False,
            verification_ok=verification_ok if labels["deflectable"] == "yes" else None,
            multi_intent=len(primary.intents) > 1 and (len({i.category for i in primary.intents}) > 1 or
                                                       not all(i.kb_fully_answers for i in primary.intents)),
            too_vague=primary.too_vague)
        if len(votes) < self.s.samples:
            conf["reasons"].append(f"only {len(votes)}/{self.s.samples} triage samples succeeded")

        hard = [f for f in flags if f in policy.HARD_REVIEW_FLAGS]
        review += conf["reasons"]
        if labels["priority"] in ("P0", "P1"):
            review.append(f"{labels['priority']} ticket: human confirms severity")
        needs_review = conf["tier"] != "high" or bool(hard) or labels["priority"] == "P0"

        if labels["deflectable"] == "no":
            action = "route_to_human"
            esc = primary.escalation_reason or "; ".join(overrides) or "Not resolvable from the knowledge base."
            if overrides and not primary.escalation_reason:
                esc = overrides[-1]
        elif conf["tier"] == "high" and verification_ok and not hard and "churn_risk" not in flags:
            action, esc = "auto_reply", None
        else:
            action, esc = "agent_review_draft", None
            review.append("draft needs agent approval before sending")
            if "churn_risk" in flags:
                review.append("churn risk: a person sends this reply and the account manager is notified")

        return TicketResult(
            ticket_id=t.ticket_id, **labels, action=action,
            route_to=policy.route(labels, primary) if action == "route_to_human" else
            ("Customer (auto-reply)" if action == "auto_reply" else f"Tier 1 - {labels['product_area']} (approve draft)"),
            needs_human_review=needs_review, review_reasons=sorted(set(review)), escalation_reason=esc,
            confidence=Confidence(**conf), risk_flags=flags, policy_overrides=overrides, draft=draft,
            language=primary.language, rationale=primary.rationale,
            model_votes=[{f: getattr(v, f) for f in ("category", "priority", "product_area", "deflectable")} for v in votes],
            telemetry={"latency_ms": int((time.perf_counter() - t0) * 1000),
                       "models": sorted({m.model for m in metas}), "cache_hits": sum(m.cache_hit for m in metas),
                       "sla_first_response": policy.SLA[labels["priority"]], "kb_query": primary.kb_query,
                       "kb_queries": sorted({v.kb_query for v in votes}),
                       "retrieval": self.retrieval_label,
                       "redactions": g.findings, "injection_hits": g.injection_hits},
        )

    # ------------------------------------------------------------ batch
    async def run(self, tickets: list[Ticket], progress=None) -> list[TicketResult]:
        results: dict[str, TicketResult] = {}

        async def guarded(t: Ticket):
            try:
                r = await self.process(t)
            except LLMAuthError:
                raise
            except Exception as e:  # noqa: BLE001 - one bad ticket must never kill the batch
                labels = policy.rules_fallback(t.subject, t.body, [])
                r = TicketResult(ticket_id=t.ticket_id, **labels, action="route_to_human",
                                 route_to="Tier 1 - Needs clarification", needs_human_review=True,
                                 review_reasons=["internal error"], escalation_reason="Internal processing error",
                                 confidence=Confidence(tier="low", score=0.0, field_agreement={}, samples=0,
                                                       reasons=["internal error"]),
                                 risk_flags=[], policy_overrides=[], error=f"{type(e).__name__}: {e}")
            results[t.ticket_id] = r
            if progress:
                progress(r)

        if not tickets:
            return []
        # Warm-up: one ticket alone writes the static prefix into the provider's cache,
        # then the rest fan out (bounded by the client semaphore).
        await guarded(tickets[0])
        await asyncio.gather(*[guarded(t) for t in tickets[1:]])
        out = [results[t.ticket_id] for t in tickets]
        link_related(tickets, out)
        return out


def link_related(tickets: list[Ticket], results: list[TicketResult], window_h: int = 72) -> None:
    """Cheap incident clustering: same org + same product area + problem category within a window."""
    def ts(t: Ticket):
        try:
            return datetime.fromisoformat(t.created_at.replace("Z", "+00:00"))
        except ValueError:
            return None
    rows = [(t, r, ts(t)) for t, r in zip(tickets, results)]
    for t, r, when in rows:
        if r.category not in ("bug_defect", "data_issue"):
            continue
        for t2, r2, w2 in rows:
            if t2.ticket_id == t.ticket_id or r2.product_area != r.product_area:
                continue
            if t2.customer_org != t.customer_org or r2.category not in ("bug_defect", "data_issue"):
                continue
            if when and w2 and abs(when - w2) > timedelta(hours=window_h):
                continue
            if t2.ticket_id not in r.related_tickets:
                r.related_tickets.append(t2.ticket_id)
        if r.related_tickets and "possible_duplicate_or_incident" not in r.risk_flags:
            r.risk_flags.append("possible_duplicate_or_incident")
