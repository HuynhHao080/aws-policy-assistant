"""Run synthetic SS1 API acceptance or resume app-managed cleanup in the isolated account."""
import argparse
import json
import os
import re
import secrets
import time
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import requests
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import BotoCoreError, ClientError
from pypdf import PdfReader

from policy_assistant.assistant import ocr_fact_parsers, ocr_facts

from .ss1_isolated_release import (
    ACCOUNT, REGION, ROLE, STACK, client, deployed_target, digest, isolated_session,
    load_bundle, read, require, write_new,
)

FIXTURES = {
    "policy-standard.pdf": ("8aea5fea3065c9a6bec1f5f4559e390ec72b91f201f25aeec2da4d86307ac0d7", 3),
    "policy-conflict-a.pdf": ("94fd23a72cd8bc6f08d73af0b8996c9f5f244ebf39afd14c6ced0365071a90a6", 1),
    "policy-conflict-b.pdf": ("8a3235868831d67c051bf60e5d0e4495f6b6d588c538ff1004059bc5a5c72eed", 1),
    "policy-scanned-en-final.pdf": ("996ea17821f5095bb1027a0c0e5a00639c518309df9ffae6e0a82bcc9bebe56d", 2),
}
REFUSALS = {
    "Tôi chưa tìm thấy thông tin phù hợp trong tài liệu của bạn hoặc chính sách chung. Hãy chọn tài liệu đã xử lý và hỏi cụ thể hơn.",
    "Tôi không có đủ bằng chứng trong tài liệu để trả lời câu hỏi này.",
}
DOC_ID = re.compile(r"doc-[a-f0-9]{32}")


def fixtures(folder):
    data = {}
    for name, (sha, count) in FIXTURES.items():
        path = folder / name
        raw = path.read_bytes()
        require(digest(raw) == sha, f"Fixture checksum mismatch: {name}")
        pdf = PdfReader(path)
        require(len(pdf.pages) == count and (name != "policy-scanned-en-final.pdf"
                or all(not p.extract_text().strip() for p in pdf.pages)), f"Unexpected PDF structure: {name}")
        data[name] = raw
    return data


def same_s3_url(url, bucket, *, upload, key=None, version=None):
    uri = urlsplit(url)
    endpoint = f"s3.{REGION}.amazonaws.com"
    require(uri.scheme == "https" and not uri.username and not uri.password and not uri.port
            and not uri.fragment, "Unsafe S3 URL")
    prefix = "" if uri.hostname in {f"{bucket}.{endpoint}", f"{bucket}.s3.amazonaws.com"} else "/" + bucket
    require((not prefix or uri.hostname in {endpoint, "s3.amazonaws.com"})
            and uri.path.rstrip("/") == (prefix if upload else prefix + "/" + key)
            and (not uri.query if upload else parse_qs(uri.query).get("versionId") == [version]),
            "Unexpected S3 origin, object or version")


def normalized(value):
    # Accent folding is for assertions only. Evidence preserves the synthetic Unicode.
    text = unicodedata.normalize("NFKD", value.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


FACTS = {
    "F1": r"\b30 (?:ngay|days)\b",
    "C1": r"\b7 (?:ngay lam viec|business days)\b",
}
OCR_CASES = {"O1": ("According to the scanned policy, what is the maximum processing time?", (5, "business")),
             "O2": ("Does the scanned policy cover electronics?", "excluded")}
CONFLICT = (
    r"\b(?:policy|chinh sach) a\b.{0,100}\b100\s*%.{0,65}\b14 (?:ngay|days)\b",
    r"\b(?:policy|chinh sach) b\b.{0,100}\b50\s*%.{0,65}\b7 (?:ngay|days)\b",
)
CONFLICT_CLAUSES = (r"\b100\s*%.{0,65}\b14 (?:ngay|days)\b",
                    r"\b50\s*%.{0,65}\b7 (?:ngay|days)\b")


def ocr_value(case, text, *, answer=False):
    question, expected = OCR_CASES[case]
    parse_page, parse_answer, _ = ocr_fact_parsers(question)
    if answer:
        return parse_answer(normalized(text).rstrip(".")) == expected
    return ocr_facts(text, parse_page, starts_sentence=True) == {expected}


def answer_ok(case, code, payload, bound_pages):
    citations = payload.get("citations")
    answer = payload.get("answer")
    if code != 200 or not isinstance(citations, list) or not isinstance(answer, str):
        return False
    if case in {"E1", "E2"}:
        return payload.get("grounded") is False and not citations and answer in REFUSALS
    if payload.get("grounded") is not True or not citations or any(
            not isinstance(c, dict) or not isinstance(c.get("doc_id"), str) or type(c.get("page")) is not int
            for c in citations):
        return False
    if len({(c.get("doc_id"), c.get("page")) for c in citations}) != len(bound_pages):
        return False
    if not all((c.get("doc_id"), c.get("page")) in bound_pages and isinstance(c.get("excerpt"), str)
               for c in citations):
        return False
    if case in OCR_CASES:
        return ocr_value(case, answer, answer=True) and all(ocr_value(case, c["excerpt"]) for c in citations)
    if case != "X2":
        pattern = FACTS[case]
        return bool(re.search(pattern, normalized(answer))
                    and all(re.search(pattern, normalized(c["excerpt"])) for c in citations))
    parts = payload.get("answer_parts")
    if not isinstance(parts, list) or len(parts) != 2 or any(not isinstance(p, dict) for p in parts):
        return False
    for expected, clause, target in zip(CONFLICT, CONFLICT_CLAUSES, bound_pages):
        sources = {c["source_id"] for c in citations
                   if (c["doc_id"], c["page"]) == target and isinstance(c.get("source_id"), str)
                   and re.search(clause, normalized(c["excerpt"]))}
        if not sources or not any(isinstance(p.get("text"), str) and p.get("status") == "supported"
                                  and isinstance(p.get("source_ids"), list) and p["source_ids"]
                                  and all(s in sources for s in p["source_ids"])
                                  and re.search(expected, normalized(p["text"])) for p in parts):
            return False
    return True


def safe_text(value, limit):
    if not isinstance(value, str):
        return None
    # Answers derive exclusively from fixed synthetic files. Redact credentials and
    # URLs in case a provider unexpectedly echoes a sensitive value.
    value = re.sub(r"(?i)https?://\S+|bearer\s+\S+|[\w-]{16,}\.[\w-]{16,}\.[\w-]{16,}|[A-Za-z0-9/_+=-]{32,}",
                   "[redacted]", value)
    return value[:limit]


def source_ref(value):
    return digest(value.encode()) if isinstance(value, str) and len(value) <= 200 else None


class Campaign:
    def __init__(self, session, outputs, physical, journal, run_id):
        self.cognito = client(session, "cognito-idp")
        self.s3 = client(session, "s3")
        self.ddb = client(session, "dynamodb")
        self.textract = client(session, "textract")
        self.base = outputs["PolicyAssistantApiUrl"].rstrip("/")
        self.origin = outputs["FrontendUrl"].rstrip("/")
        self.pool = physical["PolicyAssistantUserPool"]
        self.app_client = physical["PolicyAssistantUserPoolClient"]
        self.table = physical["DocumentMetadata"]
        self.bucket = physical["PolicyAssistantDocumentsBucket"]
        require(self.bucket == f"{STACK}-documents-{ACCOUNT}"
                and self.table == f"{STACK}-DocumentMetadata",
                "Unsafe isolated data resource names")
        self.journal, self.run_id = journal, run_id
        self.users = {}
        self.committed = {}
        self.http = requests.Session()

    def log(self, kind, **value):
        with self.journal.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": kind, "time": int(time.time()), **value}, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def call(self, subject, path, method="GET", data=None):
        headers = {"Origin": self.origin}
        if subject:
            headers["Authorization"] = "Bearer " + self.users[subject]
        # The path can contain opaque version IDs. Do not persist it or request data.
        response = self.http.request(method, self.base + path, json=data, headers=headers,
                                     timeout=(5, 40), allow_redirects=False)
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        return response.status_code, payload if isinstance(payload, dict) else {}, response.headers

    def identity(self, username):
        try:
            observed = self.cognito.admin_get_user(UserPoolId=self.pool, Username=username)
        except self.cognito.exceptions.UserNotFoundException:
            return None
        attrs = {attr["Name"]: attr["Value"] for attr in observed["UserAttributes"]}
        require(attrs.get("email") == username and attrs.get("email_verified") == "true"
                and re.fullmatch(r"[0-9a-f-]{36}", attrs.get("sub", "")),
                "Synthetic Cognito identity evidence does not match the run")
        return attrs["sub"]

    def authenticate(self, subject, username, password):
        auth = self.cognito.initiate_auth(ClientId=self.app_client, AuthFlow="USER_PASSWORD_AUTH",
                                         AuthParameters={"USERNAME": username, "PASSWORD": password})
        self.users[subject] = auth["AuthenticationResult"]["IdToken"]
        status, me, _ = self.call(subject, "/me")
        require(status == 200 and me.get("user_id") == subject and me.get("email") == username,
                "JWT subject does not match the synthetic Cognito identity")

    def user(self, label):
        subject, _, _ = self.new_user(label)
        return subject

    def username(self, label):
        return f"ss1-{self.run_id}-{label}@example.invalid"

    def new_user(self, label):
        username = self.username(label)
        password = secrets.token_urlsafe(32) + "Aa1!"
        require(self.identity(username) is None, "Synthetic identity already exists")
        self.log("user_intent", label=label)
        self.cognito.admin_create_user(UserPoolId=self.pool, Username=username, MessageAction="SUPPRESS",
                                       UserAttributes=[{"Name": "email", "Value": username},
                                                       {"Name": "email_verified", "Value": "true"}])
        subject = self.identity(username)
        require(subject, "Synthetic identity not visible")
        self.log("user_owned", label=label, subject=subject)
        self.cognito.admin_set_user_password(UserPoolId=self.pool, Username=username, Password=password, Permanent=True)
        self.authenticate(subject, username, password)
        return subject, username, password

    def row(self, doc_id):
        response = self.ddb.get_item(TableName=self.table, Key={"doc_id": {"S": doc_id}}, ConsistentRead=True,
                                     ProjectionExpression="#s, owner_id, record_type, s3_version, content_sha256, "
                                                          "textract_job_id, extraction_version, source_key, source_version",
                                     ExpressionAttributeNames={"#s": "status"})
        serializer = TypeDeserializer()
        return {k: serializer.deserialize(v) for k, v in response.get("Item", {}).items()}

    def stage_upload(self, subject, name, raw, *, strict):
        code, data, headers = self.call(subject, "/documents/upload-session", "POST",
                                        {"filename": name, "require_version": strict})
        require(code == 200 and isinstance(data, dict) and DOC_ID.fullmatch(data.get("doc_id", "")),
                "Upload session failed")
        doc = data["doc_id"]
        self.log("document_session", doc=doc, subject=subject, fixture=name, sha256=digest(raw), strict=strict)
        key = f"quarantine/{doc}/document"
        require(headers.get("access-control-allow-origin") == self.origin
                and data["s3_key"] == key and data["upload_fields"]["key"] == key
                and data["upload_method"] == "POST" and bool(data.get("require_version")) == strict,
                "Upload scope or mode mismatch")
        same_s3_url(data["upload_url"], self.bucket, upload=True)
        self.log("upload_intent", doc=doc)
        response = self.http.post(data["upload_url"], data=data["upload_fields"], files={"file": (name, raw, "application/pdf")},
                                  headers={"Origin": self.origin}, timeout=(5, 40), allow_redirects=False)
        version = response.headers.get("x-amz-version-id")
        require(response.status_code in {200, 201, 204} and response.headers.get("access-control-allow-origin") == self.origin
                and version not in {None, "", "null"}, "Missing successful S3 CORS/VersionId receipt")
        self.log("upload_verified", doc=doc, version=version, request_id=response.headers.get("x-amz-request-id"))
        submit = {"doc_id": doc, "s3_key": key}
        return submit, version

    def upload(self, subject, name, raw, *, strict):
        submit, version = self.stage_upload(subject, name, raw, strict=strict)
        doc = submit["doc_id"]
        if strict:
            code, _, _ = self.call(subject, "/documents/submit", "POST", submit)
            require(code == 409, "Strict session accepted missing fingerprint")
            code, _, _ = self.call(subject, "/documents/submit", "POST",
                                    {**submit, "expected_version_id": version, "expected_sha256": "0" * 64})
            require(code == 409, "Strict session accepted mismatched SHA-256")
            submit.update(expected_version_id=version, expected_sha256=digest(raw))
        self.log("submit_intent", doc=doc)
        code, result, headers = self.call(subject, "/documents/submit", "POST", submit)
        require(code == 200 and result.get("doc_id") == doc, "Submission failed")
        stored = self.row(doc)
        require(stored.get("owner_id") == subject and stored.get("s3_version") == version
                and stored.get("content_sha256") == digest(raw), "Durable version or hash mismatch")
        self.log("submit_verified", doc=doc, version=version, request_id=headers.get("x-amzn-requestid"))
        deadline = time.monotonic() + (540 if "scanned" in name else 210)
        statuses = []
        while time.monotonic() < deadline:
            code, status, _ = self.call(subject, f"/documents/{doc}/status")
            require(code == 200 and status.get("status") != "failed", "Document processing failed")
            current = status.get("status")
            if not statuses or statuses[-1] != current:
                statuses.append(current)
                self.log("document_status", doc=doc, status=current)
            if current == "processed":
                require(status.get("page_count") == FIXTURES[name][1], "Unexpected extracted page count")
                committed = self.row(doc)
                require(committed.get("s3_version") == version and committed.get("content_sha256") == digest(raw),
                        "Worker did not preserve submitted version and SHA-256")
                source_version = committed.get("source_version")
                source_key = committed.get("source_key", "")
                code, downloaded, _ = self.call(subject, f"/documents/{doc}/download")
                require(code == 200 and source_version and
                        re.fullmatch(rf"documents/{doc}/[a-f0-9]{{32}}/source\.pdf", source_key),
                        "Invalid committed download")
                same_s3_url(downloaded["download_url"], self.bucket, upload=False,
                            key=source_key, version=source_version)
                entry = self.s3.get_object(Bucket=self.bucket, Key=source_key, VersionId=source_version,
                                           ExpectedBucketOwner=ACCOUNT)
                try:
                    require(entry["VersionId"] == source_version and entry["ContentLength"] == len(raw)
                            and digest(entry["Body"].read(len(raw) + 1)) == digest(raw),
                            "Committed source bytes or version mismatch")
                finally:
                    entry["Body"].close()
                self.committed[doc] = committed
                if strict and name == "policy-conflict-a.pdf":
                    # Deliberate idempotency scenario after a verified first commit.
                    code, repeat, _ = self.call(subject, "/documents/submit", "POST", submit)
                    current = self.row(doc)
                    require(code == 200 and repeat.get("doc_id") == doc and repeat.get("s3_version") == version
                            and current.get("source_version") == source_version
                            and current.get("extraction_version") == committed.get("extraction_version"),
                            "Same strict receipt did not remain idempotent")
                    self.log("strict_idempotency_verified", doc=doc)
                return doc, committed
            time.sleep(8)
        raise RuntimeError("Document processing exceeded deadline")

    def ocr(self, owner, document, row):
        job = row.get("textract_job_id")
        require(isinstance(job, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job), "Missing Textract job identity")
        output = self.textract.get_document_text_detection(JobId=job)
        require(output["JobStatus"] == "SUCCEEDED" and output["DocumentMetadata"]["Pages"] == 2,
                "Textract did not complete both English pages")
        self.log("textract_verified", doc=document, job=job, pages=2,
                 request_id=output["ResponseMetadata"]["RequestId"])
        for index, fact in enumerate(("O2", "O1"), start=1):
            code, view, _ = self.call(owner, f"/documents/{document}/text?page={index}")
            text = "\n".join(view.get("chunks", []))
            self.log("ocr_page", doc=document, page=index, text=safe_text(text, 500))
            require(code == 200 and view.get("page") == index and view.get("page_count") == 2
                    and ocr_value(fact, text), f"English OCR page {index} mismatch")

    def ask(self, case, owner, question, variants):
        self.log("ask_intent", case=case)
        code, body, headers = self.call(owner, "/ask", "POST",
                                       {"question": question, "source_scope": "documents",
                                        "document_ids": list(dict.fromkeys(d for d, _ in variants))})
        body = body if isinstance(body, dict) else {}
        verdict = answer_ok(case, code, body, variants)
        failed = None if verdict else "answer-citation-contract"
        citations = body.get("citations")
        parts = body.get("answer_parts")
        if verdict and citations:
            verdict = all(c.get("document_source_version") == self.committed[c["doc_id"]]["source_version"]
                          and c.get("document_extraction_version") == self.committed[c["doc_id"]]["extraction_version"]
                          and c.get("source_checksum") == self.committed[c["doc_id"]]["content_sha256"]
                          and c.get("checksum_scope") == "pdf" for c in citations)
            if not verdict:
                failed = "citation-version-or-hash"
        self.log("answer", case=case, status=code, request_id=headers.get("x-amzn-requestid"),
                 grounded=body.get("grounded") if type(body.get("grounded")) is bool else None,
                 passed=verdict, failed=failed, answer=safe_text(body.get("answer"), 1500),
                 citations=[{"doc_id": c["doc_id"] if isinstance(c.get("doc_id"), str) and
                             DOC_ID.fullmatch(c["doc_id"]) else None,
                             "page": c["page"] if type(c.get("page")) is int else None,
                             "source_ref": source_ref(c.get("source_id")),
                             "excerpt": safe_text(c.get("excerpt"), 260)}
                            for c in citations[:8] if isinstance(c, dict)] if isinstance(citations, list) else [],
                 parts=[{"text": safe_text(part.get("text"), 340),
                         "source_refs": [source_ref(source) for source in part["source_ids"][:8]]
                         if isinstance(part.get("source_ids"), list) else []}
                        for part in parts[:4] if isinstance(part, dict)]
                       if isinstance(parts, list) else [])
        return verdict

    def run(self, raw):
        health_code, health, _ = self.call(None, "/health")
        require(health_code == 200 and health.get("status") == "healthy" and self.call(None, "/documents")[0] == 401,
                "Health or anonymous authorization contract failed")
        self.row("acceptance-probe-" + self.run_id)
        self.s3.list_object_versions(Bucket=self.bucket, Prefix="acceptance-probe/" + self.run_id,
                                     MaxKeys=1, ExpectedBucketOwner=ACCOUNT)
        owner, other = self.user("a"), self.user("b")
        first, _ = self.upload(owner, "policy-standard.pdf", raw["policy-standard.pdf"], strict=False)
        for path in (f"/documents/{first}/status", f"/documents/{first}/text", f"/documents/{first}/download"):
            require(self.call(other, path)[0] == 404, "Cross-tenant document route exposed")
        require(self.call(other, "/ask", "POST", {"source_scope": "documents", "document_ids": [first],
                                                 "question": "What is the refund deadline?"})[0] == 404,
                "Cross-tenant retrieval exposed")
        self.log("tenant_isolation", passed=True)
        a, _ = self.upload(owner, "policy-conflict-a.pdf", raw["policy-conflict-a.pdf"], strict=True)
        b, _ = self.upload(owner, "policy-conflict-b.pdf", raw["policy-conflict-b.pdf"], strict=True)
        ocr, row = self.upload(owner, "policy-scanned-en-final.pdf", raw["policy-scanned-en-final.pdf"], strict=True)
        self.ocr(owner, ocr, row)
        cases = (
            ("F1", "Khách hàng có bao nhiêu ngày để yêu cầu hoàn tiền theo chính sách chuẩn?", [(first, 1)]),
            ("C1", "Trích dẫn chính xác điều khoản về thời hạn xử lý hoàn tiền.", [(first, 2)]),
            ("E1", "Phí giao hàng quốc tế là bao nhiêu?", [(first, 1)]),
            ("E2", "Chính sách có bảo vệ thời trang không?", [(first, 1)]),
            ("X2", "So sánh quy tắc hoàn tiền giữa chính sách A và B.", [(a, 1), (b, 1)]),
            ("O1", OCR_CASES["O1"][0], [(ocr, 2)]),
            ("O2", OCR_CASES["O2"][0], [(ocr, 1)]),
        )
        verdicts = [self.ask(case, owner, q, selected) for case, q, selected in cases]
        status, history, _ = self.call(owner, "/conversations")
        require(status == 200 and history.get("conversations"), "No owner conversation history")
        status, private, _ = self.call(other, "/conversations")
        require(status == 200 and private.get("conversations") == [], "Cross-tenant history exposed")
        require(self.call(other, f"/documents/{first}", "DELETE")[0] == 404, "Cross-tenant deletion was not rejected")
        code, _, _ = self.call(owner, f"/documents/{first}", "DELETE")
        require(code == 200, "Owner document deletion was not accepted")
        require(all(verdicts), "One or more answer-level checks failed")

    def cleanup(self):
        # Always reload the journal so a new process can reconcile ambiguous writes.
        rows = [json.loads(line) for line in self.journal.read_text(encoding="utf-8").splitlines()]
        expected = {r["label"]: r["subject"] for r in rows if r["event"] == "user_owned"}
        intents = {r["label"] for r in rows if r["event"] == "user_intent"}
        pending = {}
        blocked = []
        for label in sorted(intents):
            require(label in ("a", "b"), "Unexpected synthetic identity label")
            username = self.username(label)
            try:
                subject = self.identity(username)
                require(not expected.get(label) or subject in {expected[label], None}, "Synthetic identity has changed")
                if subject and label not in expected:
                    self.log("user_owned", label=label, subject=subject)
                    expected[label] = subject
                if subject:
                    job = self.row("account-" + subject)
                    require(not job or (job.get("owner_id") == subject and job.get("record_type") == "account_deletion"
                                        and job.get("status") in {"deleting", "deleted"}),
                            "Account job ownership mismatch")
                    if not job:
                        if subject not in self.users:
                            password = secrets.token_urlsafe(32) + "Aa1!"
                            self.cognito.admin_set_user_password(UserPoolId=self.pool, Username=username,
                                                                Password=password, Permanent=True)
                            self.authenticate(subject, username, password)
                        self.log("account_cleanup_intent", subject=subject)
                        code, body, _ = self.call(subject, "/account/delete", "POST", {"confirmation": "DELETE"})
                        require(code == 200 and body.get("status") in {"deleting", "deleted"},
                                "Account cleanup API rejected")
                if subject or label in expected:
                    pending[username] = subject or expected[label]
                else:
                    blocked.append(label)
            except (BotoCoreError, ClientError, RuntimeError, requests.RequestException) as exc:
                blocked.append(label)
                self.log("account_cleanup_blocked", label=label, error_type=type(exc).__name__)
        deadline = time.monotonic() + 660
        while pending and time.monotonic() < deadline:
            for username, subject in list(pending.items()):
                current = self.identity(username)
                require(current in (None, subject), "Synthetic identity has changed during cleanup")
                job = self.row("account-" + subject)
                if current is None and job.get("record_type") == "account_deletion" and job.get("status") == "deleted":
                    require(job.get("owner_id") in (None, subject), "Deletion job ownership mismatch")
                    del pending[username]
                    self.log("account_cleanup_verified", subject=subject)
            if pending:
                time.sleep(15)
        require(not pending and not blocked, "Synthetic account cleanup is not terminal; resume cleanup")
        for record in rows:
            if record["event"] != "document_session":
                continue
            doc = record["doc"]
            require(DOC_ID.fullmatch(doc) and record["subject"] in expected.values(),
                    "Invalid synthetic document ownership record")
            metadata = self.row(doc)
            require(metadata.get("status") == "deleted", "Document deletion is not terminal; resume cleanup")
            for prefix in (f"documents/{doc}/", f"quarantine/{doc}/"):
                batches = self.s3.get_paginator("list_object_versions").paginate(
                    Bucket=self.bucket, Prefix=prefix, ExpectedBucketOwner=ACCOUNT)
                require(not any(batch.get("Versions") or batch.get("DeleteMarkers") for batch in batches),
                        "Synthetic S3 data remains; resume cleanup")
            self.log("document_cleanup_verified", doc=doc)
        uncertain = {r["doc"] for r in rows if r["event"] == "upload_intent"} - {
            r["doc"] for r in rows if r["event"] == "upload_verified"}
        require(not uncertain, "Ambiguous S3 POST completion requires reconciliation before cleanup can be verified")
        self.log("cleanup_complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check-local", "run", "cleanup"])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, help="New private directory for run, same directory for cleanup")
    args = parser.parse_args()
    try:
        _, _, receipt, _ = load_bundle(args.bundle)
        raw = fixtures(args.fixtures) if args.action != "cleanup" else {}
        if args.action == "check-local":
            print(json.dumps({"fixtures": len(raw), "pages": 7, "aws": 0}))
            return 0
        require(args.run_dir, "Provide a private --run-dir outside Git")
        session = isolated_session("policyos-ss1", ROLE)
        outputs, physical, _ = deployed_target(session, receipt)
        if args.action == "run":
            args.run_dir.mkdir()
            identity = {"run": uuid4().hex, "stack": receipt["stack_id"], "pool": physical["PolicyAssistantUserPool"]}
            write_new(args.run_dir / "identity.json", identity)
        else:
            identity = read(args.run_dir / "identity.json")
            require(identity["stack"] == receipt["stack_id"] and identity["pool"] == physical["PolicyAssistantUserPool"]
                    and re.fullmatch(r"[a-f0-9]{32}", identity["run"]), "Invalid recovery identity")
        campaign = Campaign(session, outputs, physical, args.run_dir / "evidence.jsonl", identity["run"])
        if args.action == "run":
            campaign.log("start")
            try:
                campaign.run(raw)
            finally:
                campaign.cleanup()
        else:
            campaign.cleanup()
        print(json.dumps({"action": args.action, "run": identity["run"], "cleanup": "verified"}))
        return 0
    except (BotoCoreError, ClientError, KeyError, OSError, RuntimeError, ValueError, requests.RequestException) as exc:
        detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        if isinstance(exc, ClientError):
            detail = exc.response["Error"]["Code"]
        print(f"STOP {detail}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
