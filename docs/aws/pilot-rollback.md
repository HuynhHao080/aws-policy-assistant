# P4-01A pilot rollback and recovery

## Before a change

- Record an approved previous stack/template and immutable Lambda package versions, previous frontend asset/HTML/config bytes and checksums, parameter values, role mapping and health baseline. For a new stack, the previous state means no pilot traffic or production modifications.
- Record data table ARNs, current GSI states, PITR status, S3 retention/versioning and active queue/DLQ depth. Assign a rollback operator and incident owner. Confirm the release manifest includes which CloudFront assets are reversible even with an unversioned frontend bucket.
- Identify who can take authorized actions to stop ingress, disable signup/disable identities, switch Bedrock or OCR off and pause scheduled dispatch/recovery. Set a separate timed approval for each applicable action. Do not execute a rollback from this preparation phase.

## Incident and partial deployment

1. Stop new test submissions. Preserve timestamps, request IDs, change-set/stack states, sanitized errors, artifact versions and short-window metrics. Avoid recording JWTs, presigned URLs, raw inputs, PDFs or prompt text.
2. Observe CloudFormation status and inspect failed events. Wait for an in-progress rollback. For UPDATE_ROLLBACK_FAILED, review the precise failure and seek approval for scoped recovery. Skipping resources can leave template drift, so reconcile deliberately before resuming. For CREATE failure, inventory any retained data resources before cleanup or a second attempt.
3. An index still creating/backfilling blocks its consumer. Keep dependent features and frontend unavailable until ACTIVE and checked. A new index may persist after rollback. Preserve and reconcile it. An interrupted migration can be resumed only after comparing completed writes and read-only dry-run results.
4. Restore the exact last reviewed compatible API/worker artifacts and frontend assets only after authorization. Revert generated frontend configuration with HTML and use scoped invalidation. Maintain data writers that understand immutable policy versions, ownership, deletion guards, partial batch dispatch and compliance case audit. If compatibility is uncertain, pause the affected writes instead of restoring an older writer.
5. Verify denial paths, paid switches, queue checkpoints, exact citations and audit consistency before resuming access. If a queued job has an ambiguous result, inspect durable state and retry with its original idempotency scope. Keep old queues, audit events, policy snapshots and held evidence intact.

## Teardown and evidence

Bind recovery to the reviewed [release manifest](pilot-release-manifest.md). Require a matching Lambda package digest and S3 object version before any authorized resource change. Use exact frontend bundle bytes with the prior environment configuration. Reject mutable cached build directories and production references. [Authorization checklist](pilot-authorization-checklist.md)

The pilot owner should close access after the approved window, inventory observed charges, queued jobs, active test identities, SNS subscriptions, budgets and retained resources. Keep a sanitized manifest and cost evidence. Test fixtures use synthetic content. Default retention clocks still apply unless an owner approves scoped disposal. Separate review must cover disabling deletion protection on the isolated Cognito pool, disposing of versioned S3 objects and safely removing retained tables or artifact versions. Compliance holds override proposed cleanup. Avoid changing production, deleting immutable audit or releasing a legal hold as part of rollback. A PITR restoration targets a new named table, followed by checksum and ownership verification. It does not overwrite the source table.
