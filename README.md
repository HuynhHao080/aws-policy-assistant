<p align="center">
  <img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/policyos-ai-hero.png?design=editorial" width="100%" alt="PolicyOS AI · AWS serverless policy assistant with page-level citations. Example: 30 days, page 1. By Huỳnh Nhựt Hào.">
</p>

<p align="center">
  <a href="https://huynhhao080.github.io/aws-internship-worklog/5-workshop/"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/workshop.png?design=editorial" width="176" alt="Workshop · Step-by-step lab in English and Vietnamese"></a>
  <a href="https://huynhhao080.github.io/aws-internship-worklog/5-workshop/5.8-evidence/#ss1-live-recording"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/demo.png?design=editorial" width="176" alt="AWS Demo · 30-second acceptance recording"></a>
  <a href="https://huynhhao080.github.io/aws-internship-worklog/5-workshop/5.3-architecture/"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/architecture.png?design=editorial" width="176" alt="Architecture · AWS diagram and Console evidence"></a>
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/releases/tag/fcaj-2026-handover"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/release.png?design=editorial" width="176" alt="Release · reviewed ZIP and checksum"></a>
</p>

<p align="center">
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/blob/main/docs/api-contract.md"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/api-contract.png?design=editorial" width="176" alt="API Contract · routes and authorization"></a>
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/blob/main/docs/reproducibility/README.md"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/local-build.png?design=editorial" width="176" alt="Build Locally · setup and verification"></a>
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/blob/main/docs/fcaj/final-submission/TRACEABILITY.csv"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/traceability.png?design=editorial" width="176" alt="Traceability · 63-row SS1 acceptance matrix"></a>
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/blob/main/docs/fcaj/final-submission/CONSOLIDATED-TEST-LEDGER.md"><img src="https://raw.githubusercontent.com/HuynhHao080/aws-policy-assistant/main/docs/readme/test-ledger.png?design=editorial" width="176" alt="Test Ledger · recorded offline and live evidence"></a>
</p>

<p align="center">
  <a href="https://huynhhao080.github.io/aws-internship-worklog/vi/5-workshop/"><strong>Workshop tiếng Việt</strong></a>
  ·
  <a href="https://huynhhao080.github.io/aws-internship-worklog/5-workshop/"><strong>English Workshop</strong></a>
  ·
  <a href="https://github.com/HuynhHao080/aws-policy-assistant/actions/workflows/ci.yml"><img src="https://github.com/HuynhHao080/aws-policy-assistant/actions/workflows/ci.yml/badge.svg?branch=main" alt="Policy Assistant CI status on main"></a>
</p>

## PolicyOS AI

PolicyOS AI helps a shop answer warranty, refund, and delivery questions from published policies and a customer’s private PDFs. A customer can open the cited page and read the surrounding clause before deciding what to do. The public app uses fictional shop policies.

PolicyOS AI là dự án cá nhân trong chương trình First Cloud AI Journey. Người dùng tải PDF, đặt câu hỏi về chính sách và mở đúng trang chứa điều khoản để tự đối chiếu. [Nhật ký 24 tuần](https://huynhhao080.github.io/aws-internship-worklog/vi/1-worklog/) · [Báo cáo tiếng Việt](https://huynhhao080.github.io/aws-internship-worklog/vi/)

## See a citation open the source

[![PolicyOS AI opens the highlighted 30-day refund filing clause on page 1 of the SS1 test PDF](https://huynhhao080.github.io/aws-internship-worklog/images/policy-assistant/ss1-browser/citation-preview.png)](https://huynhhao080.github.io/aws-internship-worklog/5-workshop/5.8-evidence/#ss1-live-recording)

*SS1 acceptance recording. The cited test document explicitly gives a **30-day** filing deadline on **page 1**.* [Watch the recording](https://huynhhao080.github.io/aws-internship-worklog/workshop/policyos-ss1-demo.webm) · [Read the evidence](https://huynhhao080.github.io/aws-internship-worklog/5-workshop/5.8-evidence/)

## How the system works

| Layer | Design |
| --- | --- |
| **Identity and access** | CloudFront serves the frontend from a private S3 origin through Origin Access Control. Cognito handles sign-in with authorization code and PKCE. API Gateway validates JWTs. Lambda checks roles and document ownership. |
| **PDF ingestion** | The browser uploads to private, versioned S3 with a presigned POST. Strict submission can require the exact S3 VersionId and SHA-256. DynamoDB Streams and a dispatcher send work to SQS. A worker parses the submitted PDF version and uses Textract for eligible scanned pages. |
| **Retrieval and citations** | Lambda ranks authorized passages using lexical retrieval. Extractive mode returns cited passages without calling a model. AI mode uses the Global Claude Haiku 5.5 inference profile through Amazon Bedrock and validates citation references against the source and version. |
| **Customer and staff workflows** | Customers can revisit citations and saved conversations, send feedback, or share context with support by consent. Authorized staff can revise and publish shared policies. Account deletion processes private records and object versions asynchronously. |
| **Reliability and operations** | EventBridge schedules Recovery every minute. Separate dispatch and document dead-letter queues capture failures. CloudWatch and SNS surface alerts. CloudTrail Event History and AWS Budgets support operational review. |

[Open the AWS architecture diagram](https://huynhhao080.github.io/aws-internship-worklog/images/2-Proposal/policyos-ai-ss1-architecture.png) · [Architecture decisions](docs/architecture/architecture-decisions.md) · [API contract](docs/api-contract.md)

## Verified releases and known limitations

| Environment | Recorded result | Scope |
| --- | --- | --- |
| **SS1 acceptance deployment** | **63/63 requirements passed** at [`8d52458`](https://github.com/HuynhHao080/aws-policy-assistant/commit/8d52458ca378d666d7d89ccf3c9820a2082e19f8) · 56 routes, 55 JWT-protected | Includes authenticated browser use, page-level citations, OCR, native redrive, scheduled Recovery, and owner-confirmed SNS email delivery. |
| **Public R7-RC2 release** | **60/63 strict conformance** · 57 routes, 56 JWT-protected | The dated record confirms guest access and health. Authenticated browser use and the ordinary browser upload acceptance were not verified for this release. [Open the public guest UI](https://djreo5eptvwk5.cloudfront.net/) |

The legacy R6 Profile B run independently verified **11/13** cases. E2 failed grounding and X2 failed final source-attribution acceptance. The improved English scan passed text extraction, then failed its first answer-level check. The second answer was never run. The exploratory Vietnamese OCR fixture missed. These results belong to the historical R6 runs. [Testing evidence](docs/fcaj/final-submission/TESTING.md)

[63-row traceability matrix](docs/fcaj/final-submission/TRACEABILITY.csv) · [Offline test ledger](docs/fcaj/final-submission/CONSOLIDATED-TEST-LEDGER.md) · [Deployment records](docs/fcaj/final-submission/DEPLOYMENT.md) · [Release provenance](docs/fcaj/final-submission/RELEASE-PROVENANCE.md)

## Build and verify locally

Use **Python 3.12**, **Node.js 22.22.2** and **AWS SAM CLI**. In a clean checkout, select Python 3.12 and follow the [reproducibility guide](docs/reproducibility/README.md) to prepare the environment.

~~~powershell
python -m pip install -r policy_assistant/requirements.txt -r tests/requirements.txt
npm ci --prefix frontend --ignore-scripts
npm run build --prefix frontend
npm test --prefix frontend
python -m pytest tests -q
python -m evaluation.run --mode offline
sam validate --lint --region ap-southeast-1
sam build --template-file template.yaml
~~~

For an authorized AWS deployment, review the SAM template, pin artifacts by S3 VersionId, and inspect the CloudFormation Change Set before execution. Configure the frontend for that environment’s API and Cognito settings, then publish fingerprinted assets before the index. [Deployment Workshop](https://huynhhao080.github.io/aws-internship-worklog/5-workshop/5.4-deployment/)

## FCAJ / DNTU handover

The [FCAJ/DNTU release](https://github.com/HuynhHao080/aws-policy-assistant/releases/tag/fcaj-2026-handover) contains the reviewed public ZIP, its SHA-256 sidecar, and release provenance. The SS1 deployment identity remains `8d52458`. [Handover guide](docs/fcaj/final-submission/FINAL-HANDOVER.md) · [Worklog in English](https://huynhhao080.github.io/aws-internship-worklog/)

**Huỳnh Nhựt Hào** · Dong Nai Technology University · AWS First Cloud AI Journey
