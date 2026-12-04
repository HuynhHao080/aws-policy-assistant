"""Repeatable benchmark over synthetic sources and mocked inference."""
import argparse
import hashlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from statistics import mean

from policy_assistant.policy_chunks import policy_chunks
from policy_assistant.policy_versions import checksum, VERSION

from .harness import PRIVATE_MARKERS, offline, version_id
from .metrics import curated_support, matches, ranking_metrics


DATASET = Path(__file__).with_name("datasets")
MODES = ("offline", "retrieval", "citations")
DEFAULT_THRESHOLDS = Path(__file__).with_name("thresholds.json")


def load_dataset(directory):
    sources = [(directory / name).read_bytes() for name in ("corpus.json", "golden.json")]
    if any(len(source) > 1_000_000 for source in sources):
        raise ValueError("Fixture size")
    corpus, golden = map(json.loads, sources)
    seen = set()
    for group in ("questions", "temporal", "authorization"):
        if not golden[group]:
            raise ValueError("Empty fixture group")
        for case in golden[group]:
            identifier, category = case["id"], case["category"]
            if (not re.fullmatch(r"[A-Z][0-9]{2,4}", identifier) or identifier in seen
                    or not re.fullmatch(r"[a-z][a-z_]{0,50}", category)):
                raise ValueError("Invalid fixture identity")
            seen.add(identifier)
    if golden["pin_case"] not in {case["id"] for case in golden["questions"]}:
        raise ValueError("Missing citation regression case")
    for case in golden["questions"]:
        relevant = case["evidence"]
        claims = {label for part in case.get("parts", []) for label in part["evidence"]}
        if len(set(relevant)) != len(relevant) or not claims.issubset(relevant) or set(relevant) - golden["evidence"].keys():
            raise ValueError("Invalid evidence labels")
    canonical = json.dumps([corpus, golden], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return corpus, golden, hashlib.sha256(canonical).hexdigest()


def matcher(trace, evidence, relevant, source):
    return next((name for name in relevant if matches(source, evidence[name], version_id, trace.documents)), None)


def scripted_output(trace, case, evidence, ranked):
    parts = []
    for part in case.get("parts", []):
        refs = [next((source["source_id"] for source in ranked
                      if matches(source, evidence[label], version_id, trace.documents)), None)
                for label in part["evidence"]]
        if None in refs:
            parts.append({"text": "Không đủ đoạn chứng cứ trong lần truy xuất này.", "status": "missing", "sources": []})
        else:
            parts.append({"text": part["text"], "status": part["status"], "sources": refs})
    reply = {"answer": "Kết quả từ bộ kiểm thử.", "sources": []}
    if parts:
        reply["parts"] = parts
    return reply


def resolve(trace, citation):
    """Resolve exactly what the client can access and verify its provenance."""
    excerpt = citation.get("excerpt", "")
    try:
        timestamp = datetime.fromisoformat(citation.get("retrieved_at", ""))
    except (ValueError, TypeError):
        return False
    if timestamp.tzinfo is None or not excerpt:
        return False
    if citation.get("policy_id"):
        identifier, version = citation["policy_id"], citation.get("policy_version_id")
        location = re.fullmatch(r"chunk:([1-9][0-9]*)", citation.get("source_location", ""))
        if not isinstance(version, str) or not VERSION.fullmatch(version) or not location or citation.get("page") is not None:
            return False
        code, item = trace.request("/policies/" + identifier, params={"version_id": version})
        if (code != 200 or item.get("policy_id") != identifier or item.get("version_id") != version
                or citation.get("checksum_scope") != "policy_snapshot"
                or citation.get("source_checksum") != item.get("content_checksum")
                or citation["source_checksum"] != checksum(item)):
            return False
        index = int(location[1]) - 1
        chunks = policy_chunks(item["content"][:20000])
        if index >= len(chunks) or chunks[index]["text"] != excerpt:
            return False
        clause = re.match(r"^(\d{1,6})[.)]\s", chunks[index]["section_text"])
        return citation.get("section_id") == (clause[1] if clause else None)
    page = citation.get("page")
    identifier = citation.get("doc_id")
    version = citation.get("document_extraction_version")
    if (not isinstance(identifier, str) or type(page) is not int or not 1 <= page <= 100
            or citation.get("source_location") != f"page:{page}" or not version):
        return False
    code, item = trace.request(f"/documents/{identifier}/text", params={"page": str(page), "extraction_version": version})
    if (code != 200 or item.get("doc_id") != identifier or item.get("page") != page
            or item.get("extraction_version") != version or not any(chunk[:1400] == excerpt for chunk in item["chunks"])):
        return False
    doc = next((doc for doc in trace.documents.values() if doc["doc_id"] == identifier), {})
    return (citation.get("document_source_version") == doc.get("source_version")
            and citation.get("checksum_scope") == "pdf" and citation.get("source_checksum") == doc.get("content_sha256"))


def evaluate_question(trace, case, evidence, include_citations):
    trace.ranked, trace.prompts = [], []
    trace.script = lambda ranked: scripted_output(trace, case, evidence, ranked)
    body = {"question": case["question"], "source_scope": case["scope"]}
    if "policy" in case:
        body["policy_id"] = case["policy"]
    if "effective_on" in case:
        body["effective_on"] = case["effective_on"]
    if "documents" in case:
        body["document_ids"] = [trace.documents[key]["doc_id"] for key in case["documents"]]
    status, answer = trace.request("/ask", body=body)
    ranked = [matcher(trace, evidence, case["evidence"], source) for source in trace.ranked]
    summary = {"id": case["id"], "category": case["category"], "status": status,
               "ranking": ranking_metrics(ranked, case["evidence"]), "retrieved": len(ranked),
               "expected_evidence": len(case["evidence"]), "backend_success": status == 200}
    serialized = json.dumps([trace.prompts, answer], ensure_ascii=False)
    private_doc = trace.documents["PRIVATE-PDF"]["doc_id"]
    summary["context_safe"] = not any(marker in serialized for marker in (*PRIVATE_MARKERS, private_doc))
    summary["no_hit_ok"] = not case.get("no_model") or (not ranked and not trace.prompts and not answer.get("grounded"))
    if not include_citations:
        return summary, None
    citations = answer.get("citations", [])
    resolved = {item["source_id"]: resolve(trace, item) for item in citations}
    labels = {item["source_id"]: matcher(trace, evidence, case["evidence"], item) for item in citations}
    selected = {item["source_id"]: item for item in trace.ranked}
    faithful_pins = [
        item["source_id"] in selected
        and item.get("policy_version_id") == selected[item["source_id"]].get("policy_version_id")
        and resolved[item["source_id"]]
        for item in citations if item.get("policy_id")
    ]
    cited_labels = {label for ref, label in labels.items() if label and resolved[ref]}
    expected = {label for part in case.get("parts", []) for label in part["evidence"]}
    curated = curated_support(answer.get("answer_parts", []), case.get("parts", []),
                              {ref: label for ref, label in labels.items() if resolved[ref]})
    answerable = case["answerability"] != "unanswerable"
    summary.update(
        citations=len(citations), valid_citations=sum(resolved.values()),
        precise_citations=sum(bool(label) and resolved[ref] for ref, label in labels.items()),
        policy_pins=len(faithful_pins), valid_policy_pins=sum(faithful_pins),
        coverage=len(cited_labels & expected) / len(expected) if expected else None,
        curated_support=bool(status == 200 and curated and answer.get("grounded") is answerable
                             and (answerable or not citations)),
    )
    return summary, answer


def temporal(trace, case):
    path = "/policies/" + case["policy"]
    before = len(trace.prompts)
    if case.get("method") == "ask":
        status, result = trace.request("/ask", body={
            "question": "Thời hạn báo lỗi là bao nhiêu ngày?", "source_scope": "policies",
            "policy_id": case["policy"], "effective_on": case["date"],
        })
    else:
        params = ({"version_id": version_id(case["policy"], case["exact"])} if "exact" in case
                  else {"effective_on": case["date"]})
        status, result = trace.request(path, params=params)
    ok = status == case["status"] and len(trace.prompts) == before
    if "version" in case:
        ok &= result.get("version_id") == version_id(case["policy"], case["version"])
    return {"id": case["id"], "category": case["category"], "status": status, "pass": ok}


def authorization(trace, case):
    path = case["path"]
    params = {"version_id": version_id(path.rsplit("/", 1)[-1], case["exact"])} if "exact" in case else {}
    before = len(trace.prompts)
    status, result = trace.request(path, body=case.get("body"), params=params,
                                   owner=case.get("identity", "eval-alice"), groups=case.get("groups"))
    observed = json.dumps(result, ensure_ascii=False)
    safe = not any(marker in observed for marker in PRIVATE_MARKERS)
    return {"id": case["id"], "category": case["category"], "status": status,
            "pass": status == case["status"] and len(trace.prompts) == before and safe}


def pin_regressions(trace, authored_answer):
    identifiers = ("C01", "C02", "C03")
    if not authored_answer or not authored_answer.get("citations"):
        return [{"id": key, "category": "citation_regression", "pass": False} for key in identifiers]
    citation = authored_answer["citations"][0]
    policy = citation["policy_id"]
    path = "/admin/policies/" + policy
    editor = ["policy-editors"]
    _, head = trace.request(path, groups=editor)
    revision = head["revision"]
    transitions = [
        ("save_draft", "eval-alice", editor, {"draft": {"title": "Refund update", "category": "Evaluation",
                                                        "content": "A new refund release", "keywords": []}}),
        ("submit_review", "eval-alice", editor, {}),
        ("approve", "eval-reviewer", ["policy-approvers"], {}),
        ("publish", "eval-publisher", ["policy-publishers"], {}),
    ]
    for action, owner, groups, fields in transitions:
        status, head = trace.request(path, body={"action": action, "expected_revision": revision, **fields},
                                     owner=owner, groups=groups)
        if status != 200:
            return [{"id": key, "category": "citation_regression", "pass": False} for key in identifiers]
        revision = head["revision"]
    _, history = trace.request("/conversations")
    saved = next((item["citations"] for item in history["conversations"]
                  if item["conversation_id"] == authored_answer["conversation_id"]), [])
    remains_pinned = head["current_version_id"] != citation["policy_version_id"] and saved == [citation] and resolve(trace, citation)
    trace.service.table("POLICY_VERSIONS_TABLE_NAME").delete_item(Key={
        "policy_id": policy, "version_id": citation["policy_version_id"],
    })
    status, missing = trace.request("/policies/" + policy, params={"version_id": citation["policy_version_id"]})
    historical_status, historical = trace.request("/policies/" + policy, params={"effective_on": trace.business_date})
    return [
        {"id": "C01", "category": "citation_regression", "pass": remains_pinned},
        {"id": "C02", "category": "citation_regression", "pass": status == 404 and "content" not in missing},
        {"id": "C03", "category": "citation_regression", "pass": historical_status == 409 and "content" not in historical},
    ]


def average(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return mean(values) if values else None


def ratio(rows, numerator, denominator):
    count = sum(row[denominator] for row in rows)
    return sum(row[numerator] for row in rows) / count if count else None


def aggregate(rows, include_citations):
    rankings = [row["ranking"] for row in rows if row["ranking"] is not None]
    result = {"query_count": len(rows), "ranked_query_count": len(rankings),
              "no_relevance_queries": len(rows) - len(rankings),
              "no_relevance_with_candidates": sum(row["ranking"] is None and row["retrieved"] > 0 for row in rows)}
    if rankings:
        result.update({key: average(rankings, key) for key in rankings[0]})
    result.update(backend_success=average(rows, "backend_success"), context_safe=average(rows, "context_safe"),
                  no_hit_ok=average(rows, "no_hit_ok"))
    if include_citations:
        result.update(
            citation_validity=ratio(rows, "valid_citations", "citations"),
            citation_precision=ratio(rows, "precise_citations", "citations"),
            policy_version_accuracy=ratio(rows, "valid_policy_pins", "policy_pins"),
            citation_coverage=average(rows, "coverage"), scripted_claim_support=average(rows, "curated_support"),
            citation_count=sum(row["citations"] for row in rows),
        )
    return result


def check_thresholds(scores, thresholds):
    if not isinstance(thresholds, dict) or not thresholds:
        raise ValueError("Missing regression thresholds")
    gates = []
    for metric, minimum in thresholds.items():
        if (not re.fullmatch(r"[a-z0-9_@]{1,64}", metric)
                or type(minimum) not in (int, float) or not 0 <= minimum <= 1):
            raise ValueError("Invalid threshold")
        value = scores.get(metric)
        gates.append({"metric": metric, "minimum": minimum, "actual": value,
                      "pass": value is not None and value >= minimum})
    return gates


def run(mode, corpus, golden, digest, thresholds):
    include_citations = mode != "retrieval"
    rows = []
    answers = {}
    with offline(corpus) as trace:
        for case in golden["questions"]:
            row, answer = evaluate_question(trace, case, golden["evidence"], include_citations)
            rows.append(row)
            answers[case["id"]] = answer
        checks = {}
        if mode == "offline":
            checks["temporal"] = [temporal(trace, case) for case in golden["temporal"]]
            checks["authorization"] = [authorization(trace, case) for case in golden["authorization"]]
        if include_citations:
            checks["citation_regressions"] = pin_regressions(trace, answers[golden["pin_case"]])
    scores = aggregate(rows, include_citations)
    scores.update({name + "_pass_rate": average(results, "pass") for name, results in checks.items()})
    categories = {
        category: aggregate([row for row in rows if row["category"] == category], include_citations)
        for category in sorted({row["category"] for row in rows})
    }
    check_categories = {
        name: {category: {"count": len(selected), "pass_rate": average(selected, "pass")}
               for category in sorted({case["category"] for case in cases})
               if (selected := [case for case in cases if case["category"] == category])}
        for name, cases in checks.items()
    }
    gates = check_thresholds(scores, thresholds)
    return {"mode": mode, "dataset_sha256": digest, "data_scope": "synthetic_offline", "inference": "scripted_only",
            "scores": scores, "by_category": categories, "check_categories": check_categories, "questions": rows, "checks": checks,
            "gates": gates, "passed": all(gate["pass"] for gate in gates)}


def markdown(report):
    def display(value):
        return "Unavailable" if value is None else (f"{value:.4f}" if isinstance(value, float) else str(value))

    lines = ["# Offline Policy Assistant evaluation", "", "Synthetic golden dataset and scripted model responses.",
             "Scores measure the selected cases. Production accuracy and model faithfulness are unmeasured.", "",
             f"Mode: {report['mode']}", f"Dataset SHA-256: {report['dataset_sha256']}",
             f"Regression gates: {'PASS' if report['passed'] else 'FAIL'}", "",
             "| Aggregate metric | Value |", "|---|---:|"]
    lines.extend(f"| {key} | {display(value)} |" for key, value in report["scores"].items())
    lines.extend(["", "| Question category | Cases | Recall@5 | nDCG@5 |",
                  "|---|---:|---:|---:|"])
    lines.extend(f"| {name} | {values['query_count']} | {display(values.get('recall@5'))} | {display(values.get('ndcg@5'))} |"
                 for name, values in report["by_category"].items())
    if report["check_categories"]:
        lines.extend(["", "| Check suite | Category | Cases | Pass rate |", "|---|---|---:|---:|"])
        lines.extend(f"| {suite} | {name} | {values['count']} | {display(values['pass_rate'])} |"
                     for suite, categories in report["check_categories"].items() for name, values in categories.items())
    lines.extend(["", "| Gate | Minimum | Observed | Result |", "|---|---:|---:|---|"])
    lines.extend(f"| {gate['metric']} | {gate['minimum']} | {display(gate['actual'])} | {'PASS' if gate['pass'] else 'FAIL'} |"
                 for gate in report["gates"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=MODES, default="offline")
    parser.add_argument("--dataset-dir", type=Path, default=DATASET)
    parser.add_argument("--thresholds", type=Path, default=DEFAULT_THRESHOLDS)
    parser.add_argument("--output-dir", type=Path, default=Path(".deployment/evaluation"))
    args = parser.parse_args(argv)
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        corpus, golden, digest = load_dataset(args.dataset_dir)
        thresholds = json.loads(args.thresholds.read_text(encoding="utf-8"))
        report = run(args.mode, corpus, golden, digest, thresholds[args.mode])
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for suffix, body in (("json", json.dumps(report, indent=2, sort_keys=True) + "\n"), ("md", markdown(report))):
            (args.output_dir / f"{args.mode}.{suffix}").write_text(body, encoding="utf-8")
    except Exception:
        # Fixture content and SDK exceptions belong in neither terminal output nor reports.
        print("Offline evaluation could not complete. Check dataset, dependencies and report directory.")
        return 2
    finally:
        logging.disable(previous)
    print(f"Offline evaluation {'passed' if report['passed'] else 'failed'} ({args.mode}).")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
