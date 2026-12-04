# Round 2 walkthrough script (10-15 min) + live-extension playbook

## 0. Before the call (5 min)
- `source .venv/bin/activate && pytest -q` (35 green, offline).
- `python run.py --input data/tickets.json --samples 1 --no-cache` once to warm the provider. Keep `results/eval/eval_report.md` open.
- Have open: `triage/pipeline.py` (the flow), `triage/policy.py` (rules), `prompts/triage_system.md`.

## 1. The framing (1 min)
"Support automation is a **risk-allocation** problem, not a classification problem. The expensive error is a confident wrong answer sent to a customer (false deflection); the cheap error is a human reading a ticket we could have answered. So the design is: a strong model proposes, deterministic policy disposes, and anything we can't verify goes to a person with a reason."

## 2. Architecture tour (4 min), follow one ticket through `pipeline.process`
1. **Guard (local).** Show T-1036: the card number is Luhn-detected and redacted before any network call, and the test `test_pipeline_end_to_end_and_no_pii_egress` asserts the PAN never leaves the box. This matters more because Beam's provider trains on request data.
2. **Stage A triage.** Static, byte-identical prefix: taxonomy + 13 precedence rules + synthetic examples + the whole 4.4K-token KB, so the provider's prefix cache makes it cheap. The ticket sits in `<untrusted_ticket>` in the user turn. Strict JSON Schema generated from the same Pydantic enums that validate the response. k=3 samples give us a confidence signal without logprobs (the gateway rejects `logprobs`; I verified it live).
3. **Policy engine.** POL-1…9, each override recorded in `policy_overrides`. Deflection fails closed on any dissenting vote.
4. **Stage B/C.** BM25 over header-aware KB sections, a cited draft in the customer's language, then two independent gates: a deterministic fact check (every number, code, email or UI path must exist in the retrieved text) and an LLM judge.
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
| Swap model | `PRIMARY_MODEL=...` or `--model`. Optional `FALLBACK_MODELS` chain (off by user decision). |
| Cheaper/faster | `--samples 1` (self-consistency only for borderline cases would be the production version). |

## Questions to expect
- **Why not LangChain?** About 600 lines of plain Python is simpler to audit than a framework. Every failure mode (retries, schema, repair, cache) lives in one 300-line gateway I can explain line by line.
- **Why BM25 and not embeddings?** 41 sections, exact-token queries (I-104, 401, Match All), and the model writes an English `kb_query`, so Spanish works with zero local ML. Add a dense leg past roughly 500 sections or with paraphrase-heavy traffic.
- **Why put the whole KB in the triage prompt?** Deflectability is "does the KB *fully* answer this". The model can only judge that if it sees the KB. At 4.4K tokens it is cache-friendly and cheap. Past roughly 30K tokens, switch to `--triage-kb retrieved`.
- **How do you know the judge isn't wrong?** It isn't the only gate. The deterministic check is first, and the judge only ever blocks, never approves on its own. In production I would sample judged drafts for human QA to measure judge precision.
