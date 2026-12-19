"""Preserve HTTP error metadata before the Tea client parses the response."""

from collections.abc import Mapping
from json import JSONDecodeError
from types import FunctionType

from cloud_idaas.core import ClientException, CredentialException

from ._diagnostics import _retry_metadata, request_id

_OBTAIN_STS_ACTION = "ObtainCloudAccountRoleAccessCredential"
# Gateway diagnostics (traceId, requestId, etc.) do not constitute PAM business data.
_PAYLOAD_FIELDS = (
    "cloudAccountRoleAccessCredential", "credentialContent", "oauthAccessTokenContent",
    "oauthAuthorizationSession", "jwtContent", "authenticationTokenId", "sessionId",
    "sessionStatus", "entities", "totalCount", "active",
)


class _MissingStsResponse(CredentialException):
    """The HTTP response lacked a STS credential body."""

    def __init__(self, status, headers, request_id=None):
        super().__init__(
            "InvalidCredentialResponse",
            "Missing cloud account role credential",
            request_id=request_id,
        )
        self.status_code = status
        self.headers = headers


class _ResponseError(CredentialException):
    def __init__(self, status, headers, error=None):
        self.status_code = status
        self.headers = headers
        source = getattr(error, "inner_exception", None) or error
        parsed = status >= 400 and getattr(source, "status_code", None) == status
        self.data = getattr(source, "data", None) if parsed else None
        request_id = getattr(source, "request_id", None) if parsed else None
        # The parse exception may contain the entire response body.
        if 200 <= status < 300:
            code = "InvalidCredentialResponse"
            message = f"Upstream returned an invalid response (HTTP {status})"
        elif 300 <= status < 400:
            code = f"HTTP_{status}"
            message = f"Upstream returned an unexpected redirect (HTTP {status})"
        else:
            code = getattr(source, "code", None) if parsed else None
            if not code or code == "None":
                code = f"HTTP_{status}"
            message = f"Upstream returned HTTP {status} without a structured error response"
        super().__init__(code, message, request_id=request_id)
        if parsed:
            self.error_message = getattr(source, "message", None) or message


class _NoRedirectSession:
    """Send through the vendor pool without replaying authenticated requests."""

    def __init__(self, session):
        self._session = session

    def send(self, request, **options):
        options["allow_redirects"] = False
        return self._session.send(request, **options)


def _with_core(function, core):
    namespace = {**function.__globals__, "DaraCore": core}
    vendor_agent = namespace.get("_UserAgent")
    if vendor_agent is not None:
        # Tea 0.4.9 wraps the merged header again after signing. Keep the signed
        # value and leave credential handling and other Tea clients untouched.
        class RequestUserAgent(vendor_agent):
            @staticmethod
            def apply_user_agent_for_auth_type_with_snapshot(*args, **kwargs) -> None:
                """Keep the User-Agent selected before signing."""

        namespace["_UserAgent"] = RequestUserAgent
    return FunctionType(
        function.__code__, namespace,
        function.__name__, function.__defaults__, function.__closure__,
    )


def call_with_error_metadata(method, action, *args):
    """Run the vendor method with a request-local view of its transport."""
    function = method.__func__
    vendor_core = function.__globals__["DaraCore"]
    response_status = None
    response_headers = None
    response_hint = None
    response_body_absent = False

    class RequestCore(vendor_core):
        @staticmethod
        def _get_session(*args, **kwargs):
            return _NoRedirectSession(vendor_core._get_session(*args, **kwargs))

    dispatch = vendor_core.do_action
    if isinstance(dispatch, FunctionType) and dispatch.__globals__.get("DaraCore") is vendor_core:
        dispatch = _with_core(dispatch, RequestCore)

    class ResponseAwareCore(vendor_core):
        @staticmethod
        def do_action(request, runtime):
            nonlocal response_status, response_headers, response_hint, response_body_absent
            response_status = response_headers = None
            response_hint = None
            response_body_absent = False
            # A false value would make Darabonba fall back to its DEBUG environment setting.
            response = dispatch(request, {**(runtime or {}), "debug": "off"})
            response_status = response.status_code
            response_headers = response.headers
            if _retry_metadata is not None:
                raw = getattr(getattr(response, "response", None), "raw", None)
                original_headers = getattr(raw, "headers", None)
                response_hint = _retry_metadata.retry_hint(
                    response_status, original_headers if isinstance(original_headers, Mapping) else response_headers,
                    "pam", allow_any_status=True,
                )
            response_body_absent = getattr(response, "body", None) is None
            return response

    # Tea has no per-client transport hook for these methods. Rebind only this
    # invocation, leaving signing, retry options and other clients untouched.
    invoke = _with_core(function, ResponseAwareCore)
    try:
        response = invoke(method.__self__, action, *args)
    except Exception as error:
        if response_status is None or not 200 <= response_status < 600:
            raise
        source = getattr(error, "inner_exception", None) or error
        parse_error = source if isinstance(source, JSONDecodeError) else getattr(source, "__context__", None)
        empty_json = isinstance(parse_error, JSONDecodeError) and not parse_error.doc.strip()
        if action == _OBTAIN_STS_ACTION and response_status == 200 and (response_body_absent or empty_json):
            failure = _MissingStsResponse(response_status, response_headers)
        else:
            failure = _ResponseError(response_status, response_headers, error)
            if _retry_metadata is not None:
                _retry_metadata.attach_retry_hint(failure, response_hint)
                failure._retry_hint_sampled = True
    else:
        if response_status is not None and 300 <= response_status < 400:
            raise _ResponseError(response_status, response_headers)
        if response_status is not None and 200 <= response_status < 300:
            body = response.get("body")
            if (
                response_status == 200
                and isinstance(body, Mapping)
                and body.get("code") in (401, "401")
                and not any(body.get(field) not in (None, "", {}) for field in _PAYLOAD_FIELDS)
            ):
                raise ClientException("401", "PAM authentication failed", request_id(body, response_headers), 401)
            if body is not None and not isinstance(body, Mapping):
                raise _ResponseError(response_status, response_headers)
        return response
    raise failure
