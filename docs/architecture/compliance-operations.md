# P3-02 compliance operations

## Verified starting point

P3-01 stored case state in the UsageTable, used a sparse keys-only `ComplianceCaseQueue` index, and committed case changes with append-only case and administrative audit events. The assigned reviewer could return the work. A revoked or unavailable reviewer had no supervisor-assisted transfer. Existing tasks lacked creation timestamps, and case records lacked retention metadata. The P3-01 suite, frontend, SAM lint and build, and all offline benchmarks passed before this extension.

## Roles and reassignment

The Organization Admin group can read the operational queue and metadata, check a proposed reviewer, reassign and record or acknowledge escalations. The Security Auditor group can inspect the same operational metadata, assess retention, apply or release legal hold and mark or unmark archival. Existing Policy Approver rights govern the underlying human decision and verification. Managers receive case metadata through the operations routes and need separate policy permissions to access policy excerpts.

The proposed reviewer is specified by Cognito `sub`. A manager can obtain it through the staff directory or the user's authenticated `/me` payload. The API checks exact identity, enabled confirmed account, current Policy Approver membership and the local account deletion marker. The candidate cannot be the manager making the assignment, the case creator, the original policy author, a remediation assignee or submitter for the case, or the present reviewer. Preview returns a fixed eligibility code. The same checks run again for the mutation. AWS SAM configures the pool and grants only `AdminGetUser` and `AdminListGroupsForUser` on that pool.

An eligible target can take an OPEN or IN_REVIEW case into IN_REVIEW, or take over a REMEDIATING case without resetting the decision or tasks. Closed cases are terminal. The case revision, target account guard, new assignment and immutable audit events are written atomically in DynamoDB. The history identifies the old and new reviewer. Reassignment rationale is shown only to operators with reassignment permission. Compliance review actions continue to require authorized Cognito claims, the current assignment and a live Cognito check in the configured stack. Directory availability failures reject these mutations. Cognito and DynamoDB are separate services; the directory check is an observation before the transaction, so a later revocation is rechecked at the next review action.

## Backlog and escalation semantics

The dashboard queries at most 50 newest case keys by creation, then loads their base-table rows with one batch read. An exhausted index window with all rows loaded is marked complete for that observed index. The GSI can lag, and the response exposes unprocessed or missing rows, bounded scope and unknown deadlines separately. Counts in a partial cohort are observations for that cohort. Average time to resolution is elapsed hours from creation to RESOLVED, excludes dismissals and identifies its sample count. Open cases include OPEN, IN_REVIEW and REMEDIATING. Awaiting assignment means no reviewer, including released remediation cases. Awaiting review means OPEN or IN_REVIEW. Owner means current reviewer, with an unassigned bucket. Aging buckets are completed UTC days in ranges 0–1, 2–6, 7–29 and 30+. Severity is high for confirmed numeric or obligation findings, low for pending lexical findings and medium for other live cases. Dismissed cases are outside the open severity distribution.

Deadlines are elapsed from UTC timestamps. Defaults are 1 day for assignment, 3 days for review, 7 days for each remediation task and a 24-hour warning window. Assignment restarts when work is relinquished. Review age starts at case creation and continues across reassignment. Task age starts at task creation and continues when returned for correction. A timestamp equal to the deadline is overdue. Legacy tasks without a creation time expose an unknown deadline. A case is overdue if any applicable assignment, review or task deadline is overdue. New thresholds apply to existing cases on the next evaluation.

A manager evaluates a selected case to record in-app alerts. Supported rules cover approaching and missed review or remediation deadlines, prolonged unassignment and a missing, disabled or unqualified reviewer. Simple deadline alerts deduplicate by case and rule or task and rule. Unassigned and inactive reviewer rules deduplicate within an assignment cycle. The latest alert occupies that rule's slot and earlier occurrences remain in the immutable event stream. Acknowledging an alert records who acknowledged it and leaves the actual deadline or reviewer status intact. The dashboard displays up to 25 unacknowledged alerts from the bounded cohort. Evaluation runs on demand for each case and makes no external delivery. A directory failure can delay evaluation for an assigned case, while timing and backlog reads remain available.

## Retention governance

The SAM string parameter `ComplianceOperationsPolicy` accepts a JSON object with optional `deadlines` and `retention_days` sections. The six retention classes and default periods are below. Each supplied override must be a positive integer within the configured validation bounds. An invalid policy blocks operations with a generic 503. Defaults are operational settings subject to business approval.

| Record class | Days from terminal decision |
|---|---:|
| Case, review decision, remediation record and generated case report | 365 |
| Case-specific audit history and evidence references | 730 |

The index and case audit report reference one retention bundle. Every class must reach its date before the bundle changes to eligible. The clock starts at resolution or dismissal. A missing terminal timestamp is unknown and ineligible. Legal hold overrides eligibility and archive display even on already archived cases. Hold and archive changes require a reason and write immutable audit events. Marking an eligible case archived is reversible metadata and preserves its evidence, report and audit entries. The status endpoint is a read-only dry run. No compliance evidence TTL, deletion endpoint, automatic expiration or physical storage migration is part of this release. The separate global administrative audit mirror retains its existing 90-day policy.

## Operations and cost

The extension uses the existing API Lambda, Cognito pool, UsageTable index and AuditTable. A dashboard refresh adds one index query and up to 50 consistent base reads. A case mutation adds the existing case and audit transaction plus the applicable verifier account check. Reviewer checks require Cognito reads with a bounded group lookup. Cognito documents that `AdminGetUser` contributes to monthly active user accounting. Preserved archive records still occupy DynamoDB storage. No external notifications, additional AWS service or inference run is needed. Actual request costs and latency require an approved live pilot. [AWS Cognito AdminGetUser](https://docs.aws.amazon.com/cognito-user-identity-pools/latest/APIReference/API_AdminGetUser.html) · [AWS Cognito group lookup](https://docs.aws.amazon.com/cognito-user-identity-pools/latest/APIReference/API_AdminListGroupsForUser.html)

The local suite uses mocked Cognito and DynamoDB. Pilot acceptance should verify IAM, live reviewer disablement and removal, p95 directory checks, GSI lag under load and business approval for retention settings.
