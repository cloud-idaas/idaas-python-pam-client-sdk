# Changelog

## Unreleased

- Validate raw cloud STS responses with the shared Core validator before generated model conversion. Reject explicit invalid or expired Unix and timezone-aware ISO deadlines while preserving omitted optional fields and Tencent `expiredTime`.
- Preserve per-call raw response isolation, cleanup, safe errors and existing API key behavior.
- Use scoped package discovery, exclude OpenSpec/development materials from distributions, and gate publishing on regression tests, builds and matching version tags. Prepare PAM Client 0.0.6b0 with a minimum Core version of 0.0.8b0.
