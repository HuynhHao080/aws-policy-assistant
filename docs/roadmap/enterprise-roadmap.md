# Enterprise roadmap

| Phase | Deliverable | Acceptance evidence |
|---|---|---|
| 0 | Repository audit, design and prioritization | Trace each module to repository evidence; run offline baseline checks |
| 1 | Structured telemetry, role boundaries, document lifecycle and real-data dashboard | No sensitive inputs in new logs; deny cross-role access; processing states agree with API on mock AWS; unpublished metrics clearly unavailable |
| 2 | Versioned evidence, measured retrieval, conflict/impact review and relationship graph | Frozen labelled dataset and comparison metrics; each candidate links to evidence; bounded runs with an auditable summary |
| 3 | Tracked findings, compliance review and human approval | Backend denies invalid, stale and unauthorized transitions; authors cannot approve their own draft; audit and state change atomically; no AI publication |
| 4 | Performance, recovery, observable costs and SaaS isolation | Recorded P95 and cost per task under a defined workload; recovery exercise; tenant-isolation tests across storage, APIs, retrieval and workers; approved migration plan |

Run local and mocked verification for each phase. Record real AWS integration results separately after explicit authorization. Production promotion requires compatible artifacts, scope review and rollback evidence.

The Phase 1 [dashboard](../architecture/enterprise-dashboard.md) shows existing, bounded operational data. The [monitoring notes](../architecture/dashboard-monitoring.md) identify the remaining queue and provider instrumentation.

Phase 1 also includes [owner-scoped PDF deduplication](../architecture/pdf-ingestion.md). Release acceptance needs the normal same-owner, cross-owner, retry and deletion flows on AWS after authorization.

Phase 2 begins with [immutable publications and exact citations](../architecture/policy-versioning.md), including a minimal approval gate. Versioned evidence supports the next retrieval and comparison evaluations.

The [offline RAG benchmark](../ai/rag-evaluation.md) adds reproducible evidence-span and authorization checks before conflict intelligence. Independent held-out evaluation and real-model review remain open.

Phase 2 now includes local [draft impact analysis](../architecture/analysis-orchestration.md). The workspace combines version-pinned retrieval, P2-03 findings, operational impact and a resumable audit trail. A relationship graph and held-out impact dataset remain separate deliverables.

Phase 3 includes local [compliance case management](../architecture/compliance-cases.md) and [compliance operations](../architecture/compliance-operations.md). Staff can recover stalled assignments, monitor a bounded backlog, acknowledge escalations and evaluate retention with legal hold and reversible archival. The next milestone is pilot readiness with approved live IAM and concurrency acceptance, workload measurements and retention sign-off.
