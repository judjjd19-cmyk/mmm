"""Production integration for incremental source programs and per-operation repairs."""
from __future__ import annotations

from itertools import count
import json


_STRUCTURAL_STALLS = (
    "INCREMENTAL_JAVA_NO_SEMANTIC_PROGRESS",
    "JAVA_MEMBER_SELECTION_NAVIGATION_CYCLE",
    "JAVA_CALL_RECEIVER_SELECTION_CYCLE",
    "JAVA_EVENT_SELECTION_NAVIGATION_CYCLE",
    "JAVA_HELPER_DEPENDENCY_NESTING_EXHAUSTED",
    "JAVA_TYPE_EXPRESSION_NESTING_EXHAUSTED",
)


def checked_rule_fallback_graph(error, behaviors, bindings, symbols, callbacks, *, compilation=False):
    """Select a genuinely different authoring representation, not a fake rule.

    Infrastructure/cancellation errors and unsupported target contracts must
    propagate. The alternate graph retains the original behavior owners and
    actual inspected hook/source obligations, then goes through the ordinary
    member compiler and final verification.
    """
    from .host_rule_provenance import RuleMissingRuntimeProducer
    from .model_concurrency import ModelExecutionCancelled, ModelExecutionDeadlineExceeded
    if isinstance(error, (ModelExecutionCancelled, ModelExecutionDeadlineExceeded)):
        return None
    code = str(error).split(":", 1)[0]
    if compilation:
        eligible = code == "JAVA_PROJECT_ANALYSIS_FAILED"
    else:
        eligible = isinstance(error, RuleMissingRuntimeProducer) or code in {
            "RULE_VALUE_UNFINISHED", "RULE_VALUE_DEPTH", "RULE_DECISION_BUDGET",
            "RULE_EFFECTS_UNFINISHED", "RULE_CHECKED_CAPABILITY_REQUIRED",
            "RULE_CHECKED_OBSERVATION_UNAVAILABLE", "RULE_RUNTIME_MUTATION_REQUIRES_CHECKED_SOURCE_OWNER",
        }
    if not eligible:
        return None
    from .incremental_java_work_order import build_host_member_source_graph
    return build_host_member_source_graph(
        behaviors, bindings, symbols, callbacks)


def compose_source(router, spec, messages, *, source_context, construction_context, behaviors, legacy_author):
    if (construction_context.get("host_direct_feature_source")
            and (construction_context.get("incremental_state") or {}).get("engine") == "host_members"):
        # A source-site producer needs the existing multi-unit member compiler.
        # Do not attempt to represent independent source files in one AST.
        # The existing first-pass source-owned implementation planner runs
        # under non-direct *member mode*: it supplies separate callback,
        # condition, observer and effect units from the dependency graph.
        # Keeping host_direct_feature_source=True would bypass exactly those
        # builders and fall back to another unconstrained member planner.
        member_context = {
            **construction_context, "host_direct_feature_source": False,
        }
        return legacy_author(
            router, spec, messages, source_context=source_context,
            construction_context=member_context, behaviors=behaviors,
        )
    if construction_context.get("host_direct_feature_source"):
        from .incremental_java_author import compose_incremental_feature
        try:
            source, program = compose_incremental_feature(
                router, spec, messages,
                construction_context=construction_context, behaviors=behaviors,
            )
        except (RuntimeError, ValueError) as exc:
            if not str(exc).startswith((*_STRUCTURAL_STALLS, "JAVA_TYPED_")):
                raise
            # A failed stream of arbitrary operation choices must not be
            # replayed with a new threshold or a synonymous instruction.
            # Change the representation: the source-owned compiler creates
            # separate checked callback/producer/condition/effect units.
            state = construction_context["incremental_state"]
            api = state.get("api")
            from .incremental_java_work_order import build_incremental_work_graph
            graph = build_incremental_work_graph(api, behaviors)
            if graph is None:
                raise  # Without real API evidence, another mode would guess.
            state["engine"] = "host_members"
            state.pop("program", None)
            state.pop("partial_program", None)
            construction_context["host_source_owned"] = True
            construction_context["source_owned_work_graph"] = graph
            print("JAVA_INCREMENTAL_STRUCTURAL_REROUTE: " + json.dumps({
                "reason": str(exc).split(":", 1)[0],
                "diagnostic": str(exc),
                "next_engine": "host_members",
            }, ensure_ascii=False), flush=True)
            return legacy_author(
                router, spec, messages, source_context=source_context,
                construction_context={
                    **construction_context,
                    "host_direct_feature_source": False,
                },
                behaviors=behaviors,
            )
        construction_context["incremental_state"]["program"] = program
        return source
    return legacy_author(router, spec, messages, source_context=source_context,
        construction_context=construction_context, behaviors=behaviors)


def candidate_data(source, diagnostic, state, *, native_receipts=None, source_owned_graph=None):
    result = {"source": source, "diagnostic": diagnostic}
    if native_receipts is not None:
        result["native_mutation_receipts_json"] = json.dumps(
            native_receipts, ensure_ascii=False, sort_keys=True)
    if state.get("engine") == "host_members":
        result["engine"] = "host_members"
        if source_owned_graph is not None:
            result["original_source_work_graph_json"] = json.dumps(
                source_owned_graph, ensure_ascii=False, sort_keys=True)
        manifest = state.get("required_runtime_value_producers")
        if manifest is not None:
            result["runtime_value_manifest_json"] = json.dumps(
                manifest, ensure_ascii=False, sort_keys=True)
        graph = state.get("runtime_value_source_work_graph")
        if graph is not None:
            result["runtime_value_work_graph_json"] = json.dumps(
                graph, ensure_ascii=False, sort_keys=True)
        plans = state.get("runtime_value_producer_plans")
        if plans is not None:
            result["runtime_value_producer_plans_json"] = json.dumps(
                plans, ensure_ascii=False, sort_keys=True)
        preflight = state.get("runtime_producer_preflight")
        if preflight is not None:
            result["runtime_producer_preflight_json"] = json.dumps(
                preflight, ensure_ascii=False, sort_keys=True)
        derived = state.get("derived_runtime_source_plans")
        if derived is not None:
            result["derived_runtime_source_plans_json"] = json.dumps(
                derived, ensure_ascii=False, sort_keys=True)
        reuse = state.get("source_runtime_reuse_bindings")
        if reuse is not None:
            result["source_runtime_reuse_bindings_json"] = json.dumps(
                reuse, ensure_ascii=False, sort_keys=True)
        storage_plans = state.get("source_storage_plans")
        if storage_plans is not None:
            result["source_storage_plans_json"] = json.dumps(
                storage_plans, ensure_ascii=False, sort_keys=True)
        sync_plans = state.get("source_sync_callback_plans")
        if sync_plans is not None:
            result["source_sync_callback_plans_json"] = json.dumps(
                sync_plans, ensure_ascii=False, sort_keys=True)
        source_data = state.get("source_platform_data_receipts")
        if source_data is not None:
            result["source_platform_data_receipts_json"] = json.dumps(
                source_data, ensure_ascii=False, sort_keys=True)
    elif state.get("program"):
        result["program_json"] = json.dumps(state["program"], ensure_ascii=False, separators=(",", ":"))
    return result


_CANDIDATE_STATE_KEYS = (
    "required_runtime_value_producers",
    "runtime_value_source_work_graph",
    "original_source_work_graph",
    "runtime_value_producer_plans",
    "derived_runtime_source_plans",
    "source_platform_data_receipts",
    "source_storage_plans",
    "source_sync_callback_plans",
    "source_runtime_reuse_bindings",
    "runtime_producer_preflight",
    "program",
    "native_mutation_receipts",
)


def load_candidate(pending, state, direct, *, source_owned_expected=False, spec=None,
                   native_behaviors=None, require_original_graph=False):
    """Restore a candidate as a single transaction; preserve routing separately.

    A rejected candidate may select the host-member strategy for reauthoring,
    but its partially decoded evidence must never enter the live author.
    Validation exceptions likewise leave the caller's state unchanged.
    """
    if not pending:
        return pending
    staged = {key: value for key, value in state.items()
              if key not in _CANDIDATE_STATE_KEYS}
    accepted = _load_candidate(pending, staged, direct,
                               source_owned_expected=source_owned_expected, spec=spec)
    if accepted and require_original_graph and staged.get("engine") == "host_members":
        if "original_source_work_graph" not in staged:
            accepted = {}
    if accepted and native_behaviors is not None:
        # A compiler-rejected candidate can retain valid native calls. Keep
        # the exact receipts with its source instead of discarding every
        # candidate merely because it contains a native mutation.
        encoded = pending.get("native_mutation_receipts_json")
        if not isinstance(encoded, str):
            accepted = {}
        else:
            from .runtime_mutation_author import verify_native_runtime_mutation_coverage
            try:
                receipts = json.loads(encoded)
                if not isinstance(receipts, list):
                    raise ValueError("NATIVE_MUTATION_PROOF_RECEIPTS_REQUIRED")
                verify_native_runtime_mutation_coverage(pending["source"], native_behaviors, receipts)
            except (TypeError, ValueError):
                accepted = {}
            else:
                staged["native_mutation_receipts"] = receipts
    if accepted:
        state.clear()
        state.update(staged)
    else:
        for key in _CANDIDATE_STATE_KEYS:
            state.pop(key, None)
        if staged.get("engine") == "host_members" or source_owned_expected:
            state["engine"] = "host_members"
    return accepted


def _load_candidate(pending, state, direct, *, source_owned_expected=False, spec=None):
    if set(pending) - {"source", "diagnostic", "program_json", "engine", "runtime_value_manifest_json", "runtime_value_work_graph_json", "original_source_work_graph_json", "runtime_value_producer_plans_json", "source_platform_data_receipts_json", "runtime_producer_preflight_json", "derived_runtime_source_plans_json", "source_runtime_reuse_bindings_json", "source_storage_plans_json", "source_sync_callback_plans_json", "native_mutation_receipts_json"} or not {"source", "diagnostic"} <= set(pending):
        raise ValueError("JAVA_HOST_CANDIDATE_INVALID")
    if not isinstance(pending["source"], str) or not pending["source"].strip() or not isinstance(pending["diagnostic"], str):
        raise ValueError("JAVA_HOST_CANDIDATE_INVALID")
    if (source_owned_expected or state.get("engine") == "host_members") and pending.get("engine") != "host_members":
        # A host-owned graph cannot inherit Java bytes without its engine
        # identity and proof manifests, including candidates with no AST.
        return {}
    if "engine" in pending:
        if pending["engine"] != "host_members" or "program_json" in pending:
            raise ValueError("JAVA_HOST_CANDIDATE_ENGINE_INVALID")
        state["engine"] = "host_members"
        reuse_json = pending.get("source_runtime_reuse_bindings_json")
        if reuse_json is not None:
            if not isinstance(reuse_json, str):
                raise ValueError("SOURCE_RUNTIME_REUSE_CANDIDATE_MANIFEST_INVALID")
            reuse = json.loads(reuse_json)
            if not isinstance(reuse, dict):
                raise ValueError("SOURCE_RUNTIME_REUSE_CANDIDATE_MANIFEST_INVALID")
            state["source_runtime_reuse_bindings"] = reuse
        storage_json = pending.get("source_storage_plans_json")
        if "__mmmSourceSlot" in pending["source"] and not isinstance(storage_json, str):
            # A Java body without its original typed producer plan cannot be
            # repaired as arbitrary source. Recreate the original work.
            return {}
        if storage_json is not None:
            if not isinstance(storage_json, str):
                raise ValueError("SOURCE_STORAGE_CANDIDATE_MANIFEST_INVALID")
            storage = json.loads(storage_json)
            if not isinstance(storage, dict):
                raise ValueError("SOURCE_STORAGE_CANDIDATE_MANIFEST_INVALID")
            from .source_storage_evidence import storage_plan_writes
            for ref, entry in storage.items():
                if (not isinstance(entry, dict) or not isinstance(entry.get("plan"), dict)
                        or entry["plan"].get("atomic_ref") != ref):
                    raise ValueError("SOURCE_STORAGE_CANDIDATE_MANIFEST_INVALID")
                storage_plan_writes(entry["plan"])
            state["source_storage_plans"] = storage
        sync_json = pending.get("source_sync_callback_plans_json")
        from .source_platform_member_units import required_source_platform_units, structured_source_sync
        sync_units = {unit["source_platform_atomic"]["atomic_ref"]: unit
                      for unit in required_source_platform_units(spec or {}, host_mode=True)
                      if structured_source_sync(unit["source_platform_record"],
                                                unit["source_platform_record_ref"]) is not None}
        if (sync_units or "syncSourcePart" in pending["source"] or "__mmmSyncSeen" in pending["source"]) and not isinstance(sync_json, str):
            return {}  # Recreate the actual source and its immutable producer contracts.
        if sync_json is not None:
            if not isinstance(sync_json, str):
                raise ValueError("SOURCE_SYNC_CANDIDATE_MANIFEST_INVALID")
            sync_plans = json.loads(sync_json)
            if not isinstance(sync_plans, dict) or set(sync_plans) != set(sync_units):
                raise ValueError("SOURCE_SYNC_CANDIDATE_MANIFEST_COVERAGE_DRIFT")
            from .source_sync_callback import sync_callback_name
            for ref, plan in sync_plans.items():
                unit = sync_units[ref]
                atom = unit["source_platform_atomic"]
                if (not isinstance(plan, dict)
                        or not isinstance(plan.get("atom"), dict)
                        or plan["atom"].get("atomic_ref") != ref
                        or plan["atom"].get("record") != unit["source_platform_record"]
                        or plan.get("method") != sync_callback_name(atom)
                        or not isinstance(plan.get("value_sources"), dict)
                        or not isinstance(plan.get("work"), dict)
                        or set(plan["value_sources"]) != set(plan["work"].get("state_names", ()))):
                    raise ValueError("SOURCE_SYNC_CANDIDATE_MANIFEST_INVALID: " + ref)
            state["source_sync_callback_plans"] = sync_plans
        source_data_json = pending.get("source_platform_data_receipts_json")
        from .source_platform_data_compiler import source_data_candidate
        source_units = required_source_platform_units(spec or {}, host_mode=True)
        requires_source_data = any(source_data_candidate(unit) for unit in source_units)
        if (requires_source_data or "__mmmSourceData" in pending["source"]) and not isinstance(source_data_json, str):
            # A legacy checkpoint has Java bytes but no exact typed producer.
            # Recreate the producer; do not ask a Java model to fabricate it.
            return {}
        if source_data_json is not None:
            if not isinstance(source_data_json, str):
                raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_INVALID")
            try:
                data_rows = json.loads(source_data_json)
            except (TypeError, ValueError) as exc:
                raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_INVALID") from exc
            if not isinstance(data_rows, list):
                raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_INVALID")
            # A receipt is not authority to re-create the original value.
            # Re-derive the expected receipt from the current approved spec.
            # Legacy candidates without their source contract must re-author.
            if spec is None and data_rows:
                return {}
            from .source_platform_data_compiler import (
                materialize_source_data, verify_materialized_source_data,
            )
            from .java_region_parser import _parse, _name
            expected = [materialize_source_data(None, unit, original_requirement="")
                        for unit in source_units if source_data_candidate(unit)]
            if data_rows != expected:
                raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_UNVERIFIED")
            if expected or "__mmmSourceData" in pending["source"]:
                raw, tree = _parse(pending["source"])
                owner = (spec or {}).get("bindings", {}).get("class_name")
                classes = [node for node in tree.named_children
                           if node.type == "class_declaration" and _name(node, raw) == owner]
                if len(classes) != 1:
                    raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_UNVERIFIED")
                try:
                    verify_materialized_source_data(raw, classes[0].child_by_field_name("body"), source_units)
                except ValueError as exc:
                    raise ValueError("SOURCE_DATA_CANDIDATE_RECEIPT_UNVERIFIED") from exc
            state["source_platform_data_receipts"] = expected
        if not isinstance(pending.get("runtime_value_manifest_json"), str):
            # A source-owned candidate from before producer manifests must be
            # authored again. It cannot prove a deleted or missing producer.
            return {}
        try:
            manifest = json.loads(pending["runtime_value_manifest_json"])
        except ValueError as exc:
            raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_MANIFEST_INVALID") from exc
        if not isinstance(manifest, dict):
            raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_MANIFEST_INVALID")
        state["required_runtime_value_producers"] = manifest
        raw_graph = pending.get("runtime_value_work_graph_json")
        if raw_graph is not None:
            if not isinstance(raw_graph, str):
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_GRAPH_INVALID")
            try:
                graph = json.loads(raw_graph)
            except ValueError as exc:
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_GRAPH_INVALID") from exc
            if not isinstance(graph, dict) or graph.get("schema") != "mmm/source-feature-work-v1":
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_GRAPH_INVALID")
            state["runtime_value_source_work_graph"] = graph
        original_json = pending.get("original_source_work_graph_json")
        if original_json is not None:
            original = json.loads(original_json)
            if (not isinstance(original, dict)
                    or original.get("schema") != "mmm/source-feature-work-v1"
                    or original.get("completion_verified") is not False
                    or not isinstance(original.get("tasks"), list)
                    or raw_graph is None):
                raise ValueError("SOURCE_RUNTIME_VALUE_ORIGINAL_GRAPH_INVALID")
            # The materialized graph may add real producers and bind events,
            # but it cannot erase or replace an original work identity.
            rows = original["tasks"]
            augmented = {row["task_id"]: row for row in graph.get("tasks", ())}
            seen = set()
            from .feature_source_work_graph import _id
            for row in rows:
                ref = row.get("task_id")
                identity = ("kind", "behavior_id", "name")
                if (not isinstance(ref, str) or ref in seen
                        or any(not isinstance(row.get(key), str) for key in identity)
                        or ref != _id(row["kind"], row["behavior_id"], row["name"])
                        or ref not in augmented
                        or any(row[key] != augmented[ref].get(key) for key in identity)
                        or not set(row.get("depends_on", ())) <= seen
                        or not set(row.get("depends_on", ())) <= set(augmented[ref].get("depends_on", ()))):
                    raise ValueError("SOURCE_RUNTIME_VALUE_ORIGINAL_GRAPH_DRIFT")
                seen.add(ref)
            if not rows or original.get("unverified_obligations") != sum(
                    row.get("status") != "verified" for row in rows):
                raise ValueError("SOURCE_RUNTIME_VALUE_ORIGINAL_GRAPH_INVALID")
            state["original_source_work_graph"] = original
        raw_plans = pending.get("runtime_value_producer_plans_json")
        if raw_plans is not None:
            if not isinstance(raw_plans, str):
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_PLANS_INVALID")
            try:
                plans = json.loads(raw_plans)
            except ValueError as exc:
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_PLANS_INVALID") from exc
            if not isinstance(plans, dict):
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_PLANS_INVALID")
            state["runtime_value_producer_plans"] = plans
        # Do not replay old source-owned candidates with no complete
        # producer-first obligation. Rebuild both source and source contract
        # under the new implementation fingerprint rather than accepting
        # an orphaned Java consumer.
        raw_preflight = pending.get("runtime_producer_preflight_json")
        if raw_graph is None and (
                source_owned_expected or raw_preflight is not None
                or bool(manifest)
                or any(state.get("runtime_value_producer_plans", {}).values())):
            # A nonempty source producer manifest is itself evidence of a
            # dependency graph obligation. Do not rely only on an optional
            # caller flag when replaying an old candidate with no graph.
            # Do not spend a compiler repair on Java that cannot demonstrate
            # the source work it was supposed to materialize.
            return {}
        if raw_graph is not None:
            if not isinstance(raw_preflight, str):
                # The candidate predates the producer-first protocol. Remove
                # its partial manifest/work receipts before reauthoring under
                # a new full dependency graph, while preserving host-member
                # routing as the requested implementation strategy.
                return {}
            try:
                preflight = json.loads(raw_preflight)
            except ValueError as exc:
                raise ValueError("SOURCE_PREFLIGHT_CANDIDATE_INVALID") from exc
            raw_derived = pending.get("derived_runtime_source_plans_json")
            if raw_derived is not None:
                if not isinstance(raw_derived, str):
                    raise ValueError("SOURCE_PREFLIGHT_DERIVED_CANDIDATE_INVALID")
                try:
                    derived = json.loads(raw_derived)
                except ValueError as exc:
                    raise ValueError("SOURCE_PREFLIGHT_DERIVED_CANDIDATE_INVALID") from exc
                if not isinstance(derived, dict):
                    raise ValueError("SOURCE_PREFLIGHT_DERIVED_CANDIDATE_INVALID")
                state["derived_runtime_source_plans"] = derived
            from .runtime_producer_preflight import verify_producer_preflight
            verify_producer_preflight(
                preflight, state.get("runtime_value_producer_plans", {}),
                derived_plans=state.get("derived_runtime_source_plans", {}),
            )
            # Both independently serialized views must describe exactly the
            # same source observations. An empty producer list for a behavior
            # is legal; omitting a real observation or inventing one is not.
            if any(not isinstance(owner, str) or not isinstance(names, list)
                   or any(not isinstance(name, str) or not name for name in names)
                   or len(set(names)) != len(names)
                   for owner, names in manifest.items()):
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_MANIFEST_INVALID")
            required = {(owner, name) for owner, names in manifest.items() for name in names}
            produced = {(job["consumer_behavior_id"], job["source_name"])
                        for job in preflight["jobs"]}
            if required != produced:
                raise ValueError("SOURCE_RUNTIME_VALUE_CANDIDATE_MANIFEST_COVERAGE_DRIFT")
            state["runtime_producer_preflight"] = preflight
    if direct and state.get("engine") == "host_members" and "program_json" in pending:
        # A candidate from the old incremental AST cannot be repaired through
        # the source-owned member compiler as if it had an existing work graph.
        # Regenerate from accepted dependencies in the new representation.
        return {}
    if direct and state.get("engine") != "host_members":
        if not isinstance(pending.get("program_json"), str):
            # Legacy whole-body candidates are not a new protocol's accepted AST.
            return {}
        state["program"] = json.loads(pending["program_json"])
    return pending


def compile_attempts(direct, legacy_budget):
    # Independent operation errors do not consume one shared whole-feature retry.
    # Cancellation/deadlines still bound model execution. Repeated failures of
    # the same cell are counted in repair_member, without discarding other work.
    return count() if direct else range(legacy_budget + 1)


def exhausted(direct, attempt, legacy_budget):
    return not direct and attempt == legacy_budget


def repair_member(router, source, diagnostic, *, context):
    from .incremental_java_repair import repair_incremental_program
    state = context["incremental_state"]
    source, program = repair_incremental_program(router, source, diagnostic,
        program=state["program"], spec=context["incremental_spec"],
        messages=context["incremental_messages"], construction_context=context,
        behaviors=context["behaviors"])
    state["program"] = program
    return source


def _verify_observable_program(context):
    program = (context.get("incremental_state") or {}).get("program")
    if program:
        from .incremental_java_author import _assert_live_behavior_entrypoints
        _assert_live_behavior_entrypoints(program)


def verify_full_source(source, spec, context, *, package, name, source_context=(), verifier, state_validators):
    from .incremental_java_state import validate_program_state, map_behavior_diagnostic
    validate_program_state(source, spec, context, validators=state_validators)
    try:
        verified = verifier(source, spec, context, package=package, name=name, source_context=source_context)
        _verify_observable_program(context)
        return verified
    except (ValueError, RuntimeError) as exc:
        diagnostic = map_behavior_diagnostic(source, spec, context, str(exc))
        if diagnostic != str(exc):
            raise ValueError(diagnostic) from exc
        raise


_REPAIR_STRUCTURAL_FAILURES = (
    "JAVA_INCREMENTAL_OPERATION_REPAIR_EXHAUSTED",
    "JAVA_INCREMENTAL_REPAIR_UNMAPPED_LINE",
    "JAVA_INCREMENTAL_REPAIR_NO_SOURCE_LINE",
    "JAVA_INCREMENTAL_REPAIR_NO_PROGRESS",
    "JAVA_INCREMENTAL_REPAIR_NO_AVAILABLE_OPERATION",
    "JAVA_INCREMENTAL_CHECKPOINT_DEPENDENCY_CYCLE",
)


def repair_requires_different_authoring_strategy(error):
    """Switch representation only for structural/code-repair dead ends.

    Transport exceptions and ordinary compiler errors are not authorization
    to switch. The alternative needs inspected source evidence and still goes
    through javac and runtime admission.
    """
    return isinstance(error, (RuntimeError, ValueError)) and str(error).startswith(
        _REPAIR_STRUCTURAL_FAILURES
    )
