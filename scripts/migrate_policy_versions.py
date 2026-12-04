"""Plan or apply a bounded, explicit list of legacy policy snapshot imports."""
import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

from policy_assistant import policy_admin, policy_versions
from policy_assistant.service import Service


def backfill(service, policy_id, apply=False):
    head = service.policies.get_item(Key={"policy_id": policy_id}, ConsistentRead=True).get("Item")
    if not policy_versions.legacy_snapshot(head):
        return "ineligible"
    changes = policy_versions.preserve_legacy(service, head)
    if not changes:
        return "present"
    if not apply:
        return "ready"
    check = {
        "TableName": service.policies.name,
        "Key": {"policy_id": {"S": policy_id}},
        **policy_admin.expected_condition(head, policy_admin.revision(head)),
    }
    try:
        service.client("dynamodb").transact_write_items(TransactItems=[{"ConditionCheck": check}, *changes])
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException" and any(
            reason.get("Code") in ("ConditionalCheckFailed", "TransactionConflict")
            for reason in exc.response.get("CancellationReasons", [])
        ):
            return "conflict"
        raise
    return "written"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policies-table", required=True)
    parser.add_argument("--versions-table", required=True)
    parser.add_argument("--manifest", required=True, type=Path, help="JSON array of up to 250 policy IDs")
    parser.add_argument("--region", default="ap-southeast-1")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-versions-table")
    args = parser.parse_args()
    if args.apply and args.confirm_versions_table != args.versions_table:
        parser.error("--apply requires --confirm-versions-table matching the destination")
    if args.manifest.stat().st_size > 50_000:
        parser.error("Manifest exceeds its size limit")
    ids = json.loads(args.manifest.read_text(encoding="utf-8"))
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 250
            or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) for value in ids)):
        parser.error("Manifest must be an array of 1–250 valid policy IDs")
    os.environ["AWS_REGION"] = args.region
    os.environ["POLICY_VERSIONS_TABLE_NAME"] = args.versions_table
    table = boto3.resource("dynamodb", region_name=args.region).Table(args.policies_table)
    service = Service(None, table)
    counts = Counter()
    unique = list(dict.fromkeys(ids))
    for offset, policy_id in enumerate(unique, 1):
        counts[backfill(service, policy_id, apply=args.apply)] += 1
        print(json.dumps({"processed": offset, "total": len(unique), "counts": dict(counts)}))
    return 1 if counts["conflict"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
