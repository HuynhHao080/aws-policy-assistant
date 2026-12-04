"""Binary evidence-span ranking scores. Positions occupied by duplicates still count."""
import math


def ranking_metrics(ranked, relevant):
    relevant = set(relevant)
    if not relevant:
        return None
    seen = set()
    hits = []
    for label in ranked[:5]:
        applies = label in relevant and label not in seen
        hits.append(int(applies))
        if applies:
            seen.add(label)
    scores = {}
    for depth in (1, 3, 5):
        top = hits[:depth]
        gain = sum(hit / math.log2(rank + 2) for rank, hit in enumerate(top))
        ideal = sum(1 / math.log2(rank + 2) for rank in range(min(depth, len(relevant))))
        scores[f"recall@{depth}"] = sum(top) / len(relevant)
        scores[f"precision@{depth}"] = sum(top) / depth
        scores[f"ndcg@{depth}"] = gain / ideal
    scores["mrr@5"] = next((1 / rank for rank, hit in enumerate(hits, 1) if hit), 0.0)
    return scores


def matches(source, label, version_id, documents):
    excerpt = source.get("excerpt")
    if not isinstance(excerpt, str) or label["span"] not in excerpt or source.get("source_location") != label["location"]:
        return False
    if "policy" in label:
        key = label["policy"]
        return (source.get("policy_id") == key and source.get("policy_version_id") == version_id(key, label["version"])
                and source.get("section_id") == label.get("section"))
    doc = documents[label["document"]]
    return (source.get("doc_id") == doc["doc_id"] and source.get("page") == label["page"]
            and source.get("document_extraction_version") == doc["extraction_version"])


def curated_support(parts, expected, citation_labels):
    """Check authored claim text against its explicitly adjudicated evidence."""
    if not isinstance(parts, list) or len(parts) != len(expected):
        return False
    for part, gold in zip(parts, expected):
        if part.get("text") != gold["text"] or part.get("status") != gold["status"]:
            return False
        labels = [citation_labels.get(ref) for ref in part.get("source_ids", [])]
        if len(labels) != len(gold["evidence"]) or set(labels) != set(gold["evidence"]):
            return False
    return True
