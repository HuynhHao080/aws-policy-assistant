# Testing and runtime evidence

| Evidence | Recorded result |
| --- | --- |
| Release engineering R7-RC2 | 637 Python tests passed, 11 live skips, 138 frontend tests passed, 13/13 Golden RAG gates offline. Release CI was recorded successful on application PR #5. |
| QUEST 25 candidate | 690 passed and 11 live skips at the recorded grouped baseline. Later focused runs recorded 158 and 6 passes separately. Frontend 139 passed. Golden RAG 13/13 with mocked responses. SAM lint passed on the accepted template. These counts describe different checkpoints. |
| Production RC2 | Guest public smoke and healthy health contract were recorded. This is evidence for public delivery and infrastructure. |
| Historical live R6 | Profile A passed. Profile B 11/13 independently verified. E2 grounding unresolved, X2 failed final attribution acceptance. English OCR extracted 2/2 pages on the improved fixture, O1 answer acceptance failed and O2 did not run. Vietnamese OCR missed the exploratory fixture. |

Authenticated RC2 browser and ordinary UI upload remain unverified. Those R7-RC2 historical gaps are distinct from later QUEST 26 runtime evidence on the separate acceptance stack. The 26/24/13 split is recorded across their historical scopes and does not extend R6 answer results to RC2 or the offline candidate. The counts in this table are retained as dated checkpoints.

Sources: dated release verdict, QUEST 25B verification log, authoritative traceability matrix, and final migration freeze.


## QUEST 26 acceptance and subsequent offline verification

The separate SS1 deployment at `8d52458` recorded **63 PASS, 0 PARTIAL, 0 FAIL**. Requirement 27 was closed through a controlled CloudWatch alarm, SNS action and actual mailbox receipt confirmed by the owner. See the [per-requirement results](TRACEABILITY.csv). Later focused Python runs, fixture-backed coverage, frontend, Golden RAG and SAM results are in the [consolidated test ledger](CONSOLIDATED-TEST-LEDGER.md). No overlapping results were summed.
