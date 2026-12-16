from __future__ import annotations

from secrets import token_urlsafe

import pytest

from onsip_mcp.config import Settings


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        username="portal-user@example.test",
        password=token_urlsafe(),
        organization_id="org-123",
        allowed_from_addresses=frozenset({"reception@firm.example"}),
        allowed_destination_domains=frozenset({"firm.example"}),
        retry_base_delay_seconds=0.01,
    )


@pytest.fixture
def gold_adapter():
    from tests.offline import offline_session

    return offline_session
