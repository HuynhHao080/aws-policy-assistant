# P3-01 compliance case management

## Intake and evidence

An editor or approver opens a case directly from a stored P2-03 finding or a terminal P2-04 report owned by that principal. The request supplies source identifiers. The backend loads the original record, rejects dismissed findings and verifies the exact draft and published versions, checksums, lines and effective overlap. It stores the paired evidence as captured at intake, including bounded excerpts and source provenance. A second intake for the same valid finding returns the existing case, including when P2-03 and P2-04 independently found the same pair.

Case creation conditions the write on the source record revision and expiry, current policy heads and immutable published snapshots. A subsequent confirmation repeats evidence validation. If the originating draft or publication has changed, the assigned reviewer can dismiss the stale case with a reason. A source confirmation from P2-03 is preserved as provenance and a separate human decision is required in P3-01.

## State machine

| State | Transition and authority |
|---|---|
| OPEN | An eligible Cognito Policy Approver claims the case. The original draft author and case opener are ineligible. |
| IN_REVIEW | Only the assigned reviewer can confirm, dismiss or return the case to the queue. Confirm requires current source evidence and a written rationale. Dismiss preserves a reason and ends the case. |
| REMEDIATING | The assigned reviewer creates up to eight tasks. An editor claims an open task, then submits an exact approved publication and line from one of the two case policies. The reviewer can recover an assigned but unfinished task or return submitted/verified work with a reason. |
| REMEDIATING → RESOLVED | The assigned reviewer independently verifies every task and records a resolution rationale. The transaction guards every submitted publication. A superseded or unavailable publication requires returning the task and verifying current evidence before closure. |
| DISMISSED / RESOLVED | Terminal. The case and its audit trail remain readable to their permitted audiences. |

Review assignment is self-claim against an authenticated approver identity. An assigned reviewer can relinquish active work to the queue. A task assignee or submitter cannot become the case reviewer while recorded on that task. The decision maker and current reviewer cannot claim or submit remediation work for that case, even when they also hold the Policy Editor group. Remediation submits a publication produced through the existing draft, approval and publisher workflow. Case actions only mutate case state.

A cited fix must be published after the case decision, have an approval and be the current immutable publication when submitted, verified and closed. The publication must also be in effect at verification and closure. The changed line is checked against the original anchor. These checks establish provenance and freshness. The assigned reviewer decides whether the change addresses the actual conflict and records that judgment.

## Storage, concurrency and audit

The existing UsageTable stores case records. A sparse keys-only `ComplianceCaseQueue` index supports paginated staff queue reads. Bounded detail is read consistently by case key. Queue pages may briefly lag while the index updates. Closed cases and case-specific audit entries have no automatic TTL in this release. The existing global administrative audit entries follow the 90-day expiry.

Each mutation requires the client's last revision and uses one transaction with the existing account-deletion condition, compare-and-swap, relevant source guards, a case-specific audit event and a global audit event. Conflicting writers receive 409. The report reads the case event stream in sequence and states the revision sequence it observed. Security Auditors see version pins, task status, actor IDs, actions and timestamps. The auditor projection omits excerpts, task titles and internal rationale. Operational detail is available to policy editors and approvers, consistent with the shared policy catalogue. There is no tenant or team partition in the current architecture.

The Workspace starts from P2-03/P2-04, shows available actions by role and renders the persisted case. Editors can load the latest published version with numbered lines. Reviewers can reopen an exact remediation excerpt and check both its version checksum and its line hash. The existing API, DynamoDB, SAM deployment and immutable publications are reused. P3-01 introduces no model calls. Any AWS rollout needs the new index to reach ACTIVE before queue traffic is enabled.

## Operational follow-up

The current assignee can return an active review. P3-02 adds managed reassignment, backlog measurements, in-app escalation and retention governance. [Compliance operations](compliance-operations.md)
