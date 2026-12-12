"""Host-owned predicate/effect/result control flow for every Fabric callback."""
from __future__ import annotations

import json
from collections.abc import Mapping

from .fixed_template_generation import _validate_native_arguments
from .host_callback_body import parse_expression


def _result_fields(event, symbols):
    result_type = event["return_type"]
    classes = {row["owner"]: row for row in symbols.values()
               if isinstance(row, Mapping) and row.get("kind") == "CLASS" and row.get("owner")}

    def assignable(type_name):
        pending, seen = [type_name], set()
        while pending:
            current = pending.pop()
            if current == result_type:
                return True
            if not current or current in seen:
                continue
            seen.add(current)
            row = classes.get(current, {})
            pending.extend([row.get("superclass"), *row.get("interfaces", ())])
        return False

    return sorted({result_type + "." + row["name"] for row in symbols.values()
                   if isinstance(row, Mapping) and row.get("kind") == "FIELD"
                   and row.get("owner") == result_type and row.get("name")
                   and int(row.get("access") or 0) & 9 == 9
                   and assignable(row.get("return_type"))})


def select_callback_results(router, event, symbols, *, target_path=None):
    """Select semantic result values separately from gameplay implementations.

    Types and public constant fields come from the inspected classpath. No
    guessed PASS/SUCCESS names are injected into generated Java. Callbacks
    without constants use the typed operation graph; javac remains the final
    type authority. Void callbacks do not need any result inference.
    """
    type_name = event["return_type"]
    if event.get("provenance") == "host_source_ui_action":
        return {"unhandled": "0", "handled": "1"}
    if event.get("provenance") == "host_timed_block_operation":
        return {"unhandled": "false", "handled": "true"}
    if event.get("provenance") == "host_typed_ui_action":
        # This event's result convention is host-authored: true means the
        # server effect applied; false rejects the submitted action. The
        # small model must not reverse success and rejection semantics.
        return {"unhandled": "false", "handled": "true"}
    if type_name == "void":
        return {}
    choices = ["false", "true"] if type_name == "boolean" else _result_fields(event, symbols)
    expression_schema = {"type": "string", "enum": choices}
    schema = {"type": "object", "properties": {"expression": expression_schema},
              "required": ["expression"], "additionalProperties": False}
    selected = {}
    for branch in ("unhandled", "handled"):
        messages = [
            {"role": "system", "content": (
                "Choose ONLY the result VALUE for this exact inspected Fabric callback. "
                "The host owns all return statements, conditional dispatch and gameplay "
                "effects. unhandled means the original gameplay condition did not match; "
                "handled means its actual effects have executed. Preserve this callback's "
                "listener chaining semantics; use null only when its API specifies null "
                "as the pass-through result. Do not use a result as a gameplay effect. "
                "Select a verified value or typed operation; never write Java source.")},
            {"role": "user", "content": json.dumps({
                "verified_callback": event, "branch": branch,
                "verified_result_values": choices, "selected_results": selected,
            }, ensure_ascii=False)},
        ]

        if not choices:
            from .first_pass_java_declarations import callback_parameter_metadata
            from .host_typed_callback import compile_standalone_value
            selected[branch] = compile_standalone_value(
                router, messages, symbols=symbols,
                parameters=callback_parameter_metadata(event), java_type=type_name,
                data_name="select_callback_result_graph_" + branch,
                purpose="Return the correct " + branch + " value of the inspected callback without applying gameplay effects.",
                validate=parse_expression, target_path=target_path)
            continue

        def checked_result(response):
            # A syntactically valid JSON model output is not a valid Java
            # expression. Check both before accepting the durable checkpoint.
            value = _validate_native_arguments(response, schema)["expression"]
            return parse_expression(value)

        from .construction_journal import JournaledConstructionRouter
        if isinstance(router, JournaledConstructionRouter):
            selected[branch] = router.generate_validated_structured_data(
                "coder", messages,
                data_name="select_callback_result_" + branch,
                parameters=schema, validate=checked_result,
            )
        else:
            selected[branch] = checked_result(
                router.generate_structured_data(
                    "coder", messages,
                    data_name="select_callback_result_" + branch,
                    parameters=schema,
                )
            )
    return selected


def render_callback_dispatch(condition, effect, arguments, results, *, observers=(), observer_arguments=None, after_success="", effect_call=None):
    # Every missing world/UI source is now a concrete, separately compiled
    # predicate. No gameplay effect can run merely because the broad event
    # predicate matched; all required observers must also evaluate true.
    guards = [condition, *observers]
    if len(guards) != len(set(guards)):
        raise ValueError("CALLBACK_OBSERVER_METHOD_DUPLICATE")
    # An observer/predicate is a read; invoking it again cannot count as
    # applying the callback's effects, even when it returns a boolean.
    if effect in guards:
        raise ValueError("CALLBACK_EFFECT_METHOD_ALIASES_OBSERVER")
    if not all(isinstance(name, str) and name.isidentifier() for name in guards):
        raise ValueError("CALLBACK_OBSERVER_METHOD_INVALID")
    checks = [f"this.{condition}({arguments})"]
    observer_args = arguments if observer_arguments is None else observer_arguments
    checks.extend(f"this.{name}({observer_args})" for name in observers)
    predicate = " && ".join(checks)
    effect_call = effect_call or f"this.{effect}({arguments})"
    if not results:
        if after_success:
            return (f"if ({predicate} && {effect_call}) {{\n"
                    f"    {after_success}\n}}")
        return (f"if ({predicate}) {{\n"
                f"    {effect_call};\n}}")
    negative = (f"!({predicate})" if observers
                else f"!this.{condition}({arguments})")
    return (f"if ({negative}) {{\n"
            f"    return {results['unhandled']};\n}}\n"
            f"if (!{effect_call}) {{\n"
            f"    return {results['unhandled']};\n}}\n"
            + (after_success + "\n" if after_success else "")
            + f"return {results['handled']};")
