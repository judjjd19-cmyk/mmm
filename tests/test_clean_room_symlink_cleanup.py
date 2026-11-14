"""Clean-room workspace cleanup may not dereference external symlinks."""
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.clean_room_verification_contract import (
    CleanRoomBuildError,
    _copy_source,
)


def _validation():
    return SimpleNamespace(_is_build_input=lambda _name: True)


@pytest.mark.parametrize("parent_link", [False, True])
def test_clean_room_snapshot_refuses_symlinked_workspace(tmp_path, parent_link):
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_text("source", encoding="utf-8")

    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    if parent_link:
        dest_parent = tmp_path / "linked-parent"
        dest_parent.symlink_to(outside, target_is_directory=True)
        destination = dest_parent / "snapshot"
        destination.mkdir()
    else:
        destination = tmp_path / "snapshot"
        destination.symlink_to(outside, target_is_directory=True)

    with pytest.raises(CleanRoomBuildError, match="DESTINATION_SYMLINK"):
        _copy_source(project, destination, _validation())
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_clean_room_regular_workspace_is_recreated(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_text("source", encoding="utf-8")

    destination = tmp_path / "snapshot"
    destination.mkdir()
    (destination / "stale.txt").write_text("stale", encoding="utf-8")

    _copy_source(project, destination, _validation())
    assert (destination / "source.txt").read_text(encoding="utf-8") == "source"
    assert not (destination / "stale.txt").exists()
