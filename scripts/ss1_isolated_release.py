"""Resume the pinned SS1 deployment. This runner can only target the isolated account."""
import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

ACCOUNT = "308374654946"
REGION = "ap-southeast-1"
STACK = "policyos-ss1-acceptance"
ROLE = STACK + "-operator"
ARTIFACT_BUCKET = f"{STACK}-artifacts-{ACCOUNT}"
FRONT_BUCKET = f"{STACK}-frontend-{ACCOUNT}"
MODEL = "global.anthropic.claude-haiku-5-5"
CHANGE = "ss1-acceptance-create"
CHANGE_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:changeSet/{CHANGE}/121425b1-5340-416a-aec4-0d2b8894ef21"
TEMPLATE_HASH = "8983b3f82383ea2ad1933b0741c51a002ae66031f316a038608bdebe095c7d58"
CONFIG = Config(region_name=REGION, retries={"total_max_attempts": 1},
                connect_timeout=10, read_timeout=45, ignore_configured_endpoint_urls=True)
VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
RESOURCE_COUNTS = {"AWS::Lambda::Function": 6, "AWS::DynamoDB::Table": 7, "AWS::CloudWatch::Alarm": 9,
                   "AWS::SQS::Queue": 3, "AWS::Lambda::EventSourceMapping": 2}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def b64(sha):
    return base64.b64encode(bytes.fromhex(sha)).decode("ascii")


def write_new(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())


def client(session, service):
    return session.client(service, config=CONFIG)


def isolated_session(profile, role):
    session = boto3.Session(profile_name=profile, region_name=REGION)
    identity = client(session, "sts").get_caller_identity()
    require(identity["Account"] == ACCOUNT and
            identity["Arn"].startswith(f"arn:aws:sts::{ACCOUNT}:assumed-role/{role}/"),
            "Unexpected AWS caller account or role")
    return session


def pages(api, operation, key, **kwargs):
    if api.can_paginate(operation):
        batches = api.get_paginator(operation).paginate(**kwargs)
    else:
        batches = (getattr(api, operation)(**kwargs),)
    return [item for batch in batches for item in batch[key]]


def load_bundle(root):
    folder = root / "isolated-ss1"
    manifest = read(root / "release-manifest.json")
    admin = folder / ("admin-" + ACCOUNT)
    raw = (admin / "application.template.json").read_bytes()
    require(digest(raw) == TEMPLATE_HASH, "Frozen isolated template checksum mismatch")
    pins = read(folder / f"artifact-versions-{ACCOUNT}.json")
    pinned_template = json.loads(raw)
    routes = expected_routes(pinned_template)
    types = Counter(r["Type"] for r in pinned_template["Resources"].values())
    require(len(routes) == 56 and {key for key, security in routes.items() if not security} == {"GET /health"}
            and "POST /documents/submit" in routes and "POST /documents/submit-versioned" not in routes
            and all(types[name] == count for name, count in RESOURCE_COUNTS.items()),
            "Frozen template does not satisfy the final contract")
    receipt = read(folder / f"changeset-verified-{ACCOUNT}.json")
    require(receipt["change_set"] == CHANGE_ID and receipt["processed_template_matches"] is True
            and receipt["adds"] == 68 and receipt["routes"] == 56 and receipt["jwt"] == 55
            and receipt["stack_id"].startswith(f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{STACK}/"),
            "Frozen Change Set receipt mismatch")
    require(pins["template"]["sha256"] == TEMPLATE_HASH and pins["template"]["bytes"] == len(raw),
            "Frozen template pin mismatch")
    require(manifest["archives"]["lambda-final-shared.zip"]["sha256"] == pins["shared"]["sha256"]
            and digest((root / "lambda-final-shared.zip").read_bytes()) == pins["shared"]["sha256"],
            "Frozen shared Lambda ZIP mismatch")
    for logical, spec in pinned_template["Resources"].items():
        if spec["Type"] != "AWS::Lambda::Function":
            continue
        pin_name = "parser_signup" if logical in {"PdfParser", "SignupGuard"} else "shared"
        code = spec["Properties"]["Code"]
        require(code["S3Key"] == pins[pin_name]["key"] and code["S3ObjectVersion"] ==
                {"Ref": "ArtifactLegacyVersion" if pin_name == "parser_signup" else "ArtifactSharedVersion"},
                "Lambda pin mismatch in frozen template")
    expected_files = set(manifest["frontend"])
    frontend = root / "frontend"
    require(expected_files == {p.relative_to(frontend).as_posix() for p in frontend.rglob("*") if p.is_file()}
            and "config.json" not in expected_files and "index.html" in expected_files,
            "Frozen frontend inventory mismatch")
    for key, spec in manifest["frontend"].items():
        data = (frontend / key).read_bytes()
        require(len(data) == spec["bytes"] and digest(data) == spec["sha256"], f"Frontend checksum mismatch: {key}")
    return pinned_template, pins, receipt, manifest


def expected_routes(template):
    body = template["Resources"]["PolicyAssistantApi"]["Properties"]["Body"]
    return {f"{method.upper()} {path}": definition.get("security", body.get("security", []))
            for path, operations in body["paths"].items()
            for method, definition in operations.items() if method in VERBS}


def stack_state(cf, stack_id):
    stacks = cf.describe_stacks(StackName=stack_id)["Stacks"]
    require(len(stacks) == 1 and stacks[0]["StackId"] == stack_id and stacks[0]["StackName"] == STACK,
            "Unexpected stack identity")
    return stacks[0]


def deployed_target(session, receipt):
    cf = client(session, "cloudformation")
    stack_id = receipt["stack_id"]
    stack = stack_state(cf, stack_id)
    require(stack["StackStatus"] == "CREATE_COMPLETE", "Stack must be CREATE_COMPLETE")
    inventory = {r["LogicalResourceId"]: r for r in pages(cf, "list_stack_resources", "StackResourceSummaries",
                                                          StackName=stack_id)}
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack["Outputs"]}
    physical = {name: r["PhysicalResourceId"] for name, r in inventory.items()}
    api = physical["PolicyAssistantApi"]
    pool = physical["PolicyAssistantUserPool"]
    require(re.fullmatch(r"[a-z0-9]+", api) and re.fullmatch(rf"{REGION}_[A-Za-z0-9]+", pool)
            and outputs["PolicyAssistantApiUrl"].rstrip("/") == f"https://{api}.execute-api.{REGION}.amazonaws.com/Prod"
            and outputs["UserPoolId"] == pool and outputs["UserPoolClientId"] == physical["PolicyAssistantUserPoolClient"]
            and outputs["CognitoDomainUrl"] == f"https://{physical['CognitoDomain']}.auth.{REGION}.amazoncognito.com"
            and outputs["FrontendBucketName"] == physical["FrontendBucket"] == FRONT_BUCKET
            and outputs["FrontendDistributionId"] == physical["FrontendDistribution"]
            and outputs["BedrockModelId"] == MODEL,
            "Stack output disagrees with isolated physical inventory")
    distribution = client(session, "cloudfront").get_distribution(Id=physical["FrontendDistribution"])["Distribution"]
    require(distribution["ARN"] == f"arn:aws:cloudfront::{ACCOUNT}:distribution/{physical['FrontendDistribution']}"
            and distribution["DistributionConfig"]["Enabled"]
            and any(origin["DomainName"] == f"{FRONT_BUCKET}.s3.{REGION}.amazonaws.com"
                    for origin in distribution["DistributionConfig"]["Origins"]["Items"])
            and outputs["FrontendUrl"].rstrip("/") == "https://" + distribution["DomainName"],
            "CloudFront identity, origin or URL mismatch")
    return outputs, physical, inventory


def deploy(session, template, pins, receipt, state_dir):
    cf = client(session, "cloudformation")
    stack_id = receipt["stack_id"]
    stack = stack_state(cf, stack_id)
    if stack["StackStatus"] in {"CREATE_COMPLETE", "CREATE_IN_PROGRESS"}:
        return {"stack_status": stack["StackStatus"], "execution_resubmitted": False}
    require(stack["StackStatus"] == "REVIEW_IN_PROGRESS", "Unexpected CloudFormation status. Inspect events.")
    intent = state_dir / "execute-intent.json"
    require(not intent.exists(), "Execute intent already recorded. Reconcile CloudFormation without resubmitting.")
    result = cf.describe_change_set(ChangeSetName=CHANGE_ID, StackName=stack_id)
    require(result["ChangeSetId"] == CHANGE_ID and result["StackId"] == stack_id
            and result["Status"] == "CREATE_COMPLETE" and result["ExecutionStatus"] == "AVAILABLE",
            "Pinned Change Set is not executable")
    changes = list(result["Changes"])
    marker = result.get("NextToken")
    while marker:
        page = cf.describe_change_set(ChangeSetName=CHANGE_ID, StackName=stack_id, NextToken=marker)
        changes.extend(page["Changes"])
        marker = page.get("NextToken")
    require(len(changes) == 68 and len({c["ResourceChange"]["LogicalResourceId"] for c in changes}) == 68
            and all(c["ResourceChange"]["Action"] == "Add" for c in changes)
            and {c["ResourceChange"]["LogicalResourceId"] for c in changes} == set(template["Resources"]),
            "Unexpected Change Set scope")
    proposed = cf.get_template(ChangeSetName=CHANGE_ID, StackName=stack_id, TemplateStage="Processed")["TemplateBody"]
    require((json.loads(proposed) if isinstance(proposed, str) else proposed) == template,
            "Processed Change Set template differs from frozen template")
    parameters = {p["ParameterKey"]: p["ParameterValue"] for p in result["Parameters"]}
    require(parameters.get("ArtifactSharedVersion") == pins["shared"]["version"]
            and parameters.get("ArtifactLegacyVersion") == pins["parser_signup"]["version"]
            and parameters.get("BedrockModelId") == MODEL
            and parameters.get("EnableBedrockInference") == parameters.get("EnableTextractOcr") == "true"
            and parameters.get("EnableAnalysisClassification") == parameters.get("EnableConflictClassification") == "false"
            and float(parameters["MonthlyBudgetUSD"]) == float(template["Parameters"]["MonthlyBudgetUSD"]["Default"])
            and result.get("OnStackFailure", "ROLLBACK") == "ROLLBACK",
            "Unexpected isolated stack parameters")
    s3 = client(session, "s3")
    for pin in pins.values():
        head = s3.head_object(Bucket=ARTIFACT_BUCKET, Key=pin["key"], VersionId=pin["version"],
                              ExpectedBucketOwner=ACCOUNT, ChecksumMode="ENABLED")
        require(head.get("VersionId") == pin["version"] and head.get("ChecksumSHA256") == b64(pin["sha256"])
                and head["ContentLength"] == pin["bytes"], "Pinned object unavailable or checksum mismatch")
    # The restricted operator cannot check applied quotas or prove Bedrock availability.
    # This separate, same-account bootstrap session is used for these two service gates only.
    bootstrap = isolated_session("policyos-bootstrap", "OrganizationAccountAccessRole")
    capacity = client(bootstrap, "service-quotas").get_service_quota(
        ServiceCode="lambda", QuotaCode="L-B99A9384")["Quota"]["Value"]
    reserved = sum(spec["Properties"].get("ReservedConcurrentExecutions", 0)
                   for spec in template["Resources"].values() if spec["Type"] == "AWS::Lambda::Function")
    require(capacity >= reserved + 100, "Applied Lambda concurrency quota cannot fit the frozen reservations")
    available = client(bootstrap, "lambda").get_account_settings()["AccountLimit"]["UnreservedConcurrentExecutions"]
    require(available >= reserved + 100, "Unreserved Lambda capacity cannot fit the frozen reservations")
    probe = client(bootstrap, "bedrock-runtime").converse(
        modelId=MODEL, messages=[{"role": "user", "content": [{"text": "Reply with exactly SS1_OK"}]}],
        inferenceConfig={"maxTokens": 12, "temperature": 0})
    require("".join(part.get("text", "") for part in probe["output"]["message"]["content"]).strip() == "SS1_OK",
            "No successful Haiku 5.5 service-gate response")
    token = "policyos-ss1-" + TEMPLATE_HASH[:24]
    write_new(intent, {"stack": stack_id, "change_set": CHANGE_ID, "client_request_token": token,
                       "applied_lambda_quota": capacity, "model_response_verified": True})
    # This CREATE Change Set already has rollback behavior fixed at preparation.
    response = cf.execute_change_set(ChangeSetName=CHANGE_ID, StackName=stack_id, ClientRequestToken=token)
    write_new(state_dir / "execute-receipt.json", {"request_id": response["ResponseMetadata"]["RequestId"]})
    return {"submitted": True, "next": "status"}


def runtime_config(outputs):
    return {"apiBase": outputs["PolicyAssistantApiUrl"].rstrip("/"), "region": REGION,
            "userPoolId": outputs["UserPoolId"], "clientId": outputs["UserPoolClientId"],
            "authDomain": outputs["CognitoDomainUrl"]}


def publication_objects(root, manifest, outputs):
    frontend = root / "frontend"
    for key in sorted(manifest["frontend"].keys() - {"index.html"}):
        yield key, (frontend / key).read_bytes()
    yield "config.json", (json.dumps(runtime_config(outputs), sort_keys=True) + "\n").encode()
    yield "index.html", (frontend / "index.html").read_bytes()


def publish(s3, objects, state_dir):
    # Conditional writes to a new distribution. A matching HEAD reconciles past writes.
    # An unexpected existing object is never overwritten.
    for key, data in objects:
        args = {"Bucket": FRONT_BUCKET, "Key": key, "ExpectedBucketOwner": ACCOUNT}
        checksum = b64(digest(data))
        content_type = {".js": "application/javascript", ".webmanifest": "application/manifest+json",
                        ".ico": "image/x-icon", ".woff2": "font/woff2"}.get(Path(key).suffix,
                            mimetypes.guess_type(key)[0] or "application/octet-stream")
        cache = "public, max-age=31536000, immutable" if key.startswith("assets/") else "no-cache"
        try:
            observed = s3.head_object(**args, ChecksumMode="ENABLED")
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in {"404", "NotFound", "NoSuchKey"}:
                raise
            intent = state_dir / ("frontend-" + digest(key.encode()) + ".json")
            require(not intent.exists(), f"Prior frontend upload remains ambiguous: {key}")
            write_new(intent, {"bucket": FRONT_BUCKET, "key": key, "sha256": digest(data)})
            s3.put_object(**args, Body=data, IfNoneMatch="*", ChecksumSHA256=checksum, ChecksumAlgorithm="SHA256",
                          ContentType=content_type, CacheControl=cache)
            observed = s3.head_object(**args, ChecksumMode="ENABLED")
        require(observed.get("ChecksumSHA256") == checksum and observed["ContentLength"] == len(data)
                and observed["ContentType"] == content_type and observed["CacheControl"] == cache,
                f"Frontend object differs from frozen publication: {key}")


def verify_routes(gateway, template, outputs, physical, lambda_arn):
    api_id = physical["PolicyAssistantApi"]
    declared = expected_routes(template)
    items = pages(gateway, "get_routes", "Items", ApiId=api_id)
    require(len(items) == len(declared) == 56 and {r["RouteKey"] for r in items} == set(declared),
            "API route definitions differ from frozen template")
    auth = pages(gateway, "get_authorizers", "Items", ApiId=api_id)
    require(len(auth) == 1 and auth[0]["AuthorizerType"] == "JWT"
            and auth[0]["IdentitySource"] == ["$request.header.Authorization"]
            and auth[0]["JwtConfiguration"] == {"Audience": [outputs["UserPoolClientId"]],
                                                  "Issuer": f"https://cognito-idp.{REGION}.amazonaws.com/{outputs['UserPoolId']}"},
            "API authorizer does not bind the isolated Cognito pool and client")
    integrations = {i["IntegrationId"]: i for i in pages(gateway, "get_integrations", "Items", ApiId=api_id)}
    expected_uri = f"arn:aws:apigateway:{REGION}:lambda:path/2015-03-31/functions/{lambda_arn}/invocations"
    for route in items:
        key = route["RouteKey"]
        security = declared[key]
        jwt = key != "GET /health"
        require(bool(security) == jwt and route.get("AuthorizationType") == ("JWT" if jwt else "NONE")
                and route.get("AuthorizerId") == (auth[0]["AuthorizerId"] if jwt else None)
                and sorted(route.get("AuthorizationScopes", [])) ==
                sorted(security[0]["PolicyAssistantAuthorizer"] if jwt else []),
                f"Route authorization mismatch: {key}")
        target = route.get("Target", "").removeprefix("integrations/")
        integration = integrations.get(target, {})
        require(integration.get("IntegrationType") == "AWS_PROXY" and integration.get("IntegrationMethod") == "POST"
                and integration.get("PayloadFormatVersion") == "2.0"
                and integration.get("IntegrationUri") in {lambda_arn, expected_uri}, f"Route integration mismatch: {key}")


def verify_invoke_permission(functions, name, principal, source, *, source_account=False):
    policy = json.loads(functions.get_policy(FunctionName=name)["Policy"])
    statements = policy["Statement"]
    arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}"
    require(len(statements) == 1, f"Unexpected Lambda permission count: {name}")
    statement = statements[0]
    condition = {"ArnLike": {"AWS:SourceArn": source}}
    if source_account:
        condition["StringEquals"] = {"AWS:SourceAccount": ACCOUNT}
    require(statement["Effect"] == "Allow" and statement["Principal"] == {"Service": principal}
            and statement["Action"] == "lambda:InvokeFunction" and statement["Resource"] == arn
            and statement["Condition"] == condition, f"Unexpected Lambda invoke permission: {name}")


def verify(session, template, pins, receipt):
    outputs, physical, inventory = deployed_target(session, receipt)
    declared = {name: r["Type"] for name, r in template["Resources"].items()}
    require({name: r["ResourceType"] for name, r in inventory.items()} == declared, "Stack inventory mismatch")
    functions = client(session, "lambda")
    lambda_settings = {}
    for name, kind in declared.items():
        if kind == "AWS::Lambda::Function":
            actual = functions.get_function_configuration(FunctionName=physical[name])
            pin = pins["parser_signup" if name in {"PdfParser", "SignupGuard"} else "shared"]
            spec = template["Resources"][name]["Properties"]
            require(actual["CodeSha256"] == b64(pin["sha256"]) and actual["State"] == "Active"
                    and actual.get("LastUpdateStatus", "Successful") == "Successful"
                    and actual["FunctionArn"] == f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical[name]}"
                    and all(actual.get(key) == spec.get(key) for key in ("Timeout", "MemorySize", "Handler", "Runtime"))
                    and actual.get("Architectures", ["x86_64"]) == spec.get("Architectures", ["x86_64"])
                    and actual["Role"] == f"arn:aws:iam::{ACCOUNT}:role/{physical[name + 'Role']}",
                    f"Lambda identity, digest or status mismatch: {name}")
            lambda_settings[name] = actual["Environment"]["Variables"]
            for key, value in spec["Environment"]["Variables"].items():
                if isinstance(value, dict) and value.get("Ref") in physical:
                    require(lambda_settings[name][key] == physical[value["Ref"]], f"Incorrect {name} binding: {key}")
    for name in ("PolicyAssistantFunction", "PolicyAssistantWorker"):
        env = lambda_settings[name]
        require(env["BEDROCK_MODEL_ID"] == MODEL and env["BEDROCK_INFERENCE_ENABLED"] == "true"
                and env["TEXTRACT_OCR_ENABLED"] == "true", f"AI configuration mismatch: {name}")
    ddb = client(session, "dynamodb")
    for name, kind in declared.items():
        if kind == "AWS::DynamoDB::Table":
            table = ddb.describe_table(TableName=physical[name])["Table"]
            spec = template["Resources"][name]["Properties"]
            require(table["TableStatus"] == "ACTIVE"
                    and table["TableArn"] == f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{physical[name]}"
                    and table["KeySchema"] == spec["KeySchema"]
                    and {i["IndexName"] for i in table.get("GlobalSecondaryIndexes", [])} ==
                        {i["IndexName"] for i in spec.get("GlobalSecondaryIndexes", [])}
                    and table.get("StreamSpecification", {}) ==
                        ({"StreamEnabled": True, **spec["StreamSpecification"]} if "StreamSpecification" in spec else {}),
                    f"DynamoDB table configuration mismatch: {name}")
    rule_name = physical["DocumentRecoveryEveryFiveMinutes"]
    events = client(session, "events")
    rule = events.describe_rule(Name=rule_name)
    targets = pages(events, "list_targets_by_rule", "Targets", Rule=rule_name)
    require(rule["ScheduleExpression"] == "rate(1 minute)" and rule["State"] == "ENABLED"
            and len(targets) == 1 and targets[0]["Arn"] ==
            f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical['DocumentRecovery']}", "Recovery rule mismatch")
    api = physical["PolicyAssistantApi"]
    gateway = client(session, "apigatewayv2")
    verify_routes(gateway, template, outputs, physical, outputs["PolicyAssistantFunctionArn"])
    expected_cors = template["Resources"]["PolicyAssistantApi"]["Properties"]["Body"]["x-amazon-apigateway-cors"]
    actual_cors = gateway.get_api(ApiId=api)["CorsConfiguration"]
    require(set(actual_cors["AllowOrigins"]) == {origin if isinstance(origin, str) else outputs["FrontendUrl"].rstrip("/")
                                                 for origin in expected_cors["allowOrigins"]}
            and set(actual_cors["AllowMethods"]) == set(expected_cors["allowMethods"])
            and {h.lower() for h in actual_cors["AllowHeaders"]} == {h.lower() for h in expected_cors["allowHeaders"]}
            and actual_cors["MaxAge"] == expected_cors["maxAge"] and not actual_cors.get("ExposeHeaders")
            and actual_cors.get("AllowCredentials") in (None, False), "API CORS mismatch")
    stage = gateway.get_stage(ApiId=api, StageName="Prod")
    stage_spec = template["Resources"]["PolicyAssistantApiProdStage"]["Properties"]
    require(stage.get("AutoDeploy") is True and stage["AccessLogSettings"]["Format"] == stage_spec["AccessLogSettings"]["Format"]
            and all(stage["DefaultRouteSettings"][k] == v for k, v in stage_spec["DefaultRouteSettings"].items()),
            "API stage configuration mismatch")
    verify_invoke_permission(functions, physical["PolicyAssistantFunction"], "apigateway.amazonaws.com",
                             f"arn:aws:execute-api:{REGION}:{ACCOUNT}:{api}/Prod/*/*")
    verify_invoke_permission(functions, physical["SignupGuard"], "cognito-idp.amazonaws.com",
                             f"arn:aws:cognito-idp:{REGION}:{ACCOUNT}:userpool/{outputs['UserPoolId']}",
                             source_account=True)
    verify_invoke_permission(functions, physical["DocumentRecovery"], "events.amazonaws.com",
                             f"arn:aws:events:{REGION}:{ACCOUNT}:rule/{rule_name}")
    names = [physical[name] for name, kind in declared.items() if kind == "AWS::CloudWatch::Alarm"]
    alarms = pages(client(session, "cloudwatch"), "describe_alarms", "MetricAlarms", AlarmNames=names)
    require(len(names) == len(alarms) == 9 and {a["AlarmName"] for a in alarms} == set(names), "CloudWatch inventory mismatch")
    for alarm in alarms:
        name = next(name for name, kind in declared.items() if kind == "AWS::CloudWatch::Alarm"
                    and physical[name] == alarm["AlarmName"])
        spec = template["Resources"][name]["Properties"]
        dimensions = set()
        for dimension in spec["Dimensions"]:
            value = dimension["Value"]
            if isinstance(value, dict):
                if "Ref" in value:
                    value = physical[value["Ref"]]
                else:
                    resource, attr = value["Fn::GetAtt"]
                    require(attr == "QueueName", "Unexpected alarm dimension reference")
                    value = template["Resources"][resource]["Properties"]["QueueName"]
            dimensions.add((dimension["Name"], value))
        actual = {(d["Name"], d["Value"]) for d in alarm["Dimensions"]}
        require(dimensions == actual
                and set(alarm["AlarmActions"]) == {physical["AlertTopic"]} and alarm["ActionsEnabled"]
                and all(alarm[k] == spec[k] for k in ("Namespace", "MetricName", "Period", "EvaluationPeriods",
                                                       "Statistic", "ComparisonOperator", "Threshold", "TreatMissingData")),
                f"CloudWatch alarm configuration mismatch: {name}")
    return {"routes": 56, "jwt": 55, "public": "GET /health",
            "resources": len(inventory), "lambdas": 6, "tables": 7, "dlqs": 2, "alarms": 9,
            "recovery": "rate(1 minute)", "live_behavioral_acceptance": "not-run"}


def observe_recovery(session, physical):
    metrics = client(session, "cloudwatch")
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=2)
    series = []
    for space, dimension, name in (
        ("AWS/Events", "RuleName", physical["DocumentRecoveryEveryFiveMinutes"]),
        ("AWS/Lambda", "FunctionName", physical["DocumentRecovery"]),
    ):
        data = metrics.get_metric_statistics(Namespace=space, MetricName="Invocations",
                                             Dimensions=[{"Name": dimension, "Value": name}],
                                             Period=60, StartTime=end - timedelta(minutes=15), EndTime=end,
                                             Statistics=["Sum"])
        series.append({d["Timestamp"] for d in data["Datapoints"] if d["Sum"] >= 1})
    overlap = series[0] & series[1]
    pair = sorted(t for t in overlap if t + timedelta(minutes=1) in overlap)
    require(pair, "No two consecutive Recovery minute buckets with both rule and Lambda invocation metrics")
    return {"first_minute_utc": pair[-1].isoformat(),
            "second_minute_utc": (pair[-1] + timedelta(minutes=1)).isoformat(),
            "scope": "schedule metrics only; no job recovery behavior inferred"}


def inspect_controls(template, outputs, physical):
    """Read the controls beyond the bounded acceptance operator's IAM policy."""
    admin = isolated_session("policyos-bootstrap", "OrganizationAccountAccessRole")
    pool = client(admin, "cognito-idp").describe_user_pool(UserPoolId=outputs["UserPoolId"])["UserPool"]
    require(pool["DeletionProtection"] == "ACTIVE" and pool["LambdaConfig"]["PreSignUp"] ==
            f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical['SignupGuard']}", "Signup trigger mismatch")
    functions = client(admin, "lambda")
    ddb = client(admin, "dynamodb")
    stream = ddb.describe_table(TableName=physical["DocumentMetadata"])["Table"]["LatestStreamArn"]
    iam = client(admin, "iam")
    function_arns = {}
    for logical, resource in template["Resources"].items():
        if resource["Type"] != "AWS::Lambda::Function":
            continue
        role = iam.get_role(RoleName=physical[logical + "Role"])["Role"]
        boundary = role["PermissionsBoundary"]["PermissionsBoundaryArn"]
        require(boundary == f"arn:aws:iam::{ACCOUNT}:policy/{STACK}-runtime-boundary", "Runtime boundary mismatch")
        function_arns[logical] = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{physical[logical]}"
    sqs = client(admin, "sqs")
    queues = {}
    for logical in ("PolicyAssistantDocumentQueue", "PolicyAssistantDocumentDLQ", "DispatchDLQ"):
        spec = template["Resources"][logical]["Properties"]
        url = physical[logical]
        require(url == f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{spec['QueueName']}", "Queue identity mismatch")
        attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
        require(attrs["QueueArn"] == f"arn:aws:sqs:{REGION}:{ACCOUNT}:{spec['QueueName']}", "Queue ARN mismatch")
        queues[logical] = attrs
    main_queue = queues["PolicyAssistantDocumentQueue"]
    redrive = json.loads(main_queue["RedrivePolicy"])
    require(redrive == {"deadLetterTargetArn": queues["PolicyAssistantDocumentDLQ"]["QueueArn"], "maxReceiveCount": 3}
            and main_queue["VisibilityTimeout"] == "720"
            and all("RedrivePolicy" not in queues[name] for name in ("PolicyAssistantDocumentDLQ", "DispatchDLQ")),
            "SQS redrive policy mismatch")
    dispatcher = functions.get_event_source_mapping(UUID=physical["DocumentDispatcherMetadataChanges"])
    worker = functions.get_event_source_mapping(UUID=physical["PolicyAssistantWorkerDocumentQueueEvent"])
    require(dispatcher["EventSourceArn"] == stream and dispatcher["FunctionArn"] == function_arns["DocumentDispatcher"]
            and dispatcher["DestinationConfig"]["OnFailure"]["Destination"] == queues["DispatchDLQ"]["QueueArn"]
            and dispatcher["MaximumRetryAttempts"] == 10 and dispatcher["MaximumRecordAgeInSeconds"] == 86400
            and dispatcher["BisectBatchOnFunctionError"] and dispatcher["BatchSize"] == 20
            and worker["EventSourceArn"] == main_queue["QueueArn"] and worker["FunctionArn"] == function_arns["PolicyAssistantWorker"]
            and worker["BatchSize"] == 1 and worker["ScalingConfig"]["MaximumConcurrency"] == 2
            and all(m["State"] == "Enabled" and m["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
                    for m in (dispatcher, worker)), "Lambda event source mapping mismatch")
    sns = client(admin, "sns")
    subscriptions = pages(sns, "list_subscriptions_by_topic", "Subscriptions", TopicArn=physical["AlertTopic"])
    confirmed = sum(s["Protocol"] == "email" and s["SubscriptionArn"].startswith(physical["AlertTopic"] + ":")
                    for s in subscriptions)
    budget_client = admin.client("budgets", config=CONFIG.merge(Config(region_name="us-east-1")))
    budget = budget_client.describe_budget(AccountId=ACCOUNT, BudgetName=physical["MonthlyBudget"])["Budget"]
    expected_limit = float(template["Parameters"]["MonthlyBudgetUSD"]["Default"])
    require(budget["TimeUnit"] == "MONTHLY" and budget["BudgetType"] == "COST"
            and budget["BudgetLimit"]["Unit"] == "USD" and float(budget["BudgetLimit"]["Amount"]) == expected_limit,
            "Isolated monthly budget mismatch")
    notifications = pages(budget_client, "describe_notifications_for_budget", "Notifications",
                          AccountId=ACCOUNT, BudgetName=physical["MonthlyBudget"])
    require({(n["ComparisonOperator"], n["NotificationType"], n["ThresholdType"], n["Threshold"])
             for n in notifications} == {("GREATER_THAN", "ACTUAL", "PERCENTAGE", n) for n in (50, 80, 100)},
            "Isolated budget thresholds mismatch")
    return {"signup_trigger_configured": True, "runtime_role_boundaries": len(function_arns),
            "stream_and_queue_mappings": "verified", "dead_letter_destinations": 2, "budget_usd": expected_limit,
            "sns_confirmed_email": confirmed, "status_scope": "control-plane only"}


def verify_public(root, manifest, outputs):
    base = outputs["FrontendUrl"].rstrip("/")
    for key, raw in publication_objects(root, manifest, outputs):
        response = requests.get(base + "/" + key, timeout=(5, 20), allow_redirects=False)
        require(response.status_code == 200 and digest(response.content) == digest(raw),
                f"Public frontend bytes differ: {key}")
    response = requests.get(base + "/", timeout=(5, 20), allow_redirects=False)
    require(response.status_code == 200 and digest(response.content) == manifest["frontend"]["index.html"]["sha256"],
            "CloudFront default document differs")
    health = requests.get(outputs["PolicyAssistantApiUrl"].rstrip("/") + "/health",
                          timeout=(5, 20), allow_redirects=False)
    require(health.status_code == 200 and health.json() == {"status": "healthy"}, "Unhealthy isolated API")
    return {"public_https": "verified", "public_objects": len(manifest["frontend"]) + 1, "health": "healthy"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check-local", "status", "execute", "verify", "frontend",
                                           "verify-public", "observe-recovery", "inspect-controls"])
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--state-dir", type=Path, help="Private persistent state directory outside the Git worktree")
    args = parser.parse_args()
    try:
        template, pins, receipt, manifest = load_bundle(args.bundle)
        if args.action == "check-local":
            result = {"frozen_bundle_verified": True, "routes": len(expected_routes(template)), "aws": 0}
        else:
            session = isolated_session("policyos-ss1", ROLE)
            if args.action == "status":
                result = {"stack_status": stack_state(client(session, "cloudformation"), receipt["stack_id"])["StackStatus"]}
            elif args.action == "execute":
                require(args.state_dir and args.state_dir.is_dir(), "Supply an existing private --state-dir for durable execution intent")
                result = deploy(session, template, pins, receipt, args.state_dir)
            elif args.action == "verify":
                result = verify(session, template, pins, receipt)
            elif args.action == "observe-recovery":
                _, physical, _ = deployed_target(session, receipt)
                result = observe_recovery(session, physical)
            elif args.action == "verify-public":
                outputs, _, _ = deployed_target(session, receipt)
                result = verify_public(args.bundle, manifest, outputs)
            elif args.action == "inspect-controls":
                outputs, physical, _ = deployed_target(session, receipt)
                result = inspect_controls(template, outputs, physical)
            else:
                require(args.state_dir and args.state_dir.is_dir(), "Supply --state-dir for frontend publication intents")
                outputs, _, _ = deployed_target(session, receipt)
                publish(client(session, "s3"), publication_objects(args.bundle, manifest, outputs), args.state_dir)
                result = {"verified_frontend_objects": len(manifest["frontend"]) + 1,
                          "frontend": outputs["FrontendUrl"]}
        print(json.dumps(result))
        return 0
    except (BotoCoreError, ClientError, KeyError, OSError, RuntimeError, ValueError, requests.RequestException) as exc:
        detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        if isinstance(exc, ClientError):
            detail = exc.response["Error"]["Code"]
        print(f"STOP {detail}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
