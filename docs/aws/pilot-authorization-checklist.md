# P4-01A.1 authorization checklist

Each approval names the sandbox account, Singapore Region, role/profile, exact stack, owner, time window and stop conditions.

| Boundary | Required evidence |
|---|---|
| Read-only preflight | Owner-specified target, explicit metadata operations and scope excluding production. Verify identity, quotas and resource configuration. |
| Artifact upload and preparation | Reviewed hashes, versioned private artifact bucket and approval for one upload and non-executing CREATE change set. Approve pilot parameters, mailbox, budget and synthetic workload. |
| Change-set execution | Exact change-set identity, processed template, S3 object version bound for every Lambda, data/name isolation, compatible IAM, and rollback sign-off. All generation/OCR flags OFF. |
| Frontend publication and live tests | Exact frontend payload digest, pilot-specific config derived from verified outputs, named test owners and smoke criteria. |
| Separately scoped actions | Index changes, commits, pushes, history rewrite, token revocation, migration, deletion, cleanup and any paid canary require their own approval. |

Local readiness evidence conveys no deployment authority. [Readiness](pilot-readiness.md) · [Staging parameters](pilot-staging-isolation.md)
