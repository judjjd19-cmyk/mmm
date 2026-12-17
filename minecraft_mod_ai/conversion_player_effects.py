"""Bind source-owned conversion metadata to typed, native player-effect ports.

A model selects addresses in an existing table and exact numeric source
literals, never writes Java, invents a value, or changes a conversion row.
Capability IDs identify reusable platform operations, not mod domains.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from copy import deepcopy
import json
import re
from jsonschema import Draft202012Validator

KEY = "conversion_player_effect_contracts"
SCHEMA = "mmm/conversion-player-effects-v1"
# Passive duration-based built-ins. Instant health/damage, absorption,
# health-boost and arbitrary custom effects need distinct reversible ports.
STATUS_IDS = ("", "minecraft:speed", "minecraft:slowness", "minecraft:haste",
    "minecraft:mining_fatigue", "minecraft:strength", "minecraft:jump_boost",
    "minecraft:regeneration", "minecraft:resistance", "minecraft:fire_resistance",
    "minecraft:water_breathing", "minecraft:invisibility", "minecraft:blindness",
    "minecraft:night_vision", "minecraft:hunger", "minecraft:weakness",
    "minecraft:poison", "minecraft:wither", "minecraft:luck", "minecraft:unluck",
    "minecraft:slow_falling", "minecraft:darkness")
ROLES = ("food", "status", "duration", "amplifier", "cooldown")


def _leaves(value, path=()):
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield from _leaves(child, (*path, key))
    elif type(value) in (str, int, float):
        yield path, value


def _source(view, behavior):
    from .runtime_conversion_authority import digest
    return digest([SCHEMA, view["record_ref"], view["rows"], {
        k: behavior.get(k, "") for k in
        ("behavior_id", "requirement_id", "source_quote", "trigger", "intent", "effects",
         "runtime_state_reads", "runtime_state_writes")} ])


def _columns(view, behavior):
    rows = view["rows"]
    columns = {key: dict(_leaves(row)) for key, row in rows.items()}
    common = set.intersection(*(set(row) for row in columns.values()))
    numeric, strings = {"none": None}, {"none": None}
    catalogue = {}
    for path in sorted(common):
        if not path or path[0] in {"ingredients", "result"}:
            continue
        values = {key: row[path] for key, row in columns.items()}
        if all(type(v) in (int, float) and int(v) == v for v in values.values()):
            label = "number_" + str(len(numeric))
            numeric[label] = values
        elif all(type(v) is str for v in values.values()):
            label = "text_" + str(len(strings))
            strings[label] = values
        else:
            continue
        catalogue[label] = {"path": list(path), "values": values}
    # An explicit source literal can define a uniform parameter (e.g. a
    # cooldown shared by all rows) even when it is not a table column.
    for field in ("intent", "effects"):
        text = str(behavior.get(field) or "")
        for match in re.finditer(r"(?<![\w.])-?[0-9]+(?![\w.])", text):
            value = int(match.group())
            if not -(2**31) <= value < 2**31:
                continue
            if any(v is not None and all(x == value for x in v.values())
                   for v in numeric.values()):
                continue
            label = "number_" + str(len(numeric))
            numeric[label] = {key: value for key in rows}
            catalogue[label] = {"source_field": field, "start": match.start(),
                "end": match.end(), "quote": match.group(),
                "context": text[max(0, match.start()-55):match.end()+55],
                "values": numeric[label]}
    return numeric, strings, catalogue


def _state_bindings(scope):
    return (scope or {}).get("behavior_state_bindings", {})


def _writes(behavior, scope=None):
    from .native_inventory_views import inventory_writes
    inventory = inventory_writes(behavior, _state_bindings(scope))
    return sorted(set(behavior.get("runtime_state_writes") or ()) - inventory - {"block.state"})


def _schema(numeric, strings, writes):
    properties = {role: {"type": "string", "enum": list(strings if role == "status" else numeric)}
                  for role in ROLES}
    properties.update({role + "_unit": {"type": "string", "enum": ["ticks", "seconds"]}
                       for role in ("duration", "cooldown")})
    properties.update({"write_" + str(i): {"type": "string",
                       "enum": ["food", "status", "cooldown", "unsupported"]}
                       for i in range(len(writes))})
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _compile(view, behavior, selection, bindings, scope=None):
    numeric, strings, _ = _columns(view, behavior)
    writes = _writes(behavior, scope)
    Draft202012Validator(_schema(numeric, strings, writes)).validate(selection)
    statuses = strings[selection["status"]]
    if set(bindings) != (set(statuses.values()) if statuses else set()):
        raise ValueError("CONVERSION_STATUS_BINDING_DOMAIN_DRIFT")
    if any(v not in STATUS_IDS for v in bindings.values()):
        raise ValueError("CONVERSION_STATUS_UNSUPPORTED")
    if statuses is None and any(selection[r] != "none" for r in ("duration", "amplifier")):
        raise ValueError("CONVERSION_STATUS_WITHOUT_TARGET")
    if statuses is not None and selection["duration"] == "none" and any(bindings.values()):
        raise ValueError("CONVERSION_STATUS_DURATION_REQUIRED")

    def number(role, key, lower, upper, *, unit=None):
        column = numeric[selection[role]]
        value = 0 if column is None else int(column[key])
        if unit is not None and selection[unit] == "seconds":
            value *= 20
        if not lower <= value <= upper:
            raise ValueError("CONVERSION_EFFECT_VALUE_RANGE: " + role)
        return value

    result = {}
    for key in view["rows"]:
        food = number("food", key, -20, 20)
        status = bindings[statuses[key]] if statuses else ""
        duration = number("duration", key, 0, 2**31-1, unit="duration_unit")
        amplifier = number("amplifier", key, 0, 255)
        cooldown = number("cooldown", key, 0, 2**31-1, unit="cooldown_unit")
        if status and duration <= 0:
            raise ValueError("CONVERSION_STATUS_DURATION_REQUIRED")
        if not status and (duration or amplifier):
            raise ValueError("CONVERSION_STATUS_EMPTY_TARGET")
        result[key] = {"food": food, "status": status, "duration": duration,
                       "amplifier": amplifier, "cooldown": cooldown}
    owners = {}
    for i, name in enumerate(writes):
        role = selection["write_" + str(i)]
        if role == "unsupported" or selection[role] == "none":
            raise ValueError("CONVERSION_EFFECT_UNSUPPORTED_WRITE: " + name)
        owners[name] = role
    return {"rows": result, "write_owners": owners}


def bind_player_effect_contracts(router, plan):
    from .conversion_action_view import conversion_action_views
    from .source_owner_inference_cache import infer_shared_source_owner
    from .native_inventory_plan import KEY as INVENTORY_KEY
    scope = plan.request_scope
    views = conversion_action_views(plan.typed_plan_ir, plan.structured_sections,
                                    plan.content_design, scope, include_player_effects=False)
    behaviors = {r["behavior_id"]: r for r in scope.get("behavior_requirements", ())}
    previous = scope.get(KEY, {})
    result = {}
    for action, view in views.items():
        behavior = behaviors[view["behavior_id"]]
        inventory = scope.get(INVENTORY_KEY, {}).get(view["behavior_id"], {})
        if not inventory.get("conversion"):
            continue
        identity = _source(view, behavior)
        old = previous.get(action)
        if old is not None and old.get("schema") == SCHEMA and old.get("source_sha256") == identity:
            compiled = _compile(view, behavior, old["selection"], old["status_bindings"], scope)
            if compiled != old["compiled"]:
                raise ValueError("CONVERSION_PLAYER_EFFECT_RECEIPT_DRIFT")
            result[action] = deepcopy(old)
            continue

        def author():
            numeric, strings, catalogue = _columns(view, behavior)
            writes = _writes(behavior, scope)
            schema = _schema(numeric, strings, writes)
            selection = router.generate_structured_data("planner", [
                {"role": "system", "content": (
                    "Bind native player effect ports for this approved directed conversion. "
                    "Choose exact field/literal addresses only. food is an immediate signed food-point delta, "
                    "status is the duration-based effect applied on successful conversion (not later item use), "
                    "duration and amplifier belong to that status, cooldown is a per-player interval before "
                    "the next successful invocation of this same action. Select none only for an operation "
                    "not required by the original effect; do not select descriptive metadata that is not "
                    "executed here. Select units from the declared source. Bind each extra runtime write "
                    "to its actual native owner, or unsupported. Do not invent numbers or Java.")},
                {"role": "user", "content": json.dumps({"behavior": behavior,
                    "field_catalogue": catalogue, "additional_runtime_writes": writes},
                    ensure_ascii=False, sort_keys=True)}],
                data_name="bind_conversion_player_effects_" + identity, parameters=schema)
            Draft202012Validator(schema).validate(selection)
            column = strings[selection["status"]]
            bindings = {}
            for i, value in enumerate(sorted(set(column.values()) if column else ())):
                if value in STATUS_IDS:
                    bindings[value] = value
                    continue
                status_schema = {"type": "object", "properties": {
                    "effect": {"type": "string", "enum": [*STATUS_IDS, "unsupported"]}},
                    "required": ["effect"], "additionalProperties": False}
                selected = router.generate_structured_data("planner", [
                    {"role": "system", "content": (
                        "Bind this exact source status value to the equivalent supported Minecraft "
                        "duration-based status identifier. Empty means the source explicitly "
                        "requires no status. unsupported means there is no equivalent. "
                        "Never choose an unrelated substitute.")},
                    {"role": "user", "content": json.dumps({"value": value,
                        "original_effect": behavior.get("effects"), "source_column": column},
                        ensure_ascii=False)}],
                    data_name="bind_conversion_status_" + identity + "_" + str(i),
                    parameters=status_schema)
                Draft202012Validator(status_schema).validate(selected)
                bindings[value] = selected["effect"]
            compiled = _compile(view, behavior, selection, bindings, scope)
            return {"schema": SCHEMA, "source_sha256": identity, "selection": selection,
                    "status_bindings": bindings, "compiled": compiled}
        result[action] = infer_shared_source_owner(router, "conversion-player-effects", identity, author)
    if result == previous:
        return plan
    return replace(plan, request_scope={**scope, KEY: result})


def attach_player_effects(action, view, scope, behavior):
    receipt = scope.get(KEY, {}).get(action)
    if receipt is None:
        return view
    if receipt.get("schema") != SCHEMA or receipt.get("source_sha256") != _source(view, behavior):
        raise ValueError("CONVERSION_PLAYER_EFFECT_SOURCE_DRIFT")
    value = _compile(view, behavior, receipt["selection"], receipt["status_bindings"], scope)
    if value != receipt["compiled"]:
        raise ValueError("CONVERSION_PLAYER_EFFECT_RECEIPT_DRIFT")
    if not value["write_owners"] and not any(
            row["food"] or row["status"] or row["cooldown"] for row in value["rows"].values()):
        return view
    return {**view, "player_effects": value}
