# Security policy for OnSIP MCP

## Reporting a vulnerability

Use the repository's private security reporting option if enabled. Otherwise contact
the maintainers privately through [Rosen Advertising](https://rosenadvertising.com/).
Include the affected version, transport, impact and reproduction steps using synthetic data.
Keep credentials, real client data, private URLs and raw logs out of reports and public issues.

## Deployment

Use the latest reviewed version with a dedicated least-privilege account. Keep credentials
in a protected process environment. Rotate exposed credentials at the vendor.
Treat returned content as untrusted data. Call detail records can include phone numbers and contact history. Audit events use a destination fingerprint. The vendor uses query parameters for portal authentication. Disable URL logging in any intermediary.

Use local stdio for a single trusted client. Streamable HTTP has no built-in authentication
or TLS. Keep it on loopback or place it behind an authenticated TLS proxy on a private
network. Host and origin checks do not establish a caller's identity.

Click-to-call sends one real call setup request without opening a portal session. The server checks `confirm=true`, the source SIP address and destination domain. Verify the destination with the operator. Never automatically repeat a call with an uncertain outcome.
