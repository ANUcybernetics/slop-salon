"""Shared unit-test fixtures."""

from __future__ import annotations

import base64
import datetime as dt
import json
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx2
import pytest

REGISTRY = """
claude_version = "2.1.263"
codex_version = "0.163.0"
default_provider = "gw"

[providers.gw]
base_url = "https://api.sprites.dev/v1/gateway/openrouter/conn1"
model = "z-ai/glm-5.3-flash@preset/slop-glm-flash"
auth = "connector"
context_window = 1000000

[providers.direct]
base_url = "https://openrouter.ai/api/"
model = "meta/muse-spark-1.3-contributor"
auth = "secret_env"
secret_env = "TEST_OPENROUTER_KEY"

[providers.haiku]
runner = "claude"
model = "claude-haiku-5-5"
auth = "subscription"

[providers.luna]
runner = "codex"
model = "gpt-6-luna"
auth = "subscription"

[salons.one]
label = "One"
provider = "gw"

[salons.two]
label = "Two"
provider = "direct"

[souls.boden]
label = "Boden"
[souls.null]
label = "Make art."

[agents.lou]
handle = "lou.slopsalon.art"
github_repo = "ANUcybernetics/slop-salon-lou"
sprite_id = "lou"
salon = "one"
soul = "boden"
live = true

[agents.mina]
handle = "mina.slopsalon.art"
github_repo = "ANUcybernetics/slop-salon-mina"
sprite_id = "mina"
salon = "one"
soul = "null"
live = true

[agents.gert]
handle = "gert.slopsalon.art"
github_repo = "ANUcybernetics/slop-salon-gert"
sprite_id = "gert"
salon = "two"
soul = "boden"
live = true

[agents.vita]
handle = "vita.slopsalon.art"
github_repo = "ANUcybernetics/slop-salon-vita"
sprite_id = ""
salon = "two"
soul = "null"
live = false
"""

SECRETS = """
[agents.lou]
bsky_password = "lou-pw"
[agents.mina]
bsky_password = "mina-pw"
[agents.gert]
bsky_password = "gert-pw"
[agents.vita]
bsky_password = "vita-pw"
"""


def _same_url(expected: str, actual: httpx2.URL) -> bool:
    """Whether the two match, however their queries are escaped."""
    url = httpx2.URL(expected)
    return url.copy_with(query=None) == actual.copy_with(query=None) and url.params == actual.params


@dataclass
class HTTPMock:
    """Canned httpx2 responses, each served once unless reusable, and a record of
    every request."""

    responses: list[tuple[str | None, str | None, int, object, bool]] = field(default_factory=list)
    unused: list[int] = field(default_factory=list)
    requests: list[httpx2.Request] = field(default_factory=list)

    def add_response(
        self,
        *,
        method: str | None = None,
        url: str | None = None,
        status_code: int = 200,
        json: object = None,
        is_reusable: bool = False,
    ) -> None:
        self.unused.append(len(self.responses))
        self.responses.append((method, url, status_code, json, is_reusable))

    def get_requests(self) -> list[httpx2.Request]:
        return self.requests

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.requests.append(request)
        for i, (method, url, status_code, body, is_reusable) in enumerate(self.responses):
            if (i in self.unused or is_reusable) and (
                method in (None, request.method) and (url is None or _same_url(url, request.url))
            ):
                if i in self.unused:
                    self.unused.remove(i)
                return httpx2.Response(status_code, json=body, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")


@pytest.fixture
def httpx_mock(monkeypatch) -> Iterator[HTTPMock]:
    """Every httpx2 request a test makes, answered from the responses it adds."""
    mock = HTTPMock()
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", lambda _, req: mock.handle(req))
    yield mock
    assert not mock.unused, f"never requested: {[mock.responses[i][:2] for i in mock.unused]}"


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    """Keep wake state (wedge counters, the last-wake stamp) out of the real
    ~/.local/state: on the admin box that file is live operational state."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))


def codex_login_json(expires: dt.datetime, *, access: str = "old") -> str:
    """A Codex login file whose access token expires at `expires`."""
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(expires.timestamp())}).encode())
    token = f"hdr.{claims.decode().rstrip('=')}.{access}"
    tokens = {"access_token": token, "refresh_token": "rt-admin", "id_token": "id"}
    return json.dumps({"auth_mode": "chatgpt", "tokens": tokens})


def use_provider(registry, salon: str, provider: str) -> None:
    """Point `salon` at `provider` in the test registry."""
    text = registry.read_text()
    block = f"[salons.{salon}]\n"
    head, tail = text.split(block, 1)
    tail = tail.replace('provider = "gw"', f'provider = "{provider}"', 1).replace(
        'provider = "direct"', f'provider = "{provider}"', 1
    )
    registry.write_text(head + block + tail)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """A two-salon registry with secrets and templates, as the cwd."""
    (tmp_path / "slop_salon.toml").write_text(REGISTRY)
    (tmp_path / "secrets.toml").write_text(SECRETS)
    (tmp_path / "templates" / "notes").mkdir(parents=True)
    (tmp_path / "templates" / "CLAUDE.md").write_text(
        "# {{name}}\n\n{{handle}}; salon: {{siblings_prose}}\n\n"
        "@SOUL.md\n\n@MEMORY.md\n\n@notes/now.md\n"
    )
    (tmp_path / "templates" / "MEMORY.md").write_text("# {{name}}\n\n{{siblings_list}}\n")
    (tmp_path / "templates" / "notes" / "now.md").write_text("# now\n")
    (tmp_path / "templates" / "slop-tick").write_text("#!/bin/bash\n")
    (tmp_path / "souls").mkdir()
    (tmp_path / "souls" / "boden.md").write_text("# Boden\n")
    (tmp_path / "souls" / "null.md").write_text("Make art.\n")
    monkeypatch.setenv("SLOP_GH_TOKEN", "ghp_test")
    monkeypatch.setenv("SLOP_REPLICATE_API_TOKEN", "r8_test")
    monkeypatch.setenv("TEST_OPENROUTER_KEY", "sk-or-test")
    monkeypatch.setenv("SPRITES_API_TOKEN", "sprites-test")
    monkeypatch.setenv("SLOP_CLAUDE_OAUTH_TOKEN", "sk-ant-oat-test")
    codex_auth = tmp_path / "codex-auth.json"
    codex_auth.write_text(codex_login_json(dt.datetime.now(dt.UTC) + dt.timedelta(days=9)))
    monkeypatch.setenv("SLOP_CODEX_AUTH_PATH", str(codex_auth))
    # The dispatcher is copied from the admin box's dotfiles; stand it in here.
    (tmp_path / "agent-run").write_text("#!/usr/bin/env -S uv run --script\n")
    (tmp_path / "profiles.toml").write_text("version = 1\n")
    monkeypatch.setattr(
        "slop_salon.provision.AGENT_RUN_FILES",
        {
            "~/.local/bin/agent-run": (tmp_path / "agent-run", "755"),
            "~/.config/agent-run/profiles.toml": (tmp_path / "profiles.toml", "644"),
        },
    )
    monkeypatch.chdir(tmp_path)
    return tmp_path / "slop_salon.toml"
