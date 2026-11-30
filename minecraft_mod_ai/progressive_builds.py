"""Incremental build candidates from stable, completed production waves.

Candidates are NEVER release receipts. A failed/unfinished feature must not replace
the last compiled JAR. Build work runs on an immutable project snapshot, so later
generation can continue without racing Gradle against live source mutations.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from collections.abc import Mapping, Sequence

from .platform_backend_contract import (
    LOCAL_AI_SIDECAR_INTEGRATION_TYPE,
    RESEARCH_SHARD_INTEGRATION_TYPE,
)

from .runner import GradleRunner, production_gradle_cache_dir
from .compiled_fabric_classes import (
    missing_compiled_fabric_classes, source_ui_requires_feature_closure,
)


def progressive_builds_enabled() -> bool:
    raw = os.environ.get("MMM_PROGRESSIVE_BUILDS", "").strip().lower()
    if raw:
        return raw not in {"0", "false", "off", "no"}
    # Existing production/CI invocations retain their historical build policy.
    # The user-facing Colab production path gets incremental artifacts by default.
    return bool(os.environ.get("MMM_COLAB_SETUP_RECEIPT", "").strip())


def _ignore_build_outputs(directory: str, names: list[str]) -> set[str]:
    # Keep the immutable platform lock needed by GradleRunner, but do not
    # duplicate every JDT/Gradle/checkpoint log in .minecraft_ai per feature.
    # Compiling a source snapshot produces its OWN .minecraft_ai/logs.
    if Path(directory).name == ".minecraft_ai":
        return set(names) - {"platform-lock.json"}
    return set(names) & {
        ".git", ".gradle", "build", "run", ".cache", ".mmm",
        "node_modules", "__pycache__", ".pytest_cache",
    }


def _has_accepted_runtime_feature(
    generation_nodes: Sequence[object],
    accepted_node_ids: Sequence[str],
) -> bool:
    """A research-only ledger write is not an implemented Minecraft feature."""
    accepted = set(accepted_node_ids)
    # A registered item is a dependency for a feature, not proof of its
    # behavior. The approved graph may contain explicit source-owned gameplay
    # integration jobs (e.g. seasonal agriculture, cooking, calendar). Do not
    # offer a misleading early JAR while all those implementations are still
    # pending. A successful feature wave must include an accepted implementation
    # node, not merely the registry inputs it depends on.
    authored_feature_nodes = []
    for node in generation_nodes:
        payload = getattr(node, "payload", None)
        if not isinstance(payload, Mapping) or payload.get("kind") != "module-shard":
            continue
        if any(
            isinstance(member, Mapping)
            and member.get("kind") == "integration"
            and isinstance(member.get("config"), Mapping)
            and member["config"].get("integration_type") == "artifact_graph_owned"
            for member in (payload.get("members") or ())
        ):
            authored_feature_nodes.append(node)
    if authored_feature_nodes:
        generation_ids = {getattr(node, "node_id", None) for node in generation_nodes}
        return any(
            getattr(node, "node_id", None) in accepted
            and all(dep not in generation_ids or dep in accepted
                    for dep in getattr(node, "dependencies", ()))
            for node in authored_feature_nodes
        )
    # A typed host may contain real executable IR, but it is NOT a complete
    # requested feature when the approved graph still has separate gameplay
    # producers. A host-only JAR would otherwise be offered before any content
    # or source-owned behavior actually exists. Host-only approved graphs may
    # still yield their own build-only artifact.
    standalone_host = not any(
        isinstance(getattr(node, "payload", None), Mapping)
        and node.payload.get("kind") == "module-shard"
        and node.payload.get("generation_stage") in {"content", "system", "entity"}
        and any(
            isinstance(member, Mapping)
            and not (
                member.get("kind") == "integration"
                and isinstance(member.get("config"), Mapping)
                and member["config"].get("integration_type") in {
                    RESEARCH_SHARD_INTEGRATION_TYPE,
                    LOCAL_AI_SIDECAR_INTEGRATION_TYPE,
                }
            )
            for member in (node.payload.get("members") or ())
        )
        for node in generation_nodes
    )
    for node in generation_nodes:
        payload = getattr(node, "payload", None)
        if not isinstance(payload, Mapping) or payload.get("kind") != "module-shard":
            continue
        if getattr(node, "node_id", None) not in accepted:
            continue
        if payload.get("generation_stage") == "host" and not standalone_host:
            continue
        members = payload.get("members")
        if not isinstance(members, (list, tuple)):
            continue
        for member in members:
            if not isinstance(member, Mapping):
                continue
            config = member.get("config")
            if not isinstance(config, Mapping):
                config = {}
            metadata_or_sidecar_only = (
                member.get("kind") == "integration"
                and config.get("integration_type") in {
                    RESEARCH_SHARD_INTEGRATION_TYPE,
                    LOCAL_AI_SIDECAR_INTEGRATION_TYPE,
                }
            )
            if not metadata_or_sidecar_only:
                return True
    return False


def _has_compilable_generation_prefix(
    generation_nodes: Sequence[object],
    accepted_node_ids: Sequence[str],
) -> bool:
    """Admit real completed content to a BUILD_ONLY compilation attempt.

    Runtime feature completion is deliberately a different gate. Registry
    dependencies may be useful build artifacts even when an approved gameplay
    integration is still pending. No placeholder Java or runtime attestation is
    created here; the snapshot must still pass the actual Gradle/JAR checks.
    """
    if _has_accepted_runtime_feature(generation_nodes, accepted_node_ids):
        return True
    accepted = set(accepted_node_ids)
    generation_ids = {getattr(node, "node_id", None) for node in generation_nodes}
    for node in generation_nodes:
        if getattr(node, "node_id", None) not in accepted:
            continue
        payload = getattr(node, "payload", None)
        if not isinstance(payload, Mapping) or payload.get("kind") != "module-shard":
            continue
        if payload.get("generation_stage") not in {"content", "system", "entity"}:
            continue
        if any(dep in generation_ids and dep not in accepted
               for dep in getattr(node, "dependencies", ())):
            continue
        for member in payload.get("members") or ():
            if not isinstance(member, Mapping) or not member.get("kind"):
                continue
            config = member.get("config") or {}
            if not isinstance(config, Mapping):
                continue
            if (member["kind"] == "integration"
                    and config.get("integration_type") in {
                        RESEARCH_SHARD_INTEGRATION_TYPE,
                        LOCAL_AI_SIDECAR_INTEGRATION_TYPE,
                    }):
                continue
            return True
    return False


def has_publishable_generation_prefix(generation_nodes, accepted_node_ids, manifest):
    """Do not publish registry inputs as an implemented authored feature.

    Source UI is scaffolded as one exposed dispatch surface, so a candidate
    with any of its approved source owners missing can invoke an unbound
    listener. Other authored plans retain independent feature candidates.
    """
    units = manifest.get("request_feature_units") or ()
    if not units:
        return _has_compilable_generation_prefix(generation_nodes, accepted_node_ids)
    if not _has_accepted_runtime_feature(generation_nodes, accepted_node_ids):
        return False
    if not source_ui_requires_feature_closure(manifest):
        return True
    accepted = set(accepted_node_ids)
    generation_ids = {getattr(node, "node_id", None) for node in generation_nodes}
    module_ids = {
        member.get("module_id")
        for node in generation_nodes
        if getattr(node, "node_id", None) in accepted
        and all(dep not in generation_ids or dep in accepted
                for dep in getattr(node, "dependencies", ()))
        for member in getattr(node, "payload", {}).get("members", ())
        if isinstance(member, Mapping)
    }
    return all(unit["module_id"] in module_ids for unit in units)


def select_first_native_feature(
    nodes: Sequence[object], task_states: Mapping[str, str],
) -> str | None:
    """Select one *ready* native feature for a single early build barrier.

    A native deterministic producer can generate real gameplay without waiting
    for an unrelated long model authoring call. This is only a cold-start
    preference: once this one task finishes, the normal parallel scheduler
    resumes. Never select research notes, sidecars, model-backed ArtifactGraph
    tasks, or tasks with missing prerequisites.
    """
    eligible: list[tuple[int, str]] = []
    stage_priority = {"content": 0, "system": 1, "host": 2, "entity": 3}
    for node in nodes:
        payload = getattr(node, "payload", None)
        if not isinstance(payload, Mapping) or payload.get("kind") != "module-shard":
            continue
        node_id = getattr(node, "node_id", None)
        if not isinstance(node_id, str) or task_states.get(node_id) != "pending":
            continue
        if getattr(node, "resource_class", None) != "cpu_io":
            continue
        stage = payload.get("generation_stage")
        if stage not in stage_priority:
            continue
        dependencies = getattr(node, "dependencies", ())
        if not isinstance(dependencies, (list, tuple)):
            continue
        if any(task_states.get(dep) not in {"succeeded", "completed"}
               for dep in dependencies):
            continue
        members = payload.get("members")
        routes = payload.get("production_routes")
        if not isinstance(members, list) or not members:
            continue
        if not isinstance(routes, list) or len(routes) != len(members):
            continue
        member_ids = {
            m.get("module_id") for m in members
            if isinstance(m, Mapping)
            and isinstance(m.get("module_id"), str)
            and m.get("kind") != "integration"
        }
        if len(member_ids) != len(members):
            continue
        route_ids = {
            route.get("module_id") for route in routes
            if isinstance(route, Mapping) and route.get("owner") == "native_host"
        }
        if route_ids != member_ids:
            continue
        eligible.append((stage_priority[stage], node_id))
    return min(eligible)[1] if eligible else None


def progressive_persistent_directory(
    output_root: Path, run_name: str, graph_hash: str,
) -> Path:
    """Bind Drive artifacts to one approved graph, never merely a run label."""
    digest = str(graph_hash).removeprefix("sha256:")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("PROGRESSIVE_INVALID_GRAPH_HASH")
    if not run_name or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_-"
                          for c in run_name):
        raise ValueError("PROGRESSIVE_INVALID_RUN_NAME")
    return (Path(output_root).expanduser().resolve() / "runs"
            / run_name / "progressive-builds" / digest)


def _is_sha256_ref(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and len(value) == 71
        and all(c in "0123456789abcdef" for c in value[7:])
    )


def _unaliased_file_within(raw: str | Path, directory: Path) -> Path:
    """Reject symlink hops, including inside the designated artifact directory.

    Calling resolve() before is_symlink() would silently erase evidence of a
    symlink into the same output tree. Reject path aliases before opening bytes.
    """
    root = Path(directory).resolve()
    lexical = Path(os.path.abspath(os.fspath(raw)))
    try:
        relative = lexical.relative_to(root)
    except ValueError as exc:
        raise ValueError("PROGRESSIVE_FILE_OUTSIDE_ALLOWED_DIRECTORY") from exc
    if not relative.parts:
        raise ValueError("PROGRESSIVE_FILE_NOT_REGULAR")
    candidate = root
    for part in relative.parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("PROGRESSIVE_FILE_SYMLINK")
    if not candidate.is_file():
        raise ValueError("PROGRESSIVE_FILE_NOT_REGULAR")
    return candidate


def _jar_matches_mod_id(path: Path, mod_id: str) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                return False
            descriptor = json.loads(archive.read("fabric.mod.json"))
            return (isinstance(descriptor, dict) and descriptor.get("id") == mod_id
                    and not missing_compiled_fabric_classes(archive))
    except (OSError, ValueError, UnicodeError, KeyError, zipfile.BadZipFile):
        return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def candidate_matches_node_epochs(row, current_epochs):
    nodes = row.get("completed_generation_nodes")
    recorded = row.get("node_recovery_epochs", {})
    if (not isinstance(nodes, list) or not nodes
            or any(not isinstance(node, str) or not node for node in nodes)
            or not isinstance(recorded, dict)):
        return False
    expected = {node: current_epochs[node] for node in nodes if node in current_epochs}
    return recorded == expected


def _best_receipt(rows: Sequence[dict]) -> dict | None:
    """Only supersede a compiled prefix if it includes every prior best node."""
    best: dict | None = None
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "BUILD_ONLY":
            continue
        nodes = row.get("completed_generation_nodes")
        if (not isinstance(nodes, list)
                or not all(isinstance(n, str) for n in nodes)
                or not isinstance(row.get("jar_path"), str)):
            continue
        if best is None:
            best = row
            continue
        earlier = set(best["completed_generation_nodes"])
        if earlier.issubset(set(nodes)):
            best = row
    return best


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(encoded, encoding="utf-8")
    os.replace(temporary, path)


def _compile_candidate(
    snapshot: Path, output_dir: Path, index: int,
    node_ids: tuple[str, ...], mod_id: str,
    previous_receipts: tuple[dict, ...] = (),
    persistent_dir: Path | None = None,
    node_recovery_epochs: Mapping[str, str] | None = None,
) -> dict:
    epochs = {node: node_recovery_epochs[node] for node in node_ids
              if node_recovery_epochs and node in node_recovery_epochs}
    receipt: dict = {
        "schema": "mmm/progressive-build-candidate-v1",
        "status": "FAILED", "build_only": True,
        "index": index, "completed_generation_nodes": list(node_ids),
        "node_recovery_epochs": epochs,
        "runtime_verified": False,
    }
    try:
        build = GradleRunner(
            production_gradle_cache_dir(),
            require_clean_build=False,
        ).build(snapshot, run_gametest=False).to_dict()
        receipt["gradle_status"] = build.get("status")
        if build.get("status") != "PASS":
            receipt["error"] = str(build.get("error") or "Gradle build did not pass")[:2000]
            return receipt
        source_manifest = build.get("build_input_manifest_sha256")
        if not _is_sha256_ref(source_manifest):
            raise ValueError("PROGRESSIVE_BUILD_INPUT_IDENTITY_MISSING")
        reported_jar_digest = build.get("jar_sha256")
        if not _is_sha256_ref(reported_jar_digest):
            raise ValueError("PROGRESSIVE_BUILD_JAR_IDENTITY_MISSING")
        raw = build.get("jar_path")
        if not isinstance(raw, str) or not raw:
            raise ValueError("PROGRESSIVE_JAR_MISSING")
        jar = _unaliased_file_within(raw, snapshot / "build" / "libs")
        with zipfile.ZipFile(jar) as archive:
            invalid = archive.testzip()
            if invalid:
                raise ValueError("PROGRESSIVE_JAR_CORRUPT: " + invalid)
            metadata = json.loads(archive.read("fabric.mod.json"))
            if metadata.get("id") != mod_id:
                raise ValueError("PROGRESSIVE_JAR_MOD_ID_MISMATCH")
            missing_classes = missing_compiled_fabric_classes(archive, project_root=snapshot)
            if missing_classes:
                raise ValueError("PROGRESSIVE_JAR_MISSING_CLASSES: " + ", ".join(missing_classes))
        from .compiled_resource_integrity import missing_compiled_resource_references
        missing_resources = missing_compiled_resource_references(
            jar, mod_id=mod_id,
        )
        # BUILD_ONLY certifies the Gradle compiler output, not that a client
        # can render every item or that dynamic gameplay passed. Surface
        # concrete missing assets in the durable candidate receipt.
        receipt["resource_integrity"] = (
            "PENDING" if missing_resources else "PASS"
        )
        receipt["unresolved_resource_paths"] = list(missing_resources)
        digest = _sha256(jar)
        if reported_jar_digest != "sha256:" + digest:
            raise ValueError("PROGRESSIVE_BUILD_JAR_IDENTITY_MISMATCH")
        target_dir = output_dir / "jars"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"candidate-{index:04d}-{digest[:12]}.jar"
        staged = target.with_suffix(".jar.tmp")
        shutil.copyfile(jar, staged)
        if _sha256(staged) != digest:
            raise ValueError("PROGRESSIVE_JAR_COPY_HASH_MISMATCH")
        os.replace(staged, target)
        receipt.update({
            "status": "BUILD_ONLY", "jar_path": str(target),
            "jar_sha256": digest,
            "build_input_manifest_sha256": source_manifest,
            "runtime_verified": False,
        })
        prior_best = _best_receipt(previous_receipts)
        prior_best_nodes = (
            set(prior_best["completed_generation_nodes"])
            if prior_best is not None else set()
        )
        prefix_regression = not prior_best_nodes.issubset(set(node_ids))
        if prefix_regression:
            receipt["supersedes_previous_best"] = False
        if persistent_dir is not None and not prefix_regression:
            # Colab /content is ephemeral. A verified-by-build-only candidate
            # must reach the explicitly configured Drive output before this
            # worker reports completion. Never replace the last good remote
            # artifact with a failed candidate.
            persisted: Path | None = None
            staging: Path | None = None
            try:
                destination = Path(persistent_dir).resolve() / "jars"
                destination.mkdir(parents=True, exist_ok=True)
                persisted = destination / target.name
                staging = destination / ("." + target.name + ".tmp")
                shutil.copyfile(target, staging)
                if _sha256(staging) != digest:
                    raise ValueError("PROGRESSIVE_PERSIST_HASH_MISMATCH")
                os.replace(staging, persisted)
                _write_json_atomic(Path(persistent_dir).resolve() / "latest.json", {
                    "schema": "mmm/progressive-persistent-build-v1",
                    "status": "BUILD_ONLY",
                    "jar_path": str(persisted),
                    "jar_sha256": digest,
                    "build_input_manifest_sha256": source_manifest,
                    "index": index,
                    "completed_generation_nodes": list(node_ids),
                    "node_recovery_epochs": epochs,
                    "runtime_verified": False,
                })
                receipt["persistent_jar_path"] = str(persisted)
                receipt["persistent_status"] = "PASS"
            except (OSError, ValueError) as exc:
                receipt["persistent_status"] = "FAILED"
                receipt["persistent_error"] = f"{type(exc).__name__}: {exc}"[:1000]
            finally:
                if staging is not None:
                    try:
                        staging.unlink(missing_ok=True)
                    except OSError as cleanup_exc:
                        receipt["persistent_cleanup_error"] = (
                            f"{type(cleanup_exc).__name__}: {cleanup_exc}"[:500]
                        )
        if prefix_regression:
            receipt["persistent_status"] = "SKIPPED_REGRESSIVE_PREFIX"
        return receipt
    except Exception as exc:
        receipt["error"] = f"{type(exc).__name__}: {exc}"[:2000]
        return receipt
    finally:
        # Persist recovery evidence inside the build worker, before its Future
        # becomes done. A long subsequent model call or coordinator crash must
        # not leave a valid JAR invisible until the next scheduler poll.
        try:
            _write_json_atomic(output_dir / f"candidate-{index:04d}.json", receipt)
            rows = [*previous_receipts, receipt]
            best = _best_receipt(rows)
            latest = str(best["jar_path"]) if best is not None else None
            _write_json_atomic(output_dir / "index.json", {
                "schema": "mmm/progressive-build-index-v1",
                "latest_verified_build_only_jar": latest,
                "candidates": rows,
            })
        finally:
            shutil.rmtree(snapshot, ignore_errors=True)


class ProgressiveBuildManager:
    """At most one background Gradle build, offered at quiescent source barriers.

    Generation remains parallel within its existing safe resource lanes.
    The scheduler calls offer() only when no source-mutating generation worker
    is active; independent model tasks may resume after the snapshot is copied.
    """

    def __init__(self, *, project_root: Path, run_root: Path, mod_id: str,
                 persistent_dir: Path | None = None, node_recovery_epochs=None):
        self.node_recovery_epochs = dict(node_recovery_epochs or {})
        self.project_root = Path(project_root).resolve()
        self.output_dir = Path(run_root).resolve() / "progressive-builds"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.mod_id = mod_id
        self.persistent_dir = (
            Path(persistent_dir).expanduser() if persistent_dir is not None else None
        )
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mmm_progressive_gradle")
        self._future: Future[dict] | None = None
        self._last_offered: tuple[str, ...] = ()
        self._number = 0
        self._receipts: list[dict] = []
        self._closed = False
        self._load_previous_results()
        self._recover_persistent_jar()

    def _recover_persistent_jar(self) -> None:
        """Restore a hash-verified prior build from this plan's Drive namespace.

        A recovered JAR is build-only evidence from an earlier execution. It
        does not mark a new generation node complete or certify gameplay.
        """
        if self.persistent_dir is None or self.best_jar is not None:
            return
        latest = self.persistent_dir / "latest.json"
        if not latest.is_file() or latest.is_symlink():
            return
        try:
            record = json.loads(latest.read_text(encoding="utf-8"))
            if (not isinstance(record, dict)
                    or record.get("schema") != "mmm/progressive-persistent-build-v1"
                    or record.get("status") != "BUILD_ONLY"
                    or record.get("runtime_verified") is not False
                    or not candidate_matches_node_epochs(record, self.node_recovery_epochs)):
                return
            digest = record.get("jar_sha256")
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                return
            source_manifest = record.get("build_input_manifest_sha256")
            if not _is_sha256_ref(source_manifest):
                return
            nodes = record.get("completed_generation_nodes")
            if (not isinstance(nodes, list) or not nodes
                    or not all(isinstance(value, str) and value for value in nodes)):
                return
            original = _unaliased_file_within(
                record.get("jar_path"), self.persistent_dir / "jars",
            )
            if _sha256(original) != digest:
                return
            with zipfile.ZipFile(original) as archive:
                if archive.testzip() is not None:
                    return
                metadata = json.loads(archive.read("fabric.mod.json"))
                if not isinstance(metadata, dict) or metadata.get("id") != self.mod_id:
                    return
                if missing_compiled_fabric_classes(archive):
                    return
            local = self.output_dir / "jars" / f"recovered-{digest[:12]}.jar"
            local.parent.mkdir(parents=True, exist_ok=True)
            staging = local.with_suffix(".jar.tmp")
            try:
                shutil.copyfile(original, staging)
                if _sha256(staging) != digest:
                    return
                os.replace(staging, local)
            finally:
                staging.unlink(missing_ok=True)
            self._number += 1
            receipt = {
                "schema": "mmm/progressive-build-candidate-v1",
                "status": "BUILD_ONLY", "build_only": True,
                "index": self._number,
                "jar_path": str(local), "jar_sha256": digest,
                "build_input_manifest_sha256": source_manifest,
                "completed_generation_nodes": nodes,
                "node_recovery_epochs": record.get("node_recovery_epochs", {}),
                "persistent_jar_path": str(original),
                "persistent_status": "PASS",
                "source": "PERSISTENT_RECOVERY", "runtime_verified": False,
            }
            self._receipts.append(receipt)
            _write_json_atomic(self.output_dir / f"candidate-{self._number:04d}.json", receipt)
            _write_json_atomic(self.output_dir / "index.json", {
                "schema": "mmm/progressive-build-index-v1",
                "latest_verified_build_only_jar": str(local),
                "candidates": self._receipts,
            })
        except (OSError, ValueError, TypeError, KeyError, UnicodeError,
                zipfile.BadZipFile, json.JSONDecodeError) as exc:
            print("PROGRESSIVE_PERSIST_RESTORE_UNAVAILABLE: "
                  f"{type(exc).__name__}: {str(exc)[:300]}", flush=True)

    def _load_previous_results(self) -> None:
        index = self.output_dir / "index.json"
        if not index.is_file() or index.is_symlink():
            return
        try:
            stored = json.loads(index.read_text(encoding="utf-8"))
            if stored.get("schema") != "mmm/progressive-build-index-v1":
                return
            rows = stored.get("candidates")
            if not isinstance(rows, list):
                return
            for row in rows:
                if not isinstance(row, dict) or type(row.get("index")) is not int:
                    continue
                self._number = max(self._number, row["index"])
                if row.get("status") == "BUILD_ONLY":
                    if (row.get("runtime_verified") is not False
                            or not candidate_matches_node_epochs(row, self.node_recovery_epochs)):
                        continue
                    try:
                        path = _unaliased_file_within(
                            str(row.get("jar_path") or ""), self.output_dir / "jars",
                        )
                    except (ValueError, OSError):
                        continue
                    if (_sha256(path) != row.get("jar_sha256")
                            or not _is_sha256_ref(
                                row.get("build_input_manifest_sha256")
                            )
                            or not _jar_matches_mod_id(path, self.mod_id)):
                        continue
                self._receipts.append(row)
            if self._receipts:
                last = self._receipts[-1]
                nodes = last.get("completed_generation_nodes")
                if (last.get("status") == "BUILD_ONLY" and isinstance(nodes, list)
                        and all(isinstance(n, str) for n in nodes)):
                    self._last_offered = tuple(sorted(set(nodes)))
                # A failed Gradle attempt cannot permanently exhaust the
                # accepted feature prefix. Permit one retry on an explicit
                # resume, but never retry it repeatedly inside one execution.
        except (OSError, ValueError, TypeError, UnicodeError):
            # Untrusted/stale receipts are not accepted as valid JAR evidence.
            self._receipts = []
            self._last_offered = ()

    @property
    def last_offered(self) -> tuple[str, ...]:
        return self._last_offered

    @property
    def ready_for_candidate(self) -> bool:
        return self._future is None or self._future.done()

    @property
    def best_jar(self) -> str | None:
        best = _best_receipt(self._receipts)
        return str(best["jar_path"]) if best is not None else None

    def poll(self) -> None:
        if self._future is None or not self._future.done():
            return
        receipt = self._future.result()
        self._future = None
        self._receipts.append(receipt)
        _write_json_atomic(self.output_dir / "index.json", {
            "schema": "mmm/progressive-build-index-v1",
            "latest_verified_build_only_jar": self.best_jar,
            "candidates": self._receipts,
        })
        status = receipt["status"]
        print("PROGRESSIVE_BUILD_RESULT: " + json.dumps({
            "status": status, "index": receipt["index"],
            "jar_path": receipt.get("jar_path"),
            "persistent_jar_path": receipt.get("persistent_jar_path"),
            "persistent_status": receipt.get("persistent_status"),
            "error": receipt.get("error"),
            "runtime_verified": False,
        }, ensure_ascii=False), flush=True)

    def offer(self, completed_nodes: tuple[str, ...]) -> bool:
        if self._closed:
            raise RuntimeError("PROGRESSIVE_BUILD_MANAGER_CLOSED")
        self.poll()
        nodes = tuple(sorted(set(completed_nodes)))
        if not nodes or nodes == self._last_offered or self._future is not None:
            return False
        self._number += 1
        snapshot = self.output_dir / f"snapshot-{self._number:04d}"
        if snapshot.exists():
            raise ValueError("PROGRESSIVE_SNAPSHOT_PATH_ALREADY_EXISTS")
        # The caller guarantees a quiescent source barrier. Never build against
        # the live project while next-generation work is mutating it.
        # Preserve links as links: never traverse out-of-project locations
        # while making an intermediate build candidate. Gradle's input
        # manifest rejects such links rather than silently following them.
        try:
            shutil.copytree(
                self.project_root, snapshot, ignore=_ignore_build_outputs,
                symlinks=True,
            )
        except BaseException:
            # A failed copy must not leave an orphan workspace that consumes
            # Colab disk or obstructs the next candidate numbering.
            shutil.rmtree(snapshot, ignore_errors=True)
            raise
        self._last_offered = nodes
        self._future = self._pool.submit(
            _compile_candidate, snapshot, self.output_dir, self._number, nodes,
            self.mod_id, tuple(self._receipts), self.persistent_dir,
            self.node_recovery_epochs,
        )
        print("PROGRESSIVE_BUILD_STARTED: " + json.dumps({
            "index": self._number, "completed_generation_nodes": list(nodes),
            "snapshot": str(snapshot),
        }, ensure_ascii=False), flush=True)
        return True

    def close(self, *, completed_nodes: tuple[str, ...] = ()) -> None:
        if self._closed:
            return
        try:
            # A model failure can leave a successful feature without a candidate
            # because a prior Gradle build was still in flight. At the quiescent
            # end of generation, await that build, then offer the final accepted
            # feature prefix once. The model is not invoked during this cleanup.
            if self._future is not None:
                self._future.result()
                self.poll()
            if completed_nodes:
                self.offer(completed_nodes)
        finally:
            self._closed = True
            self._pool.shutdown(wait=True, cancel_futures=False)
            try:
                self.poll()
            finally:
                print("PROGRESSIVE_BUILD_FINAL: " + json.dumps({
                    "best_jar": self.best_jar,
                    "best_persistent_jar": next((
                        row.get("persistent_jar_path") for row in reversed(self._receipts)
                        if row.get("persistent_status") == "PASS"
                        and isinstance(row.get("persistent_jar_path"), str)
                        and row.get("persistent_jar_path")
                    ), None),
                    "index_file": str(self.output_dir / "index.json"),
                    "candidate_count": len(self._receipts),
                    "runtime_verified": False,
                }, ensure_ascii=False), flush=True)
