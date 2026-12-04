"""Prepare a local version-pinned release plan or inspect an existing deployment."""
import argparse
import base64
from copy import deepcopy
import json
import time
from pathlib import Path

import boto3
import yaml
from botocore.config import Config

if __package__:
    from .package_release import FUNCTIONS, function_properties, sha256
else:
    from package_release import FUNCTIONS, function_properties, sha256

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".deployment"
REGION = "ap-southeast-1"


def clients():
    options = {"region_name": REGION, "config": Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2})}
    return {name: boto3.client(name, **options) for name in ("cloudformation", "s3", "sts", "dynamodb", "cloudfront")}


def artifact_reference(bucket, key, version):
    if (not isinstance(version, str) or not version or len(version) > 1024
            or version.casefold() in {"null", "none"}
            or any(not 33 <= ord(char) <= 126 for char in version)):
        raise ValueError("Missing or invalid S3 VersionId")
    if (not isinstance(bucket, str) or not bucket or not isinstance(key, str) or not key
            or any(char.isspace() or not char.isprintable() for char in bucket)
            or any(not char.isprintable() for char in key)):
        raise ValueError("Invalid S3 artifact location")
    return {"Bucket": bucket, "Key": key, "Version": version}


def pin_artifacts(template, references):
    pinned = deepcopy(template)
    functions = function_properties(pinned)
    if references.keys() != functions.keys():
        raise ValueError("Artifact references must cover exactly the six functions")
    for name, properties in functions.items():
        reference = references[name]
        properties["CodeUri"] = artifact_reference(reference["Bucket"], reference["Key"], reference["Version"])
    return pinned


def load_rollback(backup_dir, stack, previous_template=None):
    manifest = json.loads((backup_dir / "rollback-manifest.json").read_bytes())
    if manifest.get("stack") != stack or manifest.get("region") != REGION:
        raise ValueError("Rollback evidence does not match stack and region")
    rows = manifest.get("lambdas", [])
    if len(rows) != len(FUNCTIONS) or {row.get("fn") for row in rows} != FUNCTIONS.keys():
        raise ValueError("Rollback evidence must cover exactly the six functions")
    references = {}
    for row in rows:
        name = row["fn"]
        digest = base64.b64encode(sha256(backup_dir / f"{name}.zip").digest()).decode("ascii")
        if row.get("match") is not True or row.get("sha256_b64") != digest:
            raise ValueError(f"Rollback ZIP does not match recorded CodeSha256 for {name}")
        references[name] = {"CodeSha256": digest}
    previous = yaml.safe_load(previous_template.read_bytes())["Resources"] if previous_template else {}
    for row in rows:
        name = row["fn"]
        bucket, key, version = row.get("s3"), row.get("key"), row.get("version")
        if previous_template:
            resource = previous.get(name, {})
            code = resource.get("Properties", {}).get("Code", {})
            if (resource.get("Type") != "AWS::Lambda::Function" or code.get("S3ObjectVersion") != version
                    or bucket is not None and bucket != code.get("S3Bucket")
                    or key is not None and key != code.get("S3Key")):
                raise ValueError(f"Previous template does not match rollback evidence for {name}")
            bucket, key = code.get("S3Bucket"), code.get("S3Key")
        if not bucket or not key:
            raise ValueError(f"Rollback Bucket/Key missing for {name}")
        references[name].update(artifact_reference(bucket, key, version))
    return references


def prepare(args):
    """Create files only after validating the package, exact upload receipt and rollback."""
    package = json.loads(args.packaging_manifest.read_bytes())
    if package.get("archive") != "lambda.zip" or sha256(args.build_template).hexdigest() != package.get("build_template_sha256"):
        raise ValueError("Build template does not match the verified packaging manifest")
    digest = sha256(args.packaging_manifest.with_name("lambda.zip"))
    checksum = base64.b64encode(digest.digest()).decode("ascii")
    if package.get("sha256_hex") != digest.hexdigest() or package.get("sha256_b64") != checksum:
        raise ValueError("Deployment ZIP does not match the verified packaging manifest")
    receipt = json.loads(args.upload_receipt.read_bytes())
    reference = artifact_reference(receipt.get("Bucket"), receipt.get("Key"), receipt.get("VersionId"))
    if receipt.get("ChecksumSHA256") != checksum or receipt.get("region") != REGION:
        raise ValueError("Exact-version upload evidence does not match this release")
    rollback = load_rollback(args.rollback_backup, args.stack, args.rollback_template)
    template = yaml.safe_load(args.build_template.read_bytes())
    candidate = pin_artifacts(template, dict.fromkeys(FUNCTIONS, reference))

    args.output_dir.mkdir(exist_ok=False)
    (args.output_dir / "template.version-pinned.yaml").write_text(yaml.safe_dump(candidate, sort_keys=False), encoding="utf-8")
    plan = {"mode": "plan-only", "stack": args.stack, "region": REGION, "code_sha256": digest.hexdigest(),
            "parameter_policy": "Preserve reviewed deployed values; reconcile drift before a change set",
            "rollback_code_references": rollback,
            "rollback_scope": "Apply these references to the verified previous production template only."}
    if args.rollback_template:
        plan["rollback_template_sha256"] = sha256(args.rollback_template).hexdigest()
    (args.output_dir / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print("Local version-pinned template and rollback references written.")


def describe_change(cf, stack, name):
    result = cf.describe_change_set(StackName=stack, ChangeSetName=name)
    changes = result.get("Changes", [])
    while result.get("NextToken"):
        result = cf.describe_change_set(StackName=stack, ChangeSetName=name, NextToken=result["NextToken"])
        changes.extend(result.get("Changes", []))
    return result, changes


def check_changes(changes):
    protected = {"AWS::DynamoDB::Table", "AWS::S3::Bucket", "AWS::Cognito::UserPool", "AWS::Cognito::UserPoolClient", "AWS::SQS::Queue"}
    for item in changes:
        resource = item["ResourceChange"]
        if resource["ResourceType"] in protected and (resource["Action"] == "Remove" or resource.get("Replacement") not in (None, "False")):
            raise RuntimeError("Refusing data-resource removal/replacement: " + resource["LogicalResourceId"])


def inspect(client):
    state = json.loads((STATE / "release.json").read_text())
    result, changes = describe_change(client["cloudformation"], state["stack"], state["change_set_id"])
    print("Status:", result["Status"], result.get("StatusReason", ""))
    for item in changes:
        change = item["ResourceChange"]
        print(change["Action"], change["LogicalResourceId"], change["ResourceType"], "replacement=" + str(change.get("Replacement", "False")))
    check_changes(changes)
    print("Data-resource replacement guard: PASS")


def status(args, client):
    cf = client["cloudformation"]
    stack = cf.describe_stacks(StackName=args.stack)["Stacks"][0]
    print("Stack:", stack["StackStatus"])
    for event in cf.describe_stack_events(StackName=args.stack)["StackEvents"][:12]:
        print(event["LogicalResourceId"], event["ResourceStatus"], event.get("ResourceStatusReason", ""))


def publish(args, client):
    cf = client["cloudformation"]
    stack = cf.describe_stacks(StackName=args.stack)["Stacks"][0]
    if stack["StackStatus"] not in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
        raise RuntimeError("Stack update is not complete")
    outputs = {x["OutputKey"]: x["OutputValue"] for x in stack["Outputs"]}
    metadata = client["dynamodb"].describe_table(TableName=outputs["DocumentMetadataTableName"])["Table"]
    if {x["IndexName"] for x in metadata.get("GlobalSecondaryIndexes", []) if x["IndexStatus"] == "ACTIVE"} != {"OwnerCreatedAt", "StatusUpdatedAt"}:
        raise RuntimeError("Finish both index migrations before publishing")
    config = {"apiBase": outputs["PolicyAssistantApiUrl"].rstrip("/"), "region": REGION, "userPoolId": outputs["UserPoolId"], "clientId": outputs["UserPoolClientId"], "authDomain": outputs["CognitoDomainUrl"]}
    path = ROOT / "frontend/dist/config.json"
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    bucket = outputs["FrontendBucketName"]
    mime = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".json": "application/json", ".ttf": "font/ttf", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
    # Publish immutable assets first, then config, then HTML entry points.
    files = sorted((ROOT / "frontend/dist").rglob("*"), key=lambda p: (p.suffix == ".html", p.name == "index.html"))
    for file in files:
        if not file.is_file():
            continue
        key = file.relative_to(ROOT / "frontend/dist").as_posix()
        client["s3"].upload_file(str(file), bucket, key, ExtraArgs={"ContentType": mime.get(file.suffix, "application/octet-stream"), "CacheControl": "no-cache" if file.suffix in (".html", ".json", ".js", ".css") else "public,max-age=31536000,immutable", "ServerSideEncryption": "AES256"})
    invalidation = client["cloudfront"].create_invalidation(DistributionId=outputs["FrontendDistributionId"], InvalidationBatch={"Paths": {"Quantity": 1, "Items": ["/*"]}, "CallerReference": str(time.time_ns())})
    print("Published frontend:", outputs["FrontendUrl"])
    print("Invalidation:", invalidation["Invalidation"]["Id"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "inspect", "status", "publish"])
    parser.add_argument("--stack", default="policy-assistant")
    parser.add_argument("--plan-only", action="store_true", help="Prepare already runs locally only")
    for option in ("build-template", "packaging-manifest", "upload-receipt", "rollback-backup", "output-dir"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--rollback-template", type=Path, help="Archived native Lambda template matched to backup versions")
    args = parser.parse_args(argv)
    if args.action == "prepare":
        for option in ("build_template", "packaging_manifest", "upload_receipt", "rollback_backup", "output_dir"):
            if getattr(args, option) is None:
                parser.error("--" + option.replace("_", "-") + " is required for local preparation")
        try:
            prepare(args)
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
            # Do not echo paths, YAML document excerpts or receipt input on a CLI failure.
            if type(error) is ValueError and not isinstance(error, json.JSONDecodeError):
                parser.error(str(error))
            parser.error("Could not verify local packaging, upload or rollback evidence")
    elif args.plan_only:
        parser.error("--plan-only is available with prepare")
    elif args.action == "inspect":
        inspect(clients())
    elif args.action == "status":
        status(args, clients())
    else:
        publish(args, clients())


if __name__ == "__main__":
    main()
