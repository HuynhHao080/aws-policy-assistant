# Grounding follow-up on 15 December 2026

The separate SS1 acceptance environment was updated through a reviewed CloudFormation Change Set. The update preserved all 68 resource identities, 56 API routes and 55 JWT protections. Public R7-RC2 and the historical 63/63 acceptance matrix for commit `8d52458` retain their original scopes.

The API code ZIP deployed for this follow-up has SHA-256 `0f8730970d663fa628b3dabe2d1bd51d125baca39373ed4173c8d5abfd1d8e08`. This branch carries the exact `assistant.py` from that ZIP. The package also incorporates the single-clause PDF grounding change verified on 14 December.

## Browser verification

| Query | Observation |
| --- | --- |
| Samsung replacement window and drop damage | HTTP 200 with a grounded answer. The eligibility condition and 14-day window from first valid activation were checked on page 3. The drop-damage exclusion was checked on page 2. Both sources opened in the authenticated application and matched the document checksum and extraction version. |
| AppleCare+ fixed battery replacement deadline | One attempt returned HTTP 502. A targeted recheck returned HTTP 200 with insufficient evidence, no fixed number of days and no citations. |

The multi-clause Samsung outcome is assembled by the server from two verified clauses in the same selected PDF. The server rechecks ownership, status, versions and checksum. The path applies to a bounded class of replacement-and-exclusion questions. It does not establish a general ability to reconcile any policy combination.

## Offline regression

Python recorded 772 passes on the full attempt and seven passes after rerunning the cases that needed the cached Cognito test dependency. Eleven live integration cases were skipped. Frontend tests passed 139/139. Offline retrieval and citation evaluation passed. Conflict and workflow evaluations passed 2/2 and 14/14.

To include the original public-PDF cases locally, set `POLICYOS_PUBLIC_WARRANTY_PDFS` to the directory with the original Samsung and Apple PDF files. The fixture tests pin their SHA-256 digests. Unit cases for synthetic clauses, missing evidence, conflicting rules, owner isolation and changed versions run without those PDFs.
