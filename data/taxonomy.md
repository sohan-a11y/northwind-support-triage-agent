# Taxonomy
Classify every ticket on all four fields. Use the exact values in `code` format.

### 1. `category`: what kind of request is this?

| **Value**          | **Use when**                                                                              |
|--------------------|-------------------------------------------------------------------------------------------|
| `how_to_question`  | The customer wants to know how something works or how to do something                     |
| `bug_defect`       | The product is behaving incorrectly or is down/erroring                                   |
| `data_issue`       | A specific record or result looks wrong, missing, or questionable and needs investigation |
| `access_account`   | Login, password, 2FA, SSO, team members, roles                                            |
| `billing_contract` | The customer’s own Northwind subscription: charges, plans, pricing, contract terms        |
| `feature_request`  | Asking for something the product doesn’t do today                                         |
| `security_privacy` | Possible data exposure, privacy/data-deletion requests, security concerns                 |
| `other`            | Doesn’t fit, or there’s too little information to tell                                    |

If a ticket contains more than one request, classify by the **most urgent / highest-impact** one.

### 2. `priority`: how urgent is it?

| **Value** | **Definition**                                                                                                                       |
|-----------|--------------------------------------------------------------------------------------------------------------------------------------|
| `P0`      | App unavailable, or a security/privacy incident (e.g., data visible to the wrong account)                                            |
| `P1`      | Core workflow broken or blocked with financial, legal, or hard-deadline impact (e.g., payroll, tax filing); no reasonable workaround |
| `P2`      | Something not working as expected, a data issue, or a billing question; workaround exists or impact is limited                       |
| `P3`      | How-to questions, minor issues, feature requests                                                                                     |

Base priority on **impact**, not tone. An angry customer asking a how-to question is still asking a how-to question.

### 3. `product_area`: which part of the product?

| **Value**         | **Covers**                                                                      |
|-------------------|---------------------------------------------------------------------------------|
| `account_admin`   | Login, 2FA, SSO, team members and roles, account settings                       |
| `invoicing`       | Creating/sending invoices, invoice statuses, recurring invoices, currencies     |
| `payments`        | Client payments, duplicate-payment alerts, payment holds, notification settings |
| `bank_feeds`      | Bank connections, sync, reconciliation and matching                             |
| `data_import`     | Client/product imports, the template, import errors                             |
| `reports_exports` | Standard/scheduled reports, CSV/PDF exports                                     |
| `api_webhooks`    | API keys, endpoints, rate limits, webhooks, sandbox                             |
| `general`         | App-wide, subscription/contract, or not tied to one area                        |

### 4. `deflectable`: can this be resolved without a human?

| **Value** | **Use when**                                                                                                                                                                           |
|-----------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `yes`     | The knowledge base **fully** answers it, and resolving it needs **no** account-specific lookup, data change, approval, or action by Northwind staff                                    |
| `no`      | Anything else, including bugs, data investigations, billing/contract asks, feature requests (they must be routed to Product), security/privacy issues, and tickets too vague to act on |

When in doubt, choose `no`. Sending a confident wrong answer to a customer is worse than routing to a human.
