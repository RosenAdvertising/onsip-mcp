from __future__ import annotations

import importlib.metadata
import logging

import httpx
import pytest
import respx
from mcp import Client
from mcp.types import TextContent

from onsip_mcp.client import OnSipClient
from onsip_mcp.config import Settings
from onsip_mcp.server import create_server

SESSION_XML = """\
<Result><SessionCreate><Session><SessionId>session-tool</SessionId></Session></SessionCreate></Result>
"""


@pytest.mark.anyio
async def test_list_call_detail_records_tool_makes_mocked_round_trip(settings: Settings) -> None:
    cdr_response = """\
<Result><CdrBrowse><Cdrs><Cdr><CdrId>42</CdrId><Duration>90</Duration></Cdr></Cdrs></CdrBrowse></Result>
"""
    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=cdr_response),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            server = create_server(OnSipClient(settings, http_client=http_client))
            async with Client(server, raise_exceptions=True) as mcp_client:
                result = await mcp_client.call_tool(
                    "list_call_detail_records",
                    {"start_cdr_id": 42, "end_cdr_id": 43, "limit": 10},
                )

    assert route.call_count == 2
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["action"] == "CdrBrowse"
    assert result.structured_content["records"] == [{"CdrId": "42", "Duration": "90"}]


@pytest.mark.anyio
async def test_initiate_click_to_call_tool_makes_one_unauthenticated_round_trip(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="onsip_mcp.audit")
    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            return_value=httpx.Response(
                200,
                text="<Result><CallSetup><Status>Accepted</Status></CallSetup></Result>",
            )
        )
        async with httpx.AsyncClient() as http_client:
            server = create_server(OnSipClient(settings, http_client=http_client))
            async with Client(server, raise_exceptions=True) as mcp_client:
                result = await mcp_client.call_tool(
                    "initiate_click_to_call",
                    {
                        "from_address": "reception@firm.example",
                        "to_address": "+12125550100@firm.example",
                        "confirm": True,
                    },
                )

    assert route.call_count == 1
    query = route.calls[0].request.url.params
    assert query["Action"] == "CallSetup"
    assert "SessionId" not in query
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content == {
        "action": "CallSetup",
        "confirmed": True,
        "from_address": "reception@firm.example",
        "to_address": "+12125550100@firm.example",
        "response": {"Result": {"CallSetup": {"Status": "Accepted"}}},
    }
    assert "+12125550100" not in caplog.text
    assert "destination_sha256=" in caplog.text


@pytest.mark.anyio
async def test_click_to_call_requires_confirmation_without_http(settings: Settings) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        async with httpx.AsyncClient() as http_client:
            server = create_server(OnSipClient(settings, http_client=http_client))
            async with Client(server, raise_exceptions=True) as mcp_client:
                result = await mcp_client.call_tool(
                    "initiate_click_to_call",
                    {
                        "from_address": "reception@firm.example",
                        "to_address": "+12125550100@firm.example",
                        "confirm": False,
                    },
                )

    assert len(router.calls) == 0
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert "confirm=true" in result.content[0].text


@pytest.mark.parametrize(
    ("from_address", "to_address", "expected_error"),
    [
        (
            "unapproved@firm.example",
            "+12125550100@firm.example",
            "ONSIP_ALLOWED_FROM_ADDRESSES",
        ),
        (
            "reception@firm.example",
            "+12125550100@outside.example",
            "ONSIP_ALLOWED_DESTINATION_DOMAINS",
        ),
    ],
)
@pytest.mark.anyio
async def test_click_to_call_enforces_tenant_allowlists_without_http(
    settings: Settings,
    from_address: str,
    to_address: str,
    expected_error: str,
) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        async with httpx.AsyncClient() as http_client:
            server = create_server(OnSipClient(settings, http_client=http_client))
            async with Client(server, raise_exceptions=True) as mcp_client:
                result = await mcp_client.call_tool(
                    "initiate_click_to_call",
                    {
                        "from_address": from_address,
                        "to_address": to_address,
                        "confirm": True,
                    },
                )

    assert len(router.calls) == 0
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert expected_error in result.content[0].text


@pytest.mark.anyio
async def test_server_declares_2026_07_28_protocol_version(settings: Settings) -> None:
    async with httpx.AsyncClient() as http_client:
        server = create_server(OnSipClient(settings, http_client=http_client))
        async with Client(server, raise_exceptions=True) as mcp_client:
            assert str(mcp_client.protocol_version) == "2026-07-28"
            discover = mcp_client.session.discover_result
            assert discover is not None
            assert "2026-07-28" in [str(version) for version in discover.supported_versions]

    assert importlib.metadata.version("mcp") == "2.3.0"


@pytest.mark.anyio
async def test_tool_catalog_has_described_parameters_and_one_line_descriptions(
    settings: Settings,
) -> None:
    async with httpx.AsyncClient() as http_client:
        server = create_server(OnSipClient(settings, http_client=http_client))
        async with Client(server, raise_exceptions=True) as mcp_client:
            tools = await mcp_client.list_tools()

    assert {tool.name for tool in tools.tools} == {
        "list_call_detail_records",
        "initiate_click_to_call",
    }
    for tool in tools.tools:
        assert tool.description
        assert "\n" not in tool.description
        for schema in tool.input_schema["properties"].values():
            assert schema["description"]
