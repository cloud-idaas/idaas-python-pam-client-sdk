import logging
import re
import threading
import time
import warnings
from typing import Callable, Optional
from urllib.parse import urlsplit

from alibabacloud_eiam_developerapi20220225 import models as eiam_models
from darabonba.runtime import RuntimeOptions
from Tea.exceptions import TeaException

from cloud_idaas.core import (
    ClientException,
    CloudCredentialUtil,
    ConfigException,
    CredentialException,
    HttpConfiguration,
    HttpConstants,
    IDaaSCredentialProvider,
    IDaaSCredentialProviderFactory,
    IDaaSUnexpectedException,
    ServerException,
    UserAgentConfig,
)

from ._diagnostics import error_code, log_failure, public_error, request_id, safe_message
from ._tea_response import _OBTAIN_STS_ACTION, _MissingStsResponse
from .domain.authentication_token import AuthenticationToken
from .domain.jwt_content import JwtContent
from .domain.jwt_token_response import JwtTokenResponse
from .domain.next_token_pageable_response import NextTokenPageableResponse
from .domain.oauth_access_token_content import OAuthAccessTokenContent
from .domain.oauth_authentication_token_response import OAuthAuthenticationTokenResponse
from .domain.oauth_authorization_session import OAuthAuthorizationSession
from .domain.oauth_authorization_session_response import OAuthAuthorizationSessionResponse
from .domain.pam_client_constants import PamClientConstants

logger = logging.getLogger(__name__)


class IDaaSPamClient:
    def __init__(
        self,
        developer_api_endpoint: Optional[str] = None,
        idaas_instance_id: Optional[str] = None,
        credential_provider: Optional[IDaaSCredentialProvider] = None,
        http_configuration: Optional[HttpConfiguration] = None,
    ):
        factory = IDaaSCredentialProviderFactory
        if developer_api_endpoint is not None:
            developer_api_endpoint = self._get_developer_api_endpoint(developer_api_endpoint)
        if idaas_instance_id is not None and (not isinstance(idaas_instance_id, str) or not idaas_instance_id.strip()):
            raise ConfigException("IDaasInstanceId can not be empty")
        uses_default_identity = (
            developer_api_endpoint is None or idaas_instance_id is None or credential_provider is None
        )
        identity = factory.get_client_config() if uses_default_identity else None
        endpoint = developer_api_endpoint if developer_api_endpoint is not None else identity.developer_api_endpoint
        instance_id = idaas_instance_id if idaas_instance_id is not None else identity.idaas_instance_id
        self._developer_api_endpoint = self._get_developer_api_endpoint(endpoint)
        if not isinstance(instance_id, str) or not instance_id.strip():
            raise ConfigException("IDaasInstanceId can not be empty")
        self._idaas_instance_id = instance_id
        if credential_provider is None:
            credential_provider = factory.get_idaas_credential_provider_by_scope(PamClientConstants.SCOPE)
            if identity is not None and self._identity_key(identity) != self._identity_key(factory.get_client_config()):
                raise ConfigException("PamIdentityChanged", "Core identity changed while creating the PAM client")
        if credential_provider is None:
            raise ConfigException("CredentialProvider can not be empty")
        self._credential_provider = credential_provider
        candidate_http = (
            http_configuration
            if http_configuration is not None
            else (getattr(identity, "http_configuration", None) if identity is not None else None)
        )
        effective_http_config = candidate_http if isinstance(candidate_http, HttpConfiguration) else None

        try:
            # The OpenAPI client imports a library that reads cloud credentials at import time.
            from alibabacloud_tea_openapi.models import Config, GlobalParameters

            from ._developer_api_client import DeveloperApiClient

            ua_component = UserAgentConfig.component("idaas-python-pam-client-sdk", "cloud-idaas-pam-client")
            user_agent = UserAgentConfig.get_user_agent_message(
                effective_http_config,
                primary_component=ua_component,
            )
            config = Config()
            config.endpoint = self._developer_api_endpoint
            config.user_agent = user_agent  # Prevent Tea from consulting ALIBABA_CLOUD_USER_AGENT.
            config.global_parameters = GlobalParameters(headers={"user-agent": user_agent})
            self._sts_local = threading.local()
            self._client = DeveloperApiClient(config)
            self._client.do_roarequest = self._validated_roa_request(
                self._client.do_roarequest, self._capture_sts_response
            )
        except Exception as error:
            cause = public_error(error, "creating the PAM client")
            failure = ConfigException(cause.error_code, cause.error_message)
            failure.request_id, failure.status_code = cause.request_id, getattr(cause, "status_code", None)
        else:
            return
        raise failure

    @staticmethod
    def _validated_roa_request(request, sts_sink=None):
        """Validate raw credentials before the generated model loses field presence."""

        def call(action, *args, **kwargs):
            response = request(action, *args, **kwargs)
            if action == "ObtainCredential" and response.get("statusCode") == 200:
                from ._developer_api_client import DeveloperApiClient

                DeveloperApiClient._validate_credential_body(response.get("body"))
            if action == _OBTAIN_STS_ACTION and response.get("statusCode") == 200:
                body = response.get("body")
                value = body.get("cloudAccountRoleAccessCredential") if isinstance(body, dict) else None
                if body is None or (isinstance(body, dict) and (value is None or value == {})):
                    headers = response.get("headers")
                    raise _MissingStsResponse(
                        response["statusCode"], headers, request_id(body, headers)
                    )
                CloudCredentialUtil.validate_response(value)
                if sts_sink is not None:
                    sts_sink(value)
            return response

        return call

    def _capture_sts_response(self, value):
        self._sts_local.value = value

    def _handle_tea_exception(self, e: TeaException, operation: str):
        data = e.data if isinstance(getattr(e, "data", None), dict) else {}
        status = 0
        for candidate in (
            getattr(e, "status_code", None),
            getattr(e, "statusCode", None),
            data.get("statusCode"),
            getattr(e, "code", None),
        ):
            if type(candidate) is int and 100 <= candidate <= 599:
                status = candidate
                break
            if isinstance(candidate, str) and re.fullmatch(r"[1-5][0-9]{2}", candidate):
                status = int(candidate)
                break
        code = error_code(data.get("error") or data.get("error_code") or data.get("Code") or data.get("code"))
        trace = request_id(data, getattr(e, "headers", None))
        description = "PAM request failed"
        if 400 <= status < 500:
            raise ClientException(code or str(status), description, trace, status) from None
        if 500 <= status < 600:
            raise ServerException(code or str(status), description, trace, status) from None
        logger.error("PAM request failed while %s", operation)
        raise IDaaSUnexpectedException("PAM request failed") from None

    def _handle_exception(self, e: Exception, operation: str):
        logger.error("PAM request failed while %s", operation)
        raise IDaaSUnexpectedException("PAM request failed") from None

    def _require_bearer_token(self) -> str:
        token = self._credential_provider.get_bearer_token()
        if not isinstance(token, str) or not token.strip():
            raise IDaaSUnexpectedException("Credential provider did not return a bearer token")
        return token.strip()

    def obtain_access_credential(self, role_external_id: str, duration_seconds: Optional[int] = None):
        """Obtain the cloud STS response as a field-preserving dictionary."""
        if not isinstance(role_external_id, str) or not role_external_id.strip():
            raise ConfigException("Cloud role external ID cannot be empty")
        request = eiam_models.ObtainCloudAccountRoleAccessCredentialRequest(
            cloud_account_role_external_id=role_external_id, duration_seconds=duration_seconds
        )
        headers = None
        response = None
        try:
            self._sts_local.value = None
            bearer_token = self._require_bearer_token()
            headers = eiam_models.ObtainCloudAccountRoleAccessCredentialHeaders(
                authorization=f"{HttpConstants.BEARER} {bearer_token}"
            )
            response = self._client.obtain_cloud_account_role_access_credential_with_options(
                self._idaas_instance_id, request, headers, RuntimeOptions()
            )
            if response.status_code != PamClientConstants.STATUS_CODE_200:
                raise IDaaSUnexpectedException("Failed to obtain cloud account role credential")
            if (
                response.body is None
                or response.body.cloud_account_role_access_credential is None
                or self._sts_local.value is None
            ):
                raise CredentialException(error_message="Missing cloud account role credential")
            return self._sts_local.value
        except Exception as error:
            failure = public_error(error, "obtaining cloud account role credential", headers, request, response)
        finally:
            self._sts_local.value = None
            headers = None
            response = None
        failure.__cause__ = None
        failure.__context__ = None
        raise failure.with_traceback(None) from None

    @staticmethod
    def _identity_key(config):
        return config.developer_api_endpoint, config.idaas_instance_id, config.client_id, config.token_endpoint

    @staticmethod
    def _get_developer_api_endpoint(endpoint: str) -> str:
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise ConfigException("DeveloperApiEndpoint can not be empty")
        try:
            url = urlsplit(endpoint if "://" in endpoint else "https://" + endpoint)
            _ = url.port
        except ValueError:
            raise ConfigException("PAM Developer API endpoint must be a valid HTTPS endpoint") from None
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or any(character.isspace() for character in endpoint)
        ):
            raise ConfigException("PAM Developer API endpoint must be a valid HTTPS endpoint")
        return url.netloc

    def obtain_cloud_account_role_access_credential(
        self,
        role_external_id: str,
        duration_seconds: Optional[int] = None,
    ) -> eiam_models.ObtainCloudAccountRoleAccessCredentialResponseBody:
        """Obtain STS credentials for a PAM cloud account role.

        Pass the role's external ID and optionally request a 900–43200 second
        session. Omitting the duration uses the PAM default.

        Raises:
            ValueError: The external ID or requested duration is invalid.
            ClientException: The identity provider or PAM rejected the request.
            ServerException: The identity provider or PAM returned a server error.
            CredentialException: The transport returned an invalid response.
            IDaaSUnexpectedException: No bearer token or complete STS credential was returned.
        """
        if not isinstance(role_external_id, str) or not role_external_id.strip():
            raise ValueError("role_external_id must be a nonblank string")
        if duration_seconds is not None and (
            not isinstance(duration_seconds, int) or not 900 <= duration_seconds <= 43200
        ):
            raise ValueError("duration_seconds must be an integer between 900 and 43200")
        try:
            bearer_token = self._require_bearer_token()
            request = eiam_models.ObtainCloudAccountRoleAccessCredentialRequest(
                cloud_account_role_external_id=role_external_id.strip(),
                duration_seconds=duration_seconds,
            )
            headers = eiam_models.ObtainCloudAccountRoleAccessCredentialHeaders(
                authorization=f"{HttpConstants.BEARER} {bearer_token}"
            )
            response = self._client.obtain_cloud_account_role_access_credential_with_options(
                self._idaas_instance_id, request, headers, RuntimeOptions()
            )
            if (
                response.status_code != PamClientConstants.STATUS_CODE_200
                or response.body is None
                or response.body.cloud_account_role_access_credential is None
            ):
                raise IDaaSUnexpectedException("Invalid cloud role credential response")
            credential = response.body.cloud_account_role_access_credential.to_map()
            token_fields = (
                ("alibabaCloudStsToken", ("accessKeyId", "accessKeySecret", "securityToken", "expiration")),
                ("awsStsToken", ("accessKeyId", "secretAccessKey", "sessionToken", "expiration")),
                ("tencentCloudStsToken", ("tmpSecretId", "tmpSecretKey", "token", "expiration")),
            )
            for name, fields in token_fields:
                token = credential.get(name, {})
                if all(isinstance(token.get(field), str) and token[field].strip() for field in fields):
                    return response.body
            raise IDaaSUnexpectedException("Cloud role credential response is missing a complete STS token")
        except Exception as error:
            failure = public_error(
                error,
                "obtaining cloud role credential",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
            if isinstance(error, _MissingStsResponse):
                unexpected = IDaaSUnexpectedException("Invalid cloud role credential response", failure.error_code)
                unexpected.request_id, unexpected.status_code = failure.request_id, failure.status_code
                failure = unexpected
        log_failure("obtaining cloud role credential", failure)
        raise failure

    def get_api_key(self, credential_identifier: str) -> Optional[str]:
        token = None
        try:
            request = eiam_models.ObtainCredentialRequest()
            request.credential_identifier = credential_identifier
            headers = eiam_models.ObtainCredentialHeaders()
            token = self._credential_provider.get_bearer_token()
            headers.authorization = HttpConstants.BEARER + HttpConstants.SPACE + token
            response = self._client.obtain_credential_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code != PamClientConstants.STATUS_CODE_200:
                raise IDaaSUnexpectedException(f"Failed to obtain credential, status code: {response.status_code}")
            content = response.body.credential_content
            if content is None:
                raise CredentialException("InvalidCredentialResponse", "PAM returned an invalid credential response")
            if content.api_key_content is None:
                logger.info("PAM returned a credential without an API key")
                return None
            return content.api_key_content.api_key
        except Exception as error:
            failure = public_error(
                error,
                "obtaining credential",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("obtaining credential", failure)
        raise failure

    def fetch_oauth_authentication_token(
        self,
        credential_provider_identifier: str,
        scope: str = None,
    ) -> Optional[str]:
        """.. deprecated:: Use :meth:`fetch_oauth_authentication_token_v2` instead.

        This 2LO-only method returns a plain access token string. The new
        ``fetch_oauth_authentication_token_v2`` covers both 2LO and 3LO and returns a rich
        ``OAuthAuthenticationTokenResponse``. The signature and return type are kept unchanged
        for backward compatibility.
        """
        warnings.warn(
            "fetch_oauth_authentication_token is deprecated; use fetch_oauth_authentication_token_v2 instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        try:
            request = eiam_models.FetchOAuthAuthenticationTokenRequest()
            request.credential_provider_identifier = credential_provider_identifier
            request.scope = scope
            headers = eiam_models.FetchOAuthAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.fetch_oauth_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    oauth_access_token_content = response_body.oauth_access_token_content
                    if oauth_access_token_content is not None:
                        return oauth_access_token_content.access_token_value
                    else:
                        logger.info(
                            "The OAuth authentication token fetch was successful; however, "
                            + "the OAuthAccessTokenContent field returned null."
                        )
                return None
            raise IDaaSUnexpectedException(
                f"Failed to fetch OAuth authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "fetching OAuth authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("fetching OAuth authentication token", failure)
        raise failure

    def _build_oauth_authentication_token_response(self, response_body) -> OAuthAuthenticationTokenResponse:
        result = OAuthAuthenticationTokenResponse(
            instance_id=response_body.instance_id,
            authentication_token_id=response_body.authentication_token_id,
            credential_provider_id=response_body.credential_provider_id,
            authentication_token_type=response_body.authentication_token_type,
            revoked=response_body.revoked,
            creator_type=response_body.creator_type,
            creator_id=response_body.creator_id,
            consumer_type=response_body.consumer_type,
            consumer_id=response_body.consumer_id,
            create_time=response_body.create_time,
            update_time=response_body.update_time,
            expiration_time=response_body.expiration_time,
        )
        oauth_access_token_content = response_body.oauth_access_token_content
        if oauth_access_token_content is not None:
            result.oauth_access_token_content = OAuthAccessTokenContent(
                access_token_value=oauth_access_token_content.access_token_value,
                token_type=oauth_access_token_content.token_type,
                scope=oauth_access_token_content.scope,
            )
        oauth_authorization_session = response_body.oauth_authorization_session
        if oauth_authorization_session is not None:
            result.oauth_authorization_session = OAuthAuthorizationSession(
                session_id=oauth_authorization_session.session_id,
                session_uri=oauth_authorization_session.session_uri,
                authorization_url=oauth_authorization_session.authorization_url,
                session_status=oauth_authorization_session.session_status,
            )
        return result

    def fetch_oauth_authentication_token_v2(
        self,
        credential_provider_identifier: str,
        authorization_flow: str,
        scope: Optional[str] = None,
        force_authentication: Optional[bool] = None,
        custom_parameters: Optional[dict] = None,
    ) -> Optional[OAuthAuthenticationTokenResponse]:
        """Fetch an OAuth authentication token, covering both 2LO and 3LO flows.

        Use ``authorization_flow`` to declare the expected flow for SDK validation.
        PAM selects the flow from the credential provider configuration.
        """
        if authorization_flow not in (
            PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M,
            PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
        ):
            raise ClientException(
                "invalid_authorization_flow",
                "authorization_flow must be either 'm2m' or 'user_federation'",
            )
        try:
            request = eiam_models.FetchOAuthAuthenticationTokenRequest()
            request.credential_provider_identifier = credential_provider_identifier
            request.scope = scope
            request.force_authentication = force_authentication
            request.custom_parameters = custom_parameters
            headers = eiam_models.FetchOAuthAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.fetch_oauth_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    result = self._build_oauth_authentication_token_response(response_body)
                    if (
                        authorization_flow == PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M
                        and result.has_oauth_authorization_session()
                    ):
                        raise ClientException(
                            "authorization_flow_mismatch",
                            "authorization_flow 'm2m' does not match the CredentialProvider "
                            "configuration, which requires user authorization (user_federation)",
                        )
                    logger.info(
                        f"Fetched OAuth authentication token, "
                        f"has_access_token={result.has_oauth_access_token_content()}, "
                        f"has_authorization_session={result.has_oauth_authorization_session()}"
                    )
                    return result
                return None
            raise IDaaSUnexpectedException(
                f"Failed to fetch OAuth authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "fetching OAuth authentication token v2",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("fetching OAuth authentication token v2", failure)
        raise failure

    def _build_oauth_authorization_session_response(self, response_body) -> OAuthAuthorizationSessionResponse:
        return OAuthAuthorizationSessionResponse(
            instance_id=response_body.instance_id,
            session_id=response_body.session_id,
            session_uri=response_body.session_uri,
            session_status=response_body.session_status,
            credential_provider_identifier=response_body.credential_provider_identifier,
            consumer_type=response_body.consumer_type,
            consumer_id=response_body.consumer_id,
            creator_type=response_body.creator_type,
            creator_id=response_body.creator_id,
            authorization_url=response_body.authorization_url,
            expiration_time=response_body.expiration_time,
            authentication_token_id=response_body.authentication_token_id,
            error_code=response_body.error_code,
            error_description=safe_message(response_body.error_description),
        )

    def get_oauth_authorization_session(
        self,
        session_uri: str,
    ) -> Optional[OAuthAuthorizationSessionResponse]:
        """Query the current status of an OAuth authorization session by its session URI."""
        try:
            request = eiam_models.GetOAuthAuthorizationSessionRequest()
            request.session_uri = session_uri
            headers = eiam_models.GetOAuthAuthorizationSessionHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.get_oauth_authorization_session_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    result = self._build_oauth_authorization_session_response(response_body)
                    trace_id = request_id({}, getattr(response, "headers", None))
                    result.request_id = trace_id
                    logger.info(f"Queried OAuth authorization session, session_status={result.session_status}")
                    return result
                return None
            raise IDaaSUnexpectedException(
                f"Failed to get OAuth authorization session, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "getting OAuth authorization session",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("getting OAuth authorization session", failure)
        raise failure

    def poll_oauth_authentication_token(
        self,
        credential_provider_identifier: str,
        on_authorization_url: Callable[[str], None],
        scope: Optional[str] = None,
        force_authentication: Optional[bool] = None,
        custom_parameters: Optional[dict] = None,
        max_polling_retries: Optional[int] = None,
    ) -> Optional[OAuthAuthenticationTokenResponse]:
        """End-to-end 3LO helper: initiate authorization, notify the authorization URL via a
        callback, poll until completion, then fetch and return the token.

        Polling checks its 180-second budget before each wait. In-flight
        requests use their own HTTP timeouts. A returned token response
        contains ``oauth_access_token_content``.
        """
        result = self.fetch_oauth_authentication_token_v2(
            credential_provider_identifier,
            PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
            scope=scope,
            force_authentication=force_authentication,
            custom_parameters=custom_parameters,
        )
        # Token already available: return directly without callback or polling.
        if result is None or result.has_oauth_access_token_content():
            return result
        session = result.oauth_authorization_session
        if session is None or session.session_uri is None:
            raise IDaaSUnexpectedException("Authorization session is missing from the fetch response")
        # Notify the caller of the authorization URL; callback exceptions propagate unchanged.
        on_authorization_url(session.authorization_url)
        self._poll_until_completed(session.session_uri, max_polling_retries)
        # Session completed: fetch the now-available token (no options, matching the server-stored token).
        final_response = self.fetch_oauth_authentication_token_v2(
            credential_provider_identifier,
            PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
            scope=scope,
            custom_parameters=custom_parameters,
        )
        if final_response is None or not final_response.has_oauth_access_token_content():
            raise IDaaSUnexpectedException("Authorization session completed but no access token was returned")
        return final_response

    def _poll_until_completed(self, session_uri: str, max_polling_retries: Optional[int]) -> None:
        interval = PamClientConstants.DEFAULT_POLLING_INTERVAL_SECONDS
        max_retries = (
            max_polling_retries if max_polling_retries is not None else PamClientConstants.DEFAULT_MAX_POLLING_RETRIES
        )
        deadline = time.monotonic() + PamClientConstants.MAX_POLLING_DURATION_SECONDS
        for _ in range(max_retries):
            if time.monotonic() + interval > deadline:
                raise ClientException(
                    "polling_timeout",
                    "Polling for OAuth authorization timed out after "
                    f"{PamClientConstants.MAX_POLLING_DURATION_SECONDS} seconds",
                )
            time.sleep(interval)
            session_response = self.get_oauth_authorization_session(session_uri)
            status = session_response.session_status if session_response is not None else None
            if status == PamClientConstants.SESSION_STATUS_COMPLETED:
                return
            if status == PamClientConstants.SESSION_STATUS_FAILED:
                raise ClientException(
                    session_response.error_code if session_response.error_code is not None else "authorization_failed",
                    (
                        session_response.error_description
                        if session_response.error_description is not None
                        else "OAuth authorization failed"
                    ),
                    request_id=session_response.request_id,
                )
            if status == PamClientConstants.SESSION_STATUS_EXPIRED:
                raise ClientException(
                    "authorization_session_expired",
                    "The OAuth authorization session has expired",
                )
            # pending / callback_received: continue polling
        raise ClientException(
            "polling_timeout",
            f"Polling for OAuth authorization timed out after {max_retries} retries",
        )

    def generate_jwt_authentication_token(
        self,
        credential_provider_identifier: str,
        subject: str,
        audiences: list,
        issuer: str = None,
        custom_claims: dict = None,
        expiration: int = None,
        include_derived_short_token: bool = None,
    ) -> Optional[JwtTokenResponse]:
        try:
            request = eiam_models.GenerateJwtAuthenticationTokenRequest()
            request.credential_provider_identifier = credential_provider_identifier
            request.subject = subject
            request.audiences = audiences
            request.issuer = issuer
            request.custom_claims = custom_claims
            request.expiration = expiration
            request.include_derived_short_token = include_derived_short_token
            headers = eiam_models.GenerateJwtAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.generate_jwt_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    jwt_content = response_body.jwt_content
                    if jwt_content is not None:
                        jwt_content_obj = JwtContent(
                            jwt_value=jwt_content.jwt_value,
                            derived_short_token=jwt_content.derived_short_token,
                        )
                        return JwtTokenResponse(
                            authentication_token_id=response_body.authentication_token_id,
                            consumer_type=response_body.consumer_type,
                            consumer_id=response_body.consumer_id,
                            jwt_content=jwt_content_obj,
                        )
                    else:
                        logger.info(
                            "The JWT authentication token generation was successful; however, "
                            + "the JwtContent field returned null."
                        )
                return None
            raise IDaaSUnexpectedException(
                f"Failed to generate JWT authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "generating JWT authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("generating JWT authentication token", failure)
        raise failure

    def obtain_jwt_authentication_token(
        self,
        consumer_id: str,
        authentication_token_id: str,
    ) -> Optional[JwtContent]:
        """Obtain JWT authentication token by consumer ID and authentication token ID.

        Args:
            consumer_id: The consumer ID
            authentication_token_id: The authentication token ID

        Returns:
            JwtContent if successful, None otherwise
        """
        try:
            request = eiam_models.ObtainJwtAuthenticationTokenRequest()
            request.consumer_id = consumer_id
            request.authentication_token_id = authentication_token_id
            headers = eiam_models.ObtainJwtAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.obtain_jwt_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    jwt_content = response_body.jwt_content
                    if jwt_content is not None:
                        return JwtContent(
                            jwt_value=jwt_content.jwt_value,
                            derived_short_token=jwt_content.derived_short_token,
                        )
                    else:
                        logger.info(
                            "The JWT authentication token retrieval was successful; however, "
                            + "the JwtContent field returned null."
                        )
                return None
            raise IDaaSUnexpectedException(
                f"Failed to obtain JWT authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "obtaining JWT authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("obtaining JWT authentication token", failure)
        raise failure

    def obtain_jwt_authentication_token_by_derived_short_token(
        self,
        derived_short_token: str,
    ) -> Optional[JwtContent]:
        try:
            request = eiam_models.ObtainJwtAuthenticationTokenByDerivedShortTokenRequest()
            request.derived_short_token = derived_short_token
            response = self._client.obtain_jwt_authentication_token_by_derived_short_token_with_options(
                self._idaas_instance_id,
                request,
                {},
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    jwt_content = response_body.jwt_content
                    if jwt_content is not None:
                        return JwtContent(
                            jwt_value=jwt_content.jwt_value,
                            derived_short_token=jwt_content.derived_short_token,
                        )
                    else:
                        logger.info(
                            "The JWT authentication token retrieval by derived short token was successful; however, "
                            + "the JwtContent field returned null."
                        )
                return None
            raise IDaaSUnexpectedException(
                f"Failed to obtain JWT authentication token by derived short token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "obtaining JWT authentication token by derived short token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("obtaining JWT authentication token by derived short token", failure)
        raise failure

    def list_authentication_tokens(
        self,
        consumer_id: str,
        credential_provider_identifier: str,
        next_token: str = None,
        max_results: int = None,
        revoked: bool = None,
        expired: bool = None,
    ) -> Optional[NextTokenPageableResponse[AuthenticationToken]]:
        try:
            request = eiam_models.ListAuthenticationTokensRequest()
            request.credential_provider_identifier = credential_provider_identifier
            request.consumer_id = consumer_id
            request.next_token = next_token
            request.max_results = max_results
            request.revoked = revoked
            request.expired = expired
            headers = eiam_models.ListAuthenticationTokensHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.list_authentication_tokens_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                entities = [
                    AuthenticationToken(
                        instance_id=e.instance_id,
                        authentication_token_id=e.authentication_token_id,
                        authentication_token_type=e.authentication_token_type,
                        credential_provider_id=e.credential_provider_id,
                        creator_type=e.creator_type,
                        creator_id=e.creator_id,
                        consumer_type=e.consumer_type,
                        consumer_id=e.consumer_id,
                        revoked=e.revoked,
                        create_time=e.create_time,
                        update_time=e.update_time,
                        expiration_time=e.expiration_time,
                    )
                    for e in (response_body.entities or [])
                ]
                return NextTokenPageableResponse(
                    entities=entities,
                    total_count=response_body.total_count,
                    max_results=response_body.max_results,
                    next_token=response_body.next_token,
                )
            raise IDaaSUnexpectedException(f"Failed to list authentication tokens, status code: {response.status_code}")
        except Exception as error:
            failure = public_error(
                error,
                "listing authentication tokens",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("listing authentication tokens", failure)
        raise failure

    def reinstate_authentication_token(self, token: str, token_type_hint: str = None) -> None:
        try:
            request = eiam_models.ReinstateAuthenticationTokenRequest()
            request.token = token
            request.token_type_hint = token_type_hint
            headers = eiam_models.ReinstateAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.reinstate_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                return
            raise IDaaSUnexpectedException(
                f"Failed to reinstate authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "reinstating authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("reinstating authentication token", failure)
        raise failure

    def reinstate_authentication_token_by_consumer(
        self,
        consumer_id: str,
        credential_provider_identifier: str,
    ) -> None:
        try:
            request = eiam_models.ReinstateAuthenticationTokenByConsumerRequest()
            request.consumer_id = consumer_id
            request.credential_provider_identifier = credential_provider_identifier
            headers = eiam_models.ReinstateAuthenticationTokenByConsumerHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.reinstate_authentication_token_by_consumer_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                return
            raise IDaaSUnexpectedException(
                f"Failed to reinstate authentication token by consumer, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "reinstating authentication token by consumer",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("reinstating authentication token by consumer", failure)
        raise failure

    def revoke_authentication_token(self, token: str, token_type_hint: str = None) -> None:
        try:
            request = eiam_models.RevokeAuthenticationTokenRequest()
            request.token = token
            request.token_type_hint = token_type_hint
            headers = eiam_models.RevokeAuthenticationTokenHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.revoke_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                return
            raise IDaaSUnexpectedException(
                f"Failed to revoke authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "revoking authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("revoking authentication token", failure)
        raise failure

    def revoke_authentication_token_by_consumer(
        self,
        consumer_id: str,
        credential_provider_identifier: str,
    ) -> None:
        try:
            request = eiam_models.RevokeAuthenticationTokenByConsumerRequest()
            request.consumer_id = consumer_id
            request.credential_provider_identifier = credential_provider_identifier
            headers = eiam_models.RevokeAuthenticationTokenByConsumerHeaders()
            headers.authorization = (
                HttpConstants.BEARER + HttpConstants.SPACE + self._credential_provider.get_bearer_token()
            )
            response = self._client.revoke_authentication_token_by_consumer_with_options(
                self._idaas_instance_id,
                request,
                headers,
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                return
            raise IDaaSUnexpectedException(
                f"Failed to revoke authentication token by consumer, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "revoking authentication token by consumer",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("revoking authentication token by consumer", failure)
        raise failure

    def validate_authentication_token(self, token: str, token_type_hint: str = None) -> Optional[bool]:
        try:
            request = eiam_models.ValidateAuthenticationTokenRequest()
            request.token = token
            request.token_type_hint = token_type_hint
            response = self._client.validate_authentication_token_with_options(
                self._idaas_instance_id,
                request,
                {},
                RuntimeOptions(),
            )
            if response.status_code == PamClientConstants.STATUS_CODE_200:
                response_body = response.body
                if response_body is not None:
                    return response_body.active
                return None
            raise IDaaSUnexpectedException(
                f"Failed to validate authentication token, status code: {response.status_code}"
            )
        except Exception as error:
            failure = public_error(
                error,
                "validating authentication token",
                locals().get("headers"),
                locals().get("request"),
                locals().get("response"),
            )
        log_failure("validating authentication token", failure)
        raise failure

    @staticmethod
    def builder():
        return IDaaSPamClient.IDaaSPamClientBuilder()

    class IDaaSPamClientBuilder:
        def __init__(self):
            self._developer_api_endpoint = None
            self._idaas_instance_id = None
            self._credential_provider = None
            self._http_configuration = None

        def developer_api_endpoint(self, developer_api_endpoint: str):
            self._developer_api_endpoint = developer_api_endpoint
            return self

        def idaas_instance_id(self, idaas_instance_id: str):
            self._idaas_instance_id = idaas_instance_id
            return self

        def credential_provider(self, credential_provider: IDaaSCredentialProvider):
            self._credential_provider = credential_provider
            return self

        def http_configuration(self, http_configuration: HttpConfiguration):
            self._http_configuration = http_configuration
            return self

        def build(self):
            return IDaaSPamClient(
                self._developer_api_endpoint,
                self._idaas_instance_id,
                self._credential_provider,
                self._http_configuration,
            )
