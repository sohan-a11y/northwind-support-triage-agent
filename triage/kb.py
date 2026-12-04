"""Knowledge base: header-aware chunking + SQLite FTS5 (BM25) retrieval.

Design notes
* Chunks are KB *sections* (### / #### headings), so tables (error codes, roles,
  statuses) stay intact and every citation is a stable, human-checkable anchor.
* Lexical BM25 is the right default at this size (~40 sections): support queries
  hinge on exact tokens (I-104, 401, "Match All", POST /v1/invoices/resend).
* Multilingual and paraphrase recall come from the Stage-A LLM writing an English
  `kb_query` (query rewriting) rather than a local embedding model: zero extra RAM,
  no model download, and it handles Spanish (T-1016) out of the box.
  A dense leg (fastembed / pgvector) is a drop-in addition once the KB grows; see WRITEUP.
* Small soft boost when a section's article matches the predicted product_area.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

FILE_AREA = {
    "01-account-access-and-users.md": "account_admin",
    "02-invoicing.md": "invoicing",
    "03-bank-feeds.md": "bank_feeds",
    "04-payment-alerts-and-holds.md": "payments",
    "05-data-imports.md": "data_import",
    "06-reports-and-exports.md": "reports_exports",
    "07-api-and-webhooks.md": "api_webhooks",
    "08-support-policies.md": "general",
}

_STOP = set("""a an and are as at be but by can do does for from has have how i if in into is it its
me my no not of on or our please so that the their them then there these they this to us was we what
when where which who why will with you your hi hello thanks thank get got just about also any would
could should need want""".split())


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


@dataclass
class Section:
    id: str            # kb/02-invoicing.md#recurring-invoices
    file: str
    article: str
    heading: str
    text: str          # markdown incl. heading path
    area: str


def load_sections(kb_dir: Path) -> list[Section]:
    out: list[Section] = []
    for f in sorted(kb_dir.glob("*.md")):
        lines = f.read_text(encoding="utf-8").splitlines()
        article = lines[0].lstrip("# ").strip() if lines else f.stem
        area = FILE_AREA.get(f.name, "general")
        cur_head, parent, buf = "Overview", None, []

        def flush():
            body = "\n".join(buf).strip()
            if body:
                path = f"{article} > {parent} > {cur_head}" if parent and parent != cur_head else f"{article} > {cur_head}"
                out.append(Section(f"kb/{f.name}#{_slug(cur_head)}", f.name, article, cur_head,
                                   f"## {path}\n{body}", area))

        for ln in lines[1:]:
            m = re.match(r"^(#{2,4})\s+(.*)", ln)
            if m:
                flush()
                buf = []
                level, title = len(m.group(1)), m.group(2).strip()
                if level <= 3:
                    parent = title
                cur_head = title
                continue
            buf.append(ln)
        flush()
    return out


def kb_hash(kb_dir: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(kb_dir.glob("*.md")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


class KBIndex:
    def __init__(self, kb_dir: Path):
        self.kb_dir = kb_dir
        self.sections = load_sections(kb_dir)
        self.by_id = {s.id: s for s in self.sections}
        self.sha = kb_hash(kb_dir)
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.execute("CREATE VIRTUAL TABLE s USING fts5(id UNINDEXED, heading, text, tokenize='porter unicode61')")
        self.db.executemany("INSERT INTO s(id, heading, text) VALUES (?,?,?)",
                            [(s.id, s.heading, s.text) for s in self.sections])

    def full_text(self) -> str:
        parts = []
        for f in sorted(self.kb_dir.glob("*.md")):
            parts.append(f"<kb_article file=\"kb/{f.name}\">\n{f.read_text(encoding='utf-8').strip()}\n</kb_article>")
        return "\n\n".join(parts)

    @staticmethod
    def _fts_query(text: str) -> str:
        toks = re.findall(r"[A-Za-z0-9]+(?:[-_/.][A-Za-z0-9]+)*", text)
        terms, seen = [], set()
        for t in toks:
            tl = t.lower()
            if tl in _STOP or (len(tl) < 2 and not tl.isdigit()):
                continue
            if tl not in seen:
                seen.add(tl)
                terms.append('"' + t.replace('"', "") + '"')
        return " OR ".join(terms[:64])

    def search(self, query: str, area: str | None = None, k: int = 3) -> list[dict]:
        q = self._fts_query(query)
        if not q:
            return []
        rows = self.db.execute(
            "SELECT id, bm25(s, 2.0, 1.0) AS r FROM s WHERE s MATCH ? ORDER BY r LIMIT 20", (q,)).fetchall()
        scored = []
        for sid, r in rows:
            sc = -r  # FTS5 bm25: lower is better
            if area and self.by_id[sid].area == area:
                sc *= 1.15
            scored.append((sid, sc))
        scored.sort(key=lambda x: -x[1])
        top = scored[:k]
        best = top[0][1] if top else 1.0
        return [{"id": sid, "score": round(sc, 3), "rel": round(sc / best, 3) if best else 0.0,
                 "text": self.by_id[sid].text} for sid, sc in top]

    def all_sections(self) -> list[dict]:
        return [{"id": s.id, "score": 1.0, "rel": 1.0, "text": s.text} for s in self.sections]
