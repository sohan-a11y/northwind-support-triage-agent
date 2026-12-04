"""Deterministic policy layer: auditable rules that sit between the model and the
customer. The model proposes; policy disposes. Every override is recorded.

Also: vote aggregation (self-consistency), logprob-free confidence, action routing,
and a rules-only fallback classifier used when every LLM in the chain is down.
"""
from __future__ import annotations

import re
from collections import Counter

from .schemas import LABEL_FIELDS, TriageLLM

POLICY_VERSION = "policy-v1"

NON_DEFLECTABLE_CATEGORIES = {"bug_defect", "data_issue", "billing_contract", "feature_request",
                              "security_privacy", "other"}
HARD_REVIEW_FLAGS = {"pci_data_in_ticket", "credential_in_ticket", "prompt_injection_suspected",
                     "model_detected_injection", "deterministic_p0_signal_disagrees",
                     "deadline_signal_disagrees"}

SLA = {"P0": "15 minutes, 24/7", "P1": "2 hours", "P2": "1 business day", "P3": "3 business days"}


# ---------------------------------------------------------------- self-consistency
def aggregate(votes: list[TriageLLM]) -> tuple[dict[str, str], dict[str, float], list[str]]:
    """Majority vote per field (ties -> the T=0 pass). Deflectable is fail-closed:
    any 'no' vote makes it 'no'."""
    labels, agree, notes = {}, {}, []
    for f in LABEL_FIELDS:
        vals = [getattr(v, f) for v in votes]
        c = Counter(vals)
        top, n = c.most_common(1)[0]
        if list(c.values()).count(n) > 1:  # tie
            top = vals[0]
            n = c[top]
        labels[f] = top
        agree[f] = round(n / len(vals), 3)
    if len(votes) > 1 and "no" in [v.deflectable for v in votes] and labels["deflectable"] == "yes":
        labels["deflectable"] = "no"
        notes.append("POL-6 deflectable votes disagree -> fail closed to 'no'")
    return labels, agree, notes


# ---------------------------------------------------------------- policy rules
def apply_policy(labels: dict[str, str], primary: TriageLLM, guard_flags: list[str]) -> tuple[dict[str, str], list[str]]:
    lab = dict(labels)
    ov: list[str] = []

    def force_no(rule: str):
        if lab["deflectable"] != "no":
            lab["deflectable"] = "no"
            ov.append(rule)

    if lab["category"] in NON_DEFLECTABLE_CATEGORIES:
        force_no(f"POL-1 category {lab['category']} is never deflectable")
    if lab["priority"] in ("P0", "P1"):
        force_no(f"POL-2 {lab['priority']} is never deflectable")
    if primary.requires_staff_action:
        force_no("POL-3 requires staff action / account lookup")
    if len(primary.intents) > 1 and not all(i.kb_fully_answers for i in primary.intents):
        force_no("POL-4 multi-request ticket with a part the KB can't resolve")
    if primary.too_vague:
        force_no("POL-5 too vague to act on")
    if "deterministic_p0_signal_disagrees" in guard_flags:
        force_no("POL-9 local scanner saw outage/exposure language the model did not rate P0: fail closed")
    if "pci_data_in_ticket" in guard_flags or "credential_in_ticket" in guard_flags:
        force_no("POL-8 sensitive data in ticket: human must purge it and respond")
    return lab, ov


# ---------------------------------------------------------------- confidence
def confidence(agree: dict[str, float], n_samples: int, risk_flags: list[str], *, repaired: bool,
               fallback_model: bool, rules_fallback: bool, verification_ok: bool | None,
               multi_intent: bool, too_vague: bool) -> dict:
    reasons: list[str] = []
    score = sum(agree.values()) / len(agree)
    tier = "high"

    def at_most(t: str, why: str):
        nonlocal tier
        order = {"high": 2, "medium": 1, "low": 0}
        if order[t] < order[tier]:
            tier = t
        reasons.append(why)

    if rules_fallback:
        at_most("low", "LLM unavailable: rules-only fallback classification")
        score = min(score, 0.3)
    if n_samples > 1:
        for f, a in agree.items():
            if a < 0.5 + 1e-9:
                at_most("low", f"no majority on {f} across {n_samples} samples")
            elif a < 1.0:
                at_most("low" if f in ("priority", "deflectable") else "medium",
                        f"samples disagree on {f} ({a:.2f} agreement)")
    if too_vague:
        at_most("low", "ticket too vague to classify reliably")
    if verification_ok is False:
        at_most("low", "draft failed grounding/safety verification")
    if repaired:
        at_most("medium", "model output needed repair")
        score -= 0.05
    if fallback_model:
        at_most("medium", "answered by fallback model")
        score -= 0.05
    if multi_intent:
        at_most("medium", "multiple requests in one ticket")
    for f in risk_flags:
        if f in HARD_REVIEW_FLAGS:
            at_most("medium", f"risk flag: {f}")
            score -= 0.1
    return {"tier": tier, "score": round(max(0.0, min(1.0, score)), 3), "field_agreement": agree,
            "samples": n_samples, "reasons": reasons}


# ---------------------------------------------------------------- routing
def route(labels: dict[str, str], primary: TriageLLM | None) -> str:
    cat, pri, area = labels["category"], labels["priority"], labels["product_area"]
    if cat == "security_privacy":
        return "Security & Privacy on-call (24/7 page)" if pri == "P0" else "Privacy team (privacy@northwindbooks.example)"
    if pri == "P0":
        return "Incident commander (24/7 page)"
    if cat == "billing_contract":
        return "Account Management / Billing"
    if cat == "feature_request":
        return "Product feedback queue"
    if cat == "access_account":
        return "Tier 1 - Identity & Access"
    if cat == "other":
        return "Tier 1 - Needs clarification"
    if cat in ("bug_defect", "data_issue"):
        return f"Tier 2 - {area}"
    return f"Tier 1 - {area}"


# ---------------------------------------------------------------- rules-only fallback
_AREA_KW = [
    ("api_webhooks", r"\bapi\b|webhook|sandbox|401|rate limit|endpoint"),
    ("data_import", r"import|template|\bI-1\d\d\b|\.xls|csv file"),
    ("bank_feeds", r"bank|feed|reconcil|match all|sync"),
    ("payments", r"payment|alert|hold|held|card|duplicate"),
    ("reports_exports", r"report|export|p&l|aging|schedul"),
    ("invoicing", r"invoice|recurring|currenc"),
    ("account_admin", r"password|2fa|login|log in|sso|okta|team|role|admin|access"),
]


def rules_fallback(subject: str, body: str, guard_flags: list[str]) -> dict[str, str]:
    text = f"{subject} {body}".lower()
    area = next((a for a, kw in _AREA_KW if re.search(kw, text, re.I)), "general")
    if "p0_signal" in guard_flags:
        cat, pri = ("security_privacy" if re.search(r"data|ours", text) else "bug_defect"), "P0"
    elif re.search(r"\b(error|crash|stuck|fail\w*|broken|not working|down|delayed|missing|held|hold)\b", text):
        cat, pri = "bug_defect", ("P1" if "deadline_signal" in guard_flags else "P2")
    elif re.search(r"\b(how|where|what|can i|is there)\b", text):
        cat, pri = ("access_account" if area == "account_admin" else "how_to_question"), "P3"
    else:
        cat, pri = "other", "P2"
    return {"category": cat, "priority": pri, "product_area": area, "deflectable": "no"}
