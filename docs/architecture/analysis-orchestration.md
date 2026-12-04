# P2-04 draft impact analysis

## Repository baseline

The existing RAG pipeline uses the phrase-aware ranker in `assistant.py`, temporal policy filters, owner-checked PDF retrieval and pinned citation validation. P2-03 combines typed rules, lexical candidates and optional classification. P2-04 reuses its detector, evidence primitives, reviewer decisions and the shared Bedrock Converse adapter. The API Lambda has a 29-second timeout, 512 MB and four reserved concurrent executions. The separate document worker keeps its SQS ingestion path. CI runs SAM, Python, frontend and synthetic RAG checks. The pre-change full Python run reported 449 passed and 11 live AWS tests skipped. The pre-change frontend reported 106 passed and the offline RAG suite passed.

## Workflow and recovery

```text
REQUESTED → AUTHORIZED → RETRIEVING → ANALYZING → VERIFYING → REPORTING
                                                            ├─ COMPLETED
                                                            └─ PARTIAL
FAILED and CANCELLED are terminal from eligible nonterminal checkpoints.
```

The only workflow is `draft_impact`. Its plan freezes the draft policy ID, version, checksum, Vietnam business date and explicit classification preference. The API processes one checkpoint per `advance` call. The first two checkpoints authorize the saved draft and prepare the fixed plan. The Workspace drives advances automatically after start and offers manual resumption from execution history. Closing the client pauses further advances. A browser can reopen the same execution and continue within 15 minutes of creation.

A conditional DynamoDB write fences the execution before running a step. The result must match that lease's revision and pass the account deletion guard to persist. The 35-second lease outlasts a Lambda invocation. A new request can recover after expiry. A change to the source or an early terminal state cannot be overwritten by an older invocation. Each step has at most two attempts and a 26-second application time budget within the Lambda limit. The coordinator checks remaining time at tool boundaries. The Lambda runtime terminates blocked calls. Retryable repository errors can be attempted once more. Exhausted retrieval or conflict steps can yield a PARTIAL report using the evidence that remains. A changed draft or failed verification stage closes the run as FAILED. Reports with verified omissions, truncation or classifier warnings are PARTIAL.

Cancellation conditionally writes CANCELLED and detaches the lease. An operation already in flight may finish upstream, including a classifier request if it was dispatched. Its result cannot replace the cancelled checkpoint. There are no autonomous review or publishing operations. A report records the verification timestamp. Later publication or draft changes may make an old reference unavailable when reopened.

## Agent contracts

All service tools receive the authenticated principal. Every sensitive agent call requires `analysis.run`, `policy.read` and `policy.review`. The execution owner is fixed to the principal's Cognito subject.

| Agent | Input and output | Allowed tools and limits | Failure and trace |
|---|---|---|---|
| Supervisor | Validated request plus owner → fixed plan, current state, opaque revision | Draft head, UsageTable checkpoints, analysis quota and AuditTable | Faults use fixed categories or API errors. Trace contains checkpoint, revision outcome, request ID and duration. |
| Retrieval | Plan → up to five published evidence pins and truncation signal | Projected published catalogue, up to 4 × 25 evaluated rows and 40 lines per published policy. Uses the existing ranker and the pinned business date. | Bounded retry or PARTIAL. Trace records attempt, outcome and time. |
| Conflict | Plan and model reservation → candidate IDs, paired pins, rule kind, optional classifier provenance | P2-03, same bounded catalogue, 80 draft lines, at most 12 findings, up to eight lexical queries, zero or one classifier request | State records retry or partial warning. Classifier errors use fixed failure categories. |
| Verification | Plan, retrieval pins and conflict pairs → verified pins, matched reviewer status and warnings | Exact policy snapshots, draft head, P2-03 casebook. Checks line hash, full checksum, version, overlap, finding ID and rule or similarity. Removes invalid evidence. | A changed draft fails the run. An invalid citation is omitted and reported. Trace identifies verification/risk checkpoint. |
| Risk | Verified rule, matched review status and two transient excerpts → operational severity, supported process labels and uncertainty | Local classification only. A pending lexical match is low, a pending typed rule is medium, confirmed numeric/obligation findings are high, and dismissed findings have no priority. Process labels require evidence phrases. | Shares the verification budget. Unsupported process scope remains unlabelled. |
| Reporting | Verified checkpoint and controlled warnings → report with references, finding status, counts and timestamps | Pure deterministic serialization. Can only read the verified checkpoint. | No report is served until its terminal state is committed. |

Agent inputs and outputs use a defined plan, structured DTOs and strict checks at trust boundaries. Evidence pins have policy ID, scope, version, full content checksum, line number and line checksum. The Workspace opens a reference through the existing authorized policy endpoint and checks it before displaying the excerpt. Draft evidence remains reopenable while the saved draft version still matches. Policy text, prompts, reviewer reasons, actor email and PDF contents are omitted from analysis records and traces. Reference metadata, review timestamp and the original P2-03 decision status appear in the report. Inference signals are displayed separately from human decisions.

## Storage and operational bounds

Existing UsageTable stores one item per execution with a 30-day TTL and a sparse, keys-only `AnalysisByOwner` index for the ten-item history pages. Status/report lookups use consistent reads. History keys from the eventually consistent index are rechecked against the base table and owner. Request hashes are scoped to the owner's idempotency key. A replay with a matching request returns the original run. A changed request with the same key returns 409. The start transaction limits new runs to eight per owner per UTC day and 200 globally per UTC month. Every route also uses the existing request quota. Start and terminal audit events commit atomically with execution state. Traces contain request ID, generated execution ID, state, agent names, outcome and duration.

The feature grants access to Policy Editors and Policy Approvers. It reads the shared policy catalogue only. Private PDF IDs, arbitrary queries, caller-selected tools and policy mutations are outside the request schema. The classifier receives up to five verified pairs of excerpts of at most 500 characters per line. Global Claude Haiku 5.5 is the single configured profile. Both SAM flags `EnableAnalysisClassification` and `EnableConflictClassification` must be true, in addition to `classify: true`. It reserves the existing question quota before one Converse attempt, with at most 700 output tokens and one strict serialization tool. The reservation is checkpointed before dispatch, so interruption cannot cause a second paid attempt. A request lacking eligible pairs uses no inference. Generation failures surface as warnings and leave deterministic evidence available for review.

One clean run uses one start and six advance API invocations, plus optional status, history and report reads. Each advance uses one lease transaction and one checkpoint transaction in addition to existing request metering. The sparse index adds write and storage overhead. Paid inference is optional, with bounded request count and output tokens. Cost per run and P95 require a measured AWS pilot workload. Adding the index requires a SAM update and waiting for it to become `ACTIVE` before accepting history traffic.

## Offline acceptance

The harness routes requests through the real Lambda handler with isolated DynamoDB, S3 and scripted Bedrock. Outbound AWS is blocked. The workflow suite covers all state transitions, report correctness, preserved review decisions, invalid citations, authorization, pagination, replay, retries, cancellation races, execution deadlines, interruption recovery and classifier isolation. The model cases validate only controlled fixtures and response schemas. The fake publication instruction in the fixture is content data and never selects a tool. Run `python -m evaluation.orchestration --suite workflow` and `python -m evaluation.orchestration --suite conflict` for measured cases and JSON results under `.deployment/evaluation`. Run `python -m evaluation.run --mode offline` for the existing RAG and citation regression gate.
