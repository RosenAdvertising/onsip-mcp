"""Thin asynchronous client for OnSIP's action-style Admin API."""

from __future__ import annotations

import asyncio
import functools
import html.entities
import logging
import re
from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from xml.etree.ElementTree import Element, ParseError, TreeBuilder, XMLParser

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from onsip_mcp.config import Settings
from onsip_mcp.errors import http_error, network_error

# OnSIP takes the portal username and password, then the session id, in the query string.
# httpx logs every request URL at INFO, so keep it and httpcore quiet below WARNING.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

JSONValue = None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
Sleep = Callable[[float], Awaitable[None]]
RETRYABLE_STATUS_CODES = frozenset({429, *range(500, 600)})
DEFAULT_LIST_LIMIT = 100
MAX_LIST_LIMIT = 500
MAX_RETRY_DELAY_SECONDS = 30
# Every OnSIP action is an HTTP GET, so the method cannot say whether a repeat is safe.
# Only the read action is retried; SessionCreate and CallSetup are sent once.
IDEMPOTENT_ACTIONS = frozenset({"CdrBrowse"})
REDACTED = "[redacted]"


class OnSipError(ToolError):
    """Anticipated OnSIP failure returned to the MCP caller.

    MCP SDK 2.3 shows a tool exception's text only when it is a ToolError.
    Vendor and validation failures are anticipated, so they stay visible.
    """


class OnSipAPIError(OnSipError):
    """Raised when OnSIP rejects an API request."""


class OnSipAuthenticationError(OnSipAPIError):
    """Raised when OnSIP rejects the configured portal credentials."""


class OnSipResponseError(OnSipError):
    """Raised when OnSIP returns a response the client cannot interpret."""


class OnSipValidationError(OnSipError):
    """A local validation failure with no request or vendor details."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"VALIDATION_ERROR: Invalid input. {reason}.")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _element_value(element: Element) -> JSONValue:
    children = list(element)
    attributes: dict[str, JSONValue] = {
        _local_name(key): value for key, value in element.attrib.items()
    }
    text = (element.text or "").strip()
    if not children:
        if attributes:
            value: dict[str, JSONValue] = {"@attributes": attributes}
            if text:
                value["#text"] = text
            return value
        return text

    grouped: defaultdict[str, list[JSONValue]] = defaultdict(list)
    for child in children:
        grouped[_local_name(child.tag)].append(_element_value(child))

    result: dict[str, JSONValue] = {
        name: values[0] if len(values) == 1 else values for name, values in grouped.items()
    }
    if attributes:
        result["@attributes"] = attributes
    if text:
        result["#text"] = text
    return result


@functools.cache
def _named_references() -> dict[str, tuple[str, ...]]:
    """Map a character to every HTML named reference that spells it, longest first."""
    names: defaultdict[str, list[str]] = defaultdict(list)
    for name, text in html.entities.html5.items():
        if len(text) == 1:
            names[text].append(name)
    return {char: tuple(sorted(found, key=len, reverse=True)) for char, found in names.items()}


def _character_pattern(char: str) -> str:
    """Regex for one secret character in every spelling a vendor echo can carry.

    The spellings are an XML or HTML reference (every name listed in ``html.entities.html5``,
    or decimal or hex, with the hex digits in either case), a UTF-8 percent-escape in either
    hex case, ``+`` for a space, and the raw character.
    """
    forms = [re.escape(f"&{name}") for name in _named_references().get(char, ())]
    forms.append(f"&#0*{ord(char)};")
    forms.append(f"(?i:&#x0*{ord(char):x};)")
    forms.append("".join(f"(?i:%{byte:02x})" for byte in char.encode("utf-8")))
    if char == " ":
        forms.append(re.escape("+"))
    forms.append(re.escape(char))
    return f"(?:{'|'.join(forms)})"


def _redact(text: str, secrets: Iterable[str | None]) -> str:
    """Replace each secret in every spelling an echo can carry, so error text cannot leak it.

    Characters match independently, so one value can mix raw, ``quote``, ``quote_plus``,
    lower-case percent-escape and XML or HTML-escaped spellings and still be removed.
    Longer secrets go first, so a secret that contains another (a password that starts
    with the username) is removed whole instead of leaving its remainder.
    """
    present = [secret for secret in secrets if secret]
    for secret in sorted(present, key=len, reverse=True):
        pattern = re.compile("".join(_character_pattern(char) for char in secret))
        text = pattern.sub(REDACTED, text)
    return text


def _redact_json(value: JSONValue, secrets: tuple[str | None, ...]) -> JSONValue:
    """Return a copy of a parsed response with every secret removed from its strings.

    Response envelopes go back to the MCP client, and OnSIP can echo the SessionId
    (and other request parameters) inside the envelope's Context block.
    """
    if isinstance(value, str):
        return _redact(value, secrets)
    if isinstance(value, list):
        return [_redact_json(item, secrets) for item in value]
    if isinstance(value, dict):
        return _redact_object(value, secrets)
    return value


def _redact_object(
    value: dict[str, JSONValue], secrets: tuple[str | None, ...]
) -> dict[str, JSONValue]:
    return {key: _redact_json(item, secrets) for key, item in value.items()}


def _reject_xml_declarations(body: str | bytes) -> None:
    """Scan before constructing the parser. A doctype callback can fire too late."""
    if isinstance(body, bytes):
        encoding = "utf-16" if body.startswith((BOM_UTF16_LE, BOM_UTF16_BE)) else "utf-8"
        body = body.decode(encoding, errors="replace")
    # UTF-16 without a declared charset can leave NULs between ASCII characters.
    if re.search(r"<!(?:DOCTYPE|ENTITY)", body.replace("\x00", ""), re.IGNORECASE | re.ASCII):
        raise ParseError("Document type and entity declarations are forbidden")


class _ResponseTree(TreeBuilder):
    """Bound nesting before recursive conversion and retain a fallback DTD check."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ParseError("Document types are forbidden")

    def start(self, tag: str, attrs: dict[str, str]) -> Element:
        self.depth += 1
        if self.depth > 64:
            raise ParseError("XML nesting exceeds the service limit")
        return super().start(tag, attrs)

    def end(self, tag: str) -> Element:
        self.depth -= 1
        return super().end(tag)


class _BoundedXMLParser(XMLParser):
    """Always enforce the response tree's depth limit and doctype rejection."""

    def __init__(self) -> None:
        super().__init__(target=_ResponseTree())


def _parse_xml(body: str | bytes) -> Element:
    _reject_xml_declarations(body)
    parser = _BoundedXMLParser()
    parser.feed(body)
    return parser.close()


def parse_xml_response(body: str | bytes) -> tuple[Element, dict[str, JSONValue]]:
    """Parse OnSIP's default XML response without assuming an action schema."""
    try:
        root = _parse_xml(body)
    except (ParseError, LookupError, ValueError):
        raise OnSipResponseError(
            "UPSTREAM_ERROR: OnSIP returned invalid XML. Check service availability."
        ) from None
    # An action can return an XML error envelope with a successful HTTP status.
    if _local_name(root.tag) == "Error" or any(_local_name(node.tag) == "Error" for node in root):
        raise OnSipAPIError("UPSTREAM_ERROR: OnSIP rejected the action. Check account access.")
    return root, {_local_name(root.tag): _element_value(root)}


def _session_id(root: Element) -> str | None:
    for element in root.iter():
        if _local_name(element.tag) == "SessionId" and element.text and element.text.strip():
            return element.text.strip()
        if _local_name(element.tag) == "Session":
            for key, value in element.attrib.items():
                if _local_name(key) == "SessionId" and value.strip():
                    return value.strip()
    return None


def _cdr_records(root: Element) -> list[dict[str, JSONValue]]:
    records: list[dict[str, JSONValue]] = []
    for element in root.iter():
        direct_children = list(element)
        if any(_local_name(child.tag) == "CdrId" for child in direct_children):
            value = _element_value(element)
            if isinstance(value, dict):
                records.append(value)
    return records


def cdr_id_windows(start_cdr_id: int, end_cdr_id: int, window: int) -> Iterator[tuple[int, int]]:
    """Yield verified inclusive/exclusive CDR ID ranges of a bounded size."""
    if start_cdr_id < 0:
        raise OnSipValidationError("StartCdrId must be zero or greater")
    if end_cdr_id <= start_cdr_id:
        raise OnSipValidationError("EndCdrId must be greater than StartCdrId")
    if window < 1:
        raise OnSipValidationError("CDR ID window must be at least 1")
    cursor = start_cdr_id
    while cursor < end_cdr_id:
        window_end = min(cursor + window, end_cdr_id)
        yield cursor, window_end
        cursor = window_end


class OnSipClient:
    """Authenticate and execute the two OnSIP actions the server uses."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.timeout_seconds,
            follow_redirects=False,
        )
        self._owns_http_client = http_client is None
        self._sleep = sleep
        self._session_id_value: str | None = None
        self._session_lock = asyncio.Lock()

    async def __aenter__(self) -> OnSipClient:
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the internally owned HTTP connection pool."""
        if self._owns_http_client:
            await self._http.aclose()

    async def _send(self, action: str, parameters: Mapping[str, str]) -> httpx.Response:
        request_parameters = {"Action": action, **parameters}
        can_retry = action in IDEMPOTENT_ACTIONS
        for attempt in range(self.settings.max_retries + 1):
            try:
                response = await self._http.get(self.settings.base_url, params=request_parameters)
            except httpx.RequestError as exc:
                raise OnSipAPIError(
                    network_error(isinstance(exc, httpx.TimeoutException))
                ) from None
            response.extensions["retried"] = attempt > 0
            if response.status_code not in RETRYABLE_STATUS_CODES or not can_retry:
                return response
            if attempt == self.settings.max_retries:
                return response
            retry_after = response.headers.get("Retry-After", "").strip()
            try:
                delay = float(retry_after) if retry_after else 0.0
            except ValueError:
                delay = 0.0
            if delay < 0:
                delay = 0.0
            if not retry_after or delay == 0:
                delay = self.settings.retry_base_delay_seconds * (2**attempt)
            await self._sleep(min(delay, MAX_RETRY_DELAY_SECONDS))
        raise AssertionError("retry loop exited unexpectedly")

    def _secrets(self) -> tuple[str | None, ...]:
        return (self.settings.username, self.settings.password, self._session_id_value)

    def _raise_for_status(self, response: httpx.Response, *, authentication: bool = False) -> None:
        if 200 <= response.status_code < 300:
            return
        message = http_error(
            response.status_code, retried=response.extensions.get("retried", False)
        )
        if authentication:
            raise OnSipAuthenticationError(message)
        raise OnSipAPIError(message)

    async def _session_id(self) -> str:
        if self._session_id_value:
            return self._session_id_value
        async with self._session_lock:
            if self._session_id_value:
                return self._session_id_value
            response = await self._send(
                "SessionCreate",
                {"Username": self.settings.username, "Password": self.settings.password},
            )
            self._raise_for_status(response, authentication=True)
            root, _parsed = parse_xml_response(response.text)
            session_id = _session_id(root)
            if not session_id:
                raise OnSipAuthenticationError(
                    "AUTH_FAILED: OnSIP returned no session. Check the portal credentials."
                )
            self._session_id_value = session_id
            return session_id

    async def _authenticated_action(
        self, action: str, parameters: Mapping[str, str]
    ) -> tuple[Element, dict[str, JSONValue]]:
        response = await self._send(
            action,
            {"SessionId": await self._session_id(), **parameters},
        )
        self._raise_for_status(response)
        return parse_xml_response(response.text)

    async def list_call_detail_records(
        self,
        *,
        start_cdr_id: int,
        end_cdr_id: int | None,
        limit: int,
    ) -> dict[str, JSONValue]:
        """Retrieve CDRs using OnSIP's verified inclusive/exclusive ID ranges."""
        if start_cdr_id < 0:
            raise OnSipValidationError("StartCdrId must be zero or greater")
        if end_cdr_id is not None and end_cdr_id <= start_cdr_id:
            raise OnSipValidationError("EndCdrId must be greater than StartCdrId")
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise OnSipValidationError("limit must be between 1 and 500")

        if end_cdr_id is None:
            ranges: Iterator[tuple[int, int | None]] = iter(((start_cdr_id, None),))
        else:
            ranges = iter(cdr_id_windows(start_cdr_id, end_cdr_id, self.settings.cdr_id_window))

        records: list[dict[str, JSONValue]] = []
        envelopes: list[JSONValue] = []
        truncated = False
        for range_start, range_end in ranges:
            parameters = {
                "OrganizationId": self.settings.organization_id,
                "StartCdrId": str(range_start),
                "OrderBy": "CdrId",
            }
            if range_end is not None:
                parameters["EndCdrId"] = str(range_end)
            root, envelope = await self._authenticated_action("CdrBrowse", parameters)
            envelopes.append(_redact_object(envelope, self._secrets()))
            page_records = _cdr_records(root)
            remaining = limit - len(records)
            records.extend(page_records[:remaining])
            if len(page_records) > remaining:
                truncated = True
                break
            if len(records) == limit:
                if range_end is not None and end_cdr_id is not None and range_end < end_cdr_id:
                    truncated = True
                break

        numeric_ids: list[int] = []
        for record in records:
            cdr_id = record.get("CdrId")
            if isinstance(cdr_id, str):
                with suppress(ValueError):
                    numeric_ids.append(int(cdr_id))

        secrets = self._secrets()
        return {
            "action": "CdrBrowse",
            "organization_id": self.settings.organization_id,
            "start_cdr_id": start_cdr_id,
            "end_cdr_id": end_cdr_id,
            "limit": limit,
            "returned_count": len(records),
            "truncated": truncated,
            "next_start_cdr_id": max(numeric_ids) + 1 if numeric_ids else None,
            "records": [_redact_object(record, secrets) for record in records],
            "response_envelopes": envelopes,
        }

    async def initiate_click_to_call(
        self, *, from_address: str, to_address: str
    ) -> dict[str, JSONValue]:
        """Execute OnSIP's unauthenticated CallSetup action."""
        response = await self._send(
            "CallSetup",
            {"FromAddress": from_address, "ToAddress": to_address},
        )
        self._raise_for_status(response)
        _root, envelope = parse_xml_response(response.text)
        return _redact_object(envelope, self._secrets())
