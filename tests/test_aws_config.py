import sys
from unittest.mock import Mock

import pytest
from botocore.config import Config

from pjt03.adapters.aws import short_request_config
from scripts import journal_status


def test_short_request_config_values_and_independence() -> None:
    first = short_request_config()
    second = short_request_config()

    assert isinstance(first, Config)
    assert first.retries == {"total_max_attempts": 1}
    assert first.proxies == {}
    assert first.connect_timeout == 2
    assert first.read_timeout == 5
    assert first.ignore_configured_endpoint_urls is True

    assert first is not second
    assert first.retries is not second.retries
    assert first.proxies is not second.proxies


def test_status_command_checks_identity_before_opening_tables(monkeypatch):
    session = Mock()
    verify = Mock(side_effect=ValueError)
    monkeypatch.setattr(sys, "argv", ["journal_status.py", "--account-id", "000000000000"])
    monkeypatch.setattr(journal_status.boto3, "Session", Mock(return_value=session))
    monkeypatch.setattr(journal_status, "_verify_sts_account", verify)
    with pytest.raises(SystemExit, match="JOURNAL_REPORT_UNAVAILABLE"):
        journal_status.main()
    verify.assert_called_once()
    assert verify.call_args.args[1].retries == {"total_max_attempts": 1}
    session.client.assert_not_called()
