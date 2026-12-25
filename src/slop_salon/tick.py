"""The environment one tick runs in.

Nothing durable lives in a sprite: identity, endpoint, model and secrets are
assembled here from the registry and the admin box's env, and handed to
`slop-tick` through `sprite exec --env` for the life of one command.
"""

from __future__ import annotations

import base64
import os
import re
import shlex
import tomllib
from collections.abc import Mapping
from pathlib import Path

from . import codex_login
from .config import SUBSCRIPTION_ENV, Agent, Config, Provider

# Generous next to a healthy turn, but a hung request must not eat the tick's
# whole cap.
API_TIMEOUT_MS = "600000"
# Any non-empty value: Claude Code refuses to start without a credential, and
# the gateway replaces whatever is sent.
CONNECTOR_PLACEHOLDER_TOKEN = "sprite"

# The remote shell echoes this, then its own pid, before `slop-tick`, so
# finding it in a result's stdout is proof the sprite accepted the session. A
# failed exec without it never reached the tick --- the sprite was unreachable,
# or still resuming from cold --- and can be run again; a failed exec with it
# did reach the tick, which keeps running in the sprite after the client's
# connection drops, so running it again would tick the agent twice. The pid is
# the platform's session id, which is what reattaching to that tick needs.
SESSION_MARKER = "slop-exec: session up"
_SESSION_LINE = re.compile(rf"^{re.escape(SESSION_MARKER)} (\d+)$", re.MULTILINE)

# A sprite that runs out of memory (8 GB, no swap, and the platform refuses a
# memory cgroup) drops the exec connection, kills the session and can reboot,
# so one runaway ffmpeg or numpy call loses the whole tick unpushed. Every Bash
# tool command claude runs goes through this wrapper instead, capped so it
# fails alone with ENOMEM / MemoryError and claude carries on. RLIMIT_DATA
# rather than RLIMIT_AS, which ffmpeg's thread stacks and any JS runtime's
# address-space reservations would trip; claude itself stays uncapped.
TOOL_DATA_LIMIT_KB = 5 * 1024 * 1024
TOOLCAP_PATH = "/tmp/slop-toolcap"
_TOOLCAP = f'#!/bin/bash\nulimit -d {TOOL_DATA_LIMIT_KB}\nexec "${{SHELL:-/bin/bash}}" -c "$1"\n'


def tick_command(prompt: str) -> list[str]:
    """The shell one tick runs in the sprite: report for duty, write the tool
    memory cap, then tick with claude pointed at it."""
    cap, tmp = TOOLCAP_PATH, f"{TOOLCAP_PATH}.$$"
    return [
        "bash",
        "-lc",
        (
            f"echo {shlex.quote(SESSION_MARKER)} $$; "
            f"printf %s {shlex.quote(_TOOLCAP)} > {tmp} && chmod +x {tmp} && mv -f {tmp} {cap} && "
            f"CLAUDE_CODE_SHELL_PREFIX={cap} slop-tick {shlex.quote(prompt)}"
        ),
    ]


def session_id(stdout: str) -> str | None:
    """The sprite session the tick ran in, if it got far enough to say."""
    match = _SESSION_LINE.search(stdout)
    return match.group(1) if match else None


def tick_output(stdout: str) -> str:
    """`stdout` without the session marker, for anything a human reads."""
    kept = [line for line in stdout.splitlines() if not line.startswith(SESSION_MARKER)]
    return "\n".join(kept)


def bsky_password(name: str, secrets_path: str | Path = "secrets.toml") -> str:
    """The agent's Bluesky app password from the gitignored per-agent secrets file."""
    p = Path(secrets_path)
    if not p.exists():
        raise RuntimeError(f"{p} not found; copy secrets.example.toml and fill it in")
    with p.open("rb") as f:
        data = tomllib.load(f)
    password = data.get("agents", {}).get(name, {}).get("bsky_password", "")
    if not password:
        raise RuntimeError(f"no bsky_password for {name!r} in {p}")
    return password


def _require(environ: Mapping[str, str], key: str) -> str:
    value = environ.get(key)
    if not value:
        raise RuntimeError(f"{key} is not set in the admin env (~/.config/mise/config.local.toml)")
    return value


def _auth_env(provider: Provider, src: Mapping[str, str]) -> dict[str, str]:
    """The variables that authorise the model, for the provider's route."""
    if provider.auth == "subscription":
        credential = _require(src, SUBSCRIPTION_ENV[provider.runner])
        if provider.runner == "claude":
            return {"CLAUDE_CODE_OAUTH_TOKEN": credential}
        # Codex reads its login from a file, which slop-tick writes for the
        # life of the tick. Base64 because the JSON has commas.
        auth_json = codex_login.sprite_copy(codex_login.ensure_fresh(Path(credential).expanduser()))
        return {"SLOP_CODEX_AUTH": base64.b64encode(auth_json).decode()}

    if provider.auth == "connector":
        token = CONNECTOR_PLACEHOLDER_TOKEN
    else:
        token = _require(src, provider.secret_env)
    env = {
        "ANTHROPIC_BASE_URL": provider.base_url,
        "ANTHROPIC_AUTH_TOKEN": token,
        # Explicitly empty, not merely absent, or Claude Code may fall back to
        # an Anthropic login.
        "ANTHROPIC_API_KEY": "",
        "ANTHROPIC_MODEL": provider.model,
        "ANTHROPIC_SMALL_FAST_MODEL": provider.model,
        "API_TIMEOUT_MS": API_TIMEOUT_MS,
    }
    if provider.context_window:
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(provider.context_window)
    return env


def tick_env(
    config: Config,
    agent: Agent,
    environ: Mapping[str, str] | None = None,
    secrets_path: str | Path = "secrets.toml",
) -> dict[str, str]:
    """Everything `slop-tick` and the in-sprite tools read from the environment.

    Raises on the admin box if a secret is missing, so a half-configured fleet
    fails here rather than as a dead tick. Values must not contain commas
    (`sprite exec --env` is comma-delimited), so list-valued vars are
    space-separated.
    """
    src = os.environ if environ is None else environ
    provider = config.provider_for(agent.name)
    siblings = [config.agents[s].handle for s in agent.siblings]
    collective = [a.handle for a in config.agents.values()]
    return {
        "AGENT_NAME": agent.name,
        "BSKY_HANDLE": agent.handle,
        "BSKY_PASSWORD": bsky_password(agent.name, secrets_path),
        "GH_TOKEN": _require(src, "SLOP_GH_TOKEN"),
        "REPLICATE_API_TOKEN": _require(src, "SLOP_REPLICATE_API_TOKEN"),
        # Which CLI runs the tick, and the `agent-run` profile and model it
        # runs under.
        "SLOP_RUNNER": provider.runner,
        "AGENT_PROFILE": provider.profile,
        "AGENT_MODEL": provider.model,
        **_auth_env(provider, src),
        # The provenance stamp `bsky` writes into every post, and the salon
        # boundary it enforces on follows, replies and quotes.
        "SLOP_MODEL": provider.model_id,
        "SLOP_SALON": agent.salon,
        "SLOP_SIBLINGS": " ".join(siblings),
        "SLOP_COLLECTIVE": " ".join(collective),
    }
