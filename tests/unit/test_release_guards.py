import base64
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from scripts import deploy_release as release


def test_account_deletion_can_persist_blocking_marker_with_api_role():
    class TemplateLoader(yaml.SafeLoader):
        pass
    TemplateLoader.add_multi_constructor("!", lambda loader, tag, node: loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else loader.construct_sequence(node))
    template = yaml.load((Path(__file__).resolve().parents[2] / "template.yaml").read_text(), Loader=TemplateLoader)
    statements = [statement for policy in template["Resources"]["PolicyAssistantFunction"]["Properties"]["Policies"] if isinstance(policy, dict) for statement in policy.get("Statement", [])]
    assert any(statement.get("Effect") == "Allow" and statement.get("Resource") == "UsageTable.Arn" and "dynamodb:PutItem" in statement.get("Action", []) for statement in statements)

@pytest.mark.parametrize("resource_type", ["AWS::S3::Bucket", "AWS::DynamoDB::Table", "AWS::Cognito::UserPool", "AWS::Cognito::UserPoolClient", "AWS::SQS::Queue"])
@pytest.mark.parametrize("action,replacement", [("Remove", "False"), ("Modify", "True"), ("Modify", "Conditional")])
def test_data_resources_and_auth_clients_cannot_be_replaced_or_removed(resource_type, action, replacement):
    with pytest.raises(RuntimeError, match="Refusing"):
        release.check_changes([{"ResourceChange": {"ResourceType": resource_type, "LogicalResourceId": "Protected", "Action": action, "Replacement": replacement}}])


def test_non_replacing_updates_and_monitoring_replacements_are_allowed():
    release.check_changes([{"ResourceChange": {"ResourceType": "AWS::DynamoDB::Table", "LogicalResourceId": "Metadata", "Action": "Modify", "Replacement": "False"}}, {"ResourceChange": {"ResourceType": "AWS::CloudWatch::Alarm", "LogicalResourceId": "Alarm", "Action": "Modify", "Replacement": "True"}}])


@pytest.fixture
def local_release(tmp_path, monkeypatch):
    def forbid_aws():
        pytest.fail("Local preparation must never initialize AWS clients")

    monkeypatch.setattr(release, "clients", forbid_aws)
    template = {
        "Globals": {"Function": {"Runtime": "python3.12", "Architectures": ["x86_64"]}},
        "Resources": {name: {"Type": "AWS::Serverless::Function", "Properties": {
            "Handler": handler, "CodeUri": name, "Timeout": 120,
        }} for name, handler in release.FUNCTIONS.items()},
    }
    template["Resources"]["Queue"] = {"Type": "AWS::SQS::Queue"}
    built = tmp_path / "built.yaml"
    built.write_text(yaml.safe_dump(template), encoding="utf-8")
    archive = tmp_path / "lambda.zip"
    archive.write_bytes(b"candidate package")
    checksum = base64.b64encode(hashlib.sha256(archive.read_bytes()).digest()).decode("ascii")
    package = tmp_path / "packaging-manifest.json"
    package.write_text(json.dumps({
        "archive": "lambda.zip", "sha256_hex": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "sha256_b64": checksum, "build_template_sha256": hashlib.sha256(built.read_bytes()).hexdigest(),
    }), encoding="utf-8")
    receipt = tmp_path / "receipt.json"
    metadata = {"Bucket": "fixture-bucket", "Key": "release/current.zip", "VersionId": "v2+prefix/=",
                "ChecksumSHA256": checksum, "region": "ap-southeast-1"}
    receipt.write_text(json.dumps(metadata), encoding="utf-8")
    backup = tmp_path / "backup"
    backup.mkdir()
    rows = []
    for index, name in enumerate(release.FUNCTIONS):
        payload = f"old package {index}".encode()
        (backup / f"{name}.zip").write_bytes(payload)
        rows.append({"fn": name, "s3": "rollback-bucket", "key": f"old/{name}.zip",
                     "version": f"old-{index}", "match": True,
                     "sha256_b64": base64.b64encode(hashlib.sha256(payload).digest()).decode("ascii")})
    (backup / "rollback-manifest.json").write_text(json.dumps({
        "stack": "policy-assistant", "region": "ap-southeast-1", "lambdas": rows,
    }), encoding="utf-8")
    output = tmp_path / "plan"
    argv = ["prepare", "--build-template", str(built), "--packaging-manifest", str(package),
            "--upload-receipt", str(receipt), "--rollback-backup", str(backup), "--output-dir", str(output)]
    return argv, template, built, metadata, receipt, backup, rows, output


@pytest.mark.parametrize("flag", [[], ["--plan-only"]])
def test_prepare_is_local_and_pins_all_six_functions_and_verified_rollback(local_release, flag):
    argv, template, _, metadata, _, backup, rows, output = local_release
    before = {path.name: path.read_bytes() for path in backup.iterdir()}
    release.main(argv + flag)
    actual = yaml.safe_load((output / "template.version-pinned.yaml").read_bytes())
    reference = {"Bucket": metadata["Bucket"], "Key": metadata["Key"], "Version": metadata["VersionId"]}
    for name in release.FUNCTIONS:
        template["Resources"][name]["Properties"]["CodeUri"] = reference
    assert actual == template
    plan = json.loads((output / "plan.json").read_bytes())
    assert plan["mode"] == "plan-only"
    assert plan["rollback_code_references"] == {
        row["fn"]: {"Bucket": row["s3"], "Key": row["key"], "Version": row["version"],
                    "CodeSha256": row["sha256_b64"]} for row in rows
    }
    assert {path.name: path.read_bytes() for path in backup.iterdir()} == before


@pytest.mark.parametrize("version", [None, "", "null", " has-space", "v\n2", 12, "x" * 1025])
def test_missing_or_invalid_upload_version_blocks_plan_creation(local_release, version, capsys):
    argv, _, _, metadata, receipt, _, _, output = local_release
    if version is None:
        del metadata["VersionId"]
    else:
        metadata["VersionId"] = version
    receipt.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        release.main(argv)
    assert "Missing or invalid S3 VersionId" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize("field", ["checksum", "template", "rollback-bytes", "rollback-version", "rollback-key"])
def test_unverified_forward_or_rollback_evidence_blocks_plan(local_release, field):
    argv, _, built, metadata, receipt, backup, rows, output = local_release
    if field == "checksum":
        metadata["ChecksumSHA256"] = "wrong"
        receipt.write_text(json.dumps(metadata), encoding="utf-8")
    elif field == "template":
        built.write_bytes(built.read_bytes() + b"\n# changed")
    elif field == "rollback-bytes":
        (backup / f"{rows[0]['fn']}.zip").write_bytes(b"changed")
    else:
        manifest = backup / "rollback-manifest.json"
        data = json.loads(manifest.read_bytes())
        data["lambdas"][0].pop("version" if field == "rollback-version" else "key")
        manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        release.main(argv)
    assert not output.exists()


def test_legacy_execution_is_not_available(local_release):
    with pytest.raises(SystemExit, match="2"):
        release.main(["execute"])


@pytest.mark.parametrize("mismatch", [None, "version", "bucket"])
def test_archived_native_template_can_fill_missing_rollback_locations_only_on_exact_match(local_release, mismatch):
    argv, _, _, _, _, backup, rows, output = local_release
    previous = backup.parent / "previous.json"
    native = {"Resources": {row["fn"]: {"Type": "AWS::Lambda::Function", "Properties": {"Code": {
        "S3Bucket": row["s3"], "S3Key": row["key"], "S3ObjectVersion": row["version"],
    }}} for row in rows}}
    target = rows[0]["fn"]
    if mismatch == "version":
        native["Resources"][target]["Properties"]["Code"]["S3ObjectVersion"] = "wrong"
    elif mismatch == "bucket":
        other = rows[1]["fn"]
        native["Resources"][other]["Properties"]["Code"]["S3Bucket"] = "wrong"
    manifest = backup / "rollback-manifest.json"
    evidence = json.loads(manifest.read_bytes())
    evidence["lambdas"][0].pop("s3")
    evidence["lambdas"][0].pop("key")
    manifest.write_text(json.dumps(evidence), encoding="utf-8")
    previous.write_text(json.dumps(native), encoding="utf-8")
    if mismatch:
        with pytest.raises(SystemExit, match="2"):
            release.main(argv + ["--rollback-template", str(previous)])
        assert not output.exists()
    else:
        release.main(argv + ["--rollback-template", str(previous)])
        plan = json.loads((output / "plan.json").read_bytes())
        assert plan["rollback_code_references"][target]["Bucket"] == rows[0]["s3"]
        assert plan["rollback_code_references"][target]["Key"] == rows[0]["key"]
        assert plan["rollback_template_sha256"] == hashlib.sha256(previous.read_bytes()).hexdigest()
    assert json.loads(manifest.read_bytes()) == evidence
