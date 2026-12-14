"""Compile-gated, host-assembled Java classes for the Fabric construction path.

The host owns package/class, generated imports and required entrypoint
registrations. The coder receives bounded declaration frames, never a request
for an entire source file or a free-form import catalogue.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .block_instance_sampling_runtime import requires_runtime_graph

from .construction_direct_writer import (
    _claim_checkpoint,
    _digest,
    _read_checkpoint,
    _save_checkpoint,
)


class HostJavaConstructionError(ValueError):
    """A host-assembled compilation unit did not satisfy the target contract."""


def _repair_runtime_bindings(spec, receipts, context=None):
    from .runtime_mutation_author import RuntimeRepairBindings

    bindings = spec.get("bindings", {})
    context = context or {}
    return RuntimeRepairBindings(json.loads(bindings.get(
        "runtime_state_bindings_json") or "{}"), receipts,
        feature_bindings=bindings,
        target_context={k: context[k] for k in ("project_root", "target") if k in context})


def _runtime_value_verification_behaviors(spec, behaviors, *, package):
    """Reproduce the member writer's independent UI jobs for every proof path.

    Source-owned callback authoring extends the behavior set before it stamps
    producer manifests. The compiler, candidate replay and final checkpoint
    must validate against that SAME deterministic source-owned set, not only
    the original world behaviors passed to the outer construction method.
    """
    rows = [dict(row) for row in behaviors]
    bindings = spec.get("bindings") or {}
    if (not bindings.get("request_feature_entrypoint")
            or not bindings.get("source_ui_callbacks_json")):
        return rows
    from .source_ui_callback_authoring import source_owned_ui_work

    _, additional = source_owned_ui_work(
        bindings, rows, default_package=package,
    )
    ids = [row.get("behavior_id") for row in [*rows, *additional]]
    if len(ids) != len(set(ids)):
        raise ValueError("SOURCE_RUNTIME_VALUE_UI_BEHAVIOR_ID_COLLISION")
    return [*rows, *additional]


def _build_host_java_prompt(router, spec: dict, context: dict, *,
                            package: str, name: str, owner: str,
                            behaviors, source_context):
    """Assemble immutable checked API and behavior evidence once per file."""
    from .construction_file_author import _evidence
    from .host_prerequisite_api import read_prerequisite_apis
    from .host_typed_state_access import (
        state_access_contract, state_prompt_api, state_work_order_scope,
    )

    contract = context.get("authoring_contract") or {}
    requirement = str(spec.get("requirement", ""))
    if (contract.get("canonical_leaf") and contract.get("responsibility")
            and not spec.get("bindings", {}).get("request_feature_entrypoint")):
        requirement = str(contract["responsibility"])
    behavior_rows = [dict(row) for row in behaviors]
    # Event APIs are selected by the actual USER TRIGGER, not just the
    # broad feature title. Without the trigger, the host supplied zero
    # event APIs for "player opens trading" and the coder invented callback
    # parameters unrelated to any registered listener (production-logs 15).
    # A source-platform worksheet can demand independent registrations,
    # resource producers and state connections not named in a behavior trigger.
    # Retrieval must see each original record's meaning, not only the generic
    # feature name or unrelated callbacks (production-logs 35).
    bindings = spec.get("bindings") or {}
    source_records = json.loads(
        bindings.get("source_platform_records_json") or "[]"
    ) if bindings.get("source_platform_records_json") else []
    if not isinstance(source_records, list):
        raise HostJavaConstructionError("SOURCE_PLATFORM_UNIT_LIST_INVALID")
    from .source_platform_partitions import source_partition_prompt_rows
    source_records = source_partition_prompt_rows(source_records, side=spec.get("side"))
    source_intents = []
    for row in source_records:
        if not isinstance(row, dict) or not isinstance(row.get("record"), dict):
            raise HostJavaConstructionError("SOURCE_PLATFORM_UNIT_RECORD_INVALID")
        record = row["record"]
        source_intents.extend((
            str(record.get("kind") or ""),
            str(record.get("purpose") or ""),
        ))
    api_intent = " ".join((
        requirement,
        *(str(row.get(field) or "")
          for row in behavior_rows
          for field in ("intent", "trigger", "effects")),
        *(str(name)
          for row in behavior_rows
          for field in ("runtime_state_reads", "runtime_state_writes")
          for name in (row.get(field) or ())),
        *source_intents,
    ))
    prompt = {
        "host_java_authoring": bool(context.get("host_direct_feature_source")),
        "requirement": requirement,
        "original_feature_goal": str(spec.get("requirement") or ""),
        "assigned_behaviors": behavior_rows,
        "feature_work_order": context.get("feature_work_order"),
        "target": context["target"],
        "package": package, "public_class": name,
        "output_path": spec["target_path"],
        "side": spec.get("side", "COMMON"),
        "construction_requirements": contract,
        "construction_bindings": context.get("binding_pages", {}),
        "source_platform_records": source_records,
        "source_presentation_delivery": json.loads(bindings.get("source_presentation_delivery_json") or "[]"),
        "implementation_requirements": spec.get("bindings", {}).get(
            "java_implementation_requirements", ""),
        "inspected_target_api": _evidence(
            context, api_intent, target_path=spec["target_path"],
            owner=owner, router=router,
            feature_entrypoint=bool(spec.get("bindings", {}).get(
                "request_feature_entrypoint"))),
        "materialized_prerequisite_api": read_prerequisite_apis(
            context, target_path=spec["target_path"],
            source_context=source_context),
    }
    from .host_callback_state_context import state_owners
    state_section = json.loads(spec.get("bindings", {}).get("shared_state_contract_json") or "{}")
    state_access = state_access_contract(
        prompt["materialized_prerequisite_api"], state_owners=state_owners(state_section))
    prompt["materialized_prerequisite_api"], prompt["inspected_target_api"] = state_prompt_api(
        prompt["materialized_prerequisite_api"], prompt["inspected_target_api"], state_access,
    )
    prompt["host_state_access"] = state_access
    prompt["host_state_work_order_scope"] = state_work_order_scope(
        context.get("feature_work_order"), state_access,
    )
    return contract, requirement, behavior_rows, prompt, state_access


def compose_host_java_source(router, spec: dict, context: dict, *,
                             package: str, name: str, owner: str,
                             behaviors=(), source_context=()) -> str:
    _verify_full_source = _verification_boundary()
    from .construction_implementation import construction_implementation_fingerprint
    from itertools import count
    from .incremental_java_pipeline import compose_source, candidate_data, load_candidate
    from .java_member_diagnostics import MemberRepairBudget
    from .first_pass_java_source import compose_first_pass_java

    if str(context.get("target", {}).get("loader", "")).casefold() != "fabric":
        raise HostJavaConstructionError("JAVA_HOST_FABRIC_REQUIRED")
    if not context.get("java_classpath") or not context.get("project_root"):
        raise HostJavaConstructionError("JAVA_HOST_WORKSPACE_REQUIRED")
    root = Path(context["project_root"]).resolve()
    if not root.is_dir():
        raise HostJavaConstructionError("JAVA_HOST_WORKSPACE_NOT_FOUND")
    runtime_value_behaviors = _runtime_value_verification_behaviors(
        spec, behaviors, package=package,
    )
    # A requested feature is new implementation work. Do not ask a capability
    # picker to prove that its state, event or original source method already
    # exists before allowing the source writer to create it.
    bindings = spec.get("bindings") or {}
    direct_feature = bool(bindings.get("request_feature_entrypoint"))
    context = {**context, "host_direct_feature_source": direct_feature,
               "host_typed_operation_members": True, "typed_java_only": True}
    if (direct_feature and context.get("namespace")
            and (context.get("target") or {}).get("java_version")):
        # Reconcile the event catalogue from this project's *resolved* Fabric
        # jars before planning source work. A missing projection must not make
        # the planner invent a substitute event or search unrelated methods.
        from .verified_fabric_event_inventory import reconcile_fabric_event_symbols
        context["symbols"] = reconcile_fabric_event_symbols(
            context.get("symbols") or {}, context["java_classpath"],
            java_version=context["target"]["java_version"],
            namespace=context["namespace"],
        )

    # Candidate identity is an immutable work order, not the version of the
    # Python implementation. Only verified success receipts are version-bound.
    work_identity = {
        "schema": "mmm/host-java-compilation-unit-v1",
        "spec": spec, "owner": owner, "target": context["target"],
        "classpath": context.get("java_classpath_fingerprint", ""),
        "prerequisites": context.get("prerequisite_hashes", {}),
        "work_order": context.get("feature_work_order_sha256", ""),
        **({"source_generation_recovery": context["source_generation_recovery"]}
           if context.get("source_generation_recovery") is not None else {}),
    }
    identifier = _digest({**work_identity, "implementation": construction_implementation_fingerprint()})
    candidate_identity = _digest(work_identity)
    checkpoint = root / ".mmm" / "construction_host_files" / (identifier + ".json")
    candidate = root / ".mmm" / "construction_host_candidates" / (candidate_identity + ".json")
    legacy_candidate = root / ".mmm" / "construction_host_candidates" / (identifier + ".json")
    partial_checkpoint = root / ".mmm" / "construction_host_partials" / (identifier + ".json")
    mirror_root = os.environ.get("MMM_INCREMENTAL_CHECKPOINT_ROOT", "").strip()
    partial_mirror = (Path(mirror_root).expanduser().resolve() / (identifier + ".json")) if mirror_root else None
    proof_path = root / ".mmm" / "construction_host_mutations" / (identifier + ".json")
    data_proof_path = root / ".mmm" / "construction_host_runtime_values" / (identifier + ".json")
    work_proof_path = root / ".mmm" / "construction_host_source_work" / (identifier + ".json")
    platform_proof_path = root / ".mmm" / "construction_host_platform" / (identifier + ".json")
    # A compilation-unit cache must change with the full spec, but its
    # producer journal owns independent read expressions. Keep a stable
    # per-class journal within this project and let the preflight compare
    # each producer's exact input identity. A new recovery generation still
    # uses a new journal, so a rejected producer cannot be resurrected.
    source_preflight_identity = _digest({
        "schema": "mmm/host-source-producer-journal-v2",
        "owner": owner, "target": context["target"],
        "classpath": context.get("java_classpath_fingerprint", ""),
        "implementation": construction_implementation_fingerprint(),
        "source_generation_recovery": context.get("source_generation_recovery"),
    })
    source_preflight_path = root / ".mmm" / "construction_host_source_preflights" / (source_preflight_identity + ".json")
    context["source_producer_checkpoint_path"] = str(source_preflight_path)
    context["source_producer_checkpoint_identity"] = source_preflight_identity
    from .runtime_mutation_author import verify_native_runtime_mutation_coverage
    from .incremental_java_work_order import native_mutation_receipts_required
    # The source-owned route for newly requested features now emits native
    # mutations too. Verify its immutable JVM-call receipts on fresh output,
    # compiler repairs AND checkpoint replay, never only legacy non-direct jobs.
    required_native = native_mutation_receipts_required(
        direct_feature, behaviors, context.get("symbols") or {},
    )
    mutation_receipts = []
    incremental_state = {}
    context["incremental_state"] = incremental_state
    with _claim_checkpoint(checkpoint):
        saved = _read_checkpoint(checkpoint, identifier)
        if saved:
            if set(saved) != {"source"} or not isinstance(saved["source"], str):
                raise HostJavaConstructionError("JAVA_HOST_CHECKPOINT_INVALID")
            try:
                _verify_full_source(saved["source"], spec, context,
                    package=package, name=name, source_context=source_context)
                from .source_platform_member_units import verify_source_platform_source
                platform_checkpoint = _read_checkpoint(platform_proof_path, identifier)
                # The saved semantic bindings are validated against the
                # original runtime plan checkpoint before accepting source.
                raw_runtime_bindings = platform_checkpoint.get("runtime_bindings_json", "{}")
                saved_runtime_bindings = json.loads(raw_runtime_bindings)
                saved_storage_plans = json.loads(platform_checkpoint.get("storage_plans_json", "{}"))
                if saved_storage_plans:
                    from .host_prerequisite_api import read_prerequisite_apis
                    from .source_storage_evidence import verify_storage_prerequisite_inputs
                    verify_storage_prerequisite_inputs(
                        saved_storage_plans, read_prerequisite_apis(
                            context, target_path=spec["target_path"], source_context=source_context))
                from .host_prerequisite_api import read_prerequisite_apis
                from .host_typed_state_access import state_access_contract
                from .host_callback_state_context import state_owners
                saved_state_section = json.loads(spec.get("bindings", {}).get("shared_state_contract_json") or "{}")
                saved_prerequisites = read_prerequisite_apis(
                    context, target_path=spec["target_path"], source_context=source_context)
                saved_state_contracts = state_access_contract(saved_prerequisites,
                    state_owners=state_owners(saved_state_section))
                saved_sync_plans = json.loads(platform_checkpoint.get("sync_plans_json", "{}"))
                saved_platform = verify_source_platform_source(
                    saved["source"], spec, runtime_bindings=saved_runtime_bindings,
                    runtime_plans=json.loads(_read_checkpoint(data_proof_path, identifier).get("plans_json", "{}")),
                    storage_plans=saved_storage_plans, state_contracts=saved_state_contracts,
                    sync_plans=saved_sync_plans)
                if saved_platform is not None:
                    saved_platform["compilation_verified"] = True
                    previous = platform_checkpoint.get("proof_json")
                    if not isinstance(previous, str) or json.loads(previous) != saved_platform:
                        raise ValueError("SOURCE_PLATFORM_CHECKPOINT_PROOF_MISSING_OR_DRIFTED")
                if required_native:
                    saved_proof = _read_checkpoint(proof_path, identifier)
                    if saved_proof.get("source_sha256") != hashlib.sha256(
                            saved["source"].encode()).hexdigest():
                        raise ValueError("NATIVE_MUTATION_CHECKPOINT_SOURCE_MISMATCH")
                    verify_native_runtime_mutation_coverage(
                        saved["source"], behaviors,
                        json.loads(saved_proof.get("receipts_json") or "null"))
                from .source_runtime_values import verify_materialized_runtime_values
                saved_source_plan = _read_checkpoint(data_proof_path, identifier)
                proof_json = saved_source_plan.get("proof_json")
                plans_json = saved_source_plan.get("plans_json")
                derived_json = saved_source_plan.get("derived_plans_json", "{}")
                if (not isinstance(proof_json, str)
                        or not isinstance(plans_json, str)
                        or not isinstance(derived_json, str)):
                    raise ValueError("SOURCE_RUNTIME_VALUE_CHECKPOINT_PROOF_MISSING")
                materialized_proof = json.loads(proof_json)
                required_plans = json.loads(plans_json)
                derived_plans = json.loads(derived_json)
                if (saved_source_plan.get("preflight_json") is not None
                        or (spec.get("bindings", {}).get("request_feature_entrypoint")
                            and isinstance(materialized_proof, dict)
                            and materialized_proof.get("required_manifest") is not None)):
                    from .runtime_producer_preflight import verify_producer_preflight
                    raw_preflight = saved_source_plan.get("preflight_json")
                    if not isinstance(raw_preflight, str):
                        raise ValueError("SOURCE_PREFLIGHT_COMPLETED_CHECKPOINT_MISSING")
                    verify_producer_preflight(
                        json.loads(raw_preflight), required_plans,
                        derived_plans=derived_plans,
                    )
                if not isinstance(materialized_proof, dict) or (
                        "required_manifest" not in materialized_proof):
                    raise ValueError("SOURCE_RUNTIME_VALUE_CHECKPOINT_PROOF_MISSING")
                saved_data_proof = verify_materialized_runtime_values(
                    saved["source"], runtime_value_behaviors,
                    required_manifest=materialized_proof["required_manifest"],
                    required_plans=required_plans,
                    derived_plans=derived_plans,
                    registry_collection_writes=json.loads(
                        spec.get("bindings", {}).get("registry_collection_writes_json") or "{}"),
                    prerequisite_api=saved_prerequisites, state_contracts=saved_state_contracts)
                saved_data_proof["compilation_verified"] = True
                if saved_data_proof != materialized_proof:
                    raise ValueError("SOURCE_RUNTIME_VALUE_CHECKPOINT_PROOF_INVALID")
                if saved_data_proof["required_manifest"] is not None:
                    from .feature_source_work_graph import materialize_source_work_evidence
                    work_json = _read_checkpoint(
                        work_proof_path, identifier).get("work_json")
                    if not isinstance(work_json, str):
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_PROOF_MISSING")
                    stored_work = json.loads(work_json)
                    if (not isinstance(stored_work, dict)
                            or not isinstance(stored_work.get("source_graph"), dict)):
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_PROOF_MISSING")
                    materialized = materialize_source_work_evidence(
                        stored_work["source_graph"], saved_data_proof,
                        source_sha256=saved_data_proof["source_sha256"])
                    if stored_work.get("materialized_graph") != materialized:
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_PROOF_DRIFT")
            except (RuntimeError, ValueError, OSError):
                # Do not certify an old source after a prerequisite change.
                pass
            else:
                # Check the source-bound final repair contract BEFORE touching
                # sidecars. A later accepted repair owns different source bytes.
                from .typed_repair_context import has_typed_repair_context
                if has_typed_repair_context(root, spec["target_path"], saved["source"]):
                    if saved_platform is not None:
                        from .source_runtime_reuse import save_runtime_reuse_evidence
                        save_runtime_reuse_evidence(root, spec["target_path"], saved["source"],
                                                    saved_runtime_bindings, required_plans)
                        from .source_storage_evidence import save_source_storage_evidence
                        save_source_storage_evidence(root, spec["target_path"], saved["source"], saved_storage_plans)
                        from .source_sync_callback import save_sync_evidence
                        save_sync_evidence(root, spec["target_path"], saved["source"], saved_sync_plans)
                    source_preflight_path.unlink(missing_ok=True)
                    return saved["source"]
                # The source checkpoint alone lacks the original final-build
                # repair contract. Re-enter the current author, not raw Java.

        contract, requirement, behavior_rows, prompt, state_access = (
            _build_host_java_prompt(
                router, spec, context, package=package, name=name,
                owner=owner, behaviors=behaviors, source_context=source_context,
            )
        )
        context["host_state_access"] = state_access
        if direct_feature:
            from .host_fabric_callback_abi import callback_interfaces

            # API signatures are coding context, not an existence/semantic
            # admission decision. Missing gameplay owners are authored below.
            prompt["available_fabric_callbacks"] = callback_interfaces(
                context.get("symbols") or {}, side=str(spec.get("side") or "COMMON"))
            prompt["runtime_state_bindings"] = json.loads(
                bindings.get("runtime_state_bindings_json") or "{}")
            prompt["retained_typed_behavior"] = json.loads(
                bindings.get("retained_typed_behavior_json") or "{}")
            prompt["owned_runtime_records"] = json.loads(
                bindings.get("owned_runtime_records_json") or "[]")
            # Missing runtime observations, native mutations, or an original
            # occurrence source are producer jobs outside one Java method.
            # Reuse the host-owned per-member compiler, which can create
            # dependent source units before wiring their callbacks.
            from .incremental_java_work_order import host_member_route_for_missing_producers
            from .source_ui_callback_authoring import source_owned_ui_work
            planned_ui_events = {}
            if "source_ui_behavior_plan_json" in bindings:
                planned_ui_events, additional = source_owned_ui_work(bindings, behavior_rows, default_package=package)
                if additional:
                    raise ValueError("SOURCE_UI_STATE_PLAN_LATE_BEHAVIOR")
            source_route = host_member_route_for_missing_producers(
                behavior_rows, prompt["runtime_state_bindings"],
                context.get("symbols") or {}, prompt["available_fabric_callbacks"],
                source_ui_events=planned_ui_events,
                source_platform_records=json.loads(
                    bindings.get("source_platform_records_json") or "[]"),
            )
            if source_route is None and requires_runtime_graph(bindings):
                from .incremental_java_work_order import build_host_member_source_graph
                source_route = build_host_member_source_graph(
                    behavior_rows, prompt["runtime_state_bindings"],
                    context.get("symbols") or {}, prompt["available_fabric_callbacks"],
                    source_ui_events=planned_ui_events)
            timeout_recovery = context.get("artifact_timeout_recovery")
            if timeout_recovery is not None:
                if (not isinstance(timeout_recovery, dict)
                        or timeout_recovery.get("target_path") != spec["target_path"]
                        or timeout_recovery.get("next_engine") != "host_members"):
                    raise HostJavaConstructionError("ARTIFACT_TIMEOUT_RECOVERY_SCOPE_INVALID")
                if source_route is None:
                    from .incremental_java_work_order import build_host_member_source_graph
                    source_route = build_host_member_source_graph(
                        behavior_rows, prompt["runtime_state_bindings"],
                        context.get("symbols") or {}, prompt["available_fabric_callbacks"],
                        source_ui_events=planned_ui_events,
                        source_platform_records=json.loads(
                            bindings.get("source_platform_records_json") or "[]"))
                if source_route is None:
                    raise HostJavaConstructionError("ARTIFACT_TIMEOUT_RECOVERY_GRAPH_UNAVAILABLE")
                prompt["rejected_authoring_engine"] = timeout_recovery["rejected_engine"]
            if source_route is not None:
                incremental_state["engine"] = "host_members"
                context["host_source_owned"] = True
                context["source_owned_work_graph"] = source_route
            print("FEATURE_SOURCE_AUTHOR: " + json.dumps({
                "owner": owner,
                "mode": ("host_owned_member_units" if source_route is not None
                         else "incremental_java_operations"),
                "assigned_behaviors": len(behavior_rows),
            }, ensure_ascii=False), flush=True)
        instructions = (
            "Implement the specified Fabric/Minecraft task using only inspected "
            "target APIs and materialized project source. The host builds every "
            "package/import/class wrapper, fixes the exact Java declaration "
            "signature and Fabric lifecycle. You only plan typed member roles "
            "and implement one bounded declaration at a time. Do not refer to "
            "nonexistent source, invent APIs, omit assigned behaviors, use "
            "placeholders, or copy external mod code. Model does not select "
            "imports. Official mappings, not Yarn, are selected."
        )
        effective_spec = dict(spec)
        effective_spec["requirement"] = requirement
        try:
            # Structural particle registration has a complete host-owned ABI.
            # Never resume a model-authored candidate for this owner: an old
            # compilable throw-only class is not a producer of a particle type.
            from .host_verified_particle_registry import verified_particle_registry_source
            particle_source = verified_particle_registry_source(
                effective_spec, contract, context.get("symbols") or {},
                package=package, name=name, behaviors=behavior_rows,
            )
            from .host_verified_network_payload import verified_network_payload_source
            network_source = verified_network_payload_source(
                router, spec, contract, context.get("symbols") or {},
                package=package, name=name, behaviors=behavior_rows,
            )
            from .host_verified_data_component import verified_data_component_source
            component_source = verified_data_component_source(
                effective_spec, contract, context.get("symbols") or {},
                package=package, name=name, behaviors=behavior_rows,
            )
            structural_source = next((value for value in (
                particle_source, network_source, component_source) if value is not None), None)
            pending = (None if structural_source is not None else
                       (_read_checkpoint(candidate, candidate_identity)
                        or _read_checkpoint(legacy_candidate, identifier)))
            if pending:
                print("JAVA_FAILED_CANDIDATE_RESUME: " + spec["target_path"], flush=True)
            if (direct_feature and incremental_state.get("engine") != "host_members"
                    and not pending):
                saved_partial = _read_checkpoint(partial_checkpoint, identifier)
                if not saved_partial and partial_mirror is not None:
                    saved_partial = _read_checkpoint(partial_mirror, identifier)
                if saved_partial:
                    if set(saved_partial) != {"program_json"}:
                        raise HostJavaConstructionError("JAVA_INCREMENTAL_PARTIAL_CHECKPOINT_INVALID")
                    partial_program = json.loads(saved_partial["program_json"])
                    if (not isinstance(partial_program, dict)
                            or partial_program.get("schema") != "mmm/incremental-java-v1"
                            or not isinstance(partial_program.get("members"), list)):
                        raise HostJavaConstructionError("JAVA_INCREMENTAL_PARTIAL_CHECKPOINT_INVALID")
                    incremental_state["partial_program"] = partial_program
                    print("JAVA_INCREMENTAL_RESUME: preserved accepted member AST", flush=True)
            pending = load_candidate(
                pending, incremental_state, direct_feature,
                source_owned_expected=bool(context.get("host_source_owned")),
                spec=spec,
                native_behaviors=behavior_rows if required_native else None,
                require_original_graph=direct_feature,
            )
            if direct_feature and incremental_state.get("engine") == "host_members":
                if pending:
                    context["host_source_owned"] = True
                    context["source_owned_work_graph"] = incremental_state["original_source_work_graph"]
                elif not context.get("source_owned_work_graph"):
                    # Only rejected/absent candidates need a fresh route.
                    from .incremental_java_work_order import build_host_member_source_graph
                    graph = build_host_member_source_graph(
                        behavior_rows, prompt["runtime_state_bindings"],
                        context.get("symbols") or {}, prompt["available_fabric_callbacks"],
                        source_ui_events=planned_ui_events,
                        source_platform_records=json.loads(
                            bindings.get("source_platform_records_json") or "[]"))
                    if graph is None:
                        raise HostJavaConstructionError("JAVA_HOST_MEMBER_CHECKPOINT_SOURCE_GRAPH_UNAVAILABLE")
                    context["host_source_owned"] = True
                    context["source_owned_work_graph"] = graph
            if pending:
                if required_native:
                    mutation_receipts[:] = incremental_state.pop("native_mutation_receipts")
                # A candidate is work in progress, never a successful receipt.
                # Recheck it with the real compiler before any repair or return.
                source = pending["source"]
            else:
                from .host_verified_entity_type import verified_entity_type_source
                # Early entity templates implement a single specialized owner;
                # they do not execute independent source-platform record jobs.
                # Those jobs require multi-member source construction and a
                # separate exact-record receipt, even if a template compiles.
                source = structural_source
                if (source is None and not bindings.get("source_platform_records_json")
                        and not requires_runtime_graph(bindings)):
                    source = verified_entity_type_source(
                        effective_spec, contract, prompt["inspected_target_api"],
                        package=package, name=name, behaviors=behavior_rows,
                    )
                    if source is None:
                        from .host_verified_entity_registry import (
                            verified_entity_registry_source,
                        )
                        source = verified_entity_registry_source(
                            effective_spec, contract, prompt["inspected_target_api"],
                            context.get("symbols") or {},
                            package=package, name=name, behaviors=behavior_rows,
                        )
                # Use a host-rendered semantic rule before opening the
                # per-Java-operand model loop, but only for exact, inspected
                # event bindings with no overlapping state/UI ownership.
                rule_template_used = False
                if (source is None and direct_feature
                        and incremental_state.get("engine") != "host_members"):
                    from .template_first_route import checked_rule_template_ready
                    from .source_platform_work import RECORD_BINDING

                    if not bindings.get(RECORD_BINDING) and checked_rule_template_ready(
                        effective_spec, behavior_rows,
                        callbacks=prompt["available_fabric_callbacks"],
                        retained=prompt["retained_typed_behavior"],
                        owned_runtime_records=prompt["owned_runtime_records"],
                        source_ui_callbacks=json.loads(
                            bindings.get("source_ui_callbacks_json") or "[]"),
                    ):
                        from .host_rule_feature import compose_rule_feature
                        try:
                            source = compose_rule_feature(
                                router, effective_spec, context,
                                package=package, name=name,
                                behaviors=behavior_rows, state_access=state_access,
                                prerequisite_apis=prompt["materialized_prerequisite_api"],
                            )
                        except (RuntimeError, ValueError) as rule_error:
                            from .incremental_java_pipeline import checked_rule_fallback_graph
                            graph = checked_rule_fallback_graph(
                                rule_error, behavior_rows, prompt["runtime_state_bindings"],
                                context.get("symbols") or {}, prompt["available_fabric_callbacks"])
                            if graph is None:
                                raise
                            incremental_state["engine"] = "host_members"
                            context["host_source_owned"] = True
                            context["source_owned_work_graph"] = graph
                            prompt["rejected_rule_strategy"] = str(rule_error)[:2048]
                            print("JAVA_CHECKED_RULE_STRATEGY_CHANGED: " +
                                  str(rule_error).split(":", 1)[0], flush=True)
                        else:
                            rule_template_used = True
                            print("FEATURE_SOURCE_AUTHOR: " + json.dumps({
                                "owner": owner, "mode": "checked_host_rule_template",
                                "assigned_behaviors": len(behavior_rows),
                            }, ensure_ascii=False), flush=True)
                if source is None:
                    author_context = {
                        **context, "host_state_access": state_access,
                        "host_typed_operation_members": True,
                        "host_verified_prerequisite_api": prompt["materialized_prerequisite_api"],
                        "host_state_work_order_scope": prompt["host_state_work_order_scope"],
                        "runtime_mutation_receipts": mutation_receipts,
                        "incremental_state": incremental_state,
                        "incremental_partial_checkpoint_path": str(partial_checkpoint),
                        "incremental_partial_checkpoint_identity": identifier,
                        "incremental_partial_checkpoint_mirror_path": str(partial_mirror) if partial_mirror else "",
                    }
                    source = compose_source(
                        router, effective_spec, [
                            {"role": "system", "content": instructions},
                            {"role": "user", "content": json.dumps(
                                prompt, ensure_ascii=False, default=str)},
                        ], source_context=source_context,
                        construction_context=author_context,
                        behaviors=behavior_rows, legacy_author=compose_first_pass_java,
                    )
                    if author_context.get("host_source_owned"):
                        # Use the exact graph which authored the returned
                        # source, not a separately reconstructed work order.
                        context["host_source_owned"] = True
                        context["source_owned_work_graph"] = author_context["source_owned_work_graph"]
            acceptance = (context.get("feature_work_order") or {}).get("acceptance") or {}
            budget = acceptance.get("max_compiler_repair_attempts", 2)
            if type(budget) is not int or budget < 0:
                raise HostJavaConstructionError("JAVA_HOST_REPAIR_BUDGET_INVALID")
            from .construction_host_member_repair import repair_compiler_member
            from .construction_journal import JournaledConstructionRouter
            # Parsed declarations are not compiler-verified repairs. Replaying
            # a rejected correction would freeze a fresh session at the same
            # failure. Resume the whole candidate, then author only its failing
            # member against the latest compiler diagnostic.
            repair_router = router.router if isinstance(router, JournaledConstructionRouter) else router
            incremental_author = direct_feature and incremental_state.get("engine") != "host_members"
            member_budget = MemberRepairBudget(budget)
            platform_proof = None
            for attempt in count():
                try:
                    verification_context = ({**context, "host_direct_feature_source": False}
                                            if incremental_state.get("engine") == "host_members" else context)
                    _verify_full_source(source, spec, verification_context, package=package,
                                        name=name, source_context=source_context)
                except (RuntimeError, ValueError, OSError) as compiler_error:
                    if structural_source is not None:
                        # Structural ABI code must not be replaced by a model
                        # repair that compiles but omits the actual producer.
                        kind = ("HOST_PARTICLE_REGISTRY" if particle_source is not None
                                else "HOST_DATA_COMPONENT" if component_source is not None
                                else "HOST_NETWORK_PAYLOAD")
                        raise HostJavaConstructionError(
                            kind + "_COMPILATION_FAILED: "
                            + str(compiler_error)) from compiler_error
                    # A rejected rule has no incremental operation graph to
                    # repair. Rebuild its original owned behavior work using
                    # the independent member compiler; never pass its Java
                    # text to an unrelated incremental repair route.
                    if locals().get("rule_template_used", False):
                        from .incremental_java_pipeline import checked_rule_fallback_graph
                        graph = checked_rule_fallback_graph(
                            compiler_error, behavior_rows, prompt["runtime_state_bindings"],
                            context.get("symbols") or {}, prompt["available_fabric_callbacks"],
                            compilation=True)
                        if graph is None or budget == 0:
                            raise HostJavaConstructionError(
                                "HOST_RULE_TEMPLATE_COMPILATION_FAILED: "
                                + str(compiler_error)) from compiler_error
                        incremental_state["engine"] = "host_members"
                        incremental_state.pop("program", None)
                        context["host_source_owned"] = True
                        context["source_owned_work_graph"] = graph
                        incremental_author = False
                        rule_template_used = False
                        prompt["rejected_rule_strategy"] = str(compiler_error)[:2048]
                        source = compose_first_pass_java(
                            repair_router, effective_spec, [
                                {"role": "system", "content": instructions},
                                {"role": "user", "content": json.dumps(
                                    prompt, ensure_ascii=False, default=str)},
                            ], source_context=source_context,
                            construction_context={
                                **context, "host_direct_feature_source": False,
                                "host_typed_operation_members": True,
                                "host_state_access": state_access,
                                "host_verified_prerequisite_api": prompt["materialized_prerequisite_api"],
                                "host_state_work_order_scope": prompt["host_state_work_order_scope"],
                                "runtime_mutation_receipts": mutation_receipts,
                                "incremental_state": incremental_state,
                            }, behaviors=behavior_rows)
                        print("JAVA_CHECKED_RULE_COMPILE_STRATEGY_CHANGED", flush=True)
                        continue
                    _save_checkpoint(candidate, candidate_identity, candidate_data(
                        source, str(compiler_error) or type(compiler_error).__name__, incremental_state,
                        native_receipts=mutation_receipts if required_native else None,
                        source_owned_graph=context.get("source_owned_work_graph")))
                    if not incremental_author and not member_budget.take(
                            source, str(compiler_error), name + ".java"):
                        raise
                    repair_context = _repair_context(spec, context, name, owner, prompt,
                        state_access, behavior_rows, mutation_receipts, attempt)
                    if incremental_author:
                        from .incremental_java_pipeline import (
                            repair_member, repair_requires_different_authoring_strategy,
                        )
                        try:
                            source = repair_member(
                                repair_router, source, str(compiler_error),
                                context={**context, **repair_context,
                                         "implementation_context": prompt,
                                         "incremental_state": incremental_state,
                                         "incremental_spec": effective_spec,
                                         "incremental_messages": [{"role": "user", "content": json.dumps(
                                             prompt, ensure_ascii=False)}],
                                         "host_state_access": state_access},
                            )
                        except (RuntimeError, ValueError) as repair_error:
                            if not repair_requires_different_authoring_strategy(repair_error):
                                raise
                            from .incremental_java_work_order import build_incremental_work_graph
                            graph = build_incremental_work_graph(
                                incremental_state.get("api"), behavior_rows,
                            )
                            if graph is None:
                                raise  # No authoritative API graph for alternative.
                            # Do not keep repairing the AST with different
                            # thresholds after a structural failure. Rebuild the
                            # *implementation strategy* from source-owned
                            # event/producer/condition/effect member tasks.
                            incremental_state["engine"] = "host_members"
                            incremental_state.pop("program", None)
                            context["host_source_owned"] = True
                            context["source_owned_work_graph"] = graph
                            incremental_author = False
                            source = compose_first_pass_java(
                                repair_router, effective_spec, [
                                    {"role": "system", "content": instructions},
                                    {"role": "user", "content": json.dumps(
                                        prompt, ensure_ascii=False, default=str)},
                                ],
                                source_context=source_context,
                                construction_context={
                                    **context, "host_direct_feature_source": False,
                                    "host_typed_operation_members": True,
                                    "host_state_access": state_access,
                                    "host_verified_prerequisite_api": prompt["materialized_prerequisite_api"],
                                    "host_state_work_order_scope": prompt["host_state_work_order_scope"],
                                    "runtime_mutation_receipts": mutation_receipts,
                                    "incremental_state": incremental_state,
                                },
                                behaviors=behavior_rows,
                            )
                            print("JAVA_INCREMENTAL_REPAIR_STRATEGY_CHANGED: "
                                  + str(repair_error).split(":", 1)[0], flush=True)
                    else:
                        source = repair_compiler_member(
                            repair_router, source, str(compiler_error), **repair_context)
                else:
                    # Source-job membership is not implementation proof.
                    # Verify exact generated members and initializer reachability
                    # for every assigned source record, including compiler repairs.
                    from .source_platform_member_units import verify_source_platform_source
                    from .source_storage_evidence import verify_storage_prerequisite_inputs
                    if incremental_state.get("source_storage_plans"):
                        from .host_prerequisite_api import read_prerequisite_apis
                        verify_storage_prerequisite_inputs(
                            incremental_state["source_storage_plans"],
                            read_prerequisite_apis(context, target_path=spec["target_path"],
                                                   source_context=source_context))
                    platform_proof = verify_source_platform_source(
                        source, spec,
                        runtime_bindings=incremental_state.get("source_runtime_reuse_bindings", {}),
                        runtime_plans=incremental_state.get("runtime_value_producer_plans", {}),
                        storage_plans=incremental_state.get("source_storage_plans", {}),
                        state_contracts=state_access,
                        sync_plans=incremental_state.get("source_sync_callback_plans", {}))
                    if platform_proof is not None:
                        platform_proof["compilation_verified"] = True
                    # A compiler-valid edit may still delete a mandatory
                    # checked mutation. Re-prove final source after every
                    # repair and fail closed if a receipt's call disappeared.
                    if required_native:
                        verify_native_runtime_mutation_coverage(
                            source, behavior_rows, mutation_receipts)
                    from .source_runtime_values import verify_materialized_runtime_values
                    if (incremental_state.get("engine") == "host_members"
                            and "required_runtime_value_producers" not in incremental_state):
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_MANIFEST_MISSING")
                    data_plans = incremental_state.get(
                        "runtime_value_producer_plans", {})
                    if (incremental_state.get("engine") == "host_members"
                            and context.get("host_source_owned")):
                        from .runtime_producer_preflight import (
                            verify_producer_preflight,
                        )
                        verify_producer_preflight(
                            incremental_state.get("runtime_producer_preflight"),
                            data_plans,
                            derived_plans=incremental_state.get(
                                "derived_runtime_source_plans", {}),
                        )
                    data_proof = verify_materialized_runtime_values(
                        source, runtime_value_behaviors,
                        required_manifest=incremental_state.get(
                            "required_runtime_value_producers"),
                        required_plans=data_plans,
                        derived_plans=incremental_state.get(
                            "derived_runtime_source_plans", {}),
                        registry_collection_writes=json.loads(
                            spec.get("bindings", {}).get("registry_collection_writes_json") or "{}"),
                        prerequisite_api=prompt["materialized_prerequisite_api"],
                        state_contracts=state_access)
                    data_proof["compilation_verified"] = True
                    work_graph = incremental_state.get(
                        "runtime_value_source_work_graph")
                    if data_proof["required_manifest"] is not None:
                        if not isinstance(work_graph, dict):
                            raise ValueError("SOURCE_RUNTIME_VALUE_WORK_GRAPH_MISSING")
                        from .feature_source_work_graph import materialize_source_work_evidence
                        materialized_graph = materialize_source_work_evidence(
                            work_graph, data_proof,
                            source_sha256=data_proof["source_sha256"])
                    break
        except (RuntimeError, ValueError, OSError) as exc:
            from .model_concurrency import ModelExecutionDeadlineExceeded
            if isinstance(exc, ModelExecutionDeadlineExceeded) and direct_feature:
                exc.source_authoring_engine = (
                    "host_members" if incremental_state.get("engine") == "host_members"
                    else "checked_host_rule_template" if locals().get("rule_template_used", False)
                    else "incremental_java_operations")
            trace = root / ".mmm" / "construction_host_failures"
            trace.mkdir(parents=True, exist_ok=True)
            (trace / (identifier + ".json")).write_text(json.dumps({
                "target": spec["target_path"], "error": str(exc),
                "source": locals().get("source") or getattr(exc, "failed_source", None),
                "failed_response": getattr(exc, "failed_response", None),
                "source_preflight": incremental_state.get(
                    "runtime_producer_preflight"),
                "pending_runtime_sources": incremental_state.get(
                    "pending_runtime_source_work", {}),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            raise
        from .construction_coverage import record_authored_source_calls
        record_authored_source_calls(
            root, spec["target_path"], source, source_kind="typed")
        if required_native:
            _save_checkpoint(proof_path, identifier, {
                "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                "receipts_json": json.dumps(
                    mutation_receipts, ensure_ascii=False, sort_keys=True),
            })
        if platform_proof is not None:
            from .source_storage_evidence import save_source_storage_evidence
            storage_plans = incremental_state.get("source_storage_plans", {})
            save_source_storage_evidence(root, spec["target_path"], source, storage_plans)
            from .source_sync_callback import save_sync_evidence
            save_sync_evidence(root, spec["target_path"], source,
                               incremental_state.get("source_sync_callback_plans", {}))
            from .source_runtime_reuse import save_runtime_reuse_evidence
            save_runtime_reuse_evidence(
                root, spec["target_path"], source,
                incremental_state.get("source_runtime_reuse_bindings", {}), data_plans)
            _save_checkpoint(platform_proof_path, identifier, {
                "proof_json": json.dumps(
                    platform_proof, ensure_ascii=False, sort_keys=True),
                "runtime_bindings_json": json.dumps(
                    incremental_state.get("source_runtime_reuse_bindings", {}),
                    ensure_ascii=False, sort_keys=True),
                "storage_plans_json": json.dumps(
                    storage_plans, ensure_ascii=False, sort_keys=True),
                "sync_plans_json": json.dumps(incremental_state.get("source_sync_callback_plans", {}),
                    ensure_ascii=False, sort_keys=True),
            })
        # Every compiler-valid source, even one with no missing producer,
        # is paired with a hash-bound evidence receipt. No source can inherit
        # a prior run's unrelated or deleted producer proof.
        _save_checkpoint(data_proof_path, identifier, {
            "proof_json": json.dumps(
                data_proof, ensure_ascii=False, sort_keys=True),
            "plans_json": json.dumps(
                data_plans if data_proof["required_manifest"] is not None
                else {}, ensure_ascii=False, sort_keys=True),
            "derived_plans_json": json.dumps(
                incremental_state.get("derived_runtime_source_plans", {})
                if data_proof["required_manifest"] is not None else {},
                ensure_ascii=False, sort_keys=True),
            **({"preflight_json": json.dumps(
                incremental_state["runtime_producer_preflight"],
                ensure_ascii=False, sort_keys=True)}
               if incremental_state.get("runtime_producer_preflight") is not None
               else {}),
        })
        if data_proof["required_manifest"] is not None:
            _save_checkpoint(work_proof_path, identifier, {
                "work_json": json.dumps({
                    "source_graph": work_graph,
                    "materialized_graph": materialized_graph,
                }, ensure_ascii=False, sort_keys=True),
            })
        from .typed_repair_context import save_typed_repair_context
        save_typed_repair_context(
            root, spec, source, context=context, prompt=prompt,
            behavior_rows=behavior_rows, state_access=state_access,
            receipts=mutation_receipts, source_context=source_context,
            runtime_value_behaviors=runtime_value_behaviors, data_proof=data_proof,
            required_native=required_native,
            host_template=bool(locals().get("rule_template_used", False)),
            effective_spec=effective_spec,
        )
        _save_checkpoint(checkpoint, identifier, {"source": source})
        candidate.unlink(missing_ok=True)
        source_preflight_path.unlink(missing_ok=True)
        partial_checkpoint.unlink(missing_ok=True)
        if partial_mirror is not None:
            try:
                partial_mirror.unlink(missing_ok=True)
            except OSError:
                pass  # A stale mirror is never a success receipt; identity is checked.
        print("CONSTRUCTION HOST JAVA AUTHOR: " + json.dumps({
            "target_path": spec["target_path"], "owner": owner,
            "target_compilation_verified": True,
            "runtime_verified": False,
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        }, ensure_ascii=False), flush=True)
        return source



def _verification_boundary():
    from functools import partial
    from .construction_file_author import _verify_full_source
    from .host_typed_state_access import validate_host_state_access, validate_behavior_state_provenance
    from .incremental_java_pipeline import verify_full_source
    return partial(verify_full_source, verifier=_verify_full_source,
                   state_validators=(validate_host_state_access, validate_behavior_state_provenance))


def _repair_context(spec, context, name, owner, prompt, state_access, behaviors, receipts, attempt):
    return {"filename": name + ".java", "target_path": spec["target_path"],
            "symbols": context.get("symbols") or {}, "owner": owner,
            "api_evidence": prompt["inspected_target_api"],
            "prerequisite_api": prompt["materialized_prerequisite_api"],
            "state_access": state_access, "behaviors": behaviors,
            "runtime_state_bindings": _repair_runtime_bindings(spec, receipts, context),
            "registry_collection_writes": json.loads(
                spec.get("bindings", {}).get("registry_collection_writes_json") or "{}"),
            "source_platform_records": spec.get("bindings", {}).get("source_platform_records_json") or "[]",
            "owned_runtime_records": spec.get("bindings", {}).get("owned_runtime_records_json") or "[]",
            "runtime_value_producer_plans": context.get(
                "incremental_state", {}).get("runtime_value_producer_plans", {}),
            "source_data_receipts": context.get(
                "incremental_state", {}).get("source_platform_data_receipts", ()),
            "source_storage_plans": context.get(
                "incremental_state", {}).get("source_storage_plans", {}),
            "source_platform_side": spec.get("side") or "COMMON",
            "source_api_context": {
                "symbols": context.get("symbols") or {},
                "source_pages": context.get("source_pages", {}),
                "authoring_contract": context.get("authoring_contract", {}),
                "host_state_access": state_access,
            },
            "source_recovery": context.get("source_generation_recovery"),
            "source_sync_plans": context.get("incremental_state", {}).get("source_sync_callback_plans", {}),
            "original_requirement": str(spec.get("requirement") or ""),
            "attempt": attempt + 1}
