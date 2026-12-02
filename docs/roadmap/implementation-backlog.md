# Implementation backlog

| Priority | Task | Acceptance criteria |
|---|---|---|
| P1-01 | Replace raw API logging with safe request summaries | One bounded event for each outcome; fixed route family, correlation ID, status and latency; tests exclude user inputs |
| P1-02 | Separate support from policy and audit privileges | Explicit permissions by endpoint, migration compatibility and customer/staff/admin test matrix |
| P1-03 | Command center processing summary | Use bounded read models for processing and usage; paginate details; expose availability and timestamp; no placeholder counts |
| P1-04 | Strengthen document metadata | SHA-256 under owner scope and idempotent ingest; keep old files readable. Add formats one at a time with parser isolation and size limits |
| P2-01 | Snapshot policy versions and citations | Conditional immutable version and active pointer update; review uses pinned excerpts; backfill legacy published rows |
| P2-02 | Evaluate ranking improvements | Independent holdout with recall, citation precision and adjudicated answer correctness; compare cost and P95 against lexical baseline |
| P2-03 | Conflict detection and human review | Reuse versioned evidence; verify candidates and preserve distinct human decisions |
| P2-04 | Draft impact orchestration | Owner-scoped checkpoints, bounded analysis, cancellation and verified impact report |
| P3-01 | Compliance cases and verified remediation | Deduplicate persisted findings, assign independent review, verify remediation against immutable publications and export redacted audit |
| P3-02 | Case oversight and operating controls | Scoped recovery of stalled assignments, aging and escalation, retention policy, and pilot monitoring |
| P4-01 | Pilot readiness | Browser and live provider checks, budget and load evidence, restore rehearsal and isolation plan |

P1-01 is implemented locally in the application Lambda. The JSON request event contains a bounded gateway request ID, HTTP method, route family, status and elapsed milliseconds. Calls rejected by the gateway remain visible in the separate gateway access logs. The event is ready for CloudWatch Logs Insights once deployed. P1-02 precedes approval and any wider staff access. Version snapshots precede durable graph edges and findings.

P1-02 separates Cognito groups and backend API permissions. The [authorization design](../security/authorization.md) covers the route matrix, legacy group migration, private document boundaries and JWT finding. AWS group assignment and live authorization verification are pending.

P1-03 is implemented locally using [bounded dashboard reads](../architecture/enterprise-dashboard.md). Queue metrics and provider-call coverage require future instrumentation.

P1-04 is implemented locally for PDFs. [Ingestion documentation](../architecture/pdf-ingestion.md) covers atomic claims, replay, deletion and hashless rows. Other document formats remain a separate extension. P2-01 is next for immutable policy versions and citation anchors.

P2-01 is implemented locally with [versioned evidence](../architecture/policy-versioning.md) and an [operator-run migration](../architecture/policy-version-migration.md). P2-02 is next for retrieval evaluation with version-pinned holdout sources.

P2-02 adds [synthetic offline evaluation](../ai/rag-evaluation.md) and a CI regression gate. The fixture found and verifies a policy-anchor deduplication fix. A separate held-out corpus and real model review are pending. P2-03 can start with version-pinned conflict candidates and known-disagreement fixtures.

P2-03 implements [version-pinned conflict review](../architecture/policy-conflict-engine.md) locally for saved drafts. It combines labelled rules, lexical and concept candidates, optional classification and explicit human decision. Broader adjudicated detection evaluation remains open.

P2-04 implements [draft impact orchestration](../architecture/analysis-orchestration.md) locally. Independent corpus evaluation and the relationship graph remain open.

P3-01 implements [compliance cases](../architecture/compliance-cases.md) locally, with independent review, verified remediation and redacted case audit.

P3-02 implements [compliance operations](../architecture/compliance-operations.md) locally, including controlled reassignment, index-bounded backlog, on-demand escalation and retention dry-run with legal hold. P4-01 covers approved AWS pilot verification, latency and cost baselining, and retention policy sign-off.

P4-01A documents the [local pilot readiness decision](../aws/pilot-readiness.md) and adds isolation and spend controls. P4-01B starts only with an approved sandbox scope and separate artifact, change-set and execution authorization.
