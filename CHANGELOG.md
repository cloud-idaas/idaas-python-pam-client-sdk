# Changelog

## 0.0.8b0

- With `cloud-idaas-core>=0.0.10b0`, expose validated PAM error codes and request IDs, including `X-IDaaS-Request-Id`. A gateway 200 response with `code=401` and no business payload maps to a 401 client error.
- **Migration** — Use `status_code` or `classify_error(exc)` for routing failures. A service code such as `service_unavailable` can replace a fallback such as `PamServerError`. Keep PAM API calls free of automatic retries, including STS queries. A retryable classification leaves the decision to the caller.
- Preserve the exact User-Agent selected before signing through final dispatch with Tea OpenAPI 0.4.8 and 0.4.9. Keep Bearer authentication, other clients and shared Core requests isolated. No Tea pin or tighter dependency range is required.
- The independent `latest` regression in `idaas-sdk-integration-tests/harness/tea_latest.py` resolves the newest compatible stable Tea version and records the version loaded, alongside both fixed versions.

## 0.0.7b0

- Standardize User-Agent with the initiating SDK first, independent package versions, runtime and OS details, and a 512-byte header budget.
- Require cloud-idaas-core 0.0.10b0 for primary SDK identification.
- Sanitize diagnostic labels and fall back safely for invalid overrides; keep shared Core token requests isolated from downstream components.
- Send the IDaaS User-Agent without the official Alibaba Cloud client prefix.

- Require Core 0.0.9b0 or later.
- Preserve eligible Retry-After diagnostics with Core 0.0.9b0. When a response has duplicate Retry-After fields, ignore the hint and retain the HTTP error. Callers control PAM API retries.

## 0.0.6b0

- Validate raw cloud STS responses with the shared Core validator before generated model conversion. Reject explicit invalid or expired Unix and timezone-aware ISO deadlines while preserving omitted optional fields and Tencent `expiredTime`.
- Preserve per-call raw response isolation, cleanup, safe errors and existing API key behavior.
- Use scoped package discovery, exclude OpenSpec/development materials from distributions, and gate publishing on regression tests, builds and matching version tags.
