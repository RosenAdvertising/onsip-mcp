"""Exercise real MCP sessions and the vendor client against synthetic HTTP responses."""

from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import httpx
from mcp import Client
from mcp.types import TextContent

from onsip_mcp.client import OnSipClient
from onsip_mcp.config import Settings
from onsip_mcp.discovery import METADATA
from onsip_mcp.server import create_server

ENV = {
    "ONSIP_USERNAME": "test-user",
    "ONSIP_PASSWORD": "test-password",
    "ONSIP_ORGANIZATION_ID": "org-1",
    "ONSIP_ALLOWED_FROM_ADDRESSES": "desk@firm.example",
    "ONSIP_ALLOWED_DESTINATION_DOMAINS": "firm.example",
}
SAMPLES = {
    "list_call_detail_records": {"start_cdr_id": 8812342, "end_cdr_id": 8812343, "limit": 1},
}
PROMPTS = {
    "intake_review": {"start_cdr_id": "42", "end_cdr_id": "43"},
    "duration_review": {"start_cdr_id": "42", "end_cdr_id": "43"},
    "record_reconciliation": {"start_cdr_id": "42", "end_cdr_id": "43"},
}
READ = "list_call_detail_records"
EXAMPLE = {
    "records": [{"CdrId": "8812342", "Duration": "247"}],
    "returned_count": 1,
    "truncated": False,
}
STATUS = {
    "AUTH_FAILED": 401,
    "PERMISSION_DENIED": 403,
    "NOT_FOUND": 404,
    "VALIDATION_ERROR": 400,
    "RATE_LIMITED": 429,
    "UPSTREAM_ERROR": 503,
    "UNSUPPORTED": 501,
}


@asynccontextmanager
async def offline_session(contract):
    mutations = []
    failure = None

    def vendor(request):
        action = request.url.params["Action"]
        if request.method != "GET" or action not in {"SessionCreate", "CdrBrowse"}:
            mutations.append(request)
            raise AssertionError("Unexpected phone action")
        if action == "SessionCreate":
            return httpx.Response(200, text="<Result><SessionId>test-session</SessionId></Result>")
        if failure:
            return failure(request)
        low = int(request.url.params["StartCdrId"])
        high = int(request.url.params.get("EndCdrId", "47"))
        records = []
        # 40-46 back the scenarios; 8812342 backs the README example.
        for key, duration in [(40, 30), (42, 90), (43, 0), (44, None), (46, 45), (8812342, 247)]:
            if low <= key < high:
                field = "" if duration is None else f"<Duration>{duration}</Duration>"
                records.append(f"<Cdr><CdrId>{key}</CdrId>{field}</Cdr>")
        return httpx.Response(200, text="<Result>" + "".join(records) + "</Result>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(vendor)) as http:
        settings = replace(Settings.from_env(ENV), max_retries=0)
        server = create_server(OnSipClient(settings, http_client=http))
        async with Client(server, cache=None) as client:

            async def error_probe(code, marker):
                nonlocal failure

                def reject(request):
                    detail = f"Authorization: Bearer {marker} https://vendor.invalid/{marker}"
                    if code == "TIMEOUT":
                        raise httpx.ReadTimeout(detail, request=request)
                    return httpx.Response(STATUS[code], text=detail)

                failure = reject
                try:
                    result = await client.call_tool(READ, SAMPLES[READ])
                    assert result.is_error and not mutations
                    assert isinstance(result.content[0], TextContent)
                    # Remove only the SDK's fixed tool-name envelope.
                    return result.content[0].text.removeprefix(f"Error executing tool {READ}: ")
                finally:
                    failure = None

            yield SimpleNamespace(
                server=server,
                client=client,
                metadata=METADATA,
                prompt_samples=PROMPTS,
                tool_samples=SAMPLES,
                mutations=mutations,
                error_probe=error_probe,
                stdio=contract["package"] + ".server:main",
                stdio_env=ENV,
            )
