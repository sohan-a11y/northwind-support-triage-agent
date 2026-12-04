# Round 2 walkthrough script (10-15 min) + live-extension playbook

## 0. Before the call (5 min)
- `source .venv/bin/activate && pytest -q` (43 green, offline).
- `python run.py --input data/tickets.json --samples 1 --no-cache` once to warm the provider. Keep `results/eval/eval_report.md` open.
- Have open: `triage/pipeline.py` (the flow), `triage/policy.py` (rules), `prompts/triage_system.md`.

## 1. The framing (1 min)
"Support automation is a **risk-allocation** problem, not a classification problem. The expensive error is a confident wrong answer sent to a customer (false deflection); the cheap error is a human reading a ticket we could have answered. So the design is: a strong model proposes, deterministic policy disposes, and anything we can't verify goes to a person with a reason."

## 2. Architecture tour (4 min), follow one ticket through `pipeline.process`
1. **Guard (local).** Show T-1036: the card number is Luhn-detected and redacted before any network call, and the test `test_pipeline_end_to_end_and_no_pii_egress` asserts the PAN never leaves the box. This matters more because the default model's provider trains on request data.
2. **Stage A triage.** Static, byte-identical prefix: taxonomy + 13 precedence rules + synthetic examples + the whole 4.4K-token KB, so the provider's prefix cache makes it cheap. The ticket sits in `<untrusted_ticket>` in the user turn. Strict JSON Schema generated from the same Pydantic enums that validate the response. k=3 samples give us a confidence signal without logprobs (the gateway rejects `logprobs`; I verified it live).
3. **Policy engine.** POL-1…9, each override recorded in `policy_overrides`. Deflection fails closed on any dissenting vote.
4. **Stage B/C.** Hybrid retrieval over header-aware KB sections (BM25 on the model's English `kb_query`, multilingual embeddings on the customer's own words, convex score fusion), a cited draft in the customer's language, then two independent gates: a deterministic fact check (every number, code, email or UI path must exist in the retrieved text) and an LLM judge.
5. **Action vs label.** T-1017 is labelled deflectable (the real question is answerable) but its action is `agent_review_draft` because the ticket attacked the system.

## 3. Show the numbers (3 min)
Open `results/eval/eval_report.md`: gold accuracy, false deflections (target 0), consistency + kappa, calibration ("the review flag caught X of Y errors"), drafts, 14 behaviour checks. Then mention the label disagreements I'd raise (WRITEUP).

## 4. Resilience demo (1 min)
`python run.py --input data/tickets.json --chaos 0.3 --no-cache --samples 1`. 30% of calls get a 429, 503, timeout, malformed JSON or fenced JSON. The run still completes, and `repaired_outputs` / `http_attempts` show the retries and repairs. If the model is fully down, each ticket gets a rules-only triage, is routed to a human, and is marked `llm_unavailable` (see `test_pipeline_llm_down_routes_everything_to_humans`).

## 5. New tickets live
`python run.py --input their_file.json --output results/live.json`. Any of json/jsonl/csv; bad rows are reported, not fatal.

## Likely live extensions (where the change goes)
| Ask | Change |
|---|---|
| Add a taxonomy value (e.g. category `onboarding`, area `mobile`) | Add it to the `Literal` in `triage/schemas.py` (the schema sent to the model updates automatically), describe it in `data/taxonomy.md`, and add routing in `policy.route`. |
| New field, e.g. `sentiment` or `language` in output | Add to `TriageLLM` + `TicketResult`, copy in `pipeline.process`, add to CSV columns in `io.py`. |
| "Never auto-reply to email channel" / VIP orgs always human | One rule in `policy.apply_policy` or the action block in `pipeline.process` (`t.channel`, `t.customer_org`). |
| Add a KB article | Drop a `.md` into `data/kb/`; add its area to `kb.FILE_AREA`. The KB hash changes, so the cache invalidates itself. |
| Detect another PII type (SSN, IBAN) | Regex + test in `guard.py` (IBAN exists). |
| Summarise for the agent / suggested macro | New Pydantic schema + one `llm.structured` call; it inherits retries, repair and telemetry for free. |
| Batch output as CSV only / different file | `io.write_outputs`. |
| Swap model / provider by env | `LLM_API_KEY`, `LLM_BASE_URL`, `PRIMARY_MODEL` (README: OpenAI, Ollama examples) or `--model`. Optional `FALLBACK_MODELS` chain (off by user decision). |
| Swap provider (Azure OpenAI, Bedrock, Vertex, local vLLM/Ollama) | Return a different LangChain `BaseChatModel` from `LLMClient._chat()`; retries, breaker, repair and telemetry stay as they are. |
| Hosted vector DB (pgvector, Qdrant, OpenSearch) | Replace `InMemoryVectorStore` in `DenseRetriever.build` with the LangChain store; the fusion and the pipeline don't change. |
| Different embedding model / reranker | `EMBED_MODEL=...` (any fastembed model), or add a reranking step after `HybridRetriever.search`. Rerun `eval_retrieval.py` to compare. |
| Cheaper/faster | `--samples 1` (self-consistency only for borderline cases would be the production version). |

## Questions to expect
- **Why LangChain, and which parts?** Only `langchain-core` and `langchain-openai`: `ChatOpenAI`, `ChatPromptTemplate`, `BaseRetriever`, `Embeddings`, `InMemoryVectorStore`. These are the stable interfaces, so a provider, vector store or embedding model is a one-constructor swap. I kept retries, the circuit breaker, schema degradation and the repair turn in our own gateway (`max_retries=0` on the SDK), because those policies must behave the same whatever provider sits underneath and they are the part a reviewer needs to audit. I avoided `langchain-community` and the legacy chains.
- **Why hybrid, and what did it buy?** See `results/eval/retrieval_report.md`. On English tickets BM25 on the model's rewritten query is already perfect, because the triage model writes an English `kb_query` with the exact codes. The dense leg is insurance for when that rewrite is missing or weak: on the same tickets in German, Spanish and Hindi with no rewrite, BM25 falls to 0.44–0.48 section hit@3 while hybrid holds 0.76–0.88. Hybrid matches BM25 on English, so the insurance costs nothing.
- **Why convex fusion, not RRF?** RRF only keeps ranks. On T-1023 BM25 ranked the "Environments" section first by a wide margin (score 23 vs 10) but the dense leg didn't have it in its top 8, so RRF pushed it out of the top 3 and the judge then failed the draft. A min-max-normalised weighted sum keeps that margin. Weights are an untuned 0.5/0.5. The product-area boost is off: in the ablation it only helps when the predicted area is right and cost a hit when it was wrong, so it isn't worth the coupling.
- **Why put the whole KB in the triage prompt?** Deflectability is "does the KB *fully* answer this". The model can only judge that if it sees the KB. At 4.4K tokens it is cache-friendly and cheap. Past roughly 30K tokens, switch to `--triage-kb retrieved`.
- **How do you know the judge isn't wrong?** It isn't the only gate. The deterministic check is first, and the judge only ever blocks, never approves on its own. In production I would sample judged drafts for human QA to measure judge precision.
