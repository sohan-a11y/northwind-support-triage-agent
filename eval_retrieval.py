"""Offline retrieval comparison: BM25 vs dense vs hybrid (RRF), raw vs rewritten query.

No LLM calls. Gold = hand-labelled KB sections (data/retrieval_gold.csv) and the KB
article (`expected_kb` in data/silver_labels.csv); the rewritten query (`kb_query`) and predicted product area are
read from a results file produced by run.py.

    python eval_retrieval.py [--results results/results.json]

Writes results/eval/retrieval_report.md and .json.
"""
from __future__ import annotations

import argparse
import sys
import csv
import json
from pathlib import Path

from triage.config import Settings
from triage.io import load_tickets
from triage.kb import KBIndex
from triage.retrieval import build_retriever

ROOT = Path(__file__).parent
DEPTH = 8


def file_of(sid: str) -> str:
    return sid.split("#")[0].split("/")[-1]


def metrics(ranked: list[list[str]], gold: list[set[str]]) -> dict:
    """hit@k / MRR where an item counts if it is in the ticket's gold set."""
    h1 = h3 = rr = 0.0
    for items, g in zip(ranked, gold):
        pos = next((i for i, x in enumerate(items) if x in g), None)
        if pos is not None:
            h1 += pos < 1
            h3 += pos < 3
            rr += 1 / (pos + 1)
    n = len(gold) or 1
    return {"hit@1": round(h1 / n, 3), "hit@3": round(h3 / n, 3), "mrr": round(rr / n, 3), "n": len(gold)}


def sec_of(sid: str) -> str:
    return sid.split("/")[-1]


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # never crash on a non-UTF-8 console (e.g. Windows cp1252)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(ROOT / "results" / "results.json"))
    ap.add_argument("--out", default=str(ROOT / "results" / "eval"))
    a = ap.parse_args()
    s = Settings()
    kb = KBIndex(s.kb_dir)
    tickets = {t.ticket_id: t for t in load_tickets(s.data_dir / "tickets.json")[0]}
    res = {r["ticket_id"]: r for r in json.loads(Path(a.results).read_text(encoding="utf-8"))["results"]}
    gold = [r for r in csv.DictReader(open(s.data_dir / "silver_labels.csv", encoding="utf-8")) if r["expected_kb"]]
    sec_gold = {r["ticket_id"]: set(r["gold_sections"].split("|"))
                for r in csv.DictReader(open(s.data_dir / "retrieval_gold.csv", encoding="utf-8"))}

    hybrid = build_retriever(kb, "hybrid", k=DEPTH, cache_dir=s.embed_cache_dir, embed_model=s.embed_model)
    if hybrid.dense is None:
        raise SystemExit("dense leg unavailable: pip install -r requirements-ml.txt")
    bm25_only = build_retriever(kb, "bm25", k=DEPTH)

    rows = []
    for g in gold:
        t = tickets[g["ticket_id"]]
        r = res.get(t.ticket_id, {})
        rows.append({"id": t.ticket_id, "gold": g["expected_kb"], "gold_secs": sec_gold.get(t.ticket_id, set()), "raw": f"{t.subject}\n{t.body}",
                     "rewritten": f"{(r.get('telemetry') or {}).get('kb_query', '')} {t.subject}".strip(),
                     "area": r.get("product_area"), "lang": r.get("language", "en")})
    missing = sum(1 for x in rows if x["rewritten"] == tickets[x["id"]].subject)

    def ids(docs):
        return [d.metadata["id"] for d in docs]

    def fused(fusion, lex, sem, area=None, boost=0.0):
        hybrid.fusion, hybrid.area_boost = fusion, boost
        return ids(hybrid.search(lex, sem, area=area, k=DEPTH))

    configs = {
        "bm25 / raw": lambda x: ids(bm25_only.search(x["raw"], k=DEPTH)),
        "bm25 / rewritten": lambda x: ids(bm25_only.search(x["rewritten"], k=DEPTH)),
        "dense / raw": lambda x: ids(hybrid.dense.invoke(x["raw"])),
        "dense / rewritten": lambda x: ids(hybrid.dense.invoke(x["rewritten"])),
        "hybrid RRF / raw+raw": lambda x: fused("rrf", x["raw"], x["raw"]),
        "hybrid RRF / rewritten+raw": lambda x: fused("rrf", x["rewritten"], x["raw"]),
        "hybrid convex / raw+raw": lambda x: fused("convex", x["raw"], x["raw"]),
        "hybrid convex / rewritten+raw (production)": lambda x: fused("convex", x["rewritten"], x["raw"]),
        "hybrid convex / rewritten+raw + area boost 0.15 (ablation)":
            lambda x: fused("convex", x["rewritten"], x["raw"], x["area"], 0.15),
    }
    gold_files = [{x["gold"]} for x in rows]
    sec_rows = [i for i, x in enumerate(rows) if x["gold_secs"]]
    table, per_ticket = {}, {x["id"]: {"gold": sorted(x["gold_secs"]) or x["gold"]} for x in rows}
    for name, fn in configs.items():
        ranked = [fn(x) for x in rows]
        table[name] = {"article": metrics([[file_of(i) for i in rk] for rk in ranked], gold_files),
                       "section": metrics([[sec_of(rk_i) for rk_i in ranked[i]] for i in sec_rows],
                                          [rows[i]["gold_secs"] for i in sec_rows])}
        for x, rk in zip(rows, ranked):
            per_ticket[x["id"]][name] = sec_of(rk[0]) if rk else None

    # ---- multilingual stress: same tickets translated (frozen file), raw query only,
    # i.e. what retrieval sees when there is no English rewrite to lean on.
    ml_path = s.data_dir / "retrieval_multilingual.json"
    ml_table: dict[str, dict] = {}
    if ml_path.exists():
        ml = json.loads(ml_path.read_text(encoding="utf-8"))
        ml_cfg = {
            "bm25": lambda q: ids(bm25_only.search(q, k=DEPTH)),
            "dense": lambda q: ids(hybrid.dense.invoke(q)),
            "hybrid RRF": lambda q: fused("rrf", q, q),
            "hybrid convex": lambda q: fused("convex", q, q),
        }
        langs = sorted({lang for v in ml.values() for lang in v})
        for lang in ["en"] + langs:
            qs, gs = [], []
            for i in sec_rows:
                x = rows[i]
                if lang == "en":
                    qs.append(x["raw"])
                elif lang in ml.get(x["id"], {}):
                    d = ml[x["id"]][lang]
                    qs.append(f"{d['subject']}\n{d['body']}")
                else:
                    continue
                gs.append(x["gold_secs"])
            for name, fn in ml_cfg.items():
                ml_table.setdefault(lang, {})[name] = metrics([[sec_of(i) for i in fn(q)] for q in qs], gs)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "retrieval_report.json").write_text(json.dumps(
        {"metrics": table, "multilingual": ml_table, "per_ticket": per_ticket}, indent=2), encoding="utf-8")
    lines = ["# Retrieval comparison (offline, no LLM calls)", "",
             f"{len(rows)} tickets with a gold KB article (silver labels) and hand-labelled gold sections "
             f"(`data/retrieval_gold.csv`, 41 sections in the KB). **Section** = a gold section is retrieved; "
             f"**article** = any section of the gold article is. Depth {DEPTH}. "
             f"Embeddings: `{s.embed_model}` (ONNX int8, CPU).",
             "Rewritten = the model's English `kb_query` + subject from the triage stage."
             + (f" ({missing} tickets had no kb_query in the results file and fall back to subject.)" if missing else ""),
             "", "| config | section hit@1 | section hit@3 | section MRR | article hit@1 | article hit@3 |",
             "|---|---|---|---|---|---|"]
    for name, m in table.items():
        sm, am = m["section"], m["article"]
        lines.append(f"| {name} | {sm['hit@1']:.2f} | {sm['hit@3']:.2f} | {sm['mrr']:.2f} | "
                     f"{am['hit@1']:.2f} | {am['hit@3']:.2f} |")
    if ml_table:
        lines += ["", "## Multilingual stress test (raw ticket text, no English rewrite)", "",
                  "The same tickets translated by the model into other languages (frozen in "
                  "`data/retrieval_multilingual.json`), scored on section hit@1 / hit@3.", "",
                  "| language | BM25 | dense | hybrid RRF | hybrid convex |", "|---|---|---|---|---|"]
        for lang, m in ml_table.items():
            lines.append(f"| {lang} | " + " | ".join(
                f"{m[c]['hit@1']:.2f} / {m[c]['hit@3']:.2f}" for c in ml_cfg) + " |")
    lines += ["", "## Tickets where configurations disagree at rank 1", "",
              "| ticket | gold | bm25 / raw | bm25 / rewritten | dense / raw | production |", "|---|---|---|---|---|---|"]
    prod = "hybrid convex / rewritten+raw (production)"
    for tid, p in per_ticket.items():
        tops = {p["bm25 / rewritten"], p["dense / raw"], p[prod], p["bm25 / raw"]}
        if len(tops) > 1:
            g = " or ".join(p["gold"]) if isinstance(p["gold"], list) else p["gold"]
            lines.append(f"| {tid} | {g} | {p['bm25 / raw']} | {p['bm25 / rewritten']} | {p['dense / raw']} | {p[prod]} |")
    (out / "retrieval_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
