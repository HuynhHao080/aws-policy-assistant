# Testing and runtime evidence

| Evidence | Recorded result |
| --- | --- |
| Release engineering R7-RC2 | 637 Python tests passed, 11 live skips, 138 frontend tests passed, 13/13 Golden RAG gates offline. Release CI was recorded successful on application PR #5. |
| QUEST 25 candidate | 690 passed and 11 live skips at the recorded grouped baseline. Later focused runs recorded 158 and 6 passes separately. Frontend 139 passed. Golden RAG 13/13 with mocked responses. SAM lint passed on the accepted template. These counts describe different checkpoints. |
| Production RC2 | Guest public smoke and healthy health contract were recorded. This is evidence for public delivery and infrastructure. |
| Historical live R6 | Profile A passed. Profile B 11/13 independently verified. E2 grounding unresolved, X2 failed final attribution acceptance. English OCR extracted 2/2 pages on the improved fixture, O1 answer acceptance failed and O2 did not run. Vietnamese OCR missed the exploratory fixture. |

Authenticated RC2 browser and ordinary UI upload remain unverified. Runtime proof for recovery races, native DLQs/redrive and SNS delivery remains open where indicated by the matrix. The 26/24/13 split is recorded across their historical scopes and does not extend R6 answer results to RC2 or the offline candidate. No test suite or production request was repeated for this package.

Sources: dated release verdict, QUEST 25B verification log, authoritative traceability matrix, and final migration freeze.
