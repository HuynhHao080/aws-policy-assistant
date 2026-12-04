# P4-01A AWS pilot readiness

**Decision at 2026-11-17 ICT: NO-GO for AWS execution.** Local preparation is complete subject to the verification record below. Public AWS documentation confirms the requested model and source Region. Account authorization, isolated stack creation and live application behavior remain separate gates.

## Repository evidence

- Repository `policy-assistant`, branch `main`, HEAD `fe654d2`. Before P4-01A, porcelain reported 988 unstaged modifications, 29 unstaged deletions, 128 untracked entries, two staged deletions and one staged/unstaged modified entry. The checkout tracks 2,192 paths under `.aws-sam`. These counts describe the starting tree, including prior work and generated artifacts. A Git diff against this HEAD is not a clean release manifest.
- P1-01 added metadata-only API logs. P1-02 split Cognito roles and backend permissions. P1-03 added bounded dashboards. P1-04 added owner-scoped PDF deduplication and retry-safe ingestion. P2-01 added policy snapshots and exact citations. P2-02 added synthetic RAG evaluation. P2-03 added conflict detection and human review. P2-04 added resumable draft-impact workflows. P3-01 added verified compliance cases. P3-02 added reassignment, backlog, escalation and retention. These are present in the working source and documented in the [implementation backlog](../roadmap/implementation-backlog.md).
- CI checks Python 3.12, npm lockfile installation, frontend, SAM, offline evaluation and source bundle integrity. There is no push-to-AWS step in the inspected CI. Existing deploy helpers prepare real AWS writes and target an existing stack. The policy-version migration is a separate explicit CLI. [CI](../../.github/workflows/ci.yml) · [Release helper](../../scripts/deploy_release.py) · [Migration](../architecture/policy-version-migration.md)

## Architecture and compatibility

| Area | Local evidence and AWS gate |
|---|---|
| API and identity | HTTP API `Prod` stage has JWT issuer and client audience, role enforcement, narrow CloudFront/localhost CORS and stage throttle 10 rps/5 burst. Cognito callbacks reference the stack CloudFront distribution and localhost. Hosted UI and role changes still need live testing. Pilot signup must be disabled. |
| Lambda and events | Python 3.12 x86-64. API 29 s/512 MB with reserved concurrency 4. PDF worker 120 s/512 MB with concurrency 2, visibility 720 s and max receives 3. Dispatcher 30 s with 20 stream records, bounded retry/record age, partial failures and SQS failure destination. Recovery is scheduled every minute, with 60 s timeout. Parser 60 s/512 MB and no application service grants. Signup guard 5 s/256 MB. Check regional account quota before provisioning. |
| Data plane | Retained, PITR-enabled DynamoDB for metadata, policy heads, immutable versions, usage, audit, support and history. Document metadata uses `OwnerCreatedAt` and `StatusUpdatedAt`. Usage uses `AnalysisByOwner` and `ComplianceCaseQueue`. Private retained S3 document bucket uses encryption, TLS, versioning and scoped grants. Quarantine expires after two days. Frontend bucket is retained and CloudFront OAC restricts origin reads. |
| IAM and budgets | Auto-generated function roles require `CAPABILITY_IAM`. Review processed change-set IAM with actual table/index/bucket ARNs, Lambda invoke principals and account policies. Existing CloudWatch alarm and budget notifications use the scoped operations mailbox. CloudWatch log retention is 14 or 30 days. The case-specific audit has no TTL. |
| Model | AWS documents `global.anthropic.claude-haiku-5-5` on the Singapore Bedrock Runtime via Global cross-Region inference and supports Converse. This can process data outside Singapore. The pilot starts with inference disabled. IAM/SCP, profile authorization and any paid call require separate evidence. [Model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-5-5.html) · [Converse compatibility](https://docs.aws.amazon.com/bedrock/latest/userguide/models-api-compatibility.html) · [Global IAM requirements](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html) |

P4-01A adds a global Bedrock kill switch, opt-out for new Textract jobs, a configurable monthly analysis ceiling, private signup configuration and a fresh-stack option for the two historically fixed DynamoDB table names. The latter preserves legacy naming by default. **Never turn it off in an existing stack.** Stage with separate physical resources. [SAM configuration](../../template.yaml)

## Local verification record

| Check | Observed result |
|---|---|
| Python baseline | 483 passed, 11 live AWS integration tests skipped |
| Python final | 487 passed, 11 live AWS integration tests skipped |
| Focused infrastructure and security regression | 76 passed, including no provider dispatch while disabled, atomic workflow quota, no OCR start while disabled, exact 10 MiB PDF processing and oversized rejection |
| Frontend | Production build passed, 112 tests passed |
| Offline benchmarks | RAG gate passed, conflict 2/2, orchestration 14/14 |
| SAM | `sam validate --lint --region ap-southeast-1` and isolated `sam build` passed. Relevant built source copies matched the working tree. |

Local template SHA-256 `7a62cdde755daabad381a4391701fe9ce78d33ead17f40c2574d38fe26266243`. Built frontend index SHA-256 `2e5b6b2a0fda0bcc0805e225606753f4ba4038fa9aeb9bdb69f13a863ddf86e8`. These identify local verification inputs and output. The exact-size PDF checks used local simulated storage. See the [test plan](pilot-test-plan.md) for live acceptance and load measurements.

## Gates before P4-01B

| Gate | Required evidence or remediation |
|---|---|
| Staging target and authority | Name the sandbox account, delegated deployment role/profile, Singapore Region, unique new stack name, pilot owner and approved operations mailbox. Record scoped read-only identity/config evidence before any write. No account-authenticated AWS operations were performed in P4-01A. |
| Exact candidate and protection | Freeze inspected source manifest, Lambda ZIP hash, frontend hash and processed template identity. Provide versioned code object binding and inventory proving no production shared resources or replacements. Confirm existing stack inventory if an update is ever proposed. |
| Limits and data governance | Approve synthetic-only data, test identities, 7-day window, $10 alert threshold, initial inference/OCR OFF, quotas and rollback/cleanup scope. Approve retention and Global processing jurisdiction before later model use. |
| Bedrock phase | Independently verify account profile status, ARN, IAM and organizational constraints, including `aws:RequestedRegion=unspecified` evaluation. If these cannot be verified, keep model invocation blocked. Approve a separately bounded inference canary if needed. |
| Release separation | The tracked historical JWT and generated build tree block public Git publication. Prepare a reviewed source-only export or approved remediation before any sharing. The private staging artifact must pass source and binary content checks. |

P4-01B authorization should specify whether it covers **read-only preflight**, **one artifact upload and non-executing CREATE change set**, or **execution of an identified and reviewed change set**. State the account, Region, role, stack, artifact SHA-256, budget, allowed test data and stop conditions. Initial execution scope excludes production updates, legacy migration, cleanup, public release and paid inference. Those actions need separate approval. [Deployment plan](pilot-deployment-plan.md) · [Rollback](pilot-rollback.md) · [Security review](../security/pre-release-security-review.md)

## P4-01A.1 reassessment

**NO-GO for AWS execution and public Git publication.** The local candidate resolves source artifact exclusion and verification. The index and history remain intact. [Release manifest](pilot-release-manifest.md) · [Git hygiene](git-hygiene-plan.md) · [Staging](pilot-staging-isolation.md) · [Authorization](pilot-authorization-checklist.md)

| Blocker | Severity | Evidence | Remediation | Status | Required approval |
|---|---|---|---|---|---|
| Generated/auth paths in candidate source | High | Prior tracked outputs and local auth files | Explicit archive exclusion and byte comparison | Resolved locally | None |
| Generated paths still tracked | High for Git release | 2,192 tracked SAM entries | Review and untrack exact paths | Open | Index-only approval |
| Historical JWT | High for public release | Tracked file and reachable history with identity claims | Clean export or coordinated remediation | Open | Separate index, history and release approval |
| AWS name collisions | High | Historical fixed table names | Fresh pilot with generated names | Mitigation prepared | Sandbox and change-set review |
| Cloud identity and immutable upload | High | Only local artifacts | Scoped preflight and S3 version binding | Open | Separate preflight, upload and change-set approvals |
| Live IAM, cost and latency | High | Offline checks | Controlled synthetic pilot, paid paths OFF | Open | Exact reviewed execution and workload |
| Global inference | High | Documented Singapore support with unverified account IAM/SCP | Keep OFF and review account access and residency | Blocked for ON | Separate paid canary |
