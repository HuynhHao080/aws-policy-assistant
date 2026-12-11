import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import operational_status as status


EMAIL = "selected+fixture@example.invalid"


@pytest.mark.parametrize("invalid", [
    'a"@example.invalid',
    "a\\b@example.invalid",
    "a@example.invalid\n",
    "a..b@example.invalid",
    "a@example..invalid",
    "a@-example.invalid",
    "a@example.invalid ",
    "a@example.invalid@example.invalid",
    "a@" + "b" * 64 + ".invalid",
    "x" * 65 + "@example.invalid",
])
def test_rejects_invalid_mailbox_without_echo_or_provider_calls(invalid, monkeypatch):
    monkeypatch.setenv(status.EMAIL_ENV, invalid)
    client = Mock(side_effect=AssertionError("unexpected client"))
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))

    with pytest.raises(ValueError, match="must be a valid ASCII mailbox address") as error:
        status.main()

    assert invalid not in str(error.value)
    client.assert_not_called()


def test_unconfigured_lookup_does_not_contact_cognito():
    call = Mock()
    assert status._selected_admin_status(call, "pool", None) == ("not_checked", None)
    call.assert_not_called()


@pytest.mark.parametrize("response,expected", [
    ({"Users": [], "PaginationToken": "page"}, ("indeterminate", None)),
    ({"Users": [{}, {}]}, ("indeterminate", None)),
    ({"Users": []}, ("not_registered", False)),
])
def test_absent_or_ambiguous_match_does_not_query_roles(response, expected):
    call = Mock(return_value=response)
    assert status._selected_admin_status(call, "pool", status._email_filter(EMAIL)) == expected
    call.assert_called_once_with("cognito-idp", "list_users", UserPoolId="pool",
                                 Filter=f'email = "{EMAIL}"', Limit=2)


@pytest.mark.parametrize("status_value,verified,groups,expected", [
    ("CONFIRMED", "true", [{"GroupName": "administrators"}], ("verified", True)),
    ("CONFIRMED", "false", [], ("awaiting_verification", False)),
])
def test_configured_lookup_preserves_verification_and_group_status(status_value, verified, groups, expected):
    call = Mock(side_effect=[
        {"Users": [{"Username": "synthetic-subject", "UserStatus": status_value, "Attributes": [
            {"Name": "email_verified", "Value": verified},
        ]}]},
        {"Groups": groups},
    ])

    assert status._selected_admin_status(call, "pool", status._email_filter(EMAIL)) == expected
    assert call.call_args_list[1].kwargs == {"UserPoolId": "pool", "Username": "synthetic-subject"}


def test_provider_error_does_not_echo_filter():
    call = Mock(side_effect=RuntimeError(EMAIL))
    with pytest.raises(RuntimeError, match="Unable to verify") as error:
        status._selected_admin_status(call, "pool", status._email_filter(EMAIL))
    assert EMAIL not in str(error.value)
    assert error.value.__suppress_context__


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("use_cli", [False, True])
def test_report_retains_only_selection_status(configured, use_cli, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(status.EMAIL_ENV, raising=False)
    if configured:
        monkeypatch.setenv(status.EMAIL_ENV, EMAIL)
    monkeypatch.setattr(status, "__file__", str(tmp_path / "scripts" / "operational_status.py"))
    calls = []
    answers = {
        ("cloudformation", "describe_stacks"): {"Stacks": [{
            "StackId": "arn:aws:cloudformation:ap-southeast-1:629380420098:stack/synthetic/example",
            "StackStatus": "UPDATE_COMPLETE",
            "Outputs": [{"OutputKey": key, "OutputValue": value} for key, value in {
                "FrontendDistributionId": "distribution",
                "UserPoolId": "pool",
                "FrontendUrl": "https://example.invalid",
            }.items()],
        }]},
        ("cloudformation", "list_stack_resources"): {"StackResourceSummaries": [{
            "LogicalResourceId": "AlertTopic", "PhysicalResourceId": "topic", "ResourceType": "AWS::SNS::Topic",
        }]},
        ("cloudfront", "get_distribution"): {"Distribution": {"Status": "Deployed"}},
        ("sns", "list_subscriptions_by_topic"): {"Subscriptions": []},
        ("cognito-idp", "list_users"): {"Users": []},
    }

    def call(service, operation, **kwargs):
        operation = operation.replace("-", "_")
        calls.append((service, operation, kwargs))
        return answers[(service, operation)]

    def client(service, **_kwargs):
        class FakeClient:
            def __getattr__(self, operation):
                return lambda **kwargs: call(service, operation, **kwargs)

        return FakeClient()

    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "check_admin_live", SimpleNamespace(aws=call))

    status.main(use_cli=use_cli)

    output = capsys.readouterr().out
    receipt = (tmp_path / ".deployment" / "operational-status.json").read_text()
    assert EMAIL not in output and EMAIL not in receipt
    assert json.loads(output) == json.loads(receipt)
    assert json.loads(receipt)["selected_admin_account"] == ("not_registered" if configured else "not_checked")
    cognito = [request for service, _, request in calls if service == "cognito-idp"]
    assert cognito == ([{"UserPoolId": "pool", "Filter": f'email = "{EMAIL}"', "Limit": 2}] if configured else [])
