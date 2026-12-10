"""Offline planner and evidence verifier for the temporary SS1 QA Lambda layer."""
import argparse
import json
import re
import secrets
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import BotoCoreError, ClientError
from requests import RequestException

from .ss1_isolated_acceptance import Campaign, fixtures
from .ss1_isolated_operations import queue_ref, records
from .ss1_isolated_release import (
    ACCOUNT, REGION, ROLE, STACK, b64, client, deployed_target, digest, isolated_session, load_bundle, read, require,
    write_new,
)
from .ss1_qa_probe import ARN, TARGET

WORKER = "PolicyAssistantWorker"
API = "PolicyAssistantFunction"
PARSER = "PdfParser"
DISPATCH = "DocumentDispatcher"
CASES = {"hard-timeout": (WORKER,), "lost-put": (WORKER,), "trace": (API, DISPATCH, WORKER, PARSER)}
TABLE = f"{STACK}-DocumentMetadata"
LAYER = rf"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:policyos-ss1-qa-probe:[1-9]\d*"


def pack(path):
    entry = ZipInfo("python/ss1_qa_probe.py", (2026, 12, 10, 0, 0, 0))
    entry.compress_type = ZIP_DEFLATED
    entry.external_attr = 0o644 << 16
    with ZipFile(path, "x") as archive:
        archive.writestr(entry, Path(__file__).with_name("ss1_qa_probe.py").read_bytes())
    return {"sha256": digest(path.read_bytes()), "file": path.name}


def binding(directory, template, receipt, case):
    value = read(directory / "binding.json")
    require(value["stack"] == receipt["stack_id"] and value["case"] == case
            and re.fullmatch(r"[a-f0-9]{32}", value["run"])
            and re.fullmatch(r"doc-[a-f0-9]{32}", value["doc"])
            and isinstance(value["version"], str) and value["version"] not in ("null", "")
            and re.fullmatch(r"[a-f0-9]{64}", value["sha256"]), "Binding does not identify the isolated versioned fixture")
    require(set(value["functions"]) == set(TARGET)
            and all(re.fullmatch(re.escape(ARN + role + "-") + r"[A-Za-z0-9]+", function)
                    for role, function in value["functions"].items()), "Unexpected Lambda identity")
    for key, logical in (("queue", "PolicyAssistantDocumentQueue"), ("dlq", "PolicyAssistantDocumentDLQ")):
        name = template["Resources"][logical]["Properties"]["QueueName"]
        require(value[key] == f"arn:aws:sqs:{REGION}:{ACCOUNT}:{name}", "Unrecognized queue ARN")
    require(value["stream"].startswith(f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{TABLE}/stream/"),
            "Unexpected document stream ARN")
    return value


def baseline(proof, bound, template, pins, role):
    value = read(proof / f"{role}.before.json")
    properties = template["Resources"][role]["Properties"]
    pin = "parser_signup" if role == PARSER else "shared"
    require(value["FunctionArn"] == bound["functions"][role] and value["CodeSha256"] == b64(pins[pin]["sha256"])
            and value["Handler"] == properties["Handler"] == ".".join(TARGET[role])
            and value["Role"] == f"arn:aws:iam::{ACCOUNT}:role/{STACK}-{role}Role"
            and value["Runtime"] == properties["Runtime"] and value["Timeout"] == properties["Timeout"]
            and value["State"] == "Active" and value.get("LastUpdateStatus", "Successful") == "Successful",
            f"Frozen Lambda baseline mismatch for {role}")
    return value


def plan(proof, bound, template, pins, layer_arn):
    require(re.fullmatch(LAYER, layer_arn), "Use a versioned QA layer in the isolated account only")
    commands = []
    for role in CASES[bound["case"]]:
        value = baseline(proof, bound, template, pins, role)
        variables = value.get("Environment", {}).get("Variables", {})
        old_layers = [layer["Arn"] for layer in value.get("Layers", [])]
        require(not any(key.startswith("SS1_QA_") for key in variables) and layer_arn not in old_layers
                and len(old_layers) < 5, "Unexpected existing QA configuration")
        restore = {"FunctionName": value["FunctionArn"], "Handler": value["Handler"], "Layers": old_layers,
                   "Environment": {"Variables": variables}}
        updated = {**restore, "RevisionId": value["RevisionId"], "Handler": "ss1_qa_probe.handler",
                   "Layers": [*old_layers, layer_arn], "Environment": {"Variables": {
                       **variables, "SS1_QA_FUNCTION_ARN": value["FunctionArn"], "SS1_QA_ROLE": role,
                       "SS1_QA_RUN": bound["run"], "SS1_QA_DOCUMENT": bound["doc"],
                       "SS1_QA_MODE": bound["case"] if role == WORKER else "trace",
                   }}}
        commands.append((role, updated, restore))
    for role, updated, restore in commands:
        write_new(proof / f"{role}.apply.json", updated)
        write_new(proof / f"{role}.restore-base.json", restore)
    return {"planned": list(CASES[bound["case"]]), "aws": 0}


def restore_plan(proof, bound):
    for role in CASES[bound["case"]]:
        want = read(proof / f"{role}.apply.json")
        actual = read(proof / f"{role}.armed.json")
        old = read(proof / f"{role}.before.json")
        require(actual["FunctionArn"] == bound["functions"][role] and actual["CodeSha256"] == old["CodeSha256"]
                and actual["Handler"] == want["Handler"] and actual["Environment"] == want["Environment"]
                and [x["Arn"] for x in actual.get("Layers", [])] == want["Layers"]
                and all(actual[key] == old[key] for key in ("Role", "Runtime", "Timeout"))
                and actual["State"] == "Active" and actual.get("LastUpdateStatus") == "Successful",
                f"QA configuration changed independently for {role}")
        command = read(proof / f"{role}.restore-base.json")
        require(command["FunctionName"] == bound["functions"][role], "Restore target mismatch")
        write_new(proof / f"{role}.restore.json", {**command, "RevisionId": actual["RevisionId"]})
    return {"restore_planned": list(CASES[bound["case"]]), "aws": 0}


def read_events(path, bound, role):
    trace, timeouts = [], set()
    payload = read(path)
    require(not payload.get("nextToken") and not payload.get("NextToken"), "CloudWatch export is not complete")
    for event in payload["events"]:
        line = event["message"].strip()
        if line.startswith("SS1TRACE "):
            row = json.loads(line.removeprefix("SS1TRACE "))
            if row.get("run") == bound["run"] and row.get("doc") == bound["doc"]:
                require(row.get("function") == bound["functions"][role], "Log function identity mismatch")
                trace.append({**row, "ms": event["timestamp"], "role": role})
        elif line.startswith("REPORT ") and re.search(r"\bStatus:\s*timeout\b", line):
            match = re.search(r"RequestId:\s+([0-9a-f-]{36})\b", line)
            if match:
                timeouts.add(match[1])
        elif line.startswith("{"):
            line = json.loads(line)
            if line.get("type") == "platform.report" and line.get("record", {}).get("status") == "timeout":
                timeouts.add(line["record"].get("requestId"))
    return trace, timeouts


def only(items, message):
    require(len(items) == 1, message)
    return items[0]


def correlate(bound, rows, result):
    def events(role, kind):
        return [r for r in rows if r["role"] == role and r["event"] == kind]

    submitted = only([r for r in events(API, "submit") if r["status"] == 200 and r["version"] == bound["version"]
                      and r.get("api_request")], "Missing or ambiguous successful strict API receipt")
    txn = only([r for r in events(API, "submit_commit") if r["request"] == submitted["request"]
                and r.get("request_id") and r.get("generation") == result.get("dispatch_id")],
               "DynamoDB transaction does not bind the submitted dispatch generation")
    generation = txn["generation"]
    stream = only([r for r in events(DISPATCH, "stream") if r["stream"] == bound["stream"]
                   and r["generation"] == generation and str(r["sequence"]).isdecimal()], "Uncorrelated DynamoDB stream sequence")
    queue_url = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{bound['queue'].rsplit(':', 1)[-1]}"
    send = only([r for r in events(DISPATCH, "enqueue") if r["request"] == stream["request"] and r["queue"] == queue_url
                 and r["generation"] == generation and r.get("message")], "Uncorrelated Dispatcher SQS receipt")
    delivery = only([r for r in events(WORKER, "receive") if r["source"] == bound["queue"]
                     and r["message"] == send["message"] and r["generation"] == generation],
                    "Uncorrelated SQS Worker invocation")
    require(any(r["version"] == bound["version"] and r["request"] == delivery["request"]
                for r in events(WORKER, "input_read")), "Worker did not read the pinned quarantine version")
    call = only([r for r in events(WORKER, "parser_call") if r["request"] == delivery["request"]
                 and r["version"] == bound["version"] and r["sync"] is True and r["ok"] is True
                 and r["target"] == bound["functions"][PARSER].rsplit(":", 1)[-1]], "Missing synchronous Parser invocation")
    only([r for r in events(PARSER, "parser_read") if r["call"] == call["call"] and r["ok"] is True
          and r["version"] == bound["version"]], "Parser result does not bind the same correlation and version")
    commit = only([r for r in events(WORKER, "output_commit") if r["request"] == delivery["request"]
                   and r["source"] == result.get("source_version") and r["extraction"] == result.get("extraction_version")],
                  "Terminal output references were not committed by the correlated Worker")
    versions = {(r["key"].rsplit("/", 1)[-1], r["version"]) for r in events(WORKER, "output_put")
                if r["request"] == commit["request"] and r["status"] == 200}
    require(versions == {("source.pdf", commit["source"]), ("extraction.json", commit["extraction"])}
            and result.get("status") == "processed" and result.get("content_sha256") == bound["sha256"]
            and result.get("s3_version") == bound["version"], "Output receipt or terminal integrity mismatch")
    return {"generation": generation, "stream_sequence": stream["sequence"], "message": send["message"],
            "worker": delivery["request"], "parser_call": call["call"]}


def hard_timeout(bound, rows, timeouts, result, raw_message):
    generation = result.get("dispatch_id")
    waits = {r["request"] for r in rows if r["event"] == "wait_for_runtime_timeout" and r.get("generation") == generation}
    pinned_reads = {r["request"] for r in rows if r["event"] == "input_read" and r["version"] == bound["version"]
                    and r.get("generation") == generation}
    receives = [r for r in rows if r["event"] == "receive" and r["request"] in waits & timeouts & pinned_reads
                and r["source"] == bound["queue"] and r["generation"] == generation]
    require(len(receives) == 3 and {str(r["attempt"]) for r in receives} == {"1", "2", "3"}
            and len({r["message"] for r in receives}) == 1 and all(r["message"] for r in receives),
            "Missing native runtime timeout reports for all three receives of one delivery")
    require(raw_message["Attributes"]["DeadLetterQueueSourceArn"] == bound["queue"]
            and json.loads(raw_message["Body"]) == {"doc_id": bound["doc"], "dispatch_id": generation},
            "DLQ delivery lacks native source or generation evidence")
    require(result.get("status") == "failed" and result.get("error_code") == "processing_retry_limit"
            and result.get("attempts") == 3 and result.get("s3_version") == bound["version"]
            and result.get("content_sha256") == bound["sha256"], "Unexpected terminal hard-timeout state")
    return {"message": receives[0]["message"], "generation": generation, "timeouts": len(receives)}


def lost_put(bound, rows, before_delete, after_delete):
    lost = only([r for r in rows if r["event"] == "receipt_withheld"], "Expected exactly one withheld PUT receipt")
    version, key = lost["version"], lost["key"]
    generation = before_delete.get("dispatch_id")
    require(re.fullmatch(rf"documents/{bound['doc']}/[a-f0-9]{{32}}/source\.pdf", key)
            and version not in (None, "", "null") and lost["request_id"], "Invalid provider PUT receipt")
    operation = key.split("/")[-2] + "_source"
    matches = lambda r: r.get("key") == key and r.get("version") == version
    only([r for r in rows if r["event"] == "output_put" and matches(r) and r["status"] == 200
          and r["request_id"] == lost["request_id"] and r["request"] == lost["request"]
          and r["generation"] == generation], "S3 did not acknowledge the same output")
    intent = before_delete.get("output_intents", {}).get(operation, {})
    require(before_delete.get("s3_version") == bound["version"] and before_delete.get("content_sha256") == bound["sha256"]
            and intent.get("phase") == "armed" and intent.get("generation") == generation and intent.get("seen") is False,
            "Unobserved PUT did not leave an armed durable intent")
    transfer = only([r for r in rows if r["event"] == "tombstone_intent" and r["operation"] == operation
                     and r["owner_absent"] is True and r["status"] == "output_cleanup"
                     and r["generation"] == generation and r["phase"] == "armed" and r["seen"] is False],
            "Armed unobserved PUT was not durably transferred to the owner-free tombstone")
    sweep = [r for r in rows if r["event"] == "output_list" and r["key"] == key
             and version in r["versions"] and r["ms"] >= transfer["ms"]]
    require(any(any(c["event"] == "output_checkpoint" and c["operation"] == operation
                    and c["request"] == s["request"] and c["ms"] >= s["ms"]
                    for c in rows)
                and any(d["event"] == "output_delete" and matches(d) and d["request"] == s["request"]
                        and d["ms"] >= s["ms"] for d in rows) for s in sweep)
            and not any(r["event"] == "output_commit" and r["source"] == version for r in rows)
            and after_delete.get("status") == "deleted" and not after_delete.get("output_intents"),
            "Missing operation-level S3 observation, checkpoint, deletion or terminal evidence")
    return {"operation": operation, "version": version, "provider_request": lost["request_id"]}


def row(file, bound):
    deserialize = TypeDeserializer().deserialize
    value = {k: deserialize(v) for k, v in read(file)["Item"].items()}
    require(value["doc_id"] == bound["doc"], "DynamoDB snapshot refers to a different document")
    return value


def verify(proof, bound, template, pins):
    rows, timeouts = [], set()
    for role in CASES[bound["case"]]:
        before = baseline(proof, bound, template, pins, role)
        after = read(proof / f"{role}.after.json")
        fields = ("FunctionArn", "CodeSha256", "Handler", "Runtime", "Role", "Timeout", "MemorySize", "Layers", "Environment")
        require(all(before.get(k) == after.get(k) for k in fields)
                and after["State"] == "Active" and after.get("LastUpdateStatus") == "Successful",
                f"Lambda baseline was not restored for {role}")
        events, reports = read_events(proof / f"{role}.logs.json", bound, role)
        rows.extend(events)
        timeouts.update(reports if role == WORKER else set())
    case = bound["case"]
    terminal = row(proof / "deleted.json", bound)
    require(terminal.get("status") == "deleted" and not terminal.get("output_intents"), "Missing terminal cleanup")
    for prefix in ("documents", "quarantine", "uploads"):
        listing = read(proof / f"{prefix}.versions.json")
        require(listing.get("Prefix") == f"{prefix}/{bound['doc']}/" and not listing.get("IsTruncated")
                and not listing.get("NextToken") and not listing.get("Versions") and not listing.get("DeleteMarkers"),
                "Missing complete empty exact-prefix version inventory")
    if case == "lost-put":
        details = lost_put(bound, rows, row(proof / "before-delete.json", bound), terminal)
    else:
        mapping = read(proof / "worker-mapping.json")
        require(mapping["State"] == "Enabled" and mapping["FunctionArn"] == bound["functions"][WORKER]
                and mapping["EventSourceArn"] == bound["queue"]
                and mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"], "Unexpected Worker mapping")
        if case == "trace":
            dispatcher = read(proof / "dispatcher-mapping.json")
            require(dispatcher["State"] == "Enabled" and dispatcher["FunctionArn"] == bound["functions"][DISPATCH]
                    and dispatcher["EventSourceArn"] == bound["stream"], "Unexpected Dispatcher mapping")
        else:
            attrs = read(proof / "document-queue.json")["Attributes"]
            require(attrs["QueueArn"] == bound["queue"] and json.loads(attrs["RedrivePolicy"]) ==
                    {"deadLetterTargetArn": bound["dlq"], "maxReceiveCount": 3}, "Unexpected native redrive settings")
        result = row(proof / "result.json", bound)
        details = correlate(bound, rows, result) if case == "trace" else hard_timeout(
            bound, rows, timeouts, only(read(proof / "dlq.json")["Messages"], "Expected one native DLQ receipt"))
    return {"case": case, "evidence_validated": True, "cleanup_verified_from_receipts": True, **details}


def stage_fixture(proof, case, fixture_folder, template, receipt):
    raw = fixtures(fixture_folder)["policy-standard.pdf"]
    session = isolated_session("policyos-ss1", ROLE)
    outputs, physical, _ = deployed_target(session, receipt)
    proof.mkdir()
    run = uuid4().hex
    write_new(proof / "identity.json", {"run": run, "stack": receipt["stack_id"], "pool": outputs["UserPoolId"]})
    qa = Campaign(session, outputs, physical, proof / "evidence.jsonl", run)
    qa.log("start")
    try:
        owner = qa.user("a")
        upload, version = qa.stage_upload(owner, "policy-standard.pdf", raw, strict=True)
        stream = qa.ddb.describe_table(TableName=qa.table)["Table"]["LatestStreamArn"]
        write_new(proof / "binding.json", {
            "run": run, "case": case, "stack": receipt["stack_id"], "doc": upload["doc_id"], "version": version,
            "sha256": digest(raw), "stream": stream,
            "queue": queue_ref(physical, template, "PolicyAssistantDocumentQueue")[1],
            "dlq": queue_ref(physical, template, "PolicyAssistantDocumentDLQ")[1],
            "functions": {role: f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical[role]}" for role in TARGET},
        })
    except BaseException:
        qa.cleanup()
        raise
    return {"staged": True, "submitted": False, "case": case}


def fixture_action(proof, bound, pins, receipt, *, submit):
    session = isolated_session("policyos-ss1", ROLE)
    outputs, physical, _ = deployed_target(session, receipt)
    identity = read(proof / "identity.json")
    require(identity == {"run": bound["run"], "stack": receipt["stack_id"], "pool": outputs["UserPoolId"]},
            "Fixture identity mismatch")
    require(all(bound["functions"][role] == f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical[role]}"
                for role in TARGET), "Fixture target differs from live physical inventory")
    qa = Campaign(session, outputs, physical, proof / "evidence.jsonl", bound["run"])
    log = records(qa.journal)
    owner = only([r["subject"] for r in log if r["event"] == "user_owned"], "Synthetic owner receipt mismatch")
    uploads = [r for r in log if r["event"] == "upload_verified" and r["doc"] == bound["doc"]
               and r["version"] == bound["version"]]
    require(len(uploads) == 1, "Version binding does not match the authorized fixture receipt")
    name = qa.username("a")
    require(qa.identity(name) == owner and qa.row(bound["doc"]).get("owner_id") == owner, "Synthetic ownership mismatch")
    for role in CASES[bound["case"]]:
        config = client(session, "lambda").get_function_configuration(FunctionName=bound["functions"][role])
        want = read(proof / f"{role}.apply.json")
        vars_expected = {"SS1_QA_RUN": bound["run"], "SS1_QA_DOCUMENT": bound["doc"], "SS1_QA_ROLE": role,
                         "SS1_QA_MODE": bound["case"] if role == WORKER else "trace",
                         "SS1_QA_FUNCTION_ARN": bound["functions"][role]}
        pin = "parser_signup" if role == PARSER else "shared"
        require(config["Handler"] == "ss1_qa_probe.handler" and config["State"] == "Active"
                and config.get("LastUpdateStatus") == "Successful" and config["CodeSha256"] == b64(pins[pin]["sha256"])
                and config["Environment"] == want["Environment"]
                and [layer["Arn"] for layer in config.get("Layers", [])] == want["Layers"]
                and any(re.fullmatch(LAYER, layer["Arn"]) for layer in config.get("Layers", []))
                and all(config["Environment"]["Variables"].get(k) == v for k, v in vars_expected.items()),
                "Worker or trace adapter is not armed for the exact fixture")
    action = "advanced_submit" if submit else "advanced_delete"
    require(not any(r["event"] == action + "_intent" for r in log), "Existing fixture mutation intent; reconcile only")
    password = secrets.token_urlsafe(32) + "Aa1!"
    qa.cognito.admin_set_user_password(UserPoolId=qa.pool, Username=name, Password=password, Permanent=True)
    qa.authenticate(owner, name, password)
    doc = bound["doc"]
    qa.log(action + "_intent", doc=doc)
    if submit:
        code, data, _ = qa.call(owner, "/documents/submit", "POST", {
            "doc_id": doc, "s3_key": f"quarantine/{doc}/document",
            "expected_version_id": bound["version"], "expected_sha256": bound["sha256"],
        })
        require(code == 200 and data.get("doc_id") == doc and data.get("s3_version") == bound["version"],
                "Strict fixture submission not verified")
    else:
        if bound["case"] == "lost-put":
            raw = qa.ddb.get_item(TableName=qa.table, Key={"doc_id": {"S": doc}}, ConsistentRead=True)
            item = raw.get("Item", {})
            require(any(intent.get("M", {}).get("phase") == {"S": "armed"}
                        and intent.get("M", {}).get("seen") == {"BOOL": False}
                        for intent in item.get("output_intents", {}).get("M", {}).values()),
                    "No unresolved armed PUT to reconcile")
            write_new(proof / "before-delete.json", {"Item": item})
        code, _, _ = qa.call(owner, f"/documents/{doc}", "DELETE")
        require(code == 200, "Owner document deletion not accepted")
    qa.log(action + "_verified", doc=doc)
    return {"action": action, "accepted": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    pack_cmd = sub.add_parser("pack")
    pack_cmd.add_argument("output", type=Path)
    for action in ("plan", "prepare-restore", "verify", "stage-fixture", "submit-fixture", "delete-fixture"):
        command = sub.add_parser(action)
        command.add_argument("--proof", type=Path, required=True)
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--case", choices=CASES, required=True)
        if action == "plan":
            command.add_argument("--layer", required=True)
        if action.endswith("-fixture"):
            command.add_argument("--live", action="store_true", required=True)
        if action == "stage-fixture":
            command.add_argument("--fixtures", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "pack":
            result = pack(args.output)
        else:
            template, pins, receipt, _ = load_bundle(args.bundle)
            if args.action == "stage-fixture":
                result = stage_fixture(args.proof, args.case, args.fixtures, template, receipt)
            else:
                bound = binding(args.proof, template, receipt, args.case)
                if args.action == "plan":
                    result = plan(args.proof, bound, template, pins, args.layer)
                elif args.action == "prepare-restore":
                    result = restore_plan(args.proof, bound)
                elif args.action == "verify":
                    result = verify(args.proof, bound, template, pins)
                else:
                    result = fixture_action(args.proof, bound, pins, receipt, submit=args.action == "submit-fixture")
        print(json.dumps(result))
        return 0
    except (BotoCoreError, ClientError, RequestException, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        print("STOP", str(exc) if type(exc) is RuntimeError else type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
