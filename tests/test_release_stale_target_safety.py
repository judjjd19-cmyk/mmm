"""Stale-release cleanup cannot follow symlinks out of the working tree."""
from pathlib import Path

import pytest

from minecraft_mod_ai.complete_orchestrator_support import CompleteProductionError
from minecraft_mod_ai.release_artifact_contract import (
    replace_stale_directory_target,
    replace_stale_file_target,
)


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_stale_target_symlink_cannot_delete_external_artifact(tmp_path, kind):
    outside = tmp_path / "external"
    outside.mkdir()
    target = outside / ("keep.zip" if kind == "file" else "keep")
    if kind == "file":
        target.write_bytes(b"protect")
        cleanup = replace_stale_file_target
    else:
        target.mkdir()
        (target / "keep.txt").write_text("protect", encoding="utf-8")
        cleanup = replace_stale_directory_target

    release = tmp_path / "release"
    release.mkdir()
    forged = release / target.name
    forged.symlink_to(target, target_is_directory=kind == "directory")
    with pytest.raises(CompleteProductionError, match="symlink"):
        cleanup(forged, lambda: pytest.fail("must not package through a link"))
    assert target.is_file() if kind == "file" else (target / "keep.txt").is_file()


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_symlinked_parent_is_rejected_before_cleanup(tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "existing"
    if kind == "file":
        protected.write_text("protected", encoding="utf-8")
        cleanup = replace_stale_file_target
    else:
        protected.mkdir()
        cleanup = replace_stale_directory_target

    parent_link = tmp_path / "linked-folder"
    parent_link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(CompleteProductionError, match="symlink"):
        cleanup(parent_link / "existing", lambda: None)
    assert protected.is_file() if kind == "file" else protected.is_dir()


def test_broken_target_symlink_is_also_rejected(tmp_path):
    broken = tmp_path / "missing-target.zip"
    broken.symlink_to(tmp_path / "missing-external.zip")
    with pytest.raises(CompleteProductionError, match="symlink"):
        replace_stale_file_target(broken, lambda: None)


def test_regular_stale_file_is_replaced_normally(tmp_path):
    old = tmp_path / "release.zip"
    old.write_bytes(b"old")

    def publish():
        assert not old.exists()
        old.write_bytes(b"new")
        return "ok"

    assert replace_stale_file_target(old, publish) == "ok"
    assert old.read_bytes() == b"new"


def test_regular_stale_directory_is_replaced_normally(tmp_path):
    old = tmp_path / "release"
    old.mkdir()
    (old / "old.txt").write_bytes(b"old")

    def publish():
        assert not old.exists()
        old.mkdir()
        (old / "new.txt").write_bytes(b"new")
        return "ok"

    assert replace_stale_directory_target(old, publish) == "ok"
    assert (old / "new.txt").read_bytes() == b"new"
