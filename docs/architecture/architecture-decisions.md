# Architecture decisions

| Decision | Rationale and revisit trigger |
|---|---|
| Modular monolith with workers | Reuse SAM and the current SPA. Split deployment when a component needs separate scaling, permissions or release cadence. |
| One inference model | Keep Global Claude Haiku 5.5. Separate deterministic retrieval, checks and routing from generation. A semantic index requires an explicit design decision about embedding encoders and the existing single-model constraint. |
| Custom orchestration first | Fixed routes and bounded calls fit the present Lambda architecture. Evaluate AgentCore Runtime when managed sessions, longer jobs or integrated tracing solve a measured issue. Compare latency, IAM, telemetry exposure and cost on the same dataset. |
| DynamoDB relationship edges initially | One- and two-hop queries can use keyed adjacency records. Reassess Neptune after measuring variable-depth traversal requirements and access-control cost. |
| Durable application approvals first | Persist backend-checked transitions and decisions. Evaluate Standard Step Functions for long-lived or multi-step workflows with callbacks and EventBridge for scheduled reminders once delivery semantics are defined. |
| Preserve current release | Use additive APIs and migration gates. Keep existing frontend/API compatibility and retain historic evidence. |
| Owner-scoped PDF content claims | Verify the pinned object server-side. Store a transactional claim and per-session receipt in the existing table. Preserve distinct copies on explicit request and leave policy versioning to the policy workflow. See [PDF ingestion](pdf-ingestion.md). |
| Separate immutable policy publication table | Keep bounded catalogue scans and existing search contracts. Key history by policy and publication version. Atomically commit snapshots, pointer and audit with explicit approval. See [policy versioning](policy-versioning.md). |

AWS references: [AgentCore harness and Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/harness-vs-runtime.html), [Step Functions integration patterns](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html).
