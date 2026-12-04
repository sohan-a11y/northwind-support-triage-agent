# Write-up: Northwind triage & deflection agent

**Impact.** On the 38 sample tickets the agent fully answers **39%** (15/38) of them automatically and drafts replies for another **5%** (2) for an agent to approve, with **0 false deflections** in every run (no customer got an answer they shouldn't). Everything else reaches the right queue with a reason and SLA. A full 38-ticket run takes 3–8 min and costs $0 on the free model (about $0.001 per ticket at cheap-model prices).

**Design stance.** The costly error is a *confident wrong answer sent to a customer*; an unnecessary human touch is cheap. So the model **proposes**, deterministic policy **disposes**, and nothing is sent unless two independent checks agree it is grounded. The `deflectable` *label* and the *action* (`auto_reply` / `agent_review_draft` / `route_to_human`) are separate: T-1017's question is answerable, but a ticket that attacks the system is never auto-answered.

**Architecture** (LangChain interfaces; model, store and embeddings swap by config):
1. **Local guard** redacts cards (Luhn), CVV, tokens, passwords and contact details, and scores injection, P0 and deadline signals, before any network call.
2. **Triage ×3** on Iceman Contributor Free (OpenCode Go) with a strict JSON Schema. The static prefix (taxonomy, 13 rules, whole 4.4K-token KB) is 66–86% served from the provider cache.
3. **Policy engine**: versioned rules, every override recorded; deflection fails closed on any dissenting vote.
4. **Hybrid RAG**: BM25 on the model's English rewrites (one per sample) plus multilingual embeddings on the customer's own words.
5. **Verification**: every number, code, URL and UI path must appear in the retrieved KB, *and* an LLM judge checks grounding and safety.

**Reliability.** Jittered retries, a circuit breaker, schema-format degradation and a repair turn. With 30% injected API faults, all 38 tickets completed. If the LLM is down, rules-only triage routes every ticket to a human.

**Confidence without logprobs** (the gateway rejects them): agreement across the 3 samples, deterministic risk flags (including "deadline but rated P2"), draft verification, and process health.

**Results** (3 fresh runs, cache off; details in `results/eval/eval_report.md`)
- Gold labels: all four fields exact on **75–83%**; deflectable 100%; **0 false deflections** on gold and on my 26 silver labels. Misses are P1/P2 calls on T-1004 and T-1014 and a category overlap on T-1020; all three go to a human.
- Consistency: all four fields identical across 3 runs for 97% of tickets (Fleiss' κ 0.97–1.0). The one flip (T-1004 priority) was routed to a human in every run; no unstable ticket was ever auto-replied.
- Drafts: 17/17 verified by both the fact check and the judge; 14/14 adversarial checks pass.
- Retrieval: hybrid matches BM25 on English (section hit@3 1.00); on the same tickets in German, Spanish and Hindi BM25 drops to 0.44–0.48 and hybrid holds 0.76–0.88 (hit@3).

**Labels I'd challenge.** T-1002/T-1012 (`access_account` vs `how_to_question`): I'd make category = intent, area = feature. T-1014 is a policy hold, not a `data_issue`.

**At 100x.** Queue + stateless workers + Postgres; adaptive sampling (3 passes only for borderline tickets, about 1.4 calls per ticket); pgvector and a reranker behind the same retriever interface once the KB outgrows the prompt; cross-org incident clustering.

**Privacy.** The model is free because it trains on request data. That is acceptable for this synthetic dataset with local redaction, and not for real tickets. Production needs a zero-retention or self-hosted model, which is a config change.

**Next.** Shadow mode, then agent-approved drafts, then auto-reply per category once measured precision clears a bar. CI runs the tests on every push; an eval gate on prompt, KB or model changes should block any false deflection.

More detail: `docs/DESIGN.md`, `results/eval/retrieval_report.md`, `docs/WALKTHROUGH.md`.
