"""`slop recreate`: what the sprite is asked before it is destroyed."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from slop_salon import recreate as recreate_mod
from slop_salon.recreate import UnpushedWorkError, UnreachableError, recreate, unpushed_work
from slop_salon.sprites import ExecResult

UP = "slop-recreate: sprite up\n"
CLEAN = ExecResult(stdout=f"{UP}ahead 0\ndirty 0\n", stderr="", exit_code=0)
AHEAD = ExecResult(stdout=f"{UP}ahead 2\ndirty 0\n", stderr="", exit_code=0)
DIRTY = ExecResult(stdout=f"{UP}ahead 0\ndirty 3\n", stderr="", exit_code=0)
NO_CLONE = ExecResult(stdout=UP, stderr="bash: cd: No such file or directory", exit_code=1)
WEDGE = ExecResult(stdout="", stderr="failed to connect: dial tcp: i/o timeout", exit_code=1)


def _sprites(*results: ExecResult) -> MagicMock:
    sprites = MagicMock()
    sprites.exec.side_effect = list(results)
    return sprites


def test_a_clean_clone_holds_nothing():
    assert unpushed_work(_sprites(CLEAN), "lou", "~/slop-salon-lou") is None


def test_unpushed_commits_and_a_dirty_tree_are_both_named():
    assert unpushed_work(_sprites(AHEAD), "lou", "~/r") == "2 unpushed commit(s)"
    assert unpushed_work(_sprites(DIRTY), "lou", "~/r") == "3 uncommitted file(s)"
    both = ExecResult(stdout=f"{UP}ahead 1\ndirty 4\n", stderr="", exit_code=0)
    assert unpushed_work(_sprites(both), "lou", "~/r") == (
        "1 unpushed commit(s) and 4 uncommitted file(s)"
    )


def test_a_clone_that_cannot_be_read_counts_as_holding_work():
    assert unpushed_work(_sprites(NO_CLONE), "lou", "~/r") == "a clone that could not be read"


def test_a_cold_sprite_gets_a_second_ask_before_it_is_called_unreachable():
    assert unpushed_work(_sprites(WEDGE, AHEAD), "lou", "~/r") == "2 unpushed commit(s)"
    with pytest.raises(UnreachableError):
        unpushed_work(_sprites(WEDGE, WEDGE), "lou", "~/r")


@pytest.fixture
def rebuilt():
    """Stand in for the rebuild, so a test sees only whether it was reached."""
    with (
        patch.object(recreate_mod, "bootstrap_sprite") as bootstrap,
        patch.object(recreate_mod.time, "sleep"),
    ):
        yield bootstrap


def test_recreate_leaves_a_sprite_that_holds_unpushed_work(registry, rebuilt):
    sprites = _sprites(AHEAD)
    with pytest.raises(UnpushedWorkError, match="2 unpushed commit"):
        recreate("lou", sprites=sprites)
    sprites.destroy_sprite.assert_not_called()
    rebuilt.assert_not_called()


def test_recreate_rebuilds_a_sprite_whose_work_is_all_on_github(registry, rebuilt):
    sprites = _sprites(CLEAN)
    recreate("lou", sprites=sprites)
    sprites.destroy_sprite.assert_called_once_with("lou")
    sprites.create_sprite.assert_called_once_with("lou", labels=["slop", "salon=one"])
    rebuilt.assert_called_once()


def test_recreate_rebuilds_a_wedged_sprite_it_cannot_ask(registry, rebuilt, capsys):
    sprites = _sprites(WEDGE, WEDGE)
    recreate("lou", sprites=sprites)
    sprites.destroy_sprite.assert_called_once_with("lou")
    assert "cannot check it for unpushed work" in capsys.readouterr().out


def test_discard_unpushed_does_not_ask(registry, rebuilt):
    sprites = _sprites()
    recreate("lou", sprites=sprites, discard_unpushed=True)
    sprites.exec.assert_not_called()
    sprites.destroy_sprite.assert_called_once_with("lou")
