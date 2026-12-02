# P4-01A.1 release manifest

The machine-readable record in `.deployment/p401a1-20261117/release-manifest.json` identifies local artifact hashes and verification evidence. Its source basis is `main` at `fe654d297b9533eb28bd75ba1f019d418ed3bd19` plus the allowlisted working-tree bytes at snapshot time. A checkout of that commit alone cannot recreate the candidate.

The source ZIP includes a complete per-file size and SHA-256 inventory. The verifier checks both the archive and the full eligible source path/byte set. A repeat packaging check compares source ZIP digests. Build evidence distinguishes the isolated SAM template, Lambda payload and frontend files. The manifest records the actual tool/dependency versions, test outcomes, excluded paths and staging parameters. No artifact has an approved S3 object version or AWS change-set identity.

SAM and frontend byte reproduction depends on the pinned inputs, toolchain and resolved dependency set. Python requirements still use a boto3 version range. The dependency inventory describes the verified build. Any rebuild requires a new hash and comparison. Frontend config remains a placeholder for the isolated pilot outputs. [Isolation](pilot-staging-isolation.md) · [Authorization](pilot-authorization-checklist.md)
