"""Turn original feature obligations into startup-bound Java implementation tasks.

Content registries describe objects. Each gameplay feature also needs its real
interaction/glue implementation; a zero-entity feature cannot vanish here.
"""
from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

from .artifact_expansion import _canonical_candidate_inputs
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


def _owned_source_execution_records(plan, requirement_id):
    """Deliver source-authored executable work to the actual Java author.

    The planner and content-discovery routes see ordered algorithm.steps and
    integration.entry_points, but the feature Java work order historically
    forwarded only a coarse request and behavior summary. Do not discard the
    exact original step/input/output/next-step or registration ownership.
    Each row retains its worksheet identity and digest; no model interpretation
    is substituted for the original saved source.
    """
    from copy import deepcopy
    from hashlib import sha256
    from collections.abc import Mapping
    from .authored_structured_design import active_concern_records

    records = []
    for section, concerns in (
        # Preserve the concrete producer contracts as independent work, not
        # only the prose synopsis of a request. Host-owned atomic mutations
        # and state transitions are handed off separately in owned_runtime_*
        # and shared_state_contract_json, so they are not duplicated here.
        ("algorithm", (
            "steps", "branches", "iterations", "randomness",
            "formulae", "edge_cases", "cost_bounds",
        )),
        ("integration", (
            "entry_points", "responsibilities", "module_interfaces",
            "initialization_order", "missing_hooks", "side_placement",
            "target_bindings",
        )),
        ("resources_and_ui", (
            "registries", "data_resources", "interactions",
            "displayed_state", "missing_resources",
        )),
    ):
        section_rows = active_concern_records(plan.structured_sections, section)
        for concern in concerns:
            rows = section_rows.get(concern, ())
            for index, raw in enumerate(rows):
                if not isinstance(raw, Mapping):
                    raise ValueError("SOURCE_EXECUTION_RECORD_INVALID")
                if raw.get("source_requirement_id") != requirement_id:
                    continue
                value = deepcopy(dict(raw))
                source_json = json.dumps(
                    value, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                )
                records.append({
                    "record_ref": f"{section}.{concern}[{index}]",
                    "source_requirement_id": requirement_id,
                    "source_sha256": sha256(source_json.encode("utf-8")).hexdigest(),
                    "implementation_status": "source_owned_unverified",
                    "record": value,
                })
    return records


def _source_ui_records(plan, requirement_id):
    from .source_ui_actions import deferred_ui_interactions
    from .source_occurrence_integrity import occurrence_family, ui_record_is_distinct
    physical = [row for row in plan.request_scope.get("behavior_requirements", ())
                if row.get("requirement_id") == requirement_id and occurrence_family(row)]
    records = [row for row in deferred_ui_interactions(plan.structured_sections)
               if row["source_requirement_id"] == requirement_id]
    for record in records:
        for behavior in physical:
            if not ui_record_is_distinct(behavior, record):
                raise ValueError("SOURCE_NATIVE_OCCURRENCE_UI_SUBSTITUTION: "
                                 + str(behavior.get("behavior_id") or requirement_id))
    return records


def _content_owns_interface(plan, feature, content_modules):
    return (feature.get("implementation_role") == "interface"
            and not _source_ui_records(plan, feature["requirement_id"])
            and any(module.kind == "gui" and feature["requirement_id"] in module.config.get("requirement_refs", ())
                    for module in content_modules))


def _feature_needs_source(plan, feature, context_only):
    return bool(_source_ui_records(plan, feature["requirement_id"])) or not context_only(feature)


def _feature_runtime_bindings(plan, bindings, rid, package_name):
    from copy import deepcopy
    from .source_ui_actions import source_ui_callback
    owners = plan.content_design.get("_request_runtime_owners", ())
    callbacks = [{**source_ui_callback(row, package=package_name), "source_ui_record": deepcopy(row)}
                 for row in _source_ui_records(plan, rid)]
    bindings["owned_runtime_records_json"] = json.dumps(owner_records(plan.structured_sections, owners, rid),
        ensure_ascii=False, separators=(",", ":"))
    bindings["shared_state_contract_json"] = json.dumps(plan.structured_sections.get("state_model", {}),
        ensure_ascii=False, separators=(",", ":"))
    bindings["runtime_state_bindings_json"] = json.dumps({key: value for key, value in
        plan.request_scope.get("behavior_state_bindings", {}).items() if value.get("binding") == "world_state"},
        ensure_ascii=False, separators=(",", ":"))
    bindings["retained_typed_behavior_json"] = json.dumps({
        "event_bindings": plan.typed_plan_ir.get("event_bindings", ()),
        "functions": [{"id": fn["id"], "covers": fn.get("covers", ())} for fn in plan.typed_plan_ir.get("functions", ())],
        "ui_owned_records": owner_records(plan.structured_sections, owners, "__typed_ui__"),
        **({"source_ui_actions": [{"action_id": row["action_id"], "trigger": row["trigger"],
                                   "implementation_status": "source_body_required"} for row in callbacks]} if callbacks else {}),
    }, ensure_ascii=False, separators=(",", ":"))
    bindings["source_ui_callbacks_json"] = json.dumps(callbacks, ensure_ascii=False, separators=(",", ":"))
    if callbacks:
        bindings["source_ui_package_name"] = package_name
        paths = json.loads(bindings["content_dependency_paths_json"])
        source_path = "src/main/java/" + package_name.replace(".", "/") + "/AuthoredSourceActions.java"
        paths.append(source_path)
        bindings["content_dependency_paths_json"] = json.dumps(list(dict.fromkeys(paths)), separators=(",", ":"))
        required = json.loads(bindings["required_content_source_paths_json"])
        bindings["required_content_source_paths_json"] = json.dumps(list(dict.fromkeys([*required, source_path])), separators=(",", ":"))


def compile_request_feature_jobs(
    plan: AuthoredPlan, *, adapter: Any, mod_id: str, package_name: str,
    content_modules: Sequence[Any], content_jobs: Sequence[ArtifactJob],
    runtime_modules: Sequence[Any] = (),
    platform_work=None,
):
    modules, jobs = [], []
    if platform_work is None:
        platform_work = source_platform_work(plan, adapter)
    platform_by_owner = defaultdict(list)
    for record in platform_work:
        platform_by_owner[record.requirement_id, record.side].append(record)
    needs_presentation = any(record.side == "CLIENT" for record in platform_work)
    # An existing Typed GUI implementation owns its interface requirement;
    # constructing an additional server callback would duplicate its effects.
    def _owned_interface(feature):
        rid = feature["requirement_id"]
        if platform_by_owner.get((rid, "COMMON")):
            return False
        return _content_owns_interface(plan, feature, content_modules) or (
            feature.get("implementation_role") == "interface"
            and bool(platform_by_owner.get((rid, "CLIENT")))
            and not _source_ui_records(plan, rid)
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
    for feature in execution_features:
        rid = feature["requirement_id"]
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
            if item.module_id != feature_module_id(rid)
        ]
        leaf = COMMON_LEAF
        binding = require_registered_leaf_binding(adapter.version_context, leaf)
        implementation = binding["implementation"]
        if implementation["implementation_id"] != "python_generator:" + leaf:
            raise ValueError("REQUEST_FEATURE_GENERATOR_REQUIRED")
        subject = feature_module_id(rid)
        module = ProductionModule(subject, "integration", {
            "integration_type": "artifact_graph_owned", "requirement_refs": [rid],
            "implementation_obligations": [feature["statement"]],
        }, depends_on=tuple(dict.fromkeys(
            m.module_id for m in (*prerequisite_modules, *runtime_modules)
        )))
        module.validate()
        inputs = _canonical_candidate_inputs(
            None, canonical_leaf=leaf, mod_id=mod_id, package_name=package_name,
            package_path=package_name.replace(".", "/"), subject=subject,
            minecraft_version=adapter.minecraft_version, context_id=adapter.version_context.context_id,
            source_requirement=feature["statement"], parent_requirement=rid,
        )
        spec = canonical_specification_input(leaf, inputs)
        bindings = spec["bindings"]
        fqcn = bindings["package_name"] + "." + bindings["class_name"]
        bindings["request_feature_entrypoint"] = fqcn
        bindings["parent_requirement_id"] = rid
        common_records = platform_by_owner.get((rid, "COMMON"), ())
        bind_source_platform_records(bindings, common_records)
        behavior_rows = [
            admitted_behaviors[row["behavior_id"]]
            for row in plan.request_scope.get("behavior_requirements", ())
            if row.get("requirement_id") == rid
        ]
        if not behavior_rows:
            raise ValueError("CONSTRUCTION_BEHAVIOR_COVERAGE_MISSING: " + rid)
        bindings["construction_behaviors_json"] = json.dumps(
            behavior_rows, ensure_ascii=False, separators=(",", ":"))
        # Concrete worksheet actions are independent implementation duties.
        # Publish their exact typed records into the construction author's
        # paged binding context, not just the coarse English feature heading.
        bindings["source_execution_records_json"] = json.dumps(
            _owned_source_execution_records(plan, rid),
            ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        required_task_ids = {row["behavior_id"] + ".logic" for row in behavior_rows}
        current_tasks = [task for task in construction_tasks if rid in task.requirement_ids]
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
        producer_ports = []
        if runtime_modules:
            source_paths.extend(f"src/main/java/{package_name.replace('.', '/')}/{name}.java"
                                for name in ("AuthoredProgram", "AuthoredStateModel", "AuthoredHostCapabilities"))
        for job in content_jobs:
            if job.owner_module not in module.depends_on:
                continue
            target_path = getattr(job, "target_path", "")
            if target_path.endswith(".java"):
                source_paths.append(target_path)
                java_producer_paths.append(target_path)
                producer_ports.extend(getattr(job, "produces", ()) or ())
                relative = target_path.split("/java/", 1)[-1]
                path = PurePosixPath(relative)
                declaration = {"package_name": str(path.parent).replace("/", "."), "class_name": path.stem}
                declaration.update({key: job.deterministic_inputs[key] for key in (
                    "java_constant", "registry_path",
                ) if key in job.deterministic_inputs})
                declarations.append(declaration)
            canonical_inputs = job.deterministic_inputs.get("_canonical_inputs")
            if canonical_inputs is not None:
                specification = canonical_specification_input(job.canonical_leaf, canonical_inputs)
                if specification.get("language") == "java":
                    source_paths.append(specification["target_path"])
                    java_producer_paths.append(specification["target_path"])
                    producer_ports.extend(getattr(job, "produces", ()) or ())
                    known = specification.get("bindings", {})
                    declarations.append({key: known[key] for key in (
                        "package_name", "class_name", "registry_path", "fact_type",
                    ) if key in known})
        # Concrete producer paths include generator canonical inputs, whose
        # ArtifactJob.target_path is often intentionally empty.
        bindings["required_content_source_paths_json"] = json.dumps(
            list(dict.fromkeys(java_producer_paths)), separators=(",", ":"),
        )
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
        bindings["content_dependency_paths_json"] = json.dumps(list(dict.fromkeys(source_paths)), separators=(",", ":"))
        _feature_runtime_bindings(plan, bindings, rid, package_name)
        bindings["request_features_json"] = json.dumps(
            [{"requirement_id": rid, "statement": feature["statement"]}],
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
            "Use the existing content owner classes; do not duplicate their registrations."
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
        jobs.append(ArtifactJob(
            job_id=subject + ".implementation", template_id="", owner_module=subject,
            executor_type=ExecutorType.PYTHON_GENERATOR, operation="generate",
            # Module depends_on alone is NOT an executable artifact-graph
            # edge. Gate this source producer on the real published Java
            # output ports, so the callback author cannot race the GUI,
            # item or entity code that exposes its occurrence method.
            requires=tuple(dict.fromkeys(producer_ports)),
            produces=tuple(f"{subject}.{port['name']}" for port in load_template(leaf)["outputs"])
            if needs_presentation else (),
            deterministic_inputs={"_canonical_inputs": inputs},
            context_id=adapter.version_context.context_id, canonical_leaf=leaf,
            implementation_id=implementation["implementation_id"],
        ))
        modules.append(module)

    # Presentation is a separate client compilation unit. Its dependency edges
    # point to the real common sources it can read, never the reverse.
    common_jobs = tuple(jobs)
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
        # A display feature may be a separate original requirement from the
        # gameplay feature that writes its state. Offer already scoped common
        # implementations as inspected dependencies, including their exact ports.
        producers = (*common_jobs, *(job for job in content_jobs if job.owner_module in owned_content))
        module, job = _compile_presentation_job(
            plan, features, records, producers, runtime_modules, adapter=adapter,
            mod_id=mod_id, package_name=package_name,
        )
        modules.append(module)
        jobs.append(job)

    validate_source_platform_jobs(platform_work, jobs)
    return tuple(modules), tuple(jobs)


def _compile_presentation_job(plan, features, records, producers, runtime_modules, *, adapter,
                              mod_id, package_name):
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
    # This host source is materialized before artifact execution. Make the real
    # client reader available if the approved network plan emitted one.
    if runtime_modules:
        from .typed_plan_production import _typed_network_client_source_path

        bindings["content_dependency_paths_json"] = json.dumps([
            _typed_network_client_source_path(package_name, adapter.minecraft_version),
        ])
    job = ArtifactJob(
        job_id=subject + ".implementation", template_id="", owner_module=subject,
        executor_type=ExecutorType.PYTHON_GENERATOR, operation="generate",
        requires=tuple(dict.fromkeys(port for producer in producers for port in producer.produces)),
        deterministic_inputs={"_canonical_inputs": inputs}, context_id=context.context_id,
        canonical_leaf=leaf, implementation_id=binding["implementation_id"],
    )
    return module, job
