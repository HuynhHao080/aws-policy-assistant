# Consolidated test ledger

| Checkpoint | Scope | Observed result |
|---|---|---|
| QUEST 27 initial Python | Seven focused modules on the extracted accepted tree | **151 PASS, 77 SKIP, 2 dependency-related errors**. Results came from one run. |
| QUEST 27 targeted rerun | Only the two account-erasure cases affected by missing `joserfc` in the Moto Cognito extra | **2/2 PASS** after installing the missing dependency in a temporary location. Does not replace the original run. |
| QUEST 28 fixtures | Conflict and OCR modules, verified PDFs, sockets blocked | **86/86 PASS**. Covered the 20 conflict and 57 OCR cases originally skipped because the fixture directory was absent, plus nine already-executed cases. |
| QUEST 27 frontend | Offline npm install/build and frontend workflow tests | **139/139 PASS**. |
| QUEST 27 Golden RAG | Offline evaluator | **PASS**. |
| QUEST 27 SAM | SAM lint in Singapore target region with placeholders | **PASS**. |
| QUEST 29 focused | Operations tooling configuration, exact filter, status-only reports and both mocked transports, sockets blocked | **21/21 PASS**. |
| QUEST 26 runtime | Synthetic SS1 scenarios on the separate stack at `8d52458` | **63 PASS, 0 PARTIAL, 0 FAIL**. Separate from offline assertions. |

Counts overlap. They cannot be added to obtain a unique test total. The frozen archive and runtime receipts remain separate from the documentation and tooling update. The PR and main CI check this new public tree under the existing build/test-only workflow.
