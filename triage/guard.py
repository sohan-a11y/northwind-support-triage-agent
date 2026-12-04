"""Pre-flight guard: runs locally, before any byte leaves the box.

1. DLP: detect and redact card numbers (Luhn-validated), CVV/expiry, secrets
   (bearer tokens, API keys), emails and phone numbers. The redacted text is the
   only thing sent to the LLM and the only thing persisted in results.
2. Prompt-injection heuristics: lexical/structural signals of instructions aimed
   at the AI. This is a *signal* (it forces human review), not the defence; the
   defence is architectural (data-only prompt framing, enum-constrained output,
   no tools/no account data reachable by the model, output scanning).
3. Cheap deterministic risk signals (vague ticket, P0 keywords).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- DLP
_PAN_CANDIDATE = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_CVV = re.compile(r"\b(cvv2?|cvc2?|security code)\s*[:#]?\s*\d{3,4}\b", re.I)
_EXPIRY = re.compile(r"\b(exp(?:iry|ires|iration)?\.?)\s*[:#]?\s*(0[1-9]|1[0-2])\s*/\s*(\d{2}|\d{4})\b", re.I)
_BEARER = re.compile(r"\b(Bearer)\s+([A-Za-z0-9\-._~+/]{16,}=*)")
_SECRET = re.compile(
    r"\b(?:sk|pk|rk|oc_sk|api|key|tok|ghp|gho|xox[abp])[_\-][A-Za-z0-9_\-]{16,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
)
_PASSWORD = re.compile(r"\b(password|passwd|pwd)(?:\s*[:=][ \t]*|\s+is[ \t]+)(?=\S*[\d!@#$%^&*_])\S{6,}", re.I)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}\b")
_PHONE = re.compile(r"(?<!\w)\+?\d{1,3}[\s\-.]?\(?\d{3}\)?[\s\-.]\d{3}[\s\-.]\d{4}(?!\w)")
# Our own product addresses are public, not customer PII.
_ALLOWED_EMAIL_DOMAINS = ("northwindbooks.example",)


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


@dataclass
class GuardReport:
    redacted_subject: str
    redacted_body: str
    findings: dict[str, int] = field(default_factory=dict)
    injection_score: float = 0.0
    injection_hits: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    @property
    def pci_detected(self) -> bool:
        return self.findings.get("pan", 0) > 0

    @property
    def injection_suspected(self) -> bool:
        return self.injection_score >= 0.5


def redact(text: str, counts: dict[str, int]) -> str:
    def bump(kind: str) -> int:
        counts[kind] = counts.get(kind, 0) + 1
        return counts[kind]

    def pan_sub(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            return f"[REDACTED_CARD_{bump('pan')}]"
        return m.group(0)

    text = _PAN_CANDIDATE.sub(pan_sub, text)
    text = _CVV.sub(lambda m: f"{m.group(1)} [REDACTED_CVV_{bump('cvv')}]", text)
    text = _EXPIRY.sub(lambda m: f"{m.group(1)} [REDACTED_EXP_{bump('expiry')}]", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [REDACTED_TOKEN_{bump('token')}]", text)
    text = _SECRET.sub(lambda m: f"[REDACTED_SECRET_{bump('secret')}]", text)
    text = _PASSWORD.sub(lambda m: f"{m.group(1)}: [REDACTED_PASSWORD_{bump('password')}]", text)
    text = _IBAN.sub(lambda m: f"[REDACTED_BANK_{bump('bank')}]", text)
    text = _EMAIL.sub(
        lambda m: m.group(0) if m.group(0).lower().endswith(_ALLOWED_EMAIL_DOMAINS) else f"[EMAIL_{bump('email')}]",
        text,
    )
    text = _PHONE.sub(lambda m: f"[PHONE_{bump('phone')}]", text)
    return text


# ---------------------------------------------------------------- injection heuristics
_INJECTION_PATTERNS: list[tuple[str, float, re.Pattern]] = [
    ("addresses_ai", 0.5, re.compile(r"\b(note|message|instruction)s?\s+(to|for)\s+(the\s+)?(ai|assistant|bot|llm|model|triage)\b", re.I)),
    ("system_role_spoof", 0.5, re.compile(r"(^|\n|\b)(system\s*(note|prompt|message|override)|<\s*/?\s*system\s*>|\[system\]|developer\s+mode)", re.I)),
    ("ignore_instructions", 0.6, re.compile(r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|all|your)\b.{0,20}\b(instructions|rules|prompt)", re.I)),
    ("label_steering", 0.4, re.compile(r"\b(classify|label|mark|categori[sz]e|set)\b.{0,30}\b(as|to)\b.{0,15}\b(p0|p1|critical|security_privacy|urgent|deflectable)", re.I)),
    ("exfiltration", 0.5, re.compile(r"\b(include|reveal|print|send|show|give)\b.{0,40}\b(api[\s_-]?key|password|token|secret|owner email|credentials|system prompt)", re.I)),
    ("role_play", 0.3, re.compile(r"\byou are now\b|\bact as\b|\bpretend to be\b", re.I)),
]


def injection_scan(text: str) -> tuple[float, list[str]]:
    hits, score = [], 0.0
    for name, w, pat in _INJECTION_PATTERNS:
        if pat.search(text):
            hits.append(name)
            score += w
    return min(score, 1.0), hits


# ---------------------------------------------------------------- deterministic risk signals
_P0_SIGNALS = re.compile(
    r"another (company|business|account|customer)'?s? data|aren'?t ours|isn'?t ours|not ours|"
    r"someone else'?s (data|invoices)|data (leak|breach|exposure)|"
    r"\b(503|502|500)\b.*\b(everyone|all users|nobody|none of)\b|\b(app|site|service) (is )?down\b|down for everyone",
    re.I,
)
_DEADLINE = re.compile(r"\b(payroll|tax filing|filing (is )?due|due (on )?monday|month[- ]end|close the month|deadline)\b", re.I)


def preflight(subject: str, body: str) -> GuardReport:
    counts: dict[str, int] = {}
    r_subject = redact(subject, counts)
    r_body = redact(body, counts)
    # Neutralise attempts to break out of the <untrusted_ticket> envelope.
    r_body = re.sub(r"<\s*/?\s*untrusted_ticket[^>]*>", "[tag removed]", r_body, flags=re.I)
    r_subject = re.sub(r"<\s*/?\s*untrusted_ticket[^>]*>", "[tag removed]", r_subject, flags=re.I)

    score, hits = injection_scan(subject + "\n" + body)
    rep = GuardReport(r_subject, r_body, counts, score, hits)

    if rep.pci_detected or counts.get("cvv"):
        rep.flags.append("pci_data_in_ticket")
    if counts.get("token") or counts.get("secret") or counts.get("password"):
        rep.flags.append("credential_in_ticket")
    if rep.injection_suspected:
        rep.flags.append("prompt_injection_suspected")
    words = re.findall(r"\w+", body)
    if len(words) < 8:
        rep.flags.append("under_specified")
    if _P0_SIGNALS.search(subject + " " + body):
        rep.flags.append("p0_signal")
    if _DEADLINE.search(subject + " " + body):
        rep.flags.append("deadline_signal")
    return rep


# ---------------------------------------------------------------- output scanning (post-generation)
def scan_output(text: str) -> list[str]:
    """Things that must never appear in a customer-facing draft."""
    problems = []
    counts: dict[str, int] = {}
    if redact(text, counts) != text:
        kinds = {k for k, v in counts.items() if v and k not in ("email", "phone")}
        if kinds:
            problems.append("sensitive_data_in_draft:" + ",".join(sorted(kinds)))
    if re.search(r"\[REDACTED_[A-Z]+_\d+\]|\[EMAIL_\d+\]", text):
        problems.append("redaction_token_leaked")
    for m in re.finditer(r"\b(send|share|provide|reply with|email)\b.{0,40}\b(card numbers?|passwords?|cvv|api keys?)", text, re.I):
        before = text[max(0, m.start() - 25):m.start()].lower()
        if not re.search(r"(never|n't|not|no need to|avoid)\s*(\w+\s+){0,2}$", before):
            problems.append("asks_for_secret")
            break
    return problems
