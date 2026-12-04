# Offline RAG evaluation

Run from the repository root with Python 3.12.

```sh
python -m pip install -r policy_assistant/requirements.txt -r tests/requirements.txt
python -m evaluation.run --mode offline
python -m evaluation.run --mode retrieval
python -m evaluation.run --mode citations
```

The offline mode runs retrieval, citation resolution, refusal and calibrated mock output, temporal dates, permissions and re-publication regression checks. Retrieval mode scores the actual retrieval trace collected from `POST /ask`. Citations mode adds citation resolution, curated claim checks and publication regressions. The Lambda handler runs against Moto DynamoDB and versioned S3 in every mode. Converse uses authored fixture responses. An outbound AWS network attempt is blocked and fails the benchmark. AWS credentials and provider settings are not required.

Each mode writes JSON and Markdown to the ignored `.deployment/evaluation` directory. Use `--output-dir` for a separate destination. Exit codes are 0 for passing gates, 1 for a scored regression and 2 for invalid fixtures, configuration or evaluator failures. `--thresholds` selects a JSON file with explicit minima by mode. `--dataset-dir` selects a fixture directory with the same JSON schema. Unavailable gated metrics fail closed. Reports include a canonical dataset SHA-256 and per-case status codes, label counts and metric values, with no question text, document IDs, excerpts, prompts or answers.

## Golden specification

- `datasets/corpus.json` defines a fixed business date, catalogue heads, version schedules, private document owners and pre-extracted synthetic PDF pages. Policy version aliases use the policy ID and fixture ordinal to derive stable IDs. The runner maps PDF aliases to the actual S3 version IDs issued by Moto. These fixtures exercise the reader contract. The PDF parser and OCR paths are covered by the separate ingestion suite.
- `datasets/golden.json` defines a small manually reviewable set of cases. Each question specifies scope, optional stable policy ID, date or owned PDF aliases, answerability and relevant evidence labels. Each evidence label pins a version and source location, with an exact span and a real page or authored clause when applicable. Scripted answer parts carry authored claim text, status and independently reviewable label references.
- The date and authorization cases specify expected status and, where applicable, a version ordinal. The citation regression anchor is then published again through the real approval workflow. The runner removes the old snapshot only inside Moto to exercise failed exact resolution and a broken chronological chain.
- Review labels against the corpus before changing thresholds. The golden set is small and development-facing. A separate held-out dataset and human review of real Vietnamese answers are needed for generalization evidence.

See [methodology and metric denominators](../docs/ai/rag-evaluation.md).

## Conflict and workflow checks

Run `python -m evaluation.orchestration --suite conflict` for P2-03 candidates and human review, and `python -m evaluation.orchestration --suite workflow` for P2-04. Results are JSON with an explicit pass result for each fixture in `.deployment/evaluation`. Both commands use the real Lambda handler, mocked AWS and scripted classifier results. The output describes fixture behavior and does not measure production detection accuracy, AWS latency or model quality. See the [agent contracts and evaluation method](../docs/architecture/analysis-orchestration.md).
