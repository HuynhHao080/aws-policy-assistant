# Phase 1 authorization

## Investigation

The SPA uses Cognito Hosted UI with authorization code and PKCE. It sends the ID token to the configured API and keeps browser session state in session storage. API Gateway verifies the token signature, issuer, audience and expiry. Lambda consumes the verified claims, requires `token_use=id` and rejects a missing or malformed subject. The bearer header, body, query parameters and user-provided role names never establish identity. Only the gateway and trusted internal principals should have permission to invoke the API Lambda.

Previously the `administrators` group opened every administrative handler, so granting support access also granted publication, hard deletion and audit access. The same policy handler accepted its legacy direct-publication action over PATCH as well as PUT. Private document requests already checked owner on reads and on metadata mutations. Staff tickets use an explicit cross-owner route for consented requests. The new checks cover document submit/status/download/text/rename/delete for a caller with multiple privileged roles.

## Role matrix

| Role | Cognito group | Grants beyond account-owner capabilities |
|---|---|---|
| Viewer | Implicit for authenticated Cognito users or explicit `viewers` | Read published catalogue and shop information. Manage own account, PDFs, answers, history and tickets. |
| Policy Editor | `policy-editors` | Read policy history. Save, restore, submit and discard drafts. Preview deadlines, run owner-scoped draft analysis and edit shop drafts. |
| Support Operator | `support-operators` | Read the shared staff queue and consented tickets. Reply, assign, add staff notes and update ticket metadata. |
| Policy Approver | `policy-approvers` | Read policy history and drafts, review deadlines and conflicts, run owner-scoped draft analysis, approve or return another author's submitted draft. |
| Policy Publisher | `policy-publishers` | Read policy history and shop drafts. Publish approved drafts or archive policies. Publish/unpublish shop. Retiring a policy also requires Policy Editor. |
| Security Auditor | `security-auditors` | Read administrative audit pages. |
| Organization Admin | `organization-admins` | Read aggregate operating and AI quality metrics for the current catalogue. |
| Platform Admin | `platform-admins` | Read aggregate operating usage and limits. Infrastructure IAM privileges remain separate. |

Explicit group grants are additive. The legacy `administrators` group maps to Organization Admin metrics during migration. Role assignment is an out-of-band Cognito operation. No application role manages memberships or bypasses the authorization matrix.

## API permissions

| Operation | Required permission |
|---|---|
| GET `/health` | Public liveness |
| GET `/policies`, `/policies/{policy_id}`, `/shop` | `catalog.read` |
| GET `/me` | `profile.read`; returns effective permissions for the SPA |
| POST `/account/delete` | `account.delete_self` and verified Cognito username |
| POST `/ask` | `answers.ask`; document IDs and prior conversation checked by owner |
| GET `/documents` and document status, download and text | `documents.read_own` |
| POST `/documents/upload-session`, POST `/documents/submit` | `documents.upload_own`, `documents.submit_own` respectively; submit verifies ownership and pins the object version |
| PATCH and DELETE `/documents/{doc_id}` | `documents.edit_own`, `documents.delete_own` respectively |
| GET `/conversations`, PATCH conversation feedback, DELETE conversation | `history.read_own`, `history.feedback_own`, `history.delete_own` respectively |
| GET `/tickets` and own ticket, POST ticket, PATCH ticket, DELETE ticket | `tickets.read_own`, `tickets.create_own`, `tickets.edit_own`, `tickets.delete_own` respectively |
| GET `/admin/tickets` and staff ticket | `support.read` |
| PATCH `/admin/tickets/{owner_id}/{ticket_id}` | `support.edit`; retains assignment, action and revision checks |
| GET `/admin/policies`, detail and exact history | `policy.read`; deadline preview additionally requires `policy.review` |
| GET / POST `/admin/analysis` and execution routes | `analysis.run` with `policy.read` and `policy.review`. Only Policy Editors and Policy Approvers have this bundle. Every detail, mutation, history cursor and report is owner-scoped. |
| GET / POST / PATCH `/admin/compliance/cases` and detail routes | Editors and approvers can open and read cases in the shared catalogue. An editor can execute tasks. Only an independently assigned approver can decide a case, verify a task or close it. Intake from analysis requires report ownership. |
| GET `/admin/compliance/cases/{case_id}/audit` | Security Auditor requires `audit.read` and `compliance.audit`. Report contains metadata and exact version pins. Operational excerpts and rationale remain in the gated case detail. |
| GET `/admin/compliance/operations` or case `/operations[/history]` | `compliance.operate` for Organization Admins and Security Auditors. Reads operational metadata and redacted event history. |
| POST case `/operations`, PATCH `reassign` | `compliance.reassign` for Organization Admins, plus live Cognito verification, independent-review eligibility and case revision. |
| PATCH case `/operations` escalation actions | `compliance.escalate` for Organization Admins. |
| PATCH case `/operations` retention actions | `compliance.retention` for Security Auditors. The case archive is a reversible metadata change. |
| PATCH policy save/restore/submit/discard draft | `policy.edit` |
| PATCH approve/return submitted draft | `policy.approve`; the author cannot review their own version |
| GET / POST draft conflict review | `policy.review`; scan can create pending findings for the exact saved draft |
| PATCH draft conflict decision | `policy.conflict.review`; Approver only, with rationale and an actor distinct from the draft author |
| PATCH policy publish/archive | `policy.publish` |
| PUT and DELETE policy | Direct PUT returns 409; DELETE requires `policy.edit` + `policy.delete` and retains published evidence. |
| GET `/admin/shop` | `shop.read` |
| PATCH shop save/discard draft, publish/unpublish | `shop.edit` or `shop.publish`, according to the requested action |
| GET `/admin/audit` | `audit.read` |
| GET `/admin/overview`, GET `/admin/quality` | `operations.read`, `quality.read` respectively |
| GET `/admin/dashboard` | Both `operations.read` and `quality.read`. Audit family counts additionally require `audit.read`. No raw audit records. |

All application routes must match a registered method and path. Protected requests return 401 for invalid identity and 403 for insufficient grants. Cross-owner private document reads and mutations return 404. The application records denial status, method, route family, correlation ID and latency, using fixed fields that exclude headers, subject, group claims, resource IDs and user payloads. API Gateway rejections are observable in gateway access logs. Workers use IAM and existing durable job records.

## Rollout and remaining boundaries

SAM adds the eight Cognito groups and defaults API Gateway routes to its JWT authorizer, with a public health exception. Before enabling the new backend, provision the groups, assign least-privilege memberships to existing staff, and check who retains the legacy metrics role. Release the SPA with the backend because its workstation uses `/me.permissions`. Staff must obtain fresh ID tokens after group changes. Verify real Hosted UI sign-in, the shape of group claims, CORS preflight, public health and allowed and forbidden operations for each role. There are no DynamoDB migrations or changes to model settings.

The local bootstrap helper requires an explicit `--group`. Historical live acceptance scripts that grant only `administrators` target the earlier release. Adapt their disposable identities to the required groups before using those checks against Phase 1.

The catalogue is shared. Private PDFs, personal history and customer ticket routes use individual ownership. Future multi-tenancy requires server-managed memberships, tenant-qualified keys and indexes, and tenant checks in API routes, cursors, retrieval, workers and audit. Staff MFA, expedited removal of already-issued JWT privileges, immutable policy versions and binding approvals remain separate work. Keep the dual-group legacy write paths restricted to approved migration accounts while they remain necessary.

## Historical JWT

`jwt_token.tmp` is tracked in the local checkout. Commit `c7b283c` contains the same blob. No locally available remote-tracking reference contains that commit. External publication or sharing was not verified. A metadata-only inspection found an RS256 Cognito ID-token-shaped artifact with an expiry of 2026-10-19 11:59:22 UTC. It contains an email and identity, issuer, audience and session identifiers. No group membership, embedded refresh token, password or AWS key was found. Signature and live session state were not checked.

Treat the file as a historical bearer credential and personal data. Current evidence does not warrant revocation or key rotation for the expired ID token alone. Check for separate refresh credentials and signs of prior misuse. End affected sessions if current credentials were exposed. Remove the tracked file in an authorized change and keep generated tokens outside the repo. Remove historical copies before sharing this Git history, or publish an audited clean source snapshot. If earlier distribution is confirmed, coordinate history cleanup with repository owners and existing clones.

References: [API Gateway JWT validation](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html), [Cognito JWT claims](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-tokens-with-identity-providers.html), [Cognito revocation](https://docs.aws.amazon.com/cognito/latest/developerguide/token-revocation.html).
