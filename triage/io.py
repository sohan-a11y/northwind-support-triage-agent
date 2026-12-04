"""Input loading (JSON list / {"tickets": [...]} / JSONL / CSV) and output writing.

Bad records never crash a run: they are reported and skipped.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from pydantic import ValidationError

from .schemas import Ticket, TicketResult


def load_tickets(path: str | Path) -> tuple[list[Ticket], list[str]]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".csv":
        raw = list(csv.DictReader(text.splitlines()))
    else:
        stripped = text.strip()
        if stripped.startswith("[") or stripped.startswith("{"):
            data = json.loads(stripped)
            raw = data.get("tickets", [data]) if isinstance(data, dict) else data
        else:  # JSONL
            raw = [json.loads(line) for line in stripped.splitlines() if line.strip()]
    tickets, errors, seen = [], [], set()
    for i, rec in enumerate(raw):
        try:
            if not isinstance(rec, dict):
                raise ValueError("record is not an object")
            if "ticket_id" not in rec or rec.get("ticket_id") in (None, ""):
                rec = {**rec, "ticket_id": f"ROW-{i + 1}"}
            t = Ticket.model_validate(rec)
            if not (t.subject.strip() or t.body.strip()):
                raise ValueError("empty subject and body")
            if t.ticket_id in seen:
                errors.append(f"record {i}: duplicate ticket_id {t.ticket_id} skipped")
                continue
            seen.add(t.ticket_id)
            tickets.append(t)
        except (ValidationError, ValueError) as e:
            errors.append(f"record {i}: {str(e).splitlines()[0]}")
    return tickets, errors


CSV_COLS = ["ticket_id", "category", "priority", "product_area", "deflectable", "action", "route_to",
            "needs_human_review", "confidence_tier", "confidence_score", "risk_flags", "escalation_reason",
            "draft_reply", "citations"]


def write_outputs(results: list[TicketResult], meta: dict, out_path: str | Path) -> list[Path]:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = {"run": meta, "results": [r.model_dump() for r in results]}
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    csv_path = out.with_suffix(".csv")
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        for r in results:
            w.writerow({
                "ticket_id": r.ticket_id, "category": r.category, "priority": r.priority,
                "product_area": r.product_area, "deflectable": r.deflectable, "action": r.action,
                "route_to": r.route_to, "needs_human_review": r.needs_human_review,
                "confidence_tier": r.confidence.tier, "confidence_score": r.confidence.score,
                "risk_flags": ";".join(r.risk_flags), "escalation_reason": r.escalation_reason or "",
                "draft_reply": r.draft.reply if r.draft else "",
                "citations": ";".join(r.draft.citations) if r.draft else "",
            })
    return [out, csv_path]
