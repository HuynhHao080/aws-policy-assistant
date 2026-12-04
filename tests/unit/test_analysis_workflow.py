import pytest

from evaluation.orchestration import CASES, check


@pytest.mark.parametrize("name", CASES["workflow"])
def test_workflow_regression(name):
    check(CASES["workflow"][name])
