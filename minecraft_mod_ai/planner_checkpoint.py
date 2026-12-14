"""Crash-resumable, input-bound checkpoints for expensive authored planning.

Only model outputs already accepted by the existing schema validators are stored.
The authoritative content graph is still compiled and validated on first creation.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import uuid
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

from .model_concurrency import (
    model_execution_publication,
    raise_if_model_execution_cancelled,
)

_SCHEMA = "mmm/planner-checkpoint-v2"

# A Git commit can change trace formatting, Gradle provisioning or content
# generation without changing the already-authored game design. Hash the actual
# contract owners instead of invalidating every expensive planner result.
_PLANNER_OWNER_FILES = (
    "request_scope.py",
    "request_scope_coverage.py",
    "request_structured_design.py",
    "request_record_ownership.py",
    "authored_structured_design.py",
    "planning_detail_template.py",
    "planning_detail_slots.py",
    "planning_work_graph.py",
    "planning_section_dependencies.py",
    "worksheet_atomic_chunker.py",
    # Explicit semantic owners: dynamic intra-function imports may not be
    # visible to an import-closure scanner. Cache identity must change when
    # a role-ownership or atomic-composition contract changes.
    "worksheet_semantic_completion.py",
    "worksheet_atomic_proposition.py",
    "worksheet_symbolic_expression.py",
    "worksheet_causal_effects.py",
    "worksheet_mutation_effects.py",
    "worksheet_value_origins.py",
    "worksheet_field_semantics.py",
    "worksheet_concern_batch_author.py",
    "planner_state_authoring.py",
    "typed_action_authoring.py",
    "structured_state_runtime.py",
)
_CONTENT_OWNER_FILES = (
    "authored_content_contract.py",
    "content_design_graph.py",
    "content_design_contract.py",
    "source_recipe_collection.py",
    "conversion_material_admission.py",
    "runtime_material_contract.py",
    "design_record_runtime.py",
    "bounded_record_template.py",
    "single_record_template.py",
    "design_generation_schema.py",
    "task_template_input.py",
)


def _owner_contract_fingerprint(files: Sequence[str], templates: Sequence[str]) -> str:
    root = Path(__file__).resolve().parent
    sources = [root / filename for filename in files]
    for template_subdir in templates:
        sources.extend(sorted((root / "templates" / template_subdir).rglob("*.yaml")))
    digest = hashlib.sha256()
    for path in sorted(sources):
        if not path.is_file():
            raise FileNotFoundError(f"PLANNER_CONTRACT_SOURCE_MISSING: {path}")
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    # The old fixed list missed helpers imported by the planner (including
    # full-row authoring and decoder contracts). An old validated design could
    # be reused after the semantics of its producing code changed. Bind cache
    # identity to the actual transitively imported implementation, while still
    # excluding unrelated project/CI source changes.
    from .implementation_source_closure import (
        fingerprint_installed_source_closure,
    )
    digest.update(fingerprint_installed_source_closure(
        [path for path in sources if path.suffix == ".py"],
        namespace="planner:" + ",".join(files),
    ).encode("ascii"))
    return digest.hexdigest()


def _planner_contract_fingerprint() -> str:
    return _owner_contract_fingerprint(
        _PLANNER_OWNER_FILES, ("feature", "criterion", "prompt", "response"),
    )


def _content_contract_fingerprint() -> str:
    return _owner_contract_fingerprint(_CONTENT_OWNER_FILES, ("design",))


def _digest(value: Any) -> str:
    data = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _media_identity(paths: Sequence[str | Path]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for raw in paths:
        path = Path(raw).expanduser().resolve(strict=True)
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result.append({"path": str(path), "sha256": digest.hexdigest()})
    return result


_LEGACY_SCHEMA = "mmm/planner-checkpoint-v1"


def _load_compatible_legacy_checkpoint(
    directory: Path, identity: Mapping[str, Any], source_revision: str,
) -> dict[str, Any] | None:
    """Find a content-addressed v1 checkpoint from an unchanged planner ABI.

    A v1 file contains no readable prompt identity; never infer identity from
    its contents or scan unknown users' checkpoints. Calculate the exact old
    key using ancestor Git commits plus the caller's original identity.
    """
    repo_root = Path(__file__).resolve().parent.parent
    try:
        history = subprocess.run(
            ["git", "-C", str(repo_root), "rev-list", "HEAD"],
            capture_output=True, text=True, check=True, timeout=20,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return None

    owner_paths = [
        f"minecraft_mod_ai/{name}" for name in _PLANNER_OWNER_FILES
    ]
    owner_paths.extend(
        f"minecraft_mod_ai/templates/{name}"
        for name in ("feature", "criterion", "prompt", "response")
    )
    # A legacy v1 receipt has no transitive implementation fingerprint.
    # Direct owner-file checks could certify a stale design after a newly
    # imported decoder/worksheet helper changed. There is no sound way to
    # reconstruct its original transitive graph from the receipt alone, so
    # only reuse v1 when the ENTIRE installed Python package is unchanged
    # since its source revision. Current v2 checkpoints retain the precise
    # transitive owner graph and do not pay this conservative migration cost.
    owner_paths.append("minecraft_mod_ai")
    for revision in history:
        if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
            continue
        legacy_identity = {
            key: value for key, value in identity.items()
            if key != "planner_contract_sha256"
        }
        legacy_identity["schema"] = _LEGACY_SCHEMA
        legacy_identity["source_revision"] = revision
        legacy_key = _digest(legacy_identity)
        legacy_path = directory / f"{legacy_key}.json"
        if not legacy_path.is_file():
            continue
        try:
            saved = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not (
            isinstance(saved, dict)
            and saved.get("schema") == _LEGACY_SCHEMA
            and saved.get("identity_sha256") == legacy_key
            and isinstance(saved.get("request_scope"), dict)
            and isinstance(saved.get("structured_sections"), dict)
        ):
            continue
        try:
            changed = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "--name-only",
                 revision, "HEAD", "--", *owner_paths],
                capture_output=True, text=True, check=True, timeout=20,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if changed:
            continue
        # Move only validated authored stages, never an old content graph or
        # partially admitted content records. Content has its own ABI owner.
        return {
            "request_scope": deepcopy(saved["request_scope"]),
            "structured_sections": deepcopy(saved["structured_sections"]),
            "request_designs": deepcopy(saved.get("request_designs") or {}),
        }
    return None


PLANNING_ARCHIVE_MEMBER = "plan/planner-checkpoint.json"


def _restore_planner_checkpoint(archive_path, destination, key):
    from .checkpoint_transaction import checkpoint_file_lock

    with zipfile.ZipFile(archive_path) as archive:
        entries = [entry for entry in archive.infolist() if entry.filename == PLANNING_ARCHIVE_MEMBER]
        if not entries:
            raise ValueError("PLANNING_CHECKPOINT_MISSING: ZIP contains no accepted planner checkpoint")
        if len(entries) != 1 or entries[0].file_size > 128 * 1024 * 1024:
            raise ValueError("PLANNING_CHECKPOINT_ARCHIVE_INVALID")
        raw = archive.read(entries[0])
    saved = json.loads(raw)
    if not isinstance(saved, dict) or saved.get("schema") != _SCHEMA or saved.get("identity_sha256") != key:
        raise ValueError("PLANNING_CHECKPOINT_INPUT_MISMATCH: check prompt, model, target, inputs and planner version")
    with checkpoint_file_lock(destination):
        if destination.exists():
            # A prior local run may have advanced past the downloaded snapshot.
            existing = json.loads(destination.read_bytes())
            if existing.get("schema") != _SCHEMA or existing.get("identity_sha256") != key:
                raise ValueError("PLANNING_CHECKPOINT_DESTINATION_INVALID")
            return
        temp = destination.with_name("." + destination.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temp.write_bytes(raw)
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)


class PlannerCheckpoint:
    """Persist completed planner records across Colab cell/kernel reruns.

    A new prompt, media content, model, target or planner ABI gets a distinct
    namespace. A content ABI or catalog change invalidates only content records.
    No guessed record is substituted for an uncached result.
    """

    def __init__(
        self,
        *,
        prompt: str,
        media_paths: Sequence[str | Path] = (),
        existing_input_sha256: str = "",
        model_id: str = "",
        target_version: str = "",
        target_loader: str = "",
        source_revision: str = "",
        recovery_archive: str | Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        # The source commit is diagnostic metadata, not a cache identity.
        # Only a change to a relevant schema/semantic owner should invalidate.
        self.source_revision = source_revision
        self.enabled = os.environ.get(
            "MMM_PLAN_CHECKPOINT_ENABLED", "1"
        ).strip().lower() not in {"0", "false", "off", "no"}
        identity = {
            "schema": _SCHEMA,
            "prompt": prompt,
            "media": _media_identity(media_paths) if self.enabled else [],
            "existing_input_sha256": existing_input_sha256,
            "model_id": model_id,
            "target_version": target_version,
            "target_loader": target_loader,
            "planner_contract_sha256": _planner_contract_fingerprint(),
        }
        self._key = _digest(identity)
        directory = os.environ.get("MMM_PLAN_CHECKPOINT_DIR", "").strip()
        if directory:
            root = Path(directory).expanduser()
        elif os.environ.get("MMM_COLAB_SETUP_RECEIPT", "").strip():
            root = Path("/content/mmm-output/plan-checkpoints")
        else:
            root = Path.cwd() / ".mmm" / "plan-checkpoints"
        self.path = root / (self._key + ".json")
        if recovery_archive is not None:
            if not self.enabled:
                raise ValueError("PLANNING_CHECKPOINT_DISABLED")
            _restore_planner_checkpoint(recovery_archive, self.path, self._key)
        self._data: dict[str, Any] = {
            "schema": _SCHEMA,
            "identity_sha256": self._key,
            "structured_sections": None,
            "request_scope": None,
            "request_designs": {},
            "request_design_sections": {},
            "request_design_stages": {},
            "catalog_sha256": None,
            "content_progress": {},
            "content_design": None,
        }
        # Capture the precise version this instance read, not merely the
        # current in-memory dictionary. Other kernels may publish independent
        # feature pages before this instance reaches its next save.
        self._disk_snapshot = deepcopy(self._data)
        self._disk_present = False
        if self.enabled:
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError):
                saved = None
            if (
                isinstance(saved, dict)
                and saved.get("schema") == _SCHEMA
                and saved.get("identity_sha256") == self._key
            ):
                self._data.update(saved)
                self._disk_snapshot = deepcopy(self._data)
                self._disk_present = True
            else:
                # Reuse an expensive v1 design only when its original
                # content-addressed identity is proven and no planner owner
                # changed since that commit. This does NOT reuse content
                # outputs from the old implementation.
                legacy = _load_compatible_legacy_checkpoint(
                    root, identity, source_revision,
                )
                if legacy is not None:
                    self._data.update(legacy)
                    print(
                        "PLAN_CHECKPOINT_MIGRATION: accepted v1 authored design; "
                        "content generation will be revalidated",
                        flush=True,
                    )
                    self._write()

    def _write(self) -> None:
        if not self.enabled:
            return
        from .checkpoint_transaction import (
            CheckpointConcurrentConflict,
            checkpoint_file_lock,
            merge_checkpoint,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with checkpoint_file_lock(self.path):
            if self.path.exists():
                if self.path.is_symlink() or not self.path.is_file():
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_SOURCE_NOT_REGULAR_FILE")
                try:
                    observed = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeError) as exc:
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_DISK_CORRUPT") from exc
                if not isinstance(observed, dict):
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_DISK_CORRUPT")
            else:
                if self._disk_present:
                    raise CheckpointConcurrentConflict(
                        "PLANNER_CHECKPOINT_DISAPPEARED")
                observed = deepcopy(self._disk_snapshot)

            merged = merge_checkpoint(
                self._disk_snapshot, self._data, observed,
            )
            temporary = self.path.with_name(
                "." + self.path.name + "." + uuid.uuid4().hex + ".tmp"
            )
            try:
                with temporary.open("w", encoding="utf-8") as handle:
                    json.dump(
                        merged, handle, sort_keys=True, ensure_ascii=False,
                        separators=(",", ":"), allow_nan=False,
                    )
                    handle.write("\n")
                # Serialize/cross-check under the OS lock; publish only after
                # both local and foreign accepted records are preserved.
                with model_execution_publication():
                    os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self._data = merged
            self._disk_snapshot = deepcopy(merged)
            self._disk_present = True

    def load_sections(self) -> dict[str, Any] | None:
        value = self._data.get("structured_sections")
        return deepcopy(value) if isinstance(value, dict) else None

    def load_request_scope(self) -> dict[str, Any] | None:
        value = self._data.get("request_scope")
        return deepcopy(value) if isinstance(value, dict) else None

    def save_request_scope(self, scope: Mapping[str, Any]) -> None:
        with self._lock:
            previous = self._data.get("request_scope")
            self._data["request_scope"] = deepcopy(dict(scope))
            try:
                self._write()
            except BaseException:
                self._data["request_scope"] = previous
                raise

    def save_scope_and_sections(self, scope, sections):
        """Publish an expanded scope and its merged design in one transaction."""
        with self._lock:
            keys = ("request_scope", "structured_sections", "request_designs",
                    "request_design_sections", "request_design_stages",
                    "catalog_sha256", "content_progress", "content_design")
            original = {key: deepcopy(self._data.get(key)) for key in keys}
            try:
                self._data.update({
                    "request_scope": deepcopy(dict(scope)),
                    "structured_sections": deepcopy(dict(sections)),
                    "request_designs": {}, "request_design_sections": {},
                    "request_design_stages": {}, "catalog_sha256": None,
                    "content_progress": {}, "content_design": None,
                })
                self._write()
            except BaseException:
                self._data.update(original)
                raise

    def load_request_design(self, feature, shared_variables):
        identity = _digest({"feature": feature, "shared_variables": shared_variables})
        with self._lock:
            cache = self._data.get("request_designs")
            row = cache.get(str(feature["requirement_id"])) if isinstance(cache, dict) else None
            if not isinstance(row, dict) or row.get("input_sha256") != identity:
                return None
            value = row.get("sections")
            return deepcopy(value) if isinstance(value, dict) else None

    def invalidate_request_design_stages(
        self, feature, section: str, concern: str | None = None,
    ) -> None:
        """Prevent replaying a semantically rejected section/concern forever."""
        prefix = (
            str(feature["requirement_id"]) + "::"
            + str(section) + "::"
        )
        if concern is not None:
            prefix += str(concern) + "::"
        with self._lock:
            cache = self._data.setdefault("request_design_stages", {})
            invalid = {
                key: deepcopy(value)
                for key, value in cache.items()
                if key.startswith(prefix)
            }
            if not invalid:
                return
            for key in invalid:
                cache.pop(key, None)
            try:
                self._write()
            except BaseException:
                cache.update(invalid)
                raise

    def load_request_design_stage(
        self, feature, shared_variables, stage: str, inputs,
    ):
        """Load only a completed, source-addressed batch/count decision."""
        key = str(feature["requirement_id"]) + "::" + stage
        identity = _digest({
            "feature": feature, "shared_variables": shared_variables,
            "stage": stage, "inputs": inputs,
        })
        with self._lock:
            saved = self._data.get("request_design_stages")
            row = saved.get(key) if isinstance(saved, dict) else None
            if not isinstance(row, dict) or row.get("input_sha256") != identity:
                return None
            return deepcopy(row.get("value"))

    def save_request_design_stage(
        self, feature, shared_variables, stage: str, inputs, value,
    ) -> None:
        """Publish a page only after its full projection passed host checks."""
        key = str(feature["requirement_id"]) + "::" + stage
        identity = _digest({
            "feature": feature, "shared_variables": shared_variables,
            "stage": stage, "inputs": inputs,
        })
        with self._lock:
            cache = self._data.setdefault("request_design_stages", {})
            previous = cache.get(key)
            cache[key] = {
                "input_sha256": identity,
                "value": deepcopy(value),
            }
            try:
                self._write()
            except BaseException:
                if previous is None:
                    cache.pop(key, None)
                else:
                    cache[key] = previous
                raise

    def load_request_design_section(
        self, feature, shared_variables, section, prerequisites,
    ):
        """Resume one validated section if its COMPLETE source/dependency ABI matches."""
        identity = _digest({
            "feature": feature, "shared_variables": shared_variables,
            "section": section, "prerequisites": prerequisites,
        })
        key = str(feature["requirement_id"]) + "::" + str(section)
        with self._lock:
            cache = self._data.get("request_design_sections")
            row = cache.get(key) if isinstance(cache, dict) else None
            if not isinstance(row, dict) or row.get("input_sha256") != identity:
                return None
            saved = row.get("section_data")
            return deepcopy(saved) if isinstance(saved, dict) else None

    def save_request_design_section(
        self, feature, shared_variables, section, prerequisites, section_data,
    ) -> None:
        """Publish only a complete canonical section after atomic validation."""
        from .authored_structured_design import normalize_structured_sections
        checked = normalize_structured_sections({section: section_data})
        identity = _digest({
            "feature": feature, "shared_variables": shared_variables,
            "section": section, "prerequisites": prerequisites,
        })
        key = str(feature["requirement_id"]) + "::" + str(section)
        with self._lock:
            cache = self._data.setdefault("request_design_sections", {})
            previous = cache.get(key)
            cache[key] = {
                "input_sha256": identity,
                "section_data": deepcopy(checked[section]),
            }
            # Once a complete section is accepted its partial batch copies
            # are redundant and would cause quadratic checkpoint growth.
            stages = self._data.setdefault("request_design_stages", {})
            old_stages = {
                key: deepcopy(row) for key, row in stages.items()
                if key.startswith(str(feature["requirement_id"]) + "::" + section + "::")
            }
            for stage_key in old_stages:
                stages.pop(stage_key, None)
            try:
                self._write()
            except BaseException:
                if previous is None:
                    cache.pop(key, None)
                else:
                    cache[key] = previous
                stages.update(old_stages)
                raise

    def save_request_design(self, feature, shared_variables, sections):
        identity = _digest({"feature": feature, "shared_variables": shared_variables})
        with self._lock:
            original = {
                key: deepcopy(self._data.get(key))
                for key in (
                    "request_designs", "request_design_sections",
                    "request_design_stages",
                )
            }
            try:
                cache = self._data.setdefault("request_designs", {})
                cache[str(feature["requirement_id"])] = {
                    "input_sha256": identity,
                    "sections": deepcopy(dict(sections)),
                }
                # Keep no redundant partial snapshots for an accepted feature.
                prefix = str(feature["requirement_id"]) + "::"
                for name in ("request_design_sections", "request_design_stages"):
                    rows = self._data.setdefault(name, {})
                    for key in list(rows):
                        if key.startswith(prefix):
                            rows.pop(key, None)
                self._write()
            except BaseException:
                self._data.update(original)
                raise

    def save_sections(self, sections: Mapping[str, Any]) -> None:
        with self._lock:
            previous_sections = self._data.get("structured_sections")
            previous_features = self._data.get("request_designs", {})
            previous_partials = self._data.get("request_design_sections", {})
            previous_stages = self._data.get("request_design_stages", {})
            self._data["structured_sections"] = deepcopy(dict(sections))
            self._data["request_designs"] = {}
            # Every feature and every subpage is now represented by the
            # canonical complete request design. Retaining copies indefinitely
            # makes the checkpoint grow quadratically with project size.
            self._data["request_design_sections"] = {}
            self._data["request_design_stages"] = {}
            try:
                self._write()
            except BaseException:
                self._data["structured_sections"] = previous_sections
                self._data["request_designs"] = previous_features
                self._data["request_design_sections"] = previous_partials
                self._data["request_design_stages"] = previous_stages
                raise

    def clear_sections(self) -> None:
        with self._lock:
            # A rejected canonical design must invalidate ALL of its parent
            # feature and page receipts. Otherwise the very next attempt loads
            # the same invalid feature cache and produces an identical failure.
            keys = (
                "structured_sections", "request_designs",
                "request_design_sections", "request_design_stages",
                "catalog_sha256", "content_progress", "content_design",
            )
            original = {key: deepcopy(self._data.get(key)) for key in keys}
            try:
                self._data.update({
                    "structured_sections": None,
                    "request_designs": {},
                    "request_design_sections": {},
                    "request_design_stages": {},
                    "catalog_sha256": None,
                    "content_progress": {},
                    "content_design": None,
                })
                self._write()
            except BaseException:
                self._data.update(original)
                raise

    def _select_catalog(self, catalog: Mapping[str, Any]) -> None:
        current = _digest({
            "catalog": catalog,
            "content_contract_sha256": _content_contract_fingerprint(),
        })
        if self._data.get("catalog_sha256") != current:
            self._data["catalog_sha256"] = current
            self._data["content_progress"] = {}
            self._data["content_design"] = None
        if not isinstance(self._data.get("content_progress"), dict):
            self._data["content_progress"] = {}

    def invalidate_content(self, catalog: Mapping[str, Any]) -> None:
        """Discard incompatible derived content, never the reviewed worksheet."""
        with self._lock:
            before = deepcopy(self._data)
            try:
                self._select_catalog(catalog)
                self._data["content_progress"] = {}
                self._data["content_design"] = None
                self._write()
            except BaseException:
                self._data = before
                raise

    def content_progress(self, catalog: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._select_catalog(catalog)
            return deepcopy(self._data["content_progress"])

    def save_content_record(self, binding: str, accepted: Any) -> None:
        with self._lock:
            raise_if_model_execution_cancelled()
            records = self._data["content_progress"]
            missing = object()
            previous = records.get(binding, missing)
            records[binding] = deepcopy(accepted)
            try:
                self._write()
            except BaseException:
                # A failed/cancelled rename must not leave a new completed
                # checkpoint visible through this instance's in-memory cache.
                if previous is missing:
                    records.pop(binding, None)
                else:
                    records[binding] = previous
                raise

    def load_content_design(self, catalog: Mapping[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            self._select_catalog(catalog)
            value = self._data.get("content_design")
            return deepcopy(value) if isinstance(value, dict) else None

    def save_content_design(
        self, catalog: Mapping[str, Any], design: Mapping[str, Any]
    ) -> None:
        with self._lock:
            # Every other checkpoint writer rolls back its accepted in-memory
            # state when disk publication fails. This final content-design
            # writer must do the same: a concurrent conflict must never leave
            # an uncommitted "completed" design available to later load calls.
            before = deepcopy(self._data)
            try:
                self._select_catalog(catalog)
                self._data["content_design"] = deepcopy(dict(design))
                self._write()
            except BaseException:
                self._data = before
                raise


__all__ = ["PlannerCheckpoint"]
