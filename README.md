# cloud-idaas-pam-client

[![Python Version](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-Apache%202.0-green.svg)](LICENSE)
[![Development Status](https://img.shields.io/badge/status-Beta-orange)](https://pypi.org/project/cloud-idaas-pam-client/)
[![Version](https://img.shields.io/badge/version-0.0.8b0-blue)](https://pypi.org/project/cloud-idaas-pam-client/)

[简体中文](README_zh.md)

Python SDK for IDaaS (Identity as a Service) PAM (Privileged Access Management) Client, providing secure API key and credential management capabilities.

## Features

- Request cloud-role STS credentials with `client.obtain_cloud_account_role_access_credential(role_external_id)` to use the server default. Set `duration_seconds` explicitly to request 900 to 43200 seconds, subject to the cloud role's limit.
  To request a 30-minute session with the [STS sample](samples/obtain_sts.py), run `python samples/obtain_sts.py "<role-external-id>" --duration-seconds 1800`.
- **Credential Management**: Support for retrieving API Keys, OAuth authentication tokens, JWT authentication tokens, and other credentials
- **OAuth 2LO / 3LO**: Support for both M2M (client credentials) and user federation (authorization code) flows, including an end-to-end 3LO authorization helper
- **Authentication Token Lifecycle Management**: Support for generating, querying, revoking, reinstating, and validating authentication tokens

`IDaaSPamClient.obtain_access_credential(role_external_id, duration_seconds=None)` obtains cloud role credentials as a field-preserving dictionary. Optional fields are omitted when absent; invalid present fields raise `CredentialException`.

## Requirements

- Python >= 3.9
- Dependencies:
  - cloud-idaas-core >= 0.0.10b0
  - alibabacloud-eiam-developerapi20220225 >= 1.8.0

## Upgrading to 0.0.8b0

Use `cloud-idaas-core>=0.0.10b0`. A valid PAM `error_code` such as `service_unavailable` may replace a fallback such as `PamServerError`. Use `status_code` or the HTTP exception type (`ClientException` for 4xx, `ServerException` for 5xx) to check status. A POP 200 with top-level `code=401` and no business payload is treated as a 401 client error.

Pass caught errors to `classify_error(exc)` from `cloud_idaas.core`. The result includes `kind`, `is_throttling`, `is_retryable` and the available `request_id` from the response body or headers such as `X-IDaaS-Request-Id`. A 400 `Throttling.User` is throttling.

PAM makes one API attempt, including for STS queries. A valid `Retry-After` is retained as diagnostic metadata. Even if `is_retryable` is true, check that replaying the operation is safe before retrying. Core token warmup and Akless STS retries have separate policies.

### Tea OpenAPI compatibility

The final PAM request carries one `User-Agent`, unchanged from the value chosen before signing. A valid explicit request header takes precedence over `userAgent`, followed by the default starting with `idaas-python-pam-client-sdk/<version>`. Overrides must be printable ASCII and at most 512 bytes. Invalid values fall back safely. The transport adds no `AlibabaCloud` or `TeaDSL` wrapper and ignores `ALIBABA_CLOUD_USER_AGENT`. Each request preserves Bearer authentication without changing other clients or shared Core token requests.

No dependency pin, downgrade or narrower version range is needed. Compatibility checks cover `alibabacloud-tea-openapi` 0.4.8 and 0.4.9 separately. The independent `latest` check in `idaas-sdk-integration-tests/harness/tea_latest.py` resolves the newest stable release installable for this Python runtime and dependency set on each run, records the imported version and repeats the same checks even when versions match.

## Installation

```bash
pip install cloud-idaas-pam-client
```

[Latest Version](https://pypi.org/project/cloud-idaas-pam-client/)

When logging a PAM exception, record `error_code`, `request_id` and `status_code` when present. The SDK redacts credential values in `error_message`. A request ID is available when the transport exposes it to the SDK.

## Quick Start

> **Important**: Before using this SDK, you need to complete the initialization configuration of cloud-idaas-core-sdk.
> For details, please refer to: https://github.com/cloud-idaas/idaas-python-core-sdk/blob/main/README.md

### 1. Configuration File

Create a configuration file at `~/.cloud_idaas/client-config.json`:

```json
{
    "idaasInstanceId": "your-idaas-instance-id",
    "clientId": "your-client-id",
    "issuer": "your-idaas-issuer-url",
    "tokenEndpoint": "your-idaas-token-endpoint",
    "scope": "urn:cloud:idaas:pam|.all",
    "developerApiEndpoint": "https://your-pam-endpoint.example.com",
    "authnConfiguration": {
        "identityType": "CLIENT",
        "authnMethod": "CLIENT_SECRET_POST",
        "clientSecretEnvVarName": "IDAAS_CLIENT_SECRET"
    }
}
```

Grant the application `urn:cloud:idaas:pam|.all` before initializing Core. The default `IDaaSPamClient()` requests credentials for this scope. The PAM endpoint accepts a hostname or an HTTPS URL.

### 2. Environment Variables

Set the environment variable:

```bash
export IDAAS_CLIENT_SECRET="your-client-secret"
```

### 3. Usage in Code

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Get API Key
api_key = pam_client.get_api_key("your-credential-identifier")
print(f"API key obtained {bool(api_key)}")
```

## API Reference

### get_api_key

Purpose: Retrieve a valid API Key.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| credential_identifier | str | Yes | The business identifier of the credential.<br>* How to obtain: In the EIAM Console, navigate to Credential -> Credential, and fill in when creating a credential. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| api_key | Optional[str] | Yes | The API key, or `None` when PAM explicitly reports no API key or returns an OAuth client credential. API keys contain sensitive information. |

Invalid responses raise `CredentialException`.

### obtain_cloud_account_role_access_credential

Call `obtain_cloud_account_role_access_credential(role_external_id, duration_seconds=None)` to obtain STS credentials for a cloud account role. Pass the role's external ID as configured in PAM. The optional `duration_seconds` accepts 900–43200 seconds. Omit it to use the PAM default.

The returned `cloud_account_role_access_credential` contains the STS fields for the cloud provider. Invalid arguments raise `ValueError`. When handling a PAM error, record the available `error_code`, `request_id`, and `status_code`. See the [STS example](samples/obtain_sts.py).

### fetch_oauth_authentication_token

> **Deprecated**: Use [fetch_oauth_authentication_token_v2](#fetch_oauth_authentication_token_v2) instead. This method only supports 2LO and returns just the access token string; its signature and return type are kept unchanged for backward compatibility.

Purpose: Retrieve a valid OAuth authentication token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider.<br>* How to obtain: In the EIAM Console, navigate to Credential -> Credential Provider, and fill in when creating a credential provider. |
| scope | str | No | The scope in OAuth protocol.<br>* Multiple scopes should be separated by spaces. <br>* Maximum length is 256 characters. <br>* If not specified, the Scope configured when creating the credential provider will be used for the OAuth request. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| access_token_value | str | Yes | Corresponds to the access_token in the OAuth AccessToken response.<br>* Note: Contains sensitive information. |

### fetch_oauth_authentication_token_v2

Purpose: Retrieve a valid OAuth authentication token, covering both the 2LO (`m2m`) and 3LO (`user_federation`) flows, and returning a rich response object.
> **Note**: The 3LO scenario requires a user-auth Access Token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider. |
| authorization_flow | str | Yes | Expected OAuth flow for SDK validation. PAM selects the actual flow from the credential provider configuration.<br>* Values: `PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M` (`m2m`, i.e. 2LO / client_credentials), `PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION` (`user_federation`, i.e. 3LO / authorization_code). |
| scope | str | No | The scope in OAuth protocol. Multiple scopes should be separated by spaces. |
| force_authentication | bool | No | Whether to force re-authorization, ignoring any existing valid token. Defaults to `false`. |
| custom_parameters | Dict[str, str] | No | Custom key-value pairs appended to the query parameters of the OAuth authorization URL.<br>* For example, Google's `access_type=offline` and `prompt=consent`. |

Response: `OAuthAuthenticationTokenResponse`

> `oauth_access_token_content` and `oauth_authorization_session` are **mutually exclusive** and never present at the same time. Use `has_oauth_access_token_content()` and `has_oauth_authorization_session()` to determine the current scenario.

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| instance_id | str | No | The IDaaS instance ID. |
| authentication_token_id | str | No | The authentication token ID. |
| credential_provider_id | str | No | The credential provider ID. |
| authentication_token_type | str | No | The authentication token type, with the value `oauth_access_token`. |
| revoked | bool | No | Whether the authentication token has been revoked. |
| creator_type / creator_id | str | No | The creator type / ID of the authentication token. |
| consumer_type / consumer_id | str | No | The consumer type / ID of the authentication token. |
| create_time / update_time / expiration_time | int | No | Creation / update / expiration time, as a Unix timestamp in milliseconds. |
| oauth_access_token_content | object | No | **Scenario 1: the token is already available**. |
| └ access_token_value | str | Yes | The access_token value.<br>* Note: Contains sensitive information. |
| └ token_type | str | No | The token_type, usually `Bearer`. |
| └ scope | str | No | The authorization scope. |
| oauth_authorization_session | object | No | **Scenario 2: user authorization is required** (3LO only). |
| └ session_id | str | Yes | The authorization session ID. |
| └ session_uri | str | Yes | The authorization session URI, used to query the session status later. |
| └ authorization_url | str | Yes | The URL that guides the user through authorization; pass it to the end user to open in a browser. |
| └ session_status | str | Yes | The authorization session status, which is `pending` at this point. |

### get_oauth_authorization_session

Purpose: Query the current status of an OAuth authorization session, used to orchestrate polling yourself in the 3LO atomic mode.

> **Note**: This API requires the Bearer Token to be a user-auth Access Token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| session_uri | str | Yes | The authorization session URI, taken from `oauth_authorization_session.session_uri` returned by `fetch_oauth_authentication_token_v2`. |

Response: `OAuthAuthorizationSessionResponse`

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| instance_id | str | Yes | The IDaaS instance ID. |
| session_id | str | Yes | The authorization session ID. |
| session_uri | str | Yes | The authorization session URI. |
| session_status | str | Yes | The session status.<br>* Enum values: `pending` (waiting for user authorization), `callback_received` (authorization code received, exchanging the token), `completed` (authorization completed), `failed` (authorization failed), `expired` (session expired).<br>* Corresponding constants: `PamClientConstants.SESSION_STATUS_*`. |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider. |
| consumer_type / consumer_id | str | Yes | The consumer type / ID. |
| creator_type / creator_id | str | Yes | The creator type / ID. |
| authorization_url | str | No | The authorization URL, returned when `session_status=pending`. |
| expiration_time | int | Yes | The session expiration time, as a Unix timestamp in milliseconds. |
| authentication_token_id | str | No | The associated authentication token ID, returned when `session_status=completed`. |
| error_code | str | No | The error code, returned when `session_status=failed`. |
| error_description | str | No | The error description, returned when `session_status=failed`. |

### poll_oauth_authentication_token

Purpose: The end-to-end 3LO method. It automatically performs the full flow internally: initiate authorization -> notify the authorization URL via callback -> poll and wait -> retrieve the token. Suitable for Agent / CLI scenarios without complex UI interaction.
> **Note**: This API requires the Bearer Token to be a user-auth Access Token.
> **Blocking behavior**. This method is synchronous. After polling starts, the SDK checks a 180-second budget before each wait. In-flight requests use their own HTTP timeouts, so the full call can take longer. Use the atomic methods to control waiting yourself.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider. |
| on_authorization_url | Callable[[str], None] | Yes | The authorization URL callback. When user authorization is required, the SDK invokes it once with the `authorization_url`.<br>* The caller decides how to deliver the URL to the end user (print to console, return to a frontend, open the system browser, etc.).<br>* Exceptions raised inside the callback are **propagated as-is** and are not wrapped by the SDK. |
| scope | str | No | The scope in OAuth protocol. Multiple scopes should be separated by spaces. |
| force_authentication | bool | No | Whether to force re-authorization, ignoring any existing valid token. Defaults to `false`. |
| custom_parameters | Dict[str, str] | No | Custom key-value pairs appended to the query parameters of the OAuth authorization URL. |
| max_polling_retries | int | No | Maximum polls, default 60, with a 3-second wait per poll. Exhausting the budget or retries raises `polling_timeout`. |

Response: `OAuthAuthenticationTokenResponse` (same structure as `fetch_oauth_authentication_token_v2`)

> On success, the result **always contains** `oauth_access_token_content` and **never contains** `oauth_authorization_session` (the authorization logic has already been handled inside the method).

Exceptions:

| **Scenario** | **Exception** | **Error Code** |
| --- | --- | --- |
| Authorization session status is `failed` | `ClientException` | The server `error_code` is propagated (falls back to `authorization_failed` when empty) |
| Authorization session status is `expired` | `ClientException` | `authorization_session_expired` |
| Polling timed out / retries exhausted | `ClientException` | `polling_timeout` |
| Exception inside the callback | The original exception | Not wrapped, propagated as-is |

### generate_jwt_authentication_token

Purpose: Retrieve a valid JWT authentication token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider.<br>* How to obtain: In the EIAM Console, navigate to Credential -> Credential Provider, and fill in when creating a credential provider. |
| issuer | str | No | Corresponds to the `iss` field in JWT.<br>* If the caller wants the issued JWT to have a custom issuer, this field can be used.<br>* If not provided, defaults to the issuer of the corresponding JWT credential provider (indicating the JWT is issued by IDaaS EIAM).<br>* Note: If an **issuer whitelist** is configured on the credential provider, the provided issuer value will be validated against the whitelist during JWT issuance; if not in the whitelist, issuance will fail. |
| subject | str | Yes | Corresponds to the `sub` field in JWT. |
| audiences | List[str] | Yes | Corresponds to the `aud` field in JWT.<br>* Multiple audiences can be provided.<br>* Important: Must not start with IDaaS reserved audience prefix: `urn:cloud:idaas`. |
| custom_claims | Dict[str, Any] | No | Custom Claims.<br>* Note: This is a dict structure where the key must be a String, and the value can be any type. |
| expiration | int | No | The validity period of the JWT in seconds.<br>* Note: If not provided, the validity period configured on the corresponding JWT provider will be used. |
| include_derived_short_token | bool | No | Whether to generate a derived short token. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| JwtTokenResponse | object | Yes | The content of the JWT authentication token response. |
| └ authentication_token_id | str | Yes | The authentication token ID. |
| └ consumer_type | str | Yes | The consumer type of the authentication token.<br>* Enum values: `custom` (custom type), `application` (application) |
| └ consumer_id | str | Yes | The consumer ID of the authentication token. |
| └ jwt_content | object | Yes | The content of the JWT authentication token. |
| └└ jwt_value | str | Yes | The JWT content.<br>* Note: Contains sensitive information. |
| └└ derived_short_token | str | No | The derived short token of the JWT.<br>* Note: Has the same effect as the JWT authentication token itself, used to solve the problem of JWT token length incompatibility on certain platforms.<br>* This field itself is also a **sensitive field**. |

### obtain_jwt_authentication_token

Purpose: Retrieve a JWT authentication token by consumer ID and authentication token ID.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| consumer_id | str | Yes | The consumer ID of the authentication token. |
| authentication_token_id | str | Yes | The authentication token ID. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| jwt_content | object | Yes | The content of the JWT authentication token. |
| └ jwt_value | str | Yes | The JWT content.<br>* Note: Contains sensitive information. |
| └ derived_short_token | str | No | The derived short token of the JWT.<br>* Note: Has the same effect as the JWT authentication token itself, used to solve the problem of JWT token length incompatibility on certain platforms.<br>* This field itself is also a **sensitive field**. |

### obtain_jwt_authentication_token_by_derived_short_token

Purpose: Retrieve a JWT authentication token using a derived short token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| derived_short_token | str | Yes | The derived short token of the JWT authentication token. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| jwt_content | object | Yes | The content of the JWT authentication token. |
| └ jwt_value | str | Yes | The JWT content.<br>* Note: Contains sensitive information. |
| └ derived_short_token | str | No | The derived short token of the JWT.<br>* Note: Has the same effect as the JWT authentication token itself, used to solve the problem of JWT token length incompatibility on certain platforms.<br>* This field itself is also a **sensitive field**. |

### list_authentication_tokens

Purpose: List authentication tokens.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| consumer_id | str | Yes | The consumer ID of the authentication token. |
| credential_provider_identifier | str | Yes | The business identifier of the credential provider. |
| next_token | str | No | Pagination token for the next page starting position index. |
| max_results | int | No | Maximum number of records to return in this query. |
| revoked | bool | No | Whether the authentication token has been revoked. |
| expired | bool | No | Whether the authentication token has expired. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| next_token_pageable_response | NextTokenPageableResponse | Yes | Paginated query results. |
| └ entities | List | Yes | List of authentication tokens. |
| └└ instance_id | str | Yes | The IDaaS instance ID. |
| └└ authentication_token_id | str | Yes | The authentication token ID. |
| └└ credential_provider_id | str | Yes | The credential provider identifier. |
| └└ create_time | int | No | The creation time of the authentication token, Unix timestamp. |
| └└ update_time | int | No | The last update time of the authentication token, Unix timestamp. |
| └└ authentication_token_type | str | Yes | The type of the authentication token.<br>* Enum values: `oauth_access_token`, `jwt`. |
| └└ revoked | bool | Yes | Whether the authentication token has been revoked. |
| └└ creator_type | str | Yes | The creator type of the authentication token.<br>* Enum value: `application` |
| └└ creator_id | str | Yes | The creator ID of the authentication token. |
| └└ consumer_type | str | Yes | The consumer type of the authentication token.<br>* Enum values: `custom` (custom type), `application` (application) |
| └└ consumer_id | str | Yes | The consumer ID of the authentication token. |
| └└ expiration_time | int | Yes | The expiration time of the authentication token, Unix timestamp. |
| └ total_count | int | Yes | The total number of authentication token records. |
| └ next_token | str | Yes | Pagination token for the next page starting position index. |
| └ max_results | int | Yes | Maximum number of records returned in this query. |

### validate_authentication_token

Purpose: Validate an authentication token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| token | str | Yes | The plaintext of the authentication token.<br>* Note: Sensitive field<br>* This field can accept either `jwt_content.jwt_value` or `jwt_content.derived_short_token`. Both the JWT token itself and its corresponding derived short token can be used for validation. |
| token_type_hint | str | No | A hint about the type of the token.<br>* Currently not required. |

Response:

| **Parameter** | **Type** | **Always Returned** | **Description** |
| --- | --- | --- | --- |
| active | bool | Yes | Whether the authentication token is still valid. |

### revoke_authentication_token

Purpose: Revoke an authentication token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| token | str | Yes | The plaintext of the authentication token.<br>* Note: Sensitive field<br>* This field can accept either `jwt_content.jwt_value` or `jwt_content.derived_short_token`. Both the JWT token itself and its corresponding derived short token can be used for revocation. |
| token_type_hint | str | No | A hint about the type of the token.<br>* Currently not required. |

Response:
None

### revoke_authentication_token_by_consumer

Purpose: Revoke authentication tokens by consumer ID.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| consumer_id | str | Yes | The consumer ID of the authentication token. |
| credential_provider_identifier | str | Yes | The credential provider identifier. |

Response:
None

### reinstate_authentication_token

Purpose: Reinstate a revoked authentication token.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| token | str | Yes | The plaintext of the authentication token. |
| token_type_hint | str | No | A hint about the type of the token.<br>* Currently not required. |

Response:
None

### reinstate_authentication_token_by_consumer

Purpose: Reinstate authentication tokens by consumer ID.

Request Parameters:

| **Parameter** | **Type** | **Required** | **Description** |
| --- | --- | --- | --- |
| consumer_id | str | Yes | The consumer ID of the authentication token. |
| credential_provider_identifier | str | Yes | The credential provider identifier. |

Response:
None

## Complete Examples

For complete examples, see the `samples/` directory:

### Get API Key

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Get API Key
api_key = pam_client.get_api_key("your-credential-identifier")

print(f"API key obtained {bool(api_key)}")
```

### Get API Key (Based on Token Exchange)

IDaaS supports token exchange capabilities. You can use the Access Token of the M2M client application configured in the user access profile to exchange for the Access Token of a credential, and then obtain the API Key with user identity.

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.core.constants import OAuth2Constants
from cloud_idaas.core.credential import IDaaSCredential
from cloud_idaas.core.implementation import StaticIDaaSCredentialProvider
from cloud_idaas.core.provider import IDaaSCredentialProvider, IDaaSTokenExchangeCredentialProvider
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (auto-load configuration file)
IDaaSCredentialProviderFactory.init()

# Subject token to be exchanged
subject_token = "your-subject-token"

# Create Token Exchange credential provider
token_exchange_provider: IDaaSTokenExchangeCredentialProvider = (
    IDaaSCredentialProviderFactory.get_idaas_token_exchange_credential_provider()
)

# Get credential
credential: IDaaSCredential = token_exchange_provider.get_credential(
    subject_token=subject_token,
    requested_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
    subject_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
)

# Create static credential provider
credential_provider: IDaaSCredentialProvider = (
    StaticIDaaSCredentialProvider.builder()
    .credential(credential)
    .build()
)

# Create PAM Client through static credential provider
pam_client: IDaaSPamClient = (
    IDaaSPamClient.builder()
    .credential_provider(credential_provider)
    .build()
)

# Get API Key
api_key: str = pam_client.get_api_key("your-credential-identifier")

print(f"API key obtained {bool(api_key)}")
```

### Fetch OAuth Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Get OAuth authentication token
# Without optional parameters
token = pam_client.fetch_oauth_authentication_token("your-credential-identifier")
# With optional parameters
# token = pam_client.fetch_oauth_authentication_token(
#     "your-credential-identifier",
#     scope="your-scope"
# )

print("OAuth token received:", bool(token))
```

### Fetch OAuth Authentication Token (2LO, legacy)

The 2LO and 3LO methods are retained for existing callers and are outside the current beta support scope.

Use `fetch_oauth_authentication_token_v2` and explicitly specify the `m2m` flow.

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient, PamClientConstants

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Fetch OAuth authentication token (2LO / M2M)
response = pam_client.fetch_oauth_authentication_token_v2(
    credential_provider_identifier="your-credential-provider-identifier",
    authorization_flow=PamClientConstants.OAUTH_AUTHORIZATION_FLOW_M2M,
)

if response and response.has_oauth_access_token_content():
    print(f"Access token obtained {bool(response.oauth_access_token_content.access_token_value)}")
    print(f"Token Type: {response.oauth_access_token_content.token_type}")
    print(f"Scope: {response.oauth_access_token_content.scope}")
```

### OAuth 3LO Authorization (end-to-end mode, legacy)

`poll_oauth_authentication_token` encapsulates the full 3LO flow: initiate authorization -> notify the authorization URL via callback -> poll and wait for the user to authorize -> retrieve the token. Suitable for Agent / CLI scenarios.

> The 3LO session APIs require a user-auth token, so the PAM client below is built via **token exchange**.

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.core.constants import OAuth2Constants
from cloud_idaas.core.credential import IDaaSCredential
from cloud_idaas.core.implementation import StaticIDaaSCredentialProvider
from cloud_idaas.core.provider import IDaaSCredentialProvider, IDaaSTokenExchangeCredentialProvider
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Obtain a user-auth credential via token exchange
token_exchange_provider: IDaaSTokenExchangeCredentialProvider = (
    IDaaSCredentialProviderFactory.get_idaas_token_exchange_credential_provider()
)
credential: IDaaSCredential = token_exchange_provider.get_credential(
    subject_token="your-subject-token",
    requested_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
    subject_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
)
credential_provider: IDaaSCredentialProvider = (
    StaticIDaaSCredentialProvider.builder().credential(credential).build()
)
pam_client: IDaaSPamClient = (
    IDaaSPamClient.builder().credential_provider(credential_provider).build()
)


# Authorization URL callback: the caller decides how to present it to the end user
def on_authorization_url(authorization_url: str):
    print(f"Please open the following URL in a browser to authorize:\n{authorization_url}")


# Retrieve the OAuth authentication token end-to-end (polling is handled internally)
response = pam_client.poll_oauth_authentication_token(
    credential_provider_identifier="your-oauth-3lo-credential-provider-identifier",
    on_authorization_url=on_authorization_url,
)
# With optional parameters
# response = pam_client.poll_oauth_authentication_token(
#     credential_provider_identifier="your-oauth-3lo-credential-provider-identifier",
#     on_authorization_url=on_authorization_url,
#     scope="your-scope",
#     force_authentication=True,
#     custom_parameters={"access_type": "offline"},
#     max_polling_retries=60,
# )

if response and response.has_oauth_access_token_content():
    print(f"Access token obtained {bool(response.oauth_access_token_content.access_token_value)}")
```

### OAuth 3LO Authorization (atomic mode)

The caller orchestrates the polling logic, which suits scenarios that need custom UI interaction or a custom polling strategy.

```python
import time

from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.core.constants import OAuth2Constants
from cloud_idaas.core.credential import IDaaSCredential
from cloud_idaas.core.implementation import StaticIDaaSCredentialProvider
from cloud_idaas.core.provider import IDaaSCredentialProvider, IDaaSTokenExchangeCredentialProvider
from cloud_idaas.pam_client import IDaaSPamClient, PamClientConstants

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Obtain a user-auth credential via token exchange
token_exchange_provider: IDaaSTokenExchangeCredentialProvider = (
    IDaaSCredentialProviderFactory.get_idaas_token_exchange_credential_provider()
)
credential: IDaaSCredential = token_exchange_provider.get_credential(
    subject_token="your-subject-token",
    requested_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
    subject_token_type=OAuth2Constants.ACCESS_TOKEN_TYPE_VALUE,
)
credential_provider: IDaaSCredentialProvider = (
    StaticIDaaSCredentialProvider.builder().credential(credential).build()
)
pam_client: IDaaSPamClient = (
    IDaaSPamClient.builder().credential_provider(credential_provider).build()
)

credential_provider_identifier = "your-oauth-3lo-credential-provider-identifier"

# 1. Initiate authorization (user_federation flow)
response = pam_client.fetch_oauth_authentication_token_v2(
    credential_provider_identifier=credential_provider_identifier,
    authorization_flow=PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
)

if response is None:
    raise RuntimeError("PAM returned no authorization result")

if response.has_oauth_access_token_content():
    # 2. The token is already available, use it directly
    print(f"Access token obtained {bool(response.oauth_access_token_content.access_token_value)}")
else:
    # 3. User authorization is required: show the URL and poll the session status
    session = response.oauth_authorization_session
    if session is None or not session.session_uri:
        raise RuntimeError("PAM returned no queryable authorization session")
    print(f"Please open the following URL in a browser to authorize:\n{session.authorization_url}")

    for _ in range(PamClientConstants.DEFAULT_MAX_POLLING_RETRIES):
        session_response = pam_client.get_oauth_authorization_session(session.session_uri)
        status = session_response.session_status if session_response else None
        print(f"Authorization session status: {status}")
        if status == PamClientConstants.SESSION_STATUS_COMPLETED:
            break
        if status in (
            PamClientConstants.SESSION_STATUS_FAILED,
            PamClientConstants.SESSION_STATUS_EXPIRED,
        ):
            raise RuntimeError(f"Authorization not completed: {status}")
        time.sleep(PamClientConstants.DEFAULT_POLLING_INTERVAL_SECONDS)
    else:
        raise TimeoutError("Authorization session polling limit reached")

    # 4. Authorization completed, fetch the token again
    final = pam_client.fetch_oauth_authentication_token_v2(
        credential_provider_identifier=credential_provider_identifier,
        authorization_flow=PamClientConstants.OAUTH_AUTHORIZATION_FLOW_USER_FEDERATION,
    )
    if final is None or not final.has_oauth_access_token_content():
        raise RuntimeError("PAM returned no access token after authorization")
    print(f"Access token obtained {bool(final.oauth_access_token_content.access_token_value)}")
```

### Generate JWT Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient, JwtContent, JwtTokenResponse

# Initialize (automatically load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

audiences = ["audience1", "audience2"]

# Generate JWT authentication token
# Without optional parameters
jwt_token_response: JwtTokenResponse = pam_client.generate_jwt_authentication_token(
    "credential-provider-identifier",
    "subject",
    audiences
)
# With optional parameters
# custom_claims = {"key": "value"}
# jwt_token_response: JwtTokenResponse = pam_client.generate_jwt_authentication_token(
#     "credential-provider-identifier",
#     "subject",
#     audiences,
#     issuer="issuer",
#     custom_claims=custom_claims,
#     expiration=3600,
#     include_derived_short_token=True
# )

print(f"Authentication Token Id: {jwt_token_response.authentication_token_id}")
print(f"Consumer Type: {jwt_token_response.consumer_type}")
print(f"Consumer ID: {jwt_token_response.consumer_id}")
print(f"JWT obtained {bool(jwt_token_response.jwt_content.jwt_value)}")
```

### Obtain JWT Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (auto-load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Obtain JWT authentication token by consumer ID and authentication token ID
jwt_content = pam_client.obtain_jwt_authentication_token(
    "your-consumer-id",
    "your-authentication-token-id"
)

print(f"JWT obtained {bool(jwt_content.jwt_value)}")
```

### Obtain JWT Authentication Token by Derived Short Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Obtain JWT authentication token by derived short token
jwt_content = pam_client.obtain_jwt_authentication_token_by_derived_short_token(
    "your-derived-short-token"
)

print(f"JWT obtained {bool(jwt_content.jwt_value)}")
```

### List Authentication Tokens

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient, AuthenticationToken, NextTokenPageableResponse

# Initialize (auto-load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Query authentication token list
# Without optional parameters
tokens: NextTokenPageableResponse[AuthenticationToken] = pam_client.list_authentication_tokens(
    "consumer-id",
    "credential-provider-id"
)
# With optional parameters
# tokens: NextTokenPageableResponse[AuthenticationToken] = pam_client.list_authentication_tokens(
#     "consumer-id",
#     "credential-provider-id",
#     next_token=None,
#     max_results=10,
#     revoked=False,
#     expired=False
# )

print(f"Total Count: {tokens.total_count}")
print(f"Next Token: {tokens.next_token}")
print(f"Max Results: {tokens.max_results}")
authentication_tokens = tokens.entities
for authentication_token in authentication_tokens:
    print(authentication_token.authentication_token_id)
    print(authentication_token.authentication_token_type)
    print(authentication_token.consumer_id)
    print(authentication_token.consumer_type)
    print(authentication_token.creator_id)
    print(authentication_token.creator_type)
    print(authentication_token.credential_provider_id)
```

### Validate Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (auto-load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Validate authentication token
# Without optional parameters
is_valid = pam_client.validate_authentication_token("your-token")
# With optional parameters
# is_valid = pam_client.validate_authentication_token(
#     "your-token",
#     token_type_hint="your-token-type-hint"
# )

print(f"Token is valid: {is_valid}")
```

### Revoke Specified Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Revoke the specified authentication token
# Without optional parameters
pam_client.revoke_authentication_token("your-token")
# With optional parameters
# pam_client.revoke_authentication_token(
#     "your-token",
#     token_type_hint="your-token-type-hint"
# )
```

### Revoke Authentication Token by Consumer

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Revoke authentication token by consumer
pam_client.revoke_authentication_token_by_consumer(
    "consumer-id",
    "credential-provider-id"
)
```

### Reinstate Revoked Authentication Token

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically load configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Reinstate the revoked authentication token
# Without optional parameters
pam_client.reinstate_authentication_token("your-token")
# With optional parameters
# pam_client.reinstate_authentication_token(
#     "your-token",
#     token_type_hint="your-token-type-hint"
# )
```

### Reinstate Authentication Token by Consumer

```python
from cloud_idaas.core import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient

# Initialize (automatically loads configuration file)
IDaaSCredentialProviderFactory.init()

# Create PAM Client
pam_client = IDaaSPamClient()

# Reinstate authentication token by consumer
pam_client.reinstate_authentication_token_by_consumer(
    "consumer-id",
    "credential-provider-id"
)
```

## Support and Feedback

- **Email**: cloudidaas@list.alibaba-inc.com
- **Issue Feedback**: Please submit an Issue if you have any questions or suggestions

## Maintainers

See [Releasing](RELEASING.md) for the GitHub and PyPI release steps.

## License

This project is licensed under the [Apache License 2.0](LICENSE).
