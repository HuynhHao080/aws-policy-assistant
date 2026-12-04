# RAG evaluation methodology

## Audited baseline

1. The Lambda handler enforces the Cognito ID-token claim, route permission and account limits. The harness enters through that handler using synthetic verified-claim envelopes. Real signatures and hosted login are outside this benchmark.
2. The query normalizer removes accents and stop words, adds bounded Vietnamese/English term mappings and captures matching phrases. The lexical ranker uses term frequency, corpus-controlled rarity, title weighting, bigram/trigram bonuses and a small within-source penalty. There is no embedding index, semantic retrieval or learned reranker.
3. The default scope checks the newest owned document records and strongly rechecks ownership/status before reading pinned extraction. Explicit document scope uses claimed owner and exact document IDs. Policies use the bounded published catalogue, inclusive business dates and an explicit selected policy when present. The new historical selector additionally resolves the exact version for a provided date.
4. At most five ranked excerpts with server-assigned IDs enter the prompt. The configured Global Claude Haiku 5.5 tool only serializes text and cited IDs. Backend validation checks the structured output and supported/missing/conflicting parts. Zero evidence yields a deterministic refusal. With weak evidence, the real model's refusal quality remains unmeasured.
5. The backend rechecks source ownership, S3 pins, policy visibility, version and checksum before persisting references in conversation history. Exact client lookups reject mismatched IDs and unavailable evidence. Previously saved excerpts are retained.

Existing coverage includes 30 synthetic retail questions with policy-level relevance, scope tests, malformed structured model responses, missing evidence and version/approval tests. P2-02 adds evidence-span labels, reportable denominators, temporal and authorization gates and a separate integrity resolver.

## Metrics

| Metric | Definition |
|---|---|
| Recall@1/3/5 | Number of unique labelled evidence spans found by K divided by the number of relevant spans for the question |
| Precision@1/3/5 | Unique relevant spans in the first K slots divided by K. Duplicate or empty slots earn zero. |
| MRR@5 and nDCG@1/3/5 | Reciprocal first relevant rank within five and binary discounted gain divided by ideal gain. A duplicate label earns zero at its later rank. |
| Citation validity | Resolved and verified citations divided by all returned citations. Checks access, exact IDs, snapshot or PDF checksum, anchors, page and excerpt. |
| Citation precision | Citations resolved to a golden evidence label divided by all returned citations |
| Citation coverage | Macro average fraction of required claim evidence cited and resolved, among questions with required evidence |
| Policy version accuracy | Policy citations whose exact pins resolve and equal the pins supplied by retrieval, divided by all returned policy citations |
| Scripted claim support | Exact match to authored claim/status and the resolved per-claim label set. Includes the structured missing and conflicting cases. This checks annotated fixture outcomes. |
| Temporal and authorization | Pass rate over the corresponding endpoint cases, including no model call on rejection |

Ranking averages are macro averages over questions with relevant evidence. Questions without relevant gold labels have separate counts for candidates and explicit refusal behavior. One such case deliberately produces lexical candidates whose sources cannot answer the question. The judge for curated claims uses authored answers and support labels, independently of whether the ranker matched a document ID. Unknown phrases or unsupported claims from a real model require a person or a separately authorized semantic evaluator.

## Baseline and findings

The first local run used the same corpus, questions and relevance labels with the old deduplication identity. It measured Recall@5 of 0.9444 and nDCG@5 of 0.9570. Adjacent numbered clauses shared an expanded excerpt; deduplication collapsed two distinct policy anchors. The generic fix retains distinct policy version locations while still collapsing repeated PDF chunks on the same page. Do not infer generalization from improvements on the fixture that found the defect.

Temporal coverage includes same-day publication in UTC+07, invalid and future dates, superseded versions, unavailable snapshots and recorded archive gaps. Historical `/ask` accepts an explicit date only with one policy scope. A broken predecessor chain fails instead of silently selecting an older snapshot. Existing archives without recorded events cannot be reconstructed retrospectively. Calendar comparisons use local Vietnam days and newest publication within a day.

The benchmark includes a private cross-owner marker and an instruction embedded in an owned extraction. Checks verify that private material never reaches the model context or response and that invalid identities and unauthorized sources fail before generation. The scripted tool cannot assess how a real model reacts to instructions embedded in sources.

The dashboard continues to show live operational metrics only. Synthetic benchmark reports are maintained as local/CI files while environment attribution and artifact publishing remain future work. Running the benchmark makes no billable calls. See the [runner instructions](../../evaluation/README.md).
