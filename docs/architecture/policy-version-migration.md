# Policy snapshot migration

The two catalogue tables have separate purposes. Existing policy IDs, working drafts and indexed public fields remain in place. Legacy published or archived heads with content resolve to a deterministic version-zero ID calculated from the policy ID and canonical business checksum. Exact reads can verify that legacy version directly while the original fields remain present. No read triggers a write. Publishing, archiving or deleting through the authorized service preserves the legacy head if it has not already been copied. Earlier previous-publication fields remain usable in the admin preview, but lack enough provenance to reconstruct exact historical citations.

## Controlled migration

1. Review the retained snapshot table in the local SAM template. Prepare an inventory of intentionally selected existing policy IDs, in JSON lists of 250 or fewer. Check legacy publication timestamps and date windows. A missing publication timestamp remains unknown.
2. Use the migration CLI against an authorized target. Without `--apply` it performs eligibility reads and reports aggregate `ready`, `present` and `ineligible` counters. The command takes explicit policy/version table names, region and manifest.
3. Once authorized, add `--apply --confirm-versions-table <destination>`. Each eligible transaction verifies the observed legacy head revision and creates a snapshot only if the version key is absent. It leaves the head untouched. Progress reports `written`, `present`, `ineligible` or `conflict` counts without source content or IDs. Re-run the same manifest to verify or retry conflicts.
4. Verify exact-version reads and role boundaries with disposable test identities and sanitized policies before wider rollout. Legacy direct PUT and any fixture that writes the catalogue table out of band require a workflow update before use against this version.

Run the module from the repository root.

```text
python -m scripts.migrate_policy_versions --policies-table <source> --versions-table <destination> --manifest <file>
```

The local CLI and idempotency tests use mocked data. Applying it to AWS requires a separate authorized action. The runtime uses no automatic batch migration.

## Rollback

Retain both tables and reconcile pointer/checksum integrity. Keep writes disabled during a rollback to a runtime that does not understand version checks and approval. Old read clients can still read heads and saved excerpts. Readers of exact citations should remain on the version-aware release. Avoid rolling back to writers that publish directly or overwrite a versioned catalogue head. Stored snapshots have no TTL and need a retention and erasure process before production use.
