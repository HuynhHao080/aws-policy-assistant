# Current architecture

Audit scope: the Policy Assistant application checkout, its SAM template, source, tests and documentation. The public source baseline was e09481c. This is a repository audit.

| Area | Verified implementation | Limitation |
|---|---|---|
| Web | Vietnamese SPA with vanilla ES modules and CSS, esbuild 0.25.12, oidc-client-ts 3.5.0, jsdom 30.1.3; hashed JS/CSS plus public runtime config | main.js coordinates many modules and shared DOM state |
| API | Python 3.12 Lambda with API Gateway HTTP API v2. app.py handles health and policy reads; service.py dispatches account, PDF, chat, support and admin requests | Two routing paths; common response and telemetry contracts need to be explicit |
| Identity | Cognito Hosted UI, authorization code + PKCE, gateway JWT authorizer, ownership by sub. All admin operations use administrators group | Support, publishing and audit share a broad group; MFA off in template; no organization identities |
| Files | Private versioned S3; presigned upload to quarantine, then pinned object version; document metadata stream → dispatcher → SQS → worker → isolated PDF parser or asynchronous Textract; scheduled recovery and DLQs | Only PDF; no dedicated malware scan or enterprise shared document ACL |
| Retrieval | Normalized lexical ranking with phrase matching and bounded policy scan. Explicit PDF selection rechecks ownership, and default fallback uses recent PDFs | No semantic search or stable historical policy citations. Large catalogues can exceed the scan budget |
| Generation | Global Claude Haiku 5.5 only. Converse structured answer tool; retrieved source IDs, per-part shape and cited policy freshness validated | Source-ID validation is distinct from semantic support. Recent model acceptance and independent quality data needed |
| Storage | DynamoDB policies keyed by policy_id; docs by doc_id with OwnerCreatedAt and StatusUpdatedAt indexes. History and support use owner_id + conversation_id/ticket_id; audit scope + event_id; usage pk | One shared catalogue; version history retains just the previous publication. Admin queue uses a bounded scan |
| Governance | Saved drafts, publication, archival, previous-version restore as draft, effective dates and transactionally recorded mutations. Admin deadline review compares labelled values | Rule-based preview; no persisted findings, assignments or approval requirement |
| UI | Assistant, PDFs, catalogue, history, support, shop, account; admin overview, policy editor, support, shop, AI quality and audit. Reusable DOM buttons, dialogs and API client | No enterprise command center, graph, compliance workflow or dark theme |
| Ops | SAM defines CloudFront/OAC, private S3, Cognito, Lambda, HTTP API, DynamoDB/PITR, SQS, scheduled recovery, CloudWatch, SNS and Budgets. CI builds/tests/lints and checks export | Request and policy-search logs included raw inputs at baseline. AI token/latency tracing, load and recovery exercises remain open |

Use [the API contract](../api-contract.md), [feature inventory](../FEATURE-STATUS.md) and [runbook](../production-runbook.md) for operational detail. Public app routes are backed by the same SAM application. Integration tests require explicitly configured AWS environment and fixtures. The active local checkout contains generated SAM files and existing changes; exclude them from review bundles.

The local checkout tracks a historical JWT artifact. Its expiration claim is past; the audit did not test it against any service. The allowlisted source bundle excludes the artifact. Review tracked files and Git history before any repository publication or synchronization.

The table preserves the Phase 0 baseline. The [Phase 1 authorization update](../security/authorization.md) records the current local role split and the metadata-only JWT investigation.
