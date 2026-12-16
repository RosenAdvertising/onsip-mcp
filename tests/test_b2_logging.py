"""Credentials must not reach logs, and only OnSIP read actions may be retried.

OnSIP sends the portal username and password in the SessionCreate query string
and the session id in every later query. httpx logs each request URL at INFO,
and the MCP SDK logs the text of a failed tool call, so both paths are checked
here with a fake credential set.

Every fake value is generated at import time, so no credential-like literal is
written in this file.
"""

from __future__ import annotations

import html
import logging
import re
import secrets
from urllib.parse import quote, quote_plus, urlencode

import httpx
import pytest
import respx
from mcp import Client

from onsip_mcp.client import (
    REDACTED,
    OnSipAPIError,
    OnSipClient,
    OnSipResponseError,
    _redact,
    parse_xml_response,
)
from onsip_mcp.config import Settings
from onsip_mcp.server import create_server


def _fake(*separators: str) -> str:
    """Build a throwaway value: random hex pieces joined by the given characters."""
    pieces = [secrets.token_hex(4) for _ in range(len(separators) + 1)]
    return "".join(
        piece + separator for piece, separator in zip(pieces, (*separators, ""), strict=True)
    )


FAKE_USER = _fake()
FAKE_PASS = _fake()
FAKE_SESSION = _fake()
FAKE_VALUES = (FAKE_USER, FAKE_PASS, FAKE_SESSION)
# Values carrying the characters that URL and XML escaping change.
SPECIAL_USER = _fake("@")
SPECIAL_PASS = _fake(" ", "&")
MIXED_SECRET = _fake("@", " ", "&", "/", "<", ">", '"', "'")
UNRELATED = _fake()

SESSION_XML = (
    "<Result><SessionCreate><Session>"
    f"<SessionId>{FAKE_SESSION}</SessionId>"
    "</Session></SessionCreate></Result>"
)
CDR_XML = (
    "<Result><CdrBrowse><Cdrs><Cdr><CdrId>7</CdrId><Duration>12</Duration></Cdr></Cdrs>"
    "</CdrBrowse></Result>"
)


@pytest.fixture
def fake_settings() -> Settings:
    return _settings(FAKE_USER, FAKE_PASS)


def _settings(user: str, passphrase: str) -> Settings:
    return Settings(
        username=user,
        password=passphrase,
        organization_id="org-123",
        allowed_from_addresses=frozenset({"reception@firm.example"}),
        allowed_destination_domains=frozenset({"firm.example"}),
        retry_base_delay_seconds=0.0,
    )


def _log_text(caplog: pytest.LogCaptureFixture) -> str:
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
    return "\n".join(formatter.format(record) for record in caplog.records)


def _spellings(value: str) -> set[str]:
    """Raw, percent-encoded and HTML-escaped spellings of a value."""
    return {value, quote(value), quote(value, safe=""), quote_plus(value), html.escape(value)}


def _assert_no_values(text: str, values: tuple[str, ...]) -> None:
    for value in values:
        for spelling in _spellings(value):
            assert spelling not in text, f"{spelling} leaked"


def _assert_no_fake_values(text: str) -> None:
    _assert_no_values(text, FAKE_VALUES)


def _echo(fields: dict[str, str]) -> str:
    """Repeat request fields the way a vendor error does: name, equals sign, value."""
    return " ".join(f"{name}={value}" for name, value in fields.items())


def _error_xml(message: str) -> str:
    return f"<Result><Error>{message}</Error></Result>"


async def _call_cdr_tool(settings: Settings) -> str:
    """Call the read tool through the SDK and return the tool result text."""
    async with httpx.AsyncClient() as http_client:
        server = create_server(OnSipClient(settings, http_client=http_client))
        async with Client(server) as mcp_client:
            result = await mcp_client.call_tool(
                "list_call_detail_records",
                {"start_cdr_id": 1, "end_cdr_id": 8, "limit": 10},
            )
    return "\n".join(getattr(block, "text", "") for block in result.content)


@pytest.mark.anyio
async def test_request_logging_does_not_expose_credentials(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with respx.mock(assert_all_called=True) as router:
        route = router.get(fake_settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(200, text=CDR_XML),
            ]
        )
        await _call_cdr_tool(fake_settings)

    # The fake values really were on the wire, so absence from the logs is meaningful.
    assert route.calls[0].request.url.params["Username"] == FAKE_USER
    assert route.calls[0].request.url.params["Password"] == FAKE_PASS
    assert route.calls[1].request.url.params["SessionId"] == FAKE_SESSION
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_vendor_error_echoing_credentials_is_redacted(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    echo = _error_xml("Bad login " + _echo({"Username": FAKE_USER, "Password": FAKE_PASS}))
    with respx.mock(assert_all_called=True) as router:
        router.get(fake_settings.base_url).mock(return_value=httpx.Response(401, text=echo))
        tool_text = await _call_cdr_tool(fake_settings)

    assert "HTTP 401" in tool_text
    _assert_no_fake_values(tool_text)
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_vendor_error_echoing_percent_encoded_credentials_is_redacted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(SPECIAL_USER, SPECIAL_PASS)
    caplog.set_level(logging.DEBUG)
    query = urlencode({"Username": SPECIAL_USER, "Password": SPECIAL_PASS}, quote_via=quote)
    echoed_url = f"https://www.jnctn.com/restapi?{query}"
    with respx.mock(assert_all_called=True) as router:
        router.get(settings.base_url).mock(
            return_value=httpx.Response(400, text=_error_xml(echoed_url))
        )
        tool_text = await _call_cdr_tool(settings)

    # The percent-encoded form really was echoed, so its absence is meaningful.
    assert quote(SPECIAL_PASS, safe="") in echoed_url
    for text in (tool_text, _log_text(caplog)):
        _assert_no_values(text, (SPECIAL_USER, SPECIAL_PASS))


@pytest.mark.anyio
async def test_authenticated_vendor_error_echoing_session_id_is_redacted(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    echo = _error_xml("Bad request " + _echo({"SessionId": FAKE_SESSION}))
    with respx.mock(assert_all_called=True) as router:
        router.get(fake_settings.base_url).mock(
            side_effect=[httpx.Response(200, text=SESSION_XML), httpx.Response(400, text=echo)]
        )
        tool_text = await _call_cdr_tool(fake_settings)

    assert "HTTP 400" in tool_text
    _assert_no_fake_values(tool_text)
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_truncated_session_create_body_is_not_echoed(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    truncated = SESSION_XML.removesuffix("</SessionCreate></Result>")
    with respx.mock(assert_all_called=True) as router:
        router.get(fake_settings.base_url).mock(return_value=httpx.Response(200, text=truncated))
        tool_text = await _call_cdr_tool(fake_settings)

    assert "invalid XML" in tool_text
    _assert_no_fake_values(tool_text)
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_invalid_xml_after_login_does_not_echo_session_id(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    body = "<Result><CdrBrowse>" + _echo({"SessionId": FAKE_SESSION})
    with respx.mock(assert_all_called=True) as router:
        router.get(fake_settings.base_url).mock(
            side_effect=[httpx.Response(200, text=SESSION_XML), httpx.Response(200, text=body)]
        )
        tool_text = await _call_cdr_tool(fake_settings)

    assert "invalid XML" in tool_text
    _assert_no_fake_values(tool_text)
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_network_error_text_carrying_the_url_never_reaches_logs(
    fake_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    query = urlencode({"Username": FAKE_USER, "Password": FAKE_PASS})
    hostile = httpx.ConnectError(f"GET https://www.jnctn.com/restapi?{query} failed")
    with respx.mock(assert_all_called=True) as router:
        router.get(fake_settings.base_url).mock(side_effect=hostile)
        tool_text = await _call_cdr_tool(fake_settings)

    assert "network request failed" in tool_text
    _assert_no_fake_values(tool_text)
    _assert_no_fake_values(_log_text(caplog))


@pytest.mark.anyio
async def test_session_create_is_sent_once_on_server_error(fake_settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(fake_settings.base_url).mock(
            return_value=httpx.Response(503, text="<Result><Error>down</Error></Result>")
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(fake_settings, http_client=http_client)
            with pytest.raises(OnSipAPIError):
                await client.list_call_detail_records(start_cdr_id=1, end_cdr_id=8, limit=10)

    assert route.call_count == 1
    assert route.calls[0].request.url.params["Action"] == "SessionCreate"


@pytest.mark.anyio
async def test_click_to_call_is_sent_once_on_server_error(fake_settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(fake_settings.base_url).mock(
            return_value=httpx.Response(503, text="<Result><Error>down</Error></Result>")
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(fake_settings, http_client=http_client)
            with pytest.raises(OnSipAPIError):
                await client.initiate_click_to_call(
                    from_address="reception@firm.example", to_address="5551234@firm.example"
                )

    assert route.call_count == 1
    assert route.calls[0].request.url.params["Action"] == "CallSetup"


@pytest.mark.anyio
async def test_click_to_call_is_sent_once_on_rate_limit(fake_settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(fake_settings.base_url).mock(
            return_value=httpx.Response(429, text="<Result><Error>slow</Error></Result>")
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(fake_settings, http_client=http_client)
            with pytest.raises(OnSipAPIError):
                await client.initiate_click_to_call(
                    from_address="reception@firm.example", to_address="5551234@firm.example"
                )

    assert route.call_count == 1


@pytest.mark.anyio
async def test_read_action_still_retries_server_errors(fake_settings: Settings) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.get(fake_settings.base_url).mock(
            side_effect=[
                httpx.Response(200, text=SESSION_XML),
                httpx.Response(503, text="<Result><Error>down</Error></Result>"),
                httpx.Response(200, text=CDR_XML),
            ]
        )
        async with httpx.AsyncClient() as http_client:
            client = OnSipClient(fake_settings, http_client=http_client)
            result = await client.list_call_detail_records(start_cdr_id=7, end_cdr_id=8, limit=10)

    assert route.call_count == 3
    assert [call.request.url.params["Action"] for call in route.calls] == [
        "SessionCreate",
        "CdrBrowse",
        "CdrBrowse",
    ]
    assert result["returned_count"] == 1


def _lower_escapes(text: str) -> str:
    return re.sub(r"%[0-9A-F]{2}", lambda match: match.group().lower(), text)


def _mixed_case_escapes(text: str) -> str:
    """Lower-case every second percent-escape so one value mixes both hex cases."""
    seen: list[str] = []

    def flip(match: re.Match[str]) -> str:
        seen.append(match.group())
        return match.group().lower() if len(seen) % 2 == 0 else match.group()

    return re.sub(r"%[0-9A-F]{2}", flip, text)


def _references(text: str, template: str, *, everything: bool = False) -> str:
    """Spell characters as numeric references: every one, or only the non-alphanumerics."""
    return "".join(
        template.format(ord(char)) if everything or not char.isalnum() else char for char in text
    )


def _mixed_spellings(text: str) -> str:
    """Spell consecutive characters raw, as a lower-case percent-escape, then as a reference."""
    spellers = (
        lambda char: char,
        lambda char: quote(char, safe="").lower(),
        lambda char: f"&#{ord(char)};",
    )
    return "".join(spellers[index % 3](char) for index, char in enumerate(text))


def _secret_spellings(secret: str) -> dict[str, str]:
    escaped = html.escape(secret)
    return {
        "raw": secret,
        "quote": quote(secret),
        "quote-safe-empty": quote(secret, safe=""),
        "quote-plus": quote_plus(secret),
        "percent-lower": _lower_escapes(quote(secret, safe="")),
        "percent-lower-default-safe": _lower_escapes(quote(secret)),
        "percent-mixed-case": _mixed_case_escapes(quote(secret, safe="")),
        "plus-lower": _lower_escapes(quote_plus(secret)),
        "html-raw": escaped,
        "html-apos-decimal": escaped.replace("&#x27;", "&#39;"),
        "html-apos-named": escaped.replace("&#x27;", "&apos;"),
        "html-quote": html.escape(quote(secret)),
        "html-quote-safe-empty": html.escape(quote(secret, safe="")),
        "html-quote-plus": html.escape(quote_plus(secret)),
        "reference-decimal": _references(secret, "&#{};"),
        "reference-decimal-padded": _references(secret, "&#{:05d};"),
        "reference-hex-lower": _references(secret, "&#x{:x};"),
        "reference-hex-upper": _references(secret, "&#x{:X};"),
        "reference-every-character": _references(secret, "&#{};", everything=True),
        "html5-named": secret.replace("@", "&commat;").replace("/", "&sol;"),
        "mixed-spellings": _mixed_spellings(secret),
    }


SECRET_SPELLINGS = _secret_spellings(MIXED_SECRET)
NON_ASCII_SECRET = _fake() + "é"
NON_ASCII_SPELLINGS = {
    "raw": NON_ASCII_SECRET,
    "quote": quote(NON_ASCII_SECRET),
    "percent-lower": _lower_escapes(quote(NON_ASCII_SECRET)),
    "reference-decimal": _references(NON_ASCII_SECRET, "&#{};", everything=True),
    "reference-hex": _references(NON_ASCII_SECRET, "&#x{:x};", everything=True),
    "named": NON_ASCII_SECRET.replace("é", "&eacute;"),
}


@pytest.mark.parametrize("spelling", list(SECRET_SPELLINGS.values()), ids=list(SECRET_SPELLINGS))
def test_redact_removes_every_spelling_of_a_secret(spelling: str) -> None:
    text = f"upstream said {spelling} while handling {UNRELATED}"
    assert _redact(text, [MIXED_SECRET]) == f"upstream said {REDACTED} while handling {UNRELATED}"


@pytest.mark.parametrize(
    "spelling", list(NON_ASCII_SPELLINGS.values()), ids=list(NON_ASCII_SPELLINGS)
)
def test_redact_removes_every_spelling_of_a_non_ascii_secret(spelling: str) -> None:
    text = f"upstream said {spelling} while handling {UNRELATED}"
    assert _redact(text, [NON_ASCII_SECRET]) == (
        f"upstream said {REDACTED} while handling {UNRELATED}"
    )


def test_redact_handles_each_secret_in_its_own_spelling() -> None:
    text = (
        f"user {_lower_escapes(quote(SPECIAL_USER))} "
        f"pass {html.escape(SPECIAL_PASS)} session {quote_plus(FAKE_SESSION)}"
    )
    result = _redact(text, [SPECIAL_USER, None, "", SPECIAL_PASS, FAKE_SESSION])
    assert result == f"user {REDACTED} pass {REDACTED} session {REDACTED}"


def test_redact_leaves_unrelated_text_and_lone_escapes_untouched() -> None:
    # A partial secret, a bare percent-escape and a bare entity are not the secret.
    text = f"{UNRELATED} {MIXED_SECRET[:8]} a%2Fb &amp; &lt;tag&gt; &#38; {MIXED_SECRET[-8:]} +"
    assert _redact(text, [MIXED_SECRET]) == text


def test_redact_skips_empty_and_missing_secrets() -> None:
    text = f"{UNRELATED} stays as it is"
    assert _redact(text, [None, ""]) == text


def test_redact_removes_a_secret_that_contains_another() -> None:
    # A password that starts with the username must not keep its tail after redaction.
    longer = FAKE_USER + _fake("&")
    text = f"user {FAKE_USER} pass {quote_plus(longer)} raw {longer} session {FAKE_SESSION}"
    # Same order as OnSipClient._secrets(): username, password, session id.
    result = _redact(text, [FAKE_USER, longer, FAKE_SESSION])
    assert result == f"user {REDACTED} pass {REDACTED} raw {REDACTED} session {REDACTED}"


def test_invalid_xml_body_with_xml_escaped_secret_is_redacted() -> None:
    body = "<Result><Error>" + html.escape(MIXED_SECRET)
    with pytest.raises(OnSipResponseError) as raised:
        parse_xml_response(body)

    assert "invalid XML" in str(raised.value)
    assert "UPSTREAM_ERROR" in str(raised.value)
    assert "<Result>" not in str(raised.value)
    _assert_no_values(str(raised.value), (MIXED_SECRET,))
