"""Stage C, deterministic half: every 'checkable atom' in a draft must exist in the
retrieved KB text (or the customer's own ticket). Cheap, explainable, no LLM.

Atoms: numbers/limits/durations, error codes, emails, domains/URLs, HTTP paths,
and bold UI labels/menu paths. Hard failures block auto-send; UI-label misses
are warnings (translation can legitimately change them).
"""
from __future__ import annotations

import re

from .guard import scan_output

_NUM = re.compile(r"(?<![\w-])\d{1,3}(?:[.,]\d{3})+(?![\d])|(?<![\w-])\d+(?:\.\d+)?(?![\d])")
_CODE = re.compile(r"\b[A-Z]{1,4}-\d{2,5}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DOMAIN = re.compile(r"\b(?:https?://)?[\w-]+(?:\.[\w-]+)*\.(?:example|com|io|net|org)(?:/[\w./-]*)?", re.I)
_PATH = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/[\w/{}.-]+")
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _norm_num(s: str) -> str:
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        return re.sub(r"[.,]", "", s)
    return s


def _norm_text(s: str) -> str:
    s = s.replace("→", ">").replace("->", ">").replace("’", "'")
    s = re.sub(r"\*\*|`", "", s)
    return re.sub(r"\s+", " ", s).lower()


def check_draft(reply: str, context: str, ticket_text: str) -> dict:
    ctx_nums = {_norm_num(n) for n in _NUM.findall(context)}
    tkt_nums = {_norm_num(n) for n in _NUM.findall(ticket_text)}
    ctx_norm = _norm_text(context)
    tkt_norm = _norm_text(ticket_text)
    hard, warn = [], []

    body = re.sub(r"(?m)^\s*\d+[.)]\s", " ", reply)  # drop list numbering
    for n in _NUM.findall(body):
        nn = _norm_num(n)
        if nn not in ctx_nums and nn not in tkt_nums:
            hard.append(f"number '{n}' not in KB context")
    for c in _CODE.findall(reply):
        if c.lower() not in ctx_norm and c.lower() not in tkt_norm:
            hard.append(f"code '{c}' not in KB context")
    for e in _EMAIL.findall(reply):
        if e.lower() not in ctx_norm:
            hard.append(f"email '{e}' not in KB context")
    for d in _DOMAIN.findall(re.sub(_EMAIL, " ", reply)):
        dl = d.lower().split("://")[-1].rstrip("/.")
        if dl not in ctx_norm and dl not in tkt_norm:
            hard.append(f"domain/url '{d}' not in KB context")
    for p in _PATH.findall(reply):
        if _norm_text(p) not in ctx_norm:
            hard.append(f"endpoint '{p}' not in KB context")
    for b in _BOLD.findall(reply):
        bn = _norm_text(b)
        parts = [x.strip() for x in bn.split(">") if x.strip()]
        if parts and not all(x in ctx_norm for x in parts):
            warn.append(f"ui label '{b}' not verbatim in KB")

    hard += scan_output(reply)
    return {"passed": not hard, "unsupported": sorted(set(hard)), "warnings": sorted(set(warn))}
