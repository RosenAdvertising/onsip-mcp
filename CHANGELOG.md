# Changelog

## 0.2.0 (unreleased)

- Validate programmatic API URL overrides before sending portal credentials. Require HTTPS and reject embedded credentials, queries and fragments.
- Add display titles and explicit effect hints to 2 tools. Existing tool names and inputs are preserved.
- Add three workflow prompts, registry-based capabilities, workflow guides and safety guidance.
- Replace upstream error details with public error codes and recovery instructions.
- Parse vendor XML with a bounded standard-library tree builder that rejects document types and nesting beyond 64 levels.
- Remove source addresses and destination domains from call audit messages.
- Add offline checks for discovery, stdio, response redaction and the worked example.

## 0.1.0

Initial OnSIP tool set.
