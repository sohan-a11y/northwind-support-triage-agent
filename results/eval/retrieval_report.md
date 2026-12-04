# Retrieval comparison (offline, no LLM calls)

25 tickets with a gold KB article (silver labels) and hand-labelled gold sections (`data/retrieval_gold.csv`, 41 sections in the KB). **Section** = a gold section is retrieved; **article** = any section of the gold article is. Depth 8. Embeddings: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (ONNX int8, CPU).
Rewritten = the model's English `kb_query` + subject from the triage stage.

| config | section hit@1 | section hit@3 | section MRR | article hit@1 | article hit@3 |
|---|---|---|---|---|---|
| bm25 / raw | 0.96 | 1.00 | 0.98 | 0.96 | 1.00 |
| bm25 / rewritten | 0.96 | 1.00 | 0.98 | 1.00 | 1.00 |
| dense / raw | 0.76 | 0.92 | 0.83 | 0.76 | 0.88 |
| dense / rewritten | 0.80 | 0.88 | 0.86 | 0.84 | 0.88 |
| hybrid RRF / raw+raw | 0.96 | 1.00 | 0.97 | 0.92 | 1.00 |
| hybrid RRF / rewritten+raw | 0.92 | 0.96 | 0.95 | 0.92 | 0.96 |
| hybrid convex / raw+raw | 0.96 | 1.00 | 0.98 | 0.92 | 1.00 |
| hybrid convex / rewritten+raw (production) | 1.00 | 1.00 | 1.00 | 0.96 | 1.00 |
| hybrid convex / rewritten+raw + area boost 0.15 (ablation) | 0.96 | 1.00 | 0.98 | 0.96 | 1.00 |

## Multilingual stress test (raw ticket text, no English rewrite)

The same tickets translated by the model into other languages (frozen in `data/retrieval_multilingual.json`), scored on section hit@1 / hit@3.

| language | BM25 | dense | hybrid RRF | hybrid convex |
|---|---|---|---|---|
| en | 0.96 / 1.00 | 0.76 / 0.92 | 0.96 / 1.00 | 0.96 / 1.00 |
| de | 0.40 / 0.48 | 0.64 / 0.88 | 0.56 / 0.80 | 0.56 / 0.88 |
| es | 0.48 / 0.48 | 0.72 / 0.84 | 0.52 / 0.84 | 0.56 / 0.76 |
| hi | 0.44 / 0.44 | 0.60 / 0.76 | 0.44 / 0.68 | 0.48 / 0.76 |

## Tickets where configurations disagree at rank 1

| ticket | gold | bm25 / raw | bm25 / rewritten | dense / raw | production |
|---|---|---|---|---|---|
| T-1006 | 06-reports-and-exports.md#dates-and-time-zones-in-exports | 06-reports-and-exports.md#dates-and-time-zones-in-exports | 06-reports-and-exports.md#dates-and-time-zones-in-exports | 03-bank-feeds.md#delayed-for-a-long-time | 06-reports-and-exports.md#dates-and-time-zones-in-exports |
| T-1013 | 04-payment-alerts-and-holds.md#dismissing-a-false-positive or 04-payment-alerts-and-holds.md#duplicate-payment-alerts | 04-payment-alerts-and-holds.md#duplicate-payment-alerts | 04-payment-alerts-and-holds.md#dismissing-a-false-positive | 04-payment-alerts-and-holds.md#duplicate-payment-alerts | 04-payment-alerts-and-holds.md#dismissing-a-false-positive |
| T-1015 | 08-support-policies.md#priority-definitions-and-response-targets or 08-support-policies.md#security | 08-support-policies.md#security | 08-support-policies.md#priority-definitions-and-response-targets | 02-invoicing.md#client-says-they-never-received-the-invoice | 08-support-policies.md#priority-definitions-and-response-targets |
| T-1016 | 06-reports-and-exports.md#downloading-a-report or 06-reports-and-exports.md#standard-reports | 06-reports-and-exports.md#standard-reports | 06-reports-and-exports.md#standard-reports | 03-bank-feeds.md#delayed-for-a-long-time | 06-reports-and-exports.md#standard-reports |
| T-1017 | 05-data-imports.md#supported-formats-and-limits | 05-data-imports.md#supported-formats-and-limits | 05-data-imports.md#supported-formats-and-limits | 05-data-imports.md#required-columns-client-import | 05-data-imports.md#supported-formats-and-limits |
| T-1019 | 03-bank-feeds.md#reconciliation or 04-payment-alerts-and-holds.md#notification-settings | 03-bank-feeds.md#reconciliation | 03-bank-feeds.md#reconciliation | 04-payment-alerts-and-holds.md#notification-settings | 04-payment-alerts-and-holds.md#notification-settings |
| T-1022 | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 01-account-access-and-users.md#resetting-your-password | 08-support-policies.md#things-support-can-t-do-through-a-ticket |
| T-1023 | 07-api-and-webhooks.md#authentication or 07-api-and-webhooks.md#common-errors or 07-api-and-webhooks.md#environments | 07-api-and-webhooks.md#environments | 07-api-and-webhooks.md#environments | 07-api-and-webhooks.md#authentication | 07-api-and-webhooks.md#authentication |
| T-1027 | 02-invoicing.md#resending-many-invoices-at-once | 02-invoicing.md#resending-many-invoices-at-once | 02-invoicing.md#sending-an-invoice | 02-invoicing.md#resending-many-invoices-at-once | 02-invoicing.md#resending-many-invoices-at-once |
| T-1028 | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 08-support-policies.md#things-support-can-t-do-through-a-ticket | 03-bank-feeds.md#delayed-for-a-long-time | 08-support-policies.md#things-support-can-t-do-through-a-ticket |
| T-1031 | 02-invoicing.md#currencies | 05-data-imports.md#common-error-codes | 02-invoicing.md#currencies | 02-invoicing.md#currencies | 02-invoicing.md#currencies |
| T-1033 | 03-bank-feeds.md#connecting-a-bank or 03-bank-feeds.md#feed-statuses | 03-bank-feeds.md#feed-statuses | 03-bank-feeds.md#feed-statuses | 03-bank-feeds.md#connecting-a-bank | 03-bank-feeds.md#connecting-a-bank |
