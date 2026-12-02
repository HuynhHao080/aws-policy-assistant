# Target architecture

Reuse Cognito, CloudFront, the existing web application, HTTP API, Lambda, private S3, DynamoDB, SQS/Textract and SAM. Split the main browser entry incrementally by feature and the backend by business domain while keeping shared deployment and authorization.

```mermaid
flowchart LR
  UI[PolicyOS web] --> API[HTTP API and Lambda]
  Cognito --> API
  API --> Auth[Access policy]
  Auth --> Catalog[Policy lifecycle]
  Auth --> Answers[Evidence orchestrator]
  Catalog --> Store[(DynamoDB)]
  Answers --> Index[Authorized evidence index]
  Answers --> Model[Claude Haiku 5.5 Global]
  Answers --> Verify[Evidence verification]
  Upload[Private S3 intake] --> Queue[SQS workers]
  Queue --> Index
  Catalog --> Outbox[Governance outbox]
  Outbox --> Work[Review and approval]
  Work --> Store
```

Keep the document intake worker asynchronous. Add immutable policy-version items keyed by policy ID and version ID, then add finding and workflow items with revision, evidence reference, status and timestamps. Edge records use source ID, relationship and target ID, with an inverse index only when needed. Map evidence to policy revision, clause ID or PDF version/page and excerpt fingerprint. Store the full original asset privately in S3. Future tenant-qualified keys and indexes require explicit migration and backfill validation.

Add new API capabilities beside existing routes: version detail, review creation, reviewer decisions, findings, graph neighbours and paged dashboard queries. Use conditional writes for transitions and transactions for version/pointer/audit consistency. Use a bounded worker/outbox for expensive recomputation. Keep review outputs private until a human-authorized publication.

## Storage and interface contracts

| Capability | Proposed read/write contract | Consistency and access |
|---|---|---|
| Policy versions | Query immutable snapshots by policy ID and version ID. Include the policy revision, publication metadata, effective dates and citation anchors. The published catalogue keeps a pointer to its active snapshot. | Backfill the active baseline first. Update the pointer and audit entry with the publication transaction. |
| Findings and reviews | Create typed findings against a fixed set of evidence references. List open assignments with a cursor. Reviewer decisions send the expected revision, action and rationale. | Check permissions and source revisions inside the transition. Persist decisions and audit atomically. Deduplicate worker deliveries with a stable operation ID. |
| Relationship graph | Query bounded neighbours by source version, relationship type and target version. Each edge points to the finding or review that produced it. | Return only edges whose two resources are visible to the caller. Superseded versions remain available to authorized reviewers as historical evidence. |
| Command center | Read existing processing status and usage first. Return observation time, a bounded page of detail and an explicit availability state for each metric. | Scope operational data by permission. Separate measured token usage from estimated spend; hide unavailable values. |

## Verification and operating cost

Check migration behavior with old and new fixtures, replayed worker messages, failed conditional writes and interrupted backfills. Verify API compatibility against the current web client. Run holdout evaluation before ranking changes and permission checks for evidence reads, writes and worker replays. Add browser checks for partial data, errors and pagination when the command center reads the new endpoints.

Rollout: add schema and dual-read compatibility, backfill in resumable batches, verify counts and isolation, enable new reads, then gate new writes. Use a reviewed change set and publish the frontend after the API supports new fields. Roll back code independently while retaining new data and audit. Cost drivers are Lambda time, DynamoDB indexed reads/writes, object versions, OCR pages, model tokens and telemetry volume. Measure each before selecting managed search, graph or workflow services.
