# PolicyOS AI

PolicyOS AI is a Vietnamese-language AWS application that helps a shop answer warranty, refund and delivery questions from published policies or a customer's private PDFs. Readers can inspect the cited page and its surrounding context. The public demo uses fictional shop content.

**Release R7-RC2 · Deployed · Partial production acceptance · Ready for handover.** The deployment and public smoke were recorded on 8 December 2026 ICT. [Public demo](https://djreo5eptvwk5.cloudfront.net/) · [Public health endpoint](https://ctgt5w6emf.execute-api.ap-southeast-1.amazonaws.com/Prod/health)

## What the application does

- Cognito manages sign-up, account recovery and authorization code with PKCE. API Gateway validates JWTs and Lambda checks application roles and resource ownership. Tenant isolation applies to document metadata, text, download, deletion, retrieval and saved conversations.
- Users upload PDFs directly to private S3 through a presigned POST. The optional strict API binds the exact S3 VersionId and SHA-256 before processing. DynamoDB Streams dispatches work to SQS. A worker calls an isolated text parser or asynchronous Textract for eligible image-only pages. EventBridge schedules recovery every minute.
- The system ranks authorized passages with lexical retrieval over words and phrases. It sends selected excerpts to Amazon Bedrock in AI mode and validates source IDs, versions and citations. The interface also offers extractive source lookup without a model call. Global Claude Haiku 5.5 can process inference outside Singapore.
- Customers can reopen sources and conversation history and request support. Authorized staff can publish shared policies with revisions and validity controls. Private PDFs remain owner-scoped. The account-deletion workflow removes private records and document versions asynchronously.

## AWS architecture

| Layer | Services and responsibilities |
|---|---|
| Application and identity | CloudFront with Origin Access Control, private frontend S3 origin, Cognito, API Gateway HTTP API and Python 3.12 Lambda |
| Document processing | Private versioned S3, DynamoDB, Streams, dispatcher, SQS, worker, isolated PDF Parser and Textract |
| Answers | Lexical retrieval and source validation in Lambda, Bedrock generation in AI mode, DynamoDB history |
| Operations | EventBridge recovery, distinct dispatch and document DLQs, CloudWatch logs and alarms, SNS, CloudTrail Event History and AWS Budgets |

Stack `policy-assistant` in `ap-southeast-1` reached `UPDATE_COMPLETE` at 16:25:42 ICT. The API and Worker ran RC2 and four Lambda functions retained QUEST 15 code. Readback preserved 68/68 physical identities and found 57 routes, 57 integrations and 56 protected routes. CloudFront public smoke passed 12/12 and the health response was HTTP 200 with `status=healthy`.

## Local reproduction and deployment

Use Python 3.12, Node.js/npm and AWS SAM CLI in a clean checkout. Keep generated dependencies and actual runtime configuration local. The following commands describe reproduction and were not run in the final handover.

```powershell
python -m pip install -r policy_assistant/requirements.txt -r tests/requirements.txt
npm ci --prefix frontend --ignore-scripts
npm run build --prefix frontend
npm test --prefix frontend
python -m pytest tests -q
sam validate --lint --region ap-southeast-1
sam build
```

For an authorized environment, configure an AWS profile and environment-specific stack parameters. Review `template.yaml`, artifact hashes and rollback references before preparing a CloudFormation Change Set. Pin Lambda artifacts by S3 VersionId. Review the Change Set before execution. Publish fingerprinted frontend assets before the index, with environment-specific config kept separate. [Source and reproducibility guides](https://github.com/HuynhHao080/aws-policy-assistant) · [Bilingual workshop](https://huynhhao080.github.io/aws-internship-worklog/)

## Recorded tests and limitations

| Evidence | Result |
|---|---|
| Offline regression | Backend 637 PASS and 11 live SKIP. Frontend 138 PASS. Golden RAG 13/13. |
| Offline QA | Integrated 250 PASS and final focused 28 PASS. A single mock campaign counted 119 submissions, six synthetic responses and terminal cleanup for four PDFs and two accounts. These suites can overlap. |
| Historical live R6 | Profile B 11/13 verified. E2 failed grounding and X2 failed final source attribution. English OCR recognized 2/2 pages on the improved 300-DPI fixture. O1 failed answer acceptance, O2 was unexecuted and Vietnamese OCR missed on the exploratory fixture. |
| R7-RC2 | Six targeted AI API cases, the authenticated production browser journey and ordinary UI upload remain unverified. The API-only campaign was closed because of runner scope and cleanup recovery limits. |

Public demonstration can show the guest screen and replay the recorded R6 evidence for F1, 30 days on page 1, and C1, seven business days on page 2. Runtime delivery to both DLQs, execution of scheduled recovery and receipt of SNS email remain unverified for the release. After a hard Worker timeout, Recovery can replace `dispatch_id` before SQS redelivery, affecting the terminal DLQ signal. AWS Budgets alerts can be delayed. Use the account's billing records for actual cost.

## Author

**Huỳnh Nhựt Hào** · DNTU · AWS First Cloud Journey internship project. [GitHub profile](https://github.com/HuynhHao080)

## FCAJ / DNTU submission checkpoint

Production R7-RC2 retains **60/63 strict SS1 conformance** and **57 routes / 56 JWT**. This candidate implements **63/63 offline**, with the final **56 routes / 55 JWT** contract. It has not been deployed. Runtime acceptance is partial. See the [traceability matrix](docs/fcaj/final-submission/TRACEABILITY.csv), [test evidence](docs/fcaj/final-submission/TESTING.md), and [deployment status](docs/fcaj/final-submission/DEPLOYMENT.md).
