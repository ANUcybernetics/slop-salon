"""Destroy and rebuild one agent's sprite from its repo.

The remedy for a wedged sprite (the platform's idle i/o-timeout), run by hand
as `slop recreate` or by `slop wake` after a second consecutive wedge. The
agent's state is whatever its repo holds; the sprite-local `assets/` cache is
lost, by design.

Work that never reached the repo is lost with the sprite, so the sprite is
asked first (`unpushed_work`) and one that answers with any is left alone. A
wedged sprite cannot be asked and is recreated regardless; `slop wake` sends
one here only when the agent's last tick to run ended with its push
(`wake.update_unpushed`).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import typer

from .config import load_config
from .provision import agent_run_files, bootstrap_sprite
from .sprites import AGENT_LABEL, SpriteExecutor, SpritesClient

# Echoed before anything else, so its absence from stdout means the sprite
# never ran the check, whatever the platform's error said (as
# `tick.SESSION_MARKER` does for a tick).
_ANSWERED = "slop-recreate: sprite up"
_AHEAD = re.compile(r"^ahead (\d+)$", re.MULTILINE)
_DIRTY = re.compile(r"^dirty (\d+)$", re.MULTILINE)


class UnreachableError(RuntimeError):
    """The sprite did not answer, so what it holds is unknown."""


class UnpushedWorkError(RuntimeError):
    """The sprite holds work its repo does not."""


def unpushed_work(sprites: SpriteExecutor, sprite_id: str, repo_dir: str) -> str | None:
    """Describe what the sprite's clone holds that GitHub does not, or None if
    it holds nothing. A clone that cannot be read counts as holding something.

    Raises `UnreachableError` when the sprite does not answer. Asked twice: a cold
    sprite can drop the first connection while it resumes.
    """
    script = (
        f"echo '{_ANSWERED}'; cd {repo_dir} && git fetch --quiet && "
        "echo \"ahead $(git rev-list --count '@{u}..HEAD')\" && "
        'echo "dirty $(git status --porcelain | wc -l)"'
    )
    result = sprites.exec(sprite_id, ["bash", "-lc", script])
    if _ANSWERED not in result.stdout:
        result = sprites.exec(sprite_id, ["bash", "-lc", script])
    if _ANSWERED not in result.stdout:
        raise UnreachableError(f"{sprite_id} did not answer")
    ahead, dirty = _AHEAD.search(result.stdout), _DIRTY.search(result.stdout)
    if result.exit_code != 0 or ahead is None or dirty is None:
        return "a clone that could not be read"
    held = [
        f"{count} {noun}"
        for count, noun in (
            (int(ahead.group(1)), "unpushed commit(s)"),
            (int(dirty.group(1)), "uncommitted file(s)"),
        )
        if count
    ]
    return " and ".join(held) or None


def recreate(
    name: str,
    config_path: str | Path = "slop_salon.toml",
    sprites: SpritesClient | None = None,
    discard_unpushed: bool = False,
) -> None:
    config = load_config(config_path)
    if name not in config.agents:
        raise ValueError(f"agent {name!r} missing from {config_path}")
    agent = config.agents[name]
    if not agent.sprite_id:
        raise ValueError(f"{name} has no sprite_id; use `slop new`, not a recreate")
    # Anything that can fail on a credential runs before the destroy: a wedged
    # sprite that still exists gets another go next wake, a destroyed one does not.
    from .tick import tick_env

    tick_env(config, agent)
    agent_run_files()
    sprites = sprites or SpritesClient()

    if not discard_unpushed:
        try:
            held = unpushed_work(sprites, agent.sprite_id, f"~/slop-salon-{name}")
        except UnreachableError:
            typer.echo(f"{agent.sprite_id!r} did not answer; cannot check it for unpushed work")
        else:
            if held:
                raise UnpushedWorkError(
                    f"{name}: the sprite holds {held}; push it or pass --discard-unpushed"
                )

    typer.echo(f"[1/3] Destroying sprite {agent.sprite_id!r}")
    sprites.destroy_sprite(agent.sprite_id)
    # The name is released asynchronously; a create straight after the
    # destroy can race it.
    time.sleep(5)

    typer.echo(f"[2/3] Creating sprite {agent.sprite_id!r}")
    sprites.create_sprite(agent.sprite_id, labels=[AGENT_LABEL, f"salon={agent.salon}"])

    typer.echo("[3/3] Bootstrapping: policy, clone, setup.sh, runner pins, agent-run")
    bootstrap_sprite(sprites, config, agent)
    typer.echo(f"Recreated {name}.")
