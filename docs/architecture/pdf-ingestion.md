# Secure PDF ingestion

## Ingestion flow

1. Cognito authenticates the caller. The API checks the upload or submit permission and obtains the owner from the verified subject. Upload session creation allocates a random document ID, stores an owned session and returns a five-minute presigned POST restricted to one quarantine key, PDF content type and a 10 MiB size limit.
2. The browser posts directly to versioned S3. Submit checks the owner and exact session key before reading S3. Lambda pins the current version ID, then reads and hashes that specific version in bounded chunks. It checks the actual length against the validated metadata. Client hashes, filenames and ETags do not determine content identity. The isolated worker still validates PDF structure and page limits.
3. A DynamoDB transaction checks that the account is active and the session is still awaiting upload. The winning transaction writes the private content claim and transitions the session to `pending` with a dispatch ID. This atomic metadata transition is the outbox. A losing submission either re-reads its own committed result or writes a receipt after checking the same owner's reusable target within the transaction.
4. The dispatcher sends the document ID and dispatch generation to SQS when DynamoDB Streams observes a new dispatch ID. The worker checks the generation, attempts a conditional 150-second lease and reads the pinned version. For new records it verifies the SHA-256 before parsing or using OCR. It publishes document results only while it still owns the job lease. The visible result points to the exact sealed S3 versions committed by that job.
5. The worker consumes the generation when entering or waiting for OCR. Recovery schedules the next poll or redispatches stalled work with a new generation. Active leases are preserved. The existing partial batch response and DLQs remain in use. Three processing claims without progress exhaust the normal retry budget, and OCR has the existing wall-clock budget. Failed and deleted states are terminal for that document ID.

## Data and concurrency

The existing DocumentMetadata table stores the following records with the same primary key schema and indexes.

| Record | Private attributes and behavior |
|---|---|
| Owned document | `content_sha256`, optional `ingestion_key`, original pinned object version and `keep_separate`. The standard random `doc-…` ID remains the public identifier. |
| Claim | Keys use `pdf-dedup#` plus SHA-256 of the owner subject, a NUL separator and the hex digest of the actual PDF bytes. Stores owner and target ID. Omitting status and creation time keeps it out of both GSIs. A conditional put claims an absent key or replaces a claim whose target is terminal, deleting or missing. |
| Duplicate receipt | The original session ID maps to the canonical target ID for 30 days through DynamoDB TTL. It has no dispatch ID and no owner-list sort key. It retains the owned quarantine key for a repeated submit and omits duplicate filenames and titles. |

A repeated API submit uses the same owned session. It returns the same canonical document ID and the current state when available, regardless of whether the first response was lost. Duplicate content in distinct sessions uses the same canonical document only within one owner. Conditional writes and strong base-table reads settle concurrent claims. An active target cannot be replaced through the ingestion API. A duplicate receipt is never rebound to a newer copy.

Renaming a file does not change its identity. Different bytes create a new document even if the filename matches. Selecting `keep_separate=true` when creating the session bypasses reusable claims while retaining a verified digest and the per-session transaction. Use this option for intentionally separate copies. The PDF library is private and the policy publication model has its own workflow; byte equality never merges policy revisions.

After a failed job, a new upload may replace the claim and creates a new document ID. Existing hashless records remain readable and legacy queued jobs are supported. Hashless rows are not backfilled into the deduplication index. Versioned uploads overwritten before commit select the version of the successful submission. Later overwrites cannot change the pinned version.

## Deletion, reliability and rollout

Deleting a canonical document purges versions only under its own random-ID prefixes. Cleanup removes the claim only if owner, type and target still match. This prevents an older delete job from removing a concurrent replacement's claim or objects. Duplicate quarantine objects expire under the existing S3 lifecycle. Account purge processes owned document and receipt rows and releases claims with their targets. The active-account transaction condition prevents new sessions or dispatches after the deletion marker is set.

SQS can deliver a message more than once. Legacy queue messages without a generation continue through the lease check during rollout. Commit fencing protects result pointers even if a retry created more S3 versions before failure. Crashes after external calls can repeat work. The existing Textract client request token is scoped to the document and version. The pipeline does not guarantee exactly-once execution.

The Lambda API IAM policy adds ConditionCheckItem on the metadata table. Worker DeleteItem is limited to claim-prefixed keys. S3 version-read permission already exists. No table, index, queue, Lambda or AI model is added. Grouping claims and sessions in transactions adds DynamoDB write/read capacity, and hashing adds a bounded version read and Lambda work to submit. Reusing content avoids duplicate worker parsing, extraction storage and OCR for accepted duplicates. Measure large-file submit latency and SDK timeouts with an authorized AWS integration before release.

Roll out the UI that follows the returned canonical ID before enabling deduplication in the API. Ensure the worker and dispatcher permissions are in place at cutover. Older clients that poll the temporary session ID need an update. Creating an upload session remains a separate quota-bearing operation; submit replay is scoped to that session. Failed extraction may leave unreferenced S3 versions under the same document prefix until purge.

See [DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html), [S3 version reads](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html) and [SQS partial batch responses](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-errorhandling.html).
