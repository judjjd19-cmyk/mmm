"""Durable, hash-bound typed repair authority for the final project build."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from .construction_coverage import _safe_source_evidence_path
from .construction_direct_writer import _claim_checkpoint, _digest, _read_checkpoint, _save_checkpoint
from .construction_implementation import construction_implementation_fingerprint


def _sha(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _location(root, target):
    return _safe_source_evidence_path(root, "construction_typed_repair", target)


def _identity(target, source_hash):
    return _digest({"schema": "mmm/typed-repair-context-v1", "path": target,
                    "source_sha256": source_hash,
                    "implementation": construction_implementation_fingerprint()})


def _read(root, target, source_hash):
    path = _location(root, target)
    if not path.is_file():
        return None
    identity = _identity(target, source_hash)
    with _claim_checkpoint(path):
        try:
            row = _read_checkpoint(path, identity)
            if set(row) != {"context_json"}:
                return None
            value = json.loads(row["context_json"])
        except (OSError, ValueError, TypeError, KeyError):
            return None
    if not isinstance(value, dict) or value.get("source_sha256") != source_hash:
        return None
    if value.get("spec", {}).get("target_path") != target:
        return None
    return value


def has_typed_repair_context(root, target, source):
    return _read(root, target, _sha(source)) is not None


def _write(root, value):
    target = value["spec"]["target_path"]
    path = _location(root, target)
    with _claim_checkpoint(path):
        _save_checkpoint(path, _identity(target, value["source_sha256"]), {
            "context_json": json.dumps(value, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":")),
        })


def save_typed_repair_context(root, spec, source, *, context, prompt,
                              behavior_rows, state_access, receipts, source_context,
                              runtime_value_behaviors, data_proof, required_native,
                              host_template, effective_spec):
    state = context.get("incremental_state") or {}
    # Only the actual accepted program, original evidence and proof plans
    # are persisted. In-memory API indices, routers, locks and callbacks
    # cannot be serialized as an authority for a later repair.
    proof_keys = ("runtime_value_producer_plans", "derived_runtime_source_plans",
                  "source_platform_data_receipts", "source_storage_plans",
                  "source_sync_callback_plans", "source_runtime_reuse_bindings",
                  "required_runtime_value_producers")
    manifest = {key: state[key] for key in proof_keys if key in state}
    value = {
        "source_sha256": _sha(source), "spec": dict(spec),
        "effective_spec": dict(effective_spec),
        "target": dict(context["target"]),
        "source_context": list(source_context),
        "prerequisite_hashes": dict(context.get("prerequisite_hashes") or {}),
        "authoring_contract": dict(context.get("authoring_contract") or {}),
        "binding_pages": dict(context.get("binding_pages") or {}),
        "feature_work_order": context.get("feature_work_order"),
        "feature_work_order_sha256": context.get("feature_work_order_sha256", ""),
        "host_direct_feature_source": bool(context.get("host_direct_feature_source")),
        "host_source_owned": bool(context.get("host_source_owned")),
        "source_owned_work_graph": context.get("source_owned_work_graph"),
        "prompt": prompt, "behaviors": list(behavior_rows),
        "state_access": list(state_access), "native_receipts": list(receipts),
        "runtime_value_behaviors": list(runtime_value_behaviors),
        "required_native": bool(required_native),
        "required_manifest": data_proof["required_manifest"],
        "host_template": bool(host_template),
        "engine": state.get("engine") or ("incremental" if state.get("program") else "host_members"),
        "program": state.get("program"),
        "proof_state": manifest,
    }
    _write(root, value)


def load_typed_repair_context(root, target_path, source_hash):
    """Rebuild the exact target inventory; reject stale prerequisite source."""
    value = _read(root, target_path, source_hash)
    if value is None:
        return None
    from .construction_classpath import resolve_fabric_compile_classpath
    from .construction_runtime import prepare_construction_context
    from .construction_host_source import _repair_context, _verification_boundary
    from .host_prerequisite_api import read_prerequisite_apis
    from .host_typed_state_access import state_access_contract
    from .host_callback_state_context import state_owners
    from .first_pass_java_source import _java_identity
    spec = value["spec"]
    package, name = _java_identity(spec)
    owner = package + "." + name
    classpath = resolve_fabric_compile_classpath(str(root), java_version=value["target"]["java_version"])
    context = prepare_construction_context(
        spec, java_classpath=classpath, project_root=root,
        source_context=value["source_context"], target_override=value["target"])
    if context["prerequisite_hashes"] != value["prerequisite_hashes"]:
        raise ValueError("TYPED_FINAL_REPAIR_PREREQUISITE_DRIFT")
    context.update({key: value[key] for key in (
        "authoring_contract", "binding_pages", "feature_work_order",
        "feature_work_order_sha256", "host_direct_feature_source",
        "host_source_owned", "source_owned_work_graph")})
    context.update(typed_java_only=True, host_typed_operation_members=True)
    if context["host_direct_feature_source"] and context.get("namespace"):
        from .verified_fabric_event_inventory import reconcile_fabric_event_symbols
        context["symbols"] = reconcile_fabric_event_symbols(
            context["symbols"], context["java_classpath"],
            java_version=context["target"]["java_version"], namespace=context["namespace"])
    actual_prerequisites = read_prerequisite_apis(context, target_path=target_path,
                                                  source_context=value["source_context"])
    state_section = json.loads(spec.get("bindings", {}).get("shared_state_contract_json") or "{}")
    actual_state = state_access_contract(actual_prerequisites, state_owners=state_owners(state_section))
    if _digest(actual_state) != _digest(value["state_access"]):
        raise ValueError("TYPED_FINAL_REPAIR_STATE_ABI_DRIFT")
    state = dict(value["proof_state"])
    state["engine"] = value["engine"]
    if value["program"] is not None:
        state["program"] = value["program"]
    context["incremental_state"] = state
    context["host_state_access"] = actual_state
    native = list(value["native_receipts"])
    repair = _repair_context(spec, context, name, owner, value["prompt"], actual_state,
                             value["behaviors"], native, 0)
    repair["source_sha256"] = source_hash

    def validate(candidate):
        # Preserve the same production gates as generation, not merely a
        # compilable signature or successful Gradle exit code.
        _verification_boundary()(candidate, spec, context, package=package, name=name,
                                 source_context=value["source_context"])
        from .source_platform_member_units import verify_source_platform_source
        from .source_storage_evidence import verify_storage_prerequisite_inputs
        from .source_runtime_values import verify_materialized_runtime_values
        storage = state.get("source_storage_plans", {})
        if storage:
            verify_storage_prerequisite_inputs(storage, actual_prerequisites)
        verify_source_platform_source(candidate, spec,
            runtime_bindings=state.get("source_runtime_reuse_bindings", {}),
            runtime_plans=state.get("runtime_value_producer_plans", {}),
            storage_plans=storage, state_contracts=actual_state,
            sync_plans=state.get("source_sync_callback_plans", {}))
        if value["required_native"]:
            from .runtime_mutation_author import verify_native_runtime_mutation_coverage
            verify_native_runtime_mutation_coverage(candidate, value["behaviors"], native)
        verify_materialized_runtime_values(candidate, value["runtime_value_behaviors"],
            required_manifest=value["required_manifest"],
            required_plans=state.get("runtime_value_producer_plans", {}),
            derived_plans=state.get("derived_runtime_source_plans", {}),
            registry_collection_writes=repair["registry_collection_writes"],
            prerequisite_api=actual_prerequisites, state_contracts=actual_state)

    def reauthor(router, previous, diagnostic, attempt):
        if value["host_template"]:
            raise ValueError("TYPED_FINAL_REPAIR_HOST_TEMPLATE_COMPILER_ERROR")
        if state.get("program") is not None and state["engine"] != "host_members":
            from .incremental_java_repair import repair_incremental_program
            candidate, revised = repair_incremental_program(
                router, previous, diagnostic, program=state["program"],
                spec=value["effective_spec"],
                messages=[{"role": "user", "content": json.dumps(value["prompt"], ensure_ascii=False)}],
                construction_context=context, behaviors=value["behaviors"])
            state["program"] = revised
            return candidate
        from .construction_host_member_repair import repair_compiler_member
        return repair_compiler_member(
            router, previous, diagnostic, **{**{k: v for k, v in repair.items()
            if k != "source_sha256" and not k.startswith("_typed_")}, "attempt": attempt})

    def publish(candidate):
        # Only a successful real staged compile may call this. Source-bound
        # manifests are rebound to the new bytes, never to a rejected draft.
        from .source_storage_evidence import save_source_storage_evidence
        from .source_runtime_reuse import save_runtime_reuse_evidence
        from .source_sync_callback import save_sync_evidence
        from .construction_coverage import record_constructed_requirement
        if spec.get("bindings", {}).get("source_platform_records_json"):
            save_source_storage_evidence(root, target_path, candidate, state.get("source_storage_plans", {}))
            save_sync_evidence(root, target_path, candidate, state.get("source_sync_callback_plans", {}))
            save_runtime_reuse_evidence(root, target_path, candidate,
                state.get("source_runtime_reuse_bindings", {}), state.get("runtime_value_producer_plans", {}))
        record_constructed_requirement(root, spec, candidate, materialized_sha256=_sha(candidate))
        value["source_sha256"] = _sha(candidate)
        value["program"] = state.get("program")
        value["native_receipts"] = native
        _write(root, value)

    repair["_typed_validate_candidate"] = validate
    repair["_typed_reauthor_candidate"] = reauthor
    repair["_typed_publish_candidate"] = publish
    from .artifact_job_checkpoint import _sidecar_publications
    repair["_typed_publication_paths"] = _sidecar_publications(
        root, {**spec, "language": "java"})
    return repair
