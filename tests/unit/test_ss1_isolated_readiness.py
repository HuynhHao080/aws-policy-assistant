"""Offline regressions for the isolated deployment and acceptance entry points."""
import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from scripts import ss1_isolated_release as release
from scripts import ss1_isolated_acceptance as qa


@pytest.fixture(autouse=True)
def no_aws(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A real service boundary was used in an offline test")

    monkeypatch.setattr(release.boto3, "Session", forbidden)
    monkeypatch.setattr(release.requests.Session, "request", forbidden)


def test_wrong_aws_account_is_rejected_before_client_creation(monkeypatch):
    class Session:
        def client(self, service, *, config):
            assert service == "sts"
            assert config.retries["total_max_attempts"] == 1
            return SimpleNamespace(get_caller_identity=lambda: {"Account": "629380420098", "Arn": "ignored"})

    monkeypatch.setattr(release.boto3, "Session", lambda **kw: Session())
    with pytest.raises(RuntimeError, match="caller"):
        release.isolated_session("policyos-ss1", release.ROLE)


def test_pending_create_status_never_executes_again(tmp_path):
    api = SimpleNamespace(describe_stacks=lambda **kw: {"Stacks": [
        {"StackStatus": "CREATE_IN_PROGRESS", "StackName": release.STACK, "StackId": "isolated"}]})
    session = SimpleNamespace(client=lambda *args, **kwargs: api)
    assert release.deploy(session, {}, {}, {"stack_id": "isolated"}, tmp_path) == {
        "stack_status": "CREATE_IN_PROGRESS", "execution_resubmitted": False}


def test_prior_outcome_unknown_is_reconciled_without_retry(tmp_path):
    (tmp_path / "execute-intent.json").write_text("{}")
    api = SimpleNamespace(describe_stacks=lambda **kw: {"Stacks": [
        {"StackStatus": "REVIEW_IN_PROGRESS", "StackName": release.STACK, "StackId": "isolated"}]})
    session = SimpleNamespace(client=lambda *args, **kwargs: api)
    with pytest.raises(RuntimeError, match="without resubmitting"):
        release.deploy(session, {}, {}, {"stack_id": "isolated"}, tmp_path)


@pytest.mark.parametrize("applied_quota", [5, 113])
def test_execute_requires_both_service_gates_and_records_intent_before_write(tmp_path, monkeypatch, applied_quota):
    stack_id = "isolated"
    names = [f"Resource{n}" for n in range(68)]
    template = {"Resources": {name: {"Type": "AWS::Lambda::Function" if i == 0 else "other",
                                    "Properties": {"ReservedConcurrentExecutions": 13}}
                             for i, name in enumerate(names)}, "Parameters": {"MonthlyBudgetUSD": {"Default": 10}}}
    pins = {key: {"version": v, "sha256": "a" * 64, "bytes": 1, "key": key}
            for key, v in {"shared": "strict", "parser_signup": "legacy"}.items()}
    parameters = {"ArtifactSharedVersion": "strict", "ArtifactLegacyVersion": "legacy",
                  "BedrockModelId": release.MODEL, "EnableBedrockInference": "true", "EnableTextractOcr": "true",
                  "EnableAnalysisClassification": "false", "EnableConflictClassification": "false",
                  "MonthlyBudgetUSD": "10"}
    result = {"ChangeSetId": release.CHANGE_ID, "StackId": stack_id, "ExecutionStatus": "AVAILABLE",
              "Status": "CREATE_COMPLETE", "Parameters": [{"ParameterKey": k, "ParameterValue": v}
                                                         for k, v in parameters.items()],
              "Changes": [{"ResourceChange": {"Action": "Add", "LogicalResourceId": k}} for k in names]}
    submitted = []

    def execute(**kwargs):
        intent = json.loads((tmp_path / "execute-intent.json").read_text())
        assert intent["client_request_token"] == kwargs["ClientRequestToken"]
        submitted.append(kwargs["ChangeSetName"])
        return {"ResponseMetadata": {"RequestId": "synthetic"}}

    cf = SimpleNamespace(describe_stacks=lambda **kw: {"Stacks": [
        {"StackStatus": "REVIEW_IN_PROGRESS", "StackName": release.STACK, "StackId": stack_id}]},
        describe_change_set=lambda **kw: result, get_template=lambda **kw: {"TemplateBody": json.dumps(template)},
        execute_change_set=execute)
    s3 = SimpleNamespace(head_object=lambda **kw: {"VersionId": kw["VersionId"], "ContentLength": 1,
                                                 "ChecksumSHA256": release.b64("a" * 64)})
    quota = SimpleNamespace(get_service_quota=lambda **kw: {"Quota": {"Value": applied_quota}})
    gates = {"service-quotas": quota}
    if applied_quota >= 113:
        gates["lambda"] = SimpleNamespace(get_account_settings=lambda: {
            "AccountLimit": {"UnreservedConcurrentExecutions": 113}})
        gates["bedrock-runtime"] = SimpleNamespace(converse=lambda **kw: {
            "output": {"message": {"content": [{"text": "SS1_OK"}]}}})
    monkeypatch.setattr(release, "isolated_session", lambda *args: SimpleNamespace(client=lambda name, **kw: gates[name]))
    session = SimpleNamespace(client=lambda name, **kwargs: {"cloudformation": cf, "s3": s3}[name])
    if applied_quota < 113:
        with pytest.raises(RuntimeError, match="Applied Lambda concurrency"):
            release.deploy(session, template, pins, {"stack_id": stack_id}, tmp_path)
        assert list(tmp_path.iterdir()) == [] and submitted == []
    else:
        assert release.deploy(session, template, pins, {"stack_id": stack_id}, tmp_path)["submitted"]
        with pytest.raises(RuntimeError, match="without resubmitting"):
            release.deploy(session, template, pins, {"stack_id": stack_id}, tmp_path)
        assert submitted == [release.CHANGE_ID]


def test_frontend_resumes_matching_objects_and_conditionally_publishes_new_keys(tmp_path):
    objects = dict()
    puts = []

    def head(**args):
        assert args["ExpectedBucketOwner"] == release.ACCOUNT
        if args["Key"] not in objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return objects[args["Key"]]

    def put(**args):
        assert args["Bucket"] == release.FRONT_BUCKET
        assert args["IfNoneMatch"] == "*"
        puts.append(args["Key"])
        objects[args["Key"]] = {k: args[k] for k in ("ChecksumSHA256", "ContentType", "CacheControl")}
        objects[args["Key"]]["ContentLength"] = len(args["Body"])

    s3 = SimpleNamespace(head_object=head, put_object=put)
    items = [("assets/app.js", b"app"), ("config.json", b"config"), ("index.html", b"index")]
    release.publish(s3, items, tmp_path)
    release.publish(s3, items, tmp_path)
    with pytest.raises(RuntimeError, match="differs"):
        release.publish(s3, [("index.html", b"changed out of band")], tmp_path)
    del objects["index.html"]
    with pytest.raises(RuntimeError, match="remains ambiguous"):
        release.publish(s3, [("index.html", b"index")], tmp_path)
    assert puts == ["assets/app.js", "config.json", "index.html"]


def test_routes_check_rejects_any_additional_public_route():
    keys = ["/health"] + [f"/resource{i}" for i in range(55)]
    security = [{"PolicyAssistantAuthorizer": []}]
    template = {"Resources": {"PolicyAssistantApi": {"Properties": {"Body": {"paths": {
        key: {"get": {"security": security if index else []}} for index, key in enumerate(keys)}}}}}}
    records = [{"RouteKey": f"GET {key}", "AuthorizationType": "JWT", "AuthorizerId": "jwt",
                "Target": "integrations/int"} if index else
               {"RouteKey": f"GET {key}", "AuthorizationType": "NONE", "Target": "integrations/int"}
               for index, key in enumerate(keys)]
    outputs = {"UserPoolClientId": "client", "UserPoolId": "pool"}
    physical = {"PolicyAssistantApi": "api"}
    gateway = SimpleNamespace(can_paginate=lambda _: False, get_routes=lambda **kw: {"Items": records},
        get_authorizers=lambda **kw: {"Items": [
            {"AuthorizerId": "jwt", "AuthorizerType": "JWT", "IdentitySource": ["$request.header.Authorization"],
             "JwtConfiguration": {"Audience": ["client"],
                                  "Issuer": f"https://cognito-idp.{release.REGION}.amazonaws.com/pool"}}]},
        get_integrations=lambda **kw: {"Items": [
            {"IntegrationId": "int", "IntegrationType": "AWS_PROXY", "IntegrationMethod": "POST",
             "PayloadFormatVersion": "2.0", "IntegrationUri": "expected"}]})
    release.verify_routes(gateway, template, outputs, physical, "expected")
    records[-1]["AuthorizationType"] = "NONE"
    with pytest.raises(RuntimeError, match="authorization mismatch"):
        release.verify_routes(gateway, template, outputs, physical, "expected")


def test_signup_permission_requires_both_exact_pool_and_account():
    name = "isolated-signup"
    source = f"arn:aws:cognito-idp:{release.REGION}:{release.ACCOUNT}:userpool/synthetic"
    operator = "cognito-idp.amazonaws.com"
    rule = {"Effect": "Allow", "Principal": {"Service": operator}, "Action": "lambda:InvokeFunction",
            "Resource": f"arn:aws:lambda:{release.REGION}:{release.ACCOUNT}:function:{name}",
            "Condition": {"ArnLike": {"AWS:SourceArn": source},
                          "StringEquals": {"AWS:SourceAccount": release.ACCOUNT}}}
    functions = SimpleNamespace(get_policy=lambda **kw: {"Policy": json.dumps({"Statement": [rule]})})
    release.verify_invoke_permission(functions, name, operator, source, source_account=True)
    del rule["Condition"]["StringEquals"]
    with pytest.raises(RuntimeError, match="Unexpected Lambda invoke permission"):
        release.verify_invoke_permission(functions, name, operator, source, source_account=True)


@pytest.mark.parametrize("refusal", sorted(qa.REFUSALS))
def test_refusal_is_grounded_false_with_no_citations(refusal):
    answer = {"answer": refusal, "grounded": False, "citations": []}
    assert qa.answer_ok("E2", 200, answer, [])
    assert not qa.answer_ok("E2", 503, answer, [])
    assert not qa.answer_ok("E2", 200, {**answer, "grounded": 0}, [])
    assert not qa.answer_ok("E2", 200, {**answer, "citations": [{}]}, [])
    assert not qa.answer_ok("E2", 200, {**answer, "answer": "Fashion coverage is optional"}, [])


def test_x2_claims_must_follow_each_own_document_page_and_part():
    docs = [("a", 1), ("b", 1)]
    a = "Chính sách A: hoàn tiền 100% trong 14 ngày."
    b = "Chính sách B: hoàn tiền 50% trong 7 ngày."
    result = {"answer": a + "\n" + b, "grounded": True, "citations": [
        {"doc_id": "a", "page": 1, "source_id": "a", "excerpt": "Hoàn tiền 100% trong 14 ngày kể từ ngày mua."},
        {"doc_id": "b", "page": 1, "source_id": "b", "excerpt": "Hoàn tiền 50% trong 7 ngày kể từ ngày mua."}],
        "answer_parts": [{"status": "supported", "text": a, "source_ids": ["a"]},
                        {"status": "supported", "text": b, "source_ids": ["b"]}]}
    assert qa.answer_ok("X2", 200, result, docs)
    result["answer_parts"][0]["source_ids"] = ["b"]
    assert not qa.answer_ok("X2", 200, result, docs)


@pytest.mark.parametrize(("case", "page", "clause"), [
    ("O1", 2, "Maximum processing time is 5 business days."),
    ("O2", 1, "Exception: electronics are not covered."),
])
def test_ocr_requires_correct_citation_clause_and_page(case, page, clause):
    doc = "ocr"
    citation = {"doc_id": doc, "page": page, "excerpt": clause}
    result = {"answer": clause, "grounded": True, "citations": [citation]}
    assert qa.answer_ok(case, 200, result, [(doc, page)])
    citation["excerpt"] = "Electronics are covered in 5 days."
    assert not qa.answer_ok(case, 200, result, [(doc, page)])
    citation["excerpt"] = clause
    citation["page"] = 3 - page
    assert not qa.answer_ok(case, 200, result, [(doc, page)])


def test_presigned_url_requires_the_exact_isolated_bucket_and_version():
    host = f"bucket.s3.{release.REGION}.amazonaws.com"
    qa.same_s3_url(f"https://{host}/", "bucket", upload=True)
    qa.same_s3_url(f"https://{host}/k?versionId=x%2B%2Fy%3D", "bucket", upload=False, key="k", version="x+/y=")
    with pytest.raises(RuntimeError, match="Unexpected S3"):
        qa.same_s3_url(f"https://{host}/k?versionId=other", "bucket", upload=False, key="k", version="x")
    with pytest.raises(RuntimeError, match="Unexpected S3"):
        qa.same_s3_url(f"https://other.s3.{release.REGION}.amazonaws.com/", "bucket", upload=True)


def test_failed_answer_retains_bounded_synthetic_evidence_before_return(tmp_path):
    campaign = object.__new__(qa.Campaign)
    campaign.journal = tmp_path / "evidence.jsonl"
    answer = "Unsupported policy text https://example.com/sensitive"
    campaign.call = lambda *_: (200, {"answer": answer, "citations": [], "grounded": True}, {"x-amzn-requestid": "r"})
    assert not campaign.ask("E2", "owner", "q", [("a", 1)])
    intent, record = [json.loads(row) for row in campaign.journal.read_text(encoding="utf-8").splitlines()]
    assert intent["event"] == "ask_intent"
    assert record["answer"] == "Unsupported policy text [redacted]"
    assert record["passed"] is False


def test_cleanup_verifies_terminal_cognito_ddb_and_s3(tmp_path):
    campaign = object.__new__(qa.Campaign)
    campaign.run_id = "synthetic"
    campaign.journal = tmp_path / "evidence.jsonl"
    campaign.bucket = "synthetic"
    doc = "doc-" + "0" * 32
    campaign.log("user_intent", label="a")
    campaign.log("user_owned", label="a", subject="owner")
    campaign.log("document_session", subject="owner", doc=doc)
    campaign.identity = lambda _: None
    campaign.row = lambda ident: {"record_type": "account_deletion", "status": "deleted", "owner_id": "owner"} \
        if ident.startswith("account-") else {"status": "deleted"}
    campaign.s3 = SimpleNamespace(get_paginator=lambda _: SimpleNamespace(paginate=lambda **args: [{}]))
    campaign.cleanup()
    assert "cleanup_complete" in campaign.journal.read_text()
    campaign.s3.get_paginator = lambda _: SimpleNamespace(paginate=lambda **args: [{"DeleteMarkers": [{"Key": "k"}]}])
    with pytest.raises(RuntimeError, match="S3 data remains"):
        campaign.cleanup()

def test_isolated_campaign_reuses_real_api_contract_and_cleans_up(tmp_path, monkeypatch):
    import io

    owner, second = ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002")
    pool, app = "pool", "app"
    bucket = f"{release.STACK}-documents-{release.ACCOUNT}"
    s3host = f"{bucket}.s3.{release.REGION}.amazonaws.com"
    docs, identities, jobs = {}, {}, {}
    sent = []
    case = 0

    class MissingUser(Exception):
        pass

    class Cognito:
        exceptions = SimpleNamespace(UserNotFoundException=MissingUser)

        def admin_get_user(self, *, Username, **kwargs):
            if Username not in identities:
                raise MissingUser()
            return {"UserAttributes": [{"Name": k, "Value": v} for k, v in
                                       {"sub": identities[Username], "email": Username, "email_verified": "true"}.items()]}

        def admin_create_user(self, *, Username, **kwargs):
            assert kwargs["UserPoolId"] == pool and kwargs["MessageAction"] == "SUPPRESS"
            identities[Username] = owner if not identities else second

        def admin_set_user_password(self, **kwargs):
            assert kwargs["UserPoolId"] == pool

        def initiate_auth(self, *, AuthParameters, **kwargs):
            return {"AuthenticationResult": {"IdToken": identities[AuthParameters["USERNAME"]]}}

    def item(TableName, Key, **kwargs):
        assert TableName == f"{release.STACK}-DocumentMetadata" and kwargs["ConsistentRead"]
        identifier = Key["doc_id"]["S"]
        return {"Item": {k: {"S": v} for k, v in {**docs, **jobs}.get(identifier, {}).items() if isinstance(v, str)}}

    def s3_get(**kwargs):
        assert kwargs["Bucket"] == bucket and kwargs["ExpectedBucketOwner"] == release.ACCOUNT
        raw = next(doc["raw"] for doc in docs.values() if doc.get("source_key") == kwargs["Key"])
        return {"Body": io.BytesIO(raw), "ContentLength": len(raw), "VersionId": kwargs["VersionId"]}

    s3 = SimpleNamespace(get_object=s3_get, list_object_versions=lambda **kw: {},
                          get_paginator=lambda _: SimpleNamespace(paginate=lambda **kw: [{}]))
    textract = SimpleNamespace(get_document_text_detection=lambda **kw: {"JobStatus": "SUCCEEDED",
        "DocumentMetadata": {"Pages": 2}, "ResponseMetadata": {"RequestId": "ocr-request"}})
    clients = {"s3": s3, "cognito-idp": Cognito(), "dynamodb": SimpleNamespace(get_item=item), "textract": textract}
    session = SimpleNamespace(client=lambda name, **kw: clients[name])
    outputs = {"PolicyAssistantApiUrl": "https://example.execute-api/Prod/",
               "FrontendUrl": "https://example.cloudfront.net/"}
    physical = {"PolicyAssistantDocumentsBucket": bucket, "DocumentMetadata": f"{release.STACK}-DocumentMetadata",
                "PolicyAssistantUserPool": pool, "PolicyAssistantUserPoolClient": app}

    def reply(code, body=None, **headers):
        return SimpleNamespace(status_code=code, json=lambda: body or {},
                               headers={"access-control-allow-origin": "https://example.cloudfront.net", **headers})

    def request(_, verb, url, *, json, headers, **kwargs):
        nonlocal case
        assert not kwargs["allow_redirects"]
        url = url.removeprefix(outputs["PolicyAssistantApiUrl"].rstrip("/"))
        who = headers.get("Authorization", "").removeprefix("Bearer ")
        if url == "/health":
            return reply(200, {"status": "healthy"})
        if not who:
            return reply(401)
        if url == "/me":
            return reply(200, {"user_id": who, "email": next(k for k, v in identities.items() if v == who)})
        if url == "/documents/upload-session":
            doc = f"doc-{len(docs):032x}"
            key = f"quarantine/{doc}/document"
            docs[doc] = {"filename": json["filename"], "strict": json["require_version"], "owner_id": who}
            return reply(200, {"doc_id": doc, "upload_url": f"https://{s3host}/",
                               "s3_key": key, "upload_method": "POST", "upload_fields": {"key": key},
                               "require_version": docs[doc]["strict"]})
        if url == "/documents/submit":
            doc = json["doc_id"]
            row = docs[doc]
            if row["strict"] and (json.get("expected_version_id") != "pinned"
                                  or json.get("expected_sha256") != release.digest(row["raw"])):
                return reply(409)
            row.update(s3_version="pinned", content_sha256=release.digest(row["raw"]), source_version="source-version",
                       extraction_version="extract-version", source_key=f"documents/{doc}/" + "1" * 32 + "/source.pdf",
                       textract_job_id="ocr-job")
            return reply(200, {"doc_id": doc, "s3_version": "pinned"})
        if url == "/ask":
            assert json["source_scope"] == "documents"
            if who != owner:
                return reply(404)
            ids = json["document_ids"]
            labels = ["F1", "C1", "E1", "E2", "X2", "O1", "O2"]
            label = labels[case]
            case += 1
            if label in {"E1", "E2"}:
                return reply(200, {"answer": sorted(qa.REFUSALS)[0], "grounded": False, "citations": []})
            values = {"F1": ("30 ngày", 1), "C1": ("7 ngày làm việc", 2),
                      "O1": ("5 business days", 2), "O2": ("electronics are not covered", 1)}
            paired = [("Chính sách A: 100% trong 14 ngày", 1), ("Chính sách B: 50% trong 7 ngày", 1)] \
                if label == "X2" else [values[label]]
            citations = [{"doc_id": doc, "page": page, "excerpt": (
                "Maximum processing time is 5 business days." if label == "O1" else clause), "source_id": doc,
                          "document_source_version": docs[doc]["source_version"],
                          "document_extraction_version": docs[doc]["extraction_version"],
                          "source_checksum": docs[doc]["content_sha256"], "checksum_scope": "pdf"}
                         for doc, (clause, page) in zip(ids, paired)]
            return reply(200, {"answer": "\n".join(text for text, _ in paired), "grounded": True, "citations": citations,
                               "answer_parts": [{"text": text, "status": "supported", "source_ids": [doc]}
                                                for doc, (text, _) in zip(ids, paired)]})
        if url == "/conversations":
            return reply(200, {"conversations": [{"conversation_id": "synthetic"}] if who == owner else []})
        if url == "/account/delete":
            jobs[f"account-{who}"] = {"status": "deleted", "record_type": "account_deletion", "owner_id": who}
            for document in docs.values():
                if document["owner_id"] == who:
                    document["status"] = "deleted"
            del identities[next(k for k, v in identities.items() if v == who)]
            return reply(200, {"status": "deleting"})
        _, _, doc, *action = url.split("/")
        if docs[doc]["owner_id"] != who:
            return reply(404)
        if action == ["status"]:
            return reply(200, {"status": "processed", "page_count": qa.FIXTURES[docs[doc]["filename"]][1]})
        if action == ["download"]:
            return reply(200, {"download_url": f"https://{s3host}/{docs[doc]['source_key']}?versionId=source-version"})
        if action and action[0].startswith("text?page="):
            p = int(action[0][-1])
            return reply(200, {"page": p, "page_count": 2, "chunks": [
                ["Exception: electronics are not covered.", "Maximum processing time is 5 business days."][p - 1]]})
        assert not action and verb == "DELETE"
        return reply(200)

    def post(_, url, data, files, **kw):
        assert url == f"https://{s3host}/"
        doc = data["key"].split("/")[1]
        assert doc not in sent
        sent.append(doc)
        docs[doc]["raw"] = files["file"][1]
        return reply(204, **{"x-amz-version-id": "pinned"})

    monkeypatch.setattr(qa.requests.Session, "request", request)
    monkeypatch.setattr(qa.requests.Session, "post", post)
    log = tmp_path / "evidence.jsonl"
    campaign = qa.Campaign(session, outputs, physical, log, "1" * 32)
    campaign.run({name: b"%PDF-1.7 synthetic" for name in qa.FIXTURES})
    campaign.cleanup()
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert case == 7 and len(sent) == 4 and not identities
    assert len([entry for entry in entries if entry["event"] == "answer" and entry["passed"]]) == 7
    assert len([entry for entry in entries if entry["event"] == "document_cleanup_verified"]) == 4
    assert entries[-1]["event"] == "cleanup_complete"
