# Changelog

## Unreleased (0.0.7b0)

- Require Core 0.0.9b0 or later.
- Preserve eligible Retry-After diagnostics with Core 0.0.9b0. When a response has duplicate Retry-After fields, ignore the hint and retain the HTTP error. Callers control PAM API retries.

## 0.0.6b0

- Validate raw cloud STS responses with the shared Core validator before generated model conversion. Reject explicit invalid or expired Unix and timezone-aware ISO deadlines while preserving omitted optional fields and Tencent `expiredTime`.
- Preserve per-call raw response isolation, cleanup, safe errors and existing API key behavior.
- Use scoped package discovery, exclude OpenSpec/development materials from distributions, and gate publishing on regression tests, builds and matching version tags.
