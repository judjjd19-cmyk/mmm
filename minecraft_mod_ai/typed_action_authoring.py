"""Bounded UI input contracts, then one typed server body per action.

The client cannot choose a function, actor, or state key. Those identities come
from the host's persisted binding, not an English dispatcher string.
"""

from __future__ import annotations

from .token_budgeted_text import token_budgeted_text, token_budgeted_array

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
import json
import re

from .typed_action_contract import (
    SCALARS, action_bindings, default_action_text_capacity, MAX_ACTION_INPUT_LENGTH,
)
from .ui_action_source_lowering import _expression, _host_lower_ui_action_body, _mutation_writes
from .request_record_ownership import same_action_source
from .source_ui_actions import action_identity as action_identity
from .source_ui_actions import (
    validate_action_metadata, _effective_state_mutation, action_display_label, is_native_interaction, has_typed_client_actions,
)


def preflight_state_guard_semantics(sections):
    """Validate typed state guard inputs before any method-body generation.

    A comparison of a variable with itself proves no prerequisite, and an
    ordering comparison against string-typed currency cannot implement a
    numeric purchase or launch gate. Neither is an actionable game contract.
    """
    from .authored_structured_design import active_concern_records

    model = active_concern_records(sections, "state_model")
    types = {
        row["name"]: row.get("type")
        for row in model.get("variables", ())
        if isinstance(row, Mapping) and isinstance(row.get("name"), str)
    }

    from .state_source_draft_repair import (
        guard_nonboolean_refs, overwritten_enum_targets, incompatible_guard_comparisons,
        predicate_context_write_conflicts,
    )
    from .structured_state_runtime import StateSymbolTable
    symbols = StateSymbolTable(model.get("variables", ()))

    def visit(node, section):
        if isinstance(node, Mapping):
            if node.get("kind") == "compare":
                op = node.get("op")
                left = node.get("left")
                right = node.get("right")
                if (op in {"==", "!=", "<", "<=", ">", ">="}
                        and isinstance(left, Mapping)
                        and isinstance(right, Mapping) and left == right):
                    raise ValueError(
                        "STATE_GUARD_TAUTOLOGY: "
                        + section + " compares an expression with itself"
                    )
                if op in {"<", "<=", ">", ">="}:
                    for expr in (left, right):
                        if (isinstance(expr, Mapping)
                                and expr.get("kind") == "state_ref"
                                and types.get(expr.get("name")) == "string"):
                            raise ValueError(
                                "STATE_GUARD_NONNUMERIC_ORDERING: "
                                + section + " orders string state "
                                + str(expr.get("name"))
                            )
            for value in node.values():
                visit(value, section)
        elif isinstance(node, (list, tuple)):
            for value in node:
                visit(value, section)

    for collection in ("transitions", "invariants"):
        for index, row in enumerate(model.get(collection, ())):
            field = "guard" if collection == "transitions" else "condition"
            expr = row.get(field)
            path = f"state_model.{collection}[{index}].{field}"
            conflicts = predicate_context_write_conflicts(row, symbols)
            if conflicts:
                raise ValueError("STATE_PREDICATE_CONTEXT_WRITE_CONFLICT: " + path + " "
                                 + repr(conflicts))
            invalid = guard_nonboolean_refs(expr, types)
            if invalid:
                raise ValueError("STATE_GUARD_NONBOOLEAN: " + path + " " + ", ".join(invalid))
            visit(expr, path)
            incompatible = incompatible_guard_comparisons(expr, symbols)
            if incompatible:
                raise ValueError("STATE_GUARD_INCOMPATIBLE_COMPARISON: " + path + " " + ", ".join(incompatible))

    # Reusing the same state ref on the right of a plain assignment leaves the
    # world unchanged. Such rows used to pass the typed state schema and later
    # masquerade as successful gameplay updates.
    mutation_collections = {
        "transitions": "mutation",
        "updates": "mutation",
        "initialization": "initial_state",
        "cleanup": "action",
    }
    for collection, field in mutation_collections.items():
        for index, row in enumerate(model.get(collection, ())):
            if not isinstance(row, Mapping):
                continue
            if collection == "updates":
                conflicts = predicate_context_write_conflicts(row, symbols)
                if conflicts:
                    raise ValueError("STATE_PREDICATE_CONTEXT_WRITE_CONFLICT: "
                                     + f"state_model.{collection}[{index}] " + repr(conflicts))
            overwritten = overwritten_enum_targets(row.get(field, ()), symbols)
            if overwritten:
                raise ValueError("STATE_ENUM_OVERWRITTEN: "
                                 f"state_model.{collection}[{index}].{field} "
                                 + ", ".join(overwritten))
            for assignment in row.get(field, ()) or ():
                if not isinstance(assignment, Mapping):
                    continue
                value = assignment.get("value")
                if (assignment.get("operator", "=") == "="
                        and isinstance(value, Mapping)
                        and value.get("kind") == "state_ref"
                        and value.get("name") == assignment.get("target")):
                    raise ValueError(
                        "STATE_IDENTITY_MUTATION: "
                        f"state_model.{collection}[{index}].{field} "
                        f"assigns {assignment.get('target')!r} to itself"
                    )




def preflight_ui_action_effects(sections, *, strict_source=False):
    """Reject presentation-only command bodies without a source-owned effect.

    A UI label and a typed text field do not define a purchase, craft, trade or
    launch. The caller must supply an executable state transition or an
    explicitly owned gameplay capability before the host can author a server
    command. Reject fabricated self-writes before hundreds of model decisions.
    """
    from .authored_structured_design import active_concern_records
    from .authored_ui_action_bindings import is_presentation_only_interaction

    rows = active_concern_records(sections, "resources_and_ui").get(
        "interactions", ()
    )
    state = active_concern_records(sections, "state_model")
    state_vars = {
        str(item.get("name")) for item in state.get("variables", ())
        if isinstance(item, Mapping) and item.get("name")
    }
    actual_writes = set()
    invalid_writes = []
    for collection in ("updates", "transitions"):
        for row in state.get(collection, ()):
            if not isinstance(row, Mapping):
                continue
            for mutation in row.get("mutation", ()) or ():
                if not isinstance(mutation, Mapping):
                    continue
                target = mutation.get("target")
                value = mutation.get("value")
                same_value = (
                    mutation.get("operator") == "="
                    and isinstance(value, Mapping)
                    and value.get("kind") == "state_ref"
                    and value.get("name") == target
                )
                if _effective_state_mutation(mutation, state_vars):
                    actual_writes.add(str(target))
                elif same_value:
                    invalid_writes.append(str(target))
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        action = row.get("server_action")
        if not isinstance(action, (Mapping, str)):
            continue
        if is_native_interaction(row) or is_presentation_only_interaction(row, state):
            # A pure screen-open event has no server mutation. It must not
            # be promoted to a synthetic command; its separately authored
            # gameplay controls still require executable state effects.
            continue
        intent = str(action.get("intent") if isinstance(action, Mapping) else action).strip()
        # A request to display a screen is not yet a server-side transaction.
        # Keep gameplay commands with explicit action verbs eligible even when
        # their UI title contains 'menu' or 'panel'.
        display_noun = re.search(
            r"\b(?:ui|menu|screen|interface|panel|dialog|window)\b",
            intent, re.I,
        )
        gameplay_verb = re.search(
            r"\b(?:buy|purchase|sell|trade|mine|craft|build|construct|"
            r"upgrade|launch|collect|harvest|equip|claim|fight|attack|"
            r"spawn|create|change|set|save|withdraw|deposit)\b",
            intent, re.I,
        )
        # Only a transaction with the same trigger can justify this command.
        # A launch-time currency reset cannot implement a shipyard purchase,
        # even if both mention the same state variable.
        matching_writes = [
            mutation
            for collection in ("updates", "transitions")
            for change in state.get(collection, ())
            if isinstance(change, Mapping)
            and same_action_source(change, row)
            for mutation in (change.get("mutation") or ())
            if _effective_state_mutation(mutation, state_vars)
            and mutation.get("target") in actual_writes
        ]
        if not matching_writes and (strict_source or (display_noun and not gameplay_verb)):
            raise ValueError(
                ("ACTION_UI_EFFECT_UNBOUND: " if actual_writes
                 else "ACTION_DESIGN_NO_EXECUTABLE_EFFECT: ") + intent[:160]
                + "; no state mutation belongs to this UI trigger. "
                "The UI opening is not a purchase, and an unrelated state "
                "write cannot implement the requested server transaction. "
                "Author a source-owned input-bound update or transition, "
                "or separate the read-only screen from mutating actions."
            )


def preflight_ui_action_source_abi(sections, capabilities):
    """Type-check source-owned UI effects before expensive content generation.

    Earlier preflight verified ownership but only the late typed compiler
    checked whether a purported context_ref really existed in the action's
    input ABI. A model-generated `context_ref('true')` could therefore run
    hundreds of unrelated planning calls before failing as a Java identifier.
    No client field, state value or effect is inferred here.
    """
    from .authored_structured_design import active_concern_records
    from .authored_ui_action_bindings import is_presentation_only_interaction
    from .typed_plan_authoring import _extract_state_variable_types
    from .typed_plan_ir import _Validator, state_value_matches

    state = active_concern_records(sections, "state_model")
    state_types = _extract_state_variable_types(sections)
    validator = _Validator({}, capabilities or {})
    actions = active_concern_records(sections, "resources_and_ui").get(
        "interactions", ()
    )
    source_rules = (
        row
        for concern in ("updates", "transitions")
        for row in state.get(concern, ())
        if isinstance(row, Mapping)
    )
    rules = tuple(source_rules)
    for row in actions:
        if not isinstance(row, Mapping):
            continue
        action = row.get("server_action")
        if (not isinstance(action, Mapping)
                or is_native_interaction(row)
                or is_presentation_only_interaction(row, state)):
            continue
        metadata = validate_action_metadata(action)
        inputs = {item["name"]: item["type"] for item in metadata["inputs"]}
        for rule in rules:
            if not same_action_source(rule, row):
                continue
            guard = rule.get("guard")
            if guard is not None:
                try:
                    result = _expression(guard, "boolean", inputs, state_types)
                    typ = validator.expression(
                        result, inputs, "preflight.ui.guard", "ui_preflight"
                    )
                    if typ != "boolean":
                        raise ValueError("guard must be boolean")
                except ValueError as exc:
                    raise ValueError(
                        "ACTION_UI_GUARD_ABI_UNBOUND: " + str(exc)
                    ) from exc
            for mutation in rule.get("mutation", ()) or ():
                target = mutation.get("target")
                if target not in state_types:
                    raise ValueError(
                        "ACTION_UI_STATE_ABI_UNBOUND: " + str(target)
                    )
                try:
                    expected = state_types[target]
                    # Validate the COMPLETE production write, including its
                    # operator, rather than checking just the right-hand value.
                    # This cannot silently invent an input or bypass a bad op.
                    write = _mutation_writes(
                        "preflight.ui", [mutation], inputs, state_types,
                    )[0]
                    typ = validator.expression(
                        write["value"], inputs, "preflight.ui.value", "ui_preflight"
                    )
                    if not state_value_matches(expected, typ):
                        raise ValueError(
                            f"type mismatch: expected {expected}, got {typ}"
                        )
                except ValueError as exc:
                    raise ValueError(
                        "ACTION_UI_VALUE_ABI_UNBOUND: " + str(exc)
                    ) from exc



def _checked_action_target(router, minecraft_version=""):
    version = str(
        minecraft_version
        or getattr(router, "_mmm_requested_minecraft_version", "")
        or getattr(
            getattr(router, "_mmm_target_adapter", None), "minecraft_version", ""
        )
        or getattr(router, "_mmm_existing_minecraft_version", "")
    )
    return not version or version == "26.2"




def action_metadata_schema():
    common = {
        "name": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"},
        "label": token_budgeted_text(),
    }
    branches = []
    for kind in SCALARS:
        fields = {**common, "type": {"type": "string", "const": kind}}
        if kind in {"int", "long", "double"}:
            value_type = "number" if kind == "double" else "integer"
            fields.update(
                {"minimum": {"type": value_type}, "maximum": {"type": value_type}}
            )
        elif kind == "string":
            fields.update(
                {
                    "max_length": {"type": "integer", "minimum": 0, "maximum": MAX_ACTION_INPUT_LENGTH},
                    "choices": token_budgeted_array(token_budgeted_text({"type": "string"})),
                }
            )
        required = list(fields)
        if kind == "string":
            # Host-derived collection transport is an optional string ABI
            # annotation. Scalar action contracts retain their exact shape.
            fields["encoding"] = {"enum": ["selection_tokens", "inventory_slots"]}
        branches.append(
            {
                "type": "object",
                "properties": fields,
                "required": required,
                "additionalProperties": False,
            }
        )
    return {
        "type": "object",
        "properties": {
            "intent": token_budgeted_text(),
            "label": token_budgeted_text(),
            "inputs": token_budgeted_array({"oneOf": branches}),
        },
        "required": ["intent", "inputs"],
        "additionalProperties": False,
    }




def _complete_action_input(ask, row, *, count):
    """Host-owned bounds and unrestricted text ABI for one admitted user field."""
    head = row
    if head["type"] in {"int", "long", "double"}:
        if head["type"] == "double":
            numeric = {
                "type": "string",
                "minLength": 1,
                "maxLength": 24,
                "pattern": r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?$",
            }
        else:
            bits = 32 if head["type"] == "int" else 64
            numeric = {
                "type": "integer",
                "minimum": -(2 ** (bits - 1)),
                "maximum": 2 ** (bits - 1) - 1,
            }
        row.update(
            ask(
                "input_bounds",
                {"minimum": numeric, "maximum": numeric},
                input=row,
            )
        )
        if head["type"] == "double":
            row["minimum"], row["maximum"] = (
                float(row["minimum"]),
                float(row["maximum"]),
            )
    elif head["type"] == "string":
        # A list of legal server values is not present in this prose
        # interaction. Never ask the small model to manufacture choices:
        # it repeated a screen title eight times in production, and even
        # unique fabricated options would not be authoritative. Empty
        # choices means text entry, subject to server-side validation.
        # The host chooses a UTF-8/command-safe byte budget.
        row["max_length"] = default_action_text_capacity(count)
        row["choices"] = []
    return row


_ACTION_INPUT_DECISIONS = {
    "label": "Name the action or screen. This is not an input field.",
    "input_origin": (
        "Classify one explicitly named action operand. client_input is a "
        "player-selected or player-entered value. server_state is permitted "
        "only because an exact, verified named state variable exists. "
        "Do not classify an unverified value as server-owned."
    ),
    "input_argument_type": (
        "Choose the scalar type for the exact source action argument_name. "
        "The argument identity is already fixed by the source; do not rename "
        "the argument or invent an additional value."
    ),
    "input_count": (
        "Count only distinct player-supplied values needed by this action. "
        "Opening a screen does not itself supply a value. Use zero when "
        "there is no player choice or text/number entry."
    ),
    "input_type": (
        "Define one player-supplied value at input_index. The label names "
        "that value or choice, never the screen, service, action, displayed "
        "balance or result. Choose the scalar type of the supplied value."
    ),
    "input_bounds": (
        "Define the minimum and maximum for the one supplied numeric input, "
        "using its declared type and the action's actual constraints."
    ),
}


def _action_input_asker(router, record, budget, state_context, requested_prompt):
    from .fixed_template_generation import _validate_native_arguments

    def ask(name, properties, **context):
        if budget is not None:
            budget.consume("ui_action." + name)
        schema = {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }
        response = router.generate_structured_data(
            "planner",
            [
                {
                    "role": "system",
                    "content": (
                        "Define the requested UI action's input ABI, one bounded decision at a time. "
                        "Only values the user actually supplies are client inputs. Currency, prices, "
                        "permissions and world facts remain server-owned. Do not add a different "
                        "gameplay trigger, Java, new features, or a notification-only replacement."
                        " Current decision: " + _ACTION_INPUT_DECISIONS[name]
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"decision": name, "interaction": record,
                         "requested_prompt": requested_prompt,
                         "state_context": state_context, **context}, ensure_ascii=False
                    ),
                },
            ],
            data_name="ui_action_" + name,
            parameters=schema,
        )
        return _validate_native_arguments(response, schema)


    return ask


def _call_style_action_arguments(record):
    """Read named operands only from an unambiguous source action signature.

    This is an ABI hint, not an inference from gameplay words. Narrative
    sentences and expressions are left for the existing design authoring.
    """
    action = record.get("server_action") if isinstance(record, Mapping) else ""
    if isinstance(action, Mapping):
        action = action.get("intent", "")
    if not isinstance(action, str):
        return None
    matched = re.fullmatch(
        r"\s*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
        r"\s*\(\s*([A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*)?\s*\)\s*",
        action,
    )
    if matched is None:
        return None
    values = [value.strip() for value in (matched.group(1) or "").split(",") if value.strip()]
    if len(values) > 16 or len(set(values)) != len(values) or any(len(v) > 64 for v in values):
        raise ValueError("ACTION_SOURCE_SIGNATURE_INVALID")
    return values


def _selected_action_arguments(record):
    """Preserve a selected row's exact ID when the transaction consumes it."""
    trigger = str(record.get("trigger") or "")
    action = record.get("server_action")
    if isinstance(action, Mapping):
        action = action.get("intent")
    selection = re.compile(r"\b(?:taps?|clicks?|selects?|chooses?)\b[^.;]{0,80}"
                           r"\bwhose\s+([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
    named = [
        name for name in selection.findall(trigger)
        if re.search(r"\b(?:tapped|clicked|selected|chosen)\s+" + re.escape(name) + r"\b",
                     str(action or ""))
    ]
    receipt = record.get("source_interaction_partition") or {}
    if receipt.get("part") == "submit" and receipt.get("input"):
        # The host's partition binds this exact submitted operand before
        # authoring. An older empty input form cannot erase the selection.
        named.append(receipt["input"])
    if receipt.get("part") == "submit":
        from .source_open_submit_clauses import client_receive_operands
        named.extend(row["name"] for row in client_receive_operands(receipt.get("submission")))
    return list(dict.fromkeys(named))


def _received_selection_fields(record):
    from .source_open_submit_clauses import client_receive_operands
    receipt = record.get("source_interaction_partition") or {}
    if receipt.get("part") != "submit":
        return []
    operands = client_receive_operands(receipt.get("submission"))
    # The exact outbound-list partition establishes a registry ID port;
    # its type is not another model-authored choice.
    from .source_open_submit_clauses import nominal_selection_operand
    nominal = nominal_selection_operand(receipt.get("submission"))
    if (not nominal and receipt.get("input") and not operands
            and str(receipt.get("submission")).endswith(("ServerMessage", "ServerPacket"))):
        from .source_occurrence_integrity import occurrence_family
        from .source_open_submit_clauses import effect_partition
        original = json.loads(receipt["original_json"])
        nominal = (effect_partition(original, occurrence_family) or {}).get("selection_operand")
    if nominal and receipt.get("input") == nominal:
        from .source_interaction_partition import validate_partition_rows
        validate_partition_rows([record], require_pair=False)
        operands = [{"name": nominal, "collection": False}]
    result = []
    for operand in operands:
        name = operand["name"]
        # A selected identifier or explicit collection is transported as
        # text, not an inferred numeric index or arbitrary client object.
        if operand["collection"] or name.lower().endswith("_id") or name.endswith("Id"):
            field = {"name": name, "type": "string", "label": name.replace("_", " "),
                     "max_length": default_action_text_capacity(len(operands)), "choices": []}
            if operand["collection"]:
                action = record.get("server_action")
                intent = action.get("intent", "") if isinstance(action, Mapping) else str(action or "")
                # Only an explicitly submitted slot collection belonging to
                # an actual inventory transaction gets an inventory picker.
                # Generic collections of registry IDs remain selection tokens.
                slots = re.search(r"(?:^|_)slots?(?:_|$)", name, re.I)
                inventory = re.search(r"\b(?:player(?:'s)?\s+inventory|from\s+(?:the\s+)?inventory)\b",
                                      intent, re.I)
                field["encoding"] = "inventory_slots" if slots and inventory else "selection_tokens"
            result.append(field)
    return result


def _author_named_action_inputs(ask, names, state_context, *, client_input=False):
    """Bind every explicit action operand to client input or verified state.

    A model never gets to reduce the number of required signature operands.
    Unknown server values cannot be silently treated as available state.
    """
    types = {row["name"]: row["type"]
             for row in (state_context or {}).get("variables", ())
             if isinstance(row, Mapping) and row.get("name") and row.get("type")}
    inputs = []
    for index, name in enumerate(names):
        if name in types and not client_input:
            origin = ask(
                "input_origin", {"origin": {"type": "string",
                    "enum": ["client_input", "server_state"]}},
                argument_name=name, input_index=index,
                verified_server_state_type=types[name],
            )["origin"]
            if origin == "server_state":
                continue
        typ = types.get(name)
        if typ not in SCALARS:
            typ = ask(
                "input_argument_type", {"type": {"type": "string", "enum": list(SCALARS)}},
                argument_name=name, input_index=index, accepted_inputs=inputs,
            )["type"]
        row = {"name": name, "type": typ, "label": name.replace("_", " ")}
        inputs.append(_complete_action_input(ask, row, count=len(names)))
    return inputs


def _author_prose_action_inputs(ask, *, record=None, state_context=None):
    title = ask(
        "label", {"label": token_budgeted_text()}
    )["label"]
    operands = _call_style_action_arguments(record)
    if operands is not None:
        return title, _author_named_action_inputs(ask, operands, state_context)
    selected = _selected_action_arguments(record or {})
    if selected:
        return title, _author_named_action_inputs(ask, selected, state_context, client_input=True)
    # Propose exactly the player-supplied controls required by the action.
    # The command transport and compiled method ABI, not a prose count cap,
    # determine whether the resulting action is representable.
    count = ask(
        "input_count", {"count": {"type": "integer", "minimum": 0}}
    )["count"]
    inputs = []
    for index in range(count):
        head = ask(
            "input_type",
            {
                "type": {"type": "string", "enum": list(SCALARS)},
                "label": token_budgeted_text(),
            },
            input_index=index,
            accepted_inputs=inputs,
        )
        # The small model can repeat the entire screen title or an earlier
        # control when a requested input count exceeds the real form.
        # Do not synthesize duplicate inputs: request one grounded correction,
        # and treat a repeated prior control as the end of the list.
        previous = {entry["label"].strip().casefold() for entry in inputs}
        screen_label = title.strip().casefold()
        label = head["label"].strip().casefold()
        if label == screen_label or label in previous:
            head = ask(
                "input_type",
                {
                    "type": {"type": "string", "enum": list(SCALARS)},
                    "label": token_budgeted_text(),
                },
                input_index=index,
                accepted_inputs=inputs,
                rejected_input=head,
                correction="Name a DISTINCT user-supplied field, not the screen title or a prior field. If no other field exists, do not invent an option.",
            )
            label = head["label"].strip().casefold()
        if label in previous:
            break
        if label == screen_label:
            raise ValueError(
                "ACTION_INPUT_NOT_A_PLAYER_VALUE: "
                + json.dumps({"input_index": index, "label": head["label"]}, ensure_ascii=False)
            )
        row = {"name": "input_" + str(len(inputs) + 1), **head}
        row = _complete_action_input(ask, row, count=count)
        inputs.append(row)
    return title, inputs


def _verified_action_source_inputs(record, sections):
    """Return only inputs proven by executable source expressions, if present."""
    if sections is None:
        return None
    from .authored_structured_design import active_concern_records
    from .ui_action_input_source import source_action_inputs

    state = active_concern_records(sections, "state_model")
    interactions = active_concern_records(
        sections, "resources_and_ui").get("interactions", ())
    return source_action_inputs(
        record, state, interactions, validate_expression=_expression)


def ensure_action_display_label(router, record, metadata, *, budget=None,
                                requested_prompt="", state_context=None):
    """Preserve a stored explicit label or the legacy exact-intent fallback."""
    return validate_action_metadata(metadata)


def _action_metadata_needs_reconciliation(record, sections):
    """Prevent saved but incomplete action forms from bypassing migration."""
    raw = record.get("server_action")
    if not isinstance(raw, Mapping):
        return False
    metadata = validate_action_metadata(raw)
    declared = {field["name"]: field["type"] for field in metadata["inputs"]}
    fields = {field["name"]: field for field in metadata["inputs"]}
    if any(fields.get(field["name"], {}).get("type") != field["type"]
           or fields.get(field["name"], {}).get("encoding") != field.get("encoding")
           for field in _received_selection_fields(record)):
        return True
    sourced = _verified_action_source_inputs(record, sections)
    if sourced is not None and any(
            declared.get(field["name"]) != field["type"] for field in sourced):
        return True
    named = [
        *(_call_style_action_arguments(record) or ()),
        *_selected_action_arguments(record),
    ]
    return any(name not in declared for name in named)


def author_action_metadata(router, record, *, budget=None, source_sections=None,
                           requested_prompt=""):
    # The existing action's text is source context, not executable syntax.
    # Preserve it; the actual input ABI and generated body own admission.
    saved_action = record.get("server_action")
    received = _received_selection_fields(record)
    if received and isinstance(saved_action, str):
        saved_action = {"intent": saved_action, "inputs": []}
    selected = _selected_action_arguments(record)
    signature_operands = _call_style_action_arguments(record)
    state_context = {}
    if source_sections is not None:
        from .authored_structured_design import active_concern_records
        state_context = active_concern_records(source_sections, "state_model")
    sourced_inputs = _verified_action_source_inputs(record, source_sections)

    if isinstance(saved_action, Mapping):
        saved_action = validate_action_metadata(saved_action)
        inputs = deepcopy(saved_action["inputs"])
        # Source-owned collection operands must survive an old empty or
        # scalar-only draft. The codec is fixed by the host, not the model.
        for field in received:
            previous = next((i for i, row in enumerate(inputs) if row["name"] == field["name"]), None)
            if previous is None:
                inputs.append(field)
            elif (inputs[previous]["type"] != field["type"]
                  or inputs[previous].get("encoding") != field.get("encoding")):
                inputs[previous] = field
        names = {row["name"]: row for row in inputs}

        # Existing approved bounds and labels are retained. Missing fields
        # proven by executable source expressions are completed without any
        # further small-model inference.
        for required in sourced_inputs or ():
            previous = names.get(required["name"])
            if previous is not None:
                if previous["type"] != required["type"]:
                    raise ValueError(
                        "ACTION_SOURCE_INPUT_TYPE_MISMATCH: " + required["name"])
                continue
            inputs.append(required)
            names[required["name"]] = required

        # Named operands in the original action signature are obligations,
        # not optional entries chosen by the model's previous input_count.
        required_names = list(dict.fromkeys(
            [*(signature_operands or ()), *selected]))
        missing = [name for name in required_names if name not in names]
        if missing:
            ask = _action_input_asker(
                router, record, budget, state_context, requested_prompt)
            inferred = _author_named_action_inputs(
                ask, missing, state_context, client_input=bool(selected))
            inputs.extend(inferred)
        return validate_action_metadata({
            **saved_action, "inputs": inputs,
        })

    if sourced_inputs is not None:
        intent = str(saved_action or "").strip()
        return ensure_action_display_label(router, record, {"intent": intent, "inputs": sourced_inputs},
            budget=budget, requested_prompt=requested_prompt, state_context=state_context)
    ask = _action_input_asker(router, record, budget, state_context, requested_prompt)
    title, inputs = _author_prose_action_inputs(
        ask, record=record, state_context=state_context,
    )
    return validate_action_metadata({
        "intent": str(record.get("server_action") or "").strip() or title,
        "label": title,
        "inputs": inputs,
    })


def _nodes(value):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _nodes(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _nodes(item)


def _admit_body(function, metadata, state_types, capabilities):
    from .typed_plan_ir import _Validator, state_value_matches

    nodes = list(_nodes(function["body"]))
    mutating = {
        key for key, row in capabilities.items() if row.get("gameplay_mutation")
    }
    if not any(
        row.get("op") == "state_set"
        or (row.get("op") == "capability" and row.get("id") in mutating)
        for row in nodes
    ):
        raise ValueError("ACTION_GAMEPLAY_MUTATION_REQUIRED")
    used = {row.get("name") for row in nodes if row.get("op") == "ref"}
    if any(row["name"] not in used for row in metadata["inputs"]):
        raise ValueError("ACTION_DECLARED_INPUT_UNUSED")
    validator = _Validator({}, capabilities)
    for node in nodes:
        if node.get("op") == "state_get":
            key = node["key"]
            if key.get("op") != "literal" or key.get("value") not in state_types:
                raise ValueError("ACTION_STATE_TARGET_NOT_DECLARED")
            if node["type"] != state_types[key["value"]]:
                raise ValueError("ACTION_STATE_TYPE_MISMATCH")

    def block(statements, env):
        for statement in statements:
            if statement["op"] == "let":
                env[statement["name"]] = statement["type"]
            if statement["op"] == "state_set":
                key = statement["key"]
                if key.get("op") != "literal" or key.get("value") not in state_types:
                    raise ValueError("ACTION_STATE_TARGET_NOT_DECLARED")
                actual = validator.expression(
                    statement["value"], env, "action.value", function["id"]
                )
                if not state_value_matches(state_types[key["value"]], actual):
                    raise ValueError("ACTION_STATE_TYPE_MISMATCH")
            for branch in ("then", "else", "body"):
                if isinstance(statement.get(branch), list):
                    nested = dict(env)
                    if statement["op"] == "foreach" and branch == "body":
                        nested[statement["name"]] = statement["type"]
                    block(statement[branch], nested)

    block(function["body"], {p["name"]: p["type"] for p in function["parameters"]})



def _action_parameters(metadata):
    return [{"name": "source", "type": "object"},
            *({"name": row["name"], "type": row["type"]} for row in metadata["inputs"])]


def author_action_functions(
    router,
    source_text,
    sections,
    capabilities,
    *,
    first_index,
    budget=None,
    runtime_owners=(),
    prefer_grounded=False,
    action_ids=None,
):
    from .authored_structured_design import active_concern_records
    from .authored_ui_action_bindings import action_record_identity
    from .typed_plan_authoring import (
        TypedOperationAuthor,
        _extract_state_variable_types,
    )
    from .typed_plan_ir import validate_typed_plan_ir
    from .source_ui_actions import source_ui_body
    from .source_ui_planning import action_preflight_sections, needs_grounded_action_body, admit_action_body

    rows = active_concern_records(sections, "resources_and_ui").get("interactions", ())
    state = active_concern_records(sections, "state_model")
    state_types = _extract_state_variable_types(sections)
    preflight_state_guard_semantics(action_preflight_sections(sections, capabilities))
    preflight_ui_action_effects(action_preflight_sections(sections, capabilities))
    preflight_ui_action_source_abi(sections, capabilities)
    from .authored_ui_action_bindings import is_presentation_only_interaction
    functions, bindings = [], []
    for record in rows:
        if (not isinstance(record.get("server_action"), Mapping)
                or is_native_interaction(record)
                or is_presentation_only_interaction(record, state)):
            continue
        metadata = validate_action_metadata(record["server_action"])
        identity = action_record_identity(record)
        if action_ids is not None and identity not in action_ids:
            continue
        if any(binding["config"]["action"]["id"] == identity for binding in bindings):
            continue
        fn_id = "ui_" + identity
        owned_refs = [
            ref
            for owner in runtime_owners
            if owner.get("feature_id") == "__typed_ui__"
            and owner.get("ui_action") == identity
            for ref in owner.get("worksheet_record_refs", ())
        ]
        semantic_context = {
            "resources_and_ui": {"interactions": [deepcopy(record)]},
            "state_model": state,
        }
        if owned_refs:
            from .request_runtime_records import owner_records

            semantic_context["assigned_runtime_records"] = owner_records(
                sections,
                [
                    owner
                    for owner in runtime_owners
                    if owner.get("ui_action") == identity
                ],
                "__typed_ui__",
            )

        class ActionAuthor(TypedOperationAuthor):
            def _scope_semantic_context(self, scope):
                return semantic_context

            def expression(self, scope, env=None, **kwargs):
                if scope.endswith(".state_context"):
                    return deepcopy(action_context)
                return super().expression(scope, env, **kwargs)

        # Larger source-owned transactions need more *small* decisions, not
        # one large untyped body. The scope and source-owned worksheet determine
        # the work budget; a repeated AST is still rejected independently.
        action_statement_budget = max(
            12, 4 * (1 + len(owned_refs) + len(metadata["inputs"])),
        )
        action_call_budget = max(64, 6 * action_statement_budget)
        author = ActionAuthor(
            router, source_text, sections, capabilities, budget=budget,
            max_calls=action_call_budget,
        )
        parameters = _action_parameters(metadata)
        if "player.uuid" not in (capabilities or {}):
            raise ValueError("ACTION_HOST_PLAYER_CONTEXT_REQUIRED")
        action_context = {
            "op": "map",
            "entries": [
                {
                    "key": {"op": "literal", "type": "string", "value": "player"},
                    "value": {
                        "op": "capability",
                        "id": "player.uuid",
                        "args": [{"op": "ref", "name": "source"}],
                    },
                }
            ],
        }
        body = source_ui_body(record, sections, capabilities)
        if needs_grounded_action_body(prefer_grounded, body):
            # A declared transaction must compile from its source-owned IR.
            # Do not spend dozens of model calls inventing a recursive body
            # when the source has no corresponding executable mutation.
            try:
                body = _host_lower_ui_action_body(
                    record, metadata, owned_refs, sections, state_types,
                )
            except ValueError as error:
                raise ValueError(
                    "ACTION_SOURCE_EFFECT_UNBOUND: " + str(error)
                ) from error
        if body is None:
            try:
                body = author.body(
                    "ui_action." + identity,
                    env={**{p["name"]: p["type"] for p in parameters}, "action_context": "map"},
                    return_type="int",
                    max_statements=action_statement_budget,
                )
            except ValueError as exc:
                if not str(exc).startswith((
                    "TYPED_PLAN_REPEATED_NO_PROGRESS:", "TYPED_PLAN_AUTHORING_LIMIT:",
                    "TYPED_PLAN_SEMANTIC_BUDGET_EXHAUSTED:",
                )):
                    raise
                # Never accept an incomplete model branch as a valid effect.
                try:
                    body = _host_lower_ui_action_body(
                        record, metadata, owned_refs, sections, state_types,
                    )
                except ValueError as lowering_error:
                    raise ValueError(
                        "ACTION_HOST_LOWERING_REQUIRED: model AST did not progress; "
                        + str(lowering_error)
                    ) from exc
        for node in list(_nodes(body)):
            if node.get("op") == "set" and node.get("name") in {
                "source",
                "action_context",
            }:
                raise ValueError("ACTION_HOST_CONTEXT_IS_IMMUTABLE")
            if node.get("op") in {"state_get", "state_set"}:
                node["context"] = deepcopy(action_context)
            if node.get("op") == "ref" and node.get("name") == "action_context":
                node.clear()
                node.update(deepcopy(action_context))
        function = {
            "id": fn_id,
            "parameters": parameters,
            "return_type": "int",
            "covers": sorted(
                {
                    "resources_and_ui.interactions",
                    *(ref.split("[", 1)[0] for ref in owned_refs),
                }
            ),
            "body": body,
        }
        admit_action_body(function, record, sections, metadata, state_types, capabilities or {}, _admit_body)
        functions.append(function)
        bindings.append(
            {
                "event": "command",
                "function": fn_id,
                "entry_point_index": first_index + len(bindings),
                "config": {
                    "literal": "mmm_ui_" + identity.removeprefix("action_"),
                    "permission_level": 0,
                    "action": {
                        "id": identity,
                        "label": action_display_label(metadata),
                        "inputs": metadata["inputs"],
                    },
                },
            }
        )
    validate_typed_plan_ir(
        {
            "schema_version": "mmm/typed-plan-ir-v1",
            "source_sha256": "0" * 64,
            "functions": functions,
            "event_bindings": bindings,
            "initialize": [],
        },
        capabilities=capabilities,
    )
    return functions, bindings


def _action_capability_contracts(plan, sections):
    from .source_ui_planning import production_ui_capabilities
    from .typed_host_capabilities import typed_host_capability_contracts
    return production_ui_capabilities(typed_host_capability_contracts(), sections, plan.request_scope)


def migrate_ui_action_plan(router, plan, *, minecraft_version=""):
    """Upgrade saved UI execution, preserving unrelated functions and events."""
    from .authored_structured_design import active_concern_records
    from .authored_ui_action_bindings import (
        _mutating_ui_actions,
        action_record_identity,
        is_presentation_only_interaction,
    )
    from .typed_plan_ir import validate_typed_plan_ir

    rows = [row for row in active_concern_records(plan.structured_sections, "resources_and_ui").get(
        "interactions", ()) if not is_native_interaction(row)]
    existing = {row["id"] for row in action_bindings(plan.typed_plan_ir)}
    legacy = any(b.get("function", "").startswith("uiAction")
                 and b.get("config", {}).get("literal", "").startswith("mmm_action_")
                 for b in plan.typed_plan_ir.get("event_bindings", ()))
    if not rows and not existing and not legacy:
        return plan
    if not _checked_action_target(router, minecraft_version):
        if has_typed_client_actions(rows):
            raise ValueError(
                "ACTION_CLIENT_TARGET_UNSUPPORTED: typed action forms require checked Minecraft 26.2 GUI ABI"
            )
        return plan
    from .authored_structured_design import _feature_original_source_text
    if not existing and not legacy and not _mutating_ui_actions(plan.structured_sections) and not any(
        isinstance(row.get("server_action"), Mapping) for row in rows
    ):
        return plan
    state = active_concern_records(plan.structured_sections, "state_model")
    expected = {
        action_record_identity(row)
        for row in rows
        if (isinstance(row.get("server_action"), Mapping)
            and not is_presentation_only_interaction(row, state))
    }
    if (
        all(isinstance(row.get("server_action"), Mapping)
            or is_presentation_only_interaction(row, state) for row in rows)
        and expected == existing
        and not legacy
        and not any(
            isinstance(row.get("server_action"), Mapping)
            and _action_metadata_needs_reconciliation(
                row, plan.structured_sections)
            for row in rows)
    ):
        return plan
    sections = deepcopy(plan.structured_sections)
    target_rows = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", [])
    identities = {}
    for row in target_rows:
        if is_native_interaction(row):
            continue
        old = action_record_identity(row)
        requirement = next((item for item in plan.request_scope.get("requirements", ())
            if item.get("requirement_id") == row.get("source_requirement_id")), None)
        original_source = _feature_original_source_text(requirement) or plan.requested_prompt
        if is_presentation_only_interaction(row, state):
            continue
        row["server_action"] = author_action_metadata(
            router, row, source_sections=plan.structured_sections,
            requested_prompt=original_source,
        )
        identities[old] = action_record_identity(row)
    content = deepcopy(plan.content_design)
    owners = content.get("_request_runtime_owners", ())
    final_action_ids = {action_record_identity(row) for row in target_rows
                        if isinstance(row.get("server_action"), Mapping)
                        and not is_native_interaction(row)
                        and not is_presentation_only_interaction(row, state)}
    # Reassign only records whose actual action disappeared. A surviving
    # action can inherit the exact record's ownership under its new ID.
    abandoned = []
    retained_owners = []
    for owner in owners:
        if owner.get("feature_id") == "__typed_ui__":
            old_id = owner.get("ui_action")
            new_id = identities.get(old_id, old_id)
            if new_id not in final_action_ids:
                abandoned.extend(owner.get("worksheet_record_refs", ()))
                continue
            owner["ui_action"] = new_id
        retained_owners.append(owner)
    if abandoned:
        from .request_runtime_ownership import author_runtime_ownership
        from .request_runtime_records import _runtime_records, owned_record_refs
        known = set(dict(_runtime_records(sections)))
        surviving = set(abandoned) & known
        reassigned = author_runtime_ownership(router, plan.request_scope, sections,
                                               only_refs=surviving) if surviving else []
        if owned_record_refs(sections, reassigned, include_typed_ui=True) != surviving:
            raise ValueError("UI_ACTION_REMOVED_RUNTIME_OWNER_UNRESOLVED")
        retained_owners.extend(reassigned)
        owned_record_refs(sections, retained_owners, include_typed_ui=True)
    if "_request_runtime_owners" in content:
        content["_request_runtime_owners"] = retained_owners
    owners = retained_owners
    ir = deepcopy(plan.typed_plan_ir)

    def is_ui_binding(row):
        return "action" in row.get("config", {}) or (
            row.get("function", "").startswith("uiAction")
            and row.get("config", {}).get("literal", "").startswith("mmm_action_")
        )

    action_capabilities = _action_capability_contracts(plan, sections)
    from .typed_plan_authoring import _extract_state_variable_types
    from .source_ui_planning import admit_action_body
    types = _extract_state_variable_types(sections)
    final_records = {action_record_identity(row): row for row in target_rows
                     if isinstance(row.get("server_action"), Mapping)
                     and not is_native_interaction(row)
                     and not is_presentation_only_interaction(row, state)}
    functions_by_id = {fn["id"]: fn for fn in ir.get("functions", ())}
    unchanged_ids = {old for old, new in identities.items() if old == new}
    retained_actions = set()
    retained_functions = set()
    for binding in ir.get("event_bindings", ()):
        if not is_ui_binding(binding):
            continue
        action = binding.get("config", {}).get("action") or {}
        identity = action.get("id")
        if identity not in unchanged_ids or identity not in final_records:
            continue
        record = final_records[identity]
        metadata = validate_action_metadata(record["server_action"])
        fn = functions_by_id.get(binding["function"])
        if (identity in retained_actions or binding.get("event") != "command"
                or binding["function"] != "ui_" + identity
                or fn is None or fn.get("parameters") != _action_parameters(metadata)
                or fn.get("return_type") != "int"
                or action != {"id": identity, "label": action_display_label(metadata),
                              "inputs": metadata["inputs"]}):
            continue
        # Revalidate actual implementation, not only its previous action ID.
        try:
            admit_action_body(fn, record, sections, metadata, types,
                              action_capabilities or {}, _admit_body)
        except ValueError:
            # An invalid saved body is not retained; its exact source record
            # will pass the normal authoring and admission path below.
            continue
        retained_actions.add(identity)
        retained_functions.add(binding["function"])
    removed = {row["function"] for row in ir.get("event_bindings", ())
               if is_ui_binding(row) and row["function"] not in retained_functions}
    ir["event_bindings"] = [
        b for b in ir.get("event_bindings", ())
        if not is_ui_binding(b) or b["function"] in retained_functions
    ]
    # Independent bindings own their original callable even if a UI alias
    # is retired. This is true for both legacy and current action IDs.
    # When the same function ID will be regenerated, keep the replacement
    # path so that its existing callers must pass the exact ABI check below.
    replacement_ids = {"ui_" + identity for identity in final_records}
    independent = {b["function"] for b in ir["event_bindings"] if not is_ui_binding(b)}
    removed -= independent - replacement_ids
    ir["functions"] = [fn for fn in ir.get("functions", ()) if fn["id"] not in removed]
    # Other callers may only follow a source-identified action replacement
    # with the identical callable parameter ABI. Never keep an obsolete
    # handler alive simply because a caller still references it.
    rewrites = {}
    for old, new in identities.items():
        old_fn = "ui_" + old
        if old_fn not in removed or new not in final_records:
            continue
        prior = functions_by_id.get(old_fn)
        params = _action_parameters(validate_action_metadata(final_records[new]["server_action"]))
        if prior and prior.get("parameters") == params and prior.get("return_type") == "int":
            rewrites[old_fn] = "ui_" + new
    for node in _nodes([ir["event_bindings"], ir["functions"], ir.get("initialize", [])]):
        target = node.get("function")
        if target not in removed:
            continue
        if target not in rewrites:
            raise ValueError("UI_ACTION_REMOVED_CALLER_REQUIRES_SOURCE_REPAIR: " + target)
        node["function"] = rewrites[target]
    calls = {
        node.get("function")
        for node in _nodes([ir["functions"], ir.get("initialize", [])])
        if node.get("op") == "call"
    }
    calls.update(binding["function"] for binding in ir["event_bindings"])
    if "ui_action_dispatch" not in calls:
        ir["functions"] = [
            fn for fn in ir["functions"] if fn["id"] != "ui_action_dispatch"
        ]
    first = max(
        [
            len(
                active_concern_records(sections, "integration").get("entry_points", ())
            ),
            *(b["entry_point_index"] + 1 for b in ir["event_bindings"]),
        ]
    )
    missing = set(final_records) - retained_actions
    functions, bindings = author_action_functions(
        router,
        plan.text,
        sections,
        action_capabilities,
        first_index=first,
        runtime_owners=owners, prefer_grounded=True, action_ids=missing,
    ) if missing else ([], [])
    ir["functions"].extend(functions)
    ir["event_bindings"].extend(bindings)
    ir = validate_typed_plan_ir(ir, capabilities=action_capabilities)
    return replace(
        plan, structured_sections=sections, typed_plan_ir=ir, content_design=content
    )


def promote_action_sections(router, sections, *, budget=None, minecraft_version="",
                            requested_prompt=""):
    """Resolve concrete inputs before runtime ownership and function authoring."""
    from .authored_ui_action_bindings import (
        _mutating_ui_actions, is_presentation_only_interaction,
    )

    if not _checked_action_target(router, minecraft_version):
        rows = (
            sections.get("resources_and_ui", {})
            .get("specification", {})
            .get("interactions", ())
        )
        if has_typed_client_actions(rows):
            raise ValueError(
                "ACTION_CLIENT_TARGET_UNSUPPORTED: typed action forms require checked Minecraft 26.2 GUI ABI"
            )
        return sections
    from .source_ui_actions import native_interactions
    if not _mutating_ui_actions(sections) and not native_interactions(sections):
        return sections
    result = deepcopy(sections)
    state = (
        result.get("state_model", {})
        .get("specification", {})
    )
    for record in (
        result.get("resources_and_ui", {})
        .get("specification", {})
        .get("interactions", ())
    ):
        if is_native_interaction(record):
            # Keep the approved source action; no user-entered command ABI
            # is inferred for data that must come from the native callback.
            if isinstance(record.get("server_action"), str):
                record["server_action"] = {"intent": record["server_action"], "inputs": []}
            continue
        if is_presentation_only_interaction(record, state):
            continue
        record["server_action"] = author_action_metadata(
            router, record, budget=budget, source_sections=sections,
            requested_prompt=requested_prompt,
        )
    return result
