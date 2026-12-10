import copy
import json

import pytest

from evaluation import run
from evaluation.harness import offline
from evaluation.metrics import curated_support, ranking_metrics


def test_exact_binary_metrics_include_duplicate_slots_and_handle_empty_relevance():
    good = ranking_metrics(["a", "b"], {"a", "b"})
    assert good["recall@1"] == 0.5 and good["recall@3"] == 1 and good["ndcg@5"] == 1
    bad = ranking_metrics(["x", "a", "a", "b"], {"a", "b"})
    assert bad["recall@3"] == 0.5 and bad["precision@3"] == pytest.approx(1 / 3)
    assert bad["mrr@5"] == 0.5 and bad["ndcg@3"] < good["ndcg@3"]
    assert ranking_metrics([], {"a"})["recall@5"] == 0
    assert ranking_metrics(["x"], []) is None


def test_curated_support_requires_authorized_claim_text_and_claim_level_evidence():
    gold = [{"text":"The owner must submit a receipt.", "status":"supported", "evidence":["proof"]}]
    part = {"text":gold[0]["text"], "status":"supported", "source_ids":["S1"]}
    assert curated_support([part], gold, {"S1":"proof"})
    assert not curated_support([{**part, "text":"A receipt is optional."}], gold, {"S1":"proof"})
    assert not curated_support([part], gold, {"S1":"other"})
    assert not curated_support([{**part, "source_ids":["S1", "S2"]}], gold, {"S1":"proof", "S2":"proof"})


@pytest.mark.parametrize(
    "case_id, claim, cited_labels, relevant_count, supported",
    [
        pytest.param("Q01", "Có 14 ngày từ khi nhận hàng để yêu cầu hoàn tiền.",
                     ("refund-current",), 1, True, id="supported"),
        pytest.param("Q01", "Có dịch vụ đổi hàng qua bưu điện.",
                     ("refund-current",), 1, False, id="unsupported-with-valid-citation"),
        pytest.param("Q02", "Có 14 ngày từ khi nhận hàng và chỉ cần cung cấp biên nhận.",
                     ("refund-current",), 1, False, id="partially-supported"),
        pytest.param("Q01", "Không thể yêu cầu hoàn tiền sau khi nhận hàng.",
                     ("refund-current",), 1, False, id="contradicted"),
        pytest.param("Q01", "Hạn cuối yêu cầu hoàn tiền là ngày 15/05/2026.",
                     ("refund-current",), 1, False, id="invented-date"),
        pytest.param("Q05", "Phí gửi hàng đi bảo hành là 100.000 đồng.",
                     ("warranty-fee",), 1, False, id="invented-amount"),
        pytest.param("Q01", "Chỉ khách hàng thành viên có thể yêu cầu hoàn tiền trong 14 ngày.",
                     ("refund-current",), 1, False, id="invented-condition"),
        pytest.param("Q11", "Có thể hoàn tiền vào ví Mặt Trăng.", (), 0, False,
                     id="irrelevant-retrieved-evidence"),
        pytest.param("Q09", "Hai nguồn ghi lần lượt 20.000 đồng và 40.000 đồng. Cần xác minh kho áp dụng.",
                     ("fee-a", "fee-b"), 2, True, id="conflict-disclosed"),
        pytest.param("Q09", "Mọi kho đều áp dụng mức phí 20.000 đồng.",
                     ("fee-a", "fee-b"), 2, False, id="conflict-ignored"),
    ],
)
def test_authored_claim_support_is_separate_from_citation_provenance(
    monkeypatch, case_id, claim, cited_labels, relevant_count, supported
):
    """A retrieved source can be valid while the associated model claim is rejected."""
    corpus, golden, _ = run.load_dataset(run.DATASET)
    case = next(item for item in golden["questions"] if item["id"] == case_id)

    def mocked_reply(trace, _case, evidence, ranked):
        if cited_labels:
            refs = [
                next(source["source_id"] for source in ranked
                     if run.matcher(trace, evidence, [label], source))
                for label in cited_labels
            ]
        else:
            # The retriever found something, but no source answers this question.
            refs = [ranked[0]["source_id"]]
        status = "conflicting" if case_id == "Q09" else "supported"
        return {"answer": claim, "sources": refs, "parts": [
            {"text": claim, "status": status, "sources": refs},
        ]}

    monkeypatch.setattr(run, "scripted_output", mocked_reply)
    with offline(corpus) as trace:
        result, answer = run.evaluate_question(trace, case, golden["evidence"], True)

    assert result["status"] == 200
    expected_count = len(cited_labels) if supported else 0
    assert result["citations"] == result["valid_citations"] == expected_count
    assert result["precise_citations"] == (relevant_count if supported else 0)
    assert answer["grounded"] is supported
    if not supported:
        assert answer["answer"] != claim and answer["citations"] == []
    assert result["curated_support"] is (supported or case_id == "Q11")


def test_resolver_rejects_wrong_versions_wrong_pages_missing_and_cross_owner():
    corpus, golden, _ = run.load_dataset(run.DATASET)
    with offline(corpus) as trace:
        _, answer = run.evaluate_question(trace, golden["questions"][0], golden["evidence"], True)
        policy, = answer["citations"]
        assert run.resolve(trace, policy)
        assert not run.resolve(trace, {**policy, "policy_version_id":run.version_id("EVAL-REFUND", 1)})
        assert not run.resolve(trace, {**policy, "policy_version_id":run.version_id("EVAL-REFUND", 7)})
        assert not run.resolve(trace, {**policy, "section_id":"2"})
        case = next(row for row in golden["questions"] if row["id"] == "Q08")
        _, answer = run.evaluate_question(trace, case, golden["evidence"], True)
        pdf, = answer["citations"]
        assert run.resolve(trace, pdf)
        assert not run.resolve(trace, {**pdf, "page":2, "source_location":"page:2"})
        other = trace.documents["PRIVATE-PDF"]
        assert not run.resolve(trace, {**pdf, "doc_id":other["doc_id"], "document_extraction_version":other["extraction_version"]})


def test_full_runner_reports_temporal_and_authorization_results_without_content(tmp_path):
    assert run.main(["--output-dir", str(tmp_path)]) == 0
    raw = (tmp_path / "offline.json").read_text(encoding="utf-8")
    report = json.loads(raw)
    assert report["passed"] and report["inference"] == "scripted_only"
    assert report["scores"]["temporal_pass_rate"] == report["scores"]["authorization_pass_rate"] == 1
    assert report["scores"]["citation_regressions_pass_rate"] == 1
    assert report["scores"]["no_relevance_queries"] == 2
    assert all(value not in raw for value in ("CROSS-OWNER-PRIVATE-MARKER", "Thời hạn", "doc-333", "eval-bob", "excerpt"))
    summary = (tmp_path / "offline.md").read_text(encoding="utf-8")
    assert "Regression gates: PASS" in summary and "unpublication_gap" in summary


def test_cli_failures_have_distinct_safe_exit_codes(tmp_path, monkeypatch, capsys):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    corpus, golden, _ = run.load_dataset(run.DATASET)
    (dataset / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
    empty = copy.deepcopy(golden)
    empty["questions"] = []
    (dataset / "golden.json").write_text(json.dumps(empty), encoding="utf-8")
    assert run.main(["--dataset-dir", str(dataset), "--output-dir", str(tmp_path)]) == 2
    assert not (tmp_path / "offline.json").exists()

    def fail(*args):
        raise RuntimeError("RESTRICTED_FIXTURE_VALUE")

    monkeypatch.setattr(run, "run", fail)
    assert run.main(["--output-dir", str(tmp_path)]) == 2
    assert "RESTRICTED_FIXTURE_VALUE" not in capsys.readouterr().out


def test_cli_emits_report_on_threshold_failure(tmp_path):
    thresholds = tmp_path / "thresholds.json"
    thresholds.write_text(json.dumps({"retrieval":{"precision@5":1}}), encoding="utf-8")
    assert run.main(["--mode", "retrieval", "--thresholds", str(thresholds), "--output-dir", str(tmp_path)]) == 1
    report = json.loads((tmp_path / "retrieval.json").read_text(encoding="utf-8"))
    assert not report["passed"] and report["gates"][0]["metric"] == "precision@5"
