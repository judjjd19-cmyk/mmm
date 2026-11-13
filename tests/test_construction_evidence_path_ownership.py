"""No feature can publish runtime evidence outside the project's owned tree."""
import pytest

from minecraft_mod_ai.construction_coverage import (
    _authored_source_path, _coverage_path,
    record_authored_source_calls,
)


def test_evidence_cache_symlink_cannot_redirect_writes(tmp_path):
    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "keep.txt").write_text("do not touch")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mmm").symlink_to(outside, target_is_directory=True)

    for action in (
        lambda: _coverage_path(project, "requirement"),
        lambda: _authored_source_path(project, "src/main/java/Owner.java"),
        lambda: record_authored_source_calls(
            project, "src/main/java/Owner.java", "class Owner {}"),
    ):
        with pytest.raises(ValueError, match="CONSTRUCTION_EVIDENCE_PATH_SYMLINK"):
            action()
    assert (outside / "keep.txt").read_text() == "do not touch"
