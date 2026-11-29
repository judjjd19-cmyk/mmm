from __future__ import annotations

"""Bind validation diagnostics to the generation nodes that produced the affected files.

The durable work graph already knows how to invalidate a node plus its dependents.  The
missing link was semantic ownership: validation failures were not mapped back to the
smallest generation shard that produced the failing path, so callers either repaired
files out-of-band or had to replay a broad plan.

This contract makes that link explicit:
* every generation receipt yields an observation, even when it is not LLM-generated;
* batched receipts retain *all* module owners instead of the historical zip(first N)
  projection;
* host diagnostics are matched only against observed touched paths (fail closed when
  ownership is unknown);
* explicit invalidation targets the owning generation shard and its dependents;
* the normal execution path records its first result or failure.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import wraps
from pathlib import Path
from typing import Any

from .compiler_diagnostics import (
    compiler_log_diagnostics as _compiler_log_diagnostics,
)
from .root_cause_trace import emit_root_cause, trace_scope

_SCHEMA = "mmm/execution-feedback-replan-v1"
_PATH_TOKEN = re.compile(
    r"(?P<path>(?:[A-Za-z]:)?[^\s:'\"<>|]*?(?:src[/\\][^\s:'\"<>|]+|[A-Za-z0-9_.-]+\.(?:java|json|kt|kts|gradle|mcmeta|png|ogg)))"
)
_JAVAC_DIAGNOSTIC = re.compile(
    r"^[ \t]*(?P<path>(?:[A-Za-z]:)?[^:\r\n]+\.java):(?P<line>\d+):\s*"
    r"(?P<kind>error|warning):\s*(?P<message>[^\r\n]*)$",
    re.MULTILINE,
)
_BUILD_LOG_WINDOW_BYTES = 256 * 1024
_BASE_EXACT_SUFFIXES = (
    "build.gradle",
    "build.gradle.kts",
    "gradle.properties",
    "settings.gradle",
    "settings.gradle.kts",
    "src/main/resources/fabric.mod.json",
    "src/main/resources/pack.mcmeta",
)
_BASE_OWNED_PREFIXES = (
    "src/gametest/java/",
    "src/gametest/resources/",
)
_VERIFIER_INFRASTRUCTURE_CODES = frozenset(
    {"JDT_DIAGNOSTICS_UNAVAILABLE", "VERIFIER_UNAVAILABLE", "GRADLE_GAMETEST_TIMEOUT",
     "GRADLE_GAMETEST_EULA_REQUIRED", "GRADLE_COMPILE_TIMEOUT"}
)
_RELEASE_NOT_FOUND = re.compile(
    r"\brelease\s+(?P<major>\d+)\s+is\s+not\s+found\s+in\s+the\s+system\b",
    re.IGNORECASE,
)
_VERIFIER_UNAVAILABLE_TEXT = re.compile(
    r"\b(?:jdt(?:\s+diagnostics)?|verifier)\b[^\n]{0,160}\bunavailable\b",
    re.IGNORECASE,
)


def _sha(value: Any) -> str:
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return "sha256:" + hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _norm_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    if text.startswith("file://"):
        text = text[7:]
    return text.rstrip("/")


def _path_equivalent(left: str, right: str) -> bool:
    a = _norm_path(left).casefold()
    b = _norm_path(right).casefold()
    if not a or not b:
        return False
    if a == b:
        return True
    # Absolute/relative representations of the same project path are common in JDT
    # and Gradle.  Suffix matching is allowed only across a path separator; basename-
    # only matching would incorrectly merge same-named files from different modules.
    return a.endswith("/" + b) or b.endswith("/" + a)


def _host_base_owned_path(value: Any) -> bool:
    path = _norm_path(value).casefold()
    if not path:
        return False
    for suffix in _BASE_EXACT_SUFFIXES:
        folded = suffix.casefold()
        if path == folded or path.endswith("/" + folded):
            return True
    candidate = "/" + path.lstrip("/")
    for prefix in _BASE_OWNED_PREFIXES:
        marker = "/" + prefix.casefold()
        if marker in candidate:
            return True
    marker = "/src/main/resources/assets/"
    if marker not in candidate:
        return False
    tail = candidate.split(marker, 1)[1]
    parts = [part for part in tail.split("/") if part]
    return (
        len(parts) == 3
        and parts[1] == "lang"
        and parts[2] in {"en_us.json", "ko_kr.json"}
    )


def _failure_scalars(value: Any, *, depth: int = 0) -> list[tuple[str, str]]:
    if depth > 12:
        return []
    if isinstance(value, Mapping):
        result: list[tuple[str, str]] = []
        for key, child in value.items():
            key_text = str(key)
            if isinstance(child, Mapping) or (
                isinstance(child, Sequence)
                and not isinstance(child, (str, bytes, bytearray))
            ):
                result.extend(_failure_scalars(child, depth=depth + 1))
            elif child is not None:
                result.append((key_text, str(child)))
        return result[:4096]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        result: list[tuple[str, str]] = []
        for child in value:
            result.extend(_failure_scalars(child, depth=depth + 1))
            if len(result) >= 4096:
                break
        return result[:4096]
    if value is None:
        return []
    return [("", str(value))]


def _verifier_infrastructure_failure(feedback: Any) -> dict[str, Any] | None:
    scalars = _failure_scalars(feedback)
    matched_code = ""
    required_java: int | None = None
    matched_text = ""
    for key, text in scalars:
        normalized_key = key.casefold().replace("-", "_")
        normalized_text = text.strip()
        upper = normalized_text.upper()
        if (
            normalized_key in {"code", "error_code", "failure_code", "reason_code"}
            and upper in _VERIFIER_INFRASTRUCTURE_CODES
        ):
            matched_code = upper
            matched_text = normalized_text
        release_match = _RELEASE_NOT_FOUND.search(normalized_text)
        if release_match is not None:
            required_java = int(release_match.group("major"))
            matched_text = normalized_text
        if not matched_code and _VERIFIER_UNAVAILABLE_TEXT.search(normalized_text):
            matched_code = "VERIFIER_UNAVAILABLE"
            matched_text = normalized_text
    if not matched_code and required_java is None:
        return None
    if not matched_code:
        matched_code = "JDT_DIAGNOSTICS_UNAVAILABLE"
    canonical = {
        "code": matched_code,
        "required_java": required_java,
        "message": matched_text,
    }
    canonical["fingerprint"] = _sha(canonical)
    return canonical


def _diagnostic_file_path(value: Any) -> str:
    """Reject verifier source labels masquerading as filesystem paths."""

    path = _norm_path(value)
    if not path:
        return ""
    folded = path.casefold()
    if "/" in path or re.search(
        r"\.(?:java|kt|kts|json|gradle|mcmeta|png|ogg)$",
        folded,
    ):
        return path
    return ""


def _collect_paths(value: Any, *, limit: int = 4096) -> list[str]:
    """Use the generation receipt path authority for semantic observations."""

    from .generation_receipt_paths import receipt_mutation_paths

    return list(receipt_mutation_paths(value)[:limit])


def _receipt_owner_ids(module: Any, receipt: Mapping[str, Any]) -> list[str]:
    """Use receipt-declared semantic ownership before positional module fallback."""

    owners: set[str] = set()
    for key in ("module_id", "entity_id"):
        raw = receipt.get(key)
        if isinstance(raw, str) and raw.strip():
            owners.add(raw.strip())
    raw_modules = receipt.get("modules")
    if isinstance(raw_modules, Sequence) and not isinstance(
        raw_modules, (str, bytes, bytearray)
    ):
        for raw in raw_modules:
            if isinstance(raw, str) and raw.strip():
                owners.add(raw.strip())
            elif isinstance(raw, Mapping):
                raw_id = str(raw.get("module_id") or "").strip()
                if raw_id:
                    owners.add(raw_id)
    if not owners:
        module_id = str(getattr(module, "module_id", "") or "").strip()
        if module_id:
            owners.add(module_id)
    return sorted(owners)


def _semantic_observation(
    module: Any,
    receipt: Mapping[str, Any],
    *,
    dependent_ids: Iterable[str] = (),
) -> dict[str, Any]:
    config = getattr(module, "config", None)
    config = config if isinstance(config, Mapping) else {}
    task = config.get("evidence_task")
    task = task if isinstance(task, Mapping) else {}
    owners = _receipt_owner_ids(module, receipt)
    touched = sorted(_collect_paths(receipt))
    core: dict[str, Any] = {
        "schema_version": "mmm/semantic-task-observation-v2",
        # task_id remains for old readers; task_ids is the authoritative multi-owner
        # field for batched deterministic generators.
        "task_id": owners[0] if owners else str(getattr(module, "module_id", "") or ""),
        "task_ids": owners,
        "task_sha256": str(task.get("task_sha256") or ""),
        "requirement_refs": sorted(
            {
                str(value)
                for value in task.get("requirement_refs", ())
                if isinstance(value, str) and value.strip()
            }
        ),
        "gap_refs": sorted(
            {
                str(value)
                for value in task.get("gap_refs", ())
                if isinstance(value, str) and value.strip()
            }
        ),
        "applied_action_count": int(receipt.get("operation_count") or 0),
        "touched_paths": touched,
        "touched_paths_sha256": _sha(touched),
        "patch_receipt": receipt.get("patch_receipt"),
        "source_observation_receipt": receipt.get("source_observation_receipt"),
        "impact_probes": list(task.get("impact_probes") or ()),
        "affected_downstream_task_ids": sorted(
            {str(value) for value in dependent_ids if str(value).strip()}
        ),
        "status": "OBSERVED",
    }
    core["observation_sha256"] = _sha(core)
    return core


def semantic_execution_observation(
    module: Any,
    receipt: dict[str, Any],
    *,
    dependent_ids: Iterable[str],
) -> dict[str, Any] | None:
    """Canonical source-owned semantic observation for generation receipts."""

    if not isinstance(receipt, Mapping):
        return None
    return _semantic_observation(module, receipt, dependent_ids=dependent_ids)


semantic_execution_observation._mmm_multi_owner_observation = True  # type: ignore[attr-defined]


def _diagnostic_severity_is_error(item: Mapping[str, Any]) -> bool:
    raw = item.get("severity")
    if raw is None:
        return True
    try:
        return int(raw) <= 2
    except (TypeError, ValueError):
        text = str(raw).strip().casefold()
        return text in {"error", "fatal", "1", "2", ""}


def _diagnostics_from_value(value: Any, *, limit: int = 256) -> list[dict[str, Any]]:
    diagnostics: list[dict[str, Any]] = []
    seen: set[str] = set()

    def append(item: Mapping[str, Any], inherited_path: str = "") -> None:
        if len(diagnostics) >= limit or not _diagnostic_severity_is_error(item):
            return
        path = _diagnostic_file_path(
            item.get("path")
            or item.get("uri")
            or item.get("file")
            or inherited_path
        )
        message = " ".join(
            str(item.get("message") or item.get("error") or item.get("reason") or "").split()
        )[:2000]
        code = str(item.get("code") or item.get("rule") or "").strip()[:200]
        if not path and message:
            match = _PATH_TOKEN.search(message)
            if match:
                path = _norm_path(match.group("path"))
        if not path and not message and not code:
            return
        body = {"path": path, "message": message, "code": code}
        fingerprint = _sha(body)
        if fingerprint in seen:
            return
        seen.add(fingerprint)
        diagnostics.append({**body, "diagnostic_sha256": fingerprint})

    def walk(node: Any, inherited_path: str = "", depth: int = 0) -> None:
        if depth > 14 or len(diagnostics) >= limit:
            return
        if isinstance(node, Mapping):
            local_path = _diagnostic_file_path(
                node.get("path") or node.get("uri") or node.get("file") or inherited_path
            )
            diagnostic_like = any(
                key in node
                for key in ("message", "error", "reason", "code", "severity")
            )
            if diagnostic_like:
                append(node, local_path)
            for key, child in node.items():
                if str(key).casefold() in {
                    "diagnostics",
                    "errors",
                    "issues",
                    "failures",
                    "commands",
                    "build",
                    "validation",
                    "checks",
                    "problems",
                } or isinstance(child, (Mapping, list, tuple)):
                    walk(child, local_path, depth + 1)
        elif isinstance(node, (list, tuple)):
            for child in node:
                walk(child, inherited_path, depth + 1)
        elif isinstance(node, str):
            for match in _PATH_TOKEN.finditer(node[:16000]):
                append({"path": match.group("path"), "message": node[:2000]}, inherited_path)

    walk(value)
    return diagnostics


def _merge_diagnostics(*groups: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for raw in group:
            item = dict(raw)
            fingerprint = str(item.get("diagnostic_sha256") or _sha(item))
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            item["diagnostic_sha256"] = fingerprint
            merged.append(item)
    return merged


def _ledger_task_rows(ledger: Any) -> list[dict[str, Any]]:
    """Read the finite ledger task stream and fail closed on cursor cycles."""

    rows: list[dict[str, Any]] = []
    cursor = ""
    seen_cursors: set[str] = set()
    while True:
        # Stop only on the ledger's terminal cursor. An arbitrary page ceiling
        # previously rejected valid large work graphs despite forward progress.
        page = ledger.tasks(cursor=cursor, limit=1000)
        rows.extend(
            dict(task)
            for task in page.get("tasks", ())
            if isinstance(task, Mapping)
        )
        next_cursor = str(page.get("next_cursor") or "")
        if not next_cursor:
            return rows
        if next_cursor == cursor or next_cursor in seen_cursors:
            raise RuntimeError(
                "EXECUTION_FEEDBACK_PAGINATION_CYCLE: ledger returned a repeated "
                f"cursor {next_cursor!r}"
            )
        if cursor:
            seen_cursors.add(cursor)
        cursor = next_cursor


def _generation_rows(ledger: Any) -> list[dict[str, Any]]:
    return [
        task
        for task in _ledger_task_rows(ledger)
        if str(task.get("stage", "")).startswith("generate:")
    ]


def _observations(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    receipt = task.get("receipt")
    if not isinstance(receipt, Mapping):
        return []
    raw = receipt.get("semantic_observations")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _member_ids(task: Mapping[str, Any]) -> set[str]:
    """Return semantic owners declared by one generation work-node payload."""

    payload = task.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    members = payload.get("members")
    result: set[str] = set()
    if isinstance(members, Sequence) and not isinstance(members, (str, bytes, bytearray)):
        for item in members:
            if not isinstance(item, Mapping):
                continue
            module_id = item.get("module_id")
            if isinstance(module_id, str) and module_id.strip():
                result.add(module_id.strip())
                continue
            owner_module_id = item.get("owner_module_id")
            if isinstance(owner_module_id, str) and owner_module_id.strip():
                result.add(owner_module_id.strip())
                continue
            # Standalone/unowned resource assets still need a stable work owner.
            asset_id = item.get("asset_id")
            if isinstance(asset_id, str) and asset_id.strip():
                result.add(asset_id.strip())
    return result


def _derive_impacted_seeds(
    ledger: Any, feedback: Mapping[str, Any]
) -> tuple[set[str], set[str], set[str], list[dict[str, Any]]]:
    diagnostics = feedback.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, Sequence) else ()
    generation = _generation_rows(ledger)
    seed_nodes: set[str] = set()
    owner_ids: set[str] = set()
    requirement_ids: set[str] = set()
    matched: list[dict[str, Any]] = []

    explicit_owners = {
        str(value)
        for key in ("module_ids", "task_ids")
        for value in (
            feedback.get(key)
            if isinstance(feedback.get(key), Sequence)
            and not isinstance(feedback.get(key), (str, bytes, bytearray))
            else ()
        )
        if isinstance(value, str) and value.strip()
    }
    explicit_requirements = {
        str(value)
        for value in (
            feedback.get("requirement_ids")
            if isinstance(feedback.get("requirement_ids"), Sequence)
            and not isinstance(feedback.get("requirement_ids"), (str, bytes, bytearray))
            else ()
        )
        if isinstance(value, str) and value.strip()
    }
    requirement_ids.update(explicit_requirements)

    for task in generation:
        node_id = str(task.get("node_id") or "")
        member_ids = _member_ids(task)
        task_observations = _observations(task)
        observation_owners: set[str] = set(member_ids)
        observation_requirements: set[str] = set()
        from .generation_receipt_paths import receipt_mutation_paths

        task_receipt = task.get("receipt")
        observed_paths: set[str] = {
            _norm_path(value)
            for value in receipt_mutation_paths(task_receipt)
            if isinstance(value, str) and _norm_path(value)
        }
        for observation in task_observations:
            raw_ids = observation.get("task_ids")
            if isinstance(raw_ids, Sequence) and not isinstance(
                raw_ids, (str, bytes, bytearray)
            ):
                observation_owners.update(
                    str(value)
                    for value in raw_ids
                    if isinstance(value, str) and value.strip()
                )
            single = observation.get("task_id")
            if isinstance(single, str) and single.strip():
                observation_owners.add(single.strip())
            refs = observation.get("requirement_refs")
            if isinstance(refs, Sequence) and not isinstance(
                refs, (str, bytes, bytearray)
            ):
                observation_requirements.update(
                    str(value)
                    for value in refs
                    if isinstance(value, str) and value.strip()
                )
            paths = observation.get("touched_paths")
            if isinstance(paths, Sequence) and not isinstance(
                paths, (str, bytes, bytearray)
            ):
                observed_paths.update(
                    _norm_path(value)
                    for value in paths
                    if isinstance(value, str) and _norm_path(value)
                )

        explicit_match = bool(observation_owners & explicit_owners)
        requirement_match = bool(observation_requirements & explicit_requirements)
        path_matches: list[str] = []
        for diagnostic in diagnostics:
            if not isinstance(diagnostic, Mapping):
                continue
            diagnostic_path = _norm_path(diagnostic.get("path"))
            if not diagnostic_path:
                continue
            if any(_path_equivalent(diagnostic_path, path) for path in observed_paths):
                path_matches.append(diagnostic_path)
        if explicit_match or requirement_match or path_matches:
            seed_nodes.add(node_id)
            owner_ids.update(observation_owners)
            requirement_ids.update(observation_requirements)
            matched.append(
                {
                    "node_id": node_id,
                    "owner_ids": sorted(observation_owners),
                    "requirement_ids": sorted(observation_requirements),
                    "diagnostic_paths": sorted(set(path_matches)),
                    "match": {
                        "explicit_owner": explicit_match,
                        "explicit_requirement": requirement_match,
                        "observed_path": bool(path_matches),
                    },
                }
            )
    already_matched: list[str] = []
    for item in matched:
        paths = item.get("diagnostic_paths")
        if isinstance(paths, Sequence) and not isinstance(
            paths, (str, bytes, bytearray)
        ):
            already_matched.extend(
                _norm_path(path) for path in paths if _norm_path(path)
            )

    base_paths: set[str] = set()
    for diagnostic in diagnostics:
        if not isinstance(diagnostic, Mapping):
            continue
        path = _norm_path(diagnostic.get("path"))
        if not path or not _host_base_owned_path(path):
            continue
        if any(_path_equivalent(path, observed) for observed in already_matched):
            continue
        base_paths.add(path)

    if base_paths:
        seed_nodes.add("prepare-project")
        owner_ids.add("prepare-project")
        matched.append(
            {
                "node_id": "prepare-project",
                "owner_ids": ["prepare-project"],
                "requirement_ids": [],
                "diagnostic_paths": sorted(base_paths),
                "match": {
                    "explicit_owner": False,
                    "explicit_requirement": False,
                    "observed_path": False,
                    "host_base_project": True,
                },
            }
        )
    return seed_nodes, owner_ids, requirement_ids, matched


def invalidate_execution_feedback(
    ledger: Any, feedback: Mapping[str, Any]
) -> dict[str, Any]:
    seed_nodes, owner_ids, requirement_ids, matched = _derive_impacted_seeds(
        ledger, feedback
    )
    before = {
        str(task.get("node_id")): {
            "state": task.get("state"),
            "output_hash": task.get("output_hash"),
        }
        for task in _generation_rows(ledger)
    }
    diagnostics = feedback.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, Sequence) else ()
    feedback_fingerprint = _sha(
        {
            "checkpoint_id": feedback.get("checkpoint_id"),
            "diagnostics": list(diagnostics),
            "seed_nodes": sorted(seed_nodes),
            **({"runtime_owner": feedback.get("module_ids"),
                "acceptance_test": feedback.get("acceptance_test"),
                "condition": (feedback.get("runtime_observation") or {}).get("condition"),
                "phase_id": (feedback.get("runtime_observation") or {}).get("phase_id"),
                "action_index": (feedback.get("runtime_observation") or {}).get("action_index")}
               if feedback.get("failure_scope") == "runtime_gameplay_observation" else {}),
        }
    )

    if not seed_nodes:
        receipt = {
            "schema_version": _SCHEMA,
            "status": "GLOBAL_REPLAN_REQUIRED",
            "global_replan_required": True,
            "reason": "validation feedback could not be bound to an observed generation owner",
            "feedback_fingerprint": feedback_fingerprint,
            "diagnostic_paths": sorted(
                {
                    _norm_path(item.get("path"))
                    for item in diagnostics
                    if isinstance(item, Mapping) and _norm_path(item.get("path"))
                }
            ),
            "seed_node_ids": [],
            "impacted_node_ids": [],
            "preserved_generation_node_ids": sorted(before),
            "owner_ids": [],
            "requirement_ids": sorted(requirement_ids),
            "matches": [],
        }
        _persist_feedback_receipt(ledger, receipt)
        return receipt

    with ledger._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        impacted = ledger._invalidate_many(connection, sorted(seed_nodes))
        connection.commit()
    impacted_set = set(impacted)
    all_rows = _ledger_task_rows(ledger)
    preserved = sorted(
        str(item.get("node_id"))
        for item in all_rows
        if str(item.get("node_id")) not in impacted_set
        and str(item.get("state")) == "succeeded"
    )
    impacted_generation = sorted(
        node_id for node_id in impacted if node_id in before
    )
    receipt = {
        "schema_version": _SCHEMA,
        "status": "IMPACTED_SUBGRAPH_INVALIDATED",
        "global_replan_required": False,
        "feedback_fingerprint": feedback_fingerprint,
        "seed_node_ids": sorted(seed_nodes),
        "impacted_node_ids": list(impacted),
        "impacted_generation_node_ids": impacted_generation,
        "preserved_succeeded_node_ids": preserved,
        "owner_ids": sorted(owner_ids),
        "requirement_ids": sorted(requirement_ids),
        "matches": matched,
        "previous_generation_state": before,
    }
    receipt["receipt_sha256"] = _sha(receipt)
    _persist_feedback_receipt(ledger, receipt)
    return receipt


def runtime_gameplay_failure_feedback(error: BaseException) -> dict[str, Any] | None:
    """Promote only a real negative observed transition with an explicit owner.

    No owner guess from filenames, an LLM decision, or a generic runtime crash.
    """
    from .runtime_gameplay_feedback import RuntimeGameplayFailure

    if not isinstance(error, RuntimeGameplayFailure):
        return None
    evidence = error.observation
    before, after = evidence.get("precondition"), evidence.get("result")
    if (not error.module_id or not error.acceptance_test
            or not isinstance(before, Mapping)
            or not isinstance(after, Mapping)
            or before.get("matched") is not False
            or after.get("matched") is not False
            or before.get("type") != after.get("type")):
        return None
    condition = evidence.get("condition")
    if not isinstance(condition, (str, Mapping)):
        return None
    if "phase_id" in evidence:
        from .complete_runtime_evidence import _valid_playtest_observation
        phase, index = evidence.get("phase_id"), evidence.get("action_index")
        interactions = evidence.get("prior_interactions")
        if (type(phase) is not int or phase < 0 or type(index) is not int or index < 0
                or not isinstance(interactions, list) or not interactions):
            return None
        last = -1
        for row in interactions:
            if not isinstance(row, Mapping):
                return None
            action, position = row.get("action"), row.get("action_index")
            params = row.get("params")
            if (row.get("phase_id") != phase or type(position) is not int
                    or not last < position < index
                    or not isinstance(action, str)
                    or action in {"connect", "disconnect", "status", "inventory", "wait_for"}
                    or not isinstance(params, dict)
                    or not _valid_playtest_observation(action, params, row.get("result"))):
                return None
            last = position
    diagnostic = {
        "path": "",
        "code": "GAMEPLAY_ASSERTION_UNMET",
        "message": "Observed gameplay outcome did not change after a real interaction: "
                   + error.acceptance_test,
    }
    return {
        "schema_version": "mmm/execution-validation-feedback-v1",
        "checkpoint_id": "runtime-playtest",
        "failure_scope": "runtime_gameplay_observation",
        "repairable": True,
        "module_ids": [error.module_id],
        "acceptance_test": error.acceptance_test,
        "runtime_observation": evidence,
        "diagnostics": [diagnostic],
    }


def execution_feedback_scoped(current_execute: Any) -> Any:
    """Trace the result of a single execution."""

    @wraps(current_execute)
    def execute_once(self: Any, *args: Any, **kwargs: Any):
        with trace_scope("complete_production"):
            emit_root_cause(
                "pipeline_boundary_start",
                stage="runtime",
                operation="complete_production",
                gate="end_to_end_execution",
                result="START",
                details={"args": args, "kwargs": kwargs},
            )
            try:
                result = current_execute(self, *args, **kwargs)
            except BaseException as exc:
                emit_root_cause(
                    "pipeline_boundary_failure",
                    stage="runtime",
                    operation="complete_production",
                    gate="end_to_end_execution",
                    result="FAIL",
                    reason=f"{type(exc).__name__}: {exc}",
                    exc=exc,
                )
                raise
            # Delivering a compilable partial mod is not a successful
            # end-to-end pipeline. Preserve this distinction in root-cause
            # traces so analytics and later resumes never confuse a checkpoint
            # with a verified release.
            incomplete_build = getattr(result, "status", None) == "PARTIAL_BUILD_ONLY"
            emit_root_cause(
                "pipeline_boundary_result",
                stage="runtime",
                operation="complete_production",
                gate="end_to_end_execution",
                result="PARTIAL" if incomplete_build else "PASS",
                reason=(
                    "Independent features were compiled; approved generation "
                    "remains incomplete and runtime verification was not performed."
                    if incomplete_build else ""
                ),
                details={"result": result},
            )
            return result

    return execute_once


def _persist_feedback_receipt(ledger: Any, receipt: Mapping[str, Any]) -> None:
    target = Path(ledger.path).resolve().parent / "execution-feedback-replan.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(
            json.dumps(
                dict(receipt),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            + "\n"
        )


__all__ = [
    "_derive_impacted_seeds",
    "_diagnostics_from_value",
    "_path_equivalent",
    "_verifier_infrastructure_failure",
    "execution_feedback_scoped",
    "runtime_gameplay_failure_feedback",
    "invalidate_execution_feedback",
    "semantic_execution_observation",
]