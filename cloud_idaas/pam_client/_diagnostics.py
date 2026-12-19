"""Build public PAM errors from diagnostic fields, never from the raw exception."""

import logging
import re
from collections.abc import Mapping

from cloud_idaas.core import (
    CacheException,
    ClientException,
    CredentialException,
    IDaaSUnexpectedException,
    ServerException,
)
from cloud_idaas.core.util import sanitize_diagnostic

try:
    import cloud_idaas.core.http._retry_hint as _retry_metadata
except ModuleNotFoundError as error:
    if error.name != "cloud_idaas.core.http._retry_hint":
        raise
    _retry_metadata = None


logger = logging.getLogger(__name__)

_SENSITIVE_ALIAS_VALUE = re.compile(
    r"""(?<![\w-])(["']?(?:secret[_-]?access[_-]?key|tmp[_-]?secret[_-]?(?:key|id)|"""
    r"""jwt[_-]?value|derived[_-]?short[_-]?token|access[_-]?token[_-]?value)["']?\s*[:=]\s*)"""
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s"'，。；、,;&}\]]+)""",
    re.IGNORECASE,
)


def safe_message(value, secrets=()):
    if type(value) is not str:
        return None
    return sanitize_diagnostic(_SENSITIVE_ALIAS_VALUE.sub(r"\g<1><redacted>", value), secrets)


def _identifier(value, secrets):
    value = str(value) if isinstance(value, str) or type(value) is int else value
    safe = safe_message(value, secrets)
    return (
        value
        if safe == value
        and isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value)
        and value != "None"
        and not value.startswith(("[", "{"))
        else None
    )


def _request_id(data, headers, secrets=()):
    values = {key.lower(): value for key, value in headers.items()} if isinstance(headers, Mapping) else {}
    for value in (
        data.get("request_id"),
        data.get("RequestId"),
        data.get("requestId"),
        data.get("requestid"),
        data.get("RequestID"),
        values.get("x-idaas-request-id"),
        values.get("x-acs-request-id"),
        values.get("x-acs-requestid"),
        values.get("x-request-id"),
        values.get("x-ca-request-id"),
        values.get("request-id"),
    ):
        if result := _identifier(value, secrets):
            return result
    return None


def error_code(value, secrets=()):
    """Keep only protocol identifiers and three-digit error statuses."""
    code = _identifier(value, secrets)
    return code if code and re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9._:-]{0,127}|[3-5][0-9]{2})", code) else None


def request_id(data, headers):
    return _request_id(data if isinstance(data, Mapping) else {}, headers)


def public_error(error, operation, headers=None, request=None, response=None):
    failure = _project_public_error(error, operation, headers, request, response)
    if _retry_metadata is None:
        return failure
    source = error
    retry_headers = []
    for _ in range(5):
        _retry_metadata.copy_retry_metadata(source, failure)
        if getattr(source, "_retry_hint_sampled", False) is True:
            return failure
        retry_headers.append(getattr(source, "headers", None))
        inner = source.cause if isinstance(source, CacheException) else getattr(source, "inner_exception", None)
        if not isinstance(inner, Exception) or inner is source:
            break
        source = inner
    retry_headers.append(getattr(response, "headers", None))
    for candidate in retry_headers:
        if getattr(failure, "_retry_hint", None) is not None:
            break
        _retry_metadata.attach_retry_hint(
            failure, _retry_metadata.retry_hint(failure.status_code, candidate, "pam", allow_any_status=True)
        )
    return failure


def _project_public_error(error, operation, headers=None, request=None, response=None):
    original = error
    for _ in range(4):
        inner = error.cause if isinstance(error, CacheException) else getattr(error, "inner_exception", None)
        if not isinstance(inner, Exception) or inner is error:
            break
        error = inner
    authorization = getattr(headers, "authorization", None)
    token = authorization.partition(" ")[2] if isinstance(authorization, str) else None
    secrets = tuple(
        value
        for value in (token, getattr(request, "token", None), getattr(request, "derived_short_token", None))
        if isinstance(value, str) and value
    )
    payload = getattr(error, "data", None)
    data = payload if isinstance(payload, Mapping) else {}
    response_body = getattr(response, "body", None)
    if not data and callable(getattr(response_body, "to_map", None)):
        mapped_body = response_body.to_map()
        data = mapped_body if isinstance(mapped_body, Mapping) else {}
    status = next(
        (
            value
            for value in (
                getattr(error, "status_code", None),
                getattr(error, "statusCode", None),
                data.get("statusCode"),
                getattr(response, "status_code", None),
            )
            if type(value) is int and 100 <= value <= 599
        ),
        None,
    )
    code = error_code(
        data.get("error")
        or data.get("error_code")
        or data.get("Code")
        or data.get("code")
        or data.get("errorCode")
        or getattr(error, "error_code", None)
        or getattr(error, "code", None)
        or getattr(original, "error_code", None),
        secrets,
    )
    trace_id = _request_id(data, getattr(error, "headers", None), secrets) or _identifier(
        getattr(error, "request_id", None),
        secrets,
    )
    trace_id = trace_id or _request_id(data, getattr(response, "headers", None), secrets)
    message = safe_message(
        data.get("error_description")
        or data.get("Message")
        or data.get("message")
        or data.get("errorDescription")
        or getattr(error, "error_message", None)
        or getattr(error, "message", None)
        or (error.args[0] if type(error) in (Exception, ValueError, RuntimeError) and error.args else None),
        secrets,
    )
    if message:
        message = message.strip()[:1024]
    if not message:
        suffix = f" (HTTP {status})" if status is not None else ""
        message = f"PAM request failed while {operation}{suffix}"
    if (status is not None and status >= 500) or isinstance(error, ServerException):
        return ServerException(code or "PamServerError", message, trace_id, status)
    if (status is not None and status >= 400) or isinstance(error, ClientException):
        return ClientException(code or "PamClientError", message, trace_id, status)
    if isinstance(error, CredentialException):
        failure = CredentialException(code or "InvalidCredentialResponse", message, request_id=trace_id)
        failure.status_code = status
        return failure
    failure = IDaaSUnexpectedException(message, code or "PamRequestFailed")
    failure.request_id, failure.status_code = trace_id, status
    return failure


def log_failure(operation, failure):
    logger.error(
        "PAM error while %s (HTTP %s, code %s, request ID %s)",
        operation,
        getattr(failure, "status_code", None),
        failure.error_code,
        failure.request_id,
    )
