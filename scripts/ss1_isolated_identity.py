"""Isolated public signup and authenticated browser journeys with durable cleanup."""
import argparse
import base64
import getpass
import json
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from .ss1_isolated_acceptance import Campaign, fixtures
from .ss1_isolated_operations import iso_now, records, wait_for
from .ss1_isolated_release import (
    ROLE, client, deployed_target, digest, isolated_session, load_bundle, require, write_new,
)


def signup_alias(run, email):
    escaped = re.escape(run)
    return bool(re.fullmatch(rf"(?:ss1-{escaped}|[a-z0-9._-]+\+ss1-{escaped})@[a-z0-9.-]+\.[a-z]{{2,}}", email))


class Signup(Campaign):
    email = None

    def username(self, label):
        require(label == "a" and self.email, "Missing exact signup identity")
        return self.email

    def pool_user(self, cognito):
        try:
            user = cognito.admin_get_user(UserPoolId=self.pool, Username=self.email)
        except cognito.exceptions.UserNotFoundException:
            return None
        attrs = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
        require(attrs.get("email") == self.email and re.fullmatch(r"[0-9a-f-]{36}", attrs.get("sub", "")),
                "Signup identity does not match the requested synthetic alias")
        return user["UserStatus"], attrs["sub"]

    def counters(self, ddb, table, month):
        values = []
        for key in (f"global#signup#{month}", "global#signup#lifetime"):
            row = ddb.get_item(TableName=table, Key={"pk": {"S": key}}, ConsistentRead=True)
            values.append(int(row.get("Item", {}).get("count", {}).get("N", "0")))
        return values

    def public_signup(self, admin, table):
        self.log("start")
        ddb = client(admin, "dynamodb")
        month = iso_now().strftime("%Y-%m")
        require(self.pool_user(self.cognito) is None, "Synthetic public alias already exists")
        before = self.counters(ddb, table, month)
        require(before[0] < 100 and before[1] < 1000, "Signup counter at configured limit")
        password = secrets.token_urlsafe(32) + "Aa1!"
        self.log("user_intent", label="a", email_hash=digest(self.email.encode()))
        result = self.cognito.sign_up(ClientId=self.app_client, Username=self.email, Password=password,
                                      UserAttributes=[{"Name": "email", "Value": self.email}])
        owner = result["UserSub"]
        self.log("user_owned", label="a", subject=owner, request_id=result["ResponseMetadata"]["RequestId"])
        require(result["UserConfirmed"] is False and result["CodeDeliveryDetails"]["DeliveryMedium"] == "EMAIL",
                "The public signup confirmation flow differs")
        after = self.counters(ddb, table, month)
        require(iso_now().strftime("%Y-%m") == month and after == [count + 1 for count in before],
                "Signup Guard counter delta is not exactly one in both windows")
        code = getpass.getpass("Cognito email confirmation code: ").strip()
        require(re.fullmatch(r"\d{6}", code), "Expected a Cognito email confirmation code")
        confirmed = self.cognito.confirm_sign_up(ClientId=self.app_client, Username=self.email, ConfirmationCode=code)
        self.authenticate(owner, self.email, password)
        self.log("public_signup_verified", subject=owner, before=before, after=after,
                 confirm_request=confirmed["ResponseMetadata"]["RequestId"])

    def finish(self, admin):
        journal = records(self.journal)
        intents = [r for r in journal if r["event"] == "user_intent"]
        if not intents:
            return
        require(len(intents) == 1 and intents[0]["email_hash"] == digest(self.email.encode()),
                "Signup cleanup alias does not match the durable intent")
        owned = {r["subject"] for r in journal if r["event"] == "user_owned"}
        require(len(owned) <= 1, "Conflicting synthetic signup subjects")
        observed = self.pool_user(self.cognito)
        if not observed:
            if any(r["event"] == "unconfirmed_delete_receipt" for r in journal):
                return
            require(owned, "Ambiguous public signup. Reconcile before marking cleanup complete")
        if observed:
            status, owner = observed
            require(not owned or owner in owned, "Signup subject mismatch")
            if status == "UNCONFIRMED":
                require(not self.row("account-" + owner), "Unconfirmed user unexpectedly has an app deletion job")
                self.log("unconfirmed_delete_intent", subject=owner)
                response = client(admin, "cognito-idp").admin_delete_user(UserPoolId=self.pool, Username=self.email)
                wait_for(lambda: self.pool_user(self.cognito) is None, 45, "Unconfirmed user still exists", interval=3)
                self.log("unconfirmed_delete_receipt", subject=owner, request_id=response["ResponseMetadata"]["RequestId"])
                return
            require(status == "CONFIRMED", "Unexpected synthetic Cognito state")
            if not owned:
                self.log("user_owned", label="a", subject=owner)
        self.cleanup()


def browser_run(campaign, fixtures_dir, playwright, chromium, domain, account):
    raw = fixtures(fixtures_dir)["policy-standard.pdf"]
    require(playwright.is_dir() and chromium.is_file() and shutil.which("node"),
            "Installed Playwright, Chromium and Node are required")
    users = [campaign.new_user(label) for label in ("a", "b")]
    manifest = {"users": users, "origin": campaign.origin, "api": campaign.base,
                "domain": domain, "pool": campaign.pool, "journal": str(campaign.journal.resolve()),
                "pdf_b64": base64.b64encode(raw).decode(), "sha256": digest(raw),
                "s3Hosts": [campaign.bucket + ".s3.ap-southeast-1.amazonaws.com", campaign.bucket + ".s3.amazonaws.com"],
                "playwright": str(playwright.resolve()), "chromium": str(chromium.resolve()), "account": account}
    script = Path(__file__).with_name("ss1_isolated_browser.mjs")
    result = subprocess.run(["node", str(script)], input=json.dumps(manifest), text=True, timeout=600,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    evidence = records(campaign.journal)
    require(result.returncode == 0 and any(r["event"] == "browser_verified" for r in evidence),
            "Browser scenario failed. See the last step in the private journal")
    doc, = [r["doc"] for r in evidence if r["event"] == "browser_verified"]
    upload, = [r for r in evidence if r["event"] == "upload_verified" and r["doc"] == doc]
    row = campaign.row(doc)
    require(row.get("owner_id") == users[0][0] and row.get("s3_version") == upload["version"]
            and row.get("content_sha256") == digest(raw), "Browser upload metadata does not bind receipt bytes")
    require(campaign.call(users[1][0], f"/documents/{doc}/text")[0] == 404
            and campaign.call(None, f"/documents/{doc}/text")[0] == 401, "Browser fixture privacy check failed")
    campaign.log("browser_version_and_tenant_verified", doc=doc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("browser", "signup"))
    parser.add_argument("phase", choices=("run", "cleanup"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--playwright", type=Path)
    parser.add_argument("--chromium", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    try:
        if args.scenario == "signup":
            require(sys.stdin.isatty(), "Public signup requires the owner-operated terminal")
        elif args.phase == "run":
            require(args.fixtures and args.playwright and args.chromium, "Browser QA requires fixture and browser paths")
        _, _, release, _ = load_bundle(args.bundle)
        operator = isolated_session("policyos-ss1", ROLE)
        outputs, physical, _ = deployed_target(operator, release)
        account = release["stack_id"].split(":")[4]
        path = args.run_dir / "identity.json"
        if args.phase == "run":
            args.run_dir.mkdir()
            write_new(path, {"run": uuid4().hex, "stack": release["stack_id"], "pool": outputs["UserPoolId"],
                             "scenario": args.scenario})
        state = read(path)
        require(state["stack"] == release["stack_id"] and state["pool"] == outputs["UserPoolId"]
                and re.fullmatch(r"[a-f0-9]{32}", state["run"]) and args.scenario == state["scenario"],
                "Run does not match isolated stack, pool or scenario")
        journal = args.run_dir / "evidence.jsonl"
        if args.scenario == "signup":
            admin = isolated_session("policyos-bootstrap", "OrganizationAccountAccessRole")
            qa = Signup(operator, outputs, physical, journal, state["run"])
            print(f"Use your controlled mailbox alias with tag ss1-{state['run']}.")
            qa.email = getpass.getpass("Synthetic signup alias: ").strip().casefold()
            require(signup_alias(state["run"], qa.email), "Email lacks the exact run-specific alias")
            if args.phase == "run":
                try:
                    qa.public_signup(admin, physical["UsageTable"])
                finally:
                    qa.finish(admin)
            else:
                qa.finish(admin)
        else:
            qa = Campaign(operator, outputs, physical, journal, state["run"])
            if args.phase == "run":
                qa.log("start")
                try:
                    browser_run(qa, args.fixtures, args.playwright, args.chromium, outputs["CognitoDomainUrl"], account)
                finally:
                    qa.cleanup()
            elif journal.exists():
                qa.cleanup()
        print(json.dumps({"scenario": args.scenario, "phase": args.phase, "run": state["run"]}))
        return 0
    except (BotoCoreError, ClientError, KeyError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print("STOP", str(exc) if type(exc) is RuntimeError else type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
