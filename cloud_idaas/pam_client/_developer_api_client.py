from alibabacloud_eiam_developerapi20220225.client import Client

from cloud_idaas.core import CredentialException

from ._diagnostics import request_id
from ._tea_response import call_with_error_metadata


class DeveloperApiClient(Client):
    def do_roarequest(self, action, version, protocol, method, auth_type, pathname, body_type, request, runtime):
        response = call_with_error_metadata(
            super().do_roarequest,
            action, version, protocol, method, auth_type, pathname, body_type, request, runtime
        )
        if action == "ObtainCredential" and response.get("statusCode") == 200:
            body = response.get("body")
            self._validate_credential_body(body, request_id(body, response.get("headers")))
        return response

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
