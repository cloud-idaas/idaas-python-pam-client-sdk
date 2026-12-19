"""Unit tests for IDaaSPamClient class

This module contains comprehensive unit tests for the IDaaSPamClient class,
covering initialization, endpoint processing, API key retrieval, and builder pattern.
"""

import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from alibabacloud_tea_openapi.exceptions import ClientException as OpenApiClientException
from darabonba.core import DaraCore
from darabonba.response import DaraResponse
from Tea.exceptions import TeaException

from cloud_idaas.core import (
    ClientException,
    ConfigException,
    CredentialException,
    HttpConstants,
    IDaaSUnexpectedException,
    ServerException,
)
from cloud_idaas.pam_client.domain.pam_client_constants import PamClientConstants
from cloud_idaas.pam_client.idaas_pam_client import IDaaSPamClient

_EXPIRATION = "2099-01-01T00:00:00Z"
_VENDOR_STS_TOKENS = (
    ("alibabaCloudStsToken", {
        "accessKeyId": "id", "accessKeySecret": "key", "securityToken": "token", "expiration": _EXPIRATION,
    }),
    ("awsStsToken", {
        "accessKeyId": "id", "secretAccessKey": "key", "sessionToken": "token", "expiration": _EXPIRATION,
    }),
    ("tencentCloudStsToken", {
        "tmpSecretId": "id", "tmpSecretKey": "key", "token": "token", "expiration": _EXPIRATION,
    }),
)


@pytest.mark.parametrize("duration", [None, 900, 43200])
@pytest.mark.parametrize("bearer_token", ["test-token", " test-token\n"])
def test_obtain_cloud_role_wire_request(duration, bearer_token):
    provider = Mock()
    provider.get_bearer_token.return_value = bearer_token
    client = IDaaSPamClient("example.test", "instance", provider)
    credential = {"awsStsToken": dict(_VENDOR_STS_TOKENS)["awsStsToken"]}
    response = {"statusCode": 200, "body": {"cloudAccountRoleAccessCredential": credential}}
    with patch.object(client._client, "do_roarequest", return_value=response) as send:
        body = client.obtain_cloud_account_role_access_credential(" role ", duration)
    assert body.cloud_account_role_access_credential.aws_sts_token.session_token == "token"
    args = send.call_args.args
    assert args[5] == "/v2/instance/cloudAccountRoles/_/actions/obtainAccessCredential"
    assert args[7].headers["Authorization"] == "Bearer test-token"
    expected = {"cloudAccountRoleExternalId": "role"}
    if duration is not None:
        expected["durationSeconds"] = str(duration)
    assert args[7].query == expected


@pytest.mark.parametrize("role,duration", [(" ", None), ("r", 899), ("r", 43201), ("r", 900.0)])
def test_obtain_cloud_role_rejects_invalid_arguments(role, duration):
    client = IDaaSPamClient("example.test", "instance", Mock())
    with pytest.raises(ValueError):
        client.obtain_cloud_account_role_access_credential(role, duration)


@pytest.mark.parametrize("token", [None, "", " \t "])
def test_obtain_cloud_role_does_not_send_without_bearer_token(token):
    provider = Mock()
    provider.get_bearer_token.return_value = token
    client = IDaaSPamClient("example.test", "instance", provider)

    with patch.object(client._client, "do_roarequest") as send:
        with pytest.raises(IDaaSUnexpectedException, match="did not return a bearer token"):
            client.obtain_cloud_account_role_access_credential("role", 900)

    send.assert_not_called()


@pytest.mark.parametrize("status,body", [(503, {}), (200, {}), (200, None)])
def test_obtain_cloud_role_rejects_invalid_response(status, body):
    provider = Mock()
    provider.get_bearer_token.return_value = "test-token"
    client = IDaaSPamClient("example.test", "instance", provider)
    with patch.object(client._client, "do_roarequest", return_value={"statusCode": status, "body": body}):
        with pytest.raises(ServerException if status == 503 else IDaaSUnexpectedException):
            client.obtain_cloud_account_role_access_credential("role")


@pytest.mark.parametrize("name,token", _VENDOR_STS_TOKENS)
def test_obtain_cloud_role_accepts_each_complete_vendor_token(name, token):
    provider = Mock()
    provider.get_bearer_token.return_value = "test-token"
    client = IDaaSPamClient("example.test", "instance", provider)
    credential = {name: token}
    response = {"statusCode": 200, "body": {"cloudAccountRoleAccessCredential": credential}}
    with patch.object(client._client, "do_roarequest", return_value=response):
        body = client.obtain_cloud_account_role_access_credential("role")
    assert body.cloud_account_role_access_credential.to_map() == credential


@pytest.mark.parametrize("credential", [
    {},
    {"accessCredentialExpiresAt": 4102444800},
    {"awsStsToken": {}},
    {"awsStsToken": {"sessionToken": "token"}},
    {"alibabaCloudStsToken": {**dict(_VENDOR_STS_TOKENS)["alibabaCloudStsToken"], "securityToken": " "}},
    {"tencentCloudStsToken": {**dict(_VENDOR_STS_TOKENS)["tencentCloudStsToken"], "expiration": None}},
])
def test_obtain_cloud_role_rejects_incomplete_sts_tokens(credential):
    provider = Mock()
    provider.get_bearer_token.return_value = "test-token"
    client = IDaaSPamClient("example.test", "instance", provider)
    response = {"statusCode": 200, "body": {"cloudAccountRoleAccessCredential": credential}}
    with patch.object(client._client, "do_roarequest", return_value=response):
        with pytest.raises(IDaaSUnexpectedException, match="missing a complete STS token"):
            client.obtain_cloud_account_role_access_credential("role")


@pytest.mark.parametrize("status_field", ["native", "body"])
def test_obtain_cloud_role_converts_http_403_with_text_error_code(status_field):
    provider = Mock()
    provider.get_bearer_token.return_value = "test-token"
    client = IDaaSPamClient("example.test", "instance", provider)
    if status_field == "native":
        upstream = OpenApiClientException(status_code=403, code="Forbidden", request_id="request-1")
    else:
        upstream = TeaException({"code": "Forbidden", "data": {"statusCode": 403, "request_id": "request-1"}})
    with patch.object(client._client, "do_roarequest", side_effect=upstream):
        with pytest.raises(ClientException, match="Forbidden") as error:
            client.obtain_cloud_account_role_access_credential("role", 900)
    assert error.value.__cause__ is error.value.__context__ is None
    assert (error.value.status_code, error.value.error_code, error.value.request_id) == (403, "Forbidden", "request-1")


class TestIDaaSPamClientInitialization:
    """Test suite for IDaaSPamClient initialization"""

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_with_all_parameters(self, mock_client, mock_factory):
        """Test initialization with all parameters provided"""
        # Arrange
        endpoint = "test.endpoint.com"
        instance_id = "test_instance_id"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_token"

        # Act
        client = IDaaSPamClient(
            developer_api_endpoint=endpoint,
            idaas_instance_id=instance_id,
            credential_provider=mock_provider,
        )

        # Assert
        assert client._developer_api_endpoint == endpoint
        assert client._idaas_instance_id == instance_id
        assert client._credential_provider == mock_provider
        mock_client.assert_called_once()

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_without_endpoint_raises_exception(self, mock_client, mock_factory):
        """Test initialization without endpoint raises ConfigException"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = None

        # Act & Assert
        with pytest.raises(ConfigException) as exc_info:
            IDaaSPamClient(
                developer_api_endpoint=None,
                idaas_instance_id="test_instance",
                credential_provider=Mock(),
            )
        assert "DeveloperApiEndpoint can not be empty" in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_without_instance_id_raises_exception(self, mock_client, mock_factory):
        """Test initialization without instance ID raises ConfigException"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = None

        # Act & Assert
        with pytest.raises(ConfigException) as exc_info:
            IDaaSPamClient(
                developer_api_endpoint="test.endpoint.com",
                idaas_instance_id=None,
                credential_provider=Mock(),
            )
        assert "IDaasInstanceId can not be empty" in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_without_credential_provider_raises_exception(self, mock_client, mock_factory):
        """Test initialization without credential provider raises ConfigException"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = None

        # Act & Assert
        with pytest.raises(ConfigException) as exc_info:
            IDaaSPamClient(
                developer_api_endpoint="test.endpoint.com",
                idaas_instance_id="test_instance",
                credential_provider=None,
            )
        assert "CredentialProvider can not be empty" in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_uses_factory_defaults_when_parameters_none(self, mock_client, mock_factory):
        """Test initialization uses factory defaults when parameters are None"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "default.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "default_instance"
        mock_provider = Mock()
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Act
        client = IDaaSPamClient()

        # Assert
        assert client._developer_api_endpoint == "default.endpoint.com"
        assert client._idaas_instance_id == "default_instance"
        assert client._credential_provider == mock_provider
        mock_factory.get_idaas_credential_provider_by_scope.assert_called_once_with(PamClientConstants.SCOPE)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_init_client_creation_failure_raises_config_exception(self, mock_client, mock_factory):
        """Test initialization raises ConfigException when client creation fails"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()
        mock_client.side_effect = Exception("Client creation error")

        # Act & Assert
        with pytest.raises(ConfigException) as exc_info:
            IDaaSPamClient(
                developer_api_endpoint="test.endpoint.com",
                idaas_instance_id="test_instance",
                credential_provider=Mock(),
            )
        assert "Client creation error" in str(exc_info.value)


class TestGetDeveloperApiEndpoint:
    """Test suite for _get_developer_api_endpoint method"""

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_endpoint_removes_https_prefix(self, mock_client, mock_factory):
        """Test endpoint processing removes https:// prefix"""
        # Arrange
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        client = IDaaSPamClient(
            developer_api_endpoint="https://test.endpoint.com",
            idaas_instance_id="test_instance",
            credential_provider=Mock(),
        )

        # Assert
        assert client._developer_api_endpoint == "test.endpoint.com"

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_endpoint_rejects_http_before_selecting_a_provider(self, mock_client, mock_factory):
        with pytest.raises(ConfigException, match="HTTPS"):
            IDaaSPamClient(developer_api_endpoint="http://test.endpoint.com")
        mock_factory.get_idaas_credential_provider_by_scope.assert_not_called()
        mock_client.assert_not_called()

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_endpoint_preserves_endpoint_without_prefix(self, mock_client, mock_factory):
        """Test endpoint processing preserves endpoint without protocol prefix"""
        # Arrange
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        client = IDaaSPamClient(
            developer_api_endpoint="test.endpoint.com",
            idaas_instance_id="test_instance",
            credential_provider=Mock(),
        )

        # Assert
        assert client._developer_api_endpoint == "test.endpoint.com"

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_endpoint_returns_none_for_none_input(self, mock_client, mock_factory):
        """Test endpoint processing returns None for None input"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = None

        # Act & Assert
        with pytest.raises(ConfigException):
            IDaaSPamClient(
                developer_api_endpoint=None,
                idaas_instance_id="test_instance",
                credential_provider=Mock(),
            )

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_endpoint_uses_factory_when_parameter_none(self, mock_client, mock_factory):
        """Test endpoint processing uses factory when parameter is None"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "https://factory.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        client = IDaaSPamClient(
            developer_api_endpoint=None,
            idaas_instance_id="test_instance",
            credential_provider=Mock(),
        )

        # Assert
        assert client._developer_api_endpoint == "factory.endpoint.com"


class TestGetApiKey:
    """Test suite for get_api_key method"""

    @staticmethod
    def wire_response(status, body):
        response = DaraResponse()
        response.status_code = status
        response.headers = {"content-type": "application/json"}
        response.body = io.BytesIO(json.dumps(body).encode())
        return response

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ({"credentialContent": {"apiKeyContent": {"apiKey": "synthetic-key"}}}, "synthetic-key"),
            ({"credentialContent": {"apiKeyContent": None}}, None),
            ({"credentialContent": {"oauthClientContent": {"clientId": "example", "clientSecret": "synthetic"}}}, None),
        ],
    )
    def test_get_api_key_accepts_valid_wire_responses(self, body, expected, caplog):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("https://pam.example", "instance", provider)
        with patch.object(DaraCore, "do_action", return_value=self.wire_response(200, body)), caplog.at_level("INFO"):
            assert client.get_api_key("example") == expected
        assert ("credential without an API key" in caplog.text) is (expected is None)
        assert "synthetic" not in caplog.text

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"credentialContent": None},
            {"credentialContent": {}},
            {"credentialContent": {"oauthClientContent": {"clientId": "example"}}},
            {"credentialContent": {"apiKeyContent": 7}},
            {"credentialContent": {"apiKeyContent": {"apiKey": ""}}},
            {"credentialContent": {"apiKeyContent": {"apiKey": " "}}},
            {"credentialContent": {"apiKeyContent": {"apiKey": 7}}},
        ],
    )
    def test_get_api_key_rejects_malformed_wire_responses(self, body):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        response = self.wire_response(200, body)
        response.headers["X-Request-Id"] = "request-invalid-api-key"
        with patch.object(DaraCore, "do_action", return_value=response):
            with pytest.raises(CredentialException) as exc_info:
                client.get_api_key("example")
        assert exc_info.value.error_code == "InvalidCredentialResponse"
        assert exc_info.value.status_code == 200
        assert exc_info.value.request_id == "request-invalid-api-key"

    def test_credential_http_failure_omits_sensitive_details(self, caplog):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        body = {
            "error": "unauthorized_scope",
            "request_id": "offline-request",
            "error_description": "Bearer synthetic-bearer",
        }
        with patch.object(DaraCore, "do_action", return_value=self.wire_response(403, body)):
            with pytest.raises(ClientException) as exc_info:
                client.get_api_key("example")
        assert exc_info.value.status_code == 403
        assert exc_info.value.request_id == "offline-request"
        assert exc_info.value.__context__ is None
        assert "synthetic-bearer" not in str(exc_info.value) + caplog.text

    def test_vendor_http_debug_is_disabled_for_pam_requests(self, monkeypatch):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        response = SimpleNamespace(
            status_code=200,
            reason="OK",
            headers={"Content-Type": "application/json"},
            content=b'{"credentialContent":{"apiKeyContent":null}}',
        )
        session = Mock()
        session.send.return_value = response
        debug = Mock()
        monkeypatch.setenv("DEBUG", "sdk")
        monkeypatch.setattr(DaraCore, "_get_session", Mock(return_value=session))
        monkeypatch.setattr(DaraCore, "_do_http_debug", debug)

        assert client.get_api_key("example") is None
        session.send.assert_called_once()
        assert session.send.call_args.kwargs.get("allow_redirects") is False
        assert debug.call_count == 0
        assert os.environ["DEBUG"] == "sdk"

    @pytest.mark.parametrize("status", [302, 307, 308])
    def test_gateway_redirect_preserves_diagnostics(self, status, monkeypatch):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        response = SimpleNamespace(
            status_code=status,
            reason="Redirect",
            headers={"Location": "https://other.example", "X-Acs-Request-Id": "gateway-request"},
            content=b"",
        )
        session = Mock()
        session.send.return_value = response
        monkeypatch.setattr(DaraCore, "_get_session", Mock(return_value=session))

        with pytest.raises(CredentialException) as caught:
            client.get_api_key("example")

        session.send.assert_called_once()
        error = caught.value
        assert (error.status_code, error.error_code, error.request_id) == (
            status, f"HTTP_{status}", "gateway-request",
        )
        assert error.__context__ is None
        assert "other.example" not in str(error)

    @pytest.mark.parametrize(
        ("status", "payload", "exception", "code", "message"),
        [
            (403, b'{"error":"denied","error_description":"Access denied"}', ClientException,
             "denied", "Access denied"),
            (502, b"Gateway diagnostic text", ServerException, "HTTP_502",
             "Upstream returned HTTP 502 without a structured error response"),
            (503, b"[]", ServerException, "HTTP_503",
             "Upstream returned HTTP 503 without a structured error response"),
            (200, b"Gateway diagnostic text", CredentialException, "InvalidCredentialResponse",
             "Upstream returned an invalid response (HTTP 200)"),
            (200, b"42", CredentialException, "InvalidCredentialResponse",
             "Upstream returned an invalid response (HTTP 200)"),
        ],
    )
    def test_gateway_failure_preserves_header_metadata(self, status, payload, exception, code, message, caplog):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        response = self.wire_response(status, {})
        response.body = io.BytesIO(payload)
        response.headers["X-Acs-Request-Id"] = "gateway-request"

        with patch.object(DaraCore, "do_action", return_value=response):
            with pytest.raises(exception) as caught:
                client.get_api_key("example")

        error = caught.value
        assert (error.status_code, error.error_code, error.request_id, error.error_message) == (
            status, code, "gateway-request", message,
        )
        assert error.cause is error.__cause__ is error.__context__ is None
        assert "Gateway diagnostic text" not in caplog.text

    def test_concurrent_gateway_failures_keep_request_metadata_separate(self):
        provider = Mock()
        provider.get_bearer_token.return_value = "synthetic-bearer"
        client = IDaaSPamClient("pam.example", "instance", provider)
        both_requests = Barrier(2)

        def send(request, runtime):
            identifier = request.query["credentialIdentifier"]
            response = self.wire_response(403, {"error": "denied"})
            response.headers["X-Acs-Request-Id"] = f"request-{identifier}"
            both_requests.wait(timeout=5)
            return response

        with patch.object(DaraCore, "do_action", side_effect=send):
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = [pool.submit(client.get_api_key, value) for value in ("first", "second")]
                errors = [request.exception(timeout=10) for request in requests]

        assert all(isinstance(error, ClientException) for error in errors)
        assert [error.request_id for error in errors] == ["request-first", "request-second"]

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_success(self, mock_client_class, mock_factory):
        """Test successful API key retrieval"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock response
        mock_response = Mock()
        mock_response.status_code = 200
        mock_api_key_content = Mock()
        mock_api_key_content.api_key = "test_api_key_12345"
        mock_credential_content = Mock()
        mock_credential_content.api_key_content = mock_api_key_content
        mock_response_body = Mock()
        mock_response_body.credential_content = mock_credential_content
        mock_response.body = mock_response_body

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.return_value = mock_response
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act
        api_key = client.get_api_key("test_credential_identifier")

        # Assert
        assert api_key == "test_api_key_12345"
        mock_client_instance.obtain_credential_with_options.assert_called_once()

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_returns_none_when_api_key_content_none(self, mock_client_class, mock_factory):
        """Test get_api_key returns None when api_key_content is None"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock response with None api_key_content
        mock_response = Mock()
        mock_response.status_code = 200
        mock_credential_content = Mock()
        mock_credential_content.api_key_content = None
        mock_response_body = Mock()
        mock_response_body.credential_content = mock_credential_content
        mock_response.body = mock_response_body

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.return_value = mock_response
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act
        api_key = client.get_api_key("test_credential_identifier")

        # Assert
        assert api_key is None

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_rejects_missing_credential_content(self, mock_client_class, mock_factory):
        """Test get_api_key rejects absent credential content"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock response with None credential_content
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response_body = Mock()
        mock_response_body.credential_content = None
        mock_response.body = mock_response_body

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.return_value = mock_response
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        with pytest.raises(CredentialException) as exc_info:
            client.get_api_key("test_credential_identifier")
        assert exc_info.value.error_code == "InvalidCredentialResponse"

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_raises_client_exception_for_404_status(self, mock_client_class, mock_factory):
        """Test get_api_key raises ClientException for HTTP 404"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock response with 404 status
        mock_response = Mock()
        mock_response.status_code = 404

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.return_value = mock_response
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.get_api_key("test_credential_identifier")
        assert exc_info.value.status_code == 404

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_raises_client_exception_for_4xx_error(self, mock_client_class, mock_factory):
        """Test get_api_key raises ClientException for 4xx errors"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock TeaException with 4xx error
        tea_exception = TeaException(
            {
                "code": "invalid_request",
                "data": {
                    "statusCode": 400,
                    "error": "invalid_request",
                    "error_description": "Invalid credential identifier",
                    "request_id": "req_123",
                },
            }
        )

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.side_effect = tea_exception
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.get_api_key("test_credential_identifier")
        assert exc_info.value.error_code == "invalid_request"
        assert exc_info.value.request_id == "req_123"
        assert exc_info.value.status_code == 400
        assert "Invalid credential identifier" in exc_info.value.error_message
        assert "Invalid credential identifier" not in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_preserves_safe_diagnostics_for_5xx_error(self, mock_client_class, mock_factory):
        """The public error retains diagnostic fields and drops the raw exception."""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock TeaException with 5xx error
        tea_exception = TeaException({"code": "internal_error", "data": {
            "statusCode": 500, "request_id": "req_role_500",
            "error_description": "Backend unavailable, secretAccessKey=example-private-value",
        }})

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.side_effect = tea_exception
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        with pytest.raises(ServerException) as exc_info:
            client.get_api_key("test_credential_identifier")
        failure = exc_info.value
        assert (failure.status_code, failure.error_code, failure.request_id) == (500, "internal_error", "req_role_500")
        assert "Backend unavailable" in failure.error_message
        assert "example-private-value" not in failure.error_message
        assert "Backend unavailable" not in str(failure)
        assert "example-private-value" not in str(failure)
        assert failure.cause is failure.__cause__ is failure.__context__ is None

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_raises_unexpected_exception_for_general_error(self, mock_client_class, mock_factory):
        """Test get_api_key raises IDaaSUnexpectedException for general errors"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock general exception
        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.side_effect = Exception("Network error")
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act & Assert
        with pytest.raises(IDaaSUnexpectedException) as exc_info:
            client.get_api_key("test_credential_identifier")
        assert str(exc_info.value) == "Network error"
        assert exc_info.value.__context__ is None

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_get_api_key_sets_correct_authorization_header(self, mock_client_class, mock_factory):
        """Test get_api_key sets correct authorization header"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()
        mock_provider.get_bearer_token.return_value = "test_bearer_token"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = mock_provider

        # Mock response
        mock_response = Mock()
        mock_response.status_code = 200
        mock_api_key_content = Mock()
        mock_api_key_content.api_key = "test_api_key"
        mock_credential_content = Mock()
        mock_credential_content.api_key_content = mock_api_key_content
        mock_response_body = Mock()
        mock_response_body.credential_content = mock_credential_content
        mock_response.body = mock_response_body

        mock_client_instance = Mock()
        mock_client_instance.obtain_credential_with_options.return_value = mock_response
        mock_client_class.return_value = mock_client_instance

        client = IDaaSPamClient()

        # Act
        client.get_api_key("test_credential_identifier")

        # Assert
        call_args = mock_client_instance.obtain_credential_with_options.call_args
        headers = call_args[0][2]  # Third argument is headers
        expected_auth = f"{HttpConstants.BEARER}{HttpConstants.SPACE}test_bearer_token"
        assert headers.authorization == expected_auth


class TestIDaaSPamClientBuilder:
    """Test suite for IDaaSPamClientBuilder"""

    def test_builder_creation(self):
        """Test builder can be created"""
        builder = IDaaSPamClient.builder()
        assert isinstance(builder, IDaaSPamClient.IDaaSPamClientBuilder)

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_builder_with_developer_api_endpoint(self, mock_client, mock_factory):
        """Test builder with developer API endpoint"""
        # Arrange
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        builder = IDaaSPamClient.builder()
        builder.developer_api_endpoint("test.endpoint.com")
        client = builder.build()

        # Assert
        assert client._developer_api_endpoint == "test.endpoint.com"

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_builder_with_idaas_instance_id(self, mock_client, mock_factory):
        """Test builder with IDaaS instance ID"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        builder = IDaaSPamClient.builder()
        builder.idaas_instance_id("custom_instance_id")
        client = builder.build()

        # Assert
        assert client._idaas_instance_id == "custom_instance_id"

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_builder_with_credential_provider(self, mock_client, mock_factory):
        """Test builder with credential provider"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_provider = Mock()

        # Act
        builder = IDaaSPamClient.builder()
        builder.credential_provider(mock_provider)
        client = builder.build()

        # Assert
        assert client._credential_provider == mock_provider

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_builder_method_chaining(self, mock_client, mock_factory):
        """Test builder supports method chaining"""
        # Arrange
        mock_provider = Mock()

        # Act
        builder = (
            IDaaSPamClient.builder()
            .developer_api_endpoint("test.endpoint.com")
            .idaas_instance_id("test_instance")
            .credential_provider(mock_provider)
        )
        client = builder.build()

        # Assert
        assert client._developer_api_endpoint == "test.endpoint.com"
        assert client._idaas_instance_id == "test_instance"
        assert client._credential_provider == mock_provider

    @patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_builder_build_creates_client_instance(self, mock_client, mock_factory):
        """Test builder build method creates IDaaSPamClient instance"""
        # Arrange
        mock_factory.get_client_config.return_value.developer_api_endpoint = "test.endpoint.com"
        mock_factory.get_client_config.return_value.idaas_instance_id = "test_instance"
        mock_factory.get_idaas_credential_provider_by_scope.return_value = Mock()

        # Act
        builder = IDaaSPamClient.builder()
        client = builder.build()

        # Assert
        assert isinstance(client, IDaaSPamClient)


def _make_oauth_client(mock_client_class):
    """Build an IDaaSPamClient with a mocked Tea Client and a fixed bearer token."""
    mock_provider = Mock()
    mock_provider.get_bearer_token.return_value = "test_bearer_token"
    mock_client_instance = mock_client_class.return_value
    client = IDaaSPamClient("test.endpoint.com", "test_instance", mock_provider)
    return client, mock_client_instance


def _mock_fetch_response(has_token=False, has_session=False):
    response = Mock()
    response.status_code = 200
    body = Mock()
    body.oauth_access_token_content = None
    body.oauth_authorization_session = None
    if has_token:
        token_content = Mock()
        token_content.access_token_value = "at_value"
        token_content.token_type = "Bearer"
        token_content.scope = "scope1"
        body.oauth_access_token_content = token_content
    if has_session:
        session = Mock()
        session.session_id = "sid"
        session.session_uri = "urn:ietf:params:oauth:request_uri:sid"
        session.authorization_url = "https://auth.example.com/authorize"
        session.session_status = "pending"
        body.oauth_authorization_session = session
    response.body = body
    return response


def _mock_session_response(status, **kwargs):
    response = Mock()
    response.status_code = 200
    body = Mock()
    body.session_status = status
    body.authorization_url = kwargs.get("authorization_url")
    body.authentication_token_id = kwargs.get("authentication_token_id")
    body.error_code = kwargs.get("error_code")
    body.error_description = kwargs.get("error_description")
    response.body = body
    return response


class TestFetchOAuthAuthenticationTokenV2:
    """Test suite for fetch_oauth_authentication_token_v2"""

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_m2m_returns_access_token_content(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_token=True
        )

        # Act
        result = client.fetch_oauth_authentication_token_v2(
            "provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M
        )

        # Assert
        assert result.has_oauth_access_token_content() is True
        assert result.has_oauth_authorization_session() is False
        assert result.oauth_access_token_content.access_token_value == "at_value"
        assert result.oauth_access_token_content.token_type == "Bearer"
        assert result.oauth_access_token_content.scope == "scope1"

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_user_federation_unauthorized_returns_session(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )

        # Act
        result = client.fetch_oauth_authentication_token_v2(
            "provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION
        )

        # Assert
        assert result.has_oauth_authorization_session() is True
        assert result.has_oauth_access_token_content() is False
        assert result.oauth_authorization_session.session_status == "pending"
        assert result.oauth_authorization_session.authorization_url == "https://auth.example.com/authorize"

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_user_federation_authorized_returns_token(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_token=True
        )

        # Act
        result = client.fetch_oauth_authentication_token_v2(
            "provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION
        )

        # Assert
        assert result.has_oauth_access_token_content() is True

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_m2m_but_session_returned_raises_client_exception(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.fetch_oauth_authentication_token_v2("provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M)
        assert "authorization_flow_mismatch" in str(exc_info.value)

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_invalid_flow_raises_client_exception(self, mock_client_class):
        # Arrange
        client, _ = _make_oauth_client(mock_client_class)

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.fetch_oauth_authentication_token_v2("provider-1", "bad_flow")
        assert "invalid_authorization_flow" in str(exc_info.value)

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_force_authentication_and_custom_parameters_written_to_request(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_token=True
        )

        # Act
        client.fetch_oauth_authentication_token_v2(
            "provider-1",
            PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
            scope="s1 s2",
            force_authentication=True,
            custom_parameters={"access_type": "offline"},
        )

        # Assert
        call_args = mock_client_instance.fetch_oauth_authentication_token_with_options.call_args
        request = call_args[0][1]
        headers = call_args[0][2]
        assert request.force_authentication is True
        assert request.custom_parameters == {"access_type": "offline"}
        assert request.scope == "s1 s2"
        expected_auth = f"{HttpConstants.BEARER}{HttpConstants.SPACE}test_bearer_token"
        assert headers.authorization == expected_auth

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_raises_client_exception_for_4xx(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.side_effect = TeaException(
            {"code": 400, "data": {"statusCode": 400, "error": "credential_provider_not_enabled", "request_id": "r1"}}
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.fetch_oauth_authentication_token_v2(
                "provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION
            )
        assert "credential_provider_not_enabled" in str(exc_info.value)

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_raises_unexpected_exception_for_general_error(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.side_effect = Exception("Network error")

        # Act & Assert
        with pytest.raises(IDaaSUnexpectedException) as exc_info:
            client.fetch_oauth_authentication_token_v2(
                "provider-1", PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION
            )
        assert "Network error" in str(exc_info.value)


class TestGetOAuthAuthorizationSession:
    """Test suite for get_oauth_authorization_session"""

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_pending_returns_authorization_url(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "pending", authorization_url="https://auth.example.com/authorize"
        )

        # Act
        result = client.get_oauth_authorization_session("urn:sid")

        # Assert
        assert result.session_status == "pending"
        assert result.authorization_url == "https://auth.example.com/authorize"

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_completed_returns_authentication_token_id(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "completed", authentication_token_id="tok-1"
        )

        # Act
        result = client.get_oauth_authorization_session("urn:sid")

        # Assert
        assert result.session_status == "completed"
        assert result.authentication_token_id == "tok-1"

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_failed_returns_error_info(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "failed", error_code="access_denied", error_description="user denied"
        )

        # Act
        result = client.get_oauth_authorization_session("urn:sid")

        # Assert
        assert result.session_status == "failed"
        assert result.error_code == "access_denied"
        assert result.error_description == "user denied"

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_not_found_raises_client_exception(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.side_effect = TeaException(
            {"code": 404, "data": {"statusCode": 404, "error": "oauth_session_not_found", "request_id": "r1"}}
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.get_oauth_authorization_session("urn:missing")
        assert "oauth_session_not_found" in str(exc_info.value)

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_sets_bearer_authorization_header(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "pending"
        )

        # Act
        client.get_oauth_authorization_session("urn:sid")

        # Assert
        call_args = mock_client_instance.get_oauth_authorization_session_with_options.call_args
        headers = call_args[0][2]
        expected_auth = f"{HttpConstants.BEARER}{HttpConstants.SPACE}test_bearer_token"
        assert headers.authorization == expected_auth

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_raises_unexpected_exception_for_general_error(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.get_oauth_authorization_session_with_options.side_effect = Exception("Network error")

        # Act & Assert
        with pytest.raises(IDaaSUnexpectedException) as exc_info:
            client.get_oauth_authorization_session("urn:sid")
        assert "Network error" in str(exc_info.value)


class TestPollOAuthAuthenticationToken:
    """Test suite for poll_oauth_authentication_token"""

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_token_available_returns_without_callback_or_polling(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_token=True
        )
        callback = Mock()

        # Act
        result = client.poll_oauth_authentication_token("provider-1", callback)

        # Assert
        assert result.has_oauth_access_token_content() is True
        callback.assert_not_called()
        mock_client_instance.get_oauth_authorization_session_with_options.assert_not_called()

    @patch("cloud_idaas.pam_client.idaas_pam_client.time")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_authorize_then_poll_until_completed(self, mock_client_class, mock_time):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_time.monotonic.side_effect = [0, 1, 2, 3, 4]
        mock_client_instance.fetch_oauth_authentication_token_with_options.side_effect = [
            _mock_fetch_response(has_session=True),
            _mock_fetch_response(has_token=True),
        ]
        mock_client_instance.get_oauth_authorization_session_with_options.side_effect = [
            _mock_session_response("pending"),
            _mock_session_response("completed", authentication_token_id="tok-1"),
        ]
        callback = Mock()

        # Act
        result = client.poll_oauth_authentication_token("provider-1", callback)

        # Assert
        callback.assert_called_once_with("https://auth.example.com/authorize")
        assert result.has_oauth_access_token_content() is True
        # second fetch must not carry force_authentication (Java-aligned: no options)
        fetch_calls = mock_client_instance.fetch_oauth_authentication_token_with_options.call_args_list
        second_fetch_request = fetch_calls[1][0][1]
        assert second_fetch_request.force_authentication is None

    @patch("cloud_idaas.pam_client.idaas_pam_client.time")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_session_failed_raises_client_exception(self, mock_client_class, mock_time):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_time.monotonic.side_effect = [0, 1, 2]
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "failed", error_code="access_denied", error_description="user denied"
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.poll_oauth_authentication_token("provider-1", Mock())
        assert "user denied" in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.time")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_session_expired_raises_client_exception(self, mock_client_class, mock_time):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_time.monotonic.side_effect = [0, 1, 2]
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "expired"
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.poll_oauth_authentication_token("provider-1", Mock())
        assert "expired" in str(exc_info.value)

    @patch("cloud_idaas.pam_client.idaas_pam_client.time")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_polling_retries_exhausted_raises_timeout(self, mock_client_class, mock_time):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_time.monotonic.side_effect = [0, 1, 2, 3, 4]
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )
        mock_client_instance.get_oauth_authorization_session_with_options.return_value = _mock_session_response(
            "pending"
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.poll_oauth_authentication_token("provider-1", Mock(), max_polling_retries=2)
        assert "timed out" in str(exc_info.value).lower()

    @patch("cloud_idaas.pam_client.idaas_pam_client.time")
    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_hard_timeout_stops_before_retries(self, mock_client_class, mock_time):
        # Arrange: deadline = 0 + 180; first loop check sees 200 >= 180
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_time.monotonic.side_effect = [0, 200]
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )

        # Act & Assert
        with pytest.raises(ClientException) as exc_info:
            client.poll_oauth_authentication_token("provider-1", Mock(), max_polling_retries=60)
        assert "timed out" in str(exc_info.value).lower()
        mock_client_instance.get_oauth_authorization_session_with_options.assert_not_called()

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_callback_exception_propagates(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_session=True
        )
        callback = Mock(side_effect=ValueError("boom"))

        # Act & Assert
        with pytest.raises(ValueError) as exc_info:
            client.poll_oauth_authentication_token("provider-1", callback)
        assert "boom" in str(exc_info.value)


class TestFetchOAuthAuthenticationTokenDeprecation:
    """Test suite for the deprecated fetch_oauth_authentication_token"""

    @patch("cloud_idaas.pam_client._developer_api_client.DeveloperApiClient")
    def test_emits_deprecation_warning_and_returns_token(self, mock_client_class):
        # Arrange
        client, mock_client_instance = _make_oauth_client(mock_client_class)
        mock_client_instance.fetch_oauth_authentication_token_with_options.return_value = _mock_fetch_response(
            has_token=True
        )

        # Act & Assert
        with pytest.warns(DeprecationWarning):
            token = client.fetch_oauth_authentication_token("provider-1")
        assert token == "at_value"


def test_numeric_business_code_preserved_without_http_status():
    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    client = IDaaSPamClient("example.test", "instance", provider)
    upstream = TeaException({"code": 403, "data": {"RequestId": "request-business-code"}})
    with patch.object(client._client, "do_roarequest", side_effect=upstream):
        with pytest.raises(IDaaSUnexpectedException) as caught:
            client.get_api_key("credential")
    error = caught.value
    assert (error.status_code, error.error_code, error.request_id) == (None, "403", "request-business-code")


def test_blank_instance_and_http_fail_before_resolving_provider():
    with patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory") as factory:
        with pytest.raises(ConfigException, match="HTTPS"):
            IDaaSPamClient("http://example.test")
        with pytest.raises(ConfigException, match="InstanceId"):
            IDaaSPamClient("https://example.test", "  ")
        assert not factory.mock_calls


def test_factory_identity_change_fails_initialization():
    factory_path = "cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory"
    with patch(factory_path) as factory:
        factory.get_client_config.side_effect = [
            Mock(developer_api_endpoint="https://example.test", idaas_instance_id="first"),
            Mock(developer_api_endpoint="https://example.test", idaas_instance_id="second"),
        ]
        with pytest.raises(ConfigException, match="identity changed"):
            IDaaSPamClient()


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("fetch_oauth_authentication_token", ("provider",)),
        ("generate_jwt_authentication_token", ("provider", "test-subject", ["audience"])),
        ("obtain_jwt_authentication_token", ("consumer", "token-id")),
        ("obtain_jwt_authentication_token_by_derived_short_token", ("example-short-token",)),
        ("list_authentication_tokens", ("consumer", "provider")),
        ("reinstate_authentication_token", ("example-token",)),
        ("reinstate_authentication_token_by_consumer", ("consumer", "provider")),
        ("revoke_authentication_token", ("example-token",)),
        ("revoke_authentication_token_by_consumer", ("consumer", "provider")),
        ("validate_authentication_token", ("example-token",)),
    ],
)
@pytest.mark.filterwarnings("ignore:fetch_oauth_authentication_token is deprecated:DeprecationWarning")
def test_pam_token_methods_preserve_wire_failure_diagnostics(method, arguments, caplog):
    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    client = IDaaSPamClient("pam.example", "instance", provider)
    response = TestGetApiKey.wire_response(503, {
        "error": "ServiceUnavailable",
        "request_id": "request-token-service",
        "error_description": "PAM temporarily unavailable, jwtValue=example-private",
    })
    with patch.object(DaraCore, "do_action", return_value=response):
        with pytest.raises(ServerException) as caught:
            getattr(client, method)(*arguments)
    error = caught.value
    assert (error.status_code, error.error_code, error.request_id) == (
        503, "ServiceUnavailable", "request-token-service",
    )
    assert "PAM temporarily unavailable" in error.error_message
    assert "jwtValue=<redacted>" in error.error_message
    assert error.cause is error.__cause__ is error.__context__ is None
    assert "example-private" not in str(error) + caplog.text
    assert "request-token-service" in caplog.text


def test_authorization_poll_preserves_failure_diagnostics_from_session():
    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    client = IDaaSPamClient("pam.example", "instance", provider)
    response = TestGetApiKey.wire_response(200, {
        "sessionStatus": "failed",
        "errorCode": "consent_denied",
        "errorDescription": "Consent denied, accessTokenValue=example-private",
    })
    response.headers["X-Request-Id"] = "request-session-failed"
    with patch("cloud_idaas.pam_client.idaas_pam_client.time.sleep"):
        with patch.object(DaraCore, "do_action", return_value=response):
            with pytest.raises(ClientException) as caught:
                client._poll_until_completed("session", 1)
    error = caught.value
    assert (error.error_code, error.request_id) == ("consent_denied", "request-session-failed")
    assert error.error_message == "Consent denied, accessTokenValue=<redacted>"


def test_pam_preserves_upstream_token_provider_diagnostics():
    from cloud_idaas.core import CacheException

    source = Mock()
    source.get_bearer_token.side_effect = CacheException(cause=ClientException(
        "InvalidGrant", "Authorization expired, refreshToken=example-private", "request-token-provider", 400,
    ))
    client = IDaaSPamClient("pam.example", "instance", source)
    with patch.object(DaraCore, "do_action") as send:
        with pytest.raises(ClientException) as caught:
            client.get_api_key("credential")
    send.assert_not_called()
    error = caught.value
    assert (error.status_code, error.error_code, error.request_id) == (400, "InvalidGrant", "request-token-provider")
    assert error.error_message == "Authorization expired, refreshToken=<redacted>"
    assert error.cause is error.__cause__ is error.__context__ is None


def test_pam_client_wire_user_agent_strips_official_prefix_and_puts_pam_first():
    from cloud_idaas.core import HttpConfiguration, UserAgentConfig

    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    http_config = HttpConfiguration.from_dict(
        {"userAgentHostname": "pam-worker", "userAgentApplicationName": "pam-app"}
    )
    client = IDaaSPamClient("pam.example", "instance", provider, http_configuration=http_config)
    captured_requests = []

    def fake_do_action(request, runtime):
        captured_requests.append(request)
        return TestGetApiKey.wire_response(
            200,
            {"credentialContent": {"apiKeyContent": {"apiKey": "synthetic-key"}}},
        )

    with patch.object(DaraCore, "do_action", side_effect=fake_do_action):
        assert client.get_api_key("credential") == "synthetic-key"

    assert len(captured_requests) == 1
    headers = captured_requests[0].headers
    ua_keys = [key for key in headers if key.lower() == "user-agent"]
    assert len(ua_keys) == 1
    ua = headers[ua_keys[0]]
    pam_component = "/".join(UserAgentConfig.component("idaas-python-pam-client-sdk", "cloud-idaas-pam-client"))
    core_component = "/".join(UserAgentConfig.component("idaas-python-core-sdk", "cloud-idaas-core"))
    assert ua.startswith(f"{pam_component} {core_component} Python/")
    assert "OS(" in ua
    assert "hostname/pam-worker" in ua and "app/pam-app" in ua
    assert "AlibabaCloud" not in ua
    assert "TeaDSL" not in ua


def test_pam_client_inherits_factory_http_config_and_supports_builder_and_override():
    from cloud_idaas.core import HttpConfiguration

    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    factory_http = HttpConfiguration.from_dict({"userAgent": "factory-pam/1.0"})

    with patch("cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory") as mock_factory:
        mock_factory.get_client_config.return_value = SimpleNamespace(
            developer_api_endpoint="pam.example",
            idaas_instance_id="instance",
            client_id="client",
            token_endpoint="https://example.test/oauth2/token",
            http_configuration=factory_http,
        )
        mock_factory.get_idaas_credential_provider_by_scope.return_value = provider
        inherited_client = IDaaSPamClient()

    captured = []

    def fake_do_action(request, runtime):
        captured.append(request)
        return TestGetApiKey.wire_response(
            200,
            {"credentialContent": {"apiKeyContent": {"apiKey": "synthetic-key"}}},
        )

    with patch.object(DaraCore, "do_action", side_effect=fake_do_action):
        inherited_client.get_api_key("credential")
    assert captured[-1].headers["user-agent"] == "factory-pam/1.0"

    bad_config = HttpConfiguration.from_dict({"userAgent": "bad\r\noverride", "userAgentHostname": "bad\r\nhost"})
    built_client = (
        IDaaSPamClient.builder()
        .developer_api_endpoint("pam.example")
        .idaas_instance_id("instance")
        .credential_provider(provider)
        .http_configuration(bad_config)
        .build()
    )
    with patch.object(DaraCore, "do_action", side_effect=fake_do_action):
        built_client.get_api_key("credential")
    fallback_ua = captured[-1].headers["user-agent"]
    assert fallback_ua.startswith("idaas-python-pam-client-sdk/")
    assert "hostname/badhost" in fallback_ua
    assert "\r" not in fallback_ua and "\n" not in fallback_ua


def test_developer_api_client_normalizes_invalid_and_duplicate_explicit_user_agent():
    from alibabacloud_tea_openapi.models import OpenApiRequest
    from darabonba.runtime import RuntimeOptions

    provider = Mock()
    provider.get_bearer_token.return_value = "example-bearer"
    client = IDaaSPamClient("pam.example", "instance", provider)
    captured = []

    def fake_do_action(request, runtime):
        captured.append(request)
        return TestGetApiKey.wire_response(
            200,
            {"credentialContent": {"apiKeyContent": {"apiKey": "synthetic-key"}}},
        )

    req = OpenApiRequest(headers={"User-Agent": "bad\r\nHeader: x", "user-agent": "explicit/2.0"})
    with patch.object(DaraCore, "do_action", side_effect=fake_do_action):
        client._client.do_roarequest(
            "GetApiKey", "2022-02-25", "HTTPS", "GET", "Anonymous", "/test", "json", req, RuntimeOptions()
        )
    assert captured[-1].headers["user-agent"] == "explicit/2.0"

    invalid_req = OpenApiRequest(headers={"User-Agent": "bad\r\nHeader: x"})
    with patch.object(DaraCore, "do_action", side_effect=fake_do_action):
        client._client.do_roarequest(
            "GetApiKey", "2022-02-25", "HTTPS", "GET", "Anonymous", "/test", "json", invalid_req, RuntimeOptions()
        )
    assert captured[-1].headers["user-agent"].startswith("idaas-python-pam-client-sdk/")
    assert "AlibabaCloud" not in captured[-1].headers["user-agent"]


def test_explicit_endpoint_with_default_provider_inherits_http_privacy_settings():
    from cloud_idaas.core import HttpConfiguration

    http = HttpConfiguration()
    http.user_agent_hostname_enabled = False
    http.user_agent = "configured-pam/1"
    identity = SimpleNamespace(
        http_configuration=http,
        developer_api_endpoint="pam.example",
        idaas_instance_id="instance",
        client_id="app",
        token_endpoint="https://token.example",
    )
    factory = "cloud_idaas.pam_client.idaas_pam_client.IDaaSCredentialProviderFactory"
    with patch(factory + ".get_client_config", return_value=identity), patch(
        factory + ".get_idaas_credential_provider_by_scope", return_value=Mock()
    ):
        client = IDaaSPamClient("pam.example", "instance")
    assert client._client._global_parameters.headers["user-agent"] == "configured-pam/1"


def test_developer_api_client_keeps_last_valid_override():
    from alibabacloud_tea_openapi.models import OpenApiRequest

    from cloud_idaas.pam_client._developer_api_client import DeveloperApiClient

    request = OpenApiRequest(headers={"User-Agent": "keep/1", "user-agent": "bad\r\n"})
    DeveloperApiClient._normalize_request_user_agent(request)
    assert request.headers == {"user-agent": "keep/1"}
