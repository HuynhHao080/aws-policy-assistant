# P4-01A.1 staging isolation

Use a fresh CloudFormation CREATE in an approved isolated account in `ap-southeast-1`. Reserve a unique lowercase name such as `policyos-pilot-<ticket>`. The name affects Cognito domains, S3, SQS and CloudFront policy names. Check naming availability and quotas during scoped read-only preflight. Exclude production and reference resources. Bind separate artifact storage, identities and execution role.

| Parameter | Pilot value |
|---|---|
| `UseLegacyTableNames` | `false` on fresh CREATE only. Switching existing tables can trigger replacement. |
| `AllowPublicSignup` | `false`, then separately approved synthetic accounts and groups |
| `EnableBedrockInference`, `EnableConflictClassification`, `EnableAnalysisClassification`, `EnableTextractOcr` | All `false` |
| `BedrockModelId` | `global.anthropic.claude-haiku-5-5` |
| `MonthlyUploadLimit`, `MonthlyAnalysisLimit`, `MonthlyQuestionLimit` | 20, 20, 10. Initial paid attempts are zero. |
| `MonthlyBudgetUSD`, `NotificationEmail`, `ComplianceOperationsPolicy` | 10 USD alert, approved pilot mailbox and `{}` unless reviewed otherwise |

Use up to eight synthetic accounts, a seven-day window inside one UTC month, 20 upload sessions and 20 workflow starts. API throttle settings are 10 rps and burst 5. The API Lambda is 29 seconds and 512 MB, and the worker is 120 seconds with 720 seconds of SQS visibility. Logs retain 14 or 30 days. Quotas and disabled services enforce limits. AWS Budgets supplies delayed notifications. [Cost forecast](pilot-cost-estimate.md)

Confirm pilot-only V2 JWT issuer/audience and exact CloudFront callbacks. Verify Cognito groups before role assignment. Inspect the processed IAM for table/index, bucket, Cognito, parser and queue ARNs. Generated roles require `CAPABILITY_IAM`. Confirm the inference grant is absent while OFF. A later ON stage needs profile/IAM/SCP and global processing review.

Both S3 buckets and the DynamoDB tables have Retain deletion and replacement policies. Document S3 preserves versioned sealed objects, with encryption, access blocks and two-day quarantine expiry. Wait for DocumentMetadata indexes `OwnerCreatedAt` and `StatusUpdatedAt`, and Usage indexes `AnalysisByOwner` and `ComplianceCaseQueue` to be ACTIVE. Fresh tables need no migration. A separately approved existing-stack migration adds one GSI per table operation and reviews policy-version dry-run outcomes. [Deployment sequence](pilot-deployment-plan.md) · [Rollback](pilot-rollback.md)
