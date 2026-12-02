# Retrieval and agent architecture

[P2-02 offline evaluation](rag-evaluation.md) measures lexical retrieval at evidence-span granularity, exact version and owner authorization, and scripted claim support. Historical questions can pin a single policy to an explicit Vietnam business date. Normal answer routing still selects the current effective head.

Policy evidence retains the exact immutable snapshot ID and canonical SHA-256. A chunk locator identifies the selected excerpt and a clause number is included only if authored in the text. PDF evidence pins the stored extraction/original S3 versions and actual page. Rechecking evidence before saving history keeps a stale head or unavailable source from being recorded as a new answer. Exact history views keep previously saved excerpts and report unavailable provenance explicitly. See [policy versioning](../architecture/policy-versioning.md).

Current flow: validate source scope → load authorized document versions/current publications → rank lexical evidence → one bounded Haiku 5.5 Global Converse call → validate structured parts and cited sources → recheck policy freshness and persist history. Deadline review is deterministic and runs independently of Bedrock.

Target flow: supervisor selects a fixed task; retrieval returns authorized immutable evidence handles; analysis, conflict, compliance or drafting produces a typed candidate; deterministic verification resolves citations and revision; reporting summarizes claims, missing evidence and suggested action. Risk scoring uses explicit configurable criteria and can surface unresolved assumptions. Review and publication require an authorized human decision.

| Stage | Inputs and permissions | Bounds and failure |
|---|---|---|
| Supervisor/retrieval | Task type, scope and verified actor; read access only | Bound pages, candidate count and wall clock |
| Analysis/drafting | Authorized excerpts and a task-specific schema | One initial inference budget per task; no arbitrary tools, memory or write permissions |
| Verification | Candidate and evidence snapshot | Reject unknown references, stale revisions and invalid structured output |
| Reporting | Verified evidence, status and review decision | Retain redacted metadata and evidence links. Surface provider failures distinctly from insufficient evidence |

Evaluate recall@k on labelled excerpts, exact source references, human-assessed citation precision and answer correctness. Add conflict precision/recall once there is labelled data. Track run IDs, stage timings, token counts and cost estimates when measured. Report offline fixture performance separately from live quality; keep any live inference run explicitly authorized.
