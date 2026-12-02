# P4-01A.1 Git hygiene

The private repository inventory records paths and Git XY status only. It separates source, synthetic fixtures, generated files, deployment output, auth artifacts and material requiring review. Its baseline is branch `main` at `fe654d297b9533eb28bd75ba1f019d418ed3bd19`. Prior staged and working changes require preservation.

The `.aws-sam/` ignore rule already covered new build paths while 2,192 paths were previously tracked. Added rules cover dedicated SAM build/cache directories and local npm configuration. Archive filtering now also excludes nested, case-insensitive generated and auth paths, including sessions and signed-URL files. Regenerate outputs in isolated directories.

1. Record HEAD, current index fingerprint, staged status and exact affected paths. Validate with `git check-ignore --no-index`.
2. Preview `git rm -n -r --cached -- .aws-sam` and `git rm -n --cached -- jwt_token.tmp` separately. Stop if the preview fails or overlaps unrelated staged changes. Preserve existing staged deletions and modifications. Avoid forced removal.
3. Only after explicit approval for each path set, remove the `-n` option from the corresponding command. Verify working-file presence and the staged diff, then obtain separate approval for any commit or publication.

Index-only remediation leaves earlier Git blobs reachable. Public Git release requires a reviewed clean source export or separately approved coordinated history remediation. [Security review](../security/pre-release-security-review.md)
