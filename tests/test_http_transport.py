"""In-process Streamable HTTP checks against create_serve_app()."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import respx
from mcp import Client

from onsip_mcp.client import OnSipClient
from onsip_mcp.config import Settings
from onsip_mcp.server import (
    STREAMABLE_HTTP_TRANSPORT,
    _host,
    _requested_transport,
    create_serve_app,
    create_server,
    main,
)

PROTOCOL_VERSION = "2026-07-28"
PROTOCOL_VERSION_META_KEY = "io.modelcontextprotocol/protocolVersion"
CLIENT_CAPABILITIES_META_KEY = "io.modelcontextprotocol/clientCapabilities"
CLIENT_INFO_META_KEY = "io.modelcontextprotocol/clientInfo"
SERVER_INFO_META_KEY = "io.modelcontextprotocol/serverInfo"
SESSION_XML = """\
<Result><SessionCreate><Session><SessionId>session-http</SessionId></Session></SessionCreate></Result>
"""
CDR_XML = """\
<Result><CdrBrowse><Cdrs><Cdr><CdrId>42</CdrId><Duration>90</Duration></Cdr></Cdrs></CdrBrowse></Result>
"""


def _install_vendor_env(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("ONSIP_USERNAME", settings.username)
    monkeypatch.setenv("ONSIP_PASSWORD", settings.password)
    monkeypatch.setenv("ONSIP_ORGANIZATION_ID", settings.organization_id)
    monkeypatch.setenv(
        "ONSIP_ALLOWED_FROM_ADDRESSES",
        ",".join(sorted(settings.allowed_from_addresses)),
    )
    monkeypatch.setenv(
        "ONSIP_ALLOWED_DESTINATION_DOMAINS",
        ",".join(sorted(settings.allowed_destination_domains)),
    )
    monkeypatch.delenv("ONSIP_MCP_TRANSPORT", raising=False)


def _modern_body(
    method: str,
    params: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    request_params = dict(params or {})
    request_params["_meta"] = {
        PROTOCOL_VERSION_META_KEY: PROTOCOL_VERSION,
        CLIENT_CAPABILITIES_META_KEY: {},
        CLIENT_INFO_META_KEY: {"name": "onsip-http-test", "version": "0"},
    }
    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "mcp-protocol-version": PROTOCOL_VERSION,
        "mcp-method": method,
    }
    if method == "tools/call":
        headers["mcp-name"] = str(request_params["name"])
    return headers, {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": request_params,
    }


def _json_body(response: httpx.Response) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line.removeprefix("data:").strip())
        raise AssertionError(response.text)
    return response.json()


def _result(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    payload = _json_body(response)
    assert payload["jsonrpc"] == "2.0"
    return payload["result"]


async def _post(
    app: Any,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    base_url: str = "http://127.0.0.1:8080",
    origin: str | None = None,
    accept: str | None = None,
    session_id: str | None = None,
) -> httpx.Response:
    headers, body = _modern_body(method, params)
    if accept is not None:
        headers["accept"] = accept
    if origin is not None:
        headers["origin"] = origin
    if session_id is not None:
        headers["mcp-session-id"] = session_id
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
        return await client.post("/mcp", headers=headers, json=body)


@pytest.mark.anyio
async def test_tools_list_matches_stdio_server(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_HOST", "127.0.0.1")
    async with httpx.AsyncClient() as http_client:
        stdio = create_server(OnSipClient(settings, http_client=http_client))
        async with Client(stdio) as mcp_client:
            listed = await mcp_client.list_tools()

    app = create_serve_app()
    async with app.router.lifespan_context(app):
        response = await _post(app, "tools/list")

    result = _result(response)
    assert "mcp-session-id" not in response.headers
    http_tools = result["tools"]
    assert [tool["name"] for tool in http_tools] == [tool.name for tool in listed.tools]
    assert {tool["name"]: tool["inputSchema"] for tool in http_tools} == {
        tool.name: tool.input_schema for tool in listed.tools
    }


@pytest.mark.anyio
async def test_read_tool_runs_against_vendor_mocks(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=CDR_XML),
            ]
        )
        app = create_serve_app()
        async with app.router.lifespan_context(app):
            response = await _post(
                app,
                "tools/call",
                {
                    "name": "list_call_detail_records",
                    "arguments": {"start_cdr_id": 42, "end_cdr_id": 43, "limit": 10},
                },
            )

    assert route.call_count == 2
    result = _result(response)
    assert result["isError"] is False
    assert result["structuredContent"]["action"] == "CdrBrowse"
    assert result["structuredContent"]["records"] == [{"CdrId": "42", "Duration": "90"}]


@pytest.mark.anyio
async def test_responses_share_no_mcp_session(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    app = create_serve_app()
    async with app.router.lifespan_context(app):
        first = await _post(app, "tools/list")
        second = await _post(app, "tools/list", session_id="not-a-session")

    assert first.status_code == 200
    assert second.status_code == 200
    assert "mcp-session-id" not in first.headers
    assert "mcp-session-id" not in second.headers
    assert _result(first)["tools"] == _result(second)["tools"]


@pytest.mark.anyio
async def test_stateless_lifespan_runs_once(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    starts = 0
    real_create_server = create_server

    def counting_server(client: OnSipClient):
        nonlocal starts
        mcp = real_create_server(client)
        original = mcp._lowlevel_server.lifespan

        @asynccontextmanager
        async def wrapped(app: Any) -> AsyncIterator[Any]:
            nonlocal starts
            starts += 1
            async with original(app) as context:
                yield context

        mcp._lowlevel_server.lifespan = wrapped
        return mcp

    monkeypatch.setattr("onsip_mcp.server.create_server", counting_server)
    app = create_serve_app()
    async with app.router.lifespan_context(app):
        first = await _post(app, "tools/list")
        second = await _post(app, "tools/list")

    assert first.status_code == 200
    assert second.status_code == 200
    assert starts == 1


def test_bogus_transport_names_both_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONSIP_MCP_TRANSPORT", "bogus")

    with pytest.raises(SystemExit) as exit_info:
        main()

    message = str(exit_info.value)
    assert "ONSIP_MCP_TRANSPORT" in message
    assert "stdio" in message
    assert STREAMABLE_HTTP_TRANSPORT in message


def test_default_transport_is_stdio(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    calls: list[dict[str, Any]] = []

    class _Server:
        def run(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr("onsip_mcp.server.OnSipClient", lambda _settings: object())
    monkeypatch.setattr("onsip_mcp.server.create_server", lambda _client: _Server())

    main()

    assert calls == [{"transport": "stdio"}]


def test_requested_transport_is_stripped_and_lowercased(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONSIP_MCP_TRANSPORT", "  Streamable-HTTP ")

    assert _requested_transport() == STREAMABLE_HTTP_TRANSPORT


@pytest.mark.anyio
async def test_allowed_hosts_reject_other_host_and_bad_origin(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_HOST", "10.1.2.3")
    monkeypatch.setenv("ONSIP_MCP_ALLOWED_HOSTS", "mcp.example")
    monkeypatch.setenv("ONSIP_MCP_ALLOWED_ORIGINS", "https://app.example")
    app = create_serve_app()
    async with app.router.lifespan_context(app):
        other_host = await _post(app, "tools/list", base_url="http://evil.example")
        bad_origin = await _post(
            app,
            "tools/list",
            base_url="http://mcp.example",
            origin="https://evil.example",
        )
        allowed = await _post(
            app,
            "tools/list",
            base_url="http://mcp.example",
            origin="https://app.example",
        )

    assert other_host.status_code == 421
    assert bad_origin.status_code == 403
    assert allowed.status_code == 200


def test_non_loopback_host_without_allowed_hosts_exits(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_HOST", "10.1.2.3")
    monkeypatch.delenv("ONSIP_MCP_ALLOWED_HOSTS", raising=False)

    with pytest.raises(SystemExit, match="ONSIP_MCP_ALLOWED_HOSTS"):
        create_serve_app()


@pytest.mark.anyio
async def test_get_and_delete_are_405_and_discover_names_version(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    app = create_serve_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8080"
        ) as client:
            headers = {"mcp-protocol-version": PROTOCOL_VERSION}
            get_response = await client.get("/mcp", headers=headers)
            delete_response = await client.delete("/mcp", headers=headers)
        discover = await _post(app, "server/discover")

    assert get_response.status_code == 405
    assert delete_response.status_code == 405
    result = _result(discover)
    assert PROTOCOL_VERSION in result["supportedVersions"]
    server_info = result["_meta"][SERVER_INFO_META_KEY]
    assert server_info["version"]
    assert server_info["name"] == "OnSIP"
    assert server_info["title"] == "OnSIP"


@pytest.mark.anyio
async def test_default_response_mode_requires_sse_accept(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    app = create_serve_app()
    async with app.router.lifespan_context(app):
        response = await _post(app, "tools/list", accept="application/json")

    assert response.status_code == 406


def test_non_integer_port_exits(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_TRANSPORT", STREAMABLE_HTTP_TRANSPORT)
    monkeypatch.setenv("PORT", "nope")

    with pytest.raises(SystemExit, match="PORT"):
        main()


def test_http_mode_names_missing_vendor_variable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ONSIP_MCP_TRANSPORT", STREAMABLE_HTTP_TRANSPORT)
    for name in (
        "ONSIP_USERNAME",
        "ONSIP_PASSWORD",
        "ONSIP_ORGANIZATION_ID",
        "ONSIP_ALLOWED_FROM_ADDRESSES",
        "ONSIP_ALLOWED_DESTINATION_DOMAINS",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit) as exit_info:
        main()

    assert exit_info.value.code == 2
    assert "ONSIP_USERNAME" in capsys.readouterr().err


@pytest.mark.parametrize("raw_transport", ["", " \t "])
def test_empty_transport_selects_stdio(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    raw_transport: str,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_TRANSPORT", raw_transport)
    assert _requested_transport() == "stdio"
    calls: list[dict[str, Any]] = []

    class _Server:
        def run(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr("onsip_mcp.server.OnSipClient", lambda _settings: object())
    monkeypatch.setattr("onsip_mcp.server.create_server", lambda _client: _Server())

    main()

    assert calls == [{"transport": "stdio"}]


@pytest.mark.parametrize("raw_host", ["", " \t "])
def test_empty_host_defaults_to_loopback(
    monkeypatch: pytest.MonkeyPatch,
    raw_host: str,
) -> None:
    monkeypatch.setenv("ONSIP_MCP_HOST", raw_host)

    assert _host() == "127.0.0.1"


def test_uppercase_localhost_is_not_loopback(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    _install_vendor_env(monkeypatch, settings)
    monkeypatch.setenv("ONSIP_MCP_HOST", "LOCALHOST")
    monkeypatch.delenv("ONSIP_MCP_ALLOWED_HOSTS", raising=False)

    with pytest.raises(SystemExit, match="ONSIP_MCP_ALLOWED_HOSTS"):
        create_serve_app()


def test_server_import_survives_missing_distribution_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.metadata
    import importlib.util
    from pathlib import Path

    def version(distribution_name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(distribution_name)

    monkeypatch.setattr(importlib.metadata, "version", version)
    # The SDK is already imported. Loading this file again checks the server's
    # own import-time version lookup; a fresh process also executes httpx2's.
    server_path = Path(__file__).resolve().parents[1] / "onsip_mcp" / "server.py"
    spec = importlib.util.spec_from_file_location("onsip_mcp_server_version_probe", server_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.create_server is not None
