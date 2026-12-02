"""Bind dynamic UI values to a server-player producer and host-owned transport.

The provider is not an authorization to run arbitrary Java or read another
player's state. Reuse the strict source scheduler and accept only a checked
live getter chain rooted at the exact authenticated recipient. Additional
custom/static/composed producers need an explicit read-authority adapter.
"""
from __future__ import annotations

import json

_PLAYER = "net.minecraft.server.level.ServerPlayer"
_TYPES = {"boolean", "byte", "short", "int", "long", "float", "double",
          "java.lang.Boolean", "java.lang.Byte", "java.lang.Short", "java.lang.Integer",
          "java.lang.Long", "java.lang.Float", "java.lang.Double", "java.lang.String",
          "java.util.List", "java.util.Map", "java.util.Set",
          "net.minecraft.world.item.Item", "net.minecraft.world.item.ItemStack",
          "net.minecraft.world.level.block.Block", "net.minecraft.resources.Identifier"}


def plan_ui_runtime_provider(atom, work, delivery, candidates, *, symbols, target_path,
                             owner, state_contracts):
    from .construction_file_api_evidence import FileAPIEvidence
    from .source_ui_delivery_java import ui_provider_abi
    from .source_sync_callback import sync_callback_name
    if delivery["common_recipients"] or delivery["record_ref"] != work["record_ref"]:
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_OWNER_DRIFT")
    api = FileAPIEvidence(symbols, target_path=target_path, owner=owner)
    # The real consumer is the generated network Function<ServerPlayer,Map>,
    # not a second Fabric tick listener. Its parameter is fixed by the same
    # renderer that calls provider.apply(player).
    if not api._accessible(_PLAYER):
        raise ValueError("SOURCE_UI_RUNTIME_PLAYER_ABI_REQUIRED")
    network_owner = owner.rsplit(".", 1)[0] + ".AuthoredNetworkSync"
    event = ui_provider_abi(delivery, network_owner=network_owner)
    callback = event
    dynamic = [name for name, field in delivery["fields"].items() if field.get("runtime_provider")]
    if not dynamic or not set(dynamic) <= set(work["state_names"]):
        raise ValueError("SOURCE_UI_RUNTIME_FIELD_COVERAGE_DRIFT")
    return {"atom": atom, "event": event, "callback_event": callback,
            "change_observation": None, "observation_adapter": None,
            "method": sync_callback_name(atom), "work": {**work, "state_names": dynamic},
            "state_reads": [], "bound_state_reads": {}, "unbound_state_names": dynamic,
            "ui_runtime_provider": True, "ui_delivery": delivery,
            "network_owner": network_owner}


def _prove_receiver(plan, producer, name, params, symbols):
    from .source_runtime_values import validate_live_runtime_value, inspected_live_value_type
    from .java_region_parser import _parse, _text
    from .runtime_source_scheduler import verify_runtime_source_execution_receipt
    expression = producer.get("expression")
    if not isinstance(expression, str) or producer.get("java_type") not in _TYPES:
        raise ValueError("SOURCE_UI_RUNTIME_SERIALIZABLE_VALUE_REQUIRED: " + name)
    from .ui_public_world_read import public_world_read
    public = public_world_read(name, params, symbols)
    if (public is not None and public["expression"] == expression
            and public["java_type"] == producer["java_type"]):
        return
    fact = producer.get("clock_registry_projection")
    if fact is not None:
        # A host-compiled registry policy is a collection of registered
        # public objects selected by the receiving player's actual clock,
        # not an arbitrary world object or a model-authored static payload.
        if not isinstance(fact, dict):
            raise ValueError("SOURCE_UI_RUNTIME_REGISTRY_INVALID")
        clock = fact.get("clock") or {}
        safe_clocks = [public_world_read(source, params, symbols)
                       for source in ("game_time", "day_time")]
        if (not any(row and row["expression"] == clock.get("expression")
                    for row in safe_clocks)
                or not fact.get("fields")
                or any(row.get("type") not in {"net.minecraft.world.item.Item",
                        "net.minecraft.world.level.block.Block"}
                       for row in fact["fields"])):
            raise ValueError("SOURCE_UI_RUNTIME_REGISTRY_PUBLIC_READ_REQUIRED: " + name)
        verify_runtime_source_execution_receipt(
            producer, behavior_id=plan["atom"]["atomic_ref"], source_name=name)
        return
    # Every runtime leaf must start at the receiving player. Permit composed
    # arithmetic and collection construction only with an authenticated
    # source-scheduler receipt; a direct checked getter needs no such receipt.
    raw, root = _parse("class Probe { Object read() { return " + expression + "; } }")
    if root.has_error:
        raise ValueError("SOURCE_UI_RUNTIME_EXPRESSION_INVALID")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    value = method.child_by_field_name("body").named_children[0].named_children[0]
    from .host_rule_source_plan import is_inspected_read_query
    # Do not walk into a server, global registry, other player or world lookup
    # under a player-only permission. Owned inventory/food/attribute objects
    # and primitive terminal readers remain available.
    forbidden = ("getServer", "getLevel", "getWorld", "getPlayerList",
                 "getScoreboard", "getTeam", "getVehicle", "getTarget",
                 "getOwner", "getLastHurt", "getClass", "getCommandSender")
    live = []
    def chain(node):
        if node.type == "identifier":
            return _text(raw, node) == params[0]["name"]
        if node.type != "method_invocation":
            return False
        member = _text(raw, node.child_by_field_name("name"))
        receiver = node.child_by_field_name("object")
        arguments = node.child_by_field_name("arguments")
        if (receiver is None or arguments is None or arguments.named_children
                or member.startswith(forbidden)
                or not is_inspected_read_query({"kind": "METHOD", "name": member})):
            return False
        if not chain(receiver):
            return False
        kind = inspected_live_value_type(_text(raw, node), params, symbols)
        if any(fragment in kind for fragment in ("MinecraftServer", "ServerLevel", "ServerWorld",
                "PlayerList", "Scoreboard", "java.lang.Class", "java.lang.reflect.")):
            return False
        live.append(_text(raw, node))
        return True
    def valid(node):
        if node.type == "method_invocation":
            receiver, member = node.child_by_field_name("object"), node.child_by_field_name("name")
            args = node.child_by_field_name("arguments")
            if receiver is not None and member is not None and args is not None and (
                    _text(raw, receiver), _text(raw, member)) in {
                        ("java.util.Map", "of"), ("java.util.List", "of"), ("java.util.Set", "of")}:
                return all(valid(child) for child in args.named_children)
            return chain(node)
        if node.type.endswith("_literal") or node.type in {"true", "false"}:
            return node.type != "null_literal"
        if node.type in {"binary_expression", "unary_expression", "ternary_expression",
                         "parenthesized_expression"}:
            return bool(node.named_children) and all(valid(child) for child in node.named_children)
        return False
    if not valid(value) or not live:
        raise ValueError("SOURCE_UI_RUNTIME_RECIPIENT_REQUIRED: " + name)
    if value.type == "method_invocation" and chain(value):
        validate_live_runtime_value(expression, name, params)
        if inspected_live_value_type(expression, params, symbols) != producer["java_type"]:
            raise ValueError("SOURCE_UI_RUNTIME_TYPE_DRIFT: " + name)
    elif producer.get("provenance") != "host_authored_checked_source_unverified" or "source_work_receipt" not in producer:
        raise ValueError("SOURCE_UI_RUNTIME_COMPOSITION_RECEIPT_REQUIRED: " + name)
    if "source_work_receipt" in producer:
        verify_runtime_source_execution_receipt(producer, behavior_id=plan["atom"]["atomic_ref"], source_name=name)


def _shared_ui_producer(name, requirement, runtime_plans, source_behaviors):
    from .runtime_shared_level_source import is_shareable_level_source
    by_id = {row.get("behavior_id"): row for row in source_behaviors}
    candidates = []
    for owner, rows in (runtime_plans or {}).items():
        producer = rows.get(name)
        if not isinstance(producer, dict):
            continue
        graph = (producer.get("source_work_receipt") or {}).get("graph") or {}
        policy = by_id.get(owner)
        if (graph.get("source_requirement_id") != requirement
                or graph.get("source_name") != name
                or not isinstance(policy, dict) or policy.get("requirement_id") != requirement):
            continue
        fact = producer.get("clock_registry_projection")
        if fact is not None and not fact.get("policy_behavior"):
            candidates.append({**producer, "policy_behavior": policy})
        elif is_shareable_level_source(producer):
            candidates.append(producer)
    return candidates[0] if len(candidates) == 1 else None


def materialize_ui_runtime_provider(router, plan, *, symbols, source_records=(),
                                    prerequisite_api=(), original_requirement="", runtime_bindings=None,
                                    runtime_plans=None, source_behaviors=()):
    from .source_runtime_values import plan_runtime_value
    from .first_pass_java_declarations import callback_parameter_metadata
    from .host_rule_source_plan import RuntimeSourcePlanner
    params = callback_parameter_metadata(plan["callback_event"])
    planner = RuntimeSourcePlanner(symbols)
    values = {}
    for name in plan["unbound_state_names"]:
        behavior = {"behavior_id": plan["atom"]["atomic_ref"],
                    "requirement_id": plan["atom"]["record"].get("source_requirement_id"),
                    "source_quote": original_requirement, "intent": plan["atom"]["responsibility"],
                    "trigger": plan["work"]["trigger"], "effects": plan["atom"]["responsibility"],
                    "runtime_state_reads": [name], "runtime_state_writes": []}
        shared = _shared_ui_producer(name, behavior["requirement_id"],
                                     runtime_plans, source_behaviors)
        if name in (runtime_bindings or {}):
            binding = runtime_bindings[name]
        elif shared is not None:
            binding = shared["source_work_receipt"]["graph"].get("binding")
        else:
            binding = {"binding": "world_state", "original_name": name, "observation": name,
                       "semantic_status": "host_ui_runtime_value"}
        from .ui_public_world_read import public_world_read
        producer = public_world_read(name, params, symbols, binding=binding)
        if producer is None:
            producer = plan_runtime_value(router, behavior=behavior, source_name=name,
                callback_params=params, binding=binding, source_records=source_records,
                symbols=symbols, strict_source=True, inspected_planner=planner,
                allow_source_authoring=True, materialized_prerequisite_api=prerequisite_api,
                shared_plan=shared)
        _prove_receiver(plan, producer, name, params, symbols)
        values[name] = {"kind": "runtime_producer", "java_type": producer["java_type"],
                        "expression": producer["expression"], "producer": producer}
    plan["value_sources"] = values
    return values


def provider_registration(owner, plan):
    from .source_ui_delivery_java import ui_provider_abi
    abi = ui_provider_abi(plan["ui_delivery"], network_owner=plan["network_owner"])
    return (abi["event_owner"] + "." + abi["event_field"]
            + "(" + owner + "::" + plan["method"] + ");")


def provider_body(plan):
    fields = plan["value_sources"]
    if set(fields) != set(plan["unbound_state_names"]):
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_COVERAGE_DRIFT")
    # No Map.of arity limit or implicit NPE for a missing observation.
    writes = ["values.put(" + json.dumps(name) + ", " + fields[name]["expression"] + ");"
              for name in sorted(fields)]
    return "java.util.Map<String,Object> values = new java.util.LinkedHashMap<>();" + "".join(writes) + "return values;"


def verify_ui_runtime_provider(raw, nested, producer, atom, plan, delivery):
    from .java_region_parser import _name, _text, _modifiers, class_body_token_identity
    from .first_pass_java_declarations import callback_parameter_metadata
    from .source_sync_callback import sync_callback_name
    from .runtime_source_scheduler import verify_runtime_source_execution_receipt
    if (not isinstance(plan, dict) or not plan.get("ui_runtime_provider")
            or plan.get("ui_delivery") != delivery or plan.get("atom", {}).get("record") != atom["record"]
            or plan.get("method") != sync_callback_name(atom)
            or plan.get("callback_event", {}).get("parameters") != [_PLAYER]):
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_PLAN_DRIFT")
    actual = _text(raw, producer.child_by_field_name("body"))
    expected = provider_registration(_name(nested, raw), plan)
    if class_body_token_identity("void f() " + actual) != class_body_token_identity("void f() {" + expected + "}"):
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_REGISTRATION_DRIFT")
    methods = [n for n in nested.child_by_field_name("body").named_children
               if n.type == "method_declaration" and _name(n, raw) == plan["method"]]
    if len(methods) != 1 or not {"private", "static"} <= _modifiers(methods[0], raw):
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_METHOD_REQUIRED")
    method = methods[0]
    params = callback_parameter_metadata(plan["callback_event"])
    expected_method = ("private static java.util.Map<String, Object> " + plan["method"] +
        "(" + ", ".join(p["type"] + " " + p["name"] for p in params) + ") {" + provider_body(plan) + "}")
    if class_body_token_identity(_text(raw, method)) != class_body_token_identity(expected_method):
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_BODY_DRIFT")
    expected_names = {name for name, field in delivery["fields"].items() if field.get("runtime_provider")}
    if set(plan["value_sources"]) != expected_names:
        raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_COVERAGE_DRIFT")
    for name, value in plan["value_sources"].items():
        row = value["producer"]
        if value["expression"] != row.get("expression") or value["java_type"] != row.get("java_type"):
            raise ValueError("SOURCE_UI_RUNTIME_PROVIDER_EXPRESSION_DRIFT")
        if "source_work_receipt" in row:
            verify_runtime_source_execution_receipt(row, behavior_id=atom["atomic_ref"], source_name=name)
    return {"callback": plan["method"], "registration": expected, "transfer_structurally_present": True,
            "runtime_verified": False}
