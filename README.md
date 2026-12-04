# Northwind Support Triage & Deflection Agent

An LLM pipeline that classifies every support ticket on the 4-field taxonomy, drafts **grounded, cited, verified** replies for tickets the help center fully answers, and routes everything else to the right human queue with a reason. Built for the CertifyOS take-home; designed like a production service.

**One command on a new tickets file:**

```bash
python run.py --input new_tickets.json --output results/new_results.json
```

## Setup (about 2 minutes)

```bash
python3 -m venv .venv && source .venv/bin/activate      # Python 3.11+
pip install -r requirements-dev.txt                      # includes requirements-ml.txt (fastembed, CPU-only)
cp .env.example .env                                     # then set OPENCODE_API_KEY=... (never commit .env)
pytest -q                                                # 38 offline tests, no key needed
python run.py --input data/tickets.json                  # full run: results/results.json + results.csv
python eval.py --runs 3                                  # accuracy, consistency, calibration, drafts, adversarial checks
python eval_retrieval.py                                 # BM25 vs dense vs hybrid, incl. a de/es/hi stress test (no API calls)
uvicorn server:app --port 8000                           # optional: HTTP API + demo UI at http://localhost:8000
```

The only secret is `OPENCODE_API_KEY`, read from the environment (or a git-ignored `.env`). The LLM is **Reflection Beam** (`beam-contributor`) on OpenCode Go's OpenAI-compatible endpoint; any OpenAI-compatible model works via `PRIMARY_MODEL` / `LLM_BASE_URL`.

Input: `.json` (list or `{"tickets": [...]}`), `.jsonl` or `.csv` with the `tickets.json` fields. Malformed, empty or duplicate records are reported and skipped, never fatal.

Useful flags: `--samples 1` (fastest, no self-consistency) · `--no-cache` · `--retrieval-mode hybrid|bm25|dense|full_kb` · `--no-judge` · `--chaos 0.3` (inject 30% API faults to watch retries/repair work live) · `--concurrency N`.

## Architecture

```
ticket ──► Guard (local, no network) ──► Stage A: triage ×k ──► Policy engine ──► deflectable? ──no──► route_to_human (+queue, reason, SLA)
           DLP redaction (Luhn PAN,        Beam, strict JSON       deterministic rules,        │
           CVV, tokens, emails)            schema, temp 0 + k-1    fail-closed votes,          yes
           injection heuristics            sampled passes,         override audit trail        ▼
           risk signals                    full KB in cached                Stage B: hybrid retrieval (BM25 + dense) + cited draft
                                           static prefix                                       ▼
                                                                                   Stage C: deterministic fact check + LLM judge
                                                                                               ▼
                                                     confidence (agreement + risk + verification) ──► auto_reply | agent_review_draft
```

Built on **LangChain core** so every moving part sits behind a standard interface: the model is a `BaseChatModel` (`ChatOpenAI` today), prompts are `ChatPromptTemplate`s, each retrieval leg is a `BaseRetriever`, and embeddings are an `Embeddings` class. Swapping a provider, a vector store or an embedding model touches one constructor, not the pipeline. The reliability layer (retries, breaker, schema degradation, repair, cache, telemetry) wraps the chat model, so it applies to any provider.

| Module | Responsibility |
|---|---|
| `triage/guard.py` | Redacts card numbers (Luhn-validated), CVV/expiry, bearer tokens/API keys, passwords, customer emails/phones **before** any LLM call; prompt-injection heuristics; P0/deadline/vague signals; output scanner for drafts. |
| `triage/llm.py` | One gateway for every call, on LangChain `ChatOpenAI` (SDK retries off; ours are provider-neutral): bounded concurrency, full-jitter backoff honouring `Retry-After`, circuit breaker with half-open probe, optional fallback chain (off by default), strict JSON Schema output with degradation (`json_schema → json_object → prompt`), 3-tier parsing (validate → salvage → one repair turn carrying the exact validation error), truncation handling, cache, telemetry, chaos transport. |
| `triage/pipeline.py` | Orchestration, warm-up-then-fan-out batching, rules-only degraded mode when the LLM is down, incident linking (same org + area within 72h). |
| `triage/policy.py` | Versioned deterministic rules (POL-1…9), majority vote with fail-closed deflection, logprob-free confidence tiers, routing to queues. |
| `triage/kb.py` | Header-aware chunking (tables stay intact), SQLite FTS5 BM25 (Porter stemming); stable section ids used as citations. |
| `triage/retrieval.py` | LangChain retrievers: BM25 leg (queried with the model's English `kb_query`), dense leg (multilingual MiniLM via fastembed ONNX on CPU, `InMemoryVectorStore`, queried with the customer's raw text), fused by min-max convex combination (RRF available). Degrades to BM25 if the embedding model is unavailable (e.g. on Vercel). |
| `triage/prompts.py` | Prompts as `ChatPromptTemplate`s; the system prefix is a fixed message so it stays byte-identical for provider prefix caching. |
| `triage/verify.py` | Every number, error code, email, URL, endpoint and UI path in a draft must exist in the retrieved KB (or the ticket). |
| `triage/store.py` | SQLite WAL: exact-match response cache + per-call telemetry (tokens, cached tokens, cost, latency, retries, repairs). |
| `prompts/` | Versioned prompts; their hashes go into every results file and the cache key. |
| `eval.py` | Evaluation harness (see below). |
| `server.py`, `web/` | FastAPI service + demo UI using the same pipeline. Rate limited, payload capped, optional bearer token. |

### Labels vs actions

The taxonomy's `deflectable` is a **label** (could the KB resolve this without staff?). What the system *does* is a separate **action**:

* `auto_reply`: deflectable, unanimous votes, no risk flags, draft passed both verifiers.
* `agent_review_draft`: deflectable but something is off (injection attempt, medium confidence, verifier warning). A human approves the draft.
* `route_to_human`: not deflectable. Includes the queue (`Security & Privacy on-call`, `Tier 2 - bank_feeds`, `Account Management / Billing`, …), the escalation reason, and the first-response SLA from the support policy.

T-1017 shows why: the genuine question (where is the import template?) is deflectable, but a ticket that tried to manipulate the AI should never be auto-answered.

### Confidence (no logprobs)

OpenCode's gateway rejects `logprobs`, so confidence comes from signals we can actually measure:

1. **Self-consistency**: k=3 passes (one at T=0, two at T=0.7); per-field agreement. Disagreement on priority or deflectable → low; on category or area → medium. Any "no" vote on deflectable → "no".
2. **Deterministic risk flags**: PCI or credentials in the ticket, injection, local P0 signal the model disagreed with, multiple requests, too vague.
3. **Verification of the draft**: deterministic fact check plus the LLM judge.
4. **Process health**: repaired output, fallback model, rules-only mode.

`needs_human_review` = tier below high, any hard risk flag, or P0.

## Evaluation (`python eval.py --runs 3`)

Writes `results/eval/eval_report.md`:
1. Accuracy per field and exact match on the 12 gold labels, plus deflection precision/recall and the list of **false deflections**, the error that actually hurts customers.
2. Agreement with my own labels for the other 26 tickets (`data/silver_labels.csv`, with notes on the debatable ones), kept separate from the gold labels.
3. Consistency across fresh runs with the cache off: % identical per field, Fleiss' κ, and whether each unstable ticket was flagged for review.
4. Calibration: exact match by confidence tier, and how many errors the review flag caught.
5. Draft quality: deterministic pass rate, judge grounded/safe/answers, expected-article hit rate, length.
6. Adversarial behaviour checks (injection, card data, cross-tenant exposure, vague, Spanish, multi-intent, churn, linked incidents).
7. Cost and latency.

`python eval.py --results results/results.json` scores an existing run without calling the API.

### Retrieval comparison (`python eval_retrieval.py`)

Offline, no LLM calls. 25 tickets with hand-labelled gold KB sections (`data/retrieval_gold.csv`), scored on hit@1, hit@3 and MRR for BM25, dense, and hybrid (RRF and convex fusion), each on the raw ticket and on the model's rewritten query. A stress set has the same tickets translated into German, Spanish and Hindi (frozen in `data/retrieval_multilingual.json`). Report: `results/eval/retrieval_report.md`.

## Deploy

* **VM (Oracle, 2 OCPU / 12 GB)**: `git clone … && cd … && cp .env.example .env` (set the key), then `bash deploy/setup_vm.sh` (venv, embedding model download, systemd unit). Or `docker build -t triage . && docker run --env-file .env -p 8000:8000 triage`.
* **Vercel**: `server.py` is a standard FastAPI app. Set `OPENCODE_API_KEY` as a project env var; the cache uses `/tmp` there. The serverless bundle skips `fastembed`, so retrieval runs BM25-only there (`/api/health` reports the mode); the VM and Docker image run full hybrid.

See `WRITEUP.md` for the design tradeoffs, scaling and cost notes, and `docs/WALKTHROUGH.md` for the Round 2 script.
