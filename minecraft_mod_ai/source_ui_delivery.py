"""Exact named UI delivery contracts backed by approved worksheet identities.

A named screen is not a packet scope. Only an explicit UI owner and a declared
player-owned scalar (or a separately authorized global value) can use this
host route. The original row, trigger and all fields remain immutable.
Other rows retain their source-owned producer obligations.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

_TYPES = {"boolean", "int", "long", "double", "string", "list", "map"}
_MEMBERSHIP = {"world", "dimension", "team", "custom_team"}
_GLOBAL = {"server", "system", "global"}
from .source_presentation_kinds import PRESENTATION_KINDS as _UI
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
RECIPIENT_BINDING_KEY = "_source_ui_recipient_bindings"
_RESERVED_RECIPIENTS = {"owner", "all", "player"}
_NO_UI = {"common", "unresolved"}


from .json_stream import canonical_json_hex_digest as _digest


def _ui_candidates(sections, partitions):
    from .authored_structured_design import active_concern_records
    from .source_platform_partitions import validate_partition, partition_is_code_owned, partition_sides
    resources = active_concern_records(sections, "resources_and_ui")
    result = {}
    for i, row in enumerate(resources.get("assets", ())):
        ref = f"resources_and_ui.assets[{i}]"
        kind = re.sub(r"[^a-z0-9]+", "_", str(row.get("kind") or "").casefold()).strip("_")
        partition = (partitions or {}).get(ref)
        is_client = (partition_is_code_owned(validate_partition(row, partition))
                     and "CLIENT" in partition_sides(partition)
                     if partition is not None else kind in _UI)
        if is_client:
            result[ref] = row
    for i, row in enumerate(resources.get("displayed_state", ())):
        result[f"resources_and_ui.displayed_state[{i}]"] = row
    return result


def _exact_ui_reference(candidates, recipient, requirement_id):
    # The candidate list includes semantically routed arbitrary compound rows.
    # A compound record's owner name can still refer to its COMMON service,
    # so only the existing unambiguous client-kind contract is an offline exact
    # match. All other candidates go through the source-bound recipient choice.
    matches = [ref for ref, row in candidates.items()
               if row.get("production_owner") == recipient
               and re.sub(r"[^a-z0-9]+", "_", str(row.get("kind") or "").casefold()).strip("_") in _UI]
    owned = [ref for ref in matches if candidates[ref].get("source_requirement_id") == requirement_id]
    selected = owned or matches
    return selected[0] if len(selected) == 1 else None


def _bind_recipient(row, ref, candidates):
    return {"presentation_ref": ref, "presentation_sha256": _digest(candidates[ref])}


def _validated_bindings(row, names, candidates, saved):
    if (not isinstance(saved, Mapping)
            or saved.get("record_sha256") != _digest(row)
            or saved.get("candidates_sha256") != _digest(candidates)
            or not isinstance(saved.get("bindings"), Mapping)
            or set(saved["bindings"]) != set(names)):
        raise ValueError("SOURCE_UI_RECIPIENT_BINDING_DRIFT")
    for name, binding in saved["bindings"].items():
        if isinstance(binding, str) and binding in _NO_UI:
            continue
        if (not isinstance(binding, Mapping)
                or binding.get("presentation_ref") not in candidates
                or binding != _bind_recipient(row, binding["presentation_ref"], candidates)):
            raise ValueError("SOURCE_UI_RECIPIENT_BINDING_INVALID: " + name)
    return saved["bindings"]


def author_ui_recipient_bindings(router, plan, *, prior=None, budget=None):
    """Resolve named receivers against actual client work; never invent packet scope.

    Semantic routing is a closed choice over approved source record identities.
    A source service is kept common. No arbitrary Java/API names or new fields
    are accepted from this authoring stage.
    """
    from .authored_structured_design import active_concern_records
    from .source_platform_work import _source_feature_ids
    from .source_platform_partitions import PARTITION_KEY
    from .source_platform_member_units import structured_source_sync
    from .fixed_template_generation import generate_fixed_template_value
    from .typed_plan_production import _typed_sync_recipient_scope
    eligible = _source_feature_ids(plan)
    candidates = {ref: row for ref, row in _ui_candidates(
        plan.structured_sections, plan.content_design.get(PARTITION_KEY, {})).items()
                  if row.get("source_requirement_id") in eligible}
    # Renderer replay derives the same exact candidate list from approved
    # sections, including nonowned rows. They cannot become client jobs.
    all_candidates = _ui_candidates(plan.structured_sections, plan.content_design.get(PARTITION_KEY, {}))
    features = {row["requirement_id"]: row for row in plan.request_scope.get("requirements", ())}
    states = {row["name"]: row for row in active_concern_records(
        plan.structured_sections, "state_model").get("variables", ())}
    rows = active_concern_records(plan.structured_sections, "authority_and_network").get("synchronization", ())
    result = {}
    has_author = callable(getattr(router, "generate_text", None)) or callable(
        getattr(router, "generate_tool_decision", None))
    for index, row in enumerate(rows):
        rid = row.get("source_requirement_id")
        if rid not in eligible or not candidates or _typed_sync_recipient_scope(
                row, states, state_bindings=plan.request_scope.get("behavior_state_bindings", {})) is not None:
            continue
        ref = f"authority_and_network.synchronization[{index}]"
        work = structured_source_sync(row, ref)
        names = work["recipients"]
        if len(names) != len(set(names)) or any(name in _RESERVED_RECIPIENTS for name in names):
            continue
        previous = (prior or {}).get(ref)
        if (isinstance(previous, Mapping) and previous.get("record_sha256") == _digest(row)
                and previous.get("candidates_sha256") == _digest(all_candidates)):
            previous_bindings = _validated_bindings(row, names, all_candidates, previous)
            if all(isinstance(binding, str) or binding["presentation_ref"] in candidates
                   for binding in previous_bindings.values()):
                result[ref] = previous
                continue
        assigned = {}
        pending = []
        for name in names:
            exact = _exact_ui_reference(candidates, name, rid)
            if exact is not None:
                assigned[name] = _bind_recipient(row, exact, candidates)
            else:
                pending.append(name)
        if pending and not has_author:
            # The host can preserve exact named matches offline. Ambiguous
            # roles remain source work; an offline caller cannot make up a UI.
            continue
        else:
            for offset in range(0, len(pending), 4):
                page = pending[offset:offset + 4]
                keys = ["recipient" + str(i) for i in range(len(page))]
                choices = sorted(candidates) + ["common", "unresolved"]
                schema = {"type": "object", "properties": {
                    key: {"type": "string", "enum": choices} for key in keys},
                    "required": keys, "additionalProperties": False}
                if budget is not None:
                    budget.consume("source_platform.ui_recipient_binding")
                response = generate_fixed_template_value(router, "planner", (
                    {"role": "system", "content": (
                        "Bind each exact synchronization recipient to an existing client presentation "
                        "obligation only if the original feature and worksheet describe that UI. "
                        "Choose the exact presentation record reference, common for a server service "
                        "or non-client data owner, or unresolved if the source does not support either. "
                        "Multiple named screens can share one client obligation but remain distinct recipients. "
                        "Do not invent a recipient, network permission, state, Java method or implementation."
                    )},
                    {"role": "user", "content": json.dumps({
                        "original_requirement": features[rid], "synchronization_record": row,
                        "recipients": dict(zip(keys, page)),
                        "client_obligations": [{"record_ref": key, "record": value}
                                               for key, value in candidates.items()]},
                        ensure_ascii=False, separators=(",", ":"))},
                ), response_schema=schema, enable_tools=False)
                if not isinstance(response, Mapping) or set(response) != set(keys):
                    raise ValueError("SOURCE_UI_RECIPIENT_DECISION_INVALID: " + ref)
                for key, name in zip(keys, page):
                    selected = response[key]
                    if selected not in choices:
                        raise ValueError("SOURCE_UI_RECIPIENT_DECISION_INVALID: " + name)
                    assigned[name] = (selected if selected in _NO_UI else
                                      _bind_recipient(row, selected, candidates))
        result[ref] = {"record_sha256": _digest(row),
                       "candidates_sha256": _digest(all_candidates), "bindings": assigned}
        _validated_bindings(row, names, all_candidates, result[ref])
    return result


def plan_ui_delivery_contracts(plan, *, minecraft_version):
    from .source_platform_partitions import PARTITION_KEY
    from .source_behavior_presentation import presentation_records
    return ui_delivery_contracts(plan.structured_sections, minecraft_version=minecraft_version,
        recipient_bindings=plan.content_design.get(RECIPIENT_BINDING_KEY, {}),
        asset_partitions=plan.content_design.get(PARTITION_KEY, {}),
        state_bindings=plan.request_scope.get("behavior_state_bindings", {}),
        behavior_records=presentation_records(plan))


def ui_delivery_contracts(sections, *, minecraft_version, recipient_bindings=None, asset_partitions=None,
                          state_bindings=None, behavior_records=()):
    """Derive only fully grounded, owner-safe, change-triggered UI routes.

    A recipient is matched to the *exact* production_owner of a declared
    client UI asset, not a suffix such as Screen or a guessed class. One
    source row can require multiple UI recipients and multiple typed values.
    """
    if not str(minecraft_version).startswith("26."):
        return {}
    from .authored_structured_design import active_concern_records
    from .source_platform_member_units import structured_source_sync
    from .source_sync_change import bind_work, section_with_state_references, canonical_sync_state_key
    from .typed_plan_production import _typed_sync_recipient_scope
    candidates = _ui_candidates(sections, asset_partitions or {})
    recipient_bindings = recipient_bindings or {}
    state_section = section_with_state_references(sections.get("state_model", {}), state_bindings)
    states = {row["name"]: row for row in active_concern_records(
        sections, "state_model").get("variables", ())}
    sync_rows = active_concern_records(sections, "authority_and_network").get("synchronization", ())
    if set(recipient_bindings) - {f"authority_and_network.synchronization[{i}]" for i in range(len(sync_rows))}:
        raise ValueError("SOURCE_UI_RECIPIENT_BINDING_RECORD_MISSING")
    global_public = {canonical_sync_state_key(row, states, state_bindings) for row in sync_rows
                     if _typed_sync_recipient_scope(row, states, state_bindings=state_bindings) == "all"}
    result = {}
    for i, row in enumerate(sync_rows):
        if _typed_sync_recipient_scope(row, states, state_bindings=state_bindings) is not None:
            continue
        ref = f"authority_and_network.synchronization[{i}]"
        original = structured_source_sync(row, ref)
        owner = row.get("source_requirement_id")
        if ref in recipient_bindings:
            assigned = _validated_bindings(row, original["recipients"], candidates, recipient_bindings[ref])
        else:
            assigned = {}
            for name in original["recipients"]:
                exact = _exact_ui_reference(candidates, name, owner)
                if exact is not None:
                    assigned[name] = _bind_recipient(row, exact, candidates)
        if not any(isinstance(binding, Mapping) for binding in assigned.values()):
            continue
        work, change = bind_work(original, state_section)
        names = work["state_names"]
        if not names or len(names) != len(set(names)):
            continue
        # Membership-bound routes require an explicitly saved, record-hash
        # bound recipient decision. A free-form name is not a permission.
        explicit = ref in recipient_bindings
        from .structured_state_runtime import validate_custom_team_membership
        validate_custom_team_membership(states.values())
        def allowed(name, state):
            scope = state.get("owner")
            return (state.get("type") in _TYPES and
                    (scope == "player" or scope in _MEMBERSHIP and explicit
                     or scope in _GLOBAL and name in global_public))
        fields = {}
        from .source_ui_projection import formula_projection
        formulae = active_concern_records(sections, "algorithm").get("formulae", ())
        for name in names:
            if not _IDENTIFIER.fullmatch(name):
                break
            if name in states:
                state = states[name]
                if not allowed(name, state):
                    break
                fields[name] = {"type": state["type"], "scope": state["owner"]}
                continue
            projection = formula_projection(name, requirement_id=owner, states=states, formulae=formulae)
            if projection is not None:
                if not all(allowed(key, states[key]) for key in projection["dependencies"]):
                    break
                fields[name] = projection
            elif (explicit and not any(
                    re.match(r"^\s*" + re.escape(name) + r"\s*=", str(formula.get("expression") or ""))
                    for formula in formulae if formula.get("source_requirement_id") == owner)
                  and all(isinstance(assigned.get(recipient), Mapping)
                                  for recipient in work["recipients"])):
                # An exact named UI delivery obligation without a canonical
                # formula needs a real runtime producer, not a default.
                fields[name] = {"type": "dynamic", "scope": "player", "runtime_provider": True}
            else:
                break
        if set(fields) != set(names):
            continue
        # Explicit generic change means any field in the exact snapshot
        # changes. Domain-specific change uses the canonical transition.
        if change is None and work["trigger"].strip().casefold() == "change":
            trigger_state = names[0] if len(names) == 1 else ""
        elif change is not None and change["state_name"] in fields:
            trigger_state = change["state_name"]
        else:
            continue
        recipients = []
        for name in work["recipients"]:
            binding = assigned.get(name)
            if not isinstance(binding, Mapping):
                continue
            # A human-readable label is not necessarily a valid Java name.
            # The host allocates a stable class identity for that UI endpoint.
            class_name = "MmmUiRecipient" + _digest({"recipient": name,
                "presentation_ref": binding["presentation_ref"]})[:24]
            recipients.append({"recipient": name, "class_name": class_name, **binding})
        if not recipients:
            continue
        identity = _digest({"ref": ref, "record": row,
                            "recipients": recipients, "fields": fields})
        for recipient in recipients:
            recipient["getters"] = {name: "readUi_" + _digest({
                "route": identity, "recipient": recipient["recipient"], "state": name})[:24]
                for name in names}
        if len({recipient["recipient"] for recipient in recipients}) != len(recipients):
            raise ValueError("SOURCE_UI_DELIVERY_DUPLICATE_RECIPIENT: " + ref)
        result[ref] = {"record_ref": ref, "record_sha256": _digest(row),
                       "route_id": identity, "requirement_id": owner, "fields": fields,
                       "trigger_state": trigger_state, "trigger": work["trigger"],
                       "recipients": recipients,
                       **({"runtime_provider": True} if any(
                           field.get("runtime_provider") for field in fields.values()) else {}),
                       "common_recipients": [name for name in work["recipients"]
                            if name not in {r["recipient"] for r in recipients}]}
    from .source_cross_side_reads import cross_side_ui_routes
    result.update(cross_side_ui_routes(
        sections, asset_partitions or {}, recipient_bindings, result, state_bindings=state_bindings))
    from .source_behavior_presentation import snapshot_routes
    result.update(snapshot_routes(sections, behavior_records, state_bindings=state_bindings))
    return result


def ui_delivery_requires_state(routes):
    return any(not field.get("runtime_provider")
               for route in routes.values() for field in route["fields"].values())


def validate_delivery_fields(routes, declared):
    for route in routes.values():
        for name, field in route["fields"].items():
            if field.get("runtime_provider"):
                if field != {"type": "dynamic", "scope": "player", "runtime_provider": True}:
                    raise ValueError("SOURCE_UI_RUNTIME_FIELD_INVALID")
                continue
            dependencies = field.get("dependencies", {name: field})
            for dependency, contract in dependencies.items():
                row = declared.get(dependency, {})
                if row.get("owner") != contract["scope"] or row.get("type") != contract["type"]:
                    raise ValueError("SOURCE_UI_DELIVERY_STATE_ABI_DRIFT: " + dependency)


def presentation_endpoints(routes, record_refs, *, package_name):
    selected = set(record_refs)
    return [{"record_ref": ref, "recipient": item["recipient"],
             "presentation_ref": item["presentation_ref"], "class_name": item["class_name"],
             "owner": package_name + ".AuthoredNetworkClient",
             "state": name, "getter": getter, "route_id": route["route_id"],
             "value_type": route["fields"][name]["type"]}
            for ref, route in routes.items() for item in route["recipients"]
            if item["presentation_ref"] in selected
            for name, getter in item["getters"].items()]


def remaining_sync_work(work, route):
    if route is None:
        return work
    if (route["record_ref"] != work["record_ref"]
            or set(route["fields"]) != set(work["state_names"])
            or route["trigger"] != work["trigger"]
            or len(work["recipients"]) != len(route["recipients"]) + len(route["common_recipients"])
            or set(work["recipients"]) != ({r["recipient"] for r in route["recipients"]}
                                           | set(route["common_recipients"]))):
        raise ValueError("SOURCE_UI_DELIVERY_SYNC_CONTRACT_DRIFT")
    if not route["common_recipients"]:
        raise ValueError("SOURCE_UI_DELIVERY_DUPLICATE_COMMON_ROUTE")
    return {**work, "recipients": route["common_recipients"]}
