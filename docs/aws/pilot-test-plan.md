# P4-01A pilot verification plan

## Test gate and evidence

Run these AWS tests only on the explicitly approved isolated pilot. Use invitation-suppressed synthetic users, fictional policies and generated PDFs. Start with the model, both optional classifiers and Textract OFF. Record commit/source digest, deployment artifact digest and object version, test case, request ID, status, UTC timestamp, artifact references and cleanup result. Keep temporary browser sessions and credentials outside source and reports. Redact reviewer rationale, document bodies, prompts, bearer tokens and signed URLs.

| ID | Local evidence | AWS acceptance |
|---|---|---|
| AUTH-1 | Handler rejects missing/malformed identity. Browser OAuth state tests are synthetic. | Hosted UI login using exact pilot callback. Protected routes reject no token, expired token and wrong client/pool. An access token fails the application's ID token check. |
| AUTH-2 | Role and owner boundaries covered with mock JWT claims. | Verify each staff role/default viewer using Cognito users. Disable or remove the approver group and prove reassignment eligibility and managed review fail. Measure outstanding-token behavior on ordinary non-live-rechecked routes. |
| DOC-1 | Exact-size submit/worker, duplicate and owner guards under mocked S3/DynamoDB. | Upload generated 10 MiB PDF as owner using the web browser. At 10 MiB + 1 byte confirm S3 or the application rejects it. Confirm type/expiry checks, owner-only access and fresh upload after expiry. |
| DOC-2 | Identical bytes reuse within an owner, while cross-owner copies remain separate. | Verify parallel submits, no duplicate canonical write, version-pinned processing, and cross-owner status/text/download/rename/delete denial. |
| QUEUE-1 | Mocked duplicate dispatch, retry, leases and bounded work. | Test duplicate delivery and a recoverable worker interruption. Verify visibility, retry timing, no duplicate state transition, DLQ indication, and DLQ redrive only when separately authorized. |
| POLICY-1 | Synthetic approval, immutable snapshots and exact citation checks. | Distinct editor/approver/publisher roles. Publish and change a synthetic policy. Tombstone/archive as scoped. Confirm old exact citation, checksum, date windows and stale write 409. |
| AI-1 | RAG retrieval, citation, prompt boundary and model-off tests are mocked. | Pilot OFF proves no generation. A separate approved canary verifies the pinned profile response, trusted citations and accounting with one synthetic question. |
| FLOW-1 | Rule/lexical conflict benchmark and full orchestration fixtures. | Run conflicts and a model-free six-step execution. Verify stale evidence denial, duplicate/cancel behavior, reviewer confirmation and reports scoped to owner. |
| CASE-1 | Local cases, reassignment races, archival and legal hold run against Moto and Cognito stubs. | Exercise independent review, transfer from disabled reviewer, submit/verify remediation and resolve. Validate single audit event sequence on competing claims. Hold blocks archive. Auditor views redacted report. |
| OPS-1 | Partial sample, deadlines and policy checks. | Use synthetic aged fixture records with approved seeding. Verify real index visibility, overdue and partial flags, in-app alert deduplication, IAM, and budget reporting. |

Success requires correct deterministic outcomes, no unauthorized side effects and traceable case evidence. A failing case holds its feature at the pilot boundary.

## Performance measurement

- Use a fixed browser location and an AWS-local synthetic client in Singapore under the same approved cap. Save client timing and API access-log request ID. Record separate warm and cold samples, API p50/p95 by route, count, errors, timeout rate, 429, window and sample method. Target 30 warm reads, 10 bounded mutating runs and at least 10 identifiable cold starts where feasible. Mark smaller samples descriptive. Avoid deliberate account-wide concurrency changes.
- Split PDF time into upload session, S3 POST, application submit/hash, queue delay, worker/parser duration and ready status. Observe browser Resource Timing and API latency for transfer. Correlate document `submitted_at` and `completed_at` with restricted timing metadata and job transitions. Submit/hash is a combined measurement until an approved hash timing field is available.
- Generate a one-page text PDF using the same deterministic local fixture as the limit test. The fixture preserves byte offsets and pads a PDF comment between the trailer and `startxref`. Test a small control, an exact 10,485,760-byte file and a 10,485,761-byte rejection. Use distinct owned logical requests within the 20-session cap. Separate first-run ingestion, identical repeat and retry. [Local limit test](../../tests/unit/test_pilot_controls.py)
- Measure DynamoDB by operation and index via CloudWatch `SuccessfulRequestLatency`, plus application end-to-end and throttling. Include transaction retries and GSI age. Report missing per-operation attribution when only aggregate metrics exist.
- Workflow timing uses persisted `started_at`, `completed_at` and step durations, with client gaps reported separately. Report Lambda platform `Init Duration` for cold starts and `Billed Duration` for cost. Keep worker and API timing distinct.
- A separately authorized Bedrock canary records end-to-end latency, provider metrics when returned, result status and input/output tokens. One call yields a sample, not a percentile. Verify later cost from account billing and divide attributed charges by measured workflows and by successes. Note rate cards, delayed billing and unallocated/shared costs.

Initial acceptance targets for review are warm authenticated API p95 under 1.5 s, submit/hash p95 under 10 s on the 10 MiB fixture, text PDF ready in 60 s, and explicit measured headroom for the 29-second API and 120-second worker timeouts. These are pilot targets, with no AWS performance results recorded during P4-01A.
