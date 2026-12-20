"""Construct Java source from small, independently completed model actions.

This is a first-pass production protocol, not an output-exhaustion retry.  The
host owns the package boundary, final closing brace, and source assembly.  The
model supplies typed metadata and completes fixed-prefix Java declarations. Required
Fabric entrypoint declarations are immutable host data, not model suggestions.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import PurePosixPath
from typing import Any

from .first_pass_java_page_transport import accepts_whole_page, deterministic_page, parse_whole_page
from .first_pass_java_declarations import (
    IDENTIFIER,
    MEMBER_KINDS,
    canonicalize_field_type_metadata,
    callback_parameter_metadata,
    declaration_frame,
    declaration_header,
    metadata_schema,
    render_declaration,
    validate_declaration_metadata,
)
from .fixed_template_generation import (
    _validate_native_arguments,
)
from .model_output_atomicity_contract import assert_atomic_model_schema
from .token_budgeted_text import token_budgeted_array, token_budgeted_text
from .direct_feature_source import (
    behavior_registrar_name, direct_feature_mode, member_implementation_instruction,
    plan_direct_support, support_plan_instruction,
)
from .java_authoring_prompt import java_data_messages, java_body_messages
from .source_platform_data_compiler import (
    source_data_candidate,
    materialize_source_data, source_data_support_members,
)

_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "imports": token_budgeted_array(token_budgeted_text()),
        "superclass": token_budgeted_text({"type": "string"}),
        "interfaces": token_budgeted_text({"type": "string"}),
        "units": token_budgeted_array({
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(MEMBER_KINDS)},
                    "name": IDENTIFIER,
                    "purpose": token_budgeted_text({"type": "string"}),
                },
                "required": ["kind", "name", "purpose"],
                "additionalProperties": False,
        }, min_items=1),
    },
    "required": ["imports", "superclass", "interfaces", "units"],
    "additionalProperties": False,
}

_QUALIFIED_JAVA_IMPORT = re.compile(
    r"(?:[A-Za-z_$][A-Za-z0-9_$]*\.)+[A-Za-z_$][A-Za-z0-9_$]*|"
    r"(?:[A-Za-z_$][A-Za-z0-9_$]*\.)+\*"
)


def _assemble_java_imports(entries: Sequence[str]) -> str:
    """Create Java import statements from model-supplied qualified type names.

    The model supplies dependency references, not Java declaration syntax.
    Legacy import statements are accepted as suggestions, but arbitrary prose
    and executable fragments never enter the generated source header.
    """
    statements: list[str] = []
    for suggestion in entries:
        if not isinstance(suggestion, str):
            continue
        for fragment in re.split(r"[;\r\n,]", suggestion):
            reference = fragment.strip()
            reference = re.sub(r"^import\s+", "", reference).strip()
            is_static = reference.startswith("static ")
            if is_static:
                reference = reference[len("static "):].strip()
            if not _QUALIFIED_JAVA_IMPORT.fullmatch(reference):
                continue
            statements.append(
                "import " + ("static " if is_static else "") + reference + ";"
            )
    return "\n".join(dict.fromkeys(statements))


def _one_structured_action(
    router: Any,
    messages: Sequence[Mapping[str, str]],
    *,
    name: str,
    schema: Mapping[str, Any],
    page_structure: bool = True,
) -> Mapping[str, Any]:
    """One attempt for one small action. No schema-repair or source regeneration."""
    assert_atomic_model_schema(schema, surface=f"first-pass Java {name}")
    properties = schema.get("properties")
    if not isinstance(properties, Mapping) or not properties:
        raise ValueError("JAVA_DATA_PAGE_REQUIRES_DECLARED_FIELDS")
    fixed = deterministic_page(properties)
    if fixed is not None:
        return _validate_native_arguments(fixed, schema)
    if page_structure and accepts_whole_page(properties):
        result = parse_whole_page(_one_structured_action, router, messages, name, schema)
        if result is not None:
            return result
    # Legacy paging remains a transport fallback for genuinely oversized
    # declarations; it is not the normal authoring protocol.
    if page_structure and len(properties) > 1:
        from .progressive_builds import progressive_builds_enabled
        def scalar_property(child):
            return (isinstance(child, Mapping)
                    and (child.get("type") in {"string", "integer", "number", "boolean"}
                         or "const" in child))

        scalar_group_size = 4
        grouped = progressive_builds_enabled()
        if grouped and not (len(properties) <= scalar_group_size
                            and all(scalar_property(child) for child in properties.values())):
            # A nested Java declaration has multiple tiny scalar attributes.
            # Calling the 9B coder once per boolean/name/type causes excessive
            # prompt replay. Fill a few bounded scalar slots per closed page;
            # keep arrays and nested objects as independently bounded pages.
            merged: dict[str, Any] = {}
            scalar_page: dict[str, Any] = {}

            def flush_scalars() -> None:
                if not scalar_page:
                    return
                fields = dict(scalar_page)
                scalar_page.clear()
                page = {"type": "object", "properties": fields,
                        "required": list(fields), "additionalProperties": False}
                result = _one_structured_action(
                    router, [*messages, {"role": "user", "content": json.dumps(
                        {"current_fields": list(fields), "completed_plan_fields": merged},
                        ensure_ascii=False)}],
                    name=name + "_scalar_" + "_".join(fields),
                    schema=page, page_structure=False,
                )
                merged.update(result)

            for field, child in properties.items():
                if scalar_property(child):
                    if len(scalar_page) == scalar_group_size:
                        flush_scalars()
                    scalar_page[field] = child
                    continue
                flush_scalars()
                page = {"type": "object", "properties": {field: child},
                        "required": [field], "additionalProperties": False}
                merged.update(_one_structured_action(
                    router, [*messages, {"role": "user", "content": json.dumps(
                        {"current_field": field, "completed_plan_fields": merged},
                        ensure_ascii=False)}],
                    name=f"{name}_{field}", schema=page,
                ))
            flush_scalars()
            return _validate_native_arguments(merged, schema)
        merged: dict[str, Any] = {}
        for field, child in properties.items():
            page = {"type": "object", "properties": {field: child},
                    "required": [field], "additionalProperties": False}
            merged.update(_one_structured_action(
                router, [*messages, {"role": "user", "content": json.dumps(
                    {"current_field": field, "completed_plan_fields": merged},
                    ensure_ascii=False)}], name=f"{name}_{field}", schema=page,
            ))
        return _validate_native_arguments(merged, schema)

    field, child = next(iter(properties.items()))
    if page_structure and child.get("type") == "object":
        value = _one_structured_action(
            router, messages, name=f"{name}_{field}", schema=child,
        )
        return _validate_native_arguments({field: value}, schema)
    if page_structure and child.get("type") == "array":
        maximum = child.get("maxItems")
        minimum = int(child.get("minItems", 0))
        cardinality = {"type": "integer", "minimum": minimum}
        if maximum is not None:
            cardinality["maximum"] = int(maximum)
            if int(maximum) - minimum <= 256:
                cardinality["enum"] = list(range(minimum, int(maximum) + 1))
        count_schema = {"type": "object", "properties": {"count": cardinality},
            "required": ["count"], "additionalProperties": False}
        count = (minimum if minimum == maximum else _one_structured_action(
            router, [*messages, {"role": "user", "content":
                f"Choose the number of necessary {field} entries; include all requirements."}],
            name=f"{name}_count", schema=count_schema,
        )["count"])
        values: list[Any] = []
        for index in range(count):
            page_schema = {"type": "object", "properties": {"value": child["items"]},
                           "required": ["value"], "additionalProperties": False}
            item = _one_structured_action(
                router, [*messages, {"role": "user", "content": json.dumps({
                    "field": field, "index": index, "count": count,
                    "previous_entries": values,
                    "instruction": "Return the next necessary entry without duplicates."},
                    ensure_ascii=False)}], name=f"{name}_{index + 1}", schema=page_schema,
            )
            values.append(item["value"])
        return _validate_native_arguments({field: values}, schema)

    response = router.generate_structured_data(
        "coder", java_data_messages(messages, name), data_name=name,
        parameters=dict(schema),
    )
    if not isinstance(response, Mapping):
        raise ValueError(f"JAVA_FIRST_PASS_ACTION_MISSING: {name}")
    return _validate_native_arguments(response, schema)


def _java_identity(spec: Mapping[str, Any]) -> tuple[str, str] | None:
    """Infer only the declared compilation-unit identity, never a guessed API."""
    if str(spec.get("language", "")).casefold() != "java":
        return None
    if spec.get("java_prefix") or spec.get("java_suffix"):
        # Fragment/anchor contracts do not own their surrounding Java class.
        return None
    path = str(spec.get("target_path") or "").replace("\\", "/")
    source_root = next(
        (prefix for prefix in ("src/main/java/", "src/client/java/")
         if path.startswith(prefix)), None,
    )
    if source_root is None or not path.endswith(".java"):
        return None
    relative = PurePosixPath(path[len(source_root):])
    inferred_class = relative.stem
    inferred_package = ".".join(relative.parts[:-1])
    bindings = spec.get("bindings") or {}
    if not isinstance(bindings, Mapping):
        return None
    class_name = str(bindings.get("class_name") or inferred_class)
    package_name = str(bindings.get("package_name") or inferred_package)
    identifier = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
    if not identifier.fullmatch(class_name) or not package_name or any(
        not identifier.fullmatch(part) for part in package_name.split(".")
    ):
        return None
    if class_name != inferred_class or package_name != inferred_package:
        # Respect the actual target path rather than manufacturing a mismatched class.
        return None
    return package_name, class_name


def can_compose_first_pass_java(spec: Mapping[str, Any]) -> bool:
    return _java_identity(spec) is not None


def _owned_behavior_id(unit):
    return next((unit.get(key) for key in (
        "host_required_behavior", "host_handler_behavior", "host_condition_behavior",
        "host_effect_behavior") if unit.get(key)), None)


def _scope_host_implementation_messages(
    messages: Sequence[Mapping[str, str]],
    *,
    behavior: Mapping[str, Any] | None,
    purpose: str,
    for_body: bool = False,
    platform_record: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Keep full checked APIs, but only the behavior this member owns.

    The original whole-feature context remains authoritative for PLANNING and
    integration. Sending it unchanged to EACH per-member body generator made
    a 9B model author the entire mod inside one method, even after the host
    had chosen a single behavior. This view never mutates original messages,
    verified API evidence or workspace source.
    """
    if not behavior and not platform_record:
        return [dict(message) for message in messages]
    identifier = str((behavior or {}).get("behavior_id") or "")
    scoped = []
    for message in messages:
        item = dict(message)
        if item.get("role") != "user":
            scoped.append(item)
            continue
        try:
            payload = json.loads(item.get("content", ""))
        except (ValueError, TypeError):
            scoped.append(item)
            continue
        if not isinstance(payload, dict) or not isinstance(
            payload.get("assigned_behaviors"), list
        ) or "inspected_target_api" not in payload:
            scoped.append(item)
            continue
        payload["requirement"] = purpose
        payload["original_feature_goal"] = purpose
        payload["assigned_behaviors"] = [dict(behavior)] if behavior else []
        if platform_record:
            # A large registry/asset worksheet must not be dumped into the
            # single record's tiny statement request. The full ledger remains
            # in the host checkpoint; only this record is the coding task.
            payload["source_platform_records"] = [dict(platform_record)]
            payload["implementation_requirements"] = purpose
        # Hook selection is already finished by the host. Sending alternative
        # event owners again tells the small coder to invent another registration.
        payload.pop("source_owned_inspected_hooks", None)
        if isinstance(payload.get("source_owned_producer_obligations"), list):
            payload["source_owned_producer_obligations"] = [
                dict(item) for item in payload["source_owned_producer_obligations"]
                if item.get("behavior_id") == identifier
            ]
        if for_body:
            # Retrieval emits complete inventories for each candidate owner.
            # The 17th Colab run repeated 99K characters on every tiny body
            # request, mostly constructors of unrelated JDK Location APIs.
            # Body inference needs callable evidence selected by retrieval,
            # not every other member of those owners. Full symbol records stay
            # in the authoritative host index and remain checked by javac.
            evidence = payload.get("inspected_target_api")
            if isinstance(evidence, dict):
                evidence = dict(evidence)
                from .construction_file_api_evidence import scoped_body_api_records
                evidence["class_members"] = scoped_body_api_records(evidence)
                payload["inspected_target_api"] = evidence
        order = payload.get("feature_work_order")
        if isinstance(order, dict):
            order = dict(order)
            order["behavior_ids"] = [identifier] if identifier else []
            order["intents"] = [str((behavior or {}).get("intent") or purpose)]
            order["effects"] = [str((behavior or {}).get("effects") or purpose)]
            order["state_reads"] = list((behavior or {}).get("state_reads") or [])
            order["state_writes"] = list((behavior or {}).get("state_writes") or [])
            payload["feature_work_order"] = order
        item["content"] = json.dumps(payload, ensure_ascii=False, default=str)
        scoped.append(item)
    return scoped


def compose_first_pass_java(
    router: Any,
    spec: Mapping[str, Any],
    messages: Sequence[Mapping[str, str]],
    *,
    source_context: Sequence[Any] = (),
    construction_context: Mapping[str, Any] | None = None,
    behaviors: Sequence[Mapping[str, Any]] = (),
) -> str:
    identity = _java_identity(spec)
    if identity is None:
        raise ValueError("JAVA_FIRST_PASS_REQUIRES_COMPLETE_COMPILATION_UNIT")
    package_name, class_name = identity

    host_mode = construction_context is not None
    direct_feature = direct_feature_mode(spec, construction_context)
    callback_api_index = None
    task = {
        "host_java_authoring": direct_feature,
        "package": package_name,
        "class": class_name,
        "requirement": spec.get("requirement", ""),
        "bindings": spec.get("bindings", {}),
        "prerequisite_source": source_context,
        "side": spec.get("side"),
        "target_path": spec.get("target_path"),
        "implementation_requirements": spec.get("bindings", {}).get("java_implementation_requirements", ""),
    }
    bindings = task["bindings"]
    from .source_presentation_units import required_presentation_recipient_units
    recipient_units = required_presentation_recipient_units(spec) if host_mode else []
    recipient_by_name = {unit["name"]: unit for unit in recipient_units}
    task["host_presentation_recipient_units"] = recipient_units
    if host_mode:
        if (bindings.get("request_feature_entrypoint") and not behaviors
                and not json.loads(bindings.get("source_platform_records_json") or "[]")):
            raise ValueError("JAVA_HOST_BEHAVIOR_COVERAGE_MISSING")
        contract = (construction_context or {}).get("authoring_contract") or {}
        if contract.get("canonical_leaf") and contract.get("responsibility") and not bindings.get("request_feature_entrypoint"):
            task["requirement"] = str(contract["responsibility"])
        task["assigned_behaviors"] = [dict(item) for item in behaviors]
        task["feature_work_order"] = (construction_context or {}).get("feature_work_order")
    # Use the persisted owner roles which already select Fabric entrypoints.
    # COMMON request-feature jobs and CLIENT canonical jobs have fixed loader APIs.
    if bindings.get("request_feature_entrypoint"):
        if str(spec.get("side") or "").upper() == "CLIENT":
            entrypoint_interface = "net.fabricmc.api.ClientModInitializer"
            entrypoint_method = "onInitializeClient"
        else:
            entrypoint_interface = "net.fabricmc.api.ModInitializer"
            entrypoint_method = "onInitialize"
    elif str(spec.get("side") or "").upper() == "CLIENT":
        entrypoint_interface = "net.fabricmc.api.ClientModInitializer"
        entrypoint_method = "onInitializeClient"
    else:
        entrypoint_interface = entrypoint_method = ""
    plan_schema = deepcopy(_PLAN_SCHEMA)
    if host_mode:
        # The decoder never receives an unbounded import-generation task.
        plan_schema["properties"].pop("imports")
        plan_schema["required"] = list(plan_schema["properties"])
    plain_host_header = bool(
        host_mode and (construction_context or {}).get("authoring_contract", {})
        .get("host_requirements", {}).get("java_class_header") == "plain"
    )
    direct_registrars = plan_direct_support(task, plan_schema, behaviors)
    if plain_host_header:
        # A registry holder is a plain Java owner, not an EntityType or
        # Registry implementation. Never ask a small coder to invent
        # inheritance when the canonical leaf has already fixed it.
        for field in ("superclass", "interfaces"):
            plan_schema["properties"].pop(field, None)
        plan_schema["required"] = list(plan_schema["properties"])
    if entrypoint_interface:
        # Initializer inheritance, constructor and lifecycle are already selected
        # by the source contract. Do not ask the model to select them again.
        for field in ("superclass", "interfaces"):
            plan_schema["properties"].pop(field, None)
        unit_schema = plan_schema["properties"]["units"]["items"]
        if not direct_feature:
            unit_schema["properties"].pop("name")
        unit_schema["properties"]["kind"]["enum"] = [kind for kind in MEMBER_KINDS if kind != "constructor"]
        unit_schema["required"] = list(unit_schema["properties"])
        plan_schema["properties"]["units"]["minItems"] = 0
        plan_schema["required"] = list(plan_schema["properties"])
        task["host_entrypoint"] = {"interface": entrypoint_interface, "method": entrypoint_method}
    # Keep the authoritative bindings for the host, but the model plans only
    # the work assigned to this source set, including composite asset clauses.
    from .source_platform_partitions import source_partition_prompt_rows
    model_task = dict(task)
    if bindings.get("source_platform_records_json"):
        scoped_rows = source_partition_prompt_rows(
            json.loads(bindings["source_platform_records_json"]), side=task["side"])
        model_task["source_platform_records"] = scoped_rows
        model_task["bindings"] = {**bindings, "source_platform_records_json": json.dumps(
            scoped_rows, ensure_ascii=False, separators=(",", ":"))}
    plan_messages = [
        *messages,
        {
            "role": "system",
            "content": (
                "Plan typed Java field/method/constructor/nested-type responsibilities. "
                "The host fixes every declaration from typed metadata; later complete "
                "one Java declaration from its immutable signature per request. "
                "Account for every required "
                "behavior and integration, including constructors and registration "
                "when required; never simplify the gameplay specification. "
                + ("The host resolves type imports from inspected source and JDK APIs. "
                   "Never supply an imports field, import statements or package statements. "
                   if host_mode else
                   "List Java imports as an array of fully-qualified type references, "
                   "for example ['java.util.List', 'java.util.Map']. "
                   "Do not include import keywords, semicolons or package lines. "
                   "Use 'static package.Type.member' only for a static import. ")
                + "The HOST writes the package and class header using the exact "
                f"class name {class_name}; do not generate those declarations. "
                "Provide superclass as just the optional Java type name (no "
                "'extends' keyword), and interfaces as optional comma-separated "
                "Java type names (no 'implements' keyword). Empty strings mean "
                "none. Preserve actual API inheritance/interface requirements. "
                "When host_entrypoint is present, its public constructor, interface and "
                "initialization method are already owned by the host. Plan only needed "
                "supporting members; do not plan a second lifecycle method. The host "
                + support_plan_instruction(direct_feature)
                + "Host presentation recipient classes are already allocated. "
                "Do not duplicate them; plan only other necessary supporting members. "
                + "Plan all real necessary supporting members; "
                "each planned unit is one complete declaration with one coherent "
                "responsibility. Plan the actual lifecycle and input flow together: "
                "a callback must receive its real event inputs, an initialization "
                "member registers only a needed listener, and an interaction member "
                "handles that interaction rather than polling or scanning unrelated "
                "world objects. Do not invent globally accessible receivers. "
                "No code in the plan units."
            ),
        },
        {"role": "user", "content": json.dumps(model_task, ensure_ascii=False, default=str)},
    ]
    if host_mode and bindings.get("request_feature_entrypoint") and not direct_feature:
        # The host already owns the exact behavior set and Fabric entrypoint.
        # Asking the model to also invent "optional" members caused it to
        # choose a random int field, then emit registrar calls as that FIELD'S
        # initializer (production-logs 14). These are not optional features:
        # every assigned behavior receives its own host-declared handler and
        # registration method immediately below. No pre-planning model turn.
        plan = {"units": []}
    else:
        plan = _one_structured_action(
            router,
            plan_messages,
            name="submit_java_construction_plan",
            schema=plan_schema,
        )

    imports = "" if host_mode else _assemble_java_imports(plan["imports"])
    superclass = "" if plain_host_header else str(plan.get("superclass") or "").strip()
    interfaces = (entrypoint_interface or ("" if plain_host_header
                                          else str(plan.get("interfaces") or "").strip()))
    # The model never authors identity, scope, or outer braces. It supplies only
    # optional Java type references used in a deterministic host-owned header.
    # Reject executable fragments, not legitimate inheritance relationships.
    for type_clause in (superclass, interfaces):
        if any(marker in type_clause for marker in ("{", "}", ";", chr(10), chr(13), "/*", "//")):
            raise ValueError("JAVA_FIRST_PASS_TYPE_REFERENCE_INVALID")
    declaration = (
        f"public {'final ' if entrypoint_interface else ''}class {class_name}"
        + (f" extends {superclass}" if superclass else "")
        + (f" implements {interfaces}" if interfaces else "")
        + " {"
    )
    # Real Fabric listener interfaces supply the callback ABI. The model
    # selects only the matching verified trigger; Java parameters and the
    # method-reference registration are host-authored, not guessed locals.
    bound_events = {}
    event_candidates = []
    pending_custom_source_sites = []
    pending_ui_source_plans = []
    timer_plans = {}
    runtime_source_planner = None
    runtime_bindings = json.loads(bindings.get("runtime_state_bindings_json") or "{}")
    bridge_exports = {}
    for bridge in json.loads(bindings.get("source_completion_bridge_exports_json") or "[]"):
        bridge_exports.setdefault(str(bridge["behavior"]["behavior_id"]), []).append(bridge)
    # State identity is part of the selected callback ABI, not a late
    # "writeState" repair. One contract is consumed by hook selection and by
    # the final effect compiler. Global state needs no callback identity.
    from .host_callback_state_context import (
        callback_state_owner_conflicts, require_callback_state_owner_contract,
        require_callback_state_write_accessors,
        state_owners as read_state_owners,
    )
    canonical_state_owners = read_state_owners(json.loads(
        bindings.get("shared_state_contract_json") or "{}"))
    scoped_state_names = {
        name for behavior in behaviors
        for name in (*behavior.get("state_reads", ()), *behavior.get("state_writes", ()))
        if canonical_state_owners.get(name) not in (None, "server", "global", "system")
    }
    state_identity_api = None
    if host_mode and scoped_state_names:
        from .construction_file_api_evidence import FileAPIEvidence
        state_identity_api = FileAPIEvidence(
            (construction_context or {}).get("symbols") or {},
            target_path=str(spec["target_path"]),
            owner=package_name + "." + class_name,
        )

    def callback_contract_check(event, behavior):
        bridges = bridge_exports.get(str(behavior["behavior_id"]), ())
        if bridges:
            from .source_behavior_completion import bridge_argument
            from .construction_file_api_evidence import FileAPIEvidence
            bridge_api = state_identity_api or FileAPIEvidence(
                (construction_context or {}).get("symbols") or {},
                target_path=str(spec["target_path"]), owner=package_name + "." + class_name)
            if any(bridge_argument(bridge, event, bridge_api) is None for bridge in bridges):
                return False
        # Both owner identity and changing-value producer must hold on one callback ABI.
        if (state_identity_api is not None and callback_state_owner_conflicts(
                event, behavior, canonical_state_owners, state_identity_api)):
            return False
        # Source-owned work deliberately separates the occurrence callback
        # from independently materialized runtime-value producers. Requiring
        # every getter on the callback BEFORE it is selected discards valid
        # occurrence hooks and makes the custom-event fallback search
        # unrelated source sites. The pending producer graph is still
        # enforced by partition_callback_runtime_reads and
        # require_selected_callback_runtime_producers below.
        if source_work_graph is not None:
            return True
        from .source_runtime_values import required_live_runtime_reads
        from .host_rule_source_plan import RuntimeSourcePlanner

        live_reads = required_live_runtime_reads(behavior, runtime_bindings)
        if not live_reads:
            return True
        nonlocal runtime_source_planner
        if runtime_source_planner is None:
            runtime_source_planner = RuntimeSourcePlanner(
                (construction_context or {}).get("symbols") or {})
        parameters = event.get("parameters") or ()
        return all(runtime_source_planner.plans(name, parameters) for name in live_reads)
    # Source-owned features must supply their own real execution producer.
    # The restricted rule path above is allowed to bind only inspected hooks
    # whose observation contract is already proven. Reusing the same hook
    # picker here produced JAVA_HOST_BEHAVIOR_EVENT_UNBOUND even after the
    # feature was deliberately routed away from it.
    source_owned = bool(host_mode and (construction_context or {}).get("host_source_owned"))
    source_work_graph = ((construction_context or {}).get("source_owned_work_graph")
                         if source_owned else None)
    if (source_work_graph is not None
            and not isinstance((construction_context or {}).get("incremental_state"), dict)):
        # A source-owned graph MUST have an external mutable owner for its
        # producer manifest and the original graph evidence. Reject before
        # hook selection or model calls; a temporary fallback would silently
        # discard work obligations during resume/repair.
        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_MANIFEST_OWNER_REQUIRED")
    if host_mode and bindings.get("request_feature_entrypoint") and not direct_feature:
        from .host_fabric_callback_abi import callback_interfaces
        from .source_ui_callback_authoring import source_owned_runtime_work

        symbol_index = (construction_context or {}).get("symbols") or {}
        event_candidates = callback_interfaces(symbol_index, side=str(spec.get("side") or "COMMON"))
        declared_ui, additional_ui = source_owned_runtime_work(bindings, behaviors, package_name, construction_context, callback_contract_check)
        site_bindings = (construction_context or {}).get("source_site_bindings") or {}
        if not isinstance(site_bindings, Mapping):
            raise ValueError("JAVA_SOURCE_SITE_BINDINGS_INVALID")
        if (symbol_index and not event_candidates and not source_owned
                and not all(row["behavior_id"] in declared_ui for row in behaviors)):
            # The rule-only route cannot invent a custom owner. Source-owned
            # mode below searches exact inspected source sites instead.
            raise ValueError("JAVA_HOST_FABRIC_EVENT_ABI_UNAVAILABLE")
        if source_owned:
            from .host_timed_block_operation import plan_timed_operations, timed_callback
            timer_plans = plan_timed_operations(router, behaviors, construction_context,
                side=str(spec.get("side") or "COMMON").upper())
        if event_candidates or source_owned or declared_ui:
            from .host_behavior_event_binding import select_behavior_callback
            for behavior in behaviors:
                behavior_id = str(behavior["behavior_id"])
                if behavior_id in timer_plans:
                    event = timed_callback(timer_plans[behavior_id])
                    if not callback_contract_check(event, behavior):
                        raise ValueError("TIMED_OPERATION_CALLBACK_OWNER_MISMATCH: " + behavior_id)
                    bound_events[behavior_id] = event
                    if source_work_graph is not None:
                        from .feature_source_work_graph import bind_planned_ui_occurrence
                        source_work_graph = bind_planned_ui_occurrence(source_work_graph, behavior_id, {
                            "callback": event, "files": event["producer_source_paths"]})
                    continue
                if behavior_id in declared_ui:
                    bound_events[behavior_id] = declared_ui[behavior_id]
                    if source_work_graph is not None:
                        from .feature_source_work_graph import bind_planned_ui_occurrence
                        owner_path = declared_ui[behavior_id]["event_owner"].replace(".", "/") + ".java"
                        source_work_graph = bind_planned_ui_occurrence(source_work_graph, behavior_id, {
                            "files": ("src/main/java/" + owner_path,), "callback": declared_ui[behavior_id],
                        })
                    continue
                if not source_owned:
                    bound_events[behavior_id] = select_behavior_callback(
                        router, behavior, [event for event in event_candidates
                                           if callback_contract_check(event, behavior)])
                    continue
                from .source_owned_hook import choose_source_hook, SourceHookUnavailable
                # A verified Fabric callback alone cannot provide a missing
                # world/UI observation. When the immutable work graph requires
                # a producer BEFORE the callback, first bind the real materialized
                # source method. Otherwise the picker selects an unrelated
                # tick/player event and the coder invents an API to compensate.
                from .feature_source_work_graph import requires_original_occurrence_site
                requires_original_producer = bool(
                    source_work_graph is not None
                    and requires_original_occurrence_site(
                        source_work_graph, behavior_id)
                )
                # The host owns an explicitly requested player interaction.
                # Do this before asking MiMo which generic Fabric hook to use.
                source_ref = (behavior.get("source_site_ref")
                              or site_bindings.get(behavior_id))
                from .source_occurrence_integrity import occurrence_family
                from .host_action_occurrence import has_host_occurrence
                host_occurrence = has_host_occurrence(
                    behavior, symbols=symbol_index, context=construction_context,
                    bindings=bindings, side=str(spec.get("side") or "COMMON").upper())
                if event_candidates and not requires_original_producer and not source_ref and not host_occurrence:
                    try:
                        from .source_owned_hook import _event_candidates_for_occurrence
                        from .source_runtime_values import required_live_runtime_reads
                        relevant = _event_candidates_for_occurrence(behavior, event_candidates)
                        compatible = relevant
                        live_reads = required_live_runtime_reads(behavior, runtime_bindings)
                        if relevant and live_reads and source_work_graph is None:
                            from .host_rule_source_plan import RuntimeSourcePlanner, bind_runtime_sources
                            if runtime_source_planner is None:
                                runtime_source_planner = RuntimeSourcePlanner(symbol_index)
                            # Fail with the missing inspected DATA producer. Do not
                            # reinterpret that as a missing occurrence hook and
                            # search unrelated Java sites. Source-only settings
                            # remain valid through their separate authored path.
                            live_requirement = {**behavior, "runtime_state_reads": live_reads}
                            compatible, _ = bind_runtime_sources(
                                live_requirement, runtime_bindings, runtime_source_planner, relevant)
                        # State/time predicates are sampled conditions, not
                        # custom method occurrences. The ordinary hook picker
                        # only offers a short ABI list and can correctly refuse
                        # it even while an inspected level/server tick exists.
                        # Before searching for an *existing* authored method,
                        # select a real sampled event from the same verified
                        # ABI and preserve its native receiver/identity.
                        # All live data producers remain separate work tasks.
                        selected_event = None
                        if (source_work_graph is not None
                                and not behavior.get("event_binding")
                                and occurrence_family(behavior) is None
                                and behavior.get("runtime_state_reads")):
                            from .host_action_occurrence import select_original_player_action
                            if select_original_player_action(behavior) is None:
                                from .host_rule_observation import (
                                    inspected_state_ticks, select_source_observation,
                                )
                                owner_compatible = [
                                    e for e in compatible
                                    if callback_contract_check(e, behavior)
                                ]
                                if inspected_state_ticks(owner_compatible):
                                    observation = select_source_observation(
                                        router, behavior, owner_compatible)
                                    if observation.get("event") is not None:
                                        selected_event = observation["event"]
                                    elif observation.get("mode") == "source_required":
                                        # This classification explicitly found
                                        # no valid native observation. Do not
                                        # ask a second picker to override the
                                        # refusal with an unrelated callback.
                                        raise SourceHookUnavailable(
                                            behavior_id,
                                            reason="custom_runtime_hook_needed",
                                            inspected=len(owner_compatible),
                                        )
                        if selected_event is None:
                            selected_event = choose_source_hook(
                                router, behavior, compatible,
                                contract_check=lambda event, row=behavior:
                                    callback_contract_check(event, row))
                        from .source_occurrence_integrity import reject_ui_occurrence_substitution
                        if occurrence_family(behavior) is not None:
                            reject_ui_occurrence_substitution(behavior, selected_event)
                        bound_events[behavior_id] = selected_event
                        continue
                    except SourceHookUnavailable:
                        # A user/plan-pinned inspected event is immutable.
                        # Treating its identity conflict as a reason to choose
                        # an unrelated source site would erase the original
                        # occurrence contract. Only an unbound occurrence may
                        # look for a new inspected source producer.
                        if behavior.get("event_binding"):
                            raise
                        pass
                from .host_action_occurrence import resolve_unbound_source_occurrence
                source_ref, sampled_source_site, produced = resolve_unbound_source_occurrence(
                    router, behavior, source_ref=source_ref, context=construction_context,
                    symbols=symbol_index, package=package_name,
                    bindings=bindings, side=str(spec.get("side") or "COMMON").upper(),
                    contract_check=lambda event, row=behavior: callback_contract_check(event, row),
                )
                if produced is not None:
                    from .source_occurrence_integrity import reject_ui_occurrence_substitution
                    reject_ui_occurrence_substitution(behavior, produced.get("callback"))
                    pending_ui_source_plans.append(produced)
                    bound_events[behavior_id] = produced["callback"]
                    if source_work_graph is not None:
                        from .feature_source_work_graph import bind_planned_ui_occurrence
                        source_work_graph = bind_planned_ui_occurrence(
                            source_work_graph, behavior_id, produced)
                    continue
                root = (construction_context or {}).get("project_root")
                if not root:
                    raise ValueError("JAVA_CUSTOM_SOURCE_PROJECT_ROOT_REQUIRED")
                # Plan the exact Java/Mixin ABI *without writing files*.
                # An unfinished coder response must not leave a live Mixin
                # registered in fabric.mod.json or poison the next run.
                from pathlib import Path
                from .source_owned_custom_event import plan_verified_custom_event
                manifest = Path(root) / "src/main/resources/fabric.mod.json"
                if not manifest.is_file():
                    raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_REQUIRED")
                metadata = json.loads(manifest.read_text(encoding="utf-8"))
                if not isinstance(metadata, dict) or not isinstance(metadata.get("id"), str):
                    raise ValueError("SOURCE_SITE_FABRIC_MANIFEST_INVALID")
                production_args = {
                    "project_root": root, "symbols": symbol_index,
                    "source_site_ref": str(source_ref), "behavior_id": behavior_id,
                    "package": package_name,
                    # A sampled source must observe the completed tick;
                    # the planner cannot move it to HEAD (pre-state) by
                    # supplying an unverified injection point.
                    "at": ("RETURN" if sampled_source_site else
                           str(behavior.get("source_injection_point") or "HEAD")),
                    "side": str(spec.get("side") or "COMMON").upper(),
                    "java_version": (construction_context or {}).get(
                        "target", {}).get("java_version", 25),
                }
                produced = plan_verified_custom_event(
                    symbols=symbol_index, source_site_ref=str(source_ref),
                    behavior_id=behavior_id, package=package_name,
                    mod_id=metadata["id"], at=production_args["at"],
                    side=production_args["side"],
                    java_version=production_args["java_version"],
                )
                # The custom-event planner derives timing provenance from
                # the inspected method itself, including on checkpoint replay.
                pending_custom_source_sites.append(production_args)
                bound_events[behavior_id] = produced["callback"]
                if source_work_graph is not None:
                    # Keep newly materialized events separate from the
                    # pre-existing Fabric callback inventory.
                    source_work_graph = deepcopy(source_work_graph)
                    for row in source_work_graph["tasks"]:
                        if row.get("behavior_id") != behavior_id:
                            continue
                        if row.get("kind") == "custom_event_source":
                            row["status"] = "materialized"
                            row["evidence"]["source_site_ref"] = str(source_ref)
                            row["evidence"]["source_descriptor"] = produced["source_descriptor"]
                            row["evidence"]["materialized_paths"] = sorted(produced["files"])
                            row["evidence"]["runtime_verified"] = False
                        elif row.get("kind") == "occurrence_hook":
                            row["evidence"].setdefault(
                                "materialized_custom_event_ids", []
                            ).append(produced["callback"]["event_id"])
                            row["evidence"]["source_site_ref"] = str(source_ref)
    # Every supplementary UI action belongs to the graph before producer preflight.
    if host_mode and bindings.get("request_feature_entrypoint") and not direct_feature:
        ui_events = {row["behavior_id"]: declared_ui[row["behavior_id"]] for row in additional_ui}
        if source_work_graph is not None and additional_ui:
            from .feature_source_work_graph import extend_planned_ui_work
            source_work_graph = extend_planned_ui_work(
                source_work_graph, additional_ui, ui_events)
        behaviors = [*behaviors, *additional_ui]
        bound_events.update(ui_events)
    if source_work_graph is not None:
        from .feature_source_work_graph import bind_selected_hooks
        source_work_graph = bind_selected_hooks(source_work_graph, bound_events)

    # Validate all selected callbacks, including explicit/custom/UI paths.
    # A strict source contract must be established before runtime producers,
    # declaration metadata, and expensive model-authored Java bodies are built.
    if host_mode and state_identity_api is None and any(
        canonical_state_owners.get(name) not in (None, "server", "global", "system")
        for behavior in behaviors
        for name in (*behavior.get("state_reads", ()), *behavior.get("state_writes", ()))
    ):
        from .construction_file_api_evidence import FileAPIEvidence
        state_identity_api = FileAPIEvidence(
            (construction_context or {}).get("symbols") or {},
            target_path=str(spec["target_path"]),
            owner=package_name + "." + class_name,
        )
    if state_identity_api is not None:
        for behavior in behaviors:
            chosen = bound_events.get(str(behavior["behavior_id"]))
            if chosen is not None:
                require_callback_state_owner_contract(
                    chosen, behavior, canonical_state_owners, state_identity_api)
    state_access_contracts = (construction_context or {}).get("host_state_access")
    if host_mode and state_access_contracts:
        for behavior in behaviors:
            chosen = bound_events.get(str(behavior["behavior_id"]))
            if chosen is not None and behavior.get("state_writes"):
                if state_identity_api is None:
                    from .construction_file_api_evidence import FileAPIEvidence
                    state_identity_api = FileAPIEvidence(
                        (construction_context or {}).get("symbols") or {},
                        target_path=str(spec["target_path"]),
                        owner=package_name + "." + class_name,
                    )
                require_callback_state_write_accessors(
                    chosen, behavior, canonical_state_owners,
                    state_identity_api, state_access_contracts)
    from .placed_instance_dispatch import resolve_placed_receipts
    from .host_timed_block_operation import materialized_timer_owners
    from .placed_instance_plan import BINDING as PLACED_BINDING
    placed_plans = (resolve_placed_receipts(bindings, behaviors,
        materialized_timer_owners(construction_context or {}), state_access_contracts or ())
        if bindings.get(PLACED_BINDING) else {})
    from .native_inventory_plan import resolve_inventory_bindings
    inventory_plans = resolve_inventory_bindings(bindings, behaviors, state_access_contracts or ())
    for bid in placed_plans.keys() & inventory_plans.keys():
        if (inventory_plans[bid].get("player_effects")
                and (placed_plans[bid]["mode"] in {"create", "remove"}
                     or placed_plans[bid].get("restore_substrate"))):
            raise ValueError("NATIVE_CONVERSION_WORLD_PLAYER_PARTICIPANT_REQUIRED: " + bid)
        placed_plans[bid]["inventory"] = inventory_plans[bid]
    if (placed_plans.keys() | inventory_plans.keys()) - bound_events.keys():
        raise ValueError("HOST_TRANSACTION_CALLBACK_SOURCE_REQUIRED")
    runtime_producer_preflight = None
    if source_work_graph is not None and not direct_feature:
        # The selected occurrence ABI and verified state-access owner are
        # available now. Collect and execute every missing source producer
        # BEFORE declaring any Java consumer method. Never let each consumer
        # invent an independent source while its siblings are unknown.
        from .runtime_producer_preflight import preflight_source_runtime_producers
        from .host_rule_source_plan import RuntimeSourcePlanner
        if runtime_source_planner is None:
            runtime_source_planner = RuntimeSourcePlanner(symbol_index)
        source_records = json.loads(
            bindings.get("source_platform_records_json") or "[]")
        owned_records = json.loads(
            bindings.get("owned_runtime_records_json") or "[]")
        source_work_graph, runtime_producer_preflight = (
            preflight_source_runtime_producers(
                router, behaviors=behaviors, selected_events=bound_events,
                symbols=symbol_index, runtime_bindings=runtime_bindings,
                source_records=[*source_records, *owned_records],
                materialized_prerequisite_api=(
                    (construction_context or {}).get(
                        "host_verified_prerequisite_api") or ()),
                verified_state_access=state_access_contracts or (),
                inspected_planner=runtime_source_planner,
                source_work_graph=source_work_graph,
                incremental_state=(construction_context or {})[
                    "incremental_state"],
                checkpoint_path=str((construction_context or {}).get(
                    "source_producer_checkpoint_path") or ""),
                checkpoint_identity=str((construction_context or {}).get(
                    "source_producer_checkpoint_identity") or ""),
            )
        )
    units = [dict(unit) for unit in recipient_units]
    callback_values = {}
    value_producers = {}
    registry_collection_writes = json.loads(bindings.get("registry_collection_writes_json") or "{}")
    clock_histories = {}
    value_histories = {}
    bound_cycle_time_by_behavior = {}
    for index, item in enumerate(plan["units"], 1):
        unit = dict(item)
        if entrypoint_interface and not direct_feature:
            # These helpers have no preexisting public API. Select their names
            # before inference, outside the reserved entrypoint namespace.
            unit["name"] = ("MmmMember" if unit["kind"] in {"class", "record", "enum"} else "mmmMember") + str(index)
        elif unit["kind"] == "constructor":
            unit["name"] = class_name
        units.append(unit)
    if host_mode and bindings.get("request_feature_entrypoint"):
        if not behaviors and not json.loads(bindings.get("source_platform_records_json") or "[]"):
            raise ValueError("JAVA_HOST_BEHAVIOR_COVERAGE_MISSING")
        seen_behaviors: set[str] = set()
        for row in behaviors:
            behavior_id = str(row.get("behavior_id") or "").strip()
            if not behavior_id or behavior_id in seen_behaviors or not row.get("intent"):
                raise ValueError("JAVA_HOST_BEHAVIOR_INVALID")
            seen_behaviors.add(behavior_id)
            registrar = behavior_registrar_name(behavior_id)
            if direct_feature:
                # New gameplay is source work. Let the coder implement its
                # real activation/interaction using the target APIs and the
                # helper declarations planned above, without first requiring
                # an existing custom method, semantic hook or proof ledger.
                units.append(direct_registrars[registrar])
                continue
            # The registrar installs the verified trigger and is NOT the owner
            # of all gameplay state, UI, economy and effects. Previously a
            # single no-argument registrar was asked to implement the entire
            # feature, causing the model to emit class-level fields as method
            # statements until it exhausted its output context.
            handler = "handleBehavior" + hashlib.sha256(
                behavior_id.encode("utf-8")).hexdigest()[:20]
            event = bound_events.get(behavior_id)
            dispatch = {}
            if event:
                condition = "matchesBehavior" + hashlib.sha256(behavior_id.encode()).hexdigest()[:20]
                effect = "applyBehavior" + hashlib.sha256(behavior_id.encode()).hexdigest()[:20]
                # Edge suppression is derived from an explicit typed source
                # contract, never a guessed natural-language trigger.
                runtime_inputs = []
                value_slots = []
                if row.get("runtime_state_reads"):
                    from .host_rule_source_plan import RuntimeSourcePlanner
                    from .host_source_callback_values import (
                        compile_callback_values,
                    )
                    if runtime_source_planner is None:
                        runtime_source_planner = RuntimeSourcePlanner(symbol_index)
                    observed_behavior = row
                    if source_work_graph is not None:
                        # The preflight already bound the exact selected
                        # receiver ABI and exhaustively classified its inputs.
                        # Repeating the expensive 872k-symbol source search in
                        # each Java consumer would allow classification drift
                        # and duplicate a large production cost.
                        if runtime_producer_preflight is None:
                            raise ValueError("SOURCE_PREFLIGHT_REQUIRED_BEFORE_CONSUMER")
                        available = runtime_producer_preflight[
                            "available_reads"][behavior_id]
                        missing = [
                            name for name in dict.fromkeys(
                                row.get("runtime_state_reads") or ())
                            if name not in set(available)
                        ]
                        if set(missing) != set(
                            runtime_producer_preflight["plans"][
                                behavior_id].keys()
                        ):
                            raise ValueError(
                                "SOURCE_PREFLIGHT_MISSING_READ_CONTRACT_DRIFT"
                            )
                        if missing:
                            from .feature_source_work_graph import (
                                require_selected_callback_runtime_producers,
                                require_runtime_observers,
                            )
                            from .source_runtime_values import (
                                runtime_value_local,
                            )
                            failures = [{"name": name, "reason": "no_inspected_semantic_source"}
                                        for name in missing]
                            # A missing accessor for an explicitly owned
                            # runtime value is not permission to fabricate
                            # static data. Enforce the upstream state contract.
                            # A missing native source is real SOURCE WORK, not
                            # a reason to abort before the checked producer
                            # materializer runs. The downstream source planner
                            # requires an actual inspected receiver for live
                            # values and forbids replacing them with constants.
                            # Immutable authored data has its own typed path.
                            source_work_graph = require_selected_callback_runtime_producers(
                                source_work_graph, behavior_id, missing,
                            )
                            planned_slots = require_runtime_observers(source_work_graph, row, failures)
                            source_records = json.loads(
                                bindings.get("source_platform_records_json") or "[]")
                            owned_records = json.loads(
                                bindings.get("owned_runtime_records_json") or "[]")
                            for slot in planned_slots:
                                name = slot["source_name"]
                                from .runtime_producer_preflight import (
                                    require_preflight_source,
                                )
                                producer = require_preflight_source(
                                    runtime_producer_preflight, behavior_id, name,
                                )
                                value_slots.append({
                                    **slot, "plan": producer, "behavior_id": behavior_id,
                                    "local_name": runtime_value_local(behavior_id, name),
                                })
                            # The independent game-clock dependency was
                            # inspected and materialized during preflight, not
                            # discovered after consumer authoring begins.
                            from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
                            if any(
                                entry["plan"].get("source_contract") ==
                                CLOCK_SCHEDULE_CONTRACT for entry in value_slots
                            ):
                                clock_name = "__mmmSampledClock"
                                clock = runtime_producer_preflight[
                                    "derived_clock_plans"].get(behavior_id)
                                if not isinstance(clock, Mapping):
                                    raise ValueError(
                                        "SOURCE_PREFLIGHT_CYCLIC_CLOCK_NOT_MATERIALIZED"
                                    )
                                from .source_runtime_values import (
                                    runtime_value_method,
                                )
                                if (clock.get("java_type") != "long"
                                        or clock.get("name") != runtime_value_method(
                                            behavior_id, clock_name)):
                                    raise ValueError("SOURCE_PREFLIGHT_CLOCK_ABI_DRIFT")
                                clock_job = next((
                                    job for job in runtime_producer_preflight[
                                        "graph"]["derived_clock_jobs"]
                                    if job.get("consumer_behavior_id") == behavior_id
                                    and job.get("source_name") == clock_name
                                ), None)
                                if clock_job is None:
                                    raise ValueError("SOURCE_PREFLIGHT_CLOCK_EDGE_MISSING")
                                clock_slot = {
                                    "source_name": clock_name,
                                    "behavior_id": behavior_id,
                                    "task_id": clock_job["producer_task_id"],
                                    "local_name": runtime_value_local(
                                        behavior_id, clock_name),
                                    "plan": dict(clock),
                                    "derived_runtime_dependency": True,
                                    "sampled_clock_for": [
                                        entry["source_name"]
                                        for entry in value_slots
                                        if entry["plan"].get("source_contract")
                                        == CLOCK_SCHEDULE_CONTRACT
                                    ],
                                }
                                value_slots.append(clock_slot)
                        observed_behavior = {**row, "runtime_state_reads": available}
                    if observed_behavior.get("runtime_state_reads"):
                        compiled = compile_callback_values(
                            router, runtime_source_planner, event, observed_behavior,
                            callback_parameter_metadata(event), runtime_bindings,
                            owner=package_name + "." + class_name, path=task["target_path"],
                        )
                        callback_values[behavior_id] = compiled
                        runtime_inputs = list(compiled[2])
                if source_work_graph is not None:
                    # The immutable source duty exists independently of the
                    # Java methods. Preserve it through repair/restart so
                    # deleting both a producer and its call cannot pass javac.
                    state = (construction_context or {}).get("incremental_state")
                    if not isinstance(state, dict):
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_MANIFEST_OWNER_REQUIRED")
                    manifest = state.setdefault("required_runtime_value_producers", {})
                    required_names = sorted(
                        slot["source_name"] for slot in value_slots
                        if not slot.get("derived_runtime_dependency"))
                    if (behavior_id in manifest
                            and manifest[behavior_id] != required_names):
                        raise ValueError("SOURCE_RUNTIME_VALUE_WORK_MANIFEST_DRIFT")
                    if value_slots:
                        plans = state.setdefault("runtime_value_producer_plans", {})
                        current_plans = {
                            slot["source_name"]: dict(slot["plan"])
                            for slot in value_slots
                            if not slot.get("derived_runtime_dependency")
                        }
                        # An internal clock has its own checked ABI but it is
                        # not an extra user-authored read. Preserve its plan
                        # separately for compiled-source verification/replay.
                        internal = {
                            slot["source_name"]: dict(slot["plan"])
                            for slot in value_slots
                            if slot.get("derived_runtime_dependency")
                        }
                        if internal:
                            derived_plans = state.setdefault(
                                "derived_runtime_source_plans", {})
                            if (behavior_id in derived_plans
                                    and derived_plans[behavior_id] != internal):
                                raise ValueError(
                                    "SOURCE_DERIVED_CLOCK_PLAN_DRIFT")
                            derived_plans[behavior_id] = internal
                        if behavior_id in plans and plans[behavior_id] != current_plans:
                            raise ValueError("SOURCE_RUNTIME_VALUE_WORK_PLAN_DRIFT")
                        plans[behavior_id] = current_plans
                    manifest[behavior_id] = required_names
                if value_slots:
                    value_producers[behavior_id] = tuple(value_slots)
                    for slot in value_slots:
                        producer = slot["plan"]
                        runtime_inputs.append({
                            "name": slot["local_name"],
                            "type": producer["java_type"],
                            "observation": slot["source_name"],
                            "producer_value_ref": slot["task_id"],
                            "key_types": producer.get("key_types", {}),
                            "item_types": producer.get("item_types", []),
                            **({"snapshot_kind": producer["snapshot_kind"]}
                               if producer.get("snapshot_kind") else {}),
                            **({"source_contract": producer["source_contract"]}
                               if producer.get("source_contract") else {}),
                            **({"sampled_clock_for": slot["sampled_clock_for"]}
                               if slot.get("sampled_clock_for") else {}),
                            **({"clock_dependency": producer["clock_dependency"]}
                               if producer.get("clock_dependency") else {}),
                        })
                        units.append({
                            "kind": "method", "name": producer["name"],
                            "purpose": (
                                "Produce the ACTUAL TYPED VALUE " + repr(slot["source_name"])
                                + " for the selected callback's exact gameplay "
                                "owner. This method returns data, never a boolean "
                                "existence flag or an unrelated observation."
                            ),
                            "host_value_plan": producer,
                            "verified_event_callback": event,
                        })
                from .host_tick_activation import select_sampled_activation
                projection = next((value for value in registry_collection_writes.values()
                                   if value["behavior_id"] == behavior_id), None)
                from .block_instance_day_cadence import daily_mode, require_activation_clock
                day_mode = daily_mode(row, event)
                delegated = json.loads(bindings.get("clock_behavior_delegations_json") or "{}").get(behavior_id, {})
                if delegated:
                    from .host_tick_activation import _sampled_event
                    from .sampled_value_transition import activation_options
                    if len(delegated) != 1 or not _sampled_event(event) or projection is not None:
                        raise ValueError("CLOCK_CONSUMER_ACTIVATION_CONFLICT: " + behavior_id)
                    receipt = next(iter(delegated.values()))
                    epoch = receipt["epoch_port"]
                    matches = [i for i, value in enumerate(runtime_inputs)
                               if value.get("observation") == epoch and value.get("type") == "long"]
                    if len(matches) != 1:
                        raise ValueError("CLOCK_CONSUMER_EPOCH_SOURCE_REQUIRED: " + behavior_id)
                    sampling = "guarded_value_transition_" + str(matches[0])
                    if sampling not in activation_options(event, runtime_inputs):
                        raise ValueError("CLOCK_CONSUMER_EPOCH_ABI_REQUIRED: " + behavior_id)
                elif day_mode is not None:
                    require_activation_clock(symbol_index, day_mode)
                    if projection is not None:
                        raise ValueError("BLOCK_INSTANCE_DAILY_PROJECTION_CONFLICT")
                    sampling = day_mode
                elif projection is None:
                    sampling = select_sampled_activation(router, row, event, runtime_inputs)
                else:
                    from .registry_collection_state import projection_activation
                    sampling = projection_activation(projection, event, runtime_inputs)
                from .sampled_history_compiler import bind_sampled_history
                transition = bind_sampled_history(row, event, sampling, runtime_inputs,
                                                  condition, value_histories, clock_histories)
                from .host_timed_block_operation import operation_instruction
                timer_instruction = timer_predicate = ""
                for plan in timer_plans.values():
                    if behavior_id in (plan["start"], plan["completion"]):
                        timer_instruction = operation_instruction(plan, start=behavior_id == plan["start"])
                        timer_predicate = operation_instruction(plan, start=behavior_id == plan["start"], predicate=True)
                if delegated:
                    timer_predicate += (" The host already compares the persisted absolute clock epoch. "
                                        "Test only remaining receiver-specific conditions, not time advancement.")
                    timer_instruction += (" The authoritative phase is already advanced by the save-clock "
                                          "producer. Apply only the remaining effects to this actual receiver; "
                                          "do not rewrite the phase or repeat global clock advancement.")
                units.extend([
                    {"kind": "method", "name": condition,
                     "purpose": "Test the original trigger and ALL prerequisites for the assigned effect: "
                                + str(row.get("trigger") or row["intent"])
                                + ". Assigned effect contract (read-only prerequisites only): "
                                + str(row.get("effects") or row["intent"])
                                + ". Return boolean; perform no gameplay effects or state mutations. "
                                + timer_predicate,
                     "host_condition_behavior": behavior_id, "verified_event_callback": event,
                     "host_runtime_inputs": runtime_inputs,
                     **({"host_value_transition": value_histories[behavior_id]}
                        if transition is not None else {})},
                    {"kind": "method", "name": effect,
                     "purpose": "Apply only these effects after all source observations "
                                "and the host's trigger predicate passed: "
                                + str(row.get("effects") or row["intent"])
                                + "; required runtime mutations: "
                                + ", ".join(row.get("runtime_state_writes") or ()) + ". " + timer_instruction,
                     "host_effect_behavior": behavior_id, "verified_event_callback": event,
                     "host_runtime_inputs": runtime_inputs},
                ])
                dispatch = {
                    "host_condition_method": condition,
                    "host_effect_method": effect,
                }
            units.append({
                **dispatch,
                "kind": "method", "name": handler,
                "purpose": (
                    "Implement the runtime effects for behavior "
                    + behavior_id + ": " + str(row["intent"])
                    + "; trigger=" + str(row.get("trigger") or "")
                    + "; effects=" + str(row.get("effects") or "")
                ),
                "host_handler_behavior": behavior_id,
                "verified_event_callback": bound_events.get(behavior_id),
            })
            units.append({
                "kind": "method", "name": registrar,
                "purpose": (
                    "Register the real Fabric event/callback for behavior "
                    + behavior_id + " and dispatch to the host-declared helper "
                    + handler + "; do not implement gameplay state or declare "
                    "new members in this registration method."
                ),
                "host_required_behavior": behavior_id,
                "host_behavior_handler": handler,
                "verified_event_callback": bound_events.get(behavior_id),
            })
    from .source_platform_member_units import required_source_platform_units
    # Source work is mandatory in both direct-source and host-member modes;
    # neither an LLM-chosen plan nor a repaired Java AST can drop these units.
    source_units = required_source_platform_units(spec, host_mode=host_mode)
    if source_units and bindings.get("source_cross_side_delivery_json"):
        from .source_cross_side_reads import bound_snapshot_delivery
        deliveries = json.loads(bindings["source_cross_side_delivery_json"])
        # The typed host already publishes these exact state snapshots. The
        # other atoms still own their real producer and presentation bodies.
        source_units = [unit for unit in source_units if not bound_snapshot_delivery(unit, deliveries)]
    from .source_runtime_reuse import (
        select_source_runtime_bindings, planned_runtime_binding_manifest,
    )
    reused_source_outputs = select_source_runtime_bindings(
        router, source_units, value_producers, bound_events) if host_mode else {}
    if host_mode and isinstance((construction_context or {}).get("incremental_state"), dict):
        construction_context["incremental_state"]["source_runtime_reuse_bindings"] = (
            planned_runtime_binding_manifest(source_units))
    from .source_owned_producers import (
        build_source_producer_units, source_producer_operations,
    )
    # Build the producer declarations BEFORE the one-line lifecycle links.
    # Each native/live obligation receives a host-owned type and a separately
    # compiled operation. No source span can be discharged by a guessed call
    # to an undeclared sibling. Existing checksum-bound immutable data keeps
    # its deterministic materialization path.
    source_support_units = build_source_producer_units([
        unit for unit in source_units
        if not unit.get("host_source_runtime_binding")
    ])
    # Plan topology before assigning declaration and lifecycle order. The
    # original worksheet row order is an identity, not a dependency.
    atom_catalogue = [
        atom for producer in source_support_units
        for atom in producer["host_source_producer"]["atoms"]
    ]
    for atom in atom_catalogue:
        recipients = [unit for unit in recipient_units
                      if unit["host_presentation_recipient"]["presentation_ref"] == atom["record_ref"]]
        if recipients:
            atom["presentation_recipients"] = recipients
    dependency_graph = None
    atom_api_catalogue = {}
    if host_mode and atom_catalogue:
        from .construction_file_author import source_atom_api_catalogue
        atom_api_catalogue = source_atom_api_catalogue(
            construction_context, router, atom_catalogue,
            target_path=task["target_path"], owner=package_name + "." + class_name)
        from .source_producer_abi import plan_source_dependency_graph, source_dependency_order
        dependency_graph = plan_source_dependency_graph(
            router, atom_catalogue, (construction_context or {}).get(
                "host_verified_prerequisite_api") or (),
            symbols=(construction_context or {}).get("symbols") or {},
            recovery=(construction_context or {}).get("source_generation_recovery"),
            atom_api_catalogue=atom_api_catalogue)
        atom_catalogue = source_dependency_order(atom_catalogue, dependency_graph)
        positions = {atom["atomic_ref"]: i for i, atom in enumerate(atom_catalogue)}
        for support in source_support_units:
            support["host_source_producer"]["atoms"].sort(
                key=lambda atom: positions[atom["atomic_ref"]])
        source_support_units.sort(
            key=lambda support: positions[support["host_source_producer"]["atoms"][0]["atomic_ref"]])
        # Immutable data has a deterministic initialization and no external
        # gameplay effect. Initialize it first; runtime aliases are not
        # lifecycle calls. Order native/storage links by the actual DAG.
        source_units.sort(key=lambda unit: (
            0 if source_data_candidate(unit) else 2 if unit.get("host_source_runtime_binding") else 1,
            positions.get(unit["source_platform_atomic"]["atomic_ref"], 0)))
    units.extend(source_support_units)
    units.extend(source_units)
    source_producer_methods = source_producer_operations(source_support_units)
    # Plan immutable source producers BEFORE any behavior-body generation.
    # A consumer must see a concrete reader ABI rather than inventing one.
    source_data_plans: dict[str, dict[str, Any]] = {}
    if host_mode and str(spec.get("side") or "").upper() == "COMMON":
        for unit in units:
            if not source_data_candidate(unit):
                continue
            source_data_plans[unit["name"]] = materialize_source_data(
                router, unit, original_requirement=task["requirement"])
    if source_work_graph is not None:
        state = (construction_context or {}).get("incremental_state")
        if not isinstance(state, dict):
            raise ValueError("SOURCE_RUNTIME_VALUE_WORK_MANIFEST_OWNER_REQUIRED")
        manifest = state.setdefault("required_runtime_value_producers", {})
        for behavior in behaviors:
            manifest.setdefault(behavior["behavior_id"], [])
        from .source_runtime_values import normalize_runtime_value_manifest
        state["required_runtime_value_producers"] = normalize_runtime_value_manifest(
            manifest, behaviors)
        state["runtime_value_source_work_graph"] = deepcopy(source_work_graph)
    from .source_consumer_inputs import required_storage_readers, storage_manifest
    source_declarations = {}
    planned_source_inputs = {}
    planned_storage = {}
    if dependency_graph is not None:
        from .source_producer_abi import plan_source_producers
        source_declarations = plan_source_producers(
            router, source_support_units,
            (construction_context or {}).get("host_verified_prerequisite_api") or (),
            ordered_atoms=atom_catalogue, dependency_graph=dependency_graph,
            symbols=(construction_context or {}).get("symbols") or {},
            recovery=(construction_context or {}).get("source_generation_recovery"),
            atom_api_catalogue=atom_api_catalogue)
        # Make actual upstream reader contracts available before asking the
        # declaration author to design an owner. A consumer must not learn
        # about its input ABI only after all of its fields/helpers are fixed.
        planned_storage = deepcopy(storage_manifest(source_declarations.items()))
        for atom in atom_catalogue:
            ref = atom["atomic_ref"]
            readers = required_storage_readers(source_units, planned_storage, ref)
            if readers:
                planned_source_inputs[ref] = readers
    # Structured runtime synchronization is a real callback job, not
    # model-authored registration text. Its exact SAM exists before any body.
    sync_callbacks = {}
    behavior_completions = {}
    completion_exports = set(json.loads(bindings.get("source_behavior_completion_exports_json") or "[]"))
    from .source_behavior_completion import behavior_completion_callback
    by_behavior = {str(row["behavior_id"]): row for row in behaviors}
    handled = {unit.get("host_handler_behavior") for unit in units
               if unit.get("host_condition_method") and unit.get("host_effect_method")}
    local_completions = {}
    for behavior_id, event in bound_events.items():
        if behavior_id not in handled:
            continue
        if (behavior_id not in completion_exports and event.get("provenance") in
                {"host_source_ui_action", "host_typed_ui_action"}):
            continue
        completed = behavior_completion_callback(
            by_behavior[str(behavior_id)], event, owner=package_name + "." + class_name)
        if completed is not None:
            local_completions[behavior_id] = completed
            if behavior_id in completion_exports:
                behavior_completions[behavior_id] = completed
    if dependency_graph is not None:
        from .source_sync_callback import plan_sync_callback, sync_callback_parts
        from .host_fabric_callback_abi import callback_interfaces
        sync_atoms = [atom for atom in atom_catalogue
                      if atom_api_catalogue.get(atom["atomic_ref"], {}).get("source_operation_work")]
        if sync_atoms:
            candidates = callback_interfaces(
                (construction_context or {}).get("symbols") or {}, side=task["side"])
            from .source_ui_callback_authoring import validated_source_ui_callbacks
            occurrence_rows = {row["event_id"]: {**row, "provenance": "host_source_ui_action"}
                               for row in validated_source_ui_callbacks(bindings, default_package=package_name)}
            for callback in json.loads(bindings.get("source_linked_ui_occurrences_json") or "[]"):
                occurrence_rows[callback["event_id"]] = {
                    **callback, "provenance": "host_source_ui_action",
                }
            for behavior_id, event in bound_events.items():
                if event.get("provenance") not in {"host_source_ui_action", "host_typed_ui_action"}:
                    continue
                behavior = by_behavior.get(str(behavior_id), {})
                occurrence_rows[event["event_id"]] = {
                    **event,
                    "source_requirement_id": (event.get("source_requirement_id")
                        or behavior.get("source_requirement_id") or behavior.get("requirement_id")),
                    "trigger": event.get("trigger") or behavior.get("trigger"),
                }
            # A native/custom behavior already has a real predicate/effect handler.
            # Reuse its successful completion rather than selecting the same
            # abstract occurrence independently in a synchronization job.
            for completed in local_completions.values():
                occurrence_rows[completed["event_id"]] = completed
            from .source_behavior_completion import read_completion_callback, bridge_callback
            linked_events = {}
            for bridge in json.loads(bindings.get("source_completion_bridge_imports_json") or "[]"):
                completed = bridge_callback(bridge, package_name)
                occurrence_rows[completed["event_id"]] = completed
                if bridge.get("record_ref"):
                    linked_events[bridge["record_ref"]] = completed["event_id"]
            for entry in json.loads(bindings.get("source_behavior_completion_imports_json") or "[]"):
                completed = read_completion_callback(construction_context["project_root"], entry)
                occurrence_rows[completed["event_id"]] = completed
                if entry.get("record_ref"):
                    linked_events[entry["record_ref"]] = completed["event_id"]
            for support in source_support_units:
                for atom in support["host_source_producer"]["atoms"]:
                    if atom not in sync_atoms:
                        continue
                    plan = plan_sync_callback(
                        router, atom, candidates,
                        state_contracts=(construction_context or {}).get("host_state_access") or (),
                        symbols=(construction_context or {}).get("symbols") or {},
                        target_path=task["target_path"], owner=package_name + "." + class_name,
                        state_section=json.loads(bindings.get("shared_state_contract_json") or "{}"),
                        ui_delivery=json.loads(bindings.get("source_ui_delivery_routes_json") or "{}").get(atom["record_ref"]),
                        source_occurrences=tuple(occurrence_rows.values()),
                        linked_requirement=json.loads(
                            bindings.get("source_sync_producer_links_json") or "{}").get(atom["record_ref"]),
                        linked_event_id=linked_events.get(atom["record_ref"]))
                    sync_callbacks[atom["atomic_ref"]] = plan
                    selected = plan["event"]
                    if (selected.get("provenance") == "host_behavior_success"
                            and selected["event_id"] in {
                                event["event_id"] for event in local_completions.values()}):
                        behavior_completions[selected["behavior_id"]] = selected
                    source_declarations[support["name"]]["methods"].append(sync_callback_parts(plan))
                    if plan.get("change_observation") is not None:
                        from .source_sync_change import observer_field
                        source_declarations[support["name"]]["fields"].append(observer_field(plan))
    if host_mode and construction_context is not None:
        construction_context.setdefault("incremental_state", {})[
            "source_sync_callback_plans"] = sync_callbacks
    declarations: list[tuple[dict[str, Any], dict[str, Any]]] = []
    source_metadata_inventory = None
    for index, unit in enumerate(units, 1):
        if host_mode:
            # The inspected classpath and materialized sources are already in
            # the original host message. Duplicating **task here previously
            # made a *single scalar metadata* request exceed 69K input chars,
            # distracting the 9B coder from its own kind/name contract.
            # Retain the full evidence once; only the task-specific metadata
            # is added here. No feature requirements or verified APIs are cut.
            unit_task = {
                "host_java_authoring": direct_feature,
                "target_path": task["target_path"],
                "side": task["side"],
                "class_declaration": declaration,
                "all_units": units,
                "current_unit": unit,
                "current_unit_purpose": unit["purpose"],
                "previous_declaration_metadata": declarations,
            }
            if unit.get("host_source_producer"):
                # A producer type owns ONLY its original record and attached
                # atomic spans. Do not re-supply the full feature's unrelated
                # behavior helper catalogue for every scalar metadata page.
                reference = unit["host_source_producer"]["record_ref"]
                unit_task["all_units"] = [
                    entry for entry in units
                    if entry is unit
                    or entry.get("source_platform_record_ref") == reference
                ]
                unit_task["previous_declaration_metadata"] = []
            behavior_id = _owned_behavior_id(unit)
            selected_behavior = next((
                dict(item) for item in behaviors
                if item.get("behavior_id") == behavior_id
            ), None)
            platform_record = (
                {"record_ref": unit["source_platform_record_ref"],
                 "record": unit["source_platform_record"]}
                if unit.get("source_platform_record") else (
                    {"record_ref": unit["host_source_producer"]["record_ref"],
                     "record": unit["host_source_producer"]["record"]}
                    if unit.get("host_source_producer") else None
                )
            )
            metadata_context = _scope_host_implementation_messages(
                messages, behavior=selected_behavior, purpose=unit["purpose"],
                platform_record=platform_record,
            )
            if source_work_graph is not None and behavior_id:
                from .feature_source_work_graph import member_source_work
                unit_task["source_owned_work"] = member_source_work(
                    source_work_graph, behavior_id, member_role=(
                        "register_callback" if unit.get("host_required_behavior")
                        else "test_callback_condition" if unit.get("host_condition_behavior")
                        else "implement_callback_effects"))
        else:
            unit_task = {
                **task, "imports": imports,
                "class_declaration": declaration,
                "all_units": units,
                "current_unit": unit,
                "previous_declaration_metadata": declarations,
            }
            metadata_context = list(messages)
        metadata_messages = [
            *metadata_context,
            {
                "role": "system",
                "content": (
                    "Supply only typed declaration metadata for current_unit. The host "
                    "owns its kind and exact name. Types are Java types, parameters are "
                    "type/name records, and annotations are annotation names with optional "
                    "arguments. Do not place a complete declaration or class in a scalar. "
                    "Use implementation_requirements, side and verified prerequisite APIs. "
                    "Preserve exact override names for nested API implementations. "
                    "For a nested type supply typed field/constructor/method metadata. "
                    "Implementation is requested only after every signature is available."
                ),
            },
            {"role": "user", "content": json.dumps(unit_task, ensure_ascii=False, default=str)},
        ]
        kind, member_name = unit["kind"], unit["name"]
        nested_type = kind in {"class", "record", "enum"}
        event_callback = unit.get("verified_event_callback")
        if host_mode and unit.get("host_source_runtime_binding"):
            from .source_runtime_reuse import alias_parts
            parts = alias_parts(unit["host_source_runtime_binding"])
        elif host_mode and unit.get("source_platform_record"):
            # A worksheet record has an immutable host-owned helper identity.
            # Do not spend model calls inventing method type/parameters.
            parts = {"visibility": "private", "static": False,
                     "return_type": "void", "type_parameters": "",
                     "parameters": [], "throws": [], "annotations": []}
        elif host_mode and unit.get("host_required_behavior"):
            # Lifecycle registration has no parameters, but the actual Event
            # registration will be composed from a verified SAM below.
            parts = {"visibility": "private", "static": False,
                     "return_type": "void", "type_parameters": "",
                     "parameters": [], "throws": [], "annotations": []}
        elif host_mode and (unit.get("host_value_plan") or _owned_behavior_id(unit)) and event_callback:
            # A callback's inputs/return value belong to Fabric's actual SAM.
            # Never ask a 9B model to invent 'player' or other locals in a
            # no-argument lifecycle method.
            names = [*callback_parameter_metadata(event_callback),
                     *({"type": row["type"], "name": row["name"]}
                       for row in unit.get("host_runtime_inputs", ()))]
            parts = {"visibility": "private", "static": False,
                     "return_type": (unit["host_value_plan"]["java_type"]
                                     if unit.get("host_value_plan")
                                     else "boolean" if (unit.get("host_condition_behavior")
                                                     or unit.get("host_effect_behavior"))
                                     else event_callback["return_type"]),
                     "type_parameters": ", ".join(event_callback.get("type_parameters") or []),
                     "parameters": names, "throws": list(event_callback.get("throws") or []),
                     "annotations": []}
        elif host_mode and unit.get("host_source_producer"):
            parts = source_declarations[unit["name"]]
            atoms = unit["host_source_producer"]["atoms"]
            from .source_owner_declaration_author import (
                DeclarationTypeInventory, author_source_owner_declarations,
                source_atoms_needing_authoring,
            )
            authored_atoms = source_atoms_needing_authoring(atoms, parts, dependency_graph)
            if authored_atoms:
                # Declarations are one checked transaction for an actual
                # owner. Do not use the general feature's scalar data pages:
                # they can lose the record and break a method's type/name ABI.
                if source_metadata_inventory is None:
                    source_metadata_inventory = DeclarationTypeInventory(
                        (construction_context or {}).get("symbols") or {},
                        target_path=task["target_path"],
                        owner=package_name + "." + class_name,
                        prerequisites=(construction_context or {}).get(
                            "host_verified_prerequisite_api") or (),
                        state_owners=[row["owner"] for row in (state_access_contracts or ())
                                      if row.get("owner")],
                        local_types=[class_name, *(entry["name"] for entry in units
                            if entry["kind"] in {"class", "record", "enum"})])
                parts = author_source_owner_declarations(
                    router, unit, parts, authored_atoms=authored_atoms,
                    atom_api_catalogue=atom_api_catalogue,
                    inventory=source_metadata_inventory,
                    data_name=f"submit_source_owner_auxiliaries_{index}",
                    state_plans=sync_callbacks,
                    source_inputs=planned_source_inputs,
                    original_requirement=task["requirement"],
                    recovery=(construction_context or {}).get("source_generation_recovery"))
                from .source_table_binding import bind_table_fields
                parts = bind_table_fields(parts, authored_atoms, planned_source_inputs)
        else:
            member_schema = metadata_schema(kind, member_name)
            if host_mode and unit.get("host_handler_behavior"):
                # Runtime effect handlers are commands. The host, not the 9B
                # model, decides their result type. Parameter names/types remain
                # model-authored because the verified event API determines them.
                member_schema["properties"]["return_type"] = {"const": "void"}
            from .source_owner_declaration_author import author_checked_metadata
            parts = author_checked_metadata(
                router, metadata_messages, kind=kind, member_name=member_name,
                owner=class_name, name=f"submit_java_declaration_{index}",
                schema=member_schema, page_structure=nested_type,
                author=_one_structured_action)
        parts = canonicalize_field_type_metadata(kind, member_name, parts)
        validate_declaration_metadata(kind, member_name, parts, owner=class_name)
        declarations.append((unit, parts))

    # All method/field signatures are fixed before any body is authored. Forward
    # calls therefore use actual parameter/return types rather than guessed APIs.
    signature_index: list[dict[str, str]] = []
    owner_types: dict[str, dict[str, Any]] = {
        # The rendered compilation-unit declaration includes the opening
        # brace; an ABI header is a declaration without its body delimiter.
        class_name: {"kind": "class", "name": class_name,
                     "declaration": declaration.removesuffix(" {")},
    }
    def index_declaration(kind, name, parts, owner):
        header = declaration_header(kind, name, parts)
        signature_index.append({"owner": owner, "kind": kind, "name": name,
                                "signature": header,
                                **({"purpose": parts["purpose"]} if parts.get("purpose") else {}),
                                **({"source_owner_auxiliary": True}
                                   if parts.get("host_source_auxiliary") else {})})
        if kind in {"class", "record", "enum"}:
            owner_types[name] = {"kind": kind, "name": name, "declaration": header}
            if kind == "enum":
                owner_types[name]["constants"] = deepcopy(parts["constants"])
                for constant in parts["constants"]:
                    signature_index.append({"owner": name, "kind": "enum_constant",
                                            "name": constant["name"], "signature": constant["name"]})
            elif kind == "record":
                owner_types[name]["components"] = deepcopy(parts["components"])
            for child in parts["fields"]:
                index_declaration("field", child["name"], child, name)
            for child in parts["constructors"]:
                index_declaration("constructor", name, child, name)
            for child in parts["methods"]:
                index_declaration("method", child["name"], child, name)
    for unit, parts in declarations:
        index_declaration(unit["kind"], unit["name"], parts, class_name)

    source_order = {u["source_platform_atomic"]["atomic_ref"]: i
                    for i, u in enumerate(source_units)}
    source_storage_plans = storage_manifest(
        (unit["name"], parts) for unit, parts in declarations
        if unit.get("host_source_producer"))
    if source_storage_plans != planned_storage:
        raise ValueError("SOURCE_STORAGE_DECLARATION_CONTRACT_DRIFT")

    def inputs_for(ref):
        readers = required_storage_readers(source_units, source_storage_plans, ref)
        if any(source_order[reader["atomic_ref"]] >= source_order[ref] for reader in readers):
            raise ValueError("SOURCE_STORAGE_READ_BEFORE_PRODUCTION: " + ref)
        return readers

    if host_mode and construction_context is not None:
        construction_context.setdefault("incremental_state", {})[
            "source_storage_plans"] = source_storage_plans

    finished: list[str] = []
    source_data_receipts: list[dict[str, Any]] = list(source_data_plans.values())
    typed_compiler = None

    def get_typed_compiler():
        nonlocal typed_compiler
        if typed_compiler is None:
            from .host_typed_member_author import HostTypedMemberCompiler
            checked_context = construction_context or {}
            typed_compiler = HostTypedMemberCompiler(
                checked_context.get("symbols", {}), outer_owner=package_name + "." + class_name,
                target_path=task["target_path"],
                prerequisites=checked_context.get("host_verified_prerequisite_api", ()),
                state_contracts=checked_context.get("host_state_access", ()),
                source_pages=checked_context.get("source_pages", {}),
                authoring_contract=checked_context.get("authoring_contract", {}))
        return typed_compiler

    def author_member(member_messages, *, frame, owner, action, purpose, require_effect=False):
        record = frame.get("host_single_source_record")
        if host_mode and frame.get("kind") == "method" and record and require_effect:
            # Source producers keep their exact host-owned storage/read ABI,
            # but the model can compose a complete body rather than assembling
            # erased bytecode operands one at a time.
            from .host_java_member_escalation import author_scoped_source_body
            from .source_consumer_inputs import source_input_bindings
            from .generation_source_recovery import SourceDependencyFailure
            frame = dict(frame)
            if frame.get("host_required_source_readers") and not frame.get("host_source_sync_callback"):
                frame["host_source_input_bindings"] = source_input_bindings(frame["host_required_source_readers"])
            try:
                return author_scoped_source_body(
                    router, member_messages, data_name=action + "_scoped_source_record",
                    frame=frame, require_effect=True)
            except ValueError as exc:
                raise SourceDependencyFailure("SOURCE_MEMBER_PRODUCER_UNRESOLVED",
                    atomic_ref=record, detail=str(exc)) from exc
        return get_typed_compiler().author(
            router, member_messages, data_name=action, frame=frame,
            owner=owner, purpose=purpose, declarations=signature_index,
            class_headers=owner_types, require_effect=require_effect)

    def implement(kind, name, parts, *, owner, action, purpose):
        nonlocal callback_api_index
        if kind in {"class", "record", "enum"}:
            for index, child in enumerate(parts["fields"], 1):
                implement("field", child["name"], child, owner=name, action=f"{action}_field_{index}",
                          purpose=child.get("purpose") or purpose)
            for index, child in enumerate(parts["constructors"], 1):
                implement("constructor", name, child, owner=name, action=f"{action}_constructor_{index}", purpose=purpose)
            # Complete callback/helper bodies before the producer links
            # that depend on them. Keep stable action IDs from declarations.
            indexed = list(enumerate(parts["methods"], 1))
            indexed.sort(key=lambda pair: not bool(pair[1].get("host_source_auxiliary")))
            for index, child in indexed:
                implement("method", child["name"], child, owner=name, action=f"{action}_method_{index}",
                          purpose=child.get("purpose") or purpose)
            return
        # No static initializer blocks are authored by this protocol. A final
        # field needs an expression unless an instance constructor can assign it.
        allow_uninitialized = not parts.get("final") or (
            not parts.get("static") and any(
                member["kind"] == "constructor" and member["owner"] == owner
                for member in signature_index
            )
        )
        frame = declaration_frame(kind, name, parts, allow_uninitialized=allow_uninitialized)
        recipient_unit = recipient_by_name.get(owner)
        if recipient_unit:
            frame["host_presentation_recipient"] = recipient_unit["host_presentation_recipient"]
        if host_mode and (construction_context or {}).get("host_state_access"):
            frame["host_state_access"] = construction_context["host_state_access"]
        if host_mode:
            frame["host_verified_prerequisite_api"] = list(
                (construction_context or {}).get("host_verified_prerequisite_api") or ()
            )
        host_unit = next((entry for entry in units if entry["name"] == name), {})
        unit_event = next((entry.get("verified_event_callback")
                           for entry in units if entry["name"] == name), None)
        producer_atom = source_producer_methods.get((owner, name))
        if host_mode and parts.get("host_sync_observer_field"):
            from .construction_source_repair import validate_generated_java_source
            parts["source"] = validate_generated_java_source(
                frame["prefix"] + parts["initializer"] + frame["suffix"], frame,
                frame["prefix"], frame["suffix"])
            return
        if host_mode and parts.get("host_storage_plan"):
            from .construction_source_repair import validate_generated_java_source
            source = frame["prefix"] + parts["host_storage_plan"]["initializer"] + frame["suffix"]
            parts["source"] = validate_generated_java_source(
                source, frame, frame["prefix"], frame["suffix"])
            return
        if host_mode and parts.get("host_storage_reader"):
            from .source_producer_abi import reader_expression
            from .construction_source_repair import validate_generated_java_source
            source = (frame["prefix"] + "return "
                      + reader_expression(parts["host_storage_reader"]) + ";" + frame["suffix"])
            parts["source"] = validate_generated_java_source(
                source, frame, frame["prefix"], frame["suffix"])
            return
        if host_mode and parts.get("host_source_auxiliary") and kind == "field":
            from .source_owner_declaration_author import auxiliary_collection_initializer
            initializer = auxiliary_collection_initializer(parts)
            if initializer is not None:
                from .construction_source_repair import validate_generated_java_source
                parts["source"] = validate_generated_java_source(
                    frame["prefix"] + initializer + frame["suffix"], frame,
                    frame["prefix"], frame["suffix"])
                return
        if host_mode and parts.get("host_source_auxiliary"):
            support = next(unit for unit in source_support_units if unit["name"] == owner)
            record = support["host_source_producer"]["record"]
            reference = support["host_source_producer"]["record_ref"]
            from .source_platform_member_units import source_sync_read_contracts
            scoped_names = list(dict.fromkeys(name
                for atom in support["host_source_producer"]["atoms"]
                for name in sync_callbacks.get(atom["atomic_ref"], {}).get("work", {}).get("state_names", ())))
            if any(value.get("scope") == "custom_team"
                   for atom in support["host_source_producer"]["atoms"]
                   for value in sync_callbacks.get(atom["atomic_ref"], {}).get("bound_state_reads", {}).values()):
                scoped_names.append("custom_team_id")
            scoped_reads = source_sync_read_contracts(
                record, reference, frame.get("host_state_access") or (),
                state_names=scoped_names or None)
            if scoped_names:
                frame["host_sync_state_names"] = scoped_names
            if scoped_reads is not None:
                frame["host_state_access"] = scoped_reads
            frame["host_single_source_record"] = reference
            frame["host_source_record_payload"] = dict(record)
            frame["host_source_producer_owner"] = owner
            frame["host_presentation_recipient_units"] = [
                unit for unit in recipient_units
                if unit["host_presentation_recipient"]["presentation_ref"] == reference]
            frame["host_source_auxiliary"] = True
            frame["host_inspected_source_api"] = [
                row for atom in support["host_source_producer"]["atoms"]
                for row in atom_api_catalogue.get(atom["atomic_ref"], {}).get("native_validation_api", ())]
            # Source helpers have their own fixed signatures and are not
            # effect receipts. Their implementations remain subject to the
            # same parser, state-ownership gate and full project compiler.
            from .construction_source_repair import validate_generated_java_source
            focused = _scope_host_implementation_messages(
                messages, behavior=None, purpose=purpose, for_body=True,
                platform_record={"record_ref": reference, "record": record})
            member_api = signature_index
            if kind == "field":
                # Java initializes static fields in declaration order. The
                # initializer can use prior fields, not later storage whose
                # producer has not executed. The complete ABI still exists
                # for subsequent method bodies and javac.
                owner_fields = next(parts_["fields"] for unit_, parts_ in declarations
                                    if unit_["name"] == owner)
                initialized = set()
                for child in owner_fields:
                    if child["name"] == name:
                        break
                    initialized.add(child["name"])
                member_api = [entry for entry in signature_index
                              if entry["owner"] != owner or entry["kind"] != "field"
                              or entry["name"] in initialized]
            current = {"target_path": task["target_path"], "side": task["side"],
                       "requirement": purpose, "member_role": "source_owned_auxiliary",
                       "source_platform_record": record, "source_platform_record_ref": reference,
                       "host_signature": declaration_header(kind, name, parts),
                       "declared_member_api": member_api,
                       "materialized_prerequisite_api": frame["host_verified_prerequisite_api"],
                       "response_source_frame": frame,
                       "inspected_target_api": {
                           "target_api": [row for atom in support["host_source_producer"]["atoms"]
                                          for row in atom_api_catalogue.get(atom["atomic_ref"], {}).get("target_api", ())],
                           "class_members": [row for atom in support["host_source_producer"]["atoms"]
                                             for row in atom_api_catalogue.get(atom["atomic_ref"], {}).get("class_members", ())],
                       }}
            sync_plan = parts.get("host_source_sync_callback")
            if sync_plan is not None:
                frame["host_source_sync_callback"] = True
                ref = sync_plan["atom"]["atomic_ref"]
                # Declaration metadata is deep-copied during auxiliary
                # planning. Mutate the authoritative plan, not its copy.
                sync_plan = sync_callbacks[ref]
                frame["host_state_access"] = sync_plan["state_reads"]
                frame["host_sync_state_names"] = sync_plan["work"]["state_names"]
                current["response_source_frame"] = frame
                current["declared_member_api"] = [row for row in signature_index
                                                  if not row["name"].startswith("__mmmSyncSeen")]
                # The actual consumer is the deferred callback, NOT its
                # registration method. Supply the existing graph's exact
                # readers, including producer owners declared in this file.
                frame["host_source_readers"] = inputs_for(ref)
                frame["host_required_source_readers"] = frame["host_source_readers"]
                from .source_sync_callback import materialize_sync_values
                value_sources = materialize_sync_values(
                    router, sync_plan, source_readers=frame["host_source_readers"],
                    source_atoms=atom_catalogue,
                    symbols=(construction_context or {}).get("symbols") or {},
                    source_records=[*json.loads(bindings.get("source_platform_records_json") or "[]"),
                                    *json.loads(bindings.get("owned_runtime_records_json") or "[]")],
                    prerequisite_api=frame.get("host_verified_prerequisite_api") or (),
                    original_requirement=task["requirement"], runtime_bindings=runtime_bindings,
                    runtime_plans=(runtime_producer_preflight or {}).get("plans"),
                    source_behaviors=behaviors)
                if sync_plan.get("ui_runtime_provider"):
                    from .source_ui_runtime_provider import provider_body
                    # This return value is itself the host transport's input.
                    # Do not ask the Java author to invent another transfer.
                    frame["host_state_access"] = []
                    parts["source"] = validate_generated_java_source(
                        frame["prefix"] + provider_body(sync_plan) + frame["suffix"],
                        frame, frame["prefix"], frame["suffix"])
                    return
                from .source_sync_callback import install_sync_value_frame
                value_locals = install_sync_value_frame(frame, value_sources)
                current["verified_event_callback"] = sync_plan.get("callback_event", sync_plan["event"])
                current["member_role"] = "source_sync_callback"
                current["requirement"] = sync_plan["atom"]["responsibility"]
                current["implementation_requirements"] = sync_plan["atom"]["responsibility"]
                current["source_operation_work"] = {**sync_plan["work"],
                    "event": sync_plan["event"],
                    "callback_inputs": parts["parameters"],
                    "bound_state_reads": sync_plan["bound_state_reads"],
                    "value_producers": value_locals,
                    "contract": "Implement the original trigger and transfer the live state to each original recipient. Registration is already host-owned. Use the exact bound read expressions for declared state; missing values must come from materialized source producers, never a fabricated scalar."}
                result = author_member(
                    [*focused, {"role": "user", "content": json.dumps(
                        current, ensure_ascii=False, default=str)}],
                    action=action, frame=frame, owner=owner,
                    purpose=sync_plan["atom"]["responsibility"], require_effect=True)
            else:
                from .host_java_member_escalation import author_scoped_source_body
                result = author_scoped_source_body(
                    router, [*focused, {"role": "user", "content": json.dumps(
                        current, ensure_ascii=False, default=str)}],
                    data_name=action, frame=frame, require_effect=False)
            parts["source"] = validate_generated_java_source(
                result, frame, frame["prefix"], frame["suffix"])
            return
        if host_mode and producer_atom is not None:
            if producer_atom["atomic_ref"] in sync_callbacks:
                from .source_sync_callback import sync_registration
                from .construction_source_repair import validate_generated_java_source
                body = sync_registration(owner, sync_callbacks[producer_atom["atomic_ref"]])
                parts["source"] = validate_generated_java_source(
                    frame["prefix"] + body + frame["suffix"], frame,
                    frame["prefix"], frame["suffix"])
                return
            # Author the REAL source producer within its declared owner. This
            # is independently syntax/effect/API-validated before the host
            # emits a lifecycle connection. A missing producer cannot be
            # concealed by a syntactically valid link to an invented class.
            from .source_platform_member_units import inspected_source_record_apis
            frame["host_single_source_record"] = producer_atom["atomic_ref"]
            frame["host_source_record_payload"] = dict(producer_atom["record"])
            frame["host_source_producer_owner"] = owner
            frame["host_presentation_recipient_units"] = producer_atom.get("presentation_recipients", [])
            owner_parts = next(parts for unit, parts in declarations if unit["name"] == owner)
            if owner_parts.get("host_table_binding"):
                frame["host_table_binding"] = owner_parts["host_table_binding"]
            frame["host_source_owner_fields"] = [
                child["name"] for child in owner_parts["fields"] if child.get("static")]
            frame["host_completed_owner_fields"] = [
                child["source"] for child in owner_parts["fields"] if "source" in child]
            frame["host_completed_owner_auxiliaries"] = [
                child["source"] for child in owner_parts["methods"]
                if child.get("host_source_auxiliary") and not child.get("host_source_sync_callback")
                and "source" in child]
            from .source_platform_member_units import source_sync_read_contracts
            scoped_reads = source_sync_read_contracts(
                producer_atom["record"], producer_atom["record_ref"],
                frame.get("host_state_access") or ())
            if scoped_reads is not None:
                frame["host_state_access"] = scoped_reads
            from .generation_source_recovery import source_recovery_for_atom
            previous_failure = source_recovery_for_atom(
                (construction_context or {}).get("source_generation_recovery"),
                producer_atom["atomic_ref"])
            if previous_failure is not None:
                frame["host_previous_source_failure"] = previous_failure
            frame["host_source_readers"] = inputs_for(producer_atom["atomic_ref"])
            frame["host_required_source_readers"] = frame["host_source_readers"]
            if (frame["host_required_source_readers"]
                    and not frame.get("host_source_sync_callback")):
                from .source_consumer_inputs import source_input_bindings
                frame["host_source_input_bindings"] = source_input_bindings(
                    frame["host_required_source_readers"])
            if parts.get("host_storage_write"):
                frame["host_source_storage"] = parts["host_storage_write"]
                if frame["host_required_source_readers"] and any(
                        parts["host_storage_write"].get(key) for key in ("mixed_writes", "registered_writes")):
                    raise ValueError("SOURCE_STORAGE_INCOMING_DEPENDENCY_NOT_COMPILED")
                from .source_storage_evidence import storage_plan_writes, verify_storage_prerequisite_inputs
                plan = parts["host_storage_write"]
                statements = storage_plan_writes(plan)
                if statements is not None:
                    from .source_producer_abi import verify_storage_write
                    from .construction_source_repair import validate_generated_java_source
                    verify_storage_prerequisite_inputs(
                        {plan["atomic_ref"]: {"owner": owner, "plan": plan}},
                        (construction_context or {}).get("host_verified_prerequisite_api") or ())
                    body = "\n".join(statements)
                    verify_storage_write(body, plan, owner)
                    parts["source"] = validate_generated_java_source(
                        frame["prefix"] + body + frame["suffix"], frame,
                        frame["prefix"], frame["suffix"])
                    return
            atom_evidence = atom_api_catalogue.get(producer_atom["atomic_ref"])
            if atom_evidence is None:
                atom_evidence = {
                    "target_api": inspected_source_record_apis(
                        producer_atom["record"],
                        (construction_context or {}).get("symbols") or {},
                        record_ref=producer_atom["record_ref"]),
                    "class_members": [], "typed_input_producers": [],
                }
            frame["host_inspected_source_api"] = atom_evidence.get(
                "native_validation_api", atom_evidence["target_api"])
            current = {
                "target_path": task["target_path"],
                "class": class_name,
                "requirement": producer_atom["responsibility"],
                "side": task["side"],
                "implementation_requirements": producer_atom["responsibility"],
                "member_role": "source_owned_producer",
                "source_platform_record": producer_atom["record"],
                "source_platform_record_ref": producer_atom["atomic_ref"],
                "source_platform_atomic": {
                    key: producer_atom[key] for key in
                    ("record_ref", "atomic_ref", "source_text", "responsibility")
                },
                "source_platform_producer_owner": owner,
                "host_presentation_recipients": [
                    unit for unit in recipient_units
                    if unit["host_presentation_recipient"]["presentation_ref"] == producer_atom["record_ref"]
                ],
                "source_cross_side_delivery": [
                    route for route in json.loads(bindings.get(
                        "source_cross_side_delivery_json") or "{}").values()
                    if route["record_ref"] == producer_atom["record_ref"]
                ],
                "source_storage_contract": frame.get("host_source_storage"),
                "host_signature": declaration_header(kind, name, parts),
                "declared_member_api": signature_index,
                "materialized_prerequisite_api": frame["host_verified_prerequisite_api"],
                "response_source_frame": frame,
                "inspected_target_api": atom_evidence,
                **({"source_operation_work": atom_evidence["source_operation_work"]}
                   if "source_operation_work" in atom_evidence else {}),
            }
            prompt = [{"role": "user", "content": json.dumps(
                current, ensure_ascii=False, default=str)}]
            if frame.get("host_source_storage") is not None:
                # Storage transformations have a separate, exact output-ABI
                # proof, including the writes and the approved consumer reads.
                from .host_java_member_escalation import author_scoped_source_body
                parts["source"] = author_scoped_source_body(
                    router, prompt, data_name=action, frame=frame, require_effect=True)
            else:
                from .source_owned_producers import bind_source_effect_helpers
                parts["source"] = bind_source_effect_helpers(
                    router, frame=frame, purpose=producer_atom["responsibility"],
                    declarations=signature_index, data_name=action)
                if parts["source"] is None:
                    parts["source"] = author_member(
                        prompt, action=action, frame=frame, owner=owner,
                        purpose=producer_atom["responsibility"], require_effect=True)
            return
        if host_mode and host_unit.get("host_source_runtime_binding"):
            from .source_runtime_reuse import forward_expression
            from .construction_source_repair import validate_generated_java_source
            binding = host_unit["host_source_runtime_binding"]
            target = binding["next_method"]
            expression = (forward_expression(target, parts["parameters"])
                          if target else binding["expression"])
            parts["source"] = validate_generated_java_source(
                frame["prefix"] + "return " + expression + ";" + frame["suffix"],
                frame, frame["prefix"], frame["suffix"])
            return
        if host_mode and host_unit.get("host_source_producer_link"):
            # Source connections are compiled by the host, never guessed by a
            # 9B model. The corresponding producer body is independently
            # authored above and traversed by verify_source_platform_source.
            link = host_unit["host_source_producer_link"]
            parts["source"] = (
                frame["prefix"] + link["owner"] + "." + link["method"]
                + "();" + frame["suffix"]
            )
            return
        if host_mode and unit_event and name.startswith("registerBehavior"):
            handler = next(entry["host_behavior_handler"] for entry in units
                           if entry["name"] == name)
            statement = (unit_event["event_owner"] + "."
                         + unit_event["event_field"] + ".register(this::" + handler + ");")
            preview_views = json.loads(bindings.get("source_conversion_action_views_json") or "{}")
            aid = unit_event.get("action_id")
            if aid in preview_views:
                bid = preview_views[aid]["behavior_id"]
                if (not unit_event["event_owner"].endswith(".AuthoredSourceActions")
                        or bid != host_unit.get("host_required_behavior")
                        or bid in placed_plans or bid in clock_histories or bid in value_histories
                        or any(bid in (v["start"], v["completion"]) for v in timer_plans.values())):
                    raise ValueError("ACTION_VIEW_OCCURRENCE_NOT_READ_ONLY")
                from .conversion_action_view import preview_registration
                condition = "matchesBehavior" + hashlib.sha256(bid.encode()).hexdigest()[:20]
                statement += "\n" + preview_registration(
                    unit_event, bid, condition, callback_values.get(bid),
                    value_producers.get(bid, ()))
            parts["source"] = frame["prefix"] + statement + frame["suffix"]
            return
        if host_mode and host_unit.get("host_condition_method"):
            from .host_callback_dispatch import (
                render_callback_dispatch, select_callback_results,
            )
            inputs = [param["name"] for param in parts["parameters"]]
            results = select_callback_results(
                router, unit_event, (construction_context or {}).get("symbols") or {},
                target_path=spec["target_path"],
            )
            setup = ""
            from .block_instance_day_cadence import daily_mode, render_daily_guard
            day_behavior = next((row for row in behaviors
                                 if row["behavior_id"] == host_unit["host_handler_behavior"]), None)
            placed = placed_plans.get(host_unit["host_handler_behavior"])
            inventory = inventory_plans.get(host_unit["host_handler_behavior"])
            transactional = placed or inventory
            if day_behavior is not None and daily_mode(day_behavior, unit_event) is not None:
                setup = render_daily_guard(day_behavior, unit_event, inputs)
            day_setup = setup if transactional else ""
            if transactional:
                setup = ""
                real_results = results
                results = {"unhandled": "false", "handled": "true"}
            if unit_event.get("provenance") == "host_timed_block_operation":
                operation = json.dumps(unit_event["operation"])
                setup = f"if (!{operation}.equals({inputs[4]})) return false;\n"
            compiled = callback_values.get(host_unit["host_handler_behavior"])
            if compiled:
                from .host_source_callback_values import render_callback_values
                setup += render_callback_values(
                    compiled, unhandled=" " + results["unhandled"] if results else "") + "\n"
                inputs.extend(row["name"] for row in compiled[2])
            condition, effect = host_unit["host_condition_method"], host_unit["host_effect_method"]
            callback_arguments = ", ".join(
                inputs[:len(callback_parameter_metadata(unit_event))])
            produced = value_producers.get(
                host_unit["host_handler_behavior"], ())
            from .source_runtime_values import render_runtime_value_dispatch
            source_calls, source_names = render_runtime_value_dispatch(
                produced, callback_arguments,
                unhandled=results.get("unhandled") if results else None)
            inputs.extend(source_names)
            arguments = ", ".join(inputs)
            setup = setup + "\n".join(source_calls) + ("\n" if source_calls else "")
            transition = value_histories.get(host_unit["host_handler_behavior"])
            history = clock_histories.get(host_unit["host_handler_behavior"])
            completed = behavior_completions.get(host_unit["host_handler_behavior"])
            after_success = ""
            if completed is not None:
                from .source_behavior_completion import completion_statement
                after_success = completion_statement(completed, callback_arguments)
            if bridge_exports.get(host_unit["host_handler_behavior"]):
                from .source_behavior_completion import bridge_completion_statement
                from .construction_file_api_evidence import FileAPIEvidence
                bridge_api = FileAPIEvidence(
                    (construction_context or {}).get("symbols") or {},
                    target_path=str(spec["target_path"]), owner=package_name + "." + class_name)
                after_success += "\n" + "\n".join(bridge_completion_statement(
                    bridge, unit_event, api=bridge_api, package=package_name)
                    for bridge in bridge_exports[host_unit["host_handler_behavior"]])
            timed_start = next((plan for plan in timer_plans.values()
                                if plan["start"] == host_unit["host_handler_behavior"]), None)
            effect_call = None
            if timed_start is not None:
                if history or transition is not None:
                    raise ValueError("TIMED_OPERATION_START_MUST_BE_ORIGINAL_OCCURRENCE")
                effect_call = timed_start["owner"] + ".runTimedOperationStart(() -> this." + effect + "(" + arguments + "))"
            if transition is not None or history:
                from .sampled_history_compiler import render_sampled_dispatch
                statement = render_sampled_dispatch(transition, history, inputs=inputs,
                    condition=condition, effect=effect, arguments=arguments,
                    tick=bound_cycle_time_by_behavior.get(host_unit["host_handler_behavior"]),
                    after_success="return true;" if transactional else after_success)
                if transactional:
                    # These host-owned sampled dispatchers use only void
                    # early returns. Adapt them to the transaction receipt.
                    statement = statement.replace("return;", "return false;") + "\nreturn false;"
            else:
                statement = render_callback_dispatch(
                    condition, effect, arguments, results, after_success="" if transactional else after_success,
                    effect_call=effect_call,
                )
            if placed:
                from .placed_instance_dispatch import wrap_dispatch
                if state_identity_api is None:
                    from .construction_file_api_evidence import FileAPIEvidence
                    placed_api = FileAPIEvidence(symbol_index, target_path=spec["target_path"],
                                                  owner=package_name + "." + class_name)
                else:
                    placed_api = state_identity_api
                statement = wrap_dispatch(placed, unit_event, placed_api,
                    [p["name"] for p in parts["parameters"]], setup + statement,
                    real_results, after_success=after_success)
                setup = day_setup
            elif inventory:
                from .native_inventory_plan import wrap_inventory_dispatch
                from .construction_file_api_evidence import FileAPIEvidence
                inventory_api = FileAPIEvidence(symbol_index, target_path=spec["target_path"],
                                                 owner=package_name + "." + class_name)
                statement = wrap_inventory_dispatch(inventory, unit_event, inventory_api,
                    [p["name"] for p in parts["parameters"]], setup + statement,
                    real_results, after_success=after_success)
                setup = day_setup
            parts["source"] = frame["prefix"] + setup + statement + frame["suffix"]
            return
        if (host_mode and host_unit.get("host_value_transition")
                and not host_unit["host_value_transition"]["guarded"]):
            from .construction_source_repair import validate_generated_java_source
            from .sampled_value_transition import render_value_predicate
            transition = host_unit["host_value_transition"]
            source = frame["prefix"] + render_value_predicate(
                transition, field=transition["field"],
                owner=parts["parameters"][0]["name"]) + frame["suffix"]
            parts["source"] = validate_generated_java_source(
                source, frame, frame["prefix"], frame["suffix"])
            return
        if host_mode and host_unit.get("host_value_plan"):
            from .construction_source_repair import validate_generated_java_source
            producer = host_unit["host_value_plan"]
            from .source_runtime_reuse import forward_expression
            alias = reused_source_outputs.get(producer["name"])
            expression = (forward_expression(alias, parts["parameters"])
                          if alias else producer["expression"])
            source = frame["prefix"] + "return " + expression + ";" + frame["suffix"]
            parts["source"] = validate_generated_java_source(
                source, frame, frame["prefix"], frame["suffix"])
            return
        # Inference receives a projected view of this member's signatures and behavior.
        selected_host_unit = next((
            unit for unit in units
            if unit["kind"] == kind and unit["name"] == name
        ), {})
        if selected_host_unit.get("source_platform_record") is not None:
            # Each atomic responsibility is separately journaled; preserve the
            # full original record as the immutable host provenance.
            atom = selected_host_unit.get("source_platform_atomic") or {}
            frame["host_single_source_record"] = (
                atom.get("atomic_ref")
                or selected_host_unit["source_platform_record_ref"])
            frame["host_source_record_payload"] = dict(selected_host_unit["source_platform_record"])
            frame["host_source_atomic_contract"] = dict(atom)
            if name in source_data_plans:
                parts["source"] = (frame["prefix"]
                                   + source_data_plans[name]["statement"]
                                   + frame["suffix"])
                return
        owned_behavior_id = _owned_behavior_id(selected_host_unit)
        owned_behavior = next((
            dict(item) for item in behaviors
            if item.get("behavior_id") == owned_behavior_id
        ), None)
        if host_mode and owned_behavior is not None:
            # Bind the immutable behavior's own state identifiers to the AST
            # admission gate. Compiler-valid writes to another behavior's
            # storage are never an acceptable syntax "repair".
            frame["host_behavior_contract"] = owned_behavior
            if owned_behavior_id in placed_plans:
                frame["host_placed_instance"] = placed_plans[owned_behavior_id]
            if owned_behavior_id in inventory_plans:
                frame["host_inventory_transaction"] = inventory_plans[owned_behavior_id]
            if selected_host_unit.get("host_effect_behavior"):
                collector = (construction_context or {}).get("runtime_mutation_receipts")
                if collector is not None:
                    if not isinstance(collector, list):
                        raise ValueError("NATIVE_MUTATION_RECEIPT_COLLECTOR_INVALID")
                    frame["host_runtime_mutation_receipts"] = collector
        runtime_inputs = selected_host_unit.get("host_runtime_inputs", ())
        callback_input_types = [row["type"] for row in parts.get("parameters", ())]
        frame["host_runtime_value_inputs"] = runtime_inputs
        if registry_collection_writes and selected_host_unit.get("host_effect_behavior"):
            from .registry_collection_state import projected_writes
            frame["host_projected_state_writes"] = projected_writes(
                registry_collection_writes, owned_behavior_id, runtime_inputs,
                {slot["source_name"]: slot["plan"] for slot in value_producers.get(owned_behavior_id, ())},
                (construction_context or {}).get("host_verified_prerequisite_api") or ())
        atomic_source = selected_host_unit.get("source_platform_atomic") or {}
        atomic_responsibility = atomic_source.get("responsibility")
        scoped_source_record = (
            {**selected_host_unit["source_platform_record"],
             "purpose": atomic_responsibility}
            if atomic_responsibility else selected_host_unit.get("source_platform_record")
        )
        body_task = {
            "host_java_authoring": direct_feature,
            "target_path": task["target_path"],
            "class": class_name,
            "requirement": (
                str(atomic_responsibility or purpose)
                if selected_host_unit.get("source_platform_record") else
                purpose if (host_mode and owned_behavior_id)
                else task["requirement"]
            ),
            "side": task["side"],
            "implementation_requirements": (
                str(atomic_responsibility or purpose)
                if selected_host_unit.get("source_platform_record")
                else task["implementation_requirements"]
            ),
            "member_role": (
                "register_callback" if selected_host_unit.get("host_required_behavior")
                else "test_callback_condition" if selected_host_unit.get("host_condition_behavior")
                else "implement_callback_effects" if (selected_host_unit.get("host_handler_behavior")
                                                      or selected_host_unit.get("host_effect_behavior"))
                else "supporting_member"
            ),
            "verified_event_callback": ({**unit_event, "parameters": callback_input_types}
                                        if runtime_inputs else unit_event),
            "handler_signature": next((
                item["signature"] for item in signature_index
                if item["name"] == selected_host_unit.get("host_behavior_handler")
            ), None),
            "current_unit_purpose": purpose,
            "host_presentation_recipient": (
                recipient_unit["host_presentation_recipient"] if recipient_unit else None),
            "bound_runtime_values": runtime_inputs,
            "host_value_transition": selected_host_unit.get("host_value_transition"),
            "assigned_behavior": owned_behavior,
            "source_platform_record": scoped_source_record,
            "source_platform_record_ref": (
                atomic_source.get("atomic_ref")
                or selected_host_unit.get("source_platform_record_ref")
            ),
            "source_platform_atomic": dict(atomic_source),
            "host_source_data_reader": {
                "method": "this.mmmSourceRecordData(String recordRef)",
                "type": "java.lang.Object",
                "records": [
                    {"record_ref": entry["source_platform_record_ref"],
                     "java_type": source_data_plans[entry["name"]]["java_type"],
                     "key_types": source_data_plans[entry["name"]]["key_types"],
                     "item_types": source_data_plans[entry["name"]]["item_types"],
                     "record": entry["source_platform_record"]}
                    for entry in units
                    if entry["name"] in source_data_plans
                ],
            },
            "runtime_state_observations": {
                key: value for key, value in json.loads(
                    bindings.get("runtime_state_bindings_json") or "{}").items()
                if owned_behavior is not None and key in {
                    *owned_behavior.get("runtime_state_reads", ()),
                    *owned_behavior.get("runtime_state_writes", ()),
                }
            },
            "class_declaration": declaration,
            "owner_type": owner_types[owner],
            "owner": owner,
            "declaration_metadata": parts,
            "host_signature": declaration_header(kind, name, parts),
            "response_source_frame": frame,
            "declared_member_api": signature_index,
            "host_state_work_order_scope": (
                (construction_context or {}).get("host_state_work_order_scope")
                if host_mode else None
            ),
            # Source already generated for a different member is context, not
            # an invitation to generate another complete compilation unit.
            "previous_complete_members": finished[-3:],
        }
        # A source reader is not a capability until its storage and getter
        # have concrete, checksum-owned source values. Do not advertise a
        # nonexistent Java method after routing prose-only records to native
        # source work; the small coder would otherwise compile a fake API call.
        if not source_data_plans:
            body_task.pop("host_source_data_reader", None)
        if source_work_graph is not None and owned_behavior_id:
            from .feature_source_work_graph import member_source_work
            body_task["source_owned_work"] = member_source_work(
                source_work_graph, owned_behavior_id, member_role=body_task["member_role"])
        if host_mode and selected_host_unit.get("source_platform_record"):
            from .source_platform_member_units import inspected_source_record_apis
            native_apis = inspected_source_record_apis(
                selected_host_unit["source_platform_record"],
                symbol_index,
                record_ref=selected_host_unit["source_platform_record_ref"],
            )
            if native_apis:
                # Preserve the inspected overload catalogue for admission checks;
                # a method name alone cannot prove that generated arguments fit.
                frame["host_inspected_source_api"] = native_apis
                # Replace a broad feature retrieval page for this ONE source
                # record; it is not evidence of the assigned native producer.
                body_task["inspected_target_api"] = {
                    "target_api": native_apis,
                    "class_members": [],
                    "typed_input_producers": [],
                }
                body_task["source_platform_producer_evidence"] = {
                    "record_ref": selected_host_unit["source_platform_record_ref"],
                    "native_method_refs": [
                        method["symbol_id"] for method in native_apis],
                    "runtime_verified": False,
                }
            elif selected_host_unit["source_platform_record_ref"].startswith(
                    "resources_and_ui.assets["):
                # An asset entry has no source-specific native ABI here.
                # Do not fall back to the original broad feature-word search
                # (e.g. an unrelated UI or Registry class) and advertise it
                # as this record's callable producer. Real generated content
                # declarations are supplied separately and remain available.
                body_task["inspected_target_api"] = {
                    "target_api": [], "class_members": [],
                    "typed_input_producers": [],
                }
        if host_mode and unit_event:
            # Free-text gameplay retrieval can have no target matches. The
            # selected real callback still provides exact receiver and return
            # types; their checked callable APIs must reach the body writer.
            if callback_api_index is None:
                from .construction_file_api_evidence import FileAPIEvidence
                callback_api_index = FileAPIEvidence(
                    construction_context.get("symbols") or {},
                    target_path=task["target_path"], owner=package_name + "." + class_name,
                )
            # Include the inspected callback result owner as well as inputs.
            # Result enums/constants are required to compose exact SAM returns
            # even if unrelated to the free-text gameplay trigger.
            callback_types = [*callback_input_types,
                              unit_event.get("return_type", "")]
            body_task["callback_input_api"] = callback_api_index.callback_member_records(
                callback_types,
                intent=purpose,
                predicate=bool(selected_host_unit.get("host_condition_behavior")),
            )
        if not host_mode:
            # Without the host's initial evidence payload this is the only
            # transport of prerequisite sources.
            body_task["prerequisite_source"] = source_context
        elif not messages:
            body_task["assigned_behaviors"] = [dict(item) for item in behaviors]
        platform_record = (
            {"record_ref": (atomic_source.get("atomic_ref")
                            or selected_host_unit["source_platform_record_ref"]),
             "record": scoped_source_record}
            if selected_host_unit.get("source_platform_record") else None
        )
        member_messages = (
            _scope_host_implementation_messages(
                messages, behavior=owned_behavior, purpose=purpose,
                for_body=True, platform_record=platform_record,
            )
            if host_mode else list(messages)
        )
        body_messages = [
            *member_messages,
            {"role": "system", "content": member_implementation_instruction(direct_feature, kind)},
            {"role": "user", "content": json.dumps(body_task, ensure_ascii=False, default=str)},
        ]
        if host_mode and selected_host_unit.get("source_platform_record"):
            # One bounded statement at a time, not a whole registry/presentation
            # owner dumped into an arbitrary Java implementation blob.
            parts["source"] = author_member(
                body_messages, action=action, frame=frame, owner=owner,
                purpose=purpose, require_effect=True,
            )
        elif host_mode and unit_event and owned_behavior_id and kind == "method":
            if selected_host_unit.get("host_effect_behavior") and bindings.get("source_action_open_bindings_json"):
                from .source_action_open_transport import render_physical_open_effect
                opening = render_physical_open_effect(
                    owned_behavior, unit_event, parts["parameters"], callback_api_index,
                    json.loads(bindings["source_action_open_bindings_json"]),
                    package=bindings["source_action_open_package"])
                if opening is not None:
                    from .construction_source_repair import validate_generated_java_source
                    parts["source"] = validate_generated_java_source(
                        frame["prefix"] + opening + frame["suffix"], frame, frame["prefix"], frame["suffix"])
                    return
            # The small coder chooses semantic operations and expression
            # values. The host compiles all statement/control-flow syntax;
            # effects can never emit a callback result or return statement.
            from .host_callback_body import author_indexed_callback_body
            from .host_typed_callback import CallbackTypedBackend
            compiler = get_typed_compiler()
            typed_backend = CallbackTypedBackend(compiler, owner=owner, declarations=signature_index,
                                                class_headers=owner_types)
            parts["source"] = author_indexed_callback_body(
                router, body_messages, data_name=action, frame=frame,
                api_index=callback_api_index, task=body_task,
                predicate=bool(selected_host_unit.get("host_condition_behavior")),
                effect_receipt=bool(selected_host_unit.get("host_effect_behavior")),
                state_owners=canonical_state_owners, typed_backend=typed_backend,
            )
            if selected_host_unit.get("host_condition_behavior") and frame.get("host_clock_time_binding"):
                bound_cycle_time_by_behavior[owned_behavior_id] = frame["host_clock_time_binding"]
        elif host_mode and not owned_behavior_id and kind in {"method", "constructor", "field"}:
            # A supporting Java member is not a user-defined operation DSL.
            # Let the coder implement its entire immutable member in one pass;
            # Java compilation checks actual signatures, generic types and
            # lexical/control-flow structure. Keep the source-owned and
            # callback-specific ABI routes above, unchanged.
            from .host_java_member_escalation import author_scoped_source_body
            parts["source"] = author_scoped_source_body(
                router, body_messages, data_name=action + "_scoped_member",
                frame=frame, require_effect=False)
        else:
            parts["source"] = author_member(
                java_body_messages(body_messages, frame), action=action,
                frame=frame, owner=owner, purpose=purpose)
    # Author source owners before behavior callbacks use their API.
    # Keep the original action IDs and runtime initialization order.
    implementation_order = sorted(enumerate(declarations, 1),
                                  key=lambda entry: not entry[1][0].get("host_source_producer"))
    for index, (unit, parts) in implementation_order:
        kind, member_name = unit["kind"], unit["name"]
        implement(kind, member_name, parts, owner=class_name,
                  action=f"submit_java_implementation_{index}", purpose=unit["purpose"])
        finished.append(render_declaration(kind, member_name, parts, owner=class_name))
    if behavior_completions:
        from .source_behavior_completion import completion_declaration
        finished.extend(completion_declaration(event, exported=identity in completion_exports)
                        for identity, event in behavior_completions.items())
    if source_data_receipts:
        finished.extend(source_data_support_members())
        if construction_context is not None:
            construction_context.setdefault("incremental_state", {})[
                "source_platform_data_receipts"] = source_data_receipts
    from .sampled_history_compiler import render_history_members
    finished.extend(render_history_members(clock_histories, value_histories, behaviors, bound_events))
    if callback_values or value_producers:
        from .host_source_callback_values import verify_callback_value_uses
        for behavior in behaviors:
            identity = behavior["behavior_id"]
            inputs = [
                *(callback_values[identity][2] if identity in callback_values else ()),
                *({
                    "name": slot["local_name"],
                    "type": slot["plan"]["java_type"],
                    "observation": slot["source_name"],
                } for slot in value_producers.get(identity, ())),
            ]
            if inputs:
                verify_callback_value_uses(behavior, inputs, [
                    parts["source"] for unit, parts in declarations
                    if identity in (unit.get("host_condition_behavior"), unit.get("host_effect_behavior"))
                ])

    if entrypoint_interface:
        # The lifecycle body is generated after helpers exist, against the exact
        # assigned COMMON/CLIENT contract. Neither its name nor signature is AI data.
        lifecycle = {"visibility": "public", "static": False, "return_type": "void",
                     "parameters": [], "throws": [], "annotations": ["Override"],
                     "type_parameters": ""}
        frame = declaration_frame("method", entrypoint_method, lifecycle)
        if host_mode and (construction_context or {}).get("host_state_access"):
            frame["host_state_access"] = construction_context["host_state_access"]
        lifecycle_messages = [
            *messages,
            {"role": "system", "content": (
                "Return JSON with one implementation string containing only the "
                "initialization method body. The host supplies its signature and "
                "outer braces. Complete its body without repeating the signature. "
                "Register and implement the exact original feature using the "
                "verified APIs and completed helper declarations. Respect the assigned "
                "side and implementation_requirements; retain existing typed behavior "
                "without duplicating its effects. Return no package/import directives, "
                "class declaration or extra method."
            )},
            {"role": "user", "content": json.dumps({
                "requirement": task["requirement"], "side": task["side"],
                "target_path": task["target_path"], "imports": imports,
                "host_signature": declaration_header("method", entrypoint_method, lifecycle),
                "response_source_frame": frame,
                "complete_members": finished[-6:]}, ensure_ascii=False, default=str)},
        ]
        if host_mode and (bindings.get("request_feature_entrypoint")
                          or (bindings.get("source_presentation_entrypoint") and source_units)):
            calls = [
                unit["name"] for unit in units if unit.get("source_platform_record")
                and not unit.get("host_source_runtime_binding")
            ] + [
                unit["name"] for unit in units if unit.get("host_required_behavior")
            ]
            lifecycle["source"] = frame["prefix"] + "".join(
                "    this." + name + "();\n" for name in calls
            ).rstrip("\n") + frame["suffix"]
        else:
            lifecycle["source"] = author_member(
                lifecycle_messages, action="submit_java_entrypoint_source", frame=frame,
                owner=class_name, purpose=task["requirement"])
        finished.append(render_declaration("method", entrypoint_method, lifecycle, owner=class_name))

    source = (
        f"package {package_name};\n\n"
        + (imports + "\n\n" if imports else "")
        + declaration + "\n\n"
        + "\n\n".join(finished)
        + "\n}\n"
    )
    if host_mode:
        from .host_java_imports import host_add_verified_imports
        source = host_add_verified_imports(
            source, symbols=dict(construction_context.get("symbols") or {}),
            owner=package_name + "." + class_name,
            target_path=str(spec["target_path"]))
    if pending_custom_source_sites:
        from .source_owned_custom_event import materialize_verified_custom_event
        for site in pending_custom_source_sites:
            materialize_verified_custom_event(**site)
    if pending_ui_source_plans:
        from .source_owned_ui_event import materialize_typed_ui_occurrence
        for planned in pending_ui_source_plans:
            materialize_typed_ui_occurrence(
                planned, project_root=construction_context["project_root"],
                symbols=construction_context.get("symbols") or {})
    return source
