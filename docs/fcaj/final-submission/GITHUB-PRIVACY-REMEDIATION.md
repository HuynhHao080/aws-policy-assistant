# GitHub privacy remediation

The historical `scripts/operational_status.py` included a personal mailbox in a Cognito filter. The current version reads `POLICYOS_SELECTED_ADMIN_EMAIL` only when the operator supplies it. Do not commit the value, put it on a command line or use it in a public recording.

- Without the variable, the report shows `not_checked` with a null administrator flag. No Cognito user lookup runs. Other scoped readiness checks still run.
- With the variable, validate a bounded ASCII dot-atom mailbox, then encode the Cognito equality filter as a quoted value. One confirmed/verified user produces `verified`; the original administrator-group check remains. No match produces `not_registered`; multiple matches or a page token produce `indeterminate`. Provider lookup failures report a generic error.
- The report contains status and a boolean or null. It excludes email, username and the raw provider response. Both boto3 and `--aws-cli` transports are supported. Set the variable through a trusted local environment. Keep SDK/CLI diagnostic tracing off while doing a legitimate lookup. The existing CLI wrapper uses a temporary request file that is removed on normal exit.
- This tool operates on the pre-existing authorized target. Review account, stack, scope and profile before running it. It is not a deployment or runtime acceptance action.

The six Lambda `CodeUri` references use `policy_assistant/`. The three reviewed pinned ZIPs (`77a167f4…`, `7fccdc59…`, `d2f0c1f7…`) contain no `scripts/operational_status.py`. Removing the literal from the current branch leaves the historical object, prior source snapshots, fork copies and caches in place. The QUEST 28 sanitized asset is the public handover artifact. This work does not request history rewriting, force-push or deletion of original evidence.

A pattern review covered 305 tracked and proposed files in the checkout. Scoped target IDs and workstation examples, fixture addresses and service/transport addresses were reviewed separately. No additional confirmed private mailbox, credential, session token, OTP, presigned URL or SNS subscription URL was identified in that review. Pattern checks do not establish that all past revisions or third-party copies are clear.
