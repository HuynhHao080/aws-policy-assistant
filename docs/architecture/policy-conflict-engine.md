# Version-pinned conflict review

## P2-02 metric audit

The saved benchmark has eleven questions, nine with relevant evidence. Q02, Q03 and Q09 each require two independent spans. The remaining six require one. All nine have a first relevant hit at rank one, so MRR@5 is 1.00. The macro Recall@1 is `(6 × 1 + 3 × 0.5) / 9 = 0.8333`. Binary nDCG@5 is 1.00 because every labelled span occupies an ideal top position for its question. The two queries without relevant spans are excluded from these three macro averages. See [metric implementation](../../evaluation/metrics.py) and the [P2-02 methodology](../ai/rag-evaluation.md).

## Workflow

An Editor or Approver opens a saved draft and selects **Quét xung đột**. The workflow compares the draft to published policies with overlapping effective windows. The existing quick deadline preview remains available. Findings show both excerpts, line numbers, exact version IDs and the common effective window. A reviewer can open the immutable published snapshot, then confirm or dismiss a pending finding with a reason. The draft's author is excluded from decisions. Approval and publication keep their existing separate permissions and transitions.

| Layer | Behavior |
|---|---|
| Deterministic evidence | Recognizes labelled ISO dates, comparable numeric values and limits with known units, explicit obligation stances, and contradictory `Requires policy: ID` / `Excludes policy: ID` relations to a known published policy. Overlap uses Vietnam business dates. These narrow grammars preserve context and avoid comparing unlike units. |
| Retrieval candidates | Uses the existing term/phrase ranker and known concept groups. Similar lines are marked as related candidates. Lexical and concept overlap provide a heuristic for semantic relevance. |
| Optional classification | A SAM flag must be explicitly enabled and the caller must supply `classify:true`. At most five verified lexical pairs go to the existing Global Claude Haiku 5.5 Converse adapter. The response is restricted to those pair IDs and three signal labels. Responses cannot confirm or dismiss findings. The UI runs the default model-free scan. |
| Evidence and review | The server checks draft and publication IDs, content hashes, exact lines, visibility and overlapping dates. The transaction guards current policy revisions and the existence/checksum of stored snapshots. The reviewer must use the latest finding revision and provide a reason. |

Every new finding starts as `pending`. The backend revalidates evidence before persisting both scans and decisions. If a source changes or disappears, the write fails with 409. A rescan carries a decision forward only for the same evidence ID. Findings store the reviewer, decision time and reason. Administrative audit records contain outcome metadata and omit source text and rationale. Exact source data and reviewer rationale are available only through the protected conflict route.

## Storage, bounds and cost

The workflow uses existing DynamoDB tables. A UsageTable record keyed `conflict#<policy ID>#<draft version ID>` holds at most 12 findings with a 90-day TTL. The protected API retrieves the current draft's casebook only. Version changes produce a different casebook key. Legacy draft rows without a version require a new save. Older published heads can be checked as exact legacy evidence while the head still matches its deterministic ID and hash. The existing audit table records scan and review operations in the same transaction.

Catalogue reads stop after up to four pages of 25 evaluated rows. Scanning covers up to 80 draft lines and 40 lines per published record, ignoring lines longer than 500 characters. The lexical pass runs up to eight draft queries. Responses surface truncation. Absent findings indicate the result of the bounded scan. Applicability, exceptions, ambiguous phrasing and precise interpretation remain subject to human review.

Default scans add DynamoDB reads, transactions and Lambda time. Optional scans reserve from the existing AI question quota and add one bounded Converse call if eligible lexical candidates exist. No service, table, queue, model or embedding index is added. Cloud release requires AWS verification of the new routes, IAM conditions, request latency and role membership.
