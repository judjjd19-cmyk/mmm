"""Compile small semantic callback choices into host-owned Java statements.

Expressions are values, never source declarations or statement fragments. The
host owns local names, semicolons, block delimiters, predicates' return syntax
and completion. Effects have no return operation. Final javac admission still
checks actual receiver/argument types and does not certify gameplay behavior.
"""
from __future__ import annotations

import json

from .construction_source_repair import validate_generated_java_source
from .fixed_template_generation import _validate_native_arguments
from .java_operation_ir import identifier
from .java_region_parser import _parse, _text, class_body_token_identity
from .structured_output import StructuredOutputValidationError
from .host_verified_callback_ops import verified_callback_choices
from .structured_json_schema import closed_object_schema as _object


_EXPRESSION = {"type": "string", "minLength": 1, "maxLength": 2048}
_EXPRESSION_SCHEMA = _object({"expression": _EXPRESSION})
_SCHEMAS = {
    "call": _object({"receiver": _EXPRESSION,
                     "method": {"type": "string", "minLength": 1,
                                "maxLength": 128, "pattern": r"^[A-Za-z_$][A-Za-z0-9_$]*$"},
                     "arguments": {"type": "array", "maxItems": 16, "items": _EXPRESSION}}),
    "assign": _object({"target": _EXPRESSION,
                       "operator": {"type": "string", "enum": ["=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^="]},
                       "value": _EXPRESSION}),
    "declare": _EXPRESSION_SCHEMA,
    "if": _EXPRESSION_SCHEMA,
    "while": _EXPRESSION_SCHEMA,
    "foreach": _EXPRESSION_SCHEMA,
}
_FORBIDDEN = frozenset({"lambda_expression", "class_body", "class_declaration",
                        "method_declaration", "assignment_expression", "update_expression",
                        "switch_expression", "block", "return_statement", "yield_statement"})


def _checked_value_messages(messages):
    """Present the assigned work while the host supplies the complete choices."""
    api_fields = {"api_evidence", "callback_input_api", "declared_member_api",
                  "host_state_access", "inspected_target_api", "materialized_prerequisite_api"}
    projected = []
    for message in messages:
        if message.get("role") == "user":
            try:
                payload = json.loads(message.get("content") or "{}")
            except (TypeError, ValueError):
                payload = None
            if isinstance(payload, dict):
                message = {**message, "content": json.dumps(
                    {key: value for key, value in payload.items() if key not in api_fields},
                    ensure_ascii=False, separators=(",", ":"),
                )}
        projected.append(message)
    return projected


def parse_expression(value: str, *, predicate=False) -> str:
    """Admit exactly one Java value and reject statement/declaration escapes."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("CALLBACK_EXPRESSION_REQUIRED")
    raw, root = _parse("class MmmExpression { Object value() { return " + value + "; } }")
    owners = [n for n in root.named_children if n.type == "class_declaration"]
    if len(owners) != 1:
        raise ValueError("CALLBACK_EXPRESSION_SCOPE")
    body = owners[0].child_by_field_name("body")
    methods = [n for n in body.named_children if n.type == "method_declaration"]
    if len(methods) != 1:
        raise ValueError("CALLBACK_EXPRESSION_SCOPE")
    statements = [n for n in methods[0].child_by_field_name("body").named_children
                  if n.type not in {"line_comment", "block_comment"}]
    if len(statements) != 1 or statements[0].type != "return_statement":
        raise ValueError("CALLBACK_EXPRESSION_NOT_A_VALUE")
    values = [n for n in statements[0].named_children
              if n.type not in {"line_comment", "block_comment"}]
    if len(values) != 1 or _text(raw, values[0]).strip() != value.strip():
        raise ValueError("CALLBACK_EXPRESSION_NOT_A_VALUE")
    pending = [values[0]]
    while pending:
        node = pending.pop()
        if node.type in _FORBIDDEN:
            raise ValueError("CALLBACK_EXPRESSION_SIDE_EFFECT_OR_DECLARATION")
        if node.type == "identifier" and _text(raw, node).startswith("__mmmHostEffectApplied"):
            raise ValueError("CALLBACK_EXPRESSION_HOST_OWNED_RECEIPT")
        if predicate and node.type == "field_access":
            field = node.child_by_field_name("field")
            if field is not None and _text(raw, field) == "EVENT":
                # An event listener already runs inside the selected callback.
                # Calling its dispatcher from a condition is re-entrancy, not
                # a read of gameplay state. This is structural, not a version-
                # specific blacklist of Fabric method names.
                raise ValueError("CALLBACK_PREDICATE_EVENT_DISPATCH")
        if predicate and node.type == "method_invocation":
            name = _text(raw, node.child_by_field_name("name"))
            if name.startswith("writeState_") or name == "setState":
                raise ValueError("CALLBACK_PREDICATE_STATE_WRITE")
        pending.extend(node.named_children)
    return value.strip()


def parse_initializer(value: str, *, host_local: str) -> str:
    """Accept an expression or the exact single-local Java declaration form.

    The host has already chosen the local variable identity. A model can
    sometimes emit a complete typed declaration despite a value-only schema.
    Parse it structurally to recover its initializer instead of prompting the
    same model twice with an unworkable source-string correction.
    """
    try:
        return parse_expression(value)
    except ValueError as expression_error:
        try:
            raw, root = _parse("class MmmInitializer { void run() {\n"
                               + value + "\n} }")
        except ValueError:
            raise expression_error
        owner = next((n for n in root.named_children if n.type == "class_declaration"), None)
        if owner is None:
            raise expression_error
        body = owner.child_by_field_name("body")
        methods = [n for n in body.named_children if n.type == "method_declaration"]
        if len(methods) != 1:
            raise expression_error
        statements = [n for n in methods[0].child_by_field_name("body").named_children
                      if n.type not in {"line_comment", "block_comment"}]
        if len(statements) != 1 or statements[0].type != "local_variable_declaration":
            raise expression_error
        variables = [n for n in statements[0].named_children
                     if n.type == "variable_declarator"]
        if len(variables) != 1:
            raise expression_error
        name = variables[0].child_by_field_name("name")
        initializer = variables[0].child_by_field_name("value")
        if name is not None and _text(raw, name).startswith("__mmmHostEffectApplied"):
            # This local is host-owned evidence of an executed gameplay effect,
            # never a model-chosen value or a valid effect in its own right.
            raise ValueError("CALLBACK_HOST_RECEIPT_NOT_AN_EFFECT")
        if (name is None or _text(raw, name) != host_local
                or initializer is None):
            raise expression_error
        return parse_expression(_text(raw, initializer))


def _same_compiled_member(candidate, original):
    """Compare Java syntax tokens, not whitespace, for rejected candidates."""
    return class_body_token_identity(candidate) == class_body_token_identity(original)


def _validate_state(source, frame):
    from .host_typed_state_access import (
        validate_behavior_state_provenance,
        validate_host_state_access,
    )
    contracts = frame.get("host_state_access", ())
    validate_host_state_access(source, contracts)
    validate_behavior_state_provenance(source, contracts, frame.get("host_behavior_contract"))


def _require_canonical_state_effects(source, frame):
    """Prove every authored *canonical* state write is present in Java.

    Typed state storage is already generated by the host. Completing a
    callback with only a chat message, helper variable, or unrelated method
    is not enough when the behavior explicitly owns state_writes. The
    verified accessor owner and the exact target must both match.
    """
    behavior = frame.get("host_behavior_contract") or {}
    required = set(behavior.get("state_writes") or ())
    if not required:
        return
    contracts = frame.get("host_state_access") or ()
    owners = {str(row["owner"]) for row in contracts}
    owners.update(owner.rsplit(".", 1)[-1] for owner in tuple(owners))
    if not owners:
        raise ValueError(
            "CALLBACK_STATE_OWNER_UNAVAILABLE: "
            + ", ".join(sorted(required))
        )
    raw, root = _parse("class MmmEffectCoverage {\n" + source + "\n}")
    applied = set()
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "method_invocation":
            name = node.child_by_field_name("name")
            receiver = node.child_by_field_name("object")
            if name is not None and receiver is not None:
                method = _text(raw, name)
                if (method.startswith("writeState_")
                        and _text(raw, receiver) in owners):
                    applied.add(method.removeprefix("writeState_"))
        pending.extend(node.named_children)
    missing = required - applied
    if missing:
        raise ValueError(
            "CALLBACK_CANONICAL_STATE_WRITES_MISSING: "
            + ", ".join(sorted(missing))
        )


def _required_state_write_slots(frame):
    """Resolve exact, already-materialized typed writers before coding starts.

    A planner label is not a Java API. Never infer a state accessor from the
    model's prose or silently redirect a write to a different state owner.
    """
    behavior = frame.get("host_behavior_contract") or {}
    required = sorted(set(behavior.get("state_writes") or ()))
    if not required:
        return {}
    contracts = frame.get("host_state_access") or ()
    state_owners = frame.get("host_callback_state_owners") or {}
    contexts = frame.get("host_callback_state_contexts") or {}
    slots = {}
    for name in required:
        matches = []
        scope = state_owners.get(name)
        for contract in contracts:
            owner = str(contract.get("owner") or "")
            if not owner:
                continue
            for method in contract.get("methods") or ():
                if method.get("name") != "writeState_" + name:
                    continue
                signature = str(method.get("signature") or "")
                try:
                    raw, parsed = _parse("class MmmStateSignature {\n" + signature + "\n}")
                except ValueError:
                    continue
                owner_node = next((row for row in parsed.named_children
                                   if row.type == "class_declaration"), None)
                if owner_node is None:
                    continue
                methods = [row for row in owner_node.child_by_field_name("body").named_children
                           if row.type == "method_declaration"]
                if len(methods) != 1:
                    continue
                parameters = [p for p in methods[0].child_by_field_name("parameters").named_children
                              if p.type == "formal_parameter"]
                if len(parameters) not in (1, 2):
                    continue
                param_type = parameters[0].child_by_field_name("type")
                if param_type is None:
                    continue
                contextual = len(parameters) == 2
                if contextual:
                    context_type = _text(raw, parameters[1].child_by_field_name("type"))
                    if context_type.partition("<")[0] != "java.util.Map":
                        continue
                matches.append((owner, signature, _text(raw, param_type), contextual,
                                bool(contract.get("callback_transaction"))))
        if not matches:
            raise ValueError("CALLBACK_REQUIRED_STATE_ACCESSOR_UNDECLARED: " + name)
        if len({(owner, typ) for owner, _, typ, _, _ in matches}) != 1:
            raise ValueError("CALLBACK_REQUIRED_STATE_OWNER_AMBIGUOUS: " + name)
        global_matches = [item for item in matches if not item[3]]
        # Context is an authority for the *specific* state scope, not a
        # project-wide flag. A world context must not select a player-scoped
        # writer (or vice versa) when that owner has not been resolved.
        owner_context_available = scope in contexts
        if not global_matches and not owner_context_available:
            raise ValueError(
                "CALLBACK_REQUIRED_STATE_OWNER_INPUT_UNBOUND: " + name + " (" + str(scope) + ")")
        contextual_matches = [item for item in matches if item[3]]
        preferred = contextual_matches if owner_context_available else global_matches
        owner, signature, value_type, contextual, transaction = (
            (preferred or global_matches or contextual_matches)[0])
        slots[name] = {"owner": owner, "signature": signature,
                       "value_type": value_type, "contextual": contextual, "transaction": transaction}
    return slots


def _complete_required_state_effects(
    router, scoped, *, data_name, frame, statements, semantic_statements,
    receipt_name, effect_receipt, slots, typed_values=False, typed_backend=None,
):
    """Lower each missing mandatory write through one verified typed-value slot.

    The author chooses only a value expression; the host owns state identity,
    receiver, invocation, order and Java syntax. Missing coverage never sends
    the model back to its unbounded free-form operation chooser.
    """
    existing = frame["prefix"] + "\n".join(statements) + frame["suffix"]
    try:
        _require_canonical_state_effects(existing, frame)
        return
    except ValueError as exc:
        prefix = "CALLBACK_CANONICAL_STATE_WRITES_MISSING: "
        if not str(exc).startswith(prefix):
            raise
        missing = [part.strip() for part in str(exc)[len(prefix):].split(",") if part.strip()]
    # A missing state mutation cannot be appended *after* a model-authored
    # conditional block: doing so bypasses the condition and mutates state
    # when the model intentionally skipped the effect. Fail closed instead
    # of generating plausible but behaviorally incorrect Java.
    if any(
        statement.lstrip().startswith(("if (", "while (", "for (", "} else", "switch ("))
        for statement in semantic_statements
    ):
        raise ValueError(
            "CALLBACK_REQUIRED_STATE_WRITE_CONTROL_FLOW_UNRESOLVED: "
            + ", ".join(sorted(missing))
        )
    from .host_callback_state_context import render_callback_state_context
    context_code, state_context = render_callback_state_context(frame)
    writes = []
    for name in missing:
        slot = slots[name]
        owner = slot["owner"]
        sources = {}
        if typed_values and typed_backend is None:
            from .host_typed_state_values import (
                callback_value_sources, lower_typed_java_value, typed_value_schema,
            )
            sources = callback_value_sources(scoped, frame, slot["value_type"],
                                             state_context=state_context)
            sources = {key: value for key, value in sources.items()
                       if not value.startswith(owner + ".readState_" + name + "(")}
        schema = typed_value_schema(slot["value_type"]) if typed_values and typed_backend is None else _EXPRESSION_SCHEMA
        if sources:
            source_schema = _object({"source_id": {"type": "string", "enum": list(sources)}})
            schema = {"oneOf": [schema, source_schema]}

        def lower(row, *, state_name=name, state_owner=owner):
            if "source_id" in row:
                expression = sources[row["source_id"]]
            else:
                expression = (lower_typed_java_value(row, slot["value_type"])
                              if typed_values else parse_expression(row["expression"]))
            # Reading a variable and writing it back is a semantic no-op;
            # it cannot satisfy a requested gameplay state transition.
            if _direct_self_state_read(expression, state_owner, state_name):
                raise ValueError("CALLBACK_CANONICAL_STATE_WRITE_NOOP: " + state_name)
            arguments = expression + (", " + state_context if slot["contextual"] else "")
            operation = state_owner + ".writeState_" + state_name + "(" + arguments + ");"
            trial = frame["prefix"] + "\n".join([*statements, *context_code, operation]) + frame["suffix"]
            validate_generated_java_source(trial, frame, frame["prefix"], frame["suffix"])
            _validate_state(trial, frame)
            return operation
        if typed_backend is not None:
            extra = [(state_context, "java.util.Map<java.lang.String, java.lang.Object>")] if context_code else []
            def validate_value(expression):
                if _direct_self_state_read(expression, owner, name):
                    raise ValueError("CALLBACK_CANONICAL_STATE_WRITE_NOOP: " + name)
            expression = typed_backend.value(router, scoped,
                data_name=data_name + "_required_state_" + name, frame=frame,
                java_type=slot["value_type"], extra=extra, validate=validate_value,
                purpose="Compute the new value for the exact canonical state " + name + ": "
                        + str((frame.get("host_behavior_contract") or {}).get("effects") or ""))
            arguments = expression + (", " + state_context if slot["contextual"] else "")
            statement = owner + ".writeState_" + name + "(" + arguments + ");"
            trial = frame["prefix"] + "\n".join([*statements, *context_code, statement]) + frame["suffix"]
            validate_generated_java_source(trial, frame, frame["prefix"], frame["suffix"])
            _validate_state(trial, frame)
        else:
            statement = _ask(
                router, _checked_value_messages(scoped) if typed_values else scoped,
            name=data_name + "_required_state_" + name,
            schema=schema,
            context={
                "instruction": (
                    "Choose the verified source_id when this state depends on a "
                    "callback input or world observation. Use a JSON value only "
                    "for a constant specified by the original behavior. The host "
                    "renders all Java calls, arguments and literals."
                    if typed_values else
                    "Produce ONLY the value expression for this exact required "
                    "canonical state write. The host owns the call, state name "
                    "and receiver. Use current verified callback or state values "
                    "to implement the original assigned behavior, not a no-op."
                ),
                "state_name": name, "verified_writer": slot["signature"],
                "verified_writer_owner": owner,
                "required_java_value_type": slot["value_type"],
                **({"verified_value_sources": sources} if sources else {}),
                "assigned_behavior": frame.get("host_behavior_contract"),
                "accepted_host_statements": semantic_statements,
            }, lower=lower,
        )
        writes.append(statement)
        semantic_statements.append(statement)
    statements.extend(context_code)
    owners = {slots[name]["owner"] for name in missing}
    if len(missing) > 1 and len(owners) == 1 and all(slots[name]["transaction"] for name in missing):
        owner, = owners
        statements.extend([f"{owner}.applyCallbackState({state_context}, () -> {{", *writes, "});"])
        if effect_receipt:
            statements.append(receipt_name + " = true;")
    else:
        for statement in writes:
            statements.append(statement)
            if effect_receipt:
                statements.append(receipt_name + " = true;")


def _direct_self_state_read(expression, owner, state_name):
    raw, root = _parse("class MmmStateValue { Object value() { return " + expression + "; } }")
    method = root.named_children[0].child_by_field_name("body").named_children[0]
    node = method.child_by_field_name("body").named_children[0].named_children[0]
    while node.type == "parenthesized_expression":
        node = node.named_children[0]
    if node.type != "method_invocation":
        return False
    receiver = node.child_by_field_name("object")
    return (receiver is not None and _text(raw, receiver) in {owner, owner.rsplit(".", 1)[-1]}
            and _text(raw, node.child_by_field_name("name")) == "readState_" + state_name)


def _effect_operation(action, code):
    """Only a possible external mutation can satisfy an effect receipt.

    Console/log calls, pure getter queries and local declarations used to
    masquerade as the entire requested gameplay implementation. This gate
    does not claim semantic success; a real playtest remains mandatory.
    """
    import re
    _, root = _parse("class MmmEffect { void run() {\n" + code + "\n} }")
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "method_invocation" and action == "call":
            name_node = node.child_by_field_name("name")
            name = _text(_, name_node) if name_node is not None else ""
            expression = _text(_, node)
            # Effect receipts must be based on gameplay state changes, not
            # textual diagnostics. Identifiers here describe Java API kinds,
            # not user prompts or particular Minecraft mechanics.
            logger = bool(re.search(
                r"(?:\bSystem\.(?:out|err)\.|\b(?:logger|log)\.)",
                expression, re.IGNORECASE))
            passive = (
                name.startswith((
                    "get", "is", "has", "can", "peek", "read", "find", "query",
                    "lookup", "contains",
                ))
                or name in {
                    "hashCode", "toString", "equals", "compareTo", "size",
                    "length", "count", "iterator", "spliterator", "stream",
                }
            )
            if not logger and not passive and name not in {
                    "print", "println", "printf", "log", "debug", "info",
                    "warn", "warning", "error", "trace"}:
                return True
        if action == "assign" and node.type == "assignment_expression":
            target = node.child_by_field_name("left")
            if target is not None and target.type in {"field_access", "array_access"}:
                return True
        pending.extend(node.named_children)
    return False


def _ask(router, messages, *, name, schema, context, lower):
    from .construction_journal import JournaledConstructionRouter

    def request(rejected=None, error=""):
        payload = {**context, "last_error": error, "rejected_payload": rejected}
        return [*messages, {"role": "user", "content": json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"))}]

    def validate(row):
        return lower(_validate_native_arguments(row, schema))

    def infer(backend):
        rejected, error = None, ""
        for attempt in range(2):
            response = None
            try:
                response = backend.generate_structured_data(
                    "coder", request(rejected, error),
                    data_name=f"{name}_try_{attempt}", parameters=schema)
                return response, validate(response)
            except (ValueError, StructuredOutputValidationError) as exc:
                rejected = response if response is not None else getattr(exc, "output", None)
                error = str(exc)
                if attempt:
                    failure = ValueError("CALLBACK_OPERATION_INVALID: " + error)
                    failure.failed_response = json.dumps(response, ensure_ascii=False)
                    raise failure from exc
        raise AssertionError("unreachable")

    if isinstance(router, JournaledConstructionRouter):
        return router.generate_validated_structured_data(
            "coder", request(), data_name=name, parameters=schema,
            validate=validate, infer=infer)
    return infer(router)[1]


def lower_operation_from_host_verified_call(expression, frame, statements, blocks):
    """Admit a host-assembled verified invocation into its actual body context."""
    code = expression + ";"
    source = (frame["prefix"] + "\n".join([*statements, code])
              + "\n}" * len(blocks) + frame["suffix"])
    validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
    _validate_state(source, frame)
    return code


def validate_runtime_observation_predicate(scoped, expression):
    """Require a live callback receiver when a source producer is still pending.

    A constant predicate cannot certify an undefined world/UI observation. This
    check is only necessary grounding, not a semantic equivalence proof:
    real gameplay still requires integration tests.
    """
    pending = []
    parameters = []
    observed_source = ""
    for message in reversed(scoped):
        if message.get("role") != "user":
            continue
        try:
            task = json.loads(message.get("content") or "")
        except (ValueError, TypeError):
            continue
        if not isinstance(task, dict):
            continue
        work = task.get("source_owned_work")
        if isinstance(work, dict):
            observed_source = str(task.get("observed_source_name") or "")
            pending = [row for row in work.get("source_tasks", ())
                       if row.get("kind") == "runtime_producer"
                       and row.get("status") != "verified"]
            metadata = task.get("declaration_metadata") or {}
            parameters = [row.get("name") for row in metadata.get("parameters", ())
                          if isinstance(row, dict) and isinstance(row.get("name"), str)]
            break
    if not pending:
        return
    # Access to a real event/world receiver is the minimum prerequisite for
    # producing a runtime value. Strings, constants and undeclared state keys
    # do not count, even if such Java syntax compiles.
    expression = parse_expression(expression, predicate=True)
    raw, root = _parse("class MmmObservation { boolean check() { return "
                       + expression + "; } }")
    found = False
    visit = [root]
    while visit:
        node = visit.pop()
        if node.type == "identifier" and _text(raw, node) in parameters:
            found = True
        visit.extend(node.named_children)
    if not found:
        names = sorted({str(row.get("name") or row.get("task_id") or "")
                        for row in pending})
        raise ValueError("SOURCE_RUNTIME_OBSERVATION_NOT_GROUNDED: "
                         + json.dumps(names, ensure_ascii=False))
    if observed_source:
        # A world-state producer must read something from the actual event
        # object, not simply return true or check a non-null parameter. This
        # is necessary, not sufficient: compiling and playing the generated
        # feature remains the final semantic acceptance test.
        visit = [root]
        accessed = False
        while visit:
            node = visit.pop()
            if node.type in {"method_invocation", "field_access", "array_access"}:
                accessed = True
            visit.extend(node.named_children)
        if not accessed:
            raise ValueError(
                "SOURCE_RUNTIME_PRODUCER_NOT_IMPLEMENTED: " + observed_source
            )
        # An arbitrary checked getter is not proof of the *named* value.
        # E.g. world.getDayTime() must not discharge crop_season_map just
        # because both compile and reference the same event receiver.
        from .host_rule_provenance import observation_words
        requested = observation_words(observed_source)
        observed_members = set()
        visit = [root]
        while visit:
            node = visit.pop()
            if node.type == "method_invocation":
                member = node.child_by_field_name("name")
            elif node.type == "field_access":
                member = node.child_by_field_name("field")
            else:
                member = None
            if member is not None:
                observed_members.update(observation_words(_text(raw, member)))
            visit.extend(node.named_children)
        if not requested or not requested <= observed_members:
            raise ValueError(
                "SOURCE_RUNTIME_PRODUCER_SEMANTIC_UNVERIFIED: "
                + observed_source
            )


def _author_predicate(router, scoped, name, frame, correction, verified, rejected, typed_backend=None):
    def check_original_trigger(source):
        from .host_source_callback_values import verify_callback_trigger_value_uses
        verify_callback_trigger_value_uses(
            frame.get("host_behavior_contract") or {},
            frame.get("host_runtime_value_inputs") or (),
            source,
        )

    # When a verified AFTER block-break listener is the exact generic
    # occurrence requested, dispatch itself proves that occurrence. A made-up
    # boolean getter is not a substitute. Additional conditions/data are
    # still authored and checked through independent observers.
    from .host_native_occurrence_predicate import predicate_from_scoped_messages
    # An event's occurrence is not proof that a separate required value
    # exists. A source-owned observer must actually inspect the named data.
    from .host_clock_schedule import clock_schedule_sources
    # A native event does not discharge a separately authored data predicate.
    # An explicit typed schedule must be consumed by the condition first.
    native = (None if (frame.get("host_observed_source_name")
                       or clock_schedule_sources(frame.get("host_runtime_value_inputs") or ()))
              else predicate_from_scoped_messages(scoped, frame))
    if native is not None:
        source = frame["prefix"] + "return " + native + ";" + frame["suffix"]
        if rejected is not None and _same_compiled_member(source, rejected):
            raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
        _validate_state(source, frame)
        check_original_trigger(source)
        return validate_generated_java_source(
            source, frame, frame["prefix"], frame["suffix"])
    from .host_clock_schedule import (
        clock_schedule_sources, clock_time_sources, lower_clock_boundary_predicate,
    )
    behavior = frame.get("host_behavior_contract") or {}
    runtime_values = frame.get("host_runtime_value_inputs", ())
    schedules = clock_schedule_sources(runtime_values)
    if schedules:
        times = clock_time_sources(runtime_values)
        inspected_required = {
            row["observation"] for row in schedules
            if row.get("clock_dependency") == "inspected_game_clock_required"
        }
        if inspected_required:
            # A world height, elapsed counter, random seed or any other long
            # is not the game's sampled clock. The exact read source that
            # the host materialized specifically for this schedule is the
            # only legal time operand.
            times = [
                row for row in times
                if inspected_required <= set(row.get("sampled_clock_for") or ())
            ]
        if not times:
            raise ValueError("CALLBACK_CLOCK_SCHEDULE_SOURCE_MISSING_OR_AMBIGUOUS")
        schema = _object({
            "schedule_id": {"type": "string", "enum": [r["name"] for r in schedules]},
            "time_id": {"type": "string", "enum": [
                *[r["name"] for r in times], "SOURCE_REQUIRED",
            ]},
        })
        def lower_bound_pair(row):
            expr = lower_clock_boundary_predicate(
                runtime_values, schedule_id=row["schedule_id"],
                time_id=row["time_id"])
            frame["host_clock_time_binding"] = row["time_id"]
            return expr

        scheduled = _ask(
            router, scoped, name=name + "_bound_clock_pair",
            schema=schema,
            context={
                **correction,
                "original_occurrence": behavior.get("trigger"),
                "source_requirement": behavior.get("source_quote"),
                "typed_schedule_inputs": schedules,
                "materialized_numeric_inputs": times,
                "instruction": (
                    "Choose an inspected long-valued game clock value for the "
                    "typed cyclic schedule. SOURCE_REQUIRED when only unrelated "
                    "counters are available. Do not invent getters or Java code."
                ),
            },
            lower=lower_bound_pair,
        )
        source = frame["prefix"] + "return " + scheduled + ";" + frame["suffix"]
        if rejected is not None and _same_compiled_member(source, rejected):
            raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
        _validate_state(source, frame)
        check_original_trigger(source)
        return validate_generated_java_source(
            source, frame, frame["prefix"], frame["suffix"])
    from .host_typed_state_values import callback_value_sources, lower_typed_java_value, typed_value_schema
    from .host_callback_state_context import render_callback_state_context
    runtime_inputs = frame.get("host_runtime_value_inputs", ())
    from .host_source_callback_values import (
        required_trigger_runtime_identifiers, _identifiers,
    )
    if typed_backend is not None and not runtime_inputs:
        return typed_backend.predicate(router, scoped, data_name=name, frame=frame, rejected=rejected)
    required = required_trigger_runtime_identifiers(behavior, runtime_inputs)
    expression_references = {}

    def references(expression):
        if expression not in expression_references:
            from .java_region_parser import _parse
            raw, tree = _parse(
                "class MmmPredicateCandidate { boolean test() { return ("
                + expression + "); } }")
            expression_references[expression] = set(_identifiers(raw, tree))
        return expression_references[expression]

    def covers_trigger(*expressions):
        return not required or required <= set().union(
            *(references(value) for value in expressions))

    # A small model must never see a candidate incapable of consuming the
    # already-identified trigger observations. This filters *verified* Java
    # facts by their actual AST references, not by prompt labels.
    by_id = {row["id"]: row["expression"] for row in verified
             if covers_trigger(row["expression"])}
    options = ([_object({"verified_call_id": {"type": "string", "enum": list(by_id)}})]
               if by_id else ([] if runtime_inputs or typed_backend is not None else [_EXPRESSION_SCHEMA]))
    numbers = {}
    observed = {row["name"] for row in runtime_inputs}
    producer_by_input = {row["name"]: row.get("producer_value_ref", row["name"]) for row in runtime_inputs}
    relations = ["==", "!=", "<", "<=", ">", ">="]
    context_code, state_context = render_callback_state_context(frame)
    for kind in ("int", "long", "double"):
        sources = callback_value_sources(scoped, frame, kind, state_context=state_context)
        if not sources:
            continue
        ids = {kind + "_" + key: (kind, value) for key, value in sources.items()}
        numbers.update(ids)
        eligible_ids = [key for key, (_, expr) in ids.items()
                        if covers_trigger(expr) and (
                            not required or expr in observed
                            or ".readState_" in expr)]
        if eligible_ids:
            options.append(_object({
                "source_id": {"type": "string", "enum": eligible_ids},
                "operator": {"type": "string", "enum": relations},
                "value": typed_value_schema(kind)["properties"]["value"],
            }))
    observed_numbers = {key: value for key, value in numbers.items()
                        if value[1] in observed or ".readState_" in value[1]}
    checked_numbers = observed_numbers if required else numbers
    if observed_numbers and len(checked_numbers) > 1:
        viable_pairs = [
            (left_id, right_id)
            for left_id, (_, left) in observed_numbers.items()
            for right_id, (_, right) in checked_numbers.items()
            if left != right and covers_trigger(left, right)
        ]
        if viable_pairs:
            options.append(_object({
                "left_id": {"type": "string", "enum": sorted({a for a, _ in viable_pairs})},
                "operator": {"type": "string", "enum": relations},
                "right_id": {"type": "string", "enum": sorted({b for _, b in viable_pairs})},
            }))
    observed_flags = {
        key: value for key, value in callback_value_sources(
            scoped, frame, "boolean", state_context=state_context).items()
        if value in observed or ".readState_" in value
    }
    observed_flags = {key: value for key, value in observed_flags.items()
                      if covers_trigger(value)}
    if observed_flags:
        options.append(_object({
            "flag_id": {"type": "string", "enum": list(observed_flags)},
            "value": {"type": "boolean"},
        }))
    strings = {
        key: value for key, value in callback_value_sources(
            scoped, frame, "String", state_context=state_context).items()
        if value in observed or ".readState_" in value
    }
    strings = {key: value for key, value in strings.items()
               if covers_trigger(value)}
    if strings:
        options.append(_object({
            "string_id": {"type": "string", "enum": list(strings)},
            "operator": {"type": "string", "enum": ["==", "!="]},
            "value": typed_value_schema("String")["properties"]["value"],
        }))
    from .source_runtime_values import collection_predicate_options
    collection_numbers = checked_numbers
    collection_options = collection_predicate_options(runtime_inputs, collection_numbers)
    if required:
        admissible = []
        for shape in collection_options:
            properties = shape["properties"]
            map_ids = properties["map_id"]["enum"]
            right_ids = properties.get("right_id", {}).get("enum")
            pairs = [
                (map_id, right_id)
                for map_id in map_ids
                for right_id in (right_ids if right_ids is not None else [None])
                if covers_trigger(
                    map_id, *((
                        collection_numbers[right_id][1],
                    ) if right_id is not None else ()))
            ]
            if not pairs:
                continue
            narrowed = dict(shape)
            narrowed["properties"] = {
                **properties, "map_id": {
                    **properties["map_id"],
                    "enum": sorted({a for a, _ in pairs}),
                },
            }
            if right_ids is not None:
                narrowed["properties"]["right_id"] = {
                    **properties["right_id"],
                    "enum": sorted({b for _, b in pairs}),
                }
            admissible.append(narrowed)
        collection_options = admissible
    options.extend(collection_options)
    if frame.get("host_callback_api") and (
            not options or (len(runtime_inputs) > 2 and not collection_options)):
        from .host_source_callback_values import author_callback_rule_predicate
        body = author_callback_rule_predicate(router, frame)
        source = frame["prefix"] + body + frame["suffix"]
        if rejected is not None and _same_compiled_member(source, rejected):
            raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
        check_original_trigger(source)
        return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
    if not options:
        if typed_backend is not None:
            return typed_backend.predicate(router, scoped, data_name=name, frame=frame, rejected=rejected)
        raise ValueError("CALLBACK_PREDICATE_VALUE_SOURCE_REQUIRED")
    schema = options[0] if len(options) == 1 else {"oneOf": options}

    def lower(row):
        if "map_id" in row:
            from .source_runtime_values import lower_collection_predicate
            expression = lower_collection_predicate(row, runtime_inputs, collection_numbers)
        elif "verified_call_id" in row:
            expression = by_id[row["verified_call_id"]]
        elif "left_id" in row:
            left, right = numbers[row["left_id"]][1], numbers[row["right_id"]][1]
            if producer_by_input.get(left, left) == producer_by_input.get(right, right):
                raise ValueError("CALLBACK_RUNTIME_COMPARISON_SAME_SOURCE")
            expression = f"{left} {row['operator']} {right}"
        elif "flag_id" in row:
            expression = ("" if row["value"] else "!") + observed_flags[row["flag_id"]]
        elif "string_id" in row:
            literal = lower_typed_java_value({"value": row["value"]}, "String")
            equals = f"java.util.Objects.equals({strings[row['string_id']]}, {literal})"
            expression = ("!" if row["operator"] == "!=" else "") + equals
        elif "source_id" in row:
            kind, source = numbers[row["source_id"]]
            value = lower_typed_java_value({"value": row["value"]}, kind)
            expression = f"{source} {row['operator']} {value}"
        else:
            expression = parse_expression(row["expression"], predicate=True)
        if not runtime_inputs:
            validate_runtime_observation_predicate(scoped, expression)
        setup = "\n".join(context_code) + "\n" if context_code and state_context in expression else ""
        source = frame["prefix"] + setup + "return " + expression + ";" + frame["suffix"]
        if rejected is not None and _same_compiled_member(source, rejected):
            raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
        _validate_state(source, frame)
        check_original_trigger(source)
        return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])

    return _ask(router, _checked_value_messages(scoped) if by_id else scoped,
                name=name + ("_verified_predicate" if by_id else "_predicate"), schema=schema,
                context={**correction, "instruction": (
                    "Choose a checked comparison or boolean observation that proves "
                    "the whole condition. A source_id is a real numeric input or "
                    "observation. The host renders the comparison and literal."),
                    "verified_candidates": [
                        row for row in verified if row["id"] in by_id],
                    "numeric_sources": checked_numbers,
                    "runtime_values": runtime_inputs,
                    **({"runtime_flags": observed_flags} if observed_flags else {}),
                    **({"runtime_strings": strings} if strings else {})},
                lower=lower)


def _author_operation(router, scoped, name, index, action, context, verified_calls,
                      frame, statements, blocks, new_local, lower_operation):
    if action == "call" and verified_calls:
        expressions = {row["id"]: row["expression"] for row in verified_calls}
        selected = _ask(
            router, scoped, name=f"{name}_operation_{index}_verified_call",
            schema=_object({"verified_call_id": {
                "type": "string", "enum": list(expressions)}}),
            context={**context, "action": action,
                     "verified_candidates": verified_calls},
            lower=lambda row: expressions[row["verified_call_id"]],
        )
        return lower_operation_from_host_verified_call(selected, frame, statements, blocks)
    return _ask(router, scoped, name=f"{name}_operation_{index}_{action}",
                schema=_SCHEMAS[action], context={**context, "action": action,
                    "host_local_name": new_local if action in {"declare", "foreach"} else None},
                lower=lower_operation)


def _native_callback_choices(scoped, frame, runtime_targets, verified_calls):
    if not runtime_targets:
        return verified_calls, []
    if "host_verified_runtime_mutation_candidates" in frame:
        return [], frame["host_verified_runtime_mutation_candidates"]
    from .host_verified_callback_ops import verified_runtime_mutation_candidates
    return verified_calls, verified_runtime_mutation_candidates(scoped, frame)


def author_indexed_callback_body(router, messages, *, data_name, frame, api_index,
                                 task, predicate=False, effect_receipt=False, state_owners=None, typed_backend=None):
    """Attach host authority after message serialization, then author one body."""
    behavior = frame["host_behavior_contract"]
    if predicate and frame.get("host_runtime_value_inputs"):
        frame["host_callback_api"] = api_index
    if behavior.get("state_reads") or effect_receipt and behavior.get("state_writes"):
        from .host_callback_state_context import bind_callback_state_context
        bind_callback_state_context(frame, api_index, owners=state_owners)
    if effect_receipt and frame["host_behavior_contract"].get("runtime_state_writes"):
        from .host_runtime_mutation_catalog import cached_runtime_mutation_catalog
        frame["host_verified_runtime_mutation_candidates"] = cached_runtime_mutation_catalog(
            api_index, task, frame)
    return author_callback_body(router, messages, data_name=data_name, frame=frame,
                                predicate=predicate, effect_receipt=effect_receipt, typed_backend=typed_backend)


def author_callback_body(router, messages, *, data_name, frame, predicate=False,
                         effect_receipt=False, rejected_compiler_member=None,
                         compiler_diagnostic="", typed_backend=None) -> str:
    """Author expressions and operation parameters, never Java statements."""
    from .construction_java_context import scoped_java_member_messages
    scoped = list(scoped_java_member_messages(messages, frame))
    # Remove old source/statement transport instructions, retaining their
    # authoritative user payloads and the single coherent compiler protocol.
    scoped = [m for m in scoped if m.get("role") != "system"]
    instruction = (
        "The host compiles your semantic choices into Java. Supply only the requested "
        "JSON values, never statements, semicolons, return keywords, braces, method "
        "declarations or imports. Use actual callback parameters, inspected APIs and "
        "typed canonical state accessors. Preserve the assigned trigger and effects. "
        "runtime_state_reads/runtime_state_writes and runtime_state_observations refer "
        "to actual event/world owners, never invented host state accessors; implement "
        "their reads and mutations through verified callback/world APIs. "
        "Each expression is one value; lambdas and embedded assignments are forbidden. "
        "A predicate executes INSIDE an event listener; never register or redispatch an event bus. "
        "For call choose receiver, method name and argument values; the host writes "
        "the invocation. For assign choose an existing field/array target, operator "
        "and value. Declare creates a host-named local from your initializer. "
        "if/while/foreach open host-owned blocks; end closes one block; else opens "
        "the alternative of an if. Complete only after ALL assigned effects are "
        "implemented. Callback results and returns are owned by the host and cannot "
        "be supplied as effects. Do not replace missing state with an unrelated key."
    )
    scoped.insert(0, {"role": "system", "content": instruction})
    correction = {
        "javac_rejected_member": rejected_compiler_member,
        "javac_diagnostic": compiler_diagnostic,
    } if rejected_compiler_member is not None else {}
    verified = verified_callback_choices(scoped, frame, predicate=predicate)
    if predicate:
        return _author_predicate(router, scoped, data_name, frame, correction,
                                 verified, rejected_compiler_member, typed_backend)

    # Resolve the mandatory state ABI before asking the model for ANY
    # free-form operations. Unmaterialized state is a planning defect, not
    # something 64 more small-model attempts can fix.
    # Only the host-owned effect method is responsible for state mutation.
    # Observer and predicate helpers for the same behavior must never be
    # forced to write a state just to finish their own scoped task.
    state_slots = _required_state_write_slots(frame) if effect_receipt else {}
    from .runtime_mutation_author import mutation_targets
    runtime_targets = (mutation_targets(frame.get("host_behavior_contract"))
                       if effect_receipt else ())
    statements, blocks, locals_ = [], [], []
    semantic_statements = []
    verified_calls = verified_callback_choices(scoped, frame, predicate=False)
    native_verified_calls, typed_mutation_candidates = _native_callback_choices(
        scoped, frame, runtime_targets, verified_calls)
    if runtime_targets and not (native_verified_calls or typed_mutation_candidates):
        # This is missing implementation authority, NOT permission to infer
        # arbitrary Java source or claim success with a disconnected scalar.
        raise ValueError(
            "CALLBACK_RUNTIME_MUTATION_VERIFIED_API_UNAVAILABLE: "
            + ", ".join(runtime_targets))
    # An inspected callback already has a concrete receiver/argument ABI.
    # Free-form receiver+method JSON cannot be trusted as a gameplay call:
    # production log 34 invented ItemEvents.register(... UseOnCallback ...).
    # In this mode only host-assembled, bytecode-indexed call IDs are admitted.
    evidence_bound = False
    for message in scoped:
        if message.get("role") != "user":
            continue
        try:
            payload = json.loads(message.get("content") or "{}")
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and isinstance(
            payload.get("verified_event_callback"), dict
        ):
            evidence_bound = True
            break
    receipt_name = "__mmmHostEffectApplied"
    while receipt_name in frame["prefix"]:
        receipt_name += "_"
    if effect_receipt:
        statements.append(f"boolean {receipt_name} = false;")

    # Real, ABI-bound production callbacks with explicit write obligations
    # are lowered as host-owned operations, not through an unbounded choice
    # of unrelated Java calls. The previous path accepted repeated
    # source.getPlayer().removeAllEffects() as a "gameplay effect" before
    # asking a 9B model to supply a boolean using arbitrary Java source.
    if effect_receipt and (evidence_bound or typed_backend is not None) and (state_slots or runtime_targets):
        completed = list(statements)
        if state_slots:
            _complete_required_state_effects(
                router, scoped, data_name=data_name, frame=frame,
                statements=completed, semantic_statements=semantic_statements,
                receipt_name=receipt_name, effect_receipt=True, slots=state_slots,
                typed_values=True, typed_backend=typed_backend,
            )
        if runtime_targets:
            from .runtime_mutation_author import author_runtime_mutation_calls
            author_runtime_mutation_calls(
                router, scoped, data_name=data_name, frame=frame,
                verified_calls=native_verified_calls,
                typed_candidates=typed_mutation_candidates,
                targets=runtime_targets, statements=completed,
                semantic_statements=semantic_statements,
                effect_receipt=True, receipt_name=receipt_name, typed_backend=typed_backend,
            )
        completed.append(f"return {receipt_name};")
        source = frame["prefix"] + "\n".join(completed) + frame["suffix"]
        if rejected_compiler_member is not None and _same_compiled_member(
            source, rejected_compiler_member
        ):
            raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
        if state_slots:
            _require_canonical_state_effects(source, frame)
        return validate_generated_java_source(
            source, frame, frame["prefix"], frame["suffix"]
        )

    if typed_backend is not None:
        return typed_backend.effect(router, scoped, data_name=data_name, frame=frame,
                                    receipt=effect_receipt, rejected=rejected_compiler_member)

    effects = 0
    blocked_operations: set[str] = set()
    for index in range(64):
        # A gameplay transition with mandatory writes is an atomic EFFECT.
        # Its activation and preconditions live in the separately authored
        # predicate/observer methods. Allowing the model to wrap required
        # mutations in local if/while branches caused false success or late
        # unconditional writes. Prohibit that unbounded control flow here.
        supported_actions = (
            ("call", "assign", "declare")
            if state_slots or runtime_targets else
            ("call", "assign", "declare", "if", "while", "foreach")
        )
        choices = [kind for kind in supported_actions
                   if kind not in blocked_operations
                   and (kind != "call" or verified_calls or not evidence_bound)]
        if blocks:
            choices.append("end")
            if blocks[-1] == "if":
                choices.append("else")
        if any(b in {"while", "foreach"} for b in blocks):
            choices.extend(["break", "continue"])
        if (effects or state_slots or runtime_targets) and not blocks:
            choices.append("complete")
        context = {**correction, "accepted_host_statements": semantic_statements, "host_locals": locals_,
                   "open_blocks": blocks, "next_operation": index,
                   "blocked_non_effect_operations": sorted(blocked_operations)}
        action = _ask(router, scoped, name=f"{data_name}_operation_{index}",
                      schema=_object({"action": {"type": "string", "enum": choices}}),
                      context=context, lower=lambda row: row["action"])
        if action == "complete":
            completed = [*statements]
            if state_slots:
                _complete_required_state_effects(
                    router, scoped, data_name=data_name, frame=frame,
                    statements=completed, semantic_statements=semantic_statements,
                    receipt_name=receipt_name, effect_receipt=effect_receipt,
                    slots=state_slots,
                )
            if runtime_targets:
                # Appending mutations after an authored branch would silently
                # execute writes even when its condition was false. This must
                # become a separate host-authored guarded effect work item,
                # not a source repair through unconditional invocation.
                if any(
                    statement.lstrip().startswith((
                        "if (", "while (", "for (", "} else", "switch ("))
                    for statement in semantic_statements
                ):
                    raise ValueError(
                        "CALLBACK_RUNTIME_MUTATION_CONTROL_FLOW_UNRESOLVED: "
                        + ", ".join(runtime_targets))
                from .runtime_mutation_author import author_runtime_mutation_calls
                author_runtime_mutation_calls(
                    router, scoped, data_name=data_name, frame=frame,
                    verified_calls=native_verified_calls,
                    typed_candidates=typed_mutation_candidates,
                    targets=runtime_targets,
                    statements=completed,
                    semantic_statements=semantic_statements,
                    effect_receipt=effect_receipt, receipt_name=receipt_name,
                )
            if effect_receipt:
                completed.append(f"return {receipt_name};")
            source = frame["prefix"] + "\n".join(completed) + frame["suffix"]
            if rejected_compiler_member is not None and _same_compiled_member(source, rejected_compiler_member):
                raise ValueError("CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED")
            if state_slots:
                _require_canonical_state_effects(source, frame)
            return validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
        new_local = f"mmmValue{len(locals_)}"

        def lower_operation(row, action=action, new_local=new_local):
            if action == "call":
                receiver = parse_expression(row["receiver"])
                method = identifier(row["method"])
                arguments = ", ".join(parse_expression(v) for v in row["arguments"])
                code = f"{receiver}.{method}({arguments});"
            elif action == "assign":
                target = parse_expression(row["target"])
                value = parse_expression(row["value"])
                code = f"{target} {row['operator']} {value};"
            else:
                expression = (parse_initializer(row["expression"], host_local=new_local)
                              if action == "declare" else parse_expression(
                                  row["expression"], predicate=action in {"if", "while"}))
                if action == "declare":
                    code = f"var {new_local} = {expression};"
                elif action == "foreach":
                    code = f"for (var {new_local} : {expression}) {{"
                else:
                    code = f"{action} ({expression}) {{"
            # Check a balanced trial, including all already accepted blocks.
            trial_blocks = len(blocks) + int(action in {"if", "while", "foreach"})
            source = (frame["prefix"] + "\n".join([*statements, code])
                      + "\n}" * trial_blocks + frame["suffix"])
            validate_generated_java_source(source, frame, frame["prefix"], frame["suffix"])
            _validate_state(source, frame)
            return code

        if action in _SCHEMAS:
            try:
                code = _author_operation(
                    router, scoped, data_name, index, action, context, verified_calls,
                    frame, statements, blocks, new_local, lower_operation)
            except ValueError as exc:
                if (action == "declare"
                        and "CALLBACK_HOST_RECEIPT_NOT_AN_EFFECT" in str(exc)):
                    # A captured 9B response repeatedly declared the private
                    # effect receipt instead of mutating game state. Repeating
                    # the same value-only slot cannot solve that ownership
                    # mismatch. Disallow this non-effect action and ask for a
                    # different semantic operation; never mark success here.
                    blocked_operations.add("declare")
                    continue
                raise
            statements.append(code)
            semantic_statements.append(code)
            # A local declaration is an intermediate value, never a
            # gameplay write. Previously `var temp = player.someMethod()`
            # could set the host success receipt and terminate the feature
            # without mutating its requested game state.
            effect_attempted = action in {"call", "assign"} and _effect_operation(action, code)
            effects += int(effect_attempted)
            if effect_receipt and effect_attempted:
                statements.append(f"{receipt_name} = true;")
            if action in {"declare", "foreach"}:
                locals_.append(new_local)
            if action in {"if", "while", "foreach"}:
                blocks.append(action)
        elif action == "end":
            blocks.pop()
            statements.append("}")
            semantic_statements.append("}")
        elif action == "else":
            blocks[-1] = "else"
            statements.append("} else {")
            semantic_statements.append("} else {")
        else:
            statements.append(action + ";")
            semantic_statements.append(action + ";")
    raise ValueError("CALLBACK_OPERATION_LIMIT: assigned effect requires decomposition")


__all__ = ["author_callback_body", "parse_expression"]
