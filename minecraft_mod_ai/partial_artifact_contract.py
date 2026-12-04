"""Fail-closed retrieval of the current run's build-only incremental artifact.

Only actual Gradle-backed partial JARs whose original input/JAR receipts and
Fabric mod identity match can be surfaced. This is never a release or GameTest
assertion. No artifacts from another run or an older approved work graph are
searched.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .progressive_builds import (
    _best_receipt,
    candidate_matches_node_epochs,
    _is_sha256_ref,
    _jar_matches_mod_id,
    _sha256,
    _unaliased_file_within,
)


def verified_partial_artifact(
    run_root: str | Path, *, mod_id: str, excluded_nodes=(), node_recovery_epochs=None,
    work_graph_hash: str | None = None,
) -> dict[str, Any] | None:
    root = Path(run_root).expanduser().resolve() / "progressive-builds"
    manifest = root / "index.json"
    if manifest.is_symlink() or not manifest.is_file():
        return None
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        if (not isinstance(payload, dict)
                or payload.get("schema") != "mmm/progressive-build-index-v1"):
            return None
        rows = payload.get("candidates")
        if not isinstance(rows, list):
            return None
        excluded = set(excluded_nodes)
        valid: list[dict[str, Any]] = []
        for row in rows:
            if (not isinstance(row, dict)
                    or row.get("status") != "BUILD_ONLY"
                    or row.get("runtime_verified") is not False
                    or not _is_sha256_ref(row.get("build_input_manifest_sha256"))
                    or not isinstance(row.get("jar_sha256"), str)
                    or not isinstance(row.get("completed_generation_nodes"), list)
                    or not row["completed_generation_nodes"]
                    or not all(
                        isinstance(item, str) and item
                        for item in row["completed_generation_nodes"]
                    )):
                continue
            if (excluded.intersection(row["completed_generation_nodes"])
                    or not candidate_matches_node_epochs(row, node_recovery_epochs or {},
                                                         work_graph_hash=work_graph_hash)):
                continue
            try:
                path = _unaliased_file_within(
                    row.get("jar_path", ""), root / "jars",
                )
                if (_sha256(path) != row["jar_sha256"]
                        or not _jar_matches_mod_id(path, mod_id)):
                    continue
            except (OSError, ValueError, TypeError):
                # One corrupted candidate must not hide an earlier accepted,
                # independently built JAR from this same run.
                continue
            valid.append({**row, "jar_path": str(path)})
        best = _best_receipt(valid)
        if best is None:
            return None
        if not excluded and not node_recovery_epochs and payload.get("latest_verified_build_only_jar") != best["jar_path"]:
            return None
        return best
    except (OSError, UnicodeError, ValueError, TypeError, KeyError,
            json.JSONDecodeError):
        return None
