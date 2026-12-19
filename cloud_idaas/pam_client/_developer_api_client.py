import logging
from copy import copy

from alibabacloud_eiam_developerapi20220225.client import Client

from cloud_idaas.core import CredentialException, UserAgentConfig

from ._diagnostics import request_id
from ._tea_response import call_with_error_metadata

logger = logging.getLogger(__name__)


class DeveloperApiClient(Client):
    def do_roarequest(self, action, version, protocol, method, auth_type, pathname, body_type, request, runtime):
        request = copy(request)
        self._normalize_request_user_agent(request)
        if runtime.extends_parameters is not None:
            runtime = copy(runtime)
            runtime.extends_parameters = copy(runtime.extends_parameters)
            self._normalize_request_user_agent(runtime.extends_parameters)
        response = call_with_error_metadata(
            super().do_roarequest,
            action, version, protocol, method, auth_type, pathname, body_type, request, runtime
        )
        if action == "ObtainCredential" and response.get("statusCode") == 200:
            body = response.get("body")
            self._validate_credential_body(body, request_id(body, response.get("headers")))
        return response

    @staticmethod
    def _normalize_request_user_agent(request) -> None:
        headers = getattr(request, "headers", None)
        if not isinstance(headers, dict):
            return
        ua_keys = [key for key in headers if isinstance(key, str) and key.lower() == "user-agent"]
        if not ua_keys:
            return
        headers = request.headers = headers.copy()
        if len(ua_keys) > 1:
            logger.warning("Multiple User-Agent headers provided; normalizing to a single User-Agent header")
        last_valid = None
        for key in ua_keys:
            value = headers.pop(key)
            normalized = UserAgentConfig.normalize_user_agent_override(value)
            if normalized is not None:
                last_valid = normalized
            elif value is not None:
                logger.warning("Invalid explicit User-Agent header; falling back to default User-Agent")
        if last_valid is not None:
            headers["user-agent"] = last_valid

    @staticmethod
    def _validate_credential_body(body, trace_id=None):
        # The generated model discards the distinction between an absent field and explicit null.
        content = body.get("credentialContent") if isinstance(body, dict) else None
        if isinstance(content, dict):
            if "apiKeyContent" in content:
                api_key_content = content["apiKeyContent"]
                if api_key_content is None:
                    return
                api_key = api_key_content.get("apiKey") if isinstance(api_key_content, dict) else None
                if isinstance(api_key, str) and api_key.strip():
                    return
            else:
                # The Developer API omits null fields when returning an OAuth client credential.
                oauth = content.get("oauthClientContent")
                if isinstance(oauth, dict) and all(
                    isinstance(oauth.get(key), str) and oauth[key].strip() for key in ("clientId", "clientSecret")
                ):
                    return
        failure = CredentialException(
            "InvalidCredentialResponse", "PAM returned an invalid credential response", request_id=trace_id,
        )
        failure.status_code = 200
        raise failure
