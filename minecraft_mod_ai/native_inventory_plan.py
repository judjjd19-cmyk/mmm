"""Bound native item transfer obligations, independent of content names."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from jsonschema import Draft202012Validator

from .native_inventory_views import (
    INVENTORY_WRITE_NAMES as INVENTORY_WRITE_NAMES, inventory_write_port,
    materialized_writes,
)
from .placed_instance_plan import _digest, _source
from .host_action_occurrence import activation_family
from .source_behavior_presentation import presentation_behavior_ids

_inventory_write_port = inventory_write_port
KEY = "native_inventory_transaction_contracts"
BINDING = KEY + "_json"
OPERATIONS = ("consume_held", "consume_inventory", "grant_inventory")

DELIVERIES = ("inventory_only", "overflow_drop")


def _candidates(plan):
    scope = plan.request_scope
    if not plan.structured_sections.get("state_model"):
        return {}
    ui = {r.get("behavior_id") for r in scope.get("source_ui_behavior_plan", {}).values()}
    client = presentation_behavior_ids(scope)
    return {r["behavior_id"]: r for r in scope.get("behavior_requirements", ())
            if r.get("source_status", "grounded") == "grounded"
            and r["behavior_id"] not in client
            and (r["behavior_id"] in ui or activation_family(r) in {
                "manual", "block_use", "block_attack", "item_use", "block_break"})}


def _slot_selection(scope, bid, operations):
    if "consume_inventory" not in operations:
        return None
    for receipt in scope.get("source_ui_behavior_plan", {}).values():
        if receipt.get("behavior_id") != bid or "event" not in receipt:
            continue
        slots = [(i, field) for i, field in enumerate(receipt["event"].get("inputs", ()))
                 if field.get("encoding") == "inventory_slots"]
        if len(slots) > 1:
            raise ValueError("NATIVE_INVENTORY_MULTIPLE_SLOT_LISTS_REQUIRE_DISTINCT_CONTRACT")
        if slots:
            index, field = slots[0]
            return {"input_name": field["name"], "parameter_index": index + 1}
    return None


def _receipt(row, operations, slot_selection=None, delivery=None, conversion=None):
    if delivery is not None and (delivery not in DELIVERIES or "grant_inventory" not in operations):
        raise ValueError("NATIVE_INVENTORY_DELIVERY_CONTRACT_INVALID")
    if conversion is not None and (operations != ["consume_inventory", "grant_inventory"]
            or not slot_selection or slot_selection["parameter_index"] != conversion["slot_parameter"]
            or slot_selection["input_name"] != conversion["slot_field"]):
        raise ValueError("NATIVE_CONVERSION_PORT_CONTRACT_INVALID")
    return {"source_sha256": _digest(_source(row)), "requirement_id": row["requirement_id"],
            "operations": operations,
            **({"slot_selection": slot_selection} if slot_selection else {}),
            **({"delivery": delivery} if delivery is not None else {}),
            **({"conversion": conversion} if conversion is not None else {})}


def _grant_method(plan):
    return "stageInventoryGrantOrDrop" if plan.get("delivery") == "overflow_drop" else "stageInventoryGrant"


def _validate_ops(ops):
    if (not isinstance(ops, list) or len(ops) != len(set(ops))
            or not set(ops) <= set(OPERATIONS)
            or ops != [op for op in OPERATIONS if op in ops]):
        raise ValueError("NATIVE_INVENTORY_OPERATION_CONTRACT_INVALID")


def _conversion_ports(plan):
    from .conversion_action_view import conversion_action_views, conversion_port_receipt
    views = conversion_action_views(getattr(plan, "typed_plan_ir", {}),
        plan.structured_sections, getattr(plan, "content_design", {}), plan.request_scope,
        include_player_effects=False)
    return {view["behavior_id"]: conversion_port_receipt(action, view)
            for action, view in views.items()}


def _read_only_openers(plan):
    from .source_interaction_partition import PARTITION, validate_partition_rows
    from .source_ui_actions import action_record_identity
    records = plan.structured_sections.get("resources_and_ui", {}).get(
        "specification", {}).get("interactions", ())
    validate_partition_rows(records)
    receipts = plan.request_scope.get("source_ui_behavior_plan", {})
    result = set()
    for row in records:
        partition = row.get(PARTITION, {})
        if partition.get("part") != "open":
            continue
        receipt = receipts.get(action_record_identity(row))
        if receipt and receipt.get("behavior_id"):
            result.add(receipt["behavior_id"])
    return result


def checked_inventory_plan(plan, *, rebind=False):
    saved = getattr(plan, "request_scope", {}).get(KEY, {})
    if not isinstance(saved, dict):
        raise ValueError("NATIVE_INVENTORY_PLAN_INVALID")
    if not saved:
        return {}
    candidates = _candidates(plan)
    if set(saved) - candidates.keys() and not rebind:
        raise ValueError("NATIVE_INVENTORY_BEHAVIOR_DRIFT")
    ports = _conversion_ports(plan)
    openers = _read_only_openers(plan)
    accepted = {}
    for bid, entry in saved.items():
        _validate_ops(entry["operations"])
        if bid in openers and entry["operations"]:
            if rebind:
                continue
            raise ValueError("NATIVE_INVENTORY_OPENING_MUTATION_FORBIDDEN: " + bid)
        if bid not in candidates:
            continue
        conversion = entry.get("conversion")
        current = ports.get(bid)
        if (conversion is not None and conversion != current) or (
                not rebind and current is not None and conversion != current):
            if rebind:
                continue
            raise ValueError("NATIVE_CONVERSION_PORT_SOURCE_DRIFT")
        if entry != _receipt(candidates[bid], entry["operations"],
                             _slot_selection(plan.request_scope, bid, entry["operations"]),
                             entry.get("delivery"), conversion):
            if rebind:
                continue
            raise ValueError("NATIVE_INVENTORY_SOURCE_DRIFT")
        accepted[bid] = entry
    return accepted


def bind_inventory_plan(router, plan, version):
    if router is None or not version.startswith("26."):
        return plan
    old = checked_inventory_plan(plan, rebind=True)
    candidates = _candidates(plan)
    ports = _conversion_ports(plan)
    if not candidates:
        return plan
    from .autonomous_native_partition import break_owner
    openers = _read_only_openers(plan)
    result = {}
    for bid, row in candidates.items():
        if bid in openers:
            if row.get("state_writes") or row.get("runtime_state_writes"):
                raise ValueError("SOURCE_OPENING_STAGE_WRITE_CONFLICT: " + bid)
            result[bid] = _receipt(row, [])
            continue
        # The source partition already proves an explicit native inventory
        # output. Do not ask a second model to omit that mandatory effect.
        if break_owner(plan.request_scope, bid) is not None:
            # A completed native removal cannot be undone by refusing an
            # output because the receiver's inventory is full.
            result[bid] = _receipt(row, ["grant_inventory"], delivery="overflow_drop")
            continue
        if bid in ports:
            # A source-owned directed conversion already owns both ports.
            # Only the independently specified delivery policy is semantic.
            conversion = ports[bid]
            operations = ["consume_inventory", "grant_inventory"]
            previous = old.get(bid, {})
            delivery = previous.get("delivery")
            if delivery is None:
                schema = {"type": "object", "properties": {
                    "delivery": {"type": "string", "enum": list(DELIVERIES)}},
                    "required": ["delivery"], "additionalProperties": False}
                answer = router.generate_structured_data("planner", [
                    {"role": "system", "content": (
                        "Select the approved output capacity policy only. Choose overflow_drop "
                        "if the original effect permits excess items to be dropped, otherwise inventory_only.")},
                    {"role": "user", "content": json.dumps({"behavior": row}, ensure_ascii=False)}],
                    data_name="bind_native_output_delivery_" + bid, parameters=schema)
                Draft202012Validator(schema).validate(answer)
                delivery = answer["delivery"]
            result[bid] = _receipt(row, operations, _slot_selection(plan.request_scope, bid, operations),
                                   delivery, conversion)
            continue
        if bid in old:
            previous = old[bid]
            if "grant_inventory" not in previous["operations"] or "delivery" in previous:
                result[bid] = previous
                continue
            schema = {"type": "object", "properties": {
                "delivery": {"type": "string", "enum": list(DELIVERIES)}},
                "required": ["delivery"], "additionalProperties": False}
            answer = router.generate_structured_data("planner", [
                {"role": "system", "content": (
                    "Bind the existing output's capacity policy. overflow_drop only if the "
                    "approved effect allows delivery of excess output as item entities; "
                    "inventory_only requires sufficient inventory before committing. "
                    "Do not change inputs, counts or output identities.")},
                {"role": "user", "content": json.dumps({"behavior": row}, ensure_ascii=False)}],
                data_name="bind_native_output_delivery_" + bid, parameters=schema)
            Draft202012Validator(schema).validate(answer)
            result[bid] = _receipt(row, previous["operations"], previous.get("slot_selection"),
                                   answer["delivery"])
            continue
        from .model_finite_selection import membership_schema, selected_members
        schema = {"type": "object", "properties": {"operations": membership_schema(OPERATIONS),
                      "delivery": {"type": "string", "enum": list(DELIVERIES)}},
                  "required": ["operations", "delivery"], "additionalProperties": False}
        response = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Classify the ORIGINAL server effect's mandatory player inventory transfers. "
                "Each operation has one boolean selection port: true includes it, false excludes it. "
                "Select consume_held only when the original action consumes the actual held stack "
                "(not another matching item elsewhere), consume_inventory for requested ingredient "
                "stacks in main inventory, grant_inventory for item outputs delivered to inventory. "
                "Each selected operation may transfer a typed list of stacks. All selected inputs "
                "and outputs form one atomic transaction. Insufficient input rejects without changes. "
                "Choose overflow_drop only for an output explicitly allowed to become item entities "
                "when inventory capacity is insufficient, otherwise inventory_only. "
                "Do not select a mutation "
                "for a read-only display, inventory check, passive observation, equipment change, "
                "world-only drop or unrelated action. Do not invent item IDs, Java or counts.")},
            {"role": "user", "content": json.dumps({"behavior": row}, ensure_ascii=False)}],
            data_name="select_native_inventory_transaction_" + bid, parameters=schema)
        Draft202012Validator(schema).validate(response)
        ops = selected_members(OPERATIONS, response["operations"])
        result[bid] = _receipt(row, ops, _slot_selection(plan.request_scope, bid, ops),
                               response["delivery"] if "grant_inventory" in ops else None)
    if result == plan.request_scope.get(KEY, {}):
        return plan
    return replace(plan, request_scope={**deepcopy(plan.request_scope), KEY: result})


def inventory_required(plan):
    return any(r["operations"] for r in checked_inventory_plan(plan).values())


def feature_inventory_bindings(plan, requirements):
    return {bid: r for bid, r in checked_inventory_plan(plan).items()
            if r["operations"] and r["requirement_id"] in requirements}


_STACKS = "java.util.List<net.minecraft.world.item.ItemStack>"
_PLAYER = "net.minecraft.world.entity.player.Player"
_HAND = "net.minecraft.world.InteractionHand"


def _direct_operands(plan):
    for op in plan["operations"]:
        if op == "consume_held":
            yield [_HAND + " hand", "int heldCount"], "stageHeldConsume", "hand, heldCount"
        elif op == "consume_inventory":
            if plan.get("slot_selection"):
                yield [_STACKS + " inputs", "java.util.List<Integer> slots"], "stageSelectedInventoryConsume", "inputs, slots"
            else:
                yield [_STACKS + " inputs"], "stageInventoryConsume", "inputs"
        elif op == "grant_inventory":
            yield [_STACKS + " outputs"], _grant_method(plan), "outputs"


def _direct_transfer(plan, owner, methods, number):
    """Never encode a missing operand as a request for zero items."""
    params = [_PLAYER + " actor"]
    stages = []
    for arguments, method, values in _direct_operands(plan):
        if method not in methods:
            return None
        params.extend(arguments)
        stages.append(f"{owner}.{method}({values})")
    if not stages or not {"runInventoryCallback", "commitInventoryStage"} <= methods:
        return None
    params.append("java.util.function.BooleanSupplier finish")
    signature = f"boolean applyTransfer{number}(" + ", ".join(params) + ")"
    stages.extend([owner + ".commitInventoryStage()", "finish.getAsBoolean()"])
    body = "\n            && ".join(stages)
    return signature, (f"private static {signature} {{\n"
                       f"    return {owner}.runInventoryCallback(actor, () ->\n"
                       f"            {body});\n}}")


def _direct_plan(row, contracts):
    plan = contracts.get(row.get("behavior_id"))
    if not plan or plan.get("conversion"):
        # Conversion tables have their own authoritative input/output producer.
        return None
    ops = plan["operations"]
    _validate_ops(ops)
    if plan != _receipt(row, ops, plan.get("slot_selection"), plan.get("delivery")):
        return None
    return plan


def direct_transfer_methods(bindings, rows, owner, methods):
    """Share one implementation per distinct set of native operand types."""
    contracts = json.loads(bindings.get(BINDING) or "{}")
    transfers, helpers = {}, {}
    if owner != bindings.get("placed_state_model_owner") or not owner:
        return transfers, ()
    for row in rows:
        plan = _direct_plan(row, contracts)
        if not plan:
            continue
        key = tuple(plan["operations"]), plan.get("delivery"), bool(plan.get("slot_selection"))
        if key not in helpers:
            compiled = _direct_transfer(plan, owner, methods, len(helpers) + 1)
            if not compiled:
                continue
            helpers[key] = compiled
        call, _ = helpers[key]
        transfers[row["behavior_id"]] = {"inventory": plan["operations"], "call": call}
        if plan.get("delivery"):
            transfers[row["behavior_id"]]["delivery"] = plan["delivery"]
    return transfers, tuple(code for _, code in helpers.values())


def resolve_inventory_bindings(bindings, behaviors, state_contracts):
    data = json.loads(bindings.get(BINDING) or "{}")
    if not data:
        return {}
    from .placed_instance_dispatch import OWNER
    model = bindings.get(OWNER)
    if not model or not any(c.get("owner") == model and c.get("inventory_transaction")
                            for c in state_contracts):
        raise ValueError("NATIVE_INVENTORY_TRANSACTION_NOT_MATERIALIZED")
    rows = {r["behavior_id"]: r for r in behaviors}
    runtime_bindings = json.loads(bindings.get("runtime_state_bindings_json") or "{}")
    result = {}
    for bid, receipt in data.items():
        _validate_ops(receipt["operations"])
        row = rows.get(bid)
        if row is None or receipt != _receipt(row, receipt["operations"], receipt.get("slot_selection"),
                receipt.get("delivery"), receipt.get("conversion")) or not receipt["operations"]:
            raise ValueError("NATIVE_INVENTORY_SOURCE_DRIFT")
        if receipt.get("slot_selection"):
            plans = json.loads(bindings.get("source_ui_behavior_plan_json") or "{}")
            expected = _slot_selection({"source_ui_behavior_plan": plans}, bid, receipt["operations"])
            if receipt["slot_selection"] != expected:
                raise ValueError("NATIVE_INVENTORY_SELECTION_SOURCE_DRIFT")
        effects = None
        if receipt.get("conversion"):
            from .conversion_action_view import conversion_port_receipt
            conversion = receipt["conversion"]
            view = json.loads(bindings.get("source_conversion_action_views_json") or "{}").get(
                conversion["action_id"])
            if (not view or view["behavior_id"] != bid
                    or conversion_port_receipt(conversion["action_id"], view) != conversion):
                raise ValueError("NATIVE_CONVERSION_RUNTIME_PORT_DRIFT")
            effects = view.get("player_effects")
        # No arbitrary native effect may share the reversible inventory
        # backend. Dedicated reversible participants are required first.
        # Native inventory aliases are the same platform-owned collection,
        # not a new unmaterialized state writer.
        result[bid] = {**receipt, "state_owner": model,
                       **materialized_writes(row, runtime_bindings, effects, receipt["operations"]),
                       **({"player_effects": effects} if effects else {})}
    return result


def actor_expression(api, inputs):
    from .host_callback_state_context import _receivers, _getter, _PLAYERS, _SOURCES
    players = _receivers(api, inputs, _PLAYERS[:1])
    sources = [(kind, name) for kind, name in inputs if kind == _SOURCES[0]]
    if len(players) + len(sources) != 1:
        raise ValueError("NATIVE_INVENTORY_ACTOR_ABI_REQUIRED")
    if players:
        return players[0][1]
    kind, name = sources[0]
    getter = _getter(api, kind, ("getPlayer",), _PLAYERS[:1])
    if getter is None:
        raise ValueError("NATIVE_INVENTORY_COMMAND_ACTOR_ABI_REQUIRED")
    return f"({name} == null ? null : {name}.{getter[0]}())"


def conversion_inventory_stages(plan, parameters, runtime_inputs):
    conversion = plan["conversion"]
    key_index, slot_index = conversion["key_parameter"], conversion["slot_parameter"]
    if (not 0 < key_index < len(parameters) or not 0 < slot_index < len(parameters)
            or key_index == slot_index
            or parameters[0][0] != "net.minecraft.commands.CommandSourceStack"
            or any(parameters[i][0] != "java.lang.String" for i in (key_index, slot_index))):
        raise ValueError("NATIVE_CONVERSION_CALLBACK_ABI_DRIFT")
    tables = [r["name"] for r in runtime_inputs if r.get("observation") == conversion["source_name"]
              and r.get("type") == "java.util.Map"]
    if len(tables) != 1 or ("java.util.Map", tables[0]) not in parameters:
        raise ValueError("NATIVE_CONVERSION_SOURCE_TABLE_PORT_REQUIRED")
    owner = plan["state_owner"]
    package = owner.rsplit(".", 1)[0]
    action, key, slots, table = json.dumps(conversion["action_id"]), parameters[key_index][1], parameters[slot_index][1], tables[0]
    source = parameters[0][1]
    inputs = package + ".AuthoredActionTransport.conversionInputs(" + ", ".join(
        (action, source, key, slots, table)) + ")"
    output = package + ".AuthoredActionTransport.conversionOutput(" + ", ".join((action, key, table)) + ")"
    stages = ["if (!(" + owner + ".stageSelectedInventoryConsume(" + inputs + ", "
              + package + ".AuthoredActions.selectionSlots(" + slots + ")))) return false;",
              "if (!(" + owner + "." + _grant_method(plan) + "(" + output + "))) return false;"]
    if plan.get("player_effects"):
        effect = package + ".AuthoredActionTransport.conversionEffects(" + ", ".join((action, source, key, table)) + ")"
        stages.append("if (!(" + owner + ".stagePlayerEffects(" + effect + "))) return false;")
    return stages


def render_inventory_stages(router, scoped, *, frame, backend, data_name):
    plan = frame["host_inventory_transaction"]
    owner = plan["state_owner"]
    from .host_verified_callback_ops import _callback_parameters
    parameters = _callback_parameters(frame)
    if plan.get("conversion"):
        return conversion_inventory_stages(plan, parameters, frame.get("host_runtime_value_inputs", ()))
    if backend is None:
        raise ValueError("NATIVE_INVENTORY_TYPED_VALUES_REQUIRED")
    result = []
    for op in plan["operations"]:
        if op == "consume_held":
            hand = [name for kind, name in parameters if kind == "net.minecraft.world.InteractionHand"]
            if len(hand) != 1:
                raise ValueError("NATIVE_INVENTORY_HELD_HAND_ABI_REQUIRED")
            value = backend.value(router, scoped, data_name=data_name + "_consume_held",
                frame=frame, java_type="int", purpose="Compute the exact positive quantity consumed from the original held item.")
            expression = owner + ".stageHeldConsume(" + hand[0] + ", " + value + ")"
        else:
            value = backend.value(router, scoped, data_name=data_name + "_" + op,
                frame=frame, java_type="java.util.List<net.minecraft.world.item.ItemStack>",
                purpose=("Compute the exact original required input item stacks, with positive counts."
                         if op == "consume_inventory" else
                         "Compute the exact original output item stacks, with positive counts."))
            selection = plan.get("slot_selection") if op == "consume_inventory" else None
            if selection:
                index = selection["parameter_index"]
                if index >= len(parameters) or parameters[index][0] != "java.lang.String":
                    raise ValueError("NATIVE_INVENTORY_SLOT_PARAMETER_ABI_DRIFT")
                action_owner = owner.rsplit(".", 1)[0] + ".AuthoredActions"
                expression = (owner + ".stageSelectedInventoryConsume(" + value + ", "
                              + action_owner + ".selectionSlots(" + parameters[index][1] + "))")
            else:
                method = "stageInventoryConsume" if op == "consume_inventory" else _grant_method(plan)
                expression = owner + "." + method + "(" + value + ")"
        result.append("if (!(" + expression + ")) return false;")
    return result


def wrap_inventory_dispatch(plan, event, api, names, body, results, *, after_success=""):
    actor = actor_expression(api, list(zip(event["parameters"], names, strict=True)))
    applied = "__mmmInventoryApplied"
    code = [f"final boolean {applied} = {plan['state_owner']}.runInventoryCallback({actor}, () -> {{",
            body, "});"]
    if after_success:
        code.append("if (" + applied + ") {\n" + after_success + "\n}")
    if results:
        code.append(f"return {applied} ? {results['handled']} : {results['unhandled']};")
    return "\n".join(code)


def _native_guard(raw, node, owner, names):
    from .java_region_parser import _text
    if node.type != "if_statement" or node.child_by_field_name("alternative") is not None:
        return None
    consequence = node.child_by_field_name("consequence")
    if consequence is None or consequence.type != "return_statement":
        return None
    if "".join(_text(raw, consequence).split()) != "returnfalse;":
        return None
    condition = node.child_by_field_name("condition")
    while condition is not None and condition.type == "parenthesized_expression":
        condition = condition.named_children[0]
    if condition is None or condition.type != "unary_expression" or not _text(raw, condition).startswith("!"):
        return None
    call = condition.child_by_field_name("operand") or condition.named_children[-1]
    while call is not None and call.type == "parenthesized_expression":
        call = call.named_children[0]
    if call is None or call.type != "method_invocation":
        return None
    receiver, name = call.child_by_field_name("object"), call.child_by_field_name("name")
    if receiver is None or name is None or _text(raw, receiver) != owner or _text(raw, name) not in names:
        return None
    return _text(raw, name)


def strip_host_guards(source, frame):
    """The host may admit only its own exact guards, never model-written raw state calls."""
    from .java_region_parser import _parse, _text, class_body_token_identity
    expected = frame.get("host_native_transaction_guards")
    if expected is None:
        return source
    raw, root = _parse("class MmmNativeGuardProof {\n" + source + "\n}")
    cls = root.named_children[0]
    methods = [n for n in cls.child_by_field_name("body").named_children if n.type == "method_declaration"]
    if len(methods) != 1:
        raise ValueError("NATIVE_INVENTORY_MEMBER_DRIFT")
    owner = frame["host_inventory_transaction"]["state_owner"]
    names = {"stageHeldConsume", "stageInventoryConsume", "stageSelectedInventoryConsume",
             "stageInventoryGrant", "stageInventoryGrantOrDrop", "stagePlayerEffects", "commitInventoryStage"}
    def identity(text):
        return class_body_token_identity("void guard() {" + text + "}")
    guards = [n for n in methods[0].child_by_field_name("body").named_children
              if _native_guard(raw, n, owner, names)]
    if [identity(_text(raw, n)) for n in guards] != [identity(x) for x in expected]:
        raise ValueError("NATIVE_INVENTORY_HOST_GUARD_DRIFT")
    start = len("class MmmNativeGuardProof {\n".encode())
    data = source.encode()
    for n in reversed(guards):
        a,b = n.start_byte-start,n.end_byte-start
        data = data[:a] + data[b:]
    return data.decode()


def verify_inventory_handlers(source, plans, events, api, *, placed=()):
    """Replay checks real handler/owner/ordered staged operations, not a receipt flag."""
    if not plans:
        return
    import hashlib
    from .java_region_parser import _parse, _text, _walk_named
    from .placed_instance_dispatch import operation_body
    from .source_runtime_values import _reachable_handler_nodes
    raw, root = _parse(source)
    methods = {}
    for n in _walk_named(root):
        if n.type == "method_declaration" and n.child_by_field_name("name") is not None:
            methods.setdefault(_text(raw,n.child_by_field_name("name")),[]).append(n)
    names = {"consume_held":"stageHeldConsume","consume_inventory":"stageInventoryConsume",
             "grant_inventory":"stageInventoryGrant"}
    for bid, plan in plans.items():
        suffix = hashlib.sha256(bid.encode()).hexdigest()[:20]
        pair = [methods.get(prefix+suffix,[]) for prefix in ("handleBehavior","applyBehavior")]
        if any(len(m)!=1 for m in pair):
            raise ValueError("NATIVE_INVENTORY_HANDLER_DRIFT: "+bid)
        handler,effect = [m[0] for m in pair]
        op = operation_body(raw,handler)
        if op == handler.child_by_field_name("body"):
            raise ValueError("NATIVE_INVENTORY_DISPATCH_MISSING: "+bid)
        event = events[bid]
        actor = actor_expression(api,[(t,_text(raw,p.child_by_field_name("name"))) for t,p in
                      zip(event["parameters"],handler.child_by_field_name("parameters").named_children,strict=True)])
        calls = [n for n in _walk_named(handler.child_by_field_name("body"))
                 if n.type == "method_invocation" and n.child_by_field_name("name") is not None
                 and _text(raw,n.child_by_field_name("name"))=="runInventoryCallback"]
        if len(calls)!=1:
            raise ValueError("NATIVE_INVENTORY_WRAPPER_COUNT")
        call = calls[0]
        ports = call.child_by_field_name("arguments").named_children
        if (_text(raw,call.child_by_field_name("object"))!=plan["state_owner"] or len(ports)!=2
                or "".join(_text(raw,ports[0]).split())!="".join(actor.split())
                or ports[1].type!="lambda_expression"):
            raise ValueError("NATIVE_INVENTORY_ACTOR_DRIFT")
        reachable = {_text(raw,n.child_by_field_name("name")) for n in _reachable_handler_nodes(raw,op)
                     if n.type=="method_invocation" and n.child_by_field_name("name") is not None}
        if not {"matchesBehavior"+suffix,"applyBehavior"+suffix} <= reachable:
            raise ValueError("NATIVE_INVENTORY_EFFECT_DISCONNECTED")
        statements=effect.child_by_field_name("body").named_children
        guards=[]
        for i,n in enumerate(statements):
            name=_native_guard(raw,n,plan["state_owner"],set(names.values())|{"stageSelectedInventoryConsume", "stageInventoryGrantOrDrop", "stagePlayerEffects", "commitInventoryStage"})
            if name:
                guards.append((i,name))
        expected=[("stageSelectedInventoryConsume" if op == "consume_inventory" and plan.get("slot_selection")
                   else _grant_method(plan) if op == "grant_inventory"
                   else names[op]) for op in plan["operations"]]+(
                       ["stagePlayerEffects"] if plan.get("player_effects") else [])+["commitInventoryStage"]
        if [name for _,name in guards]!=expected:
            raise ValueError("NATIVE_INVENTORY_STAGE_ORDER_DRIFT")
        commit=guards[-1][0]
        # The commit is before the checked physical world mutation and after
        # all canonical state writes; there can be no deferred inventory call.
        for i,n in enumerate(statements):
            for child in _walk_named(n):
                if child.type!="method_invocation" or child.child_by_field_name("name") is None:
                    continue
                name=_text(raw,child.child_by_field_name("name"))
                if name.startswith("writeState_") and i>=commit:
                    raise ValueError("NATIVE_INVENTORY_STATE_AFTER_COMMIT")
                if bid in placed and name in {"setBlock","setBlockAndUpdate","removeBlock","destroyBlock"} and i<=commit:
                    raise ValueError("NATIVE_INVENTORY_WORLD_BEFORE_COMMIT")
