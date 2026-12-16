from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
import respx

from onsip_mcp.client import (
    OnSipAPIError,
    OnSipAuthenticationError,
    OnSipClient,
    OnSipResponseError,
    cdr_id_windows,
    parse_xml_response,
)
from onsip_mcp.config import Settings


def test_xml_response_rejects_document_type_declarations() -> None:
    with pytest.raises(OnSipResponseError, match="OnSIP returned invalid XML"):
        parse_xml_response("<!DOCTYPE Result><Result/>")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            '<!DOCTYPE Result [<!ENTITY a "ha"><!ENTITY b "&a;&a;">'
            '<!ENTITY c "&b;&b;">]><Result>&c;</Result>',
            id="bounded-billion-laughs",
        ),
        "<!DoCtYpE Result><Result/>",
        '<!EnTiTy a "ha"><Result/>',
    ],
)
def test_declarations_rejected_before_parsing(document: str, encoding: str) -> None:
    # Exercise HTTPX's default text decoding when the upstream omits the charset.
    response = httpx.Response(200, content=document.encode(encoding))
    for body in (response.text, response.content):
        with (
            patch("onsip_mcp.client._BoundedXMLParser") as parser,
            patch("onsip_mcp.client._ResponseTree") as tree,
            pytest.raises(OnSipResponseError, match="invalid XML"),
        ):
            parse_xml_response(body)
        parser.assert_not_called()
        tree.assert_not_called()


def test_xml_accepts_depth_64_and_escaped_text() -> None:
    document = "<Result>" * 64 + "Café &amp; tea" + "</Result>" * 64
    for body in (document, document.encode("utf-16")):
        root, _ = parse_xml_response(body)
        assert "".join(root.itertext()) == "Café & tea"


SESSION_XML = """\
<Result><SessionCreate><Session><SessionId>session-123</SessionId></Session></SessionCreate></Result>
"""


def cdr_xml(*ids: int) -> str:
    records = "".join(
        f"<Cdr><CdrId>{cdr_id}</CdrId><Caller>caller-{cdr_id}</Caller></Cdr>" for cdr_id in ids
    )
    return f"<Result><CdrBrowse><Cdrs>{records}</Cdrs></CdrBrowse></Result>"


CDR_WITH_CONTEXT_XML = (
    "<Result><Context>"
    "<Action><IsCompleted>true</IsCompleted></Action>"
    "<Request><Parameters>"
    "<Parameter><Name>Action</Name><Value>CdrBrowse</Value></Parameter>"
    "<Parameter><Name>SessionId</Name><Value>session-123</Value></Parameter>"
    "</Parameters></Request>"
    '<Session SessionId="session-123"><IsEstablished>true</IsEstablished>'
    "<SessionId>session-123</SessionId></Session>"
    "</Context>"
    "<CdrBrowse><Cdrs><Cdr><CdrId>10</CdrId><Caller>caller-10</Caller></Cdr></Cdrs></CdrBrowse>"
    "</Result>"
)


@pytest.mark.anyio
async def test_client_happy_path_authenticates_and_returns_cdrs(settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=cdr_xml(10, 11)),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(settings, http_client=http_client)
            result = await client.list_call_detail_records(
                start_cdr_id=10,
                end_cdr_id=12,
                limit=100,
            )

    assert route.call_count == 2
    auth_query = route.calls[0].request.url.params
    assert auth_query["Action"] == "SessionCreate"
    assert auth_query["Username"] == settings.username
    assert auth_query["Password"] == settings.password
    cdr_query = route.calls[1].request.url.params
    assert cdr_query["Action"] == "CdrBrowse"
    assert cdr_query["SessionId"] == "session-123"
    assert cdr_query["OrganizationId"] == settings.organization_id
    assert cdr_query["OrderBy"] == "CdrId"
    assert result["returned_count"] == 2
    assert result["records"] == [
        {"CdrId": "10", "Caller": "caller-10"},
        {"CdrId": "11", "Caller": "caller-11"},
    ]
    assert result["next_start_cdr_id"] == 12


@pytest.mark.anyio
async def test_cdr_browse_envelope_does_not_return_the_session_id(settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=CDR_WITH_CONTEXT_XML),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(settings, http_client=http_client)
            result = await client.list_call_detail_records(
                start_cdr_id=10,
                end_cdr_id=12,
                limit=100,
            )

    assert "session-123" not in json.dumps(result)
    envelopes = result["response_envelopes"]
    assert isinstance(envelopes, list) and len(envelopes) == 1
    envelope = envelopes[0]
    assert isinstance(envelope, dict)
    response = envelope["Result"]
    assert isinstance(response, dict)
    context = response["Context"]
    assert isinstance(context, dict)
    assert context["Session"] == {
        "@attributes": {"SessionId": "[redacted]"},
        "IsEstablished": "true",
        "SessionId": "[redacted]",
    }
    assert result["records"] == [{"CdrId": "10", "Caller": "caller-10"}]


@pytest.mark.anyio
async def test_client_surfaces_vendor_authentication_failure_without_url(
    settings: Settings,
) -> None:
    vendor_message = "The username or password is invalid"
    with respx.mock(assert_all_called=True) as router:
        router.get(settings.base_url).mock(
            return_value=httpx.Response(
                401, text=f"<Result><Error>{vendor_message}</Error></Result>"
            )
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(settings, http_client=http_client)
            with pytest.raises(OnSipAuthenticationError) as exc_info:
                await client.list_call_detail_records(
                    start_cdr_id=0,
                    end_cdr_id=10,
                    limit=10,
                )

    message = str(exc_info.value)
    assert message.startswith("AUTH_FAILED:")
    assert vendor_message not in message
    assert "HTTP 401" in message
    assert settings.password not in message
    assert settings.base_url not in message


@pytest.mark.anyio
async def test_client_retries_429_and_honors_retry_after(settings: Settings) -> None:
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(
                    429,
                    text="<Result><Error>Slow down</Error></Result>",
                    headers={"Retry-After": "1.5"},
                ),
                httpx.Response(200, text=cdr_xml(1)),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(settings, http_client=http_client, sleep=record_sleep)
            result = await client.list_call_detail_records(
                start_cdr_id=1,
                end_cdr_id=2,
                limit=10,
            )

    assert route.call_count == 3
    assert delays == [1.5]
    assert result["returned_count"] == 1


@pytest.mark.anyio
async def test_client_paginates_across_verified_cdr_id_ranges(settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=cdr_xml(1)),
                httpx.Response(200, text=cdr_xml(1001, 1500)),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(settings, http_client=http_client)
            result = await client.list_call_detail_records(
                start_cdr_id=1,
                end_cdr_id=1501,
                limit=100,
            )

    cdr_queries = [call.request.url.params for call in route.calls[1:]]
    assert [(query["StartCdrId"], query["EndCdrId"]) for query in cdr_queries] == [
        ("1", "1001"),
        ("1001", "1501"),
    ]
    assert result["returned_count"] == 3
    assert result["next_start_cdr_id"] == 1501
    envelopes = result["response_envelopes"]
    assert isinstance(envelopes, list) and len(envelopes) == 2


def test_cdr_id_windows_are_inclusive_exclusive() -> None:
    assert list(cdr_id_windows(5, 12, 3)) == [(5, 8), (8, 11), (11, 12)]


@pytest.mark.parametrize(
    "body",
    [
        "<Result>" * 65 + "</Result>" * 65,
        '<!DOCTYPE Result [<!ENTITY item "test-hidden">]><Result>&item;</Result>',
        '<!DOCTYPE Result SYSTEM "urn:example:test-hidden"><Result/>',
    ],
)
def test_rejects_nested_and_entity_responses_without_echoing_input(body: str) -> None:
    with pytest.raises(OnSipResponseError, match="UPSTREAM_ERROR") as error:
        parse_xml_response(body)
    assert "test-hidden" not in str(error.value)


def test_xml_error_cannot_be_returned_as_a_successful_response():
    with pytest.raises(OnSipAPIError, match="UPSTREAM_ERROR") as error:
        parse_xml_response("<Result><Error>private detail</Error></Result>")
    assert "private detail" not in str(error.value)
