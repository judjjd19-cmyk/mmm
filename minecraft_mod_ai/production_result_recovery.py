"""Import a prior, user-selected production result without replaying the planner.

The archived graph and ledger are untrusted inputs; the normal production
orchestrator still checks approved proposal hashes, stage fingerprints,
materialized source hashes and current toolchain validation. Never import an
old JAR as a successful result.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath


def _allowed_relative(name):
    parts = PurePosixPath(name).parts
    if not parts or name.startswith("/") or "\\" in name or ":" in name or any(x in {".", ".."} for x in parts):
        return False
    if parts == (".minecraft_ai", "work-ledger.sqlite3"):
        return True
    if len(parts) < 4 or parts[:2] != ("base", "workspaces"):
        return False
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", parts[2]) or parts[2] in {".", ".."}:
        return False
    tail = parts[3:]
    if len(tail) == 1:
        return tail[0] in {"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                           "gradle.properties", "gradlew", "gradlew.bat"}
    if tail[0] == "src":
        return True
    if tail[0] in {".mmm", ".minecraft_ai"}:
        return name.endswith(".json")
    return tail[:2] == ("gradle", "wrapper")


def _metadata(ledger):
    with sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("RECOVERY_LEDGER_INTEGRITY_INVALID")
        return dict(db.execute("SELECT key, value FROM metadata"))


def restore_production_result(archive_path, *, workspace_root, run_name, output_root):
    """Restore an exact compiled plan and workspace to a previously empty run.

    Require the original path for legacy receipts containing absolute paths.
    Never overwrite an existing run or grant new execution approvals.
    """
    if not re.fullmatch(r"[a-z0-9_-]+", run_name):
        raise ValueError("RECOVERY_RUN_NAME_INVALID")
    root = Path(workspace_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    output = Path(output_root).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    destination = root / run_name
    if destination.exists() or destination.is_symlink():
        raise ValueError("RECOVERY_DESTINATION_EXISTS: " + str(destination))
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) != len({i.filename for i in infos}):
            raise ValueError("RECOVERY_DUPLICATE_ARCHIVE_MEMBER")
        for item in infos:
            name = item.filename
            if name.startswith("/") or "\\" in name or any(x == ".." for x in PurePosixPath(name).parts):
                raise ValueError("RECOVERY_UNSAFE_ARCHIVE_MEMBER")
            if stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError("RECOVERY_SYMLINK_ARCHIVE_MEMBER")
        members = {i.filename: i for i in infos}
        required = {"plan/execution-proposal.json", "recovery/index.json",
                    "recovery/.minecraft_ai/work-ledger.sqlite3", "diagnostics/partial-result.json"}
        if not required <= set(members):
            raise ValueError("RECOVERY_COMPILED_PLAN_OR_LEDGER_MISSING")
        index = json.loads(archive.read("recovery/index.json"))
        report = json.loads(archive.read("diagnostics/partial-result.json"))
        if index.get("schema") != "mmm/recovery-workspaces-v1":
            raise ValueError("RECOVERY_INDEX_SCHEMA_INVALID")
        from .complete_spec import CompleteProposal
        proposal_bytes = archive.read("plan/execution-proposal.json")
        proposal = CompleteProposal.from_dict(json.loads(proposal_bytes))
        proposal_hash = proposal.calculate_hash()
        if report.get("complete_proposal_hash") != proposal_hash:
            raise ValueError("RECOVERY_APPROVED_PROPOSAL_MISMATCH")
        projects = index.get("workspaces")
        if not isinstance(projects, list) or len(projects) != 1 or not isinstance(projects[0], dict):
            raise ValueError("RECOVERY_WORKSPACE_MANIFEST_INVALID")
        project = projects[0].get("project")
        if not isinstance(project, str) or not _allowed_relative(project + "/build.gradle"):
            raise ValueError("RECOVERY_WORKSPACE_PATH_INVALID")
        original_project = Path(str(report.get("project_root") or ""))
        if original_project != destination / project:
            raise ValueError("RECOVERY_ORIGINAL_WORKSPACE_REQUIRED: " + str(original_project))
        stage = Path(tempfile.mkdtemp(prefix=".mmm-recovery-", dir=root))
        try:
            count = 0
            for item in infos:
                if not item.filename.startswith("recovery/") or item.filename == "recovery/index.json" or item.is_dir():
                    continue
                relative = item.filename.removeprefix("recovery/")
                if not _allowed_relative(relative):
                    raise ValueError("RECOVERY_UNAPPROVED_PATH: " + relative)
                if relative != ".minecraft_ai/work-ledger.sqlite3":
                    if not relative.startswith(project + "/"):
                        raise ValueError("RECOVERY_WORKSPACE_OWNERSHIP_INVALID")
                    count += 1
                target = stage.joinpath(*PurePosixPath(relative).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, target.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
                if target.name == "gradlew":
                    target.chmod(0o755)
            if count != projects[0].get("files"):
                raise ValueError("RECOVERY_WORKSPACE_FILE_COUNT_MISMATCH")
            meta = _metadata(stage / ".minecraft_ai/work-ledger.sqlite3")
            graph = json.loads((stage / project / ".minecraft_ai/work-graph.json").read_text())
            if (meta.get("proposal_hash") != proposal_hash
                    or meta.get("graph_hash") != report.get("work_graph_hash")
                    or graph.get("graph_hash") != meta.get("graph_hash")
                    or graph.get("proposal_hash") != proposal_hash):
                raise ValueError("RECOVERY_WORK_GRAPH_IDENTITY_MISMATCH")
            # Original valid task/receipt hashes are retained unchanged.
            # The orchestrator syncs the plan against the current implementation.
            if destination.exists():
                raise ValueError("RECOVERY_DESTINATION_EXISTS")
            from .cross_graph_source_recovery import write_recovery_origin
            write_recovery_origin(stage, origin_run=run_name, project=project,
                proposal_hash=proposal_hash, graph_hash=meta["graph_hash"])
            stage.rename(destination)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        saved = output / ("recovered-" + proposal_hash.removeprefix("sha256:")[:16] + ".json")
        temp = saved.with_suffix(".tmp")
        temp.write_bytes(proposal_bytes)
        os.replace(temp, saved)
    print("RECOVERY_WORKSPACE_RESTORED:", destination, "files=", count,
          "proposal=", proposal_hash, flush=True)
    return saved
