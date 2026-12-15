"""Turn original feature obligations into startup-bound Java implementation tasks.

Content registries describe objects. Each gameplay feature also needs its real
interaction/glue implementation; a zero-entity feature cannot vanish here.
"""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from graphlib import TopologicalSorter
from pathlib import PurePosixPath
from typing import Any

from .artifact_expansion import _canonical_candidate_inputs
from .artifact_java_dependencies import producer_java_source, source_visible
from .artifact_job import ArtifactJob
from .authored_plan import AuthoredPlan
from .authored_structured_design import active_concern_records
from .complete_spec import ProductionModule
from .implementation_identity import ExecutorType
from .registered_leaf_binding import require_registered_leaf_binding
from .request_runtime_records import feature_module_id, owner_records
from .source_platform_work import (
    COMMON_LEAF, PRESENTATION_LEAF, bind_source_platform_records, source_platform_work,
    validate_source_platform_jobs,
)
from .task_template_catalog import canonical_specification_input, load_template


def _source_ui_records(plan, requirement_id):
    from .source_ui_actions import deferred_ui_interactions
    from .source_occurrence_integrity import occurrence_family, ui_record_is_distinct
    from .source_ui_state_planning import planned_ui_events
    ui_owners = planned_ui_events(plan.request_scope)
    physical = [row for row in plan.request_scope.get("behavior_requirements", ())
                if row.get("requirement_id") == requirement_id
                and row.get("behavior_id") not in ui_owners and occurrence_family(row)]
    records = [row for row in deferred_ui_interactions(plan.structured_sections)
               if row["source_requirement_id"] == requirement_id]
    for record in records:
        for behavior in physical:
            if not ui_record_is_distinct(behavior, record):
                raise ValueError("SOURCE_NATIVE_OCCURRENCE_UI_SUBSTITUTION: "
                                 + str(behavior.get("behavior_id") or requirement_id))
    return records


def _source_native_records(plan, requirement_id):
    from .source_ui_actions import native_interactions
    return [row for row in native_interactions(plan.structured_sections)
            if row["source_requirement_id"] == requirement_id]


def _content_owns_interface(plan, feature, content_modules):
    return (feature.get("implementation_role") == "interface"
            and not _source_ui_records(plan, feature["requirement_id"])
            and not _source_native_records(plan, feature["requirement_id"])
            and any(module.kind == "gui" and feature["requirement_id"] in module.config.get("requirement_refs", ())
                    for module in content_modules))


def _feature_needs_source(plan, feature, context_only):
    return bool(_source_ui_records(plan, feature["requirement_id"])
                or _source_native_records(plan, feature["requirement_id"])) or not context_only(feature)


def _feature_runtime_bindings(plan, bindings, rid, package_name, *, requirement_ids=None):
    from copy import deepcopy
    from .registry_collection_state import collection_writes
    from .source_ui_actions import source_ui_callback
    owners = plan.content_design.get("_request_runtime_owners", ())
    requirement_ids = tuple(requirement_ids or (rid,))
    from .block_instance_sampling_plan import bind_feature_sampling_contracts
    bind_feature_sampling_contracts(plan, bindings, requirement_ids)
    clock_rows = {row["behavior_id"] for row in plan.request_scope.get("behavior_requirements", ())
                  if row["requirement_id"] in requirement_ids}
    clock_delegations = {bid: receipt for bid, receipt in
                         plan.request_scope.get("clock_behavior_delegations", {}).items()
                         if bid in clock_rows}
    if clock_delegations:
        bindings["clock_behavior_delegations_json"] = json.dumps(
            clock_delegations, sort_keys=True, separators=(",", ":"))
    from .placed_instance_plan import BINDING as PLACED_BINDING, feature_placed_bindings
    placed = feature_placed_bindings(plan, requirement_ids)
    if placed:
        bindings[PLACED_BINDING] = json.dumps(placed, sort_keys=True, separators=(",", ":"))
        from .placed_instance_dispatch import OWNER
        bindings[OWNER] = package_name + ".AuthoredStateModel"
    from .native_inventory_plan import BINDING as INVENTORY_BINDING, feature_inventory_bindings
    inventory = feature_inventory_bindings(plan, requirement_ids)
    if inventory:
        bindings[INVENTORY_BINDING] = json.dumps(inventory, sort_keys=True, separators=(",", ":"))
        from .placed_instance_dispatch import OWNER
        bindings[OWNER] = package_name + ".AuthoredStateModel"
    callbacks = [{**source_ui_callback(row, package=package_name), "source_ui_record": deepcopy(row)}
                 for requirement_id in requirement_ids
                 for row in _source_ui_records(plan, requirement_id)]
    bindings["owned_runtime_records_json"] = json.dumps(
        [row for requirement_id in requirement_ids
         for row in owner_records(plan.structured_sections, owners, requirement_id)],
        ensure_ascii=False, separators=(",", ":"))
    from .source_sync_change import section_with_state_references
    bindings["shared_state_contract_json"] = json.dumps(section_with_state_references(
        plan.structured_sections.get("state_model", {}),
        plan.request_scope.get("behavior_state_bindings", {})),
        ensure_ascii=False, separators=(",", ":"))
    bindings["runtime_state_bindings_json"] = json.dumps({key: value for key, value in
        plan.request_scope.get("behavior_state_bindings", {}).items() if value.get("binding") == "world_state"},
        ensure_ascii=False, separators=(",", ":"))
    projections = {name: row for name, row in collection_writes(
        plan.request_scope, plan.structured_sections).items() if row["requirement_id"] in requirement_ids}
    if projections:
        bindings["registry_collection_writes_json"] = json.dumps(projections, sort_keys=True, separators=(",", ":"))
    bindings["retained_typed_behavior_json"] = json.dumps({
        "event_bindings": plan.typed_plan_ir.get("event_bindings", ()),
        "functions": [{"id": fn["id"], "covers": fn.get("covers", ())} for fn in plan.typed_plan_ir.get("functions", ())],
        "ui_owned_records": owner_records(plan.structured_sections, owners, "__typed_ui__"),
        **({"source_ui_actions": [{"action_id": row["action_id"], "trigger": row["trigger"],
                                   "implementation_status": "source_body_required"} for row in callbacks]} if callbacks else {}),
    }, ensure_ascii=False, separators=(",", ":"))
    bindings["source_ui_callbacks_json"] = json.dumps(callbacks, ensure_ascii=False, separators=(",", ":"))
    from .source_ui_state_planning import BINDING_KEY, feature_ui_plan_bindings
    ui_plans = feature_ui_plan_bindings(plan, callbacks)
    if ui_plans is not None:
        bindings[BINDING_KEY] = json.dumps(ui_plans, ensure_ascii=False, separators=(",", ":"))
    if callbacks:
        bindings["source_ui_package_name"] = package_name
        paths = json.loads(bindings["content_dependency_paths_json"])
        source_path = "src/main/java/" + package_name.replace(".", "/") + "/AuthoredSourceActions.java"
        paths.append(source_path)
        bindings["content_dependency_paths_json"] = json.dumps(list(dict.fromkeys(paths)), separators=(",", ":"))
        required = json.loads(bindings["required_content_source_paths_json"])
        bindings["required_content_source_paths_json"] = json.dumps(list(dict.fromkeys([*required, source_path])), separators=(",", ":"))


def _materialized_producer_paths(jobs):
    """Use actual approved Java targets, even when a job publishes no port."""
    return tuple(dict.fromkeys(source[0] for job in jobs
                               if (source := producer_java_source(job)) is not None))


def _typed_runtime_java_paths(runtime_modules, *, package_name, mod_id, rendered_paths=None):
    # The production lowering already dry-renders the exact typed host.
    # Direct callers may obtain the same manifest from the actual renderer.
    if rendered_paths is None:
        from .typed_plan_production import validate_typed_plan_generation_contract
        rendered_paths = [
            path for module in runtime_modules if module.kind == "typed_host"
            for path in validate_typed_plan_generation_contract(
                module, package_name=package_name, mod_id=mod_id)["paths"]
        ]
    return tuple(dict.fromkeys(path for path in rendered_paths
                               if isinstance(path, str) and path.endswith(".java")))


def compile_request_feature_jobs(
    plan: AuthoredPlan, *, adapter: Any, mod_id: str, package_name: str,
    content_modules: Sequence[Any], content_jobs: Sequence[ArtifactJob],
    runtime_modules: Sequence[Any] = (),
    platform_work=None, runtime_source_paths=None,
):
    from .construction_owned_source_remainders import validate_owned_source_remainders
    validate_owned_source_remainders(plan, package=package_name)
    from .source_sequence_ownership import validate_ordered_behavior_sequences
    validate_ordered_behavior_sequences(plan)
    from .source_ui_state_planning import validate_native_interaction_owners
    validate_native_interaction_owners(plan, package=package_name)
    modules, jobs = [], []
    runtime_java_paths = _typed_runtime_java_paths(
        runtime_modules, package_name=package_name, mod_id=mod_id,
        rendered_paths=runtime_source_paths)
    common_runtime_paths = tuple(path for path in runtime_java_paths
        if path.startswith("src/main/java/")
        and not path.endswith("/AuthoredNetworkClient.java"))
    if platform_work is None:
        platform_work = source_platform_work(plan, adapter)
    platform_by_owner = defaultdict(list)
    for record in platform_work:
        platform_by_owner[record.requirement_id, record.side].append(record)
    needs_presentation = any(record.side == "CLIENT" for record in platform_work)
    presented = {row.record["source_behavior"]["behavior_id"] for row in platform_work
                 if row.side == "CLIENT" and "source_behavior" in row.record}
    # An existing Typed GUI implementation owns its interface requirement;
    # constructing an additional server callback would duplicate its effects.
    def _owned_interface(feature):
        rid = feature["requirement_id"]
        if platform_by_owner.get((rid, "COMMON")):
            return False
        children = {row["behavior_id"] for row in plan.request_scope.get("behavior_requirements", ())
                    if row.get("requirement_id") == rid}
        if children and children <= presented:
            return True
        return _content_owns_interface(plan, feature, content_modules) or (
            feature.get("implementation_role") == "interface"
            and bool(platform_by_owner.get((rid, "CLIENT")))
            and not _source_ui_records(plan, rid)
            and not _source_native_records(plan, rid)
        )

    # A broad request heading is not itself an observable gameplay callback.
    # In the October production trace, an unresolved "space mod" heading was
    # converted into a separate Fabric ModInitializer even though it supplied
    # no occurrence, state read or executable effect. Retain this context in
    # the approved request scope, but never ask a 9B model to invent a hook.
    source_behaviors = plan.request_scope.get("behavior_requirements", ())
    transaction_owners = {
        owner["feature_id"] for owner in plan.content_design.get("_request_runtime_owners", ())
        if any(ref.startswith("algorithm.atomic_mutations[")
               for ref in owner.get("worksheet_record_refs", ()))
    }

    def _context_only(feature):
        # A real anchored user requirement is not a heading merely because
        # the planner failed to interpret all of it. Only preserve the
        # legacy unanchored heading compatibility here; anchored unresolved
        # obligations must be reconciled or explicitly stopped in planning.
        if feature.get("source_span"):
            return False
        rid = feature["requirement_id"]
        if rid in transaction_owners:
            return False
        matches = [row for row in source_behaviors
                   if row.get("requirement_id") == rid]
        if not matches:
            return False
        statement = str(feature.get("statement") or "").strip()
        return all(
            row.get("source_status") == "source_preserved_unresolved"
            and not str(row.get("trigger") or "").strip()
            and not (row.get("state_reads") or row.get("state_writes")
                     or row.get("runtime_state_reads")
                     or row.get("runtime_state_writes"))
            and str(row.get("intent") or "").strip() == statement
            and str(row.get("effects") or "").strip() == statement
            for row in matches
        )

    non_interface = tuple(feature for feature in plan.request_scope.get(
        "requirements", ()) if not _owned_interface(feature))
    concrete = tuple(feature for feature in non_interface if _feature_needs_source(plan, feature, _context_only))
    if non_interface and not concrete:
        # A request consisting only of ungrounded headings is not a success.
        raise ValueError("REQUEST_FEATURE_EXECUTABLE_BEHAVIOR_REQUIRED")
    execution_features = concrete
    from .construction_planner import author_behavior_requirements, plan_construction_tasks
    ids = {feature["requirement_id"] for feature in execution_features}
    scoped = {**plan.request_scope, "requirements": execution_features}
    if "behavior_requirements" in scoped:
        scoped["behavior_requirements"] = [
            row for row in scoped["behavior_requirements"]
            if row.get("requirement_id") in ids
        ]
    # Canonicalize the same source-grounded behavior ledger for both the
    # task graph AND artifact generator bindings. Previously only the task
    # view could be corrected while stale, model-invented triggers survived in
    # construction_behaviors_json and re-entered Fabric callback selection.
    admitted_behaviors = {
        behavior.behavior_id: behavior.to_dict()
        for behavior in author_behavior_requirements(scoped, router=None)
    }
    construction_tasks = plan_construction_tasks(
        scoped, (), {}, router=None)
    if execution_features and not construction_tasks:
        raise ValueError("CONSTRUCTION_TASK_GRAPH_EMPTY")

    # Shared state has its own materialized runtime owner. Java feature jobs
    # depend on one another only when a worksheet record names the other
    # requirement as its producer, regardless of their order in the request.
    by_requirement = {feature["requirement_id"]: feature for feature in execution_features}
    bindings_by_owner = {
        rid: tuple(dict.fromkeys(
            target for row in platform_by_owner[rid, "COMMON"]
            if row.concern_ref != "authority_and_network.synchronization"
            and isinstance(target := row.record.get("binding_requirement"), str)
            and target != rid and target in by_requirement))
        for rid in by_requirement
    }
    direct_dependencies = dict(bindings_by_owner)
    from .host_rule_provenance import _canonical_words
    deferred_actions = {rid: _source_ui_records(plan, rid) for rid in by_requirement}
    sync_producer_links = {}
    completion_exports = defaultdict(dict)
    completion_imports = {}
    native_behaviors = defaultdict(list)
    from .source_sync_change import bind_work, section_with_state_references
    from .source_platform_member_units import structured_source_sync
    state_section = section_with_state_references(
        plan.structured_sections.get("state_model", {}),
        plan.request_scope.get("behavior_state_bindings", {}))
    for row in admitted_behaviors.values():
        if (row.get("requirement_id") in by_requirement and row.get("trigger")
                and row["behavior_id"] not in presented):
            native_behaviors[row["requirement_id"]].append(row)
    for rid in by_requirement:
        for row in platform_by_owner[rid, "COMMON"]:
            if row.concern_ref != "authority_and_network.synchronization":
                continue
            work = structured_source_sync(row.record, row.record_ref)
            _, change = bind_work(work, state_section)
            if change is not None:
                # Actual canonical state is in the shared state owner. Its
                # change observer needs no dependency on a gameplay class.
                continue
            explicit = row.record.get("binding_requirement")
            trigger = _canonical_words(row.record.get("trigger") or "")
            candidates = {producer for producer, records in deferred_actions.items()
                          if trigger and any(_canonical_words(action.get("trigger") or "") == trigger
                                             for action in records)}
            native_matches = [(producer, behavior)
                              for producer, records in native_behaviors.items()
                              for behavior in records
                              if trigger and _canonical_words(behavior["trigger"]) == trigger]
            native_owners = {producer for producer, _ in native_matches}
            if explicit in by_requirement:
                producer = explicit
            elif rid not in candidates | native_owners and len(candidates | native_owners) == 1:
                producer, = candidates | native_owners
            else:
                continue
            if producer == rid:
                continue
            # A deferred UI action already has a public success ABI. For a
            # normal behavior, the producer must export the actual handler's
            # completion, not let the consumer bind a second world event.
            if producer not in candidates:
                matches = [behavior for owner, behavior in native_matches if owner == producer]
                if len(matches) == 1:
                    behavior = matches[0]
                    completion_exports[producer][behavior["behavior_id"]] = behavior
                    completion_imports[row.record_ref] = behavior
                elif explicit not in by_requirement:
                    continue
            sync_producer_links[row.record_ref] = producer
            if producer not in candidates:
                bindings_by_owner[rid] = tuple(dict.fromkeys((*bindings_by_owner[rid], producer)))
            # A worksheet UI action's public event is already declared by the
            # shared runtime module; its subscriber and effect may initialize
            # in either order. Do not create an artificial job cycle.
    # Completion subscriptions are runtime communication, not a reason for
    # two Java generation jobs to wait on each other's completed sources.
    # Lower cyclic completion edges through a separate host-owned event ABI.
    from .source_behavior_completion import cyclic_completion_edges, completion_bridge_scope
    bridge_imports = {}
    bridge_exports = defaultdict(dict)
    cyclic = cyclic_completion_edges(bindings_by_owner)
    for rid in by_requirement:
        for row in platform_by_owner[rid, "COMMON"]:
            behavior = completion_imports.get(row.record_ref)
            producer = sync_producer_links.get(row.record_ref)
            if behavior is None or (rid, producer) not in cyclic:
                continue
            work, _ = bind_work(structured_source_sync(row.record, row.record_ref), state_section)
            bridge = {"behavior": behavior, "scope": completion_bridge_scope(work, state_section)}
            bridge_imports[row.record_ref] = bridge
            key = (behavior["behavior_id"], bridge["scope"])
            bridge_exports[producer][key] = bridge
            del completion_imports[row.record_ref]
    for rid, producer in cyclic:
        if producer in direct_dependencies[rid]:
            continue
        # Keep other actual producer edges between the same owners.
        if any(sync_producer_links.get(row.record_ref) == producer
               and row.record_ref not in bridge_imports
               for row in platform_by_owner[rid, "COMMON"]):
            continue
        bindings_by_owner[rid] = tuple(key for key in bindings_by_owner[rid] if key != producer)
    remaining_exports = {behavior["behavior_id"] for behavior in completion_imports.values()}
    for rid, exports in completion_exports.items():
        completion_exports[rid] = {key: value for key, value in exports.items() if key in remaining_exports}
    from .source_behavior_completion import group_cyclic_feature_jobs
    groups, representatives, group_dependencies = group_cyclic_feature_jobs(bindings_by_owner)
    linked_producers = {target for owners in group_dependencies.values() for target in owners}
    common_job_by_requirement = {}
    for rid in TopologicalSorter(group_dependencies).static_order():
        member_ids = groups[rid]
        feature = by_requirement[rid]
        statements = [by_requirement[member]["statement"] for member in member_ids]
        feature_statement = "\n".join(statements)
        # Runtime behavior may be implemented by a GUI, item, entity or other
        # content owner whose catalog provenance was not mapped to this exact
        # request requirement ID. The content graph is produced *before* these
        # feature integration nodes, so the owning source closure must be a
        # dependency regardless of free-text requirement matching.
        # This is a build-order/data-flow edge, never permission to invent
        # an event from a class name. Exact installed Java method signatures
        # are still inspected before a custom event producer can be created.
        prerequisite_modules = [
            item for item in content_modules
            if item.module_id not in {feature_module_id(member) for member in member_ids}
        ]
        feature_producers = tuple(common_job_by_requirement[key] for key in group_dependencies[rid])
        producer_paths = _materialized_producer_paths(feature_producers)
        leaf = COMMON_LEAF
        binding = require_registered_leaf_binding(adapter.version_context, leaf)
        implementation = binding["implementation"]
        if implementation["implementation_id"] != "python_generator:" + leaf:
            raise ValueError("REQUEST_FEATURE_GENERATOR_REQUIRED")
        subject = feature_module_id(rid)
        module = ProductionModule(subject, "integration", {
            "integration_type": "artifact_graph_owned", "requirement_refs": list(member_ids),
            "implementation_obligations": statements,
        }, depends_on=tuple(dict.fromkeys(
            [*(m.module_id for m in (*prerequisite_modules, *runtime_modules)),
             *(job.owner_module for job in feature_producers)]
        )))
        module.validate()
        inputs = _canonical_candidate_inputs(
            None, canonical_leaf=leaf, mod_id=mod_id, package_name=package_name,
            package_path=package_name.replace(".", "/"), subject=subject,
            minecraft_version=adapter.minecraft_version, context_id=adapter.version_context.context_id,
            source_requirement=feature_statement, parent_requirement=rid,
        )
        spec = canonical_specification_input(leaf, inputs)
        bindings = spec["bindings"]
        fqcn = bindings["package_name"] + "." + bindings["class_name"]
        bindings["request_feature_entrypoint"] = fqcn
        bindings["parent_requirement_id"] = rid
        if len(member_ids) > 1:
            bindings["source_group_requirements_json"] = json.dumps(list(member_ids), separators=(",", ":"))
        common_records = [row for member in member_ids
                          for row in platform_by_owner.get((member, "COMMON"), ())]
        bind_source_platform_records(bindings, common_records)
        from .source_ui_delivery import plan_ui_delivery_contracts
        routes = plan_ui_delivery_contracts(plan, minecraft_version=adapter.minecraft_version)
        residual = {row.record_ref: routes[row.record_ref] for row in common_records
                    if row.record_ref in routes}
        if residual:
            bindings["source_ui_delivery_routes_json"] = json.dumps(
                residual, ensure_ascii=False, separators=(",", ":"))
        common_refs = {row.record_ref for row in common_records}
        cross_side = {key: route for key, route in routes.items()
                      if any(recipient["presentation_ref"] in common_refs
                             for recipient in route["recipients"])}
        if cross_side:
            bindings["source_cross_side_delivery_json"] = json.dumps(
                cross_side, ensure_ascii=False, separators=(",", ":"))
        behavior_rows = [
            admitted_behaviors[row["behavior_id"]]
            for row in plan.request_scope.get("behavior_requirements", ())
            if row.get("requirement_id") in member_ids and row["behavior_id"] not in presented
        ]
        if not behavior_rows and not common_records:
            raise ValueError("CONSTRUCTION_BEHAVIOR_COVERAGE_MISSING: " + rid)
        if behavior_rows:
            bindings["construction_behaviors_json"] = json.dumps(
                behavior_rows, ensure_ascii=False, separators=(",", ":"))
        required_task_ids = {row["behavior_id"] + ".logic" for row in behavior_rows}
        current_tasks = [task for task in construction_tasks
                         if set(member_ids).intersection(task.requirement_ids)
                         and task.behavior_id not in presented]
        if not required_task_ids <= {task.task_id for task in current_tasks}:
            raise ValueError("CONSTRUCTION_TASK_GRAPH_MISSING_BEHAVIORS: " + rid)
        bindings["construction_tasks_json"] = json.dumps([
            {"task_id": task.task_id, "kind": task.kind,
             "behavior_id": task.behavior_id,
             "intent": task.intent, "depends_on": list(task.depends_on),
             "source_refs": [{
                 "evidence_id": row.get("evidence_id"), "source_id": row.get("source_id"),
                 "status": row.get("status"), "mode": row.get("mode"),
                 "capability": row.get("capability"),
             } for row in task.source_refs],
             "verification_ids": list(task.verification_ids)}
            for task in current_tasks], ensure_ascii=False, separators=(",", ":"))
        bindings["target_contract_json"] = json.dumps(adapter.version_context.to_dict().get("target", {}), separators=(",", ":"))
        declarations = []
        source_paths = []
        java_producer_paths = []
        producer_ports = [port for job in feature_producers for port in job.produces]
        source_paths.extend(common_runtime_paths)
        for job in content_jobs:
            if job.owner_module not in module.depends_on:
                continue
            source = producer_java_source(job)
            if source is None:
                continue
            target_path, producer_spec = source
            if not source_visible(spec["side"], target_path, producer_spec.get("side")):
                continue
            java_producer_paths.append(target_path)
            producer_ports.extend(getattr(job, "produces", ()) or ())
            if producer_spec:
                known = producer_spec.get("bindings", {})
                declaration = {key: known[key] for key in (
                    "package_name", "class_name", "registry_path", "fact_type",
                ) if key in known}
            else:
                path = PurePosixPath(target_path.split("/java/", 1)[-1])
                declaration = {"package_name": str(path.parent).replace("/", "."), "class_name": path.stem}
                declaration.update({key: job.deterministic_inputs[key] for key in (
                    "java_constant", "registry_path",
                ) if key in job.deterministic_inputs})
            declarations.append(declaration)
        source_paths.extend(java_producer_paths)
        # Concrete producer paths include generator canonical inputs, whose
        # ArtifactJob.target_path is often intentionally empty.
        bindings["required_content_source_paths_json"] = json.dumps(
            list(dict.fromkeys([*common_runtime_paths, *java_producer_paths, *producer_paths])),
            separators=(",", ":"),
        )
        # The same actual files must be visible to read_prerequisite_apis.
        # Paths are derived from previously generated canonical targets, not
        # inferred from user-language labels or model-proposed Java symbols.
        source_paths.extend(producer_paths)
        artifact_owners = {job.owner_module for job in content_jobs}
        for owner in prerequisite_modules:
            if owner.module_id in artifact_owners:
                continue
            from .extended_content_generator import (
                _JAVA_KINDS,
                _java_path,
                _unit_class_name,
            )
            from .platform_backend_contract import SYSTEM_KIND_TO_PACK

            if owner.kind in _JAVA_KINDS:
                source_paths.append(_java_path(package_name, _unit_class_name(owner.module_id)))
            pack = SYSTEM_KIND_TO_PACK.get(owner.kind)
            if pack:
                from .system_pack_generator import system_pack_source_paths

                source_paths.extend(system_pack_source_paths(pack, package_name))
            if owner.kind in {"entity", "mob"}:
                name = "".join(part.capitalize() for part in owner.module_id.split("_")) + "Entity"
                source_paths.append(f"src/main/java/{package_name.replace('.', '/')}/entity/{name}.java")
        bindings["content_owner_classes_json"] = json.dumps(declarations, separators=(",", ":"))
        bindings["content_dependency_paths_json"] = json.dumps(list(dict.fromkeys(
            path for path in source_paths if source_visible(spec["side"], path))), separators=(",", ":"))
        _feature_runtime_bindings(plan, bindings, rid, package_name, requirement_ids=member_ids)
        # An explicitly linked requirement can own the actual UI effect.
        # Expose its already-materialized public success event without asking
        # this feature to register a second competing action handler.
        from .source_ui_actions import source_ui_callback
        selected_links = {row.record_ref: sync_producer_links[row.record_ref]
                          for row in common_records if row.record_ref in sync_producer_links}
        external_occurrences = [
            source_ui_callback(record, package=package_name)
            for producer_id in dict.fromkeys((
                *(target for member in member_ids for target in bindings_by_owner[member]),
                *selected_links.values()))
            if producer_id not in member_ids
            for record in deferred_actions[producer_id]
        ]
        if selected_links:
            bindings["source_sync_producer_links_json"] = json.dumps(
                selected_links, ensure_ascii=False, separators=(",", ":"))
        exported = sorted({identity for member in member_ids
                           for identity in completion_exports.get(member, {})})
        if exported:
            bindings["source_behavior_completion_exports_json"] = json.dumps(exported, separators=(",", ":"))
        exported_bridges = [bridge for member in member_ids
                            for bridge in bridge_exports.get(member, {}).values()]
        if exported_bridges:
            bindings["source_completion_bridge_exports_json"] = json.dumps(
                exported_bridges, ensure_ascii=False, separators=(",", ":"))
        imported_bridges = [{**bridge_imports[row.record_ref], "record_ref": row.record_ref}
                            for row in common_records if row.record_ref in bridge_imports]
        if imported_bridges:
            bindings["source_completion_bridge_imports_json"] = json.dumps(
                imported_bridges, ensure_ascii=False, separators=(",", ":"))
        imported_completions = []
        for record in common_records:
            behavior = completion_imports.get(record.record_ref)
            if behavior is None:
                continue
            producer = sync_producer_links[record.record_ref]
            if producer in member_ids:
                continue
            paths = _materialized_producer_paths((common_job_by_requirement[producer],))
            for path in paths:
                imported_completions.append({"path": path, "behavior": behavior,
                                             "record_ref": record.record_ref})
        if imported_completions:
            bindings["source_behavior_completion_imports_json"] = json.dumps(
                imported_completions, ensure_ascii=False, separators=(",", ":"))
        if external_occurrences:
            bindings["source_linked_ui_occurrences_json"] = json.dumps(
                external_occurrences, ensure_ascii=False, separators=(",", ":"))
            dispatch_path = "src/main/java/" + package_name.replace(".", "/") + "/AuthoredSourceActions.java"
            for key in ("content_dependency_paths_json", "required_content_source_paths_json"):
                bindings[key] = json.dumps(list(dict.fromkeys([
                    *json.loads(bindings[key]), dispatch_path])), separators=(",", ":"))
        bindings["request_features_json"] = json.dumps(
            [{"requirement_id": member, "statement": by_requirement[member]["statement"]}
             for member in member_ids],
            ensure_ascii=False, separators=(",", ":"))
        source_pattern = spec["output_schema"]["pattern"] + (
            r".*\bimplements\s+(?:net\.fabricmc\.api\.)?ModInitializer\b.*\bonInitialize\s*\("
        )
        spec["output_schema"]["pattern"] = source_pattern
        spec["slots"][0]["schema"]["pattern"] = source_pattern
        implementation_requirements = (
            "Register the relevant real Fabric/Minecraft callbacks from onInitialize "
            "and implement their behavior. Choose hooks matching the original player/world "
            "interaction; do not default to player join or invent an item/command trigger. "
            "Object declarations, GUI labels, chat confirmations and state counters alone "
            "do not implement world travel/combat/trading or other requested behavior. "
            "Use the actual materialized prerequisite declarations and shared state APIs; "
            "never guess methods from class names. Implement the assigned runtime records, "
            "including their atomic mutations and state transitions. Retained Typed "
            "functions and events keep ownership of their existing implementation records. "
            "source_ui_callbacks_json identifies already-wired UI listeners whose effect "
            "bodies still require your Java implementation here; their dispatchers provide "
            "transport only. Implement those listeners from their exact inputs and original "
            "conditions without registering them twice or inventing worksheet mutations. "
            "Preserve existing command/action identities and other implemented transactions. "
            "Use the existing content owner classes; do not duplicate their registrations. "
            "Client presentation behavior owned by a separate client job is not a common callback."
        )
        from .conversion_action_view import conversion_action_views
        views = {key: row for key, row in conversion_action_views(
            plan.typed_plan_ir, plan.structured_sections, plan.content_design, plan.request_scope).items()
                 if row["requirement_id"] in member_ids}
        if views:
            bindings["source_conversion_action_views_json"] = json.dumps(
                views, ensure_ascii=False, sort_keys=True)
        from .source_action_open_transport import partitioned_action_bindings
        open_bindings = [row for row in partitioned_action_bindings(
            plan.typed_plan_ir, plan.structured_sections)
            if row["requirement_id"] in member_ids]
        if open_bindings:
            # These are real common-side host methods, not client GUI classes.
            open_path = f"src/main/java/{package_name.replace('.', '/')}/AuthoredActionOpen.java"
            if open_path not in common_runtime_paths:
                raise ValueError("SOURCE_ACTION_OPEN_PRODUCER_MISSING")
            bindings["source_action_open_bindings_json"] = json.dumps(
                open_bindings, ensure_ascii=False, sort_keys=True)
            bindings["source_action_open_package"] = package_name
            for key in ("content_dependency_paths_json", "required_content_source_paths_json"):
                bindings[key] = json.dumps(list(dict.fromkeys([
                    *json.loads(bindings[key]), open_path])), separators=(",", ":"))
            implementation_requirements += (
                " For each source_action_open_bindings_json native occurrence, use the exact "
                f"materialized {package_name}.AuthoredActionOpen method after its original native guards. "
                "For a physical_target, pass the actual clicked BlockPos from the inspected callback, "
                "never the player's current position or a client-selected coordinate. "
                "Opening a form must not execute the submitted "
                "transaction. Only the separately registered UI action executes that transaction."
            )
        if common_records:
            implementation_requirements += (
                " Implement the assigned source_platform_records using the existing generated "
                "registrations, real initialization, and feature-owned lookup or data-loading code. "
                "Keep exact resource identifiers and link the data to the feature that consumes it."
            )
        bindings["java_implementation_requirements"] = (
            bindings.get("java_implementation_requirements", "") + implementation_requirements
        )
        spec["slots"][0]["description"] += (
            " This is the executable implementation of the supplied original feature. "
            "Implement net.fabricmc.api.ModInitializer and public void onInitialize(); "
            + implementation_requirements
        )
        job = ArtifactJob(
            job_id=subject + ".implementation", template_id="", owner_module=subject,
            executor_type=ExecutorType.PYTHON_GENERATOR, operation="generate",
            # Module depends_on alone is NOT an executable artifact-graph
            # edge. Gate this source producer on the real published Java
            # output ports, so the callback author cannot race the GUI,
            # item or entity code that exposes its occurrence method.
            requires=tuple(dict.fromkeys(producer_ports)),
            produces=tuple(f"{subject}.{port['name']}" for port in load_template(leaf)["outputs"])
            if needs_presentation or rid in linked_producers else (),
            deterministic_inputs={"_canonical_inputs": inputs},
            context_id=adapter.version_context.context_id, canonical_leaf=leaf,
            implementation_id=implementation["implementation_id"],
        )
        jobs.append(job)
        modules.append(module)
        for member in member_ids:
            common_job_by_requirement[member] = job

    # Presentation is a separate client compilation unit. Its dependency edges
    # point to the real common sources it can read, never the reverse.
    presentation_groups = defaultdict(list)
    for feature in plan.request_scope.get("requirements", ()):
        span = feature.get("source_span") or {}
        presentation_groups[span.get("start"), span.get("end")].append(feature)
    for features in presentation_groups.values():
        records = [row for feature in features
                   for row in platform_by_owner.get((feature["requirement_id"], "CLIENT"), ())]
        if not records:
            continue
        # Multiple mechanics can describe one interface in the same original
        # source span. Author them together, retaining each record's own ID.
        feature_ids = {feature["requirement_id"] for feature in features}
        owned_content = {
            module.module_id for module in content_modules
            if feature_ids.intersection(module.config.get("requirement_refs", ()))
        }
        from .source_ui_delivery import plan_ui_delivery_contracts
        deliveries = plan_ui_delivery_contracts(plan, minecraft_version=adapter.minecraft_version)
        presentation_refs = {row.record_ref for row in records}
        # Static snapshots come from the materialized host state. An explicit
        # runtime UI provider still needs the feature that registers it.
        feature_ids.update(
            route["requirement_id"] for route in deliveries.values()
            if any(recipient["presentation_ref"] in presentation_refs for recipient in route["recipients"])
            and any(field.get("runtime_provider") for field in route["fields"].values())
        )
        producers = (
            *{job.job_id: job for rid, job in common_job_by_requirement.items()
              if rid in feature_ids}.values(),
            *(job for job in content_jobs if job.owner_module in owned_content),
        )
        module, job = _compile_presentation_job(
            plan, features, records, producers, runtime_modules, adapter=adapter,
            mod_id=mod_id, package_name=package_name,
            runtime_java_paths=runtime_java_paths, deliveries=deliveries,
        )
        modules.append(module)
        jobs.append(job)

    validate_source_platform_jobs(platform_work, jobs)
    return tuple(modules), tuple(jobs)


def _compile_presentation_job(plan, features, records, producers, runtime_modules, *, adapter,
                              mod_id, package_name, runtime_java_paths=(), deliveries=None):
    ids = tuple(dict.fromkeys(row.requirement_id for row in records))
    feature = next(feature for feature in features if feature["requirement_id"] == ids[0])
    rid = feature["requirement_id"]
    leaf = PRESENTATION_LEAF
    context = adapter.version_context
    binding = require_registered_leaf_binding(context, leaf)["implementation"]
    subject = feature_module_id(rid) + "_view"
    module = ProductionModule(subject, "gui", {
        "requirement_refs": list(ids),
        "implementation_obligations": [row.record_ref for row in records],
    }, depends_on=tuple(dict.fromkeys(
        [job.owner_module for job in producers] + [unit.module_id for unit in runtime_modules]
    )), required_gates=("target_compile",))
    module.validate()
    inputs = _canonical_candidate_inputs(
        None, canonical_leaf=leaf, mod_id=mod_id, package_name=package_name,
        package_path=package_name.replace(".", "/"), subject=subject,
        minecraft_version=adapter.minecraft_version, context_id=context.context_id,
        source_requirement=feature["statement"], parent_requirement=rid, source_presentation=True,
    )
    spec = canonical_specification_input(leaf, inputs)
    bindings = spec["bindings"]
    bindings["parent_requirement_id"] = rid
    bindings["source_presentation_entrypoint"] = bindings["package_name"] + "." + bindings["class_name"]
    bindings["source_presentation_requirements_json"] = json.dumps(list(ids), separators=(",", ":"))
    bind_source_platform_records(bindings, records)
    from .source_ui_delivery import plan_ui_delivery_contracts, presentation_endpoints
    if deliveries is None:
        deliveries = plan_ui_delivery_contracts(plan, minecraft_version=adapter.minecraft_version)
    endpoints = presentation_endpoints(deliveries, (row.record_ref for row in records),
                                       package_name=package_name)
    if endpoints:
        package_path = package_name.replace(".", "/")
        expected_network_paths = {
            f"src/client/java/{package_path}/AuthoredNetworkClient.java",
            f"src/main/java/{package_path}/AuthoredNetworkSync.java",
            f"src/main/java/{package_path}/AuthoredStateSyncPayload.java",
        }
        if not expected_network_paths <= set(runtime_java_paths):
            raise ValueError("SOURCE_UI_DELIVERY_RUNTIME_PRODUCER_REQUIRED")
        bindings["source_presentation_delivery_json"] = json.dumps(
            endpoints, ensure_ascii=False, separators=(",", ":"))
    feature_ids = {row["requirement_id"] for row in features}
    interactions = active_concern_records(plan.structured_sections, "resources_and_ui").get("interactions", ())
    bindings["source_presentation_triggers_json"] = json.dumps({
        "requirements": [{key: row[key] for key in ("requirement_id", "statement", "source_span")}
                         for row in features],
        "interactions": [row for row in interactions if row.get("source_requirement_id") in feature_ids],
        "behaviors": [row for row in plan.request_scope.get("behavior_requirements", ())
                      if row.get("requirement_id") in feature_ids],
    }, ensure_ascii=False, separators=(",", ":"))
    bindings["java_implementation_requirements"] = (
        "Implement the assigned source_platform_records as live presentation. Read the "
        "actual synchronized or client-observable values from inspected APIs and published "
        "producers. Use source_presentation_triggers_json to wire the original opening "
        "trigger and approved actions. Render the "
        "current values as they change. Keep server writes on the authoritative owner. "
        "A planned-text screen, hard-coded values or an unrelated command cannot implement this contract."
    )
    from .source_presentation_kinds import is_hud_record
    if any(is_hud_record(row.record) for row in records):
        bindings["java_implementation_requirements"] += (
            " HUD records require a persistent in-game HUD rendering callback registered "
            "from onInitializeClient using the actually inspected Fabric HUD registry ABI. "
            "Do not replace a HUD with an opened Screen, an unrelated tick callback or "
            "static text. Render the live current state through the registered HUD callback "
            "and preserve all source-owned label, icon and value obligations. Use only "
            "materialized or verified existing resource identifiers; do not invent sprite files."
        )
    if endpoints:
        bindings["java_implementation_requirements"] += (
            " Implement each exact named UI recipient using its host-allocated class_name (a nested class is allowed). "
            "Render every assigned state's live value by calling its exact fully qualified, zero-argument "
            "AuthoredNetworkClient getter in source_presentation_delivery_json. A null return means no "
            "snapshot received yet: show a pending indication, not a fabricated default. "
            "The getter is read-only, host-owned and already connected to the server transport."
        )
    # Ports are not available in every generation shard, and some real
    # producers publish no ports. Bind their approved source paths as well.
    # Include only typed-host files the actual renderer has promised.
    readable_producers = [producer for producer in producers
                          if (source := producer_java_source(producer)) is None
                          or source_visible(spec["side"], source[0], source[1].get("side"))]
    required_paths = list(dict.fromkeys([
        *runtime_java_paths, *_materialized_producer_paths(readable_producers),
    ]))
    bindings["content_dependency_paths_json"] = json.dumps(required_paths, separators=(",", ":"))
    bindings["required_content_source_paths_json"] = json.dumps(required_paths, separators=(",", ":"))
    job = ArtifactJob(
        job_id=subject + ".implementation", template_id="", owner_module=subject,
        executor_type=ExecutorType.PYTHON_GENERATOR, operation="generate",
        requires=tuple(dict.fromkeys(port for producer in readable_producers for port in producer.produces)),
        deterministic_inputs={"_canonical_inputs": inputs}, context_id=context.context_id,
        canonical_leaf=leaf, implementation_id=binding["implementation_id"],
    )
    return module, job


def route_content_runtime_owners(plan, modules, facts, route):
    modules, facts = route(plan, modules, facts)
    from .block_instance_sampling_plan import checked_sampling_plan, extend_sampling_artifacts
    if not checked_sampling_plan(plan):
        return modules, facts
    from .block_entity_owner_binding import resolve_block_entity_host_sets
    from .implementation_fact import ImplementationFact, FactType
    return extend_sampling_artifacts(plan, modules, facts,
        host_sets=resolve_block_entity_host_sets(facts), make_module=ProductionModule,
        make_fact=ImplementationFact, fact_type=FactType)
