<p align="center"><a href="https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-banner&utm_campaign=onsip-mcp"><img src="https://image.rosenadvertising.com/datalink/readme-banner-v2.png" alt="DataLink by Rosen Advertising. Ask about hosting." width="100%"></a></p>

# OnSIP MCP server

Intake teams can use this Model Context Protocol (MCP) server to review OnSIP call history and place approved calls.

Fetch a single call-detail record and its `Duration`. `start_cdr_id` is inclusive and `end_cdr_id` is exclusive, so this range covers exactly one record ID. Get a starting record ID (OnSIP's `CdrId`) from an authorized OnSIP portal operator. When a result is `truncated`, start the next request at its `next_start_cdr_id`.

MCP tool call (your MCP client sends this; it isn't a standalone Python script)

```python
list_call_detail_records(start_cdr_id=8812342, end_cdr_id=8812343, limit=1)
```

Example response excerpt

```json
{
  "records": [
    {
      "CdrId": "8812342",
      "Duration": "247"
    }
  ],
  "returned_count": 1,
  "truncated": false
}
```

The server returns `Duration` exactly as OnSIP sends it, as a string with no unit attached, and doesn't convert it. Before you compare durations, check one record against the same call in the OnSIP portal to confirm the unit.

## What it does

- **Call-detail records** — retrieve call-detail records for intake attribution, auditing and cost review, by CDR ID range, up to 500 records per request.
- **Click-to-call** — ring an approved firm SIP address and connect it to an approved destination, only with `confirm=true`, an allowlisted source address and an allowlisted destination domain.
- **Audit trail** — the server writes audit events to stderr for validated click-to-call attempts, confirmation and allowlist refusals, accepted requests and OnSIP failures. The destination address is represented by a truncated SHA-256 fingerprint. The log omits source addresses and destination domains.

## Scope and limits

**2 tools** (1 read-only, 1 write) · **3 prompts** · **4 resources**

A portal user with call record permissions can look up records by ID. The only write places a call and may incur charges. The server cannot delete records, retrieve recordings or edit routing. Reads default to 100 records and return at most 500. Open-ended ranges and interrupted requests can yield incomplete results. The server targets MCP 2026-07-28 with Python SDK `mcp>=2.3,<3`.

With `end_cdr_id` set, `list_call_detail_records` splits the lookup into ranges of at most 1,000 IDs. OnSIP doesn't document a page-size parameter. Without an end ID, OnSIP can send a large response before the server applies the 500-record limit. Each result includes `returned_count`, `truncated` and `next_start_cdr_id` for pagination.

## Install

- Python 3.10+
- An OnSIP account and a least-privileged portal user with call-detail record access
- An MCP client such as Claude Desktop

Install [uv](https://docs.astral.sh/uv/), then clone the repository and install its locked dependencies.

```bash
git clone https://github.com/RosenAdvertising/onsip-mcp.git
cd onsip-mcp
uv sync --locked
```

### Configuration

The server uses an OnSIP portal username and password to request call records from the OnSIP Admin API at `https://www.jnctn.com/restapi`. Use a portal account with only the permissions needed for CDR access. Click-to-call places a real call.

Copy the example, replace the placeholders and start the server.

```bash
cp -n .env.example .env && chmod 600 .env
# Replace the placeholders in .env.
uv run --locked --env-file .env onsip-mcp
```

The last command starts the stdio server and waits for an MCP client. The server reads its settings only from its process environment and does not load a `.env` file itself. `.env` is ignored by Git. All five variables are required, and the server never supplies credential defaults.

The server won't start without both click-to-call allowlists, even if you only read call history. For example, set `ONSIP_ALLOWED_FROM_ADDRESSES=reception@yourdomain.onsip.com` and `ONSIP_ALLOWED_DESTINATION_DOMAINS=yourdomain.onsip.com`. To reach a phone number, the destination address uses the form `telephone-number@yourdomain.onsip.com`, so your own OnSIP domain must be on the destination list.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `ONSIP_USERNAME` | Yes | none | Ordinary OnSIP web-portal login. |
| `ONSIP_PASSWORD` | Yes | none | That portal user's password. |
| `ONSIP_ORGANIZATION_ID` | Yes | none | Fixed organization/PBX identifier used for every CDR request. |
| `ONSIP_ALLOWED_FROM_ADDRESSES` | Yes | none | Comma-separated firm SIP addresses permitted to originate click-to-call. Values are trimmed and matched case-insensitively. |
| `ONSIP_ALLOWED_DESTINATION_DOMAINS` | Yes | none | Comma-separated SIP domains through which destinations may be reached. Values are trimmed and matched case-insensitively. |

## Connect a client

Replace `/absolute/path/to/onsip-mcp` with the absolute path of your checkout. Keep the populated `.env` readable only by the server user. Restart the client after changing its configuration.

### Claude Desktop

Add this entry to `claude_desktop_config.json`.

```json
{
  "mcpServers": {
    "onsip": {
      "command": "uv",
      "args": [
        "run",
        "--locked",
        "--directory",
        "/absolute/path/to/onsip-mcp",
        "--env-file",
        "/absolute/path/to/onsip-mcp/.env",
        "onsip-mcp"
      ]
    }
  }
}
```

### Claude Code

```sh
claude mcp add onsip -- uv run --locked --directory "/absolute/path/to/onsip-mcp" --env-file "/absolute/path/to/onsip-mcp/.env" onsip-mcp
```

### Cursor

Add this entry to `~/.cursor/mcp.json`.

```json
{
  "mcpServers": {
    "onsip": {
      "command": "uv",
      "args": [
        "run",
        "--locked",
        "--directory",
        "/absolute/path/to/onsip-mcp",
        "--env-file",
        "/absolute/path/to/onsip-mcp/.env",
        "onsip-mcp"
      ]
    }
  }
}
```

### Codex

Add this entry to `~/.codex/config.toml`.

```toml
[mcp_servers.onsip]
command = "uv"
args = ["run", "--locked", "--directory", "/absolute/path/to/onsip-mcp", "--env-file", "/absolute/path/to/onsip-mcp/.env", "onsip-mcp"]
```

## Verify

From the repository root, run these tests to check discovery, the example lookup and stdio with mocked API responses.

```sh
uv run --locked pytest -q
```

To confirm that your client started the server, open its tool list. Tool discovery runs locally and doesn't contact OnSIP. To check your OnSIP access, run `list_call_detail_records` with record IDs from your own organization in place of the example IDs. That lookup contacts OnSIP and requires an authorized account.

## Tools

<!-- tools:start -->
| Tool | Effect | What it does |
| --- | --- | --- |
| `list_call_detail_records` | Read | Retrieves call-detail records through `GET /restapi?Action=CdrBrowse`, from an inclusive starting ID up to an optional exclusive ending ID. Returns up to `limit` records (1 to 500, default 100) with OnSIP's original field names. |
| `initiate_click_to_call` | Write | Rings a firm SIP address and connects it to a destination through `GET /restapi?Action=CallSetup`. Requires `confirm=true`, an allowlisted source address and an allowlisted destination domain. |
<!-- tools:end -->

## Prompts

<!-- prompts:start -->
| Prompt | Inputs | Task |
| --- | --- | --- |
| `intake_review` | `start_cdr_id`, `end_cdr_id` | Identify records that may warrant an intake follow-up. |
| `duration_review` | `start_cdr_id`, `end_cdr_id` | Summarize reported durations and missing values. |
| `record_reconciliation` | `start_cdr_id`, `end_cdr_id` | Check a bounded range for duplicate or missing record IDs. |
<!-- prompts:end -->

## Resources

<!-- resources:start -->
| Resource | What it contains |
| --- | --- |
| `onsip://capabilities` | Live tool effects, counts, pagination and prompt arguments as JSON. |
| `onsip://guide/workflows` | Identifier lookup, filters and examples. |
| `onsip://reference/workflows` | The same workflow guide. |
| `onsip://reference/safety` | Access requirements, side effects and error recovery. |
<!-- resources:end -->

## Safety

Click-to-call sends one call setup request without opening a portal session. The server checks `confirm=true`, the source SIP address and the destination domain. Confirm the destination with the operator. If the outcome is unclear, check whether the call connected before trying again. An automatic retry could place a second call. Your client controls approvals and OnSIP controls access.

### HTTP mode

Stdio is the default. Streamable HTTP is stateless at `/mcp`.

> **This endpoint has no authentication or TLS.** Anyone who can reach it can run read and write tools with the server's access. Keep the loopback default or use an authenticated TLS proxy on a private network. Host and origin allowlists do not authenticate direct callers. Set connection and idle timeouts on the proxy.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ONSIP_MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http` (case-insensitive). An empty value selects `stdio`. |
| `ONSIP_MCP_HOST` | `127.0.0.1` | Bind address. `127.0.0.1`, `localhost` and `::1` use the SDK's built-in Host and Origin checks. Any other value requires `ONSIP_MCP_ALLOWED_HOSTS`. Matching is exact and case-sensitive. |
| `PORT` | `8080` | HTTP port (integer). A non-integer or empty value stops the process. |
| `ONSIP_MCP_ALLOWED_HOSTS` | unset | Comma-separated `Host` header values accepted on a non-loopback bind, such as `mcp.example.com:8080` or `mcp.example.com:*`. |
| `ONSIP_MCP_ALLOWED_ORIGINS` | unset | Comma-separated `Origin` values accepted on a non-loopback bind, such as `https://client.example.com`. Requests without an `Origin` header are accepted. |

```sh
ONSIP_MCP_TRANSPORT=streamable-http uv run --locked --env-file .env onsip-mcp
```

Connect the client to `http://127.0.0.1:8080/mcp`. Set OnSIP credentials in the server environment.

## Security and privacy

The server sends requests to OnSIP using credentials from its process environment. Results reach the connected client and may persist in its history. Call detail records can include phone numbers and contact history. Audit events use a destination fingerprint. OnSIP's API takes portal credentials as query parameters, so turn off URL logging on any proxy between this server and OnSIP. Returned text may contain untrusted input. Keep secrets and records out of logs and bug reports. API errors include a code and a suggested fix. They omit the raw response and URL. See [SECURITY.md](SECURITY.md) for private reporting.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Authentication or permission failure | Check the credentials, account scope and requested record. |
| Server missing in the client | Check the absolute paths and make sure the client can launch `uv`. |
| Rate limit | Pause for at least a minute before another read. Only record reads retry throttling and server errors, up to three retries with waits capped at 30 seconds. Session creation and call setup run once. |
| Unexpected JSON token | Keep stdout reserved for MCP. Send diagnostics to stderr. |
| HTTP connection refused or rejected | Check the transport, bind address, port and allowed hosts. |
| Incomplete results | The workflow guide lists page limits. Compare those limits with the number of records returned. |

## Development

The test suite covers MCP discovery, protocol negotiation, HTTP transport and [ten example queries](evals/scenarios.xml). It uses mocked API responses, so you can run the tests and lint checks without an account.

```sh
uv sync --locked
uv run --locked pytest -q
uv run --locked ruff check .
```

See [CHANGELOG.md](CHANGELOG.md) for interface changes. For bug reports, include steps to reproduce the issue with fictional data.

## License

[MIT](LICENSE)

Built and maintained by [Rosen Advertising](https://rosenadvertising.com/).<br>
Ask about hosting with [DataLink](https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-footer&utm_campaign=onsip-mcp).
