"""Link immutable source records to real behavior callbacks without Java guessing.

The record's original requirement ID selects the permitted consumers. Source
data is not an implementation until an executing behavior reads its typed
value and uses it in a condition or effect. This module does not infer Java
symbols from free-text gameplay prompts.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence


def source_data_local(reference: str) -> str:
    if not isinstance(reference, str) or not reference:
        raise ValueError("SOURCE_DATA_REF_REQUIRED")
    return "__mmmSourceData" + hashlib.sha256(reference.encode("utf-8")).hexdigest()[:20]


def select_source_data_consumer(router, unit: Mapping, behaviors: Sequence[Mapping],
                                events: Mapping, requirement: str) -> str:
    """Bind a producer to a real original, event-bound behavior.

    Selecting among multiple same-requirement behaviors is a bounded semantic
    ownership decision, not permission to invent a gameplay hook or API.
    """
    record = unit["source_platform_record"]
    owner = record.get("source_requirement_id")
    eligible = sorted({
        row["behavior_id"]
        for row in behaviors if isinstance(row, Mapping)
        and isinstance(row.get("behavior_id"), str)
        and row.get("requirement_id") == owner
        and row["behavior_id"] in events
    })
    if not eligible:
        raise ValueError("SOURCE_DATA_EXECUTABLE_CONSUMER_REQUIRED: "
                         + str(unit["source_platform_record_ref"]))
    if len(eligible) == 1:
        return eligible[0]
    schema = {
        "type": "object",
        "properties": {"consumer_id": {"type": "string", "enum": eligible}},
        "required": ["consumer_id"], "additionalProperties": False,
    }
    task = {
        "record_ref": unit["source_platform_record_ref"],
        "record": record,
        "requirement": requirement,
        "eligible_behaviors": [
            {key: row.get(key) for key in ("behavior_id", "intent", "trigger", "effects")}
            for row in behaviors if row.get("behavior_id") in eligible
        ],
    }
    response = router.generate_structured_data(
        "coder", [
            {"role": "system", "content": (
                "Choose the actual event-bound behavior that consumes this "
                "typed source record to make its declared gameplay condition "
                "or effect work. Use only an offered behavior ID. Do not invent "
                "source code, receiver APIs, or unrelated gameplay."
            )},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False, default=str)}
        ],
        data_name="bind_source_data_consumer_" +
                  hashlib.sha256(unit["source_platform_record_ref"].encode()).hexdigest()[:20],
        parameters=schema,
    )
    if (not isinstance(response, Mapping)
            or set(response) != {"consumer_id"}
            or response["consumer_id"] not in eligible):
        raise ValueError("SOURCE_DATA_CONSUMER_BINDING_INVALID")
    return response["consumer_id"]


def source_data_input(plan: Mapping) -> dict:
    reference = plan["source_record_ref"]
    return {
        "name": source_data_local(reference),
        "type": plan["java_type"],
        "observation": reference,
        "producer_value_ref": reference,
        "key_types": dict(plan.get("key_types") or {}),
        "item_types": list(plan.get("item_types") or ()),
        "source_contract": "mmm/immutable-source-data-v1",
    }


_TYPE_CASTS = {
    "java.util.Map": "java.util.Map",
    "java.util.List": "java.util.List",
    "java.lang.String": "java.lang.String",
    "boolean": "java.lang.Boolean",
    "long": "java.lang.Long",
    "double": "java.lang.Double",
}


def render_source_data_reads(plans: Sequence[Mapping]) -> tuple[list[str], list[str]]:
    """Compile the actual Java data fetch from a known class-owned getter."""
    statements: list[str] = []
    names: list[str] = []
    seen: set[str] = set()
    for plan in plans:
        reference = str(plan["source_record_ref"])
        if reference in seen:
            raise ValueError("SOURCE_DATA_CONSUMER_DUPLICATE_REF")
        seen.add(reference)
        value_type = plan["java_type"]
        cast = _TYPE_CASTS.get(value_type)
        if cast is None:
            raise ValueError("SOURCE_DATA_CONSUMER_JAVA_TYPE_UNSUPPORTED")
        name = source_data_local(reference)
        statements.append(
            "final " + value_type + " " + name + " = (" + cast
            + ") this.mmmSourceRecordData(" + json.dumps(reference) + ");"
        )
        names.append(name)
    return statements, names


def _guarded_effect_call_abi(raw, handler, predicate_name: str,
                             effect_name: str) -> bool:
    """Check host-owned Java control flow, not two detached call names.

    Every executable effect call must either be on the true side of the
    predicate or follow an unconditional exit on the predicate's false side.
    A void callback emits the first shape and a result callback the second.
    """
    from .java_region_parser import _text
    from .source_runtime_values import _reachable_handler_nodes

    body = handler.child_by_field_name("body")
    if body is None:
        return False

    def calls(node, name):
        return {
            (part.start_byte, part.end_byte)
            for part in _reachable_handler_nodes(raw, node)
            if part.type == "method_invocation"
            and part.child_by_field_name("name") is not None
            and _text(raw, part.child_by_field_name("name")) == name
            and part.child_by_field_name("object") is not None
            and _text(raw, part.child_by_field_name("object")) == "this"
        }

    effects = calls(body, effect_name)
    if not effects:
        return False

    def negative_predicate_condition(node):
        def unwrap(expression):
            while (expression is not None
                   and expression.type == "parenthesized_expression"
                   and len(expression.named_children) == 1):
                expression = expression.named_children[0]
            return expression

        def exact_predicate_call(expression):
            expression = unwrap(expression)
            if expression is None or expression.type != "method_invocation":
                return False
            name = expression.child_by_field_name("name")
            receiver = expression.child_by_field_name("object")
            return bool(
                name is not None and _text(raw, name) == predicate_name
                and receiver is not None and _text(raw, receiver) == "this"
            )

        node = unwrap(node)
        if exact_predicate_call(node):
            return False
        if node is None or node.type != "unary_expression":
            return None
        # No conjunction, disjunction, extra comparison or method with a
        # coincidental name can prove that this guard controls the effect.
        value = _text(raw, node).lstrip()
        terms = node.named_children
        if (value.startswith("!") and len(terms) == 1
                and exact_predicate_call(terms[0])):
            return True
        return None

    def unconditional_exit(node):
        if node is None:
            return False
        if node.type in {"return_statement", "throw_statement"}:
            return True
        if node.type == "block":
            statements = [part for part in node.named_children
                          if not part.type.endswith("comment")]
            return bool(statements) and statements[-1].type in {
                "return_statement", "throw_statement"
            }
        return False

    authorized: set[tuple[int, int]] = set()
    passed_guard = False
    for statement in body.named_children:
        if statement.type == "if_statement":
            condition = statement.child_by_field_name("condition")
            consequence = statement.child_by_field_name("consequence")
            alternate = statement.child_by_field_name("alternative")
            negative = negative_predicate_condition(condition)
            if negative is False:
                authorized |= calls(consequence, effect_name)
            elif negative is True and alternate is None and unconditional_exit(consequence):
                passed_guard = True
        if passed_guard:
            authorized |= calls(statement, effect_name)
    return effects <= authorized


def _exact_data_read_expression(raw, expression, reference: str) -> bool:
    """Match the actual Java getter call, not a string containing its spelling.

    A cast may wrap the host call; conditionals, nested unrelated functions,
    aliases or synthetic constants may not replace the immutable producer.
    """
    from .java_region_parser import _text

    node = expression
    while node is not None and node.type in {
        "cast_expression", "parenthesized_expression"
    }:
        # In a cast, the final named child is the expression, not the type.
        children = node.named_children
        if not children:
            return False
        node = children[-1]
    if node is None or node.type != "method_invocation":
        return False
    receiver = node.child_by_field_name("object")
    name = node.child_by_field_name("name")
    arguments = node.child_by_field_name("arguments")
    if (receiver is None or name is None or arguments is None
            or _text(raw, receiver) != "this"
            or _text(raw, name) != "mmmSourceRecordData"
            or len(arguments.named_children) != 1):
        return False
    return _text(raw, arguments.named_children[0]) == json.dumps(reference)


def verify_source_data_consumed(source: str, spec: Mapping, reference: str) -> str:
    """Prove at least one same-requirement handler uses the value in its logic.

    This is AST-level execution-flow evidence, not proof of Minecraft semantics.
    Unlike checking for a method name alone, the checked local must flow from
    the getter, through the real callback call, into a behavioral predicate or
    effect. A disconnected map, a logger or an unreachable branch cannot pass.
    """
    from .java_region_parser import _parse, _text
    from .host_source_callback_values import verify_callback_value_uses
    from .source_runtime_values import _reachable_handler_nodes
    from .host_rule_provenance import RuleMissingRuntimeProducer

    bindings = spec.get("bindings") or {}
    try:
        records = json.loads(bindings.get("source_platform_records_json") or "[]")
        behaviors = json.loads(bindings.get("construction_behaviors_json") or "[]")
    except (TypeError, ValueError) as exc:
        raise ValueError("SOURCE_DATA_CONSUMER_LEDGER_INVALID") from exc
    matching = [row for row in records
                if isinstance(row, Mapping) and row.get("record_ref") == reference]
    if len(matching) != 1 or not isinstance(matching[0].get("record"), Mapping):
        raise ValueError("SOURCE_DATA_CONSUMER_RECORD_MISSING")
    owner = matching[0]["record"].get("source_requirement_id")
    if not owner:
        raise ValueError("SOURCE_DATA_CONSUMER_ORIGINAL_OWNER_MISSING")
    raw, root = _parse(source)
    methods: dict[str, list] = {}
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "method_declaration":
            name = node.child_by_field_name("name")
            if name is not None:
                methods.setdefault(_text(raw, name), []).append(node)
        pending.extend(node.named_children)

    local = source_data_local(reference)
    for behavior in behaviors:
        if (not isinstance(behavior, Mapping)
                or behavior.get("requirement_id") != owner
                or not isinstance(behavior.get("behavior_id"), str)):
            continue
        suffix = hashlib.sha256(behavior["behavior_id"].encode()).hexdigest()[:20]
        names = ("handleBehavior" + suffix,
                 "matchesBehavior" + suffix,
                 "applyBehavior" + suffix)
        from .direct_feature_source import behavior_registrar_name
        registrar_name = behavior_registrar_name(behavior["behavior_id"])
        if (any(len(methods.get(name, ())) != 1 for name in names)
                or len(methods.get(registrar_name, ())) != 1):
            continue
        handler, predicate, effect = [methods[name][0] for name in names]
        if not _guarded_effect_call_abi(raw, handler, names[1], names[2]):
            continue
        # Merely having a handler with source-dependent code is not evidence
        # that a real Fabric event will ever execute it. Require the verified
        # host lifecycle's registrar to bind this exact method reference.
        registrar_body = methods[registrar_name][0].child_by_field_name("body")
        registered = False
        if registrar_body is not None:
            for statement in registrar_body.named_children:
                if statement.type != "expression_statement":
                    continue
                for invocation in statement.named_children:
                    if invocation.type != "method_invocation":
                        continue
                    method = invocation.child_by_field_name("name")
                    arguments = invocation.child_by_field_name("arguments")
                    if (method is not None
                            and _text(raw, method) == "register"
                            and arguments is not None
                            and any(_text(raw, arg) == "this::" + names[0]
                                    for arg in arguments.named_children)):
                        registered = True
        if not registered:
            continue
        reachable = _reachable_handler_nodes(raw, handler.child_by_field_name("body"))
        declarations = []
        calls: set[str] = set()
        for node in reachable:
            if node.type == "variable_declarator":
                key = node.child_by_field_name("name")
                if key is not None and _text(raw, key) == local:
                    init = node.child_by_field_name("value")
                    declarations.append(
                        _exact_data_read_expression(raw, init, reference))
            elif node.type == "method_invocation":
                method = node.child_by_field_name("name")
                if method is None:
                    continue
                name = _text(raw, method)
                if name not in names[1:]:
                    continue
                receiver = node.child_by_field_name("object")
                if receiver is None or _text(raw, receiver) != "this":
                    continue
                args = node.child_by_field_name("arguments")
                if args is not None and any(
                        part.type == "identifier" and _text(raw, part) == local
                        for part in args.named_children):
                    calls.add(name)
        if (len(declarations) != 1
                or declarations[0] is not True
                or calls != set(names[1:])):
            continue
        if any(
                local not in _text(raw, node.child_by_field_name("parameters"))
                for node in (predicate, effect)):
            continue
        sources = [_text(raw, predicate), _text(raw, effect)]
        try:
            verify_callback_value_uses(
                behavior, [{"name": local, "observation": reference}], sources)
        except RuleMissingRuntimeProducer:
            continue
        return behavior["behavior_id"]
    raise ValueError("SOURCE_DATA_CONSUMER_NOT_CONNECTED: " + reference)
