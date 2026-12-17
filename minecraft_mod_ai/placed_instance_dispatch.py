"""Compile the host-owned synchronous placed-state boundary.

Physical positions are derived exclusively from an inspected callback ABI.
The host calls the actual registry owner and canonical state transaction.
The model cannot choose a different storage key or bypass the native result.
"""
from __future__ import annotations

import hashlib
import json
import re

from .placed_instance_plan import BINDING, MODES, POSITIONS, _source, _digest
from .placed_instance_state_runtime import validate_fields
from .host_callback_state_context import (
    _receivers, _LEVELS, _world_dimension, _getter, _BLOCK_POSITIONS, _BLOCK_HITS,
)
from .java_operation_ir import parameter_types

POSITION = "__mmmPlacedPos"
WORLD = "__mmmPlacedLevel"
APPLIED = "__mmmPlacedApplied"
IDENTITY = "__mmmPlacedIdentity"
OWNER = "placed_state_model_owner"
_FQCN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def resolve_placed_receipts(bindings, behaviors, owners, state_contracts=()):
    receipts = json.loads(bindings.get(BINDING) or "{}")
    if not receipts:
        return {}
    model = bindings.get(OWNER, "")
    if not _FQCN.fullmatch(model) or not model.endswith(".AuthoredStateModel"):
        raise ValueError("PLACED_STATE_MODEL_OWNER_REQUIRED")
    if not any(c.get("owner") == model and c.get("placed_transaction")
               for c in state_contracts):
        raise ValueError("PLACED_STATE_MODEL_TRANSACTION_NOT_MATERIALIZED")
    rows = {r["behavior_id"]: r for r in behaviors}
    variables = json.loads(bindings.get("shared_state_contract_json") or "{}").get(
        "specification", {}).get("variables", ())
    result = {}
    for bid, item in receipts.items():
        row = rows.get(bid)
        fields = list(validate_fields(item["fields"], variables))
        blocks = [bindings["mod_id"] + ":" + b for b in item["blocks"]]
        matches = [o for o in owners.values()
                   if sorted(o.get("block_ids") or [o.get("block_id")]) == sorted(blocks)]
        if (row is None or item["source_sha256"] != _digest(_source(row))
                or row["requirement_id"] != item["requirement_id"]
                or item["mode"] not in MODES or item["position"] not in POSITIONS
                or (item["mode"] != "create" and item["position"] != "callback_block")
                or item["fields"] != fields or len(matches) != 1
                or item["accesses"] != sorted(set(fields).intersection(
                    (*row.get("state_reads", ()), *row.get("state_writes", ()))))
                or not set(item["reads"]) <= set(row.get("state_reads", ()))):
            raise ValueError("PLACED_STATE_MATERIALIZED_CONTRACT_DRIFT: " + bid)
        if item["mode"] in {"create", "remove"} and "block.state" not in row.get("runtime_state_writes", ()):
            raise ValueError("PLACED_STATE_NATIVE_TRANSITION_REQUIRED: " + bid)
        if item["mode"] == "after_remove" and item.get("restore_substrate") != (
                "block.state" in row.get("runtime_state_writes", ())):
            raise ValueError("PLACED_STATE_SUBSTRATE_CONTRACT_DRIFT")
        registry = matches[0]["owner"]
        if not _FQCN.fullmatch(registry):
            raise ValueError("PLACED_STATE_REGISTRY_IDENTITY_INVALID")
        result[bid] = {**item, "registry": registry, "state_owner": model}
    from .block_instance_sampling_runtime import verify_materialized_links
    verify_materialized_links(bindings, rows, result, variables)
    return result


def _method(api, owner, name, params, returns):
    return any(member.get("kind") == "METHOD" and member.get("name") == name
               and not member.get("static") and not member.get("throws")
               and parameter_types(member) == list(params)
               and member.get("return_type") == returns
               for _, member in api._member_options(owner))


def resolve_target(api, inputs, position):
    if position not in POSITIONS:
        raise ValueError("PLACED_STATE_POSITION_MODE_INVALID")
    if len(set(name for _, name in inputs)) != len(inputs):
        raise ValueError("PLACED_STATE_INPUT_AMBIGUITY")
    worlds = _receivers(api, inputs, _LEVELS)
    direct = [(kind, name) for kind, name in inputs if kind in _BLOCK_POSITIONS]
    hits = [(kind, name) for kind, name in inputs if kind in _BLOCK_HITS]
    if len(worlds) != 1 or len(direct) > 1 or len(hits) > 1 or not (direct or hits):
        raise ValueError("PLACED_STATE_TARGET_PORT_REQUIRED")
    world_kind, receiver = worlds[0]
    dimension = _world_dimension(api, world_kind, receiver)
    if dimension is None:
        raise ValueError("PLACED_STATE_DIMENSION_ABI_REQUIRED")
    guards = []
    hit_position = None
    if hits:
        hit_kind, hit = hits[0]
        getter = _getter(api, hit_kind, ("getBlockPos",), _BLOCK_POSITIONS)
        if getter is None:
            raise ValueError("PLACED_STATE_HIT_POSITION_ABI_REQUIRED")
        hit_position = f"{hit}.{getter[0]}()"
        guards.extend([hit + " == null", hit_position + " == null"])
    if direct:
        kind, coordinate = direct[0]
        guards.append(coordinate + " == null")
        if hits:
            if getter[1] != kind:
                raise ValueError("PLACED_STATE_TARGET_TYPE_DRIFT")
            guards.append("!" + coordinate + ".equals(" + hit_position + ")")
    else:
        kind, coordinate = getter[1], hit_position
    if _getter(api, kind, ("asLong",), ("long",)) is None:
        raise ValueError("PLACED_STATE_PACKED_POSITION_ABI_REQUIRED")
    if position == "above_callback_block":
        if not _method(api, kind, "above", (), kind):
            raise ValueError("PLACED_STATE_ABOVE_POSITION_ABI_REQUIRED")
        coordinate += ".above()"
    elif position == "hit_face_adjacent":
        if not hits:
            raise ValueError("PLACED_STATE_HIT_DIRECTION_REQUIRED")
        direction = _getter(api, hit_kind, ("getDirection",), ("net.minecraft.core.Direction",))
        if direction is None or not _method(api, kind, "relative", (direction[1],), kind):
            raise ValueError("PLACED_STATE_ADJACENT_POSITION_ABI_REQUIRED")
        face = f"{hit}.{direction[0]}()"
        guards.append(face + " == null")
        coordinate += ".relative(" + face + ")"
    return {"world": receiver, "coordinate": coordinate, "dimension": dimension[1],
            "guards": guards, "position_type": kind, "world_type": world_kind}


def target_identity(api, inputs, position):
    target = resolve_target(api, inputs, position)
    world, coord = target["world"], target["coordinate"]
    guards = " || ".join([world + " == null", *target["guards"]])
    return (f'({guards} ? null : {world}.{target["dimension"]} + ":" + {coord}.asLong())',
            "toString()")


def native_block_candidates(api, inputs, plan):
    """Choose only known boolean world mutations on the exact inspected port.

    The block state operand is a typed value to author, not the clicked
    substrate state. Its registered block membership is checked before the
    native mutation. The host supplies the coordinate, receiver and result
    semantics; the planner/coder cannot substitute a different target.
    """
    target = resolve_target(api, inputs, plan["position"])
    kind, state = target["position_type"], "net.minecraft.world.level.block.state.BlockState"
    if plan["mode"] == "create":
        allowed = {("setBlockAndUpdate", (kind, state)),
                   ("setBlock", (kind, state, "int")),
                   ("setBlock", (kind, state, "int", "int"))}
    elif plan["mode"] == "after_remove" and plan.get("restore_substrate"):
        if not _method(api, kind, "below", (), kind):
            raise ValueError("PLACED_STATE_SUBSTRATE_ABI_REQUIRED")
        target["coordinate"] += ".below()"
        allowed = {("setBlockAndUpdate", (kind, state))}
    elif plan["mode"] == "remove":
        # destroyBlock can spawn drops that no inventory compensation can
        # undo. The admitted transition removes a host-owned instance only.
        allowed = {("removeBlock", (kind, "boolean"))}
    else:
        return []
    result, seen = [], set()
    for _, method in api._member_options(target["world_type"]):
        params = tuple(parameter_types(method))
        key = (method.get("name"), params)
        if (key not in allowed or key in seen or method.get("kind") != "METHOD"
                or method.get("static") or method.get("throws")
                or method.get("return_type") != "boolean"):
            continue
        seen.add(key)
        arguments = [{"type": kind, "expression": target["coordinate"]}]
        for java_type in params[1:]:
            arg = {"type": java_type, "expression": (
                "false" if plan["mode"] == "remove" and java_type == "boolean" else None)}
            if java_type == state and plan["mode"] == "create":
                arg["placed_state_validator"] = plan["registry"] + ".requirePlacedBlockState"
            arguments.append(arg)
        result.append({"id": "placed" + str(len(result)), "kind": "typed",
                       "receiver": target["world"], "name": key[0],
                       "signature": target["world_type"] + "#" + key[0] + "(" + ", ".join(params) + ")",
                       "arguments": arguments, "return_type": "boolean", "guarded_boolean": True})
    if not result:
        raise ValueError("PLACED_STATE_NATIVE_WORLD_ABI_REQUIRED")
    return result


def _placed_commit(plan, event, api, names, lines, unhandled):
    from .placed_actor_identity import CAPTURE
    from .host_callback_state_context import _identity
    registry = plan["registry"]
    if not plan.get(CAPTURE):
        return registry + "::commitPlacedState"
    if plan["mode"] != "create":
        raise ValueError("PLACED_ACTOR_CREATE_REQUIRED")
    actor = _identity(api, list(zip(event["parameters"], names, strict=True)), "player")
    if not actor or "__mmmPlacementPlayer" in names:
        raise ValueError("PLACED_ACTOR_SERVER_PLAYER_REQUIRED")
    lines.append(f"final var __mmmPlacementPlayer = {actor[0]};")
    lines.append(f"if (__mmmPlacementPlayer == null) {unhandled}")
    return f"{registry}.createdStateCommit(__mmmPlacementPlayer.{actor[1]})"


def wrap_dispatch(plan, event, api, names, body, results, *, after_success=""):
    inventory = plan.get("inventory")
    if len(names) != len(event["parameters"]) or any(
            not isinstance(n, str) or not _IDENT.fullmatch(n) for n in names):
        raise ValueError("PLACED_STATE_HANDLER_ABI_INVALID")
    if {POSITION, WORLD, APPLIED, IDENTITY}.intersection(names):
        raise ValueError("PLACED_STATE_RESERVED_INPUT")
    target = resolve_target(api, list(zip(event["parameters"], names, strict=True)), plan["position"])
    registry, state = plan["registry"], plan["state_owner"]
    fields = ", ".join(json.dumps(n) for n in plan["fields"])
    unhandled = ("return " + results["unhandled"] + ";") if results else "return;"
    lines = [f"final var {WORLD} = {target['world']};",
             f"if ({WORLD} == null) {unhandled}"]
    if target["guards"]:
        lines.append("if (" + " || ".join(target["guards"]) + ") " + unhandled)
    inventory_prefix = inventory_suffix = ""
    if inventory:
        from .native_inventory_plan import actor_expression
        actor = actor_expression(api, list(zip(event["parameters"], names, strict=True)))
        inventory_prefix = state + ".runInventoryCallback(" + actor + ", () -> "
        inventory_suffix = ")"
    lines.extend([f"final var {POSITION} = {target['coordinate']};",
                  f"final String {IDENTITY} = {WORLD}.{target['dimension']} + \":\" + {POSITION}.asLong();"])
    if plan["mode"] == "after_remove":
        if event.get("event_id") != "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER":
            raise ValueError("PLACED_STATE_REMOVED_EVENT_ABI_REQUIRED")
        old_states = [name for kind, name in zip(event["parameters"], names, strict=True)
                      if kind == "net.minecraft.world.level.block.state.BlockState"]
        old_owners = [name for kind, name in zip(event["parameters"], names, strict=True)
                      if kind == "net.minecraft.world.level.block.entity.BlockEntity"]
        if len(old_states) != 1 or len(old_owners) != 1:
            raise ValueError("PLACED_STATE_REMOVED_OWNER_ABI_REQUIRED")
        wrapper = (f"{registry}.runRemovedInstance({WORLD}, {POSITION}, "
                   f"{old_states[0]}, {old_owners[0]}, {str(bool(plan.get('restore_substrate'))).lower()},")
        locate = old_owners[0]
    else:
        wrapper = f"{registry}.runPlacedWorldSnapshot({WORLD}, {POSITION}, {json.dumps(plan['mode'])},"
        locate = f"{registry}.placedStateOwner({WORLD}, {POSITION})"
    commit = _placed_commit(plan, event, api, names, lines, unhandled)
    lines.extend([f"final boolean {APPLIED} = {wrapper}",
                  f"    () -> {inventory_prefix}{state}.runPlacedState({IDENTITY}, {json.dumps(plan['mode'])},",
                  f"    java.util.Set.of({fields}), () -> {locate},",
                  f"    {registry}::snapshotPlacedState, {commit}, () -> {{",
                  body, "}))" + inventory_suffix + ";"])
    if after_success:
        lines.append("if (" + APPLIED + ") {\n" + after_success + "\n}")
    if results:
        lines.append(f"return {APPLIED} ? {results['handled']} : {results['unhandled']};")
    return "\n".join(lines)


def _statements(node):
    return [n for n in node.named_children if n.type not in {"line_comment", "block_comment"}]


def operation_body(raw, handler):
    """Unwrap ONLY the fixed synchronous host transaction, never arbitrary lambdas."""
    from .java_region_parser import _text
    body = handler.child_by_field_name("body")
    if body is None:
        return body
    matches = []
    for statement in _statements(body):
        if statement.type != "local_variable_declaration":
            continue
        for node in statement.named_children:
            if node.type != "variable_declarator":
                continue
            name = node.child_by_field_name("name")
            if name is not None and _text(raw, name) in {APPLIED, "__mmmInventoryApplied"}:
                matches.append(node.child_by_field_name("value"))
    if not matches:
        return body
    if len(matches) != 1 or matches[0] is None or matches[0].type != "method_invocation":
        raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
    call = matches[0]
    member = call.child_by_field_name("name")
    if member is not None and _text(raw, member) in {"runPlacedWorldSnapshot", "runRemovedInstance"}:
        ports = _statements(call.child_by_field_name("arguments"))
        expected = 4 if _text(raw, member) == "runPlacedWorldSnapshot" else 6
        if len(ports) != expected or ports[-1].type != "lambda_expression":
            raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
        call = ports[-1].child_by_field_name("body")
        if call is None or call.type != "method_invocation":
            raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
    member = call.child_by_field_name("name")
    if member is not None and _text(raw, member) == "runInventoryCallback":
        owner = call.child_by_field_name("object")
        ports = _statements(call.child_by_field_name("arguments"))
        if (owner is None or not _text(raw, owner).endswith(".AuthoredStateModel")
                or len(ports) != 2 or ports[-1].type != "lambda_expression"):
            raise ValueError("NATIVE_INVENTORY_DISPATCH_DRIFT")
        inner = ports[-1].child_by_field_name("body")
        if inner is not None and inner.type == "block":
            return inner
        if inner is None or inner.type != "method_invocation":
            raise ValueError("NATIVE_INVENTORY_DISPATCH_DRIFT")
        call = inner
    owner, name, args = (call.child_by_field_name(k) for k in ("object", "name", "arguments"))
    if (owner is None or name is None or args is None
            or not _text(raw, owner).endswith(".AuthoredStateModel")
            or _text(raw, name) != "runPlacedState"):
        raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
    ports = _statements(args)
    if len(ports) != 7 or ports[-1].type != "lambda_expression":
        raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
    operation = ports[-1].child_by_field_name("body")
    if operation is None or operation.type != "block":
        raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT")
    return operation


def verify_native_transition(raw, effect, plan, event, api):
    """A compiler repair cannot substitute a different physical target.

    Check the actual top-level guard, exact receiver/coordinate operands,
    inspected method arity and registry admission of the placed BlockState.
    An invocation inside a string, a dead lambda or a return after failure
    is not a native transition receipt.
    """
    from .java_region_parser import _parse, _text
    if plan["mode"] == "update" or (plan["mode"] == "after_remove" and not plan.get("restore_substrate")):
        return
    names = [_text(raw, p.child_by_field_name("name"))
             for p in _statements(effect.child_by_field_name("parameters"))]
    callback_names = names[:len(event["parameters"])]
    candidates = native_block_candidates(api, list(zip(event["parameters"], callback_names, strict=True)), plan)
    body = effect.child_by_field_name("body")
    if body is None:
        raise ValueError("PLACED_STATE_NATIVE_EFFECT_BODY_MISSING")

    def tokens(data, node):
        if node is None or node.type in {"line_comment", "block_comment"}:
            return ()
        if node.type == "parenthesized_expression" and len(_statements(node)) == 1:
            return tokens(data, _statements(node)[0])
        if not node.child_count:
            return (node.type, _text(data, node))
        return (node.type, tuple(x for c in node.children if (x := tokens(data, c))))

    def expression_tokens(source):
        data, tree = _parse("class Probe { Object v() { return " + source + "; } }")
        cls = next(n for n in tree.named_children if n.type == "class_declaration")
        method = next(n for n in cls.child_by_field_name("body").named_children
                      if n.type == "method_declaration")
        ret = next(n for n in method.child_by_field_name("body").named_children
                   if n.type == "return_statement")
        return tokens(data, _statements(ret)[0])

    known = []
    for candidate in candidates:
        known.append((candidate,
                      expression_tokens(candidate["receiver"]),
                      expression_tokens(candidate["arguments"][0]["expression"])))
    accepted = 0
    for statement in _statements(body):
        if statement.type in {"return_statement", "throw_statement"}:
            break
        if statement.type != "if_statement" or statement.child_by_field_name("alternative") is not None:
            continue
        consequence = statement.child_by_field_name("consequence")
        if (consequence is None or consequence.type != "return_statement"
                or re.sub(r"\s+", "", _text(raw, consequence)) != "returnfalse;"):
            continue
        condition = statement.child_by_field_name("condition")
        while condition is not None and condition.type == "parenthesized_expression":
            condition = _statements(condition)[0]
        if condition is None or condition.type != "unary_expression" or not _text(raw, condition).startswith("!"):
            continue
        call = condition.child_by_field_name("operand")
        if call is None:
            parts = _statements(condition)
            call = parts[-1] if parts else None
        while call is not None and call.type == "parenthesized_expression":
            call = _statements(call)[0]
        if call is None or call.type != "method_invocation":
            continue
        receiver, member, arguments = (call.child_by_field_name(k) for k in ("object", "name", "arguments"))
        if receiver is None or member is None or arguments is None:
            continue
        values = _statements(arguments)
        for candidate, expected_receiver, expected_pos in known:
            if (_text(raw, member) != candidate["name"]
                    or tokens(raw, receiver) != expected_receiver
                    or len(values) != len(candidate["arguments"])
                    or tokens(raw, values[0]) != expected_pos):
                continue
            if plan["mode"] == "remove" and _text(raw, values[1]).strip() != "false":
                continue
            if plan["mode"] == "create":
                validator = values[1]
                if validator.type != "method_invocation":
                    continue
                obj, name, args = (validator.child_by_field_name(k) for k in ("object", "name", "arguments"))
                if (obj is None or name is None or args is None
                        or _text(raw, obj) != plan["registry"]
                        or _text(raw, name) != "requirePlacedBlockState"
                        or len(_statements(args)) != 1):
                    continue
            accepted += 1
            break
    if accepted != 1:
        raise ValueError("PLACED_STATE_NATIVE_TRANSITION_GUARD_DRIFT")


def verify_placed_handlers(source, plans, events, behaviors, api):
    """Reconstruct the immutable wrapper from the actual registered event."""
    if not plans:
        return
    from .java_region_parser import _parse, _text, _walk_named
    from .block_instance_day_cadence import daily_mode, render_daily_guard
    raw, tree = _parse(source)
    methods = {}
    for n in _walk_named(tree):
        if n.type == "method_declaration" and n.child_by_field_name("name") is not None:
            methods.setdefault(_text(raw, n.child_by_field_name("name")), []).append(n)
    rows = {r["behavior_id"]: r for r in behaviors}
    def identity(data, node, skip=None):
        if node == skip:
            return ("host_operation",)
        if node.type in {"line_comment", "block_comment"}:
            return ()
        if not node.child_count:
            return (node.type, _text(data, node))
        return (node.type, tuple(x for c in node.children if (x := identity(data, c, skip))))
    for bid, plan in plans.items():
        event = events[bid]
        suffix = hashlib.sha256(bid.encode()).hexdigest()[:20]
        handler = methods.get("handleBehavior" + suffix, ())
        if len(handler) != 1:
            raise ValueError("PLACED_STATE_HANDLER_MISSING: " + bid)
        handler = handler[0]
        ports = _statements(handler.child_by_field_name("parameters"))
        names = [_text(raw, p.child_by_field_name("name")) for p in ports]
        actual = handler.child_by_field_name("body")
        op = operation_body(raw, handler)
        if op == actual:
            raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_MISSING: " + bid)
        # Results are chosen separately from inspected callback result fields.
        # Read them from the actual terminal ternary; no effect is allowed
        # to occur there. Existing callback result admission checks the type.
        results = {}
        statements = _statements(actual)
        if event["return_type"] != "void":
            ret = statements[-1]
            expression = next(iter(ret.named_children), None)
            if ret.type != "return_statement" or expression is None or expression.type != "ternary_expression":
                raise ValueError("PLACED_STATE_RESULT_DRIFT: " + bid)
            if _text(raw, expression.child_by_field_name("condition")) != APPLIED:
                raise ValueError("PLACED_STATE_RESULT_DRIFT: " + bid)
            results = {"handled": _text(raw, expression.child_by_field_name("consequence")),
                       "unhandled": _text(raw, expression.child_by_field_name("alternative"))}
            if any(not re.fullmatch(r"(?:[A-Za-z_$][A-Za-z0-9_$.]*|true|false|0|1)", v)
                   for v in results.values()):
                raise ValueError("PLACED_STATE_RESULT_NOT_VALUE")
        prefix = render_daily_guard(rows[bid], event, names) if daily_mode(rows[bid], event) else ""
        # Completion/bridge notifications are generated after commit by the
        # host. Permit only their exact success guard here; all source
        # producer and effect coverage remains separately checked.
        tail = ""
        index = -2 if results else -1
        if statements[index].type == "if_statement":
            candidate = statements[index]
            condition = candidate.child_by_field_name("condition")
            if re.sub(r"\s+", "", _text(raw, condition)) == "(" + APPLIED + ")":
                consequence = candidate.child_by_field_name("consequence")
                if consequence.type != "block" or candidate.child_by_field_name("alternative") is not None:
                    raise ValueError("PLACED_STATE_COMPLETION_DRIFT")
                tail = _text(raw, consequence)[1:-1]
        expected = prefix + wrap_dispatch(plan, event, api, names, "return true;", results, after_success=tail)
        probe_raw, probe_tree = _parse("class Probe { void p() {" + expected + "} }")
        probe = next(n for n in _walk_named(probe_tree) if n.type == "method_declaration")
        if identity(raw, actual, op) != identity(probe_raw, probe.child_by_field_name("body"),
                                                operation_body(probe_raw, probe)):
            raise ValueError("PLACED_STATE_DISPATCH_WRAPPER_DRIFT: " + bid)
        # The operation must call both original methods in a reachable path.
        from .source_runtime_values import _reachable_handler_nodes
        calls = {_text(raw, n.child_by_field_name("name")) for n in _reachable_handler_nodes(raw, op)
                 if n.type == "method_invocation" and n.child_by_field_name("name") is not None}
        if not {"matchesBehavior" + suffix, "applyBehavior" + suffix} <= calls:
            raise ValueError("PLACED_STATE_EFFECT_DISCONNECTED: " + bid)
        effects = methods.get("applyBehavior" + suffix, ())
        if len(effects) != 1:
            raise ValueError("PLACED_STATE_EFFECT_METHOD_DRIFT: " + bid)
        verify_native_transition(raw, effects[0], plan, event, api)
