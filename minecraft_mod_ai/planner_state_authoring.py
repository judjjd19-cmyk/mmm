"""Author bounded semantic state choices directly as canonical typed state IR."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

from .fixed_template_generation import generate_fixed_template_value
from .model_output_atomicity_contract import effective_structured_output_token_ceiling
from .model_reasoning import repair_reasoning_scope
from .structured_state_runtime import (
    _state_variable_value_kind,
    StateSymbolTable,
    finite_state_values,
    normalize_state_variable_unit,
    mutations_schema,
    state_expr_schema,
    state_variable_default_schema,
    validate_mutation_ir,
    validate_state_expr_ir,
)

STATE_EXPRESSION_FIELDS = frozenset({"guard", "condition"})
STATE_MUTATION_FIELDS = frozenset({"mutation", "initial_state", "action"})
STATE_EXECUTABLE_FIELDS = STATE_EXPRESSION_FIELDS | STATE_MUTATION_FIELDS
def _state_atomic_messages(
    prompt: str,
    *,
    concern: str,
    index: int,
    fields: Sequence[str],
    current_row: Mapping[str, Any] | None = None,
    peer_rows: Sequence[Mapping[str, Any]] = (),
    symbols_text: str = "",
    extra_instruction: str = "",
) -> tuple[dict[str, str], ...]:
    """Build an isolated state-authoring turn with no inherited section prompt."""

    requested = ", ".join(str(field) for field in fields)
    user_parts = [
        "Original user request:\n" + str(prompt or "").strip(),
        "Target: state_model." + concern + "[" + str(index) + "]",
        "Author only these fields: " + requested,
    ]
    if current_row:
        user_parts.append(
            "Already-fixed fields for this same row (read-only):\n"
            + json.dumps(dict(current_row), ensure_ascii=True, sort_keys=True, default=str)
        )
    if peer_rows:
        user_parts.append(
            "Already-authored sibling rows (read-only; keep this row distinct where needed):\n"
            + json.dumps(
                [dict(row) for row in peer_rows if isinstance(row, Mapping)],
                ensure_ascii=True,
                sort_keys=True,
                default=str,
            )
        )
    if symbols_text:
        user_parts.append(symbols_text)
    if extra_instruction:
        user_parts.append(extra_instruction)
    return (
        {
            "role": "system",
            "content": (
                "Fill exactly one host-owned state record projection. Return only the "
                "value or structure explicitly requested for this one field projection. "
                "Never emit a state_model wrapper, a variables/concern array, sibling fields, "
                "Markdown, prose, or loop control. Do not rewrite fields listed as already fixed."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(user_parts),
        },
    )

_STATE_VARIABLE_META_NAMES = frozenset({
    "state",
    "state_model",
    "variable",
    "variables",
    "value",
})


def _used_state_variable_names(
    prior: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    fixed: Mapping[str, Any],
) -> set[str]:
    used = {
        str(candidate.get("name") or "").strip()
        for candidate in (*prior, *rows)
        if isinstance(candidate, Mapping)
        and str(candidate.get("name") or "").strip()
    }
    used.discard(str(fixed.get("name") or "").strip())
    return used


def _semantic_identifier_fragment(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if not text:
        return ""
    candidate = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    if not candidate or not any(char.isalpha() for char in candidate):
        return ""
    if candidate[0].isdigit():
        candidate = "state_" + candidate
    return candidate[:128]


def _canonical_state_variable_name(
    name: str,
    *,
    fixed: Mapping[str, Any],
    used: set[str],
    index: int,
) -> str:
    """Resolve generic/repeated model names to one host-owned stable identifier."""

    candidate = name
    if candidate in _STATE_VARIABLE_META_NAMES or candidate in used:
        for field in ("domain", "unit", "owner"):
            semantic = _semantic_identifier_fragment(fixed.get(field))
            if semantic and semantic not in _STATE_VARIABLE_META_NAMES:
                candidate = semantic
                break
        else:
            candidate = f"state_value_{index + 1}"

    if candidate not in used:
        return candidate

    for ordinal in range(2, 10_000):
        suffix = f"_{ordinal}"
        base = candidate[: max(1, 128 - len(suffix))]
        unique = base + suffix
        if unique not in used:
            return unique
    raise ValueError(
        "STATE_VARIABLE_IDENTIFIER_EXHAUSTED: unable to allocate a unique identifier"
    )


_NUMERIC_STATE_UNITS = frozenset({
    "credits", "credit", "coins", "coin", "money", "currency",
    "gold", "xp", "experience_points", "points",
})


def _requires_numeric_state_type(record: Mapping[str, Any]) -> bool:
    """A declared counting/currency unit cannot be stored as opaque text."""
    return str(record.get("unit") or "").strip().casefold() in _NUMERIC_STATE_UNITS


def _numeric_variable_type_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    result = deepcopy(dict(schema))
    allowed = tuple(x for x in ("int", "long", "double")
                    if x in result.get("enum", ("int", "long", "double")))
    if not allowed:
        raise ValueError("STATE_VARIABLE_NUMERIC_TYPE_UNSUPPORTED")
    result["enum"] = list(allowed)
    return result


def _state_scalar_schema(
    concern: str,
    field: str,
    schema: Mapping[str, Any],
    current_row: Mapping[str, Any],
) -> dict[str, Any]:
    """Narrow scalar state fields from already-fixed host context when possible."""

    result = deepcopy(dict(schema))
    if concern == "variables" and field == "owner":
        from .structured_state_runtime import model_callback_state_owner_schema
        return model_callback_state_owner_schema(result)
    if concern == "variables" and field == "default":
        family = str(current_row.get("type") or "").strip().casefold()
        return state_variable_default_schema(family)
    if (concern == "variables" and field == "type"
            and _requires_numeric_state_type(current_row)):
        return _numeric_variable_type_schema(result)
    return result


def _state_scalar_transport_schema(
    concern: str,
    field: str,
    semantic_schema: Mapping[str, Any],
) -> dict[str, Any]:
    """Expose the same finite semantic contract to the structured decoder.

    State defaults are already narrowed from the host-fixed variable type.  Relaxing
    enum/pattern constraints here let malformed values cross the model boundary and
    fail only after inference.  The llama transport projector supports finite enums
    and bounded patterns, so producer and host validation must share one schema.
    """

    del concern, field
    return deepcopy(dict(semantic_schema))


def author_state_semantic_page(
    router: Any,
    prompt: str,
    *,
    concern: str,
    fields: Sequence[str],
    count: int,
    item_schema: Mapping[str, Any],
    existing_rows: Sequence[Mapping[str, Any]] = (),
    on_additional_call: Any = None,
) -> dict[str, Any]:
    """Author host-fixed state rows and recover failed projections locally.

    The normal route stays one generation per record. If a model exhausts
    the schema-bounded decode allowance, the *failed row only* is retried in
    sequential single-field projections. Earlier rows are never regenerated.
    A valid JSON response with an unauthored field gets one semantic repair
    of that field with the original source and accepted siblings.
    """
    if count <= 0:
        return {concern: []}

    requested = tuple(str(field) for field in fields)
    if not requested:
        raise ValueError("STATE_SEMANTIC_PAGE: at least one field is required")
    properties = item_schema.get("properties")
    if not isinstance(properties, Mapping):
        raise ValueError("STATE_SEMANTIC_PAGE: item schema has no properties")

    from .authored_structured_design import _authored_text_problems
    from .llama_finish_reason_contract import (
        OUTPUT_EXHAUSTED,
        completion_boundary_error,
    )

    rows: list[dict[str, Any]] = []
    prior = tuple(existing_rows or ())
    for index in range(count):
        fixed = (
            dict(prior[index])
            if index < len(prior) and isinstance(prior[index], Mapping)
            else {}
        )

        def author_fields(
            active_fields: tuple[str, ...],
            current: Mapping[str, Any],
            *,
            recover_transport: bool = False,
            repair_feedback: str = "",
        ) -> dict[str, Any]:
            projected_properties: dict[str, Any] = {}
            transport_properties: dict[str, Any] = {}
            for field in active_fields:
                raw_schema = properties.get(field)
                if not isinstance(raw_schema, Mapping):
                    raise ValueError(
                        f"STATE_SEMANTIC_PAGE: missing schema for {concern}.{field}"
                    )
                semantic_schema = _state_scalar_schema(
                    concern, field, raw_schema, current
                )
                projected_properties[field] = semantic_schema
                transport_schema = _state_scalar_transport_schema(
                    concern, field, semantic_schema
                )
                if recover_transport and "pattern" in transport_schema:
                    # llama.cpp PEG may reject a legitimate JSON-schema regex.
                    # Omit only that sampler constraint on bounded recovery;
                    # the original semantic schema is still validated below.
                    transport_schema.pop("pattern")
                transport_properties[field] = transport_schema

            row_schema = {
                "type": "object",
                "properties": transport_properties,
                "required": list(active_fields),
                "additionalProperties": False,
            }
            used_names = (
                _used_state_variable_names(prior, rows, current)
                if concern == "variables" and "name" in active_fields
                else set()
            )
            name_instruction = ""
            if concern == "variables" and "name" in active_fields:
                name_instruction = (
                    "For variables.name, choose a concrete identifier for the distinct mutable "
                    "concept described by the already-fixed fields for this row. Do not use "
                    "container/meta labels such as "
                    + ", ".join(sorted(_STATE_VARIABLE_META_NAMES))
                    + "."
                )
                if used_names:
                    name_instruction += (
                        " Already-used variable names that must not be repeated: "
                        + ", ".join(sorted(used_names))
                        + "."
                    )
            messages = _state_atomic_messages(
                prompt,
                concern=concern,
                index=index,
                fields=active_fields,
                current_row=current,
                peer_rows=rows,
                extra_instruction=(
                    "Return exactly one JSON object containing only the requested fields for "
                    "this row. Do not emit any sibling field, concern array, or wrapper."
                    + (" " + name_instruction if name_instruction else "")
                    + (
                        " This is one final scalar retry: emit a short JSON value "
                        "satisfying the exact field meaning, with no explanation."
                        if recover_transport else ""
                    )
                    + (" " + repair_feedback if repair_feedback else "")
                ),
            )
            raw = generate_fixed_template_value(
                router,
                "planner",
                messages,
                response_schema=row_schema,
                enable_tools=False,
                description=(
                    f"Author state row projection {concern}[{index}]: "
                    + ", ".join(active_fields)
                ),
                output_token_ceiling=effective_structured_output_token_ceiling(row_schema),
                allow_repair_reasoning=bool(repair_feedback),
            )
            if not isinstance(raw, Mapping):
                raise ValueError(
                    f"STATE_SEMANTIC_PAGE: {concern}[{index}] must be an object"
                )
            result: dict[str, Any] = {}
            for field in active_fields:
                if field not in raw:
                    raise ValueError(
                        f"STATE_SEMANTIC_FIELD_INVALID: {concern}[{index}].{field} "
                        "did not return the required host field"
                    )
                value = raw[field]
                errors = tuple(
                    Draft202012Validator(projected_properties[field]).iter_errors(value)
                )
                if errors:
                    detail = "; ".join(error.message for error in errors[:3])
                    raise ValueError(
                        f"STATE_SEMANTIC_FIELD_INVALID: {concern}[{index}].{field}: {detail}"
                    )
                if concern == "variables" and field == "name":
                    value = _canonical_state_variable_name(
                        str(value).strip(),
                        fixed=current,
                        used=used_names,
                        index=index,
                    )
                result[field] = deepcopy(value)
            return result

        def author_scalar(field: str, current: Mapping[str, Any]) -> dict[str, Any]:
            try:
                return author_fields((field,), current)
            except Exception as scalar_exc:
                boundary = completion_boundary_error(scalar_exc)
                if boundary is None or boundary.kind != OUTPUT_EXHAUSTED:
                    raise
                if on_additional_call is not None:
                    on_additional_call()
                print(
                    f"STATE_SCALAR_OUTPUT_EXHAUSTED: one bounded transport "
                    f"retry for {concern}[{index}].{field}",
                    flush=True,
                )
                return author_fields(
                    (field,), current, recover_transport=True,
                )

        try:
            row = author_fields(requested, fixed)
        except Exception as exc:
            boundary = completion_boundary_error(exc)
            if boundary is None or boundary.kind != OUTPUT_EXHAUSTED:
                raise
            if len(requested) == 1:
                if on_additional_call is not None:
                    on_additional_call()
                print(
                    f"STATE_SCALAR_OUTPUT_EXHAUSTED: one bounded transport "
                    f"retry for {concern}[{index}].{requested[0]}",
                    flush=True,
                )
                row = author_fields(
                    requested, fixed, recover_transport=True,
                )
            else:
                print(
                    f"STATE_OUTPUT_EXHAUSTED: splitting {concern}[{index}] into "
                    f"{len(requested)} scalar projections",
                    flush=True,
                )
                row = {}
                for field in requested:
                    if on_additional_call is not None:
                        on_additional_call()
                    row.update(author_scalar(field, {**fixed, **row}))

        for field, value in row.items():
            if not isinstance(value, str):
                continue
            context = {**fixed, **row}
            unit_field = concern == "variables" and field == "unit"
            if unit_field:
                value = normalize_state_variable_unit(value, context)
                row[field] = value
            problems = _authored_text_problems(
                value, section="state_model", concern=concern, field=field, row=context,
            )
            if not problems:
                continue

            if on_additional_call is not None:
                on_additional_call()
            context.pop(field, None)
            print(f"STATE_SEMANTIC_FIELD_REPAIR: {concern}[{index}].{field}", flush=True)
            with repair_reasoning_scope():
                corrected = author_fields(
                    (field,), context,
                    repair_feedback=(
                        "The previous value failed host validation: "
                        + ", ".join(problems)
                        + ". Author a valid value for this field from the original request."
                    ),
                )[field]
            if unit_field:
                corrected = normalize_state_variable_unit(corrected, context)
            remaining = _authored_text_problems(
                corrected, section="state_model", concern=concern, field=field,
                row={**context, field: corrected},
            ) if isinstance(corrected, str) else ()
            if remaining:
                raise ValueError(
                    f"AUTHORED_STRUCTURED_PAGE_UNAUTHORED: {concern}[{index}].{field}: "
                    + ", ".join(remaining)
                )
            row[field] = corrected

        if (concern == "variables" and "type" in requested
                and _requires_numeric_state_type({**fixed, **row})
                and row.get("type") not in {"int", "long", "double"}):
            # The unit is often authored on the same page as the type. A small
            # model may therefore choose 'string' before it has disclosed
            # 'credits'. Re-author only the now-constrained type rather than
            # persisting an unusable currency contract.
            if on_additional_call is not None:
                on_additional_call()
            context = {**fixed, **row}
            context.pop("type", None)
            with repair_reasoning_scope():
                corrected = author_fields(
                    ("type",), context,
                    repair_feedback="The previous type cannot represent this numeric unit.",
                )
            if corrected.get("type") not in {"int", "long", "double"}:
                raise ValueError("STATE_VARIABLE_NUMERIC_TYPE_REQUIRED")
            row["type"] = corrected["type"]
        rows.append(row)

    return {concern: rows}

def _condition_decision_messages(
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    instruction: str,
) -> tuple[dict[str, str], ...]:
    parts = [
        "Original user request:\n" + str(prompt or "").strip(),
        f"Target condition: state_model.{concern}[{index}].{field}",
    ]
    if current:
        parts.append(
            "Already-fixed fields for this row (read-only):\n"
            + json.dumps(
                dict(current),
                ensure_ascii=True,
                sort_keys=True,
                default=str,
            )
        )
    symbols_text = symbols.prompt_text()
    if symbols_text:
        parts.append(symbols_text)
    parts.append(instruction)
    return (
        {
            "role": "system",
            "content": (
                "Make exactly the small condition decision requested by the host. "
                "Return one JSON object matching the supplied schema exactly. "
                "Do not emit guard, condition, kind, left, right, terms, state_model, "
                "or any expression-AST wrapper unless that exact key exists in the schema."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(parts),
        },
    )


def _author_condition_object(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    schema: Mapping[str, Any],
    instruction: str,
    description: str,
) -> dict[str, Any]:
    raw = generate_fixed_template_value(
        router,
        "planner",
        _condition_decision_messages(
            prompt,
            concern=concern,
            field=field,
            index=index,
            current=current,
            symbols=symbols,
            instruction=instruction,
        ),
        response_schema=dict(schema),
        enable_tools=False,
        description=description,
        output_token_ceiling=effective_structured_output_token_ceiling(schema),
    )
    if not isinstance(raw, Mapping):
        raise ValueError(
            "STATE_CONDITION_DECISION: model result must be an object"
        )
    return dict(raw)


def _condition_state_schema(symbols: StateSymbolTable) -> dict[str, Any]:
    declared = sorted(symbols.declared_names)
    if not declared:
        return {"type": "string", "const": "", "maxLength": 1}
    return {
        "type": "string",
        "enum": declared,
        "maxLength": 128,
    }


def _author_condition_left(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    term_index: int,
) -> tuple[dict[str, Any], str]:
    declared = sorted(symbols.declared_names)
    sources = ["context", "true", "false"]
    if declared:
        sources.insert(0, "state")
    schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "enum": sources},
            "state": _condition_state_schema(symbols),
            "context": {
                "type": "string",
                "minLength": 1,
                "maxLength": 24,
                "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]{0,23}$",
            },
            "operator": {
                "type": "string",
                "enum": [
                    "truthy",
                    "falsey",
                    "==",
                    "!=",
                    ">=",
                    "<=",
                    ">",
                    "<",
                ],
            },
        },
        "required": ["source", "state", "context", "operator"],
        "additionalProperties": False,
    }
    raw = _author_condition_object(
        router,
        prompt,
        concern=concern,
        field=field,
        index=index,
        current=current,
        symbols=symbols,
        schema=schema,
        instruction=(
            f"Choose the left operand and operator for condition term {term_index + 1}. "
            "source=state uses state; source=context uses context; source=true/false "
            "is a host boolean literal. The state/context fields are harmless placeholders "
            "when their source is not selected."
        ),
        description=f"Choose condition term {term_index + 1} left operand and operator.",
    )
    source = str(raw["source"])
    operator = str(raw["operator"])
    if source == "state":
        left_name = str(raw["state"])
        record = symbols.variables.get(left_name)
        family = _state_variable_value_kind(record)
        if operator in {"<", "<=", ">", ">="} and family != "number":
            # An invalid numeric comparison is not a reason to abort the
            # entire feature design. Re-author the *left operand*, keeping
            # the numeric predicate intact. Never coerce a string state into
            # a number or quietly weaken the comparison to equality.
            #
            # A currency/counting unit incorrectly declared as string is a
            # declaration defect and must be fixed at the variable source.
            # Rebinding it as untyped context would only hide that defect.
            if isinstance(record, Mapping) and _requires_numeric_state_type(record):
                raise ValueError(
                    "STATE_GUARD_NONNUMERIC_ORDERING: "
                    f"{concern}[{index}].{field} orders {left_name!r} "
                    f"({family}); repair the numeric state declaration"
                )
            numeric_names = sorted(
                name for name in declared
                if _state_variable_value_kind(symbols.variables.get(name)) == "number"
            )
            repair_schema = deepcopy(schema)
            repair_schema["properties"]["source"]["enum"] = (
                ["state", "context"] if numeric_names else ["context"]
            )
            if numeric_names:
                repair_schema["properties"]["state"]["enum"] = numeric_names
            repair_schema["properties"]["operator"]["enum"] = [operator]
            repaired = _author_condition_object(
                router,
                prompt,
                concern=concern,
                field=field,
                index=index,
                current=current,
                symbols=symbols,
                schema=repair_schema,
                instruction=(
                    f"Repair condition term {term_index + 1}: the previous left "
                    f"operand {left_name!r} is a {family}, not a number, so it "
                    f"cannot use operator {operator!r}. Keep that operator and "
                    "choose an actually existing numeric state variable or a "
                    "numeric runtime context value. Do not invent resources, "
                    "substitute an unrelated string, or change the condition's "
                    "meaning merely to satisfy the schema."
                ),
                description=f"Repair numeric condition term {term_index + 1} operand.",
            )
            source = str(repaired["source"])
            if source == "state":
                left_name = str(repaired["state"])
                if left_name not in numeric_names:
                    raise ValueError(
                        "STATE_GUARD_NUMERIC_LEFT_REPAIR_FAILED: "
                        f"{concern}[{index}].{field} selected {left_name!r}"
                    )
                left = {"kind": "state_ref", "name": left_name}
            elif source == "context":
                name = str(repaired["context"])
                if (name in {"true", "false"} or name == left_name
                        or (name in symbols.declared_names and
                            _state_variable_value_kind(symbols.variables.get(name)) != "number")):
                    raise ValueError(
                        "STATE_GUARD_NUMERIC_LEFT_REPAIR_FAILED: "
                        f"{concern}[{index}].{field} has nonnumeric context {name!r}"
                    )
                left = {"kind": "context_ref", "name": name}
            else:
                raise ValueError(
                    "STATE_GUARD_NUMERIC_LEFT_REPAIR_FAILED: "
                    f"{concern}[{index}].{field} invalid numeric source {source!r}"
                )
        else:
            left = {"kind": "state_ref", "name": left_name}
    elif source == "context":
        name = str(raw["context"])
        left = (
            {"kind": "literal", "value": name == "true"}
            if name in {"true", "false"}
            else {"kind": "context_ref", "name": name}
        )
    elif source == "true":
        left = {"kind": "literal", "value": True}
    elif source == "false":
        left = {"kind": "literal", "value": False}
    else:
        raise ValueError(
            f"STATE_CONDITION_DECISION: invalid left source {source!r}"
        )
    return left, operator


def _author_condition_right(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    term_index: int,
    left: Mapping[str, Any],
    operator: str,
) -> dict[str, Any]:
    declared = sorted(symbols.declared_names)
    left_name = left.get("name") if left.get("kind") == "state_ref" else None
    left_family = (
        _state_variable_value_kind(symbols.variables.get(left_name))
        if left_name else "unknown"
    )
    left_values = finite_state_values(symbols.variables.get(left_name))
    eligible_states = [
        name for name in declared
        if name != left_name
        and (operator not in {"<", "<=", ">", ">="}
             or _state_variable_value_kind(symbols.variables.get(name)) == "number")
        and (left_family == "unknown"
             or _state_variable_value_kind(symbols.variables.get(name)) == left_family)
        and (operator != "==" or not left_values
             or not (right_values := finite_state_values(symbols.variables.get(name)))
             or not set(left_values).isdisjoint(right_values))
    ]
    sources = ["context", "number", "string", "true", "false", "null"]
    if operator in {"<", "<=", ">", ">="}:
        sources = ["context", "number"]
    elif left_family == "number":
        sources = ["context", "number", "null"]
    elif left_family == "string":
        sources = ["context", "string", "null"]
    elif left_family == "boolean":
        sources = ["context", "true", "false", "null"]
    if eligible_states:
        sources.insert(0, "state")
    kind_schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "enum": sources},
        },
        "required": ["source"],
        "additionalProperties": False,
    }
    selected = _author_condition_object(
        router,
        prompt,
        concern=concern,
        field=field,
        index=index,
        current=current,
        symbols=symbols,
        schema=kind_schema,
        instruction=(
            f"Choose only the right operand kind for comparison term {term_index + 1}. "
            "A concrete enum member or fixed text is a string literal. Context means "
            "an actual trigger/runtime-supplied value, not the spelling of a constant."
        ),
        description=f"Choose condition term {term_index + 1} right operand kind.",
    )
    source = str(selected["source"])

    if source == "true":
        return {"kind": "literal", "value": True}
    if source == "false":
        return {"kind": "literal", "value": False}
    if source == "null":
        return {"kind": "literal", "value": None}

    if source == "state":
        value_schema = {
            "type": "object",
            "properties": {"value": {"type": "string", "enum": eligible_states}},
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "context":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]{0,23}$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "number":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "pattern": r"^-?[0-9]+(?:\.[0-9]+)?$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "string":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "x-mmm-token-budgeted-text": True,
                    "pattern": r"^[^{}\[\]]*$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
        if left_values and operator == "==":
            value_schema["properties"]["value"] = {"type": "string", "enum": list(left_values)}
    else:
        raise ValueError(
            f"STATE_CONDITION_DECISION: invalid right source {source!r}"
        )

    # A negated character class containing escaped brackets can make the
    # pinned llama.cpp PEG decoder reject an otherwise valid short JSON string.
    # Constrain its type and length in the decoder, but validate the original
    # scalar-only semantic pattern after inference. The two contracts must not
    # be conflated: an invalid literal is still rejected by the host.
    transport_schema = deepcopy(value_schema)
    if source == "string":
        transport_schema["properties"]["value"].pop("pattern", None)

    raw_value = _author_condition_object(
        router,
        prompt,
        concern=concern,
        field=field,
        index=index,
        current=current,
        symbols=symbols,
        schema=transport_schema,
        instruction=(
            f"Choose only the {source} value for comparison term {term_index + 1}."
        ),
        description=f"Choose condition term {term_index + 1} right operand value.",
    )
    if source == "string":
        semantic_errors = tuple(
            Draft202012Validator(value_schema).iter_errors(raw_value)
        )
        if semantic_errors:
            raise ValueError(
                "STATE_CONDITION_DECISION_INVALID: "
                f"{concern}[{index}].{field} term {term_index + 1}: "
                + "; ".join(error.message for error in semantic_errors[:3])
            )
    value = raw_value["value"]
    if source == "state":
        return {"kind": "state_ref", "name": str(value)}
    if source == "context":
        # Grammar-constrained models sometimes choose source=context and
        # spell Java boolean keywords as a field name. These can never be
        # context identifiers; preserve the explicit boolean constant in
        # canonical state IR, not an invalid reference that fails later.
        name = str(value)
        if name in {"true", "false"}:
            return {"kind": "literal", "value": name == "true"}
        return {"kind": "context_ref", "name": name}
    if source == "number":
        return {"kind": "number", "value": str(value)}
    return {"kind": "literal", "value": str(value)}


def _validate_and_repair_complete_guard(expr, *, router, prompt, concern, field, index,
                                        current, symbols, on_additional_call=None):
    """Repair only invalid ordered operands; retain the rest of the condition."""
    from .structured_state_runtime import _state_expr_value_family, _validate_state_comparisons
    def family(node):
        if isinstance(node, Mapping) and node.get("kind") == "context_ref":
            name = node.get("name")
            if name in symbols.declared_names:
                return _state_variable_value_kind(symbols.variables.get(name))
        return _state_expr_value_family(node, symbols)
    def walk(node):
        if not isinstance(node, Mapping):
            return
        if node.get("kind") == "compare":
            if node.get("left") == node.get("right"):
                raise ValueError("STATE_GUARD_TAUTOLOGY: comparison operands are identical")
            if node.get("op") in {"<", "<=", ">", ">="}:
                for side in ("left", "right"):
                    operand = node[side]
                    kind = family(operand)
                    if kind in {"number", "unknown"}:
                        continue
                    name = operand.get("name") if isinstance(operand, Mapping) else None
                    if name in symbols.declared_names and _requires_numeric_state_type(symbols.variables[name]):
                        raise ValueError("STATE_GUARD_NONNUMERIC_ORDERING: repair declared numeric state " + str(name))
                    numeric_names = sorted(name for name in symbols.declared_names
                            if _state_variable_value_kind(symbols.variables.get(name)) == "number")
                    context_branch = {"type": "object", "properties": {
                        "kind": {"const": "context_ref"},
                        "name": {"type": "string", "minLength": 1,
                                 "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]*$"},
                    }, "required": ["kind", "name"], "additionalProperties": False}
                    # Include the canonical numeric constant, not only variable references.
                    # A count threshold need not have a stored state symbol.
                    number_branch = next(branch for branch in state_expr_schema(symbols)["oneOf"]
                                         if branch.get("properties", {}).get("kind", {}).get("const") == "number")
                    branches = [number_branch, context_branch]
                    if numeric_names:
                        branches.insert(0, {"type": "object", "properties": {
                            "kind": {"const": "state_ref"},
                            "name": {"type": "string", "enum": numeric_names},
                        }, "required": ["kind", "name"], "additionalProperties": False})
                    schema = {"type": "object", "properties": {"operand": {"oneOf": branches}},
                              "required": ["operand"], "additionalProperties": False}
                    if on_additional_call is not None:
                        on_additional_call()
                    repaired = _author_condition_object(
                        router, prompt, concern=concern, field=field, index=index,
                        current={**current, "rejected_comparison": deepcopy(node), "repair_side": side},
                        symbols=symbols, schema=schema,
                        instruction="Replace only the invalid ordered operand with the actual numeric threshold, "
                                    "stored state or event value. For a fixed threshold use kind=number "
                                    "with the numeric value as a decimal string. Never repeat the opposite "
                                    "operand, invent an event value, or alias nonnumeric state as context. "
                                    "Keep the operator and all other predicates unchanged.",
                        description="Repair one invalid numeric operand of a complete condition.")
                    candidate = repaired["operand"]
                    if (not Draft202012Validator(schema).is_valid(repaired)
                            or family(candidate) not in {"number", "unknown"}
                            or candidate.get("name") in {"true", "false"}
                            or candidate == node["right" if side == "left" else "left"]):
                        raise ValueError("STATE_GUARD_NUMERIC_OPERAND_REPAIR_FAILED: " + repr(candidate))
                    validate_state_expr_ir(candidate, symbols=symbols)
                    node[side] = candidate
        for child in node.values():
            if isinstance(child, Mapping):
                walk(child)
            elif isinstance(child, list):
                for item in child:
                    walk(item)
    walk(expr)
    _validate_state_comparisons(expr, symbols)
    return expr


def _authoring_mutations_schema(symbols):
    """Closed complete-transaction decoder schema without direct no-op writes."""
    result = deepcopy(mutations_schema(symbols))
    branches = result.get("items", {}).get("oneOf", [])
    if not branches:
        return result
    constrained = []
    for original in branches:
        props = original["properties"]
        target = props["target"]["const"]
        domain = finite_state_values(symbols.variables.get(target))
        original = deepcopy(original)
        if domain:
            alternatives = []
            for branch in original["properties"]["value"]["oneOf"]:
                kind = branch["properties"]["kind"].get("const")
                if kind == "literal":
                    if branch["properties"]["value"].get("type") != "string":
                        continue
                    branch["properties"]["value"] = {"type": "string", "enum": list(domain)}
                elif kind == "state_ref":
                    names = [name for name in branch["properties"]["name"]["enum"]
                             if finite_state_values(symbols.variables.get(name))
                             and set(finite_state_values(symbols.variables.get(name))) <= set(domain)]
                    if not names:
                        continue
                    branch["properties"]["name"]["enum"] = names
                elif kind not in {"context_ref", "enum_cycle"}:
                    continue
                alternatives.append(branch)
            original["properties"]["value"]["oneOf"] = alternatives
        operators = original["properties"]["operator"]["enum"]
        # Direct x = x is never a write. Dependent arithmetic may read x,
        # and explicit compound operators retain their actual operands.
        plain = deepcopy(original)
        plain["properties"]["operator"]["enum"] = ["="]
        choices = []
        for branch in plain["properties"]["value"]["oneOf"]:
            if branch["properties"]["kind"].get("const") == "state_ref":
                names = [name for name in branch["properties"]["name"]["enum"] if name != target]
                if not names:
                    continue
                branch["properties"]["name"]["enum"] = names
            choices.append(branch)
        plain["properties"]["value"]["oneOf"] = choices
        constrained.append(plain)
        other_ops = [op for op in operators if op != "="]
        if other_ops:
            original["properties"]["operator"]["enum"] = other_ops
            original["properties"]["value"]["oneOf"] = [
                branch for branch in original["properties"]["value"]["oneOf"]
                if branch["properties"]["kind"].get("const") != "enum_cycle"
            ]
            constrained.append(original)
    result["items"]["oneOf"] = constrained
    return result


def _author_state_condition(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    count: int,
    symbols: StateSymbolTable,
    current: Mapping[str, Any],
    on_additional_call: Any = None,
) -> dict[str, Any]:
    del count
    # The complete expression is one semantic decision. Splitting the operator
    # and operands across independent calls loses their shared meaning.
    schema = {
        "type": "object",
        "properties": {"expression": state_expr_schema(symbols)},
        "required": ["expression"],
        "additionalProperties": False,
    }
    raw = _author_condition_object(
        router, prompt, concern=concern, field=field, index=index,
        current=current, symbols=symbols, schema=schema,
        instruction=(
            "Author the complete condition as canonical typed expression IR. "
            "Include every actual predicate, together with its operands and operator. "
            "Use state_ref for a declared stored variable and context_ref only "
            "for a genuine event/runtime input. Use literal for fixed strings "
            "and boolean constants. Use kind=number with a decimal-string value for fixed "
            "numeric thresholds. Ordered comparisons require numeric operands; never "
            "compare counts or measurements to booleans, null, or string literals. "
            "Do not compare a value with itself as a "
            "substitute for a real condition. If there is no guard, use "
            "the literal true. Do not invent extra conditions."
        ),
        description="Author one complete state condition.",
    )
    result = _normalize_state_context_keywords(raw["expression"])
    from .state_source_draft_repair import guard_nonboolean_refs
    types = {name: row.get("type") for name, row in symbols.variables.items()}
    invalid = guard_nonboolean_refs(result, types)
    if invalid:
        if on_additional_call is not None:
            on_additional_call()
        repaired = _author_condition_object(
            router, prompt, concern=concern, field=field, index=index,
            current={**current, "rejected_expression": result}, symbols=symbols,
            schema=schema,
            instruction=(
                "The rejected expression uses nonboolean values directly as predicates: "
                + repr(invalid) + ". Reauthor the actual boolean guard. Compare stored "
                "state to its declared values where required. If activation is already "
                "fully determined by the fixed trigger and there is no separate "
                "eligibility condition, return literal true. Never replace a required "
                "predicate with truthiness or invent a new runtime input."
            ),
            description="Repair one nonboolean state predicate before accepting it.",
        )
        result = _normalize_state_context_keywords(repaired["expression"])
        if guard_nonboolean_refs(result, types):
            raise ValueError("STATE_GUARD_NONBOOLEAN_PREDICATE: " + repr(result))
    validate_state_expr_ir(result, symbols=symbols)
    return _validate_and_repair_complete_guard(result, router=router, prompt=prompt,
        concern=concern, field=field, index=index, current=current, symbols=symbols,
        on_additional_call=on_additional_call)


def _normalize_state_context_keywords(value):
    # Preserve the established migration of Java boolean keywords; no
    # semantic rewriting or deletion of authored predicates.
    if isinstance(value, Mapping):
        if value.get("kind") == "context_ref" and value.get("name") in {"true", "false"}:
            return {"kind": "literal", "value": value["name"] == "true"}
        return {key: _normalize_state_context_keywords(child)
                for key, child in value.items()}
    if isinstance(value, list):
        return [_normalize_state_context_keywords(child) for child in value]
    return value


def _mutation_decision_messages(
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    instruction: str,
) -> tuple[dict[str, str], ...]:
    parts = [
        "Original user request:\n" + str(prompt or "").strip(),
        f"Target mutation: state_model.{concern}[{index}].{field}",
    ]
    if current:
        parts.append(
            "Already-fixed fields for this row (read-only):\n"
            + json.dumps(
                dict(current),
                ensure_ascii=True,
                sort_keys=True,
                default=str,
            )
        )
    symbols_text = symbols.prompt_text()
    if symbols_text:
        parts.append(symbols_text)
    parts.append(instruction)
    return (
        {
            "role": "system",
            "content": (
                "Make exactly the small mutation decision requested by the host. "
                "Return one JSON object matching the supplied schema exactly. "
                "Do not emit mutation, action, initial_state, assignments, kind, value, "
                "state_model, or any typed-IR wrapper unless that exact key exists in the schema."
            ),
        },
        {
            "role": "user",
            "content": "\n\n".join(parts),
        },
    )


def _author_mutation_object(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    schema: Mapping[str, Any],
    instruction: str,
    description: str,
) -> dict[str, Any]:
    raw = generate_fixed_template_value(
        router,
        "planner",
        _mutation_decision_messages(
            prompt,
            concern=concern,
            field=field,
            index=index,
            current=current,
            symbols=symbols,
            instruction=instruction,
        ),
        response_schema=dict(schema),
        enable_tools=False,
        description=description,
        output_token_ceiling=effective_structured_output_token_ceiling(schema),
    )
    if not isinstance(raw, Mapping):
        raise ValueError(
            "STATE_MUTATION_DECISION: model result must be an object"
        )
    return dict(raw)


def _mutation_target_family(
    symbols: StateSymbolTable,
    target: str,
) -> str:
    return _state_variable_value_kind(symbols.variables.get(target))


def _mutation_compatible_state_names(
    symbols: StateSymbolTable,
    target_family: str,
    target_values=(),
) -> list[str]:
    result: list[str] = []
    for name in sorted(symbols.declared_names):
        family = _state_variable_value_kind(symbols.variables.get(name))
        domain = finite_state_values(symbols.variables.get(name))
        if (target_family == "unknown" or family in {target_family, "unknown"}) and (
            not target_values or not domain or not set(domain).isdisjoint(target_values)
        ):
            result.append(name)
    return result


def _mutation_operator_choices(target_family: str) -> list[str]:
    if target_family == "number":
        return ["=", "+=", "-=", "*=", "/="]
    if target_family == "string":
        # An authored string state has no declared append semantics. A season,
        # mode, or other identity must be replaced, not concatenated. The
        # runtime still validates explicitly supplied free-text append IR.
        return ["="]
    if target_family in {"boolean", "map", "list"}:
        return ["="]
    return ["=", "+=", "-=", "*=", "/="]


def _mutation_value_source_choices(
    target_family: str,
    *,
    has_compatible_state: bool,
) -> list[str]:
    if target_family == "number":
        values = ["context", "number", "null"]
    elif target_family == "boolean":
        values = ["context", "true", "false", "null"]
    elif target_family == "string":
        values = ["context", "string", "null"]
    elif target_family in {"map", "list"}:
        values = ["context", "empty_" + target_family]
    else:
        values = [
            "context",
            "number",
            "string",
            "true",
            "false",
            "null",
        ]
    if has_compatible_state:
        values.insert(0, "state")
    return values


def _author_mutation_value(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    current: Mapping[str, Any],
    symbols: StateSymbolTable,
    assignment_index: int,
    target: str,
    operator: str,
) -> dict[str, Any]:
    target_family = _mutation_target_family(symbols, target)
    target_values = finite_state_values(symbols.variables.get(target))
    compatible_states = _mutation_compatible_state_names(
        symbols,
        target_family,
        target_values,
    )
    if operator == "=":
        compatible_states = [name for name in compatible_states if name != target]
    sources = _mutation_value_source_choices(
        target_family,
        has_compatible_state=bool(compatible_states),
    )
    source_schema = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "enum": sources},
        },
        "required": ["source"],
        "additionalProperties": False,
    }
    raw_source = _author_mutation_object(
        router,
        prompt,
        concern=concern,
        field=field,
        index=index,
        current=current,
        symbols=symbols,
        schema=source_schema,
        instruction=(
            f"Choose only the value source for assignment {assignment_index + 1} "
            f"to {target!r}. The target value family is {target_family!r}. "
            "A concrete enum member or fixed text is a string literal, not a context reference. "
            "Choose context only for an actual value provided by the trigger or runtime."
        ),
        description=(
            f"Choose mutation assignment {assignment_index + 1} value source."
        ),
    )
    source = str(raw_source["source"])

    if source in {"empty_map", "empty_list"}:
        return {"kind": source}
    if source == "true":
        return {"kind": "literal", "value": True}
    if source == "false":
        return {"kind": "literal", "value": False}
    if source == "null":
        return {"kind": "literal", "value": None}

    if source == "state":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "enum": compatible_states,
                    "maxLength": 128,
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "context":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]{0,23}$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "number":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 24,
                    "pattern": r"^-?[0-9]+(?:\.[0-9]+)?$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
    elif source == "string":
        value_schema = {
            "type": "object",
            "properties": {
                "value": {
                    "type": "string",
                    "x-mmm-token-budgeted-text": True,
                    "pattern": r"^[^{}\[\]]*$",
                }
            },
            "required": ["value"],
            "additionalProperties": False,
        }
        if target_values:
            value_schema["properties"]["value"] = {"type": "string", "enum": list(target_values)}
    else:
        raise ValueError(
            f"STATE_MUTATION_DECISION: invalid value source {source!r}"
        )

    raw_value = _author_mutation_object(
        router,
        prompt,
        concern=concern,
        field=field,
        index=index,
        current=current,
        symbols=symbols,
        schema=value_schema,
        instruction=(
            f"Choose only the {source} value for assignment {assignment_index + 1} "
            f"to {target!r}."
        ),
        description=(
            f"Choose mutation assignment {assignment_index + 1} scalar value."
        ),
    )
    value = raw_value["value"]
    if source == "state":
        return {"kind": "state_ref", "name": str(value)}
    if source == "context":
        # Grammar-constrained models sometimes choose source=context and
        # spell Java boolean keywords as a field name. These can never be
        # context identifiers; preserve the explicit boolean constant in
        # canonical state IR, not an invalid reference that fails later.
        name = str(value)
        if name in {"true", "false"}:
            return {"kind": "literal", "value": name == "true"}
        return {"kind": "context_ref", "name": name}
    if source == "number":
        return {"kind": "number", "value": str(value)}
    return {"kind": "literal", "value": str(value)}


def _author_state_mutation(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    index: int,
    count: int,
    symbols: StateSymbolTable,
    current: Mapping[str, Any],
    on_additional_call: Any = None,
) -> list[dict[str, Any]]:
    del count
    if not symbols.declared_names:
        return []
    schema = {
        "type": "object",
        "properties": {"assignments": _authoring_mutations_schema(symbols)},
        "required": ["assignments"],
        "additionalProperties": False,
    }
    from .structured_output import StructuredOutputValidationError
    from jsonschema.exceptions import ValidationError

    instruction = (
        "Author the complete ordered list of state assignments for this "
        "exact action, including target, operator and value together. "
        "Include only writes required by the action. Preserve dependent write "
        "order. Return an empty list only when no declared state is written. "
        "Use context_ref only for a real runtime input and state_ref for a "
        "declared stored value. For a finite string cycle, use enum_cycle: "
        "state is the current declared state_ref and values is the complete "
        "ordered list of its declared string IDs in the required cycle order. "
        "This advances one step and wraps on every activation. Do not encode a "
        "finite enum cycle as string addition, a fabricated runtime reference, "
        "or multiple unconditional writes. Use arithmetic for numeric calculations "
        "and literal for constants. Do not invent writes."
    )
    feedback = ""
    for attempt in range(2):
        try:
            raw = _author_mutation_object(
                router, prompt, concern=concern, field=field, index=index,
                current=current, symbols=symbols, schema=schema,
                instruction=instruction + feedback,
                description="Author one complete state mutation transaction.",
            )
            result = _normalize_state_context_keywords(raw["assignments"])
            Draft202012Validator(schema).validate({"assignments": result})
            validate_mutation_ir(result, symbols=symbols)
            from .state_source_draft_repair import overwritten_enum_targets
            overwritten = overwritten_enum_targets(result, symbols)
            if overwritten:
                raise ValueError("STATE_MUTATION_UNCONDITIONAL_ENUM_OVERWRITE: " + repr(overwritten))
            return result
        except StructuredOutputValidationError as exc:
            # A malformed wrapper is not a typed mutation decision. Preserve
            # that explicit protocol failure instead of inventing a transaction.
            try:
                rejected = json.loads(exc.output)
            except (TypeError, ValueError):
                raise exc
            if (attempt or not isinstance(rejected, Mapping)
                    or not isinstance(rejected.get("assignments"), list)):
                raise
            failure = str(exc)
        except (ValueError, ValidationError) as exc:
            if attempt:
                raise
            failure = str(exc)
        # Repair only this rejected transaction before it reaches the count,
        # continuation ledger, or checkpoint. Retain all previously fixed fields.
        if on_additional_call is not None:
            on_additional_call()
        feedback = (
            "\nThe previous transaction violated the typed state contract: "
            + failure[:1800] + "\nReauthor the complete transaction for the same "
            "action using only valid declared state values and operations."
        )
    raise AssertionError("unreachable state transaction repair")


def author_state_field_page(
    router: Any,
    prompt: str,
    *,
    concern: str,
    field: str,
    count: int,
    symbols: Any,
    existing_rows: Sequence[Mapping[str, Any]] = (),
    on_additional_call: Any = None,
) -> dict[str, Any]:
    """Return canonical typed-IR rows after finite, validated semantic decisions."""
    if count <= 0:
        return {concern: []}

    symbols_table = (
        symbols
        if isinstance(symbols, StateSymbolTable)
        else StateSymbolTable(symbols or ())
    )
    rows: list[dict[str, Any]] = []
    prior = tuple(existing_rows or ())

    for index in range(count):
        current = (
            dict(prior[index])
            if index < len(prior) and isinstance(prior[index], Mapping)
            else {}
        )
        if field in STATE_EXPRESSION_FIELDS:
            value = _author_state_condition(
                router,
                prompt,
                concern=concern,
                field=field,
                index=index,
                count=count,
                symbols=symbols_table,
                current=current,
                on_additional_call=on_additional_call,
            )
        else:
            value = _author_state_mutation(
                router,
                prompt,
                concern=concern,
                field=field,
                index=index,
                count=count,
                symbols=symbols_table,
                current=current,
                on_additional_call=on_additional_call,
            )

        rows.append({field: value})

    return {concern: rows}
