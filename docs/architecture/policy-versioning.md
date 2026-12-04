# Immutable policy versions and evidence

The existing policy table is the catalogue head. It holds the indexed current publication and one mutable working draft. Publishing formerly replaced the head and retained one previous snapshot. Archive changed visibility and the legacy PUT and DELETE paths could bypass durable history. The new version table keeps every committed publication. PDF deduplication still uses the owner and bytes in the private document library. Policy identity uses the catalogue ID and an independent version ID, even when two publications have identical content.

## Storage and guarantees

The added SAM DynamoDB table uses `policy_id` and `version_id` as a composite key. Version IDs encode a padded publication sequence and an opaque suffix. A snapshot contains the version number, title, category, body, keywords, independent effective bounds, publication timestamp, author, publisher, approval actor/time and checksum, predecessor ID, and canonical SHA-256 checksum. The checksum covers the exact stored business fields. The current head stores the version pointer and sequence.

Publication uses one transaction with a conditional head revision, an append-only version put, and audit. The prior published body stays unchanged. The first new publication after a legacy head also protects its previous public fields in the same transaction. Snapshot IAM allows GetItem, Query and conditional application PutItem. There is no application update or delete path for snapshots. Lifecycle labels are derived from the head, so supersession or archival does not change frozen content. A deleted published policy leaves a tombstone; exact history is available to authorized staff. This is application-level immutability. Administrative access to AWS and its backup/retention policy must be governed separately.

## Lifecycle

1. An Editor saves a new working draft ID. Saving or restoring content invalidates approval and returns it to `draft`. The published head remains readable.
2. An Editor submits the saved draft for review. The current working ID moves to `in_review`.
3. A Policy Approver may approve or return it to draft. The author may not review their own draft. Approval binds the actor and timestamp to the exact draft ID and content checksum.
4. A Publisher publishes only the approved, unchanged draft with the latest revision. The head moves to the new publication and the earlier publication is superseded.
5. A Publisher may archive the catalogue entry. To republish, create and approve a new draft. Legacy direct PUT returns 409. The existing dual-permission DELETE retires a published ID, preserves its history and prevents reuse.

Working drafts retain only the current editable copy. Separate review queues, delegation, mandatory rationale and multi-step approvals remain future governance functionality.

## Retrieval and authorization

- Standard `GET /policies/{id}` uses the effective published head. `?version_id=…` resolves that exact snapshot and validates its checksum. A retired or archived catalogue, unknown ID, corrupt snapshot, invalid dates or an upcoming version returns an unavailable response. Expired previously visible versions may remain usable as exact historical evidence while the catalogue is published.
- `?effective_on=YYYY-MM-DD` walks the version chain newest-first with a four-page budget for Vietnam business dates. The newest publication on a day wins among versions whose inclusive effective bounds apply. Recorded archive intervals block dates until re-publication. A missing predecessor or unknown archive start for a known legacy re-publication returns 409. Earlier intervals with no recorded archive evidence cannot be reconstructed retrospectively. Missing bounds are open-ended. Invalid windows and unknown publication timestamps are skipped. A budget hit returns 409.
- `GET /admin/policies/{id}?history=true` pages authorized version metadata. `?version_id=…` returns an exact staff snapshot with approval metadata. Viewer responses omit staff identities and working drafts.
- AI stores the exact policy version ID, snapshot checksum, retrieval timestamp and chunk locator on each policy citation. Explicit numbered clauses include their authored number; ordinary text has no clause ID and policy text has no PDF page. Bedrock receives the existing excerpt context and selects server-assigned source IDs. The backend rechecks the mutable head and frozen snapshot before saving an answer.
- PDF citations use the document's owner-scoped extraction/source S3 version and actual parser page. New rows use the PDF content digest; legacy PDF rows can use the excerpt checksum with a scope flag. Read endpoints verify the requested version. A deleted or inaccessible source leaves the saved excerpt visible. Historical chats without version identifiers show their saved excerpts.

See the [migration plan](policy-version-migration.md), [API contract](../api-contract.md) and [AWS transaction semantics](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html).
