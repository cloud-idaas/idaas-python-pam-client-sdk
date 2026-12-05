from unittest.mock import Mock, patch

import pytest
from Tea.exceptions import TeaException

from cloud_idaas.core import ClientException, CredentialException, IDaaSUnexpectedException
from cloud_idaas.pam_client.idaas_pam_client import IDaaSPamClient


def test_explicit_null_and_non_target_response_are_preserved():
    payload = {"statusCode": 200, "body": {"credentialContent": {"apiKeyContent": None}}}
    call = IDaaSPamClient._validated_roa_request(lambda *args: payload)
    assert call("ObtainCredential") is payload
    unrelated = {"statusCode": 200, "body": {}}
    assert IDaaSPamClient._validated_roa_request(lambda *args: unrelated)("AnotherAction") is unrelated


@pytest.mark.parametrize(
    "content", [{}, {"apiKeyContent": {}}, {"apiKeyContent": {"apiKey": ""}}, {"apiKeyContent": {"apiKey": 7}}]
)
def test_invalid_raw_api_key_content_is_rejected_without_response_in_error(content):
    call = IDaaSPamClient._validated_roa_request(
        lambda *args: {"statusCode": 200, "body": {"credentialContent": content}}
    )
    with pytest.raises(CredentialException) as failure:
        call("ObtainCredential")
    assert "credentialContent" not in str(failure.value)


def test_transport_error_does_not_expose_original_context_or_logs(caplog):
    sensitive = "offline-private-transport-value"
    provider = Mock()
    provider.get_bearer_token.return_value = "offline-bearer"
    with patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient") as factory:
        factory.return_value.obtain_credential_with_options.side_effect = OSError(sensitive)
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", provider)
        with pytest.raises(IDaaSUnexpectedException) as failure:
            client.get_api_key("offline-identifier")
    assert sensitive not in str(failure.value)
    assert sensitive not in caplog.text
    assert failure.value.__cause__ is None and failure.value.__context__ is None


@pytest.mark.parametrize("data", [{"statusCode": {"nested": "private"}}, ["private"], None])
def test_tea_status_mapping_accepts_numeric_ascii_code_and_ignores_malformed_data(data):
    client = IDaaSPamClient.__new__(IDaaSPamClient)
    with pytest.raises(ClientException) as failure:
        client._handle_tea_exception(TeaException({"code": "401", "data": data}), "testing")
    assert failure.value.error_code == "401"
    assert failure.value.request_id is None
    assert failure.value.error_message == "PAM request failed"


def test_tea_status_mapping_rejects_non_status_values():
    client = IDaaSPamClient.__new__(IDaaSPamClient)
    error = TeaException({"code": "private-status", "data": {"statusCode": True}})
    error.status_code = 401.0
    with pytest.raises(IDaaSUnexpectedException, match="PAM request failed"):
        client._handle_tea_exception(error, "testing")
