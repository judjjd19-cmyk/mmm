"""Pass inspected runtime values from the dispatcher to the gameplay logic."""
from __future__ import annotations

import hashlib
import re

from .host_rule_program import RuleProgram
from .host_rule_provenance import RuleMissingRuntimeProducer, observation_words
from .host_rule_source_plan import materialize_runtime_sources
from .java_region_parser import _parse, _text


def _ui_input_paths(callback, name, parameters):
    provenance = callback.get("provenance")
    if provenance == "host_source_ui_action":
        inputs = callback["inputs"]
    elif provenance == "host_typed_ui_action":
        inputs = callback["action"]["inputs"]
    else:
        return []
    from .host_rule_provenance import _canonical_words
    wanted = _canonical_words(name)
    form = _form_parameters(provenance, parameters)
    pairs = list(enumerate(zip(inputs, form, strict=True), 1))
    exact = [(i, p) for i, (row, p) in pairs if row["name"] == name]
    if not exact:
        exact = [(i, p) for i, (row, p) in pairs
                 if wanted and wanted == _canonical_words(row["name"])]
    if not exact:
        exact = [(i, p) for i, (row, p) in pairs
                 if wanted and wanted == _canonical_words(row.get("label", ""))]
    if len(exact) != 1:
        return []
    index, parameter = exact[0]
    return [{"input_index": index, "symbol_refs": [], "return_type": parameter["type"]}]


def callback_runtime_paths(planner, callback, behavior, name, parameters, bindings):
    """Client form values cannot impersonate authoritative server reads."""
    binding = bindings.get(name) or {}
    pin = binding.get("verified_symbol_ref")
    if callback.get("provenance") in {"host_source_ui_action", "host_typed_ui_action"}:
        from .source_runtime_values import required_live_runtime_reads
        if not pin and name not in required_live_runtime_reads(behavior, bindings):
            direct = _ui_input_paths(callback, name, parameters)
            if direct:
                return direct
        # Only the server actor is an implicit receiver. Client fields
        # are accessible by their explicit action input identities above.
        paths = planner.plans(name, callback["parameters"][:1])
    else:
        paths = planner.plans(name, callback["parameters"])
    if pin:
        paths = [path for path in paths if path["symbol_refs"] == [pin]]
    from .native_inventory_views import physical_inventory_paths
    return physical_inventory_paths(name, bindings, paths)


def partition_callback_runtime_reads(planner, callback, behavior, parameters, bindings):
    """Classify executable inputs against the SELECTED callback ABI.

    Source-owned planning runs before event selection. A prior event's source
    path cannot authorize a value on a different selected receiver. Missing
    inputs remain explicit producer jobs, not fabricated scalar arguments.
    """
    resolved, missing = [], []
    for name in dict.fromkeys(behavior.get("runtime_state_reads") or ()):
        paths = callback_runtime_paths(
            planner, callback, behavior, name, parameters, bindings)
        (resolved if paths else missing).append(name)
    return resolved, missing


def compile_callback_values(router, planner, callback, behavior, parameters, bindings, *, owner, path):
    sources, missing = {}, []
    for name in dict.fromkeys(behavior.get("runtime_state_reads") or ()):
        paths = callback_runtime_paths(
            planner, callback, behavior, name, parameters, bindings)
        if paths:
            sources[name] = paths
        else:
            missing.append({"name": name, "reason": "no_inspected_semantic_source"})
    if missing:
        raise RuleMissingRuntimeProducer(behavior["behavior_id"], missing)
    program = RuleProgram(planner.symbols, parameters, dict(behavior), owner=owner, target_path=path)
    values, selected = materialize_runtime_sources(router, program, sources)
    reserved = {row["name"] for row in parameters}
    inputs = []
    for index, (name, value) in enumerate(values.items()):
        parameter = "__mmmRuntime" + str(index)
        while parameter in reserved:
            parameter += "_"
        row = {"name": parameter, "type": program.kind(value), "observation": name,
               "producer_value_ref": value}
        selected_path = selected[name]
        origin = selected_path["input_index"]
        steps = selected_path["symbol_refs"]
        if origin is not None and not selected_path.get("entity_owner"):
            if not steps:
                row["direct_input"] = parameters[origin]["name"]
            elif len(steps) == 1 and not selected_path.get("argument_indices"):
                method = planner.symbols[steps[0]]
                if method["kind"] == "METHOD":
                    row["direct_input"] = parameters[origin]["name"] + "." + method["name"] + "()"
        inputs.append(row)
    return program, values, inputs


def render_callback_values(compiled, *, unhandled):
    program, values, inputs = compiled
    guards = program.behavior["runtime_source_guards"]
    return "\n".join(filter(None, [
        program.declarations(),
        *(f"if (!({program.source(guard)})) return{unhandled};" for guard in guards),
        *(f"final var {row['name']} = {program.source(value)};"
          for row, value in zip(inputs, values.values(), strict=True)),
    ]))


def author_callback_rule_predicate(router, frame):
    """Use the checked expression DAG for predicates over several data values."""
    from .host_rule_author import RuleAuthor
    from .host_verified_callback_ops import _callback_parameters
    from .host_rule_provenance import expression_dependencies, observation_words

    api = frame["host_callback_api"]
    parameters = [{"name": name, "type": kind} for kind, name in _callback_parameters(frame)]
    behavior = dict(frame["host_behavior_contract"])
    runtime = frame["host_runtime_value_inputs"]
    # A Map/Set's erased Java ABI accepts any Object and returns false for
    # an incompatible key. Preserve actual materialized key/item types across
    # the callback boundary so "compiled" never means "correct lookup".
    behavior["runtime_value_type_evidence"] = {
        row["observation"]: {
            "key_types": row.get("key_types") or {},
            "item_types": row.get("item_types") or [],
            "source_contract": row.get("source_contract"),
        }
        for row in runtime if row.get("observation")
    }
    program = RuleProgram(api.symbols, parameters, behavior,
                          owner=api.owner or "MmmCallbackPredicate", target_path=api.target_path)
    references = dict(zip((row["name"] for row in parameters), program.inputs, strict=True))
    behavior["runtime_source_values"] = {
        row["observation"]: references[row["name"]] for row in runtime
    }
    trigger = observation_words(behavior.get("trigger"))
    required = {ref for name, ref in behavior["runtime_source_values"].items()
                if (words := observation_words(name)) and words <= trigger}
    from .host_rule_explicit_relations import (
        compile_explicit_original_source_relations,
    )
    result = compile_explicit_original_source_relations(
        program, behavior.get("source_quote", ""))
    if result is None:
        author = RuleAuthor(router, program)
        result = author.value(
            "Evaluate the original occurrence and preconditions using the named runtime values.",
            expected="boolean", require_grounded=True)
    missing = required - expression_dependencies(program, result)
    if missing:
        raise RuleMissingRuntimeProducer(behavior["behavior_id"], [
            {"name": name, "reason": "runtime_read_not_consumed_by_trigger"}
            for name, ref in behavior["runtime_source_values"].items() if ref in missing
        ])
    return program.declarations() + "\nreturn " + program.source(result) + ";"


def verify_callback_value_uses(behavior, inputs, source_members):
    """Verify that each required observation reaches the compiled body."""
    remaining = {row["name"]: row["observation"] for row in inputs}
    for source in source_members:
        raw, root = _parse("class MmmCallbackValues {\n" + source + "\n}")
        wrapper = root.named_children[0]
        method = next(child for child in wrapper.child_by_field_name("body").named_children
                      if child.type == "method_declaration")
        predicate = _text(raw, method.child_by_field_name("name")).startswith("matchesBehavior")
        for name in _effect_dependencies(raw, method.child_by_field_name("body"), predicate=predicate):
            remaining.pop(name, None)
    if remaining:
        raise RuleMissingRuntimeProducer(behavior["behavior_id"], [
            {"name": name, "reason": "runtime_read_not_consumed"}
            for name in remaining.values()
        ])


def required_trigger_runtime_identifiers(behavior, inputs):
    """Exact source/trigger word binding; no prompt-specific synonym guessing."""
    trigger_words = observation_words(behavior.get("trigger", ""))
    return {
        row["name"] for row in inputs
        if observation_words(row.get("observation", ""))
        and observation_words(row.get("observation", "")) <= trigger_words
    }


def verify_callback_trigger_value_uses(behavior, inputs, source):
    """Admit a predicate only if its real runtime trigger observations flow in.

    Selection of an event callback is not proof that its time, position,
    inventory, or other separate data observations influence the decision.
    Effect-only inputs are checked later against both condition and effect,
    but trigger-owned inputs cannot be postponed until after the entire Java
    class was authored.
    """
    names = required_trigger_runtime_identifiers(behavior, inputs)
    required = [row for row in inputs if row["name"] in names]
    if required:
        verify_callback_value_uses(behavior, required, [source])


def _effect_dependencies(raw, body, *, predicate):
    from .host_callback_body import _effect_operation

    def expand(node, aliases):
        return {source for name in _identifiers(raw, node) for source in aliases.get(name, (name,))}

    def visit(node, aliases, guards):
        if node.type == "variable_declarator":
            name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
            if value is not None:
                aliases[_text(raw, name)] = expand(value, aliases)
            return
        if node.type in {"if_statement", "while_statement"}:
            condition = node.child_by_field_name("condition")
            body = node.child_by_field_name("consequence") or node.child_by_field_name("body")
            alternate = node.child_by_field_name("alternative")
            value = _text(raw, condition).strip().removeprefix("(").removesuffix(")").strip()
            controlled = guards | expand(condition, aliases)
            # Native transactions stage their mutation in a checked
            # boolean guard. The condition is an executable operation, not
            # merely a branch selector; its inputs are real effect operands.
            # Use the same exact guard shape checked by the transaction
            # compiler, not arbitrary method names or source prose.
            if not predicate and node.type == "if_statement":
                from .native_inventory_plan import _native_guard
                from .native_inventory_transaction import HOST_METHODS
                pending = [condition]
                while pending:
                    candidate = pending.pop()
                    if candidate.type == "method_invocation":
                        receiver = candidate.child_by_field_name("object")
                        if receiver is not None:
                            owner = _text(raw, receiver)
                            if (owner.endswith(".AuthoredStateModel")
                                    and _native_guard(raw, node, owner,
                                        HOST_METHODS - {"runInventoryCallback"})):
                                yield from controlled
                                break
                    pending.extend(candidate.named_children)
            if body is not None and value != "false":
                yield from visit(body, dict(aliases), controlled)
            if alternate is not None and value != "true":
                yield from visit(alternate, dict(aliases), controlled)
            return
        if predicate and node.type == "return_statement":
            yield from guards | expand(node, aliases)
            return
        if not predicate and node.type == "expression_statement":
            expression = node.named_children[0]
            action = {"method_invocation": "call", "assignment_expression": "assign"}.get(expression.type)
            if action and _effect_operation(action, _text(raw, node)):
                yield from guards | expand(expression, aliases)
                return
        for child in node.named_children:
            yield from visit(child, aliases, guards)

    return set(visit(body, {}, set()))


def _identifiers(raw, node):
    pending = [node]
    while pending:
        child = pending.pop()
        if child.type == "identifier":
            yield _text(raw, child)
        pending.extend(child.named_children)


def _callback_method(source, expected):
    raw, root = _parse(source)
    owner = next(node for node in root.named_children if node.type == "class_declaration")
    return raw, [node for node in owner.child_by_field_name("body").named_children
                 if node.type == "method_declaration" and _text(raw, node.child_by_field_name("name")) in expected]


def callback_repair_inputs(behavior, parameters, source):
    """Recover the exact live and typed source values from the rendered handler.

    Compiler repair must not assume that every original runtime read has a
    matching __mmmRuntimeN parameter. Missing reads may have been materialized
    into independently typed produceRuntime methods and appended after direct
    values. Recover producer-to-parameter identities from actual Java AST.
    """
    reads = tuple(dict.fromkeys(behavior.get("runtime_state_reads") or ()))
    if not reads:
        return []
    from .source_runtime_values import runtime_value_method, runtime_value_local

    behavior_id = str(behavior["behavior_id"])
    suffix = hashlib.sha256(behavior_id.encode("utf-8")).hexdigest()[:20]
    raw, handlers = _callback_method(source, {"handleBehavior" + suffix})
    if not handlers:
        return []
    handler = handlers[0]
    present_methods = set()
    pending = [handler.child_by_field_name("body")]
    declarations = {}
    while pending:
        node = pending.pop()
        if node.type == "method_invocation":
            name = node.child_by_field_name("name")
            receiver = node.child_by_field_name("object")
            if (name is not None and receiver is not None
                    and _text(raw, receiver) == "this"):
                present_methods.add(_text(raw, name))
        elif node.type == "variable_declarator":
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if name is not None and value is not None:
                declarations[_text(raw, name)] = value
        pending.extend(node.named_children)
    produced = [
        name for name in reads
        if runtime_value_method(behavior_id, name) in present_methods
    ]
    available = [name for name in reads if name not in produced]
    expected = [
        *(("__mmmRuntime" + str(index), name)
          for index, name in enumerate(available)),
        *((runtime_value_local(behavior_id, name), name)
          for name in produced),
    ]
    if len(parameters) < len(expected):
        if produced:
            raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_PARAMETER_MISSING")
        return []
    trailing = parameters[-len(expected):] if expected else []
    inputs = []
    for (kind, actual), (declared, source_name) in zip(
            trailing, expected, strict=True):
        if declared.startswith("__mmmRuntime") and not declared.startswith("__mmmRuntimeValue"):
            if re.fullmatch(re.escape(declared) + "_*", actual) is None:
                if produced:
                    raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_PARAMETER_DRIFT")
                return []
        elif actual != declared:
            raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_PARAMETER_DRIFT")
        row = {"name": actual, "type": kind, "observation": source_name}
        value = declarations.get(actual)
        if value is not None:
            row["producer_value_ref"] = _text(raw, value)
            if value.type == "identifier":
                row["direct_input"] = _text(raw, value)
        if source_name in produced:
            value_text = row.get("producer_value_ref", "")
            expected_call = "this." + runtime_value_method(
                behavior_id, source_name) + "("
            if expected_call not in value_text.replace(" ", ""):
                raise ValueError("SOURCE_RUNTIME_VALUE_REPAIR_PRODUCER_NOT_CONNECTED")
        inputs.append(row)
    return inputs


def verify_repaired_callback_values(behavior, inputs, source):
    suffix = hashlib.sha256(str(behavior["behavior_id"]).encode()).hexdigest()[:20]
    helpers = {"matchesBehavior" + suffix, "applyBehavior" + suffix}
    raw, members = _callback_method(source, helpers)
    members = [_text(raw, node) for node in members]
    verify_callback_value_uses(behavior, inputs, members)

def _command_form(form):
    # The inspected command adds these operands in order, never as form fields.
    position = {"type": "net.minecraft.core.BlockPos", "name": "__mmmSupport"}
    hand = {"type": "net.minecraft.world.InteractionHand", "name": "__mmmHand"}
    if form[-2:] == [position, hand]:
        return form[:-2]
    if form and form[-1] == position:
        return form[:-1]
    return form


def _form_parameters(provenance, parameters):
    form = parameters[1:]
    if provenance == "host_typed_ui_action":
        return _command_form(form)
    return _source_form(provenance, form)


def _source_form(provenance, form):
    # Physical source actions end in a server session target. Never expose
    # that coordinate as a form operand or relax the other arity checks.
    if (provenance == "host_source_ui_action" and form
            and form[-1] == {"type": "net.minecraft.core.BlockPos", "name": "targetPos"}):
        form = form[:-1]
    return form
