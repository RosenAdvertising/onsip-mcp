from __future__ import annotations

from dataclasses import replace

import pytest

from onsip_mcp.config import ConfigError, Settings
from onsip_mcp.server import main

ENVIRONMENT = {
    "ONSIP_USERNAME": "portal-user@example.test",
    "ONSIP_PASSWORD": "test-portal-password",
    "ONSIP_ORGANIZATION_ID": "org-123",
    "ONSIP_ALLOWED_FROM_ADDRESSES": "Reception@Firm.Example, intake@firm.example",
    "ONSIP_ALLOWED_DESTINATION_DOMAINS": "Firm.Example",
}


def test_settings_load_and_normalize_allowlists() -> None:
    settings = Settings.from_env(ENVIRONMENT)

    assert settings.username == "portal-user@example.test"
    assert settings.allowed_from_addresses == frozenset(
        {"reception@firm.example", "intake@firm.example"}
    )
    assert settings.allowed_destination_domains == frozenset({"firm.example"})


@pytest.mark.parametrize("name", list(ENVIRONMENT))
def test_settings_name_each_missing_variable(name: str) -> None:
    environment = {key: value for key, value in ENVIRONMENT.items() if key != name}

    with pytest.raises(ConfigError, match=name):
        Settings.from_env(environment)


def test_main_reports_missing_credential_without_traceback(monkeypatch, capsys) -> None:
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit) as exit_info:
        main()

    captured = capsys.readouterr()
    assert exit_info.value.code == 2
    assert captured.out == ""
    assert "ONSIP_USERNAME" in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.test/restapi",
        "https://:443/restapi",
        "https://user:private@api.example.test/restapi",
        "https://@api.example.test/restapi",
        "https://api.example.test/restapi?token=private",
        "https://api.example.test/restapi#private",
        "https://api.example.test/restapi?",
        "https://api.example.test/restapi#",
        "https://api.example.test:bad/restapi",
        "https://api.example.test:65536/restapi",
        "https://api.example.test:0/restapi",
        "https://api.example.test:/restapi",
        "https://bad host.test/restapi",
        "https://bad\thost.test/restapi",
        "https://bad..test/restapi",
        "https://-bad.test/restapi",
        "https://bad%2ftest/restapi",
        "https://bad\\host.test/restapi",
        "https://192.0.2.999/restapi",
        "https://[::1/restapi",
        "https://[::1]extra/restapi",
        "https://[v1.example]/restapi",
    ],
)
def test_reject_invalid_endpoint(url: str) -> None:
    with pytest.raises(ConfigError, match="HTTPS") as error:
        replace(Settings.from_env(ENVIRONMENT), base_url=url)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("host", ["api-1.example.test", "192.0.2.1", "[2001:db8::1]"])
def test_valid_endpoint_with_port(host: str) -> None:
    url = f"https://{host}:8443/restapi"
    config = replace(Settings.from_env(ENVIRONMENT), base_url=url)
    assert config.base_url == url
