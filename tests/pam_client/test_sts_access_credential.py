"""STS 原始字段保留及并发隔离。"""

import concurrent.futures
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from darabonba.core import DaraCore
from darabonba.response import DaraResponse

from cloud_idaas.core import ClientException, CredentialException, IDaaSUnexpectedException, ServerException
from cloud_idaas.pam_client import IDaaSPamClient


class Provider:
    def get_bearer_token(self):
        return "offline-bearer"


def sts_response(value):
    response = DaraResponse()
    response.status_code = 200
    response.headers = {"content-type": "application/json"}
    response.body = io.BytesIO(json.dumps({"cloudAccountRoleAccessCredential": value}).encode())
    return response


def error_response(status, body):
    response = DaraResponse()
    response.status_code = status
    response.headers = {"content-type": "application/json"}
    response.body = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    return response


def test_sts_retry_hint_survives_the_tea_error_projection(monkeypatch):
    _retry_hint = pytest.importorskip("cloud_idaas.core.http._retry_hint")

    monkeypatch.setattr(_retry_hint.time, "monotonic", lambda: 100.0)
    response = error_response(503, b"not a JSON response")
    response.headers["Retry-After"] = "120"
    client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
    with patch.object(DaraCore, "do_action", return_value=response) as transport:
        with pytest.raises(ServerException) as caught:
            client.obtain_access_credential("role-a")
    transport.assert_called_once()
    assert caught.value.status_code == 503
    assert caught.value._retry_hint.not_before == 220


def test_sts_uses_unfolded_retry_headers_only_once():
    from urllib3._collections import HTTPHeaderDict

    retry_metadata = pytest.importorskip("cloud_idaas.core.http._retry_hint")
    original_headers = HTTPHeaderDict([("Retry-After", "1"), ("Retry-After", "2")])
    response = error_response(503, b"not a JSON response")
    response.headers = dict(original_headers)
    response.response = SimpleNamespace(raw=SimpleNamespace(headers=original_headers))
    client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
    with (
        patch.object(DaraCore, "do_action", return_value=response),
        patch.object(retry_metadata, "retry_hint", wraps=retry_metadata.retry_hint) as parse,
        pytest.raises(ServerException) as caught,
    ):
        client.obtain_access_credential("role-a")
    assert caught.value.status_code == 503
    assert not hasattr(caught.value, "_retry_hint")
    parse.assert_called_once_with(503, original_headers, "pam", allow_any_status=True)
    assert parse.call_args.args[1] is original_headers


@pytest.mark.parametrize("token", [None, "", " \t "])
def test_new_sts_method_rejects_missing_token_before_transport(token, monkeypatch):
    monkeypatch.setattr(Provider, "get_bearer_token", lambda _: token)
    with patch.object(DaraCore, "do_action") as transport:
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(IDaaSUnexpectedException, match="did not return a bearer token"):
            client.obtain_access_credential("role-a")
    transport.assert_not_called()


@pytest.mark.parametrize(
    "body, headers",
    [
        (b"", {"x-acs-request-id": "req-sts-missing"}),
        (b" \t\r\n", {"x-acs-request-id": "req-sts-missing"}),
        (None, {"x-acs-request-id": "req-sts-missing"}),
        ({}, {"x-acs-request-id": "req-sts-missing"}),
        ({"cloudAccountRoleAccessCredential": None, "RequestId": "req-sts-missing"}, {}),
        ({"cloudAccountRoleAccessCredential": {}, "RequestId": "req-sts-missing"}, {}),
    ],
)
def test_legacy_sts_method_reports_missing_body_and_response_metadata(body, headers):
    response = error_response(200, body)
    response.headers.update(headers)
    with patch.object(DaraCore, "do_action", return_value=response) as transport:
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(IDaaSUnexpectedException, match="Invalid cloud role credential response") as caught:
            client.obtain_cloud_account_role_access_credential("role-a")
    transport.assert_called_once()
    assert (caught.value.status_code, caught.value.request_id) == (200, "req-sts-missing")
    assert caught.value.__cause__ is caught.value.__context__ is None


def test_legacy_sts_method_distinguishes_malformed_json_from_a_missing_body():
    response = error_response(200, b"invalid-json")
    response.headers["x-acs-request-id"] = "req-sts-malformed"
    with patch.object(DaraCore, "do_action", return_value=response):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(CredentialException) as caught:
            client.obtain_cloud_account_role_access_credential("role-a")
    assert (caught.value.status_code, caught.value.request_id) == (200, "req-sts-malformed")


@pytest.mark.parametrize("status, exception", [(401, ClientException), (503, ServerException)])
@pytest.mark.parametrize("entry", ["sts", "api_key"])
@pytest.mark.parametrize(
    "request_id",
    [
        "req_synthetic-123",
        "req-synthetic_123",
        "01234567-89ab-cdef-0123-456789abcdef",
        "0123456789abcdef0123456789abcdef",
    ],
)
def test_official_service_errors_keep_safe_classification_and_id(status, exception, entry, request_id, caplog):
    secret = "synthetic-private-response-secret"
    payload = {
        "Code": "InvalidCredential.AccessDenied",
        "Message": "api_key=" + secret,
        "error_description": "api_key=" + secret,
        "RequestId": request_id,
    }
    with patch.object(DaraCore, "do_action", side_effect=lambda *args: error_response(status, payload)):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(exception) as failure:
            if entry == "sts":
                client.obtain_access_credential("role-a")
            else:
                client.get_api_key("key-a")
    error = failure.value
    assert error.error_code == "InvalidCredential.AccessDenied"
    assert error.request_id == request_id
    assert "<redacted>" in error.error_message
    assert secret not in str(error) + repr(error) + caplog.text
    assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize("status, exception", [(401, ClientException), (503, ServerException)])
@pytest.mark.parametrize(
    "code, request_id",
    [
        ({"secret": "synthetic-private-secret"}, ["synthetic-private-secret"]),
        ("api_key=synthetic-private-secret", "access_token=synthetic-access-token"),
        ("ＡccessDenied", "请求标识"),
        ("A" * 129, "req_" + "x" * 125),
        (None, None),
    ],
)
def test_official_service_errors_reject_malformed_classification_and_ids(status, exception, code, request_id):
    payload = {"Code": code, "RequestId": request_id, "Message": {"nested": "synthetic-private-secret"}}
    with patch.object(DaraCore, "do_action", side_effect=lambda *args: error_response(status, payload)):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(exception) as failure:
            client.obtain_access_credential("role-a")
    error = failure.value
    assert error.status_code == status
    assert error.error_code
    assert error.request_id is None or "synthetic" not in error.request_id
    assert "synthetic-private-secret" not in str(error) + repr(error)
    assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize("body", [b"\xffsynthetic-private-secret", ["synthetic-private-secret"], None])
def test_official_malformed_service_response_drops_parse_and_decode_error_context(body, caplog):
    with patch.object(DaraCore, "do_action", side_effect=lambda *args: error_response(401, body)):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises((IDaaSUnexpectedException, ClientException)) as failure:
            client.obtain_access_credential("role-a")
    error = failure.value
    assert "synthetic-private-secret" not in str(error) + repr(error) + caplog.text
    assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize(
    "value",
    [
        {"awsStsToken": {}},
        {"alibabaCloudStsToken": {"accessKeyId": "offline-id"}},
        {"tencentCloudStsToken": {"tmpSecretId": "offline-id", "expiredTime": 4070908800}},
        {
            "accessCredentialExpiresAt": 4070908800,
            "tencentCloudStsToken": {
                "tmpSecretId": "offline-id",
                "tmpSecretKey": "offline-secret",
                "token": "offline-token",
                "expiredTime": 4070908800,
                "expiration": "2099-01-01T01:00:00+01:00",
                "futureOptionalField": "preserved",
            },
        },
    ],
)
def test_official_generated_transport_preserves_optional_omissions_and_raw_fields(value):
    with patch.object(DaraCore, "do_action", return_value=sts_response(value)) as transport:
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        assert client.obtain_access_credential("role-a") == value
    assert transport.call_count == 1
    assert getattr(client._sts_local, "value", None) is None


@pytest.mark.parametrize("expiry", [0, -1, True, "4070908800", 4070908800.0, None, 946684800])
@pytest.mark.parametrize("location", ["outer", "tencent"])
def test_official_generated_transport_rejects_explicit_bad_unix_deadline(expiry, location, caplog):
    value = {"tencentCloudStsToken": {"token": "offline-private-token"}}
    if location == "outer":
        value["accessCredentialExpiresAt"] = expiry
    else:
        value["tencentCloudStsToken"]["expiredTime"] = expiry
    with patch.object(DaraCore, "do_action", return_value=sts_response(value)):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(CredentialException) as failure:
            client.obtain_access_credential("role-a")
    assert failure.value.__cause__ is None
    assert failure.value.__context__ is None
    assert "offline-private-token" not in str(failure.value) + caplog.text
    assert "offline-bearer" not in str(failure.value) + caplog.text
    assert getattr(client._sts_local, "value", None) is None


@pytest.mark.parametrize("cloud", ["alibabaCloudStsToken", "awsStsToken", "tencentCloudStsToken"])
@pytest.mark.parametrize("expiry", ["", "invalid", "2099-01-01T00:00:00", "2000-01-01T00:00:00Z", 7, None])
def test_official_generated_transport_rejects_invalid_or_expired_iso_deadline(cloud, expiry):
    value = {"accessCredentialExpiresAt": 4070908800, cloud: {"expiration": expiry}}
    with patch.object(DaraCore, "do_action", return_value=sts_response(value)):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(CredentialException):
            client.obtain_access_credential("role-a")
    assert getattr(client._sts_local, "value", None) is None


def test_failed_transport_call_clears_capture_before_next_valid_call():
    invalid = {"awsStsToken": {"expiration": "2000-01-01T00:00:00Z"}}
    valid = {"awsStsToken": {}}
    with patch.object(DaraCore, "do_action", side_effect=[sts_response(invalid), sts_response(valid)]):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(CredentialException):
            client.obtain_access_credential("role-a")
        assert getattr(client._sts_local, "value", None) is None
        assert client.obtain_access_credential("role-b") == valid
        assert getattr(client._sts_local, "value", None) is None


def test_concurrent_sts_calls_keep_each_response_and_clear_thread_local():
    barrier = threading.Barrier(2)

    def send(request, runtime=None):
        role = request.query["cloudAccountRoleExternalId"]
        barrier.wait(timeout=5)
        response = DaraResponse()
        response.status_code = 200
        response.headers = {"content-type": "application/json"}
        response.body = io.BytesIO(
            json.dumps(
                {
                    "cloudAccountRoleAccessCredential": {
                        "accessCredentialExpiresAt": 2051222400,
                        "awsStsToken": {
                            "accessKeyId": role,
                            "secretAccessKey": "offline-secret",
                            "sessionToken": "offline-token",
                            "expiration": "2035-01-01T00:00:00Z",
                        },
                    }
                }
            ).encode()
        )
        return response

    with patch.object(DaraCore, "do_action", side_effect=send):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())

        def call(role):
            value = client.obtain_access_credential(role)
            return value["awsStsToken"]["accessKeyId"], getattr(client._sts_local, "value", None)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(call, role) for role in ("role-a", "role-b")]
            assert [f.result(timeout=10) for f in futures] == [("role-a", None), ("role-b", None)]


def test_sts_invalid_field_has_no_raw_response_in_exception_context():
    def send(request, runtime=None):
        response = DaraResponse()
        response.status_code = 200
        response.headers = {"content-type": "application/json"}
        response.body = io.BytesIO(
            json.dumps(
                {
                    "cloudAccountRoleAccessCredential": {
                        "awsStsToken": {
                            "accessKeyId": 7,
                            "secretAccessKey": "offline-secret",
                            "sessionToken": "offline-token",
                        },
                    }
                }
            ).encode()
        )
        return response

    with patch.object(DaraCore, "do_action", side_effect=send):
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        with pytest.raises(CredentialException) as captured:
            client.obtain_access_credential("role-a")
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert "offline-secret" not in str(captured.value)
    assert "offline-token" not in str(captured.value)
    assert getattr(client._sts_local, "value", None) is None


@pytest.mark.parametrize(
    "status,body,expected,trace",
    [
        (200, {"code": "401", "message": "untrusted detail"}, "401", "reqdaily_gateway"),
        (200, {"code": 401, "traceId": "gateway", "metadata": {"status": "failed"}}, "401", "reqdaily_gateway"),
        (500, {"Code": "gcp_oauth_Error", "Message": "INTERNAL_SENTINEL"}, "gcp_oauth_Error", "reqdaily_gateway"),
        (400, {"error_code": "Throttling.Api", "Code": "ignored"}, "Throttling.Api", "reqdaily_gateway"),
        (500, {"code": "InvalidParameter.OverLimit", "requestId": "reqpre_body"}, "InvalidParameter.OverLimit",
         "reqpre_body"),
        (503, b"invalid JSON", "HTTP_503", "reqdaily_gateway"),
    ],
)
def test_pam_gateway_diagnostics_never_replay(status, body, expected, trace, caplog):
    response = error_response(status, body)
    response.headers["X-IDaaS-Request-Id"] = "reqdaily_gateway"
    client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
    with patch.object(DaraCore, "do_action", return_value=response) as transport:
        with pytest.raises(ClientException if status < 500 else ServerException) as caught:
            client.obtain_access_credential("role-a")
    transport.assert_called_once()
    assert caught.value.status_code == (401 if status == 200 else status)
    assert (caught.value.error_code, caught.value.request_id) == (expected, trace)
    assert "untrusted detail" not in caplog.text
    assert "INTERNAL_SENTINEL" not in f"{caught.value!r} {caught.value} {caplog.text}"
    if expected == "gcp_oauth_Error":
        assert caught.value.error_message == "INTERNAL_SENTINEL"


def test_pam_pop_code_with_real_business_data_is_not_an_auth_failure():
    value = {"accessCredentialExpiresAt": 4070908800, "awsStsToken": {"futureOptionalField": "preserved"}}
    response = error_response(200, {"code": 401, "traceId": "gateway", "cloudAccountRoleAccessCredential": value})
    with patch.object(DaraCore, "do_action", return_value=response) as transport:
        client = IDaaSPamClient("https://pam.validation.invalid", "idaas-offline", Provider())
        assert client.obtain_access_credential("role-a") == value
    transport.assert_called_once()
