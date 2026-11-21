"""Research-only parallel scheduling must not admit aliased write targets."""
from __future__ import annotations

from pathlib import Path

import pytest

from minecraft_mod_ai.research_ledger import (
    ResearchLedgerError,
    _reject_symlink_parents,
    _safe_target_path,
)


@pytest.mark.parametrize("target", (
    ".minecraft_ai/research/./a.json",
    ".minecraft_ai/research//a.json",
    ".minecraft_ai\\research\\a.json",
    ".minecraft_ai/research/a/../b.json",
))
def test_noncanonical_research_target_rejected(target: str) -> None:
    with pytest.raises(ResearchLedgerError):
        _safe_target_path(target)


def test_canonical_research_target_accepted() -> None:
    assert _safe_target_path(
        ".minecraft_ai/research/a.json"
    ).as_posix() == ".minecraft_ai/research/a.json"


def test_research_parent_symlink_alias_rejected_before_resolution(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    base = root / ".minecraft_ai" / "research"
    other = base / "other"
    other.mkdir(parents=True)
    alias = base / "alias"
    try:
        alias.symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    target = base / "alias" / "a.json"
    with pytest.raises(ResearchLedgerError, match="symlink"):
        _reject_symlink_parents(root, target)


def test_broken_research_parent_symlink_rejected(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    base = root / ".minecraft_ai" / "research"
    base.mkdir(parents=True)
    alias = base / "broken"
    try:
        alias.symlink_to(base / "missing-dir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    target = alias / "x.json"
    with pytest.raises(ResearchLedgerError, match="symlink"):
        _reject_symlink_parents(root, target)
