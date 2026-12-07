# Northwind Support Triage & Deflection Agent

An LLM pipeline that classifies every support ticket on the 4-field taxonomy, drafts **grounded, cited, verified** replies for tickets the help center fully answers, and routes everything else to the right human queue with a reason. Built for the CertifyOS take-home; designed like a production service.

**One command on a new tickets file:**

```bash
python run.py --input new_tickets.json --output results/new_results.json
```

## Reviewer quick start (use your own key)

**The default provider is OpenCode Go, which needs a Go subscription. If you don't have one, use any OpenAI-compatible key (second row below): it is three lines of configuration, no code change.**

The key is never stored in the repository: put yours in `.env` (copy `.env.example`). The key, `LLM_BASE_URL` and `PRIMARY_MODEL` must all belong to the same provider:

| your key | in `.env` |
|---|---|
| **OpenCode Go** (needs an OpenCode Go subscription; other OpenCode keys are rejected) | `LLM_API_KEY=<key>` (leave the other two lines as they are). The free default model also needs the privacy opt-in: console > settings > privacy |
| **OpenAI** | `LLM_API_KEY=sk-...` `LLM_BASE_URL=https://api.openai.com/v1` `PRIMARY_MODEL=gpt-4.1-mini` |
| **Any OpenAI-compatible API / local Ollama** | `LLM_BASE_URL=...` `PRIMARY_MODEL=...` (Ollama: `LLM_API_KEY=ollama`) |

Then check it before a full run. This makes one tiny call and, if something is wrong, says exactly what to change (it prints where the key came from, its length and a short fingerprint, never the key):

```bash
python run.py --check
```

## Setup (about 2 minutes, Python 3.11+)

**Fastest:** run the setup script. It creates `.venv`, installs everything, creates `.env` and asks for your API key (hidden input), then prints the key's length and a short fingerprint so you can check it without showing it.

```bash
bash setup.sh                    # macOS / Linux
.\setup.ps1                      # Windows PowerShell
```

Or do it by hand:

**macOS / Linux**

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt           # includes fastembed (CPU-only embeddings)
cp .env.example .env                          # then put your key in .env (never commit it)
pytest -q                                     # 49 offline tests, no key needed
python run.py --input data/tickets.json       # full run -> results/results.json + .csv
```

**Windows (PowerShell)**

```powershell
py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1
# if activation is blocked: Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
pip install -r requirements-dev.txt
Copy-Item .env.example .env                   # then put your key in .env
pytest -q
python run.py --input data\tickets.json
```

Then, on either OS:

```bash
python eval.py --runs 3          # accuracy, consistency, calibration, drafts, adversarial checks
python eval_retrieval.py         # BM25 vs dense vs hybrid, incl. a de/es/hi stress test (no API calls)
uvicorn server:app --port 8000   # optional: HTTP API + demo UI at http://localhost:8000
```

## Run with your own key / model

**Fastest path: paste your key, nothing else.** `Copy-Item .env.example .env` (or `cp`), set `LLM_API_KEY=` to your key, and run. The provider is picked from the key prefix:

| key looks like | provider | default model |
|---|---|---|
| `sk-proj-…` | OpenAI | `gpt-4.1-mini` |
| `sk-ant-…` | Anthropic (OpenAI-compatible endpoint) | `claude-haiku-5-5` |
| `sk-or-…` | OpenRouter | `openai/gpt-4.1-mini` |
| `gsk_…` | Groq | `llama-3.3-70b-versatile` |
| `AIza…` | Google Gemini | `gemini-2.5-flash` |
| anything else | OpenCode Go (needs a Go subscription) | `iceman-contributor-free` |

`run.py` prints the provider it chose on its first line. The key is only ever sent to that one provider. To override, set the variables below.

The model is configured by three environment variables (in `.env` or your shell); nothing else in the code is provider-specific.

| variable | default |
|---|---|
| `LLM_API_KEY` | *(required; `OPENCODE_API_KEY` also accepted)* |
| `LLM_BASE_URL` | `https://opencode.ai/inference/go/openai/v1` |
| `PRIMARY_MODEL` | `iceman-contributor-free` (Iceman Contributor Free) |

**Default, OpenCode Go + Iceman Contributor Free ($0 per call).** This endpoint needs a key from an OpenCode workspace with an active **OpenCode Go subscription** (a paid monthly plan). Without one, use the OpenAI or Ollama options below, which only change three variables. Set `LLM_API_KEY` to that key. Iceman trains on request data (not zero-retention), so OpenCode only serves it after you opt in under *console → settings → privacy*. This repo redacts card numbers, credentials and contact details locally before any call, but don't send real customer data to a training endpoint.

**Any OpenAI-compatible API**, for example OpenAI itself:

```bash
LLM_API_KEY=sk-...  LLM_BASE_URL=https://api.openai.com/v1  PRIMARY_MODEL=gpt-4.1-mini  python run.py --input data/tickets.json
```

**A local model with Ollama** (no key, nothing leaves the machine):

```bash
ollama pull qwen2.5:7b
LLM_API_KEY=ollama  LLM_BASE_URL=http://localhost:11434/v1  PRIMARY_MODEL=qwen2.5:7b  python run.py --input data/tickets.json --samples 1
```

On Windows set the variables first, e.g. `$env:LLM_BASE_URL="http://localhost:11434/v1"`, or put them in `.env`.

*Tested:* the local path was run end to end through these same variables against a llama.cpp server (the engine Ollama wraps) on port 11434 with Qwen2.5-3B on CPU. It answers strict JSON-Schema requests with an error, so the client fell back to JSON mode automatically and both tickets were triaged. The card number in T-1036 was redacted before the call, and the 3B model's weaker label on T-1038 sent it to a human rather than to the customer. Expect about 3 minutes per call on a laptop CPU at this prompt size; use a GPU or a hosted model for full runs.

### Getting `401 from provider`?

The provider rejected the key. That is a key/provider mismatch, not a code bug (the 43 tests and `eval_retrieval.py` run without any key). `run.py` prints where the key was loaded from, plus the provider URL and model. Check, in this order:

1. **The key matches the provider.** An OpenAI or other non-OpenCode key sent to the default OpenCode URL is always rejected. Set `LLM_BASE_URL` and `PRIMARY_MODEL` for your provider (see above).
2. **The default URL is OpenCode Go.** `https://opencode.ai/inference/go/...` only accepts keys from an OpenCode workspace with an active **Go subscription**. A pay-as-you-go OpenCode key is a different plan, and OpenCode's free models answer only inside the OpenCode app itself. Without Go, use any OpenAI-compatible provider instead, for example `LLM_BASE_URL=https://api.openai.com/v1` and `PRIMARY_MODEL=gpt-4.1-mini`, or a local Ollama model.
3. **No stale key overriding `.env`.** A shell or system `LLM_API_KEY` variable wins over `.env`. On Windows: `Remove-Item Env:LLM_API_KEY`, and `[Environment]::SetEnvironmentVariable('LLM_API_KEY',$null,'User')` to remove it for good.
4. **The key is current.** A revoked or rotated key gives 401. `.env` is git-ignored on purpose: each machine needs its own copy with a valid key.

If a provider rejects strict JSON-Schema output, the client automatically falls back to JSON mode and then to prompt-only JSON, and still validates every response. Smaller local models will be less accurate than the default; the guardrails, policy rules and fail-closed routing still apply.

Input: `.json` (list or `{"tickets": [...]}`), `.jsonl` or `.csv` with the `tickets.json` fields. Malformed, empty or duplicate records are reported and skipped, never fatal.

Useful flags: `--samples 1` (fastest, no self-consistency) · `--no-cache` · `--retrieval-mode hybrid|bm25|dense|full_kb` · `--no-judge` · `--chaos 0.3` (inject 30% API faults to watch retries/repair work live) · `--concurrency N`.

## Troubleshooting

* **`ModuleNotFoundError: No module named 'langchain_core'`**: the virtual environment isn't active. Run `source .venv/bin/activate` (macOS / Linux) or `.\.venv\Scripts\Activate.ps1` (Windows) from the project folder, in every new terminal. The prompt should start with `(.venv)`. Without activating, use `.venv/bin/python` or `.\.venv\Scripts\python.exe` directly.
* **`401 from provider`**: run `python run.py --check`: it tests the key and tells you what to change (including when the key belongs to a different provider than `LLM_BASE_URL`). A failed run prints the same diagnosis. By hand, check in this order:
  1. `.env` is not part of the repository (git ignores it, so a fresh clone has an empty `LLM_API_KEY=`). Put your key on that line, or run the setup script.
  2. A key set as an environment variable beats `.env`. Look for `LLM_API_KEY` (and `OPENCODE_API_KEY`) in your shell and in the Windows user and system variables, and remove them.
  3. Compare the key you use with the one that works without showing it: `python -c "import hashlib;from triage.config import Settings;s=Settings();print(len(s.api_key), hashlib.sha256(s.api_key.encode()).hexdigest()[:8], s.base_url, s.models)"` prints its length and the start of its hash. Characters such as `_` and `-` are often changed when a key is copied from a chat window, so copy the `.env` file itself.
  4. `PRIMARY_MODEL` must be a model your key can use, and `LLM_BASE_URL` must match your provider.
* **Port already in use**: pick another, e.g. `uvicorn server:app --port 8002`.
* Never commit `.env` or paste a key into an issue, chat or commit message. Rotate any key that has been shared.

## Architecture

```
ticket ──► Guard (local, no network) ──► Stage A: triage ×k ──► Policy engine ──► deflectable? ──no──► route_to_human (+queue, reason, SLA)
           DLP redaction (Luhn PAN,        Iceman, strict JSON     deterministic rules,        │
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
* **Vercel**: `server.py` is a standard FastAPI app. Set `LLM_API_KEY` (or `OPENCODE_API_KEY`) as a project env var; the cache uses `/tmp` there. The serverless bundle skips `fastembed`, so retrieval runs BM25-only there (`/api/health` reports the mode); the VM and Docker image run full hybrid.

See `WRITEUP.md` for the design tradeoffs, scaling and cost notes, and `docs/WALKTHROUGH.md` for the Round 2 script.


.\.venv\Scripts\Activate.ps1
python run.py --input data\tickets.json --samples 1 --no-cache


# Failure handling: 30% of API calls fail on purpose
python run.py --input data\tickets.json --samples 1 --no-cache --chaos 0.3

# Retrieval comparison, no key needed, takes about 50 seconds
python eval_retrieval.py

# Web UI, then open http://localhost:8002
uvicorn server:app --port 8002