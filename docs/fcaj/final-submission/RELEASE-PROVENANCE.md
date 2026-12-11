# PolicyOS AI release provenance

| Object | Content-addressed identity |
|---|---|
| Accepted application deployment (separate SS1 acceptance stack) | [`8d52458ca378d666d7d89ccf3c9820a2082e19f8`](https://github.com/HuynhHao080/aws-policy-assistant/commit/8d52458ca378d666d7d89ccf3c9820a2082e19f8) |
| Accepted Git tree | `4dc86b778550109f5f57708b17da659294cb7630` |
| Previous main merge | `80f4fb6034890fae1d49fcb08eae96d945ef60a7`, same accepted tree |
| Accepted API Lambda ZIP SHA-256 | `d2f0c1f7d0175cad102a1f7e698004a89ec603d37f9e0c2a6d8f718b42ed4691` |
| QUEST 26 source archive, as originally preserved | SHA-256 `927c01243a687273bbae14ad2629b45eb423a6e0adcc1e088652948700a4d35d` |
| QUEST 28 public ZIP | `PolicyOS-AI-FCAJ-DNTU-QUEST28-sanitized.zip`, SHA-256 `e0e0b858f93ef725d359025ec56da8b9aefd7ff51c867411d11667306fdc455d` |
| QUEST 29 documentation and tooling release | [`fcaj-2026-handover`](https://github.com/HuynhHao080/aws-policy-assistant/releases/tag/fcaj-2026-handover) is the handover label for the post-acceptance documentation revision. Its resolved commit and asset digest identify the publication. |

The QUEST 26 record of **63 passed, 0 partial, 0 failed** is bounded to the separate SS1 acceptance environment and the accepted application commit. The main documentation/tooling commit changes the repository tree while preserving Lambda code directory, template, frontend and build inputs. It has no AWS rollout. Production R7-RC2 kept its distinct recorded conformance of **60/63**, with 57 routes and 56 JWT-protected routes.

The published ZIP is the reviewed derivative. Its own outer, nested and redaction manifests distinguish original and distributed bytes. Automated GitHub “Source code” downloads represent the tagged Git tree, while the attached sanitized ZIP is the reviewed public distribution. Use the full commit IDs and SHA-256 to verify provenance independently from the release label.
