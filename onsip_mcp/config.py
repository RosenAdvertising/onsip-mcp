"""Environment-only configuration for the OnSIP MCP server."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

DEFAULT_MAX_RETRIES = 3
DEFAULT_BASE_URL = "https://www.jnctn.com/restapi"


class ConfigError(ValueError):
    """Raised when required server configuration is absent or invalid."""


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"missing required environment variable {name}")
    return value


def _csv(environ: Mapping[str, str], name: str) -> frozenset[str]:
    raw = _required(environ, name)
    values = frozenset(value.strip().lower() for value in raw.split(",") if value.strip())
    if not values:
        raise ConfigError(f"environment variable {name} must contain at least one value")
    return values


def _validate_endpoint(value: str) -> None:
    """Validate the credential destination before building any requests."""
    message = (
        "base_url must be an absolute HTTPS URL with a valid host and port "
        "and no user information, query or fragment"
    )
    # urlsplit strips some control characters and loses empty '?' and '#' delimiters.
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f\\?#]", value):
        raise ConfigError(message)
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ConfigError(message) from None
    # Only IPv6 literals may use brackets, with an optional port after the closing bracket.
    if "[" in url.netloc and not re.fullmatch(r"\[[a-fA-F0-9:.]+\](?::[0-9]+)?", url.netloc):
        raise ConfigError(message)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.netloc.endswith(":")
        or port == 0
        or not _valid_host(url.hostname)
    ):
        raise ConfigError(message)


def _valid_host(host: str) -> bool:
    if "%" in host:
        return False
    if ":" in host or re.fullmatch(r"[0-9.]+", host):
        try:
            ip_address(host)
        except ValueError:
            return False
        return True
    try:
        name = host.removesuffix(".").encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return len(name) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split(".")
    )


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated OnSIP account and safety settings."""

    username: str
    password: str
    organization_id: str
    allowed_from_addresses: frozenset[str]
    allowed_destination_domains: frozenset[str]
    base_url: str = DEFAULT_BASE_URL
    timeout_seconds: float = 30.0
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_base_delay_seconds: float = 0.25
    cdr_id_window: int = 1_000

    def __post_init__(self) -> None:
        _validate_endpoint(self.base_url)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Load all required settings from environment variables."""
        source = os.environ if environ is None else environ
        return cls(
            username=_required(source, "ONSIP_USERNAME"),
            password=_required(source, "ONSIP_PASSWORD"),
            organization_id=_required(source, "ONSIP_ORGANIZATION_ID"),
            allowed_from_addresses=_csv(source, "ONSIP_ALLOWED_FROM_ADDRESSES"),
            allowed_destination_domains=_csv(source, "ONSIP_ALLOWED_DESTINATION_DOMAINS"),
        )
