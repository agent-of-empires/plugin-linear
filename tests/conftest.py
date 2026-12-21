from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from aoe_linear_plugin import client


@pytest.fixture(autouse=True)
def _reset_rate_limit_cooldown(monkeypatch):
    """One test's credential-scoped cooldown must not leak into the next."""
    monkeypatch.setattr(client, "_cooldown", {})


@pytest.fixture(autouse=True)
def _no_credentials(monkeypatch, tmp_path_factory):
    """Resolver tests never see the developer's real token, in a file or in the environment.

    Patching the default path keeps ~/.config/linear/api_key out of reach. Deleting
    the environment variables covers the tests that call the resolver with no explicit
    mapping, where an exported key would otherwise win, and an inherited
    LINEAR_API_KEY_FILE would route around the patched default. Token-file behaviour
    has its own coverage.
    """
    for name in ("LINEAR_API_KEY", "LINEAR_TOKEN", "LINEAR_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "aoe_linear_plugin.auth.DEFAULT_KEY_FILE",
        str(tmp_path_factory.getbasetemp() / "no-token-file"),
    )
    monkeypatch.setattr("aoe_linear_plugin.auth._rejected_tokens", set())


@pytest.fixture(autouse=True)
def _no_linear_cli(monkeypatch):
    """Never invoke the developer's installed `linear` CLI; CLI behaviour has dedicated coverage."""
    monkeypatch.setattr(
        "aoe_linear_plugin.auth.run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, stdout=b"", stderr=b""),
    )


@pytest.fixture(autouse=True)
def _no_pull_request_lookup(monkeypatch):
    """Unit tests never spawn `gh`; the fallback has dedicated coverage with a stub."""

    def no_hints(*_args, **_kwargs):
        return []

    monkeypatch.setattr("aoe_linear_plugin.handlers.pull_request_hints", no_hints)
    monkeypatch.setattr("aoe_linear_plugin.refresh.pull_request_hints", no_hints)


@pytest.fixture
def recorded_linear_responses():
    return json.loads((Path(__file__).parent / "fixtures" / "linear_live.json").read_text())["responses"]
