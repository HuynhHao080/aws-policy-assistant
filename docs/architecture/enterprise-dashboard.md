# Enterprise Intelligence Dashboard

`GET /admin/dashboard?days=7|14|30` reads aggregates from the existing SAM stack. Organization Admin and the legacy metrics group have both required permissions, `operations.read` and `quality.read`. Platform Admin uses the existing usage/quota overview. Raw audit continues to require `audit.read`.

## Sources and metric availability

| Metric | Classification | Source and time scope |
|---|---|---|
| Policy catalogue, published, draft | Requires bounded aggregation, implemented | Policy rows as read. Total includes archived and legacy rows. Published counts the stored publication state regardless of effective date. A published policy with a pending draft is in both counts. |
| Processing distribution and pending processing tasks | Requires bounded aggregation, implemented | Document `StatusUpdatedAt` partitions for pending, processing and OCR, across all dates. Excludes account jobs, unsubmitted sessions and deletion states. |
| Completed and failed jobs, daily trends, latest activity and error categories | Requires bounded aggregation, implemented | Retained terminal document records by `updated_at` UTC in 7, 14 or 30 calendar days, including today so far. Errors are allowlisted, with an Other bucket. Deletion and later transitions can remove a record from these totals. |
| Mean and median time from submission to successful processing | Requires bounded aggregation, implemented | Terminal success records with valid `submitted_at` and `updated_at`. Includes processing and queue wait. Reports the sample count. |
| Question usage trend and limits | Available now | Existing quota reservations for the current and previous UTC month. Daily per-account and monthly global limits use the existing configuration. Reservations may include failed answers and checks that did not call the model. |
| Answers and latency | Available now | Current UTC month’s quality row. Tracks stored answers and mean pre-persistence response time since tracking started. |
| API response and pipeline activity | Available now | Response timestamp and observed processing records. |
| Aggregated audit activity | Requires bounded aggregation, implemented | Available to operators who also hold `audit.read`. Counts by action family for the selected UTC window. The dashboard response omits raw audit records. |
| Queue depth, DLQ and provider health | Requires telemetry integration | CloudWatch has existing SQS and operational alarms. Dashboard uses retained document state instead of reading alarms or probing providers. |
| Exact model invocations, provider latency, errors, tokens and per-day trends | Requires new instrumentation | The application persists question reservations and successful answer analytics. Neither has provider-call coverage. Model configuration is displayable. |
| Model cost and measured AWS charges | Unavailable | A token ledger and verified pricing would support estimates. Measured cost requires AWS billing data and cost attribution. |
| Retryable terminal failures, cumulative jobs and approval backlog | Unavailable | Workers recover eligible in-flight states. No durable manual retry classification, immutable job-transition history or approval queue exists. |

## Read bounds and data privacy

The API evaluates up to two pages of 50 policy rows and up to two pages of 50 records per document status. It uses a metadata-only projection. The published catalogue has no status index. The policy scan has a total request budget of 100 evaluated rows. Each document query uses the existing `StatusUpdatedAt` GSI. Terminal queries also limit the indexed time range. Continuations are consumed internally. A continuation remaining after the cap makes the affected section partial and its counts lower bounds. The API emits no cursor, row identifier, filename, content, customer identity or raw audit record. Reads across the GSI partitions are eventually consistent and do not form an atomic snapshot.

The new endpoint performs at most two policy scans, ten indexed document queries and three keyed usage reads after the existing authorization and quota checks. Callers with the additional audit grant use at most two audit query pages of 50 rows. Opening Overview also loads the existing usage endpoint. The date selector refreshes dashboard analytics. Cost drivers are DynamoDB reads and Lambda execution at operator refresh frequency. No new tables, new indexes, writes to business data or external calls are needed for aggregation. Larger catalogues can replace the bounded scans with write-side counters after profiling.

See [DynamoDB pagination](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.Pagination.html), [bounded scans](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Scan.html) and [GSI consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GSI.html).
