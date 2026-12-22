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
from contextlib import closing


def rebuild_incompatible_java_graph(proposal):
    """Re-lower stale Java dependency or interaction ownership from sealed decisions."""
    from .artifact_java_dependencies import JavaSourceSideMismatch, validate_java_dependency_sides
    from .artifact_job import parse_artifact_jobs

    authored = proposal.game_design.get("authored_plan")
    jobs = parse_artifact_jobs(proposal.game_design.get("_artifact_jobs") or ())
    try:
        validate_java_dependency_sides(jobs)
    except JavaSourceSideMismatch as exc:
        manifest = proposal.game_design.get("_authored_execution_manifest", {})
        feature_ids = {unit["job_id"] for unit in manifest.get("request_feature_units", ())}
        if not isinstance(authored, dict) or exc.consumer not in feature_ids:
            raise
        print("RECOVERY_RECOMPILE_SOURCE_SIDES:", exc, flush=True)
    else:
        reason = _graph_rebuild_reason(proposal, authored, jobs)
        if not reason:
            return proposal
        print(reason, flush=True)

    from .authored_plan import AuthoredPlan
    from .authored_production import lower_bound_authored_plan
    from .platform_catalog import adapter_for_lock_values
    from .production_state_compiler import compile_production_state_section

    plan = AuthoredPlan.from_dict(authored)
    if plan.requested_prompt != proposal.requested_prompt:
        raise ValueError("RECOVERY_AUTHORED_PROMPT_MISMATCH")
    # Rebuild every derived identity, including port edges, dry-compiled host files,
    # feature-unit hashes and the quality contract. Keep the prior ledger tied to its own graph.
    derived = {"_authored_execution_manifest", "_production_state_section", "_artifact_jobs",
               "_production_contract", "_resolved_version_context", "_artifact_version_contexts"}
    design = {k: v for k, v in proposal.game_design.items() if k not in derived}
    return lower_bound_authored_plan(
        plan, design=design, base=proposal.base_proposal,
        adapter=adapter_for_lock_values(proposal.base_proposal.spec.platform),
        production_state_section=compile_production_state_section(plan),
        existing_input_sha256=proposal.existing_input_sha256,
        external_runtime_required=proposal.external_runtime_required,
    )


def _graph_rebuild_reason(proposal, authored, jobs):
    if not isinstance(authored, dict):
        return None
    if _unbound_channels(proposal):
        return "RECOVERY_RECOMPILE_CHANNELS"
    if _has_stale_owners(proposal.game_design, authored, jobs):
        return "RECOVERY_RECOMPILE_INTERACTION_OWNERS"
    return None


def _unbound_channels(proposal):
    from .host_verified_network_payload import bind_internal_channel

    for module in getattr(proposal, "modules", ()):
        if (module.kind == "networking"
                and str(proposal.base_proposal.spec.platform.minecraft_version).startswith("26.")
                and bind_internal_channel(module.config) != module.config):
            return True
    return False


def _has_stale_owners(design, authored, jobs):
    from .authored_feature_implementation import gameplay_source_anchor

    rows = (authored.get("request_scope") or {}).get("requirements", ())
    features = {row["requirement_id"]: row for row in rows}
    units = (design.get("_authored_execution_manifest") or {}).get("request_feature_units", ())
    owners = {}
    for unit in units:
        if not unit.get("path", "").startswith("src/main/java/"):
            continue
        for rid in unit.get("requirement_ids", ()):
            anchor = gameplay_source_anchor(authored.get("requested_prompt", ""), features.get(rid, {}))
            if anchor is not None and owners.setdefault(anchor, unit["job_id"]) != unit["job_id"]:
                return True
    return _has_duplicate_runtime_interaction(authored, jobs)


def _has_duplicate_runtime_interaction(authored, jobs):
    from .artifact_expansion import FACT_TO_CANONICAL_LEAVES
    from .authored_plan import AuthoredPlan
    from .authored_production import runtime_owned_interaction_facts
    from .prompt_fact_types import FactType
    from .implementation_fact import ImplementationFact

    leaves = {leaf for kind in (FactType.CUSTOM_ITEM_BEHAVIOR, FactType.CUSTOM_BLOCK_BEHAVIOR)
              for leaf in FACT_TO_CANONICAL_LEAVES[kind]}
    interactions = {(job.owner_module, job.canonical_leaf) for job in jobs if job.canonical_leaf in leaves}
    if not interactions:
        return False
    plan = AuthoredPlan.from_dict(authored)
    facts = [ImplementationFact.from_dict(row) for row in plan.content_design.get("_implementation_facts", ())]
    duplicates = runtime_owned_interaction_facts(plan, facts)
    job_owners = {job.owner_module for job in jobs}
    obsolete, required = set(), set()
    for fact in facts:
        for leaf in FACT_TO_CANONICAL_LEAVES.get(fact.fact_type, ()):
            key = (fact.subject, leaf)
            if key in interactions:
                owners = duplicates.get(fact.fact_id)
                if owners and set(owners) <= job_owners:
                    obsolete.add(key)
                else:
                    required.add(key)
    return bool(obsolete - required)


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
    # sqlite3's transaction context manager does not close its connection.
    # Release the handle before moving or deleting the staged tree (Windows).
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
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



def restore_plan_or_result(archive_path, *, workspace_root, run_name, output_root):
    """Resume a real result workspace, or the latest authored planning stage.

    A production failure before a work graph exists has no ledger to restore.
    Never fabricate one. Prefer the last fully authored snapshot over the
    original input, but retain the original as the user's approval source.
    """
    from .authored_plan import AuthoredPlan
    from .complete_spec import CompleteProposal
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("RECOVERY_DUPLICATE_ARCHIVE_MEMBER")
        if "recovery/.minecraft_ai/work-ledger.sqlite3" in names:
            return restore_production_result(archive_path, workspace_root=workspace_root,
                run_name=run_name, output_root=output_root)
        candidates = ("plan/execution-proposal.json", "plan/prepared-proposal.json",
                      "plan/production-input.json", "plan/proposal.json")
        selected = next((name for name in candidates if name in names), None)
        if selected is None:
            raise ValueError("RECOVERY_PLAN_MISSING")
        if archive.getinfo(selected).file_size > 128 * 1024 * 1024:
            raise ValueError("RECOVERY_PLAN_TOO_LARGE")
        raw = archive.read(selected)
        parsed = json.loads(raw)
        if parsed.get("schema_version") == "mmm/authored-plan-v2":
            plan = AuthoredPlan.from_dict(parsed)
            if selected == "plan/prepared-proposal.json" and not plan.typed_plan_ir:
                raise ValueError("RECOVERY_PREPARED_PLAN_INVALID")
        else:
            plan = CompleteProposal.from_dict(parsed)
        # Preserve the original input identity when selecting a later authored
        # snapshot. No arbitrary archive entry becomes the approved prompt.
        original = next((name for name in ("plan/production-input.json", "plan/proposal.json")
                         if name in names), None)
        if original is not None and original != selected:
            if archive.getinfo(original).file_size > 128 * 1024 * 1024:
                raise ValueError("RECOVERY_PLAN_TOO_LARGE")
            prior = json.loads(archive.read(original))
            if (prior.get("requested_prompt") != parsed.get("requested_prompt")
                    or prior.get("existing_input_sha256", "") != parsed.get("existing_input_sha256", "")):
                raise ValueError("RECOVERY_INPUT_IDENTITY_MISMATCH")
        import hashlib
        output = Path(output_root).expanduser().resolve()
        output.mkdir(parents=True, exist_ok=True)
        target = output / ("recovered-plan-" + hashlib.sha256(raw).hexdigest()[:16] + ".json")
        if target.is_symlink():
            raise ValueError("RECOVERY_DESTINATION_SYMLINK")
        if target.exists():
            if target.read_bytes() != raw:
                raise ValueError("RECOVERY_DESTINATION_CONFLICT")
        else:
            with tempfile.NamedTemporaryFile(dir=output, prefix=".recovered-plan-",
                                             delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(raw)
            try:
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        print("RECOVERY_PLAN_RESTORED:", selected, "->", target,
              "typed_ir=", bool(getattr(plan, "typed_plan_ir", None)),
              "workspace_restored=False", flush=True)
        return target
