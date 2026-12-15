from __future__ import annotations

from .token_budgeted_text import token_budgeted_text, token_budgeted_array

"""Host compiler for structured state-model records.

Supported state expressions and mutations compile directly to Java. Anything
outside the canonical typed IR fails closed before source generation; there is no
secondary DSL, model callback, or Java-source fallback on this path.
"""

from collections.abc import Mapping, Sequence
from copy import deepcopy
import json
import math
import re
from typing import Any


_STATE_IDENTIFIER_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"
_STATE_SCALAR_TYPES = ("boolean", "int", "long", "double", "string", "list", "map")
# Only these ownership scopes can be materialized from host-verified callback
# input types. A UI name, Java class, team or entity ID is *not* by itself
# an instance identity for a state write. Canonical stored designs may retain
# custom owners, but automatic small-model authoring cannot invent one.
CALLBACK_STATE_SCOPE_CHOICES = ("server", "world", "dimension", "player", "team", "custom_team", "block")
CALLBACK_STATE_GLOBAL_SCOPES = frozenset({"server", "global", "system"})
CALLBACK_STATE_REACHABLE_SCOPES = frozenset(CALLBACK_STATE_SCOPE_CHOICES) | CALLBACK_STATE_GLOBAL_SCOPES


def model_callback_state_owner_schema(schema):
    """Limit automatic planner choices to scopes the host can actually bind."""
    result = deepcopy(dict(schema))
    result["type"] = "string"
    result.pop("x-mmm-token-budgeted-text", None)
    result["enum"] = list(CALLBACK_STATE_SCOPE_CHOICES)
    result["description"] = (
        "Persistent owner ID scope, NOT a screen/menu/window/controller class. "
        "server is global, world/dimension require an actual world receiver, "
        "block is a persistent per-position owner (dimension plus block coordinates), "
        "requiring a server world and one actual BlockPos or block-hit callback operand. "
        "Use block for mod-owned fields attached to individual blocks, not native block states; "
        "do not select it for callbacks that cannot supply the target position. "
        "player requires a verified player receiver. team means the actual "
        "Minecraft scoreboard team of a verified player, not an invented "
        "custom guild/party ID. custom_team is a separate server-managed group "
        "scope: declare custom_team_id as a player-owned string with an empty "
        "default, and author the actual membership transitions in the original "
        "gameplay. An unrelated custom entity requires a verified identity producer."
    )
    return result
_STATE_INTEGER_PATTERN = r"[-+]?[0-9]+"
_STATE_NUMBER_PATTERN = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_STATE_EXECUTABLE_FIELDS = {
    "transitions": ("guard", "mutation"),
    "invariants": ("condition",),
    "initialization": ("initial_state",),
    "updates": ("mutation",),
    "cleanup": ("action",),
}


def canonicalize_boolean_context_keywords(sections):
    """Migrate only impossible boolean keyword context_refs in saved state IR.

    A model may encode true/false as a context name even though they are
    reserved Java keywords, not variables. Preserve all other refs; never
    guess an arbitrary missing client input or turn one into a constant.
    Source worksheets and provenance are retained, and the input is not
    mutated. This also protects older completed Colab checkpoints.
    """
    result = deepcopy(sections)
    if not isinstance(result, dict):
        return result
    model = result.get("state_model")
    if not isinstance(model, dict):
        return result
    state = model.get("specification", model)
    if not isinstance(state, dict):
        return result

    def migrate(node):
        if isinstance(node, dict):
            if (node.get("kind") == "context_ref"
                    and node.get("name") in ("true", "false")):
                return {"kind": "literal", "value": node["name"] == "true"}
            return {key: migrate(value) for key, value in node.items()}
        if isinstance(node, list):
            return [migrate(value) for value in node]
        return node

    for concern, fields in _STATE_EXECUTABLE_FIELDS.items():
        for row in state.get(concern, ()):
            if isinstance(row, dict):
                for field in fields:
                    if field in row:
                        row[field] = migrate(row[field])
    return result


def state_variable_default_schema(
    value_family: str | None = None,
) -> dict[str, Any]:
    """Return the canonical planner/storage contract for one state default.

    Empty text is a valid string default. Families with a finite textual encoding
    narrow that base contract rather than relying on a blanket non-empty rule.
    """

    family = str(value_family or "").strip().casefold()
    if family in {"int", "long", "double"}:
        family = "number"
    schema: dict[str, Any] = {
        "type": "string",
        "minLength": 0,
        "maxLength": 128,
        "pattern": r"^[^{}\[\]]*$",
    }
    if family == "number":
        schema["minLength"] = 1
        schema["pattern"] = "^" + _STATE_NUMBER_PATTERN + "$"
    elif family == "boolean":
        schema["minLength"] = 1
        schema.pop("pattern", None)
        schema["enum"] = ["true", "false"]
    elif family == "map":
        schema["minLength"] = 2
        schema.pop("pattern", None)
        schema["enum"] = ["{}", "empty_map"]
    elif family == "list":
        schema["minLength"] = 2
        schema.pop("pattern", None)
        schema["enum"] = ["[]", "empty_list", "empty_set"]
    elif family == "string":
        schema = token_budgeted_text(schema, allow_pattern=True)
    elif not family:
        # An aggregate worksheet or a checkpoint does not yet have a
        # fixed type at its field-schema boundary. Map/list defaults must
        # survive this boundary. The declared type is checked by
        # validate_state_concern, and per-variable authoring selects the
        # exact family schema above.
        schema.pop("pattern", None)
        schema = token_budgeted_text(schema)
    return schema


def is_explicit_unselected_string_state_default(
    value: Any,
    variable: Mapping[str, Any],
) -> bool:
    """Shared owner of no-selection defaults in the planner and worksheet merge.

    The literal 'none' or an empty string is meaningful only for a declared
    string state variable. Reject missing, non-string, and other placeholder
    values instead of repairing them or weakening their schema.
    """
    if (
        not isinstance(value, str)
        or value.strip().casefold() not in {"", "none"}
        or not isinstance(variable, Mapping)
        or str(variable.get("type") or "").strip().casefold() != "string"
        or ("default" in variable and variable["default"] != value)
    ):
        return False

    from jsonschema import Draft202012Validator

    return Draft202012Validator(state_variable_default_schema("string")).is_valid(value)


def normalize_state_variable_unit(value: Any, variable: Mapping[str, Any]) -> Any:
    """Canonicalize explicit unit absence for a typed value without filling missing data."""
    if (
        isinstance(value, str)
        and value.strip().casefold() in {"none", "n/a", "na", "not applicable", "not-applicable"}
        and _state_variable_value_kind(variable) != "unknown"
    ):
        return "unitless"
    return value


def constrain_state_record_schema(
    concern: str,
    schema: Mapping[str, Any],
) -> dict[str, Any]:
    """Decorate state-model record schemas with guidance descriptions."""
    result = deepcopy(dict(schema))
    properties = result.get("properties")
    if not isinstance(properties, dict):
        return result
    if concern == "variables":
        if isinstance(properties.get("name"), dict):
            properties["name"].update({
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": _STATE_IDENTIFIER_PATTERN,
                "description": (
                    "Stable ASCII identifier for exactly one independently mutable state value. "
                    "Use map/list when the requirement owns a real keyed or ordered collection; "
                    "do not encode collections in scalar text."
                ),
            })
        if isinstance(properties.get("type"), dict):
            properties["type"].clear()
            properties["type"].update({
                "type": "string",
                "enum": list(_STATE_SCALAR_TYPES),
                "description": (
                    "Canonical state type, including map and list collections."
                ),
            })
        if isinstance(properties.get("default"), dict):
            description = properties["default"].get("description")
            properties["default"].clear()
            properties["default"].update(state_variable_default_schema())
            properties["default"]["description"] = (
                str(description)
                if description
                else (
                    "Default matching the declared type. Map defaults are {} or empty_map; "
                    "list defaults are [] or empty_list. Scalars use their own typed defaults."
                )
            )
    for field in _STATE_EXECUTABLE_FIELDS.get(concern, ()):
        target = properties.get(field)
        if not isinstance(target, dict):
            continue
        if field in {"mutation", "mutations", "initial_state", "action"}:
            target["description"] = (
                "Canonical typed state-mutation IR. Targets must be declared state "
                "variables; external subsystem actions do not belong in this field."
            )
        else:
            target["description"] = (
                "Canonical typed state-expression IR. State and context references "
                "remain distinct namespaces through production."
            )
    return result


def _prior_state_variable_names(
    prior_chunks: Sequence[Mapping[str, Any]],
) -> tuple[str, ...]:
    names: list[str] = []
    for chunk in prior_chunks:
        rows = chunk.get("variables")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            name = str(row.get("name") or "").strip()
            if (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                and name not in names
            ):
                names.append(name)
    return tuple(names)


def constrain_state_chunk_schema(
    schema: Mapping[str, Any],
    prior_chunks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Narrow mutation targets to variables already authored in earlier chunks."""
    result = deepcopy(dict(schema))
    names = _prior_state_variable_names(prior_chunks)
    if not names:
        return result
    properties = result.get("properties")
    if not isinstance(properties, dict):
        return result
    for concern in ("transitions", "initialization", "updates", "cleanup"):
        concern_schema = properties.get(concern)
        if not isinstance(concern_schema, dict):
            continue
        items = concern_schema.get("items")
        item_properties = items.get("properties") if isinstance(items, dict) else None
        if not isinstance(item_properties, dict):
            continue
        field = {
            "transitions": "mutation",
            "initialization": "initial_state",
            "updates": "mutation",
            "cleanup": "action",
        }[concern]
        field_schema = item_properties.get(field)
        if isinstance(field_schema, dict):
            field_schema["description"] = (
                "Canonical typed mutation IR. Assignment targets are restricted to "
                "already-authored state variables: " + ", ".join(names) + "."
            )
    return result

_SUPPORTED_STATE_FUNCTIONS = frozenset({
    "sum",
    "min",
    "max",
    "abs",
    "count",
    "size",
    "len",
})


def _java_string(value: Any) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def validate_state_expr_ir(
    expr: Any,
    *,
    symbols: StateSymbolTable | set[str] | Sequence[str] | None = None,
) -> None:
    """Validate canonical typed expression IR against declared symbols."""
    if isinstance(symbols, StateSymbolTable):
        declared = symbols.declared_names
    elif isinstance(symbols, set):
        declared = symbols
    elif isinstance(symbols, Sequence) and not isinstance(symbols, (str, bytes, bytearray)):
        declared = set(symbols)
    else:
        declared = None

    if not isinstance(expr, Mapping):
        raise ValueError(
            "STRUCTURED_STATE_EXPRESSION: canonical expression must be an object; "
            f"got {type(expr).__name__}"
        )

    kind = str(expr.get("kind") or "").strip()
    if not kind:
        raise ValueError(
            f"STRUCTURED_STATE_EXPRESSION: missing 'kind' in expression object {expr!r}"
        )

    if kind in {"and", "or"}:
        terms = expr.get("terms")
        if terms is None:
            terms = ()
        elif not isinstance(terms, Sequence) or isinstance(terms, (str, bytes, bytearray)):
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: {kind} terms must be a list")
        for term in terms:
            validate_state_expr_ir(term, symbols=declared)
        return

    if kind == "compare":
        op = expr.get("op", "==")
        if op not in {"==", "!=", ">=", "<=", ">", "<"}:
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: unsupported comparison op {op!r}")
        left = expr.get("left")
        right = expr.get("right")
        if left is None or right is None:
            raise ValueError("STRUCTURED_STATE_EXPRESSION: compare requires left and right operands")
        validate_state_expr_ir(left, symbols=declared)
        validate_state_expr_ir(right, symbols=declared)
        return

    if kind == "not":
        term = expr.get("term") or expr.get("operand") or expr.get("left")
        if term is None:
            raise ValueError("STRUCTURED_STATE_EXPRESSION: not requires a term")
        validate_state_expr_ir(term, symbols=declared)
        return

    if kind == "state_ref":
        name = expr.get("name")
        if not name or not isinstance(name, str):
            raise ValueError("STRUCTURED_STATE_EXPRESSION: state_ref requires string 'name'")
        name = name.strip()
        if declared is not None and name not in declared:
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: undeclared state variable {name!r}")
        return

    if kind == "context_ref":
        name = expr.get("name")
        if not name or not isinstance(name, str):
            raise ValueError("STRUCTURED_STATE_EXPRESSION: context_ref requires string 'name'")
        return

    if kind == "number":
        val = str(expr.get("value") or "").strip()
        if not re.fullmatch(r"^-?[0-9]+([.][0-9]+)?$", val):
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: invalid number literal {val!r}")
        return

    if kind == "literal":
        value = expr.get("value")
        if isinstance(value, str):
            if any(char in value for char in "{}[]"):
                raise ValueError(
                    "STRUCTURED_STATE_EXPRESSION: structured containers may not be "
                    "serialized into a scalar string literal"
                )
            if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
                raise ValueError(
                    "STRUCTURED_STATE_EXPRESSION: string literal contains an unpaired surrogate"
                )
        return

    if kind in {"empty_map", "empty_list"}:
        return

    if kind == "enum_cycle":
        state, values = expr.get("state"), expr.get("values")
        if (not isinstance(state, Mapping) or state.get("kind") != "state_ref"
                or not isinstance(values, list) or len(values) < 2
                or any(not isinstance(value, str) or not value.strip()
                       or any(c in value for c in "{}[]") for value in values)
                or len(set(values)) != len(values)):
            raise ValueError("STRUCTURED_STATE_ENUM_CYCLE: requires a declared state reference and unique ordered string IDs")
        validate_state_expr_ir(state, symbols=declared)
        if isinstance(symbols, StateSymbolTable):
            domain = finite_state_values(symbols.variables.get(state["name"]))
            if not domain or set(values) != set(domain):
                raise ValueError("STRUCTURED_STATE_ENUM_CYCLE: ordered IDs must cover exactly the declared finite domain")
        return

    if kind == "arithmetic":
        op = expr.get("op", "+")
        if op not in {"+", "-", "*", "/", "%"}:
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: unsupported arithmetic op {op!r}")
        validate_state_expr_ir(expr.get("left"), symbols=declared)
        validate_state_expr_ir(expr.get("right"), symbols=declared)
        return

    if kind == "call":
        name = str(expr.get("name") or "").casefold()
        if name not in _SUPPORTED_STATE_FUNCTIONS:
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: unsupported function {name!r}")
        args = expr.get("args") or ()
        for arg in args:
            validate_state_expr_ir(arg, symbols=declared)
        return

    raise ValueError(f"STRUCTURED_STATE_EXPRESSION: unknown expression kind {kind!r}")


def compile_state_condition_ir(
    expr: Any,
    *,
    declared: set[str] | None = None,
    context: str = "context",
    exact_numbers: bool = False,
) -> str:
    """Compile any state expression in boolean/guard position."""

    if not isinstance(expr, Mapping):
        raise ValueError(
            "STRUCTURED_STATE_EXPRESSION: canonical condition must be an object; "
            f"got {type(expr).__name__}"
        )
    kind = str(expr.get("kind") or "").strip()
    if kind in {"and", "or", "not", "implies", "compare"}:
        return compile_state_expr_ir(
            expr,
            declared=declared,
            context=context,
            exact_numbers=exact_numbers,
        )
    compiled = compile_state_expr_ir(
        expr,
        declared=declared,
        context=context,
        exact_numbers=exact_numbers,
    )
    return f"$mmmTruthy({compiled})"


def compile_state_expr_ir(
    expr: Any,
    *,
    declared: set[str] | None = None,
    context: str = "context",
    exact_numbers: bool = False,
) -> str:
    """Compile canonical typed expression IR to Java."""
    if not isinstance(expr, Mapping):
        raise ValueError(
            "STRUCTURED_STATE_EXPRESSION: canonical expression must be an object; "
            f"got {type(expr).__name__}"
        )

    kind = str(expr.get("kind") or "").strip()
    if not kind:
        raise ValueError(
            f"STRUCTURED_STATE_EXPRESSION: missing 'kind' in expression object {expr!r}"
        )

    if kind == "literal":
        val = expr.get("value")
        if val is None or val == "null":
            return "null"
        if isinstance(val, bool):
            return "Boolean.TRUE" if val else "Boolean.FALSE"
        if isinstance(val, (int, float)):
            if isinstance(val, float) and not math.isfinite(val):
                raise ValueError("STRUCTURED_STATE_EXPRESSION: nonfinite numeric literal")
            if isinstance(val, int) and abs(val) > 2**53:
                return f"new java.math.BigDecimal({_java_string(str(val))})"
            return f"Double.valueOf({val})"
        return _java_string(str(val))

    if kind == "state_ref":
        name = str(expr.get("name") or "").strip()
        if declared is not None and name not in declared:
            raise ValueError(f"STRUCTURED_STATE_EXPRESSION: undeclared state variable {name!r}")
        return f"$mmmRead({_java_string(name)}, {context})"

    if kind == "context_ref":
        name = str(expr.get("name") or "").strip()
        return f"$mmmContext({_java_string(name)}, {context})"

    if kind == "empty_map":
        return "new java.util.LinkedHashMap<>()"

    if kind == "empty_list":
        return "new java.util.ArrayList<>()"

    if kind == "and":
        terms = expr.get("terms") or []
        if not terms:
            return "true"
        compiled_terms = [
            compile_state_condition_ir(t, declared=declared, context=context, exact_numbers=exact_numbers)
            for t in terms
        ]
        if len(compiled_terms) == 1:
            return compiled_terms[0]
        return "(" + " && ".join(f"({t})" for t in compiled_terms) + ")"

    if kind == "or":
        terms = expr.get("terms") or []
        if not terms:
            return "false"
        compiled_terms = [
            compile_state_condition_ir(t, declared=declared, context=context, exact_numbers=exact_numbers)
            for t in terms
        ]
        if len(compiled_terms) == 1:
            return compiled_terms[0]
        return "(" + " || ".join(f"({t})" for t in compiled_terms) + ")"

    if kind == "not":
        term = expr.get("term") or expr.get("operand") or expr.get("left")
        compiled = compile_state_expr_ir(term, declared=declared, context=context, exact_numbers=exact_numbers)
        return f"(!$mmmTruthy({compiled}))"

    if kind == "compare":
        op = expr.get("op", "==")
        left = compile_state_expr_ir(expr.get("left"), declared=declared, context=context, exact_numbers=exact_numbers)
        right = compile_state_expr_ir(expr.get("right"), declared=declared, context=context, exact_numbers=exact_numbers)
        if op == "==":
            return f"$mmmEquals({left}, {right})"
        if op == "!=":
            return f"(!$mmmEquals({left}, {right}))"
        if op in {">=", "<=", ">", "<"}:
            return f"($mmmCompare({left}, {right}) {op} 0)"
        return f"Boolean.valueOf({left} {op} {right})"

    if kind == "enum_cycle":
        validate_state_expr_ir(expr, symbols=declared)
        state = compile_state_expr_ir(expr["state"], declared=declared, context=context)
        values = ", ".join(_java_string(value) for value in expr["values"])
        return f"$mmmEnumCycle({state}, java.util.Arrays.asList({values}))"

    if kind == "arithmetic":
        op = expr.get("op", "+")
        left = compile_state_expr_ir(expr.get("left"), declared=declared, context=context, exact_numbers=exact_numbers)
        right = compile_state_expr_ir(expr.get("right"), declared=declared, context=context, exact_numbers=exact_numbers)
        return f"$mmmArithmetic({_java_string(op)}, {left}, {right})"

    if kind == "number":
        value = str(expr.get("value") or "").strip()
        if not re.fullmatch(r"^-?[0-9]+(?:\.[0-9]+)?$", value):
            raise ValueError(
                f"STRUCTURED_STATE_EXPRESSION: invalid number literal {value!r}"
            )
        if exact_numbers or (re.fullmatch(r"-?[0-9]+", value) and abs(int(value)) > 2**53):
            return f"new java.math.BigDecimal({_java_string(value)})"
        return f"Double.valueOf({_java_string(value)})"

    if kind == "call":
        name = str(expr.get("name") or "").casefold()
        if name not in _SUPPORTED_STATE_FUNCTIONS:
            raise ValueError(
                f"STRUCTURED_STATE_EXPRESSION: unsupported function {name!r}"
            )
        args = expr.get("args") or ()
        args_compiled = ", ".join(
            compile_state_expr_ir(a, declared=declared, context=context, exact_numbers=exact_numbers)
            for a in args
        )
        return f"$mmmFunction({_java_string(name)}, java.util.Arrays.asList({args_compiled}), {context})"

    raise ValueError(
        f"STRUCTURED_STATE_EXPRESSION: unknown expression kind {kind!r}"
    )


def _state_expr_value_family(
    expr: Any,
    symbols: StateSymbolTable | None = None,
) -> str:
    """Return a conservative value family for mutation type checking."""

    if expr is None:
        return "null"
    if isinstance(expr, bool):
        return "boolean"
    if isinstance(expr, (int, float)):
        return "number"
    if isinstance(expr, str):
        return "unknown"
    if not isinstance(expr, Mapping):
        return "unknown"

    kind = str(expr.get("kind") or "").strip()
    if kind == "number":
        return "number"
    if kind == "enum_cycle":
        return "string"
    if kind == "arithmetic":
        lhs = _state_expr_value_family(expr.get("left"), symbols)
        rhs = _state_expr_value_family(expr.get("right"), symbols)
        if lhs == rhs == "number":
            return "number"
        if expr.get("op") == "+" and "string" in {lhs, rhs}:
            return "string"
    if kind == "literal":
        value = expr.get("value")
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, (int, float)):
            return "number"
        return "string"
    if kind == "empty_map":
        return "map"
    if kind == "empty_list":
        return "list"
    if kind == "state_ref" and symbols is not None:
        name = str(expr.get("name") or "").strip()
        return _state_variable_value_kind(symbols.variables.get(name))
    return "unknown"


def finite_state_values(record):
    """Read explicitly enumerated string IDs. Free-text domains stay open."""
    if _state_variable_value_kind(record) != "string":
        return ()
    domain = str(record.get("domain") or "").strip()
    if domain.startswith("["):
        try:
            values = json.loads(domain)
        except (ValueError, TypeError):
            return ()
        if (not isinstance(values, list) or len(values) < 2
                or any(not isinstance(value, str) or not value.strip()
                       or any(c in value for c in "{}[]") for value in values)
                or len(set(values)) != len(values)):
            return ()
        result = tuple(values)
    else:
        tokens = r"[A-Za-z0-9_.:/-]+(?:\s*\|\s*[A-Za-z0-9_.:/-]+)+"
        match = re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_]*\s*)?\((" + tokens + r")\)", domain)
        values = match[1] if match else domain
        if re.fullmatch(tokens, values):
            result = tuple(dict.fromkeys(part.strip() for part in values.split("|")))
        elif re.fullmatch(r"[A-Za-z0-9_.:/-]+(?:\s*,\s*[A-Za-z0-9_.:/-]+)+", values):
            # A literal comma-delimited enumeration is equally finite.
            # Do not infer enum members from prose or mixed delimiters.
            result = tuple(part.strip() for part in values.split(","))
            if len(result) != len(set(result)) or record.get("default") not in result:
                return ()
        else:
            return ()
    default = record.get("default")
    if isinstance(default, str) and default.strip() not in result:
        result += (default.strip(),)
    return result


def _finite_state_expression(expr, symbols):
    if isinstance(expr, Mapping):
        if expr.get("kind") == "state_ref":
            return finite_state_values(symbols.variables.get(expr.get("name")))
        if expr.get("kind") == "literal" and isinstance(expr.get("value"), str):
            return (expr["value"],)
    return ()


def _ordered_operand_family(node, symbols):
    if isinstance(node, Mapping) and node.get("kind") == "context_ref":
        name = node.get("name")
        if name in symbols.declared_names:
            return _state_variable_value_kind(symbols.variables.get(name))
    if isinstance(node, Mapping) and node.get("kind") == "arithmetic":
        families = {_ordered_operand_family(node.get(side), symbols)
                    for side in ("left", "right")}
        if not families <= {"number", "unknown"}:
            return "nonnumeric_arithmetic"
        return "unknown" if "unknown" in families else "number"
    if isinstance(node, Mapping) and node.get("kind") == "call":
        if node.get("name") in {"min", "max", "abs", "sum"}:
            allowed = {"number", "unknown"}
            if node.get("name") == "sum":
                allowed |= {"map", "list"}
            if any(_ordered_operand_family(arg, symbols) not in allowed
                   for arg in node.get("args", ())):
                return "nonnumeric_function_argument"
        return "number"
    return _state_expr_value_family(node, symbols)


def _validate_state_comparisons(expr, symbols):
    if not isinstance(symbols, StateSymbolTable) or not isinstance(expr, Mapping):
        return
    from .state_guard_contract import validate_ordered_comparison
    validate_ordered_comparison(expr, symbols, _ordered_operand_family)
    if expr.get("kind") == "compare" and expr.get("op") == "==":
        left, right = expr.get("left"), expr.get("right")
        if any(isinstance(side, Mapping) and side.get("kind") == "state_ref" for side in (left, right)):
            lhs, rhs = _finite_state_expression(left, symbols), _finite_state_expression(right, symbols)
            if lhs and rhs and set(lhs).isdisjoint(rhs):
                raise ValueError("STRUCTURED_STATE_DOMAIN_DISJOINT: " + repr(left) + " == " + repr(right))
    for value in expr.values():
        if isinstance(value, Mapping):
            _validate_state_comparisons(value, symbols)
        elif isinstance(value, list):
            for child in value:
                _validate_state_comparisons(child, symbols)


def validate_mutation_ir(
    mutation: Any,
    *,
    symbols: StateSymbolTable | set[str] | Sequence[str] | None = None,
) -> None:
    """Validate canonical typed mutation IR against declared symbols."""
    if mutation is None:
        return
    symbol_table = symbols if isinstance(symbols, StateSymbolTable) else None
    if isinstance(symbols, StateSymbolTable):
        declared = symbols.declared_names
    elif isinstance(symbols, set):
        declared = symbols
    elif isinstance(symbols, Sequence) and not isinstance(symbols, (str, bytes, bytearray)):
        declared = set(symbols)
    else:
        declared = None

    if isinstance(mutation, Mapping):
        mutations = [mutation]
    elif isinstance(mutation, Sequence) and not isinstance(mutation, (str, bytes, bytearray)):
        mutations = list(mutation)
    else:
        raise ValueError(
            f"STRUCTURED_STATE_MUTATION: expected list or object, got {type(mutation).__name__}"
        )

    for item in mutations:
        if not isinstance(item, Mapping):
            raise ValueError(
                f"STRUCTURED_STATE_MUTATION: mutation item must be an object, got {type(item).__name__}"
            )
        target = str(item.get("target") or "").strip()
        if not target:
            raise ValueError("STRUCTURED_STATE_MUTATION: mutation requires non-empty string 'target'")
        if declared is not None and target not in declared:
            raise ValueError(
                f"STRUCTURED_STATE_MUTATION: undeclared state variable {target!r}"
            )
        op = item.get("operator", "=")
        if op not in {"=", "+=", "-=", "*=", "/="}:
            raise ValueError(f"STRUCTURED_STATE_MUTATION: invalid operator {op!r}")
        normalized_op = op
        target_kind = (
            _state_variable_value_kind(symbol_table.variables.get(target))
            if symbol_table is not None
            else "unknown"
        )
        target_values = finite_state_values(symbol_table.variables.get(target)) if symbol_table else ()
        allowed_ops = (
            {"=", "+=", "-=", "*=", "/="}
            if target_kind == "number"
            else {"=", "+="}
            if target_kind == "string"
            else {"="}
            if target_kind in {"boolean", "map", "list"}
            else {"=", "+=", "-=", "*=", "/="}
        )
        if normalized_op not in allowed_ops:
            raise ValueError(
                "STRUCTURED_STATE_MUTATION: operator "
                f"{normalized_op!r} is incompatible with {target!r} "
                f"value family {target_kind!r}"
            )
        val = item.get("value")
        # A finite string enum represents a state identity, not an appendable
        # log. Self-concatenation also cannot advance any string-valued state.
        # The old planner emitted season += season and the host silently
        # compiled it into spring + spring instead of a valid transition.
        if target_kind == "string" and normalized_op == "+=" and (
            target_values or (
                isinstance(val, Mapping)
                and val.get("kind") == "state_ref"
                and val.get("name") == target
            )
        ):
            raise ValueError(
                "STRUCTURED_STATE_STRING_TRANSITION_INVALID: " + target
            )
        if val is not None:
            validate_state_expr_ir(val, symbols=symbol_table if symbol_table is not None else declared)
            if target_values and isinstance(val, Mapping) and val.get("kind") == "arithmetic":
                raise ValueError("STRUCTURED_STATE_STRING_TRANSITION_INVALID: finite enum cannot use arithmetic: " + target)
            if isinstance(val, Mapping) and val.get("kind") == "enum_cycle":
                if (normalized_op != "=" or val["state"]["name"] != target
                        or (symbol_table is not None and target_kind != "string")):
                    raise ValueError("STRUCTURED_STATE_ENUM_CYCLE: must replace its own declared string state")
            value_domain = _finite_state_expression(val, symbol_table) if symbol_table else ()
            if normalized_op == "=" and target_values and value_domain and set(value_domain).isdisjoint(target_values):
                raise ValueError("STRUCTURED_STATE_DOMAIN_ASSIGNMENT: " + target + " <- " + repr(val))
            value_kind = _state_expr_value_family(val, symbol_table)
            if (
                target_kind not in {"unknown"}
                and value_kind not in {"unknown", "null", target_kind}
            ):
                raise ValueError(
                    "STRUCTURED_STATE_MUTATION: value family "
                    f"{value_kind!r} is incompatible with target {target!r} "
                    f"family {target_kind!r}"
                )


def compile_mutation_ir(
    mutation: Any,
    *,
    declared: set[str] | None = None,
    context: str = "context",
) -> str:
    """Compile canonical typed mutation IR to Java."""
    if mutation is None:
        return ""

    if isinstance(mutation, Mapping):
        mutations = [mutation]
    elif isinstance(mutation, Sequence) and not isinstance(mutation, (str, bytes, bytearray)):
        mutations = list(mutation)
    else:
        raise ValueError(
            "STRUCTURED_STATE_MUTATION: expected list, object, or null; "
            f"got {type(mutation).__name__}"
        )

    rows: list[str] = []
    for item in mutations:
        if not isinstance(item, Mapping):
            raise ValueError(
                "STRUCTURED_STATE_MUTATION: mutation item must be an object"
            )
        target = str(item.get("target") or "").strip()
        if not target:
            raise ValueError(
                "STRUCTURED_STATE_MUTATION: mutation target is required"
            )
        if declared is not None and target not in declared:
            raise ValueError(
                f"STRUCTURED_STATE_MUTATION: undeclared state variable {target!r}"
            )
        operator = item.get("operator", "=")
        val = item.get("value")
        right = compile_state_expr_ir(val, declared=declared, context=context)
        if operator == "=":
            rows.append(f"setState({_java_string(target)}, {right}, {context});")
        else:
            arithmetic = operator[0]
            rows.append(
                f"setState({_java_string(target)}, "
                f"$mmmArithmetic({_java_string(arithmetic)}, "
                f"$mmmRead({_java_string(target)}, {context}), {right}), {context});"
            )
    return " ".join(rows)


def _state_name_schema(symbols: list[str]) -> dict[str, Any]:
    """Unified state-name schema shared by declarations and references.

    When *symbols* are known the schema is a closed ``enum`` — no ``maxLength``
    is needed because the enum already bounds every legal string.  When symbols
    are not yet available (open-world authoring) the schema falls back to
    ``maxLength=128`` which matches the declaration contract.
    """
    if symbols:
        return {"type": "string", "enum": symbols}
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "pattern": r"^[A-Za-z_][A-Za-z0-9_]*$",
    }


def _resolve_state_symbols(allowed_state_symbols: Any) -> list[str]:
    """Normalize symbol sources into a sorted list."""
    if isinstance(allowed_state_symbols, StateSymbolTable):
        return sorted(allowed_state_symbols.declared_names)
    if isinstance(allowed_state_symbols, (set, list, tuple)) and allowed_state_symbols:
        return sorted(set(allowed_state_symbols))
    return []


def _state_symbols_are_authoritative(allowed_state_symbols: Any) -> bool:
    """Whether the caller explicitly fixed the complete state-symbol universe."""

    return isinstance(allowed_state_symbols, StateSymbolTable) or isinstance(
        allowed_state_symbols,
        (set, list, tuple),
    )


def _state_variable_value_kind(record: Mapping[str, Any] | None) -> str:
    """Map authored type prose onto the finite host state-value families."""

    if not isinstance(record, Mapping):
        return "unknown"
    type_name = str(record.get("type") or "").strip()
    if type_name == "boolean":
        return "boolean"
    if type_name in {"int", "long", "double"}:
        return "number"
    if type_name == "string":
        return "string"
    if type_name in {"list", "map"}:
        return type_name
    return "unknown"


def _mutation_value_branches(
    allowed_state_symbols: Any,
    *,
    target_kind: str,
    target_name: str | None = None,
) -> list[dict[str, Any]]:
    """Return finite IR alternatives compatible with one declared target family."""

    symbols = _resolve_state_symbols(allowed_state_symbols)
    variables = getattr(allowed_state_symbols, "variables", {})
    compatible_names = [
        name
        for name in symbols
        if target_kind == "unknown"
        or _state_variable_value_kind(
            variables.get(name) if isinstance(variables, Mapping) else None
        ) in {target_kind, "unknown"}
    ]

    context_ref_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "context_ref"},
            "name": token_budgeted_text({
                "type": "string",
                "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]*$",
                "minLength": 1,
            }, allow_pattern=True),
        },
        "required": ["kind", "name"],
        "additionalProperties": False,
    }
    string_literal_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "literal"},
            "value": {
                "type": "string",
                "x-mmm-token-budgeted-text": True,
                "pattern": r"^[^{}\[\]]*$",
                "description": (
                    "One scalar text value only. Never serialize JSON, maps, arrays, "
                    "or another structured object into this string."
                ),
            },
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    number_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "number"},
            "value": token_budgeted_text({
                "type": "string",
                "pattern": r"^-?[0-9]+(\.[0-9]+)?$",
            }, allow_pattern=True),
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    boolean_literal_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "literal"},
            "value": {"type": "boolean"},
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    null_literal_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "literal"},
            "value": {"type": "null"},
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    empty_map_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "empty_map"},
        },
        "required": ["kind"],
        "additionalProperties": False,
    }
    empty_list_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "empty_list"},
        },
        "required": ["kind"],
        "additionalProperties": False,
    }

    leaf_by_kind: list[dict[str, Any]]
    if target_kind == "number":
        leaf_by_kind = [number_branch, context_ref_branch]
    elif target_kind == "boolean":
        leaf_by_kind = [boolean_literal_branch, context_ref_branch]
    elif target_kind == "map":
        leaf_by_kind = [empty_map_branch, context_ref_branch]
    elif target_kind == "list":
        leaf_by_kind = [empty_list_branch, context_ref_branch]
    elif target_kind == "string":
        leaf_by_kind = [string_literal_branch, context_ref_branch]
    else:
        leaf_by_kind = [
            string_literal_branch,
            number_branch,
            boolean_literal_branch,
            empty_map_branch,
            empty_list_branch,
            context_ref_branch,
        ]

    if compatible_names:
        state_ref_name_schema = {
            "type": "string",
            "enum": compatible_names,
        }
    elif not _state_symbols_are_authoritative(allowed_state_symbols):
        state_ref_name_schema = _state_name_schema([])
    else:
        state_ref_name_schema = None

    if state_ref_name_schema is not None:
        leaf_by_kind.append({
            "type": "object",
            "properties": {
                "kind": {"type": "string", "const": "state_ref"},
                "name": state_ref_name_schema,
            },
            "required": ["kind", "name"],
            "additionalProperties": False,
        })

    branches = [*leaf_by_kind, null_literal_branch]
    if target_kind in {"number", "unknown"}:
        numeric_operands = [
            branch
            for branch in leaf_by_kind
            if branch.get("properties", {}).get("kind", {}).get("const")
            in {"number", "state_ref", "context_ref"}
        ]
        if numeric_operands:
            operand = {"oneOf": numeric_operands}
            branches.append({
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "const": "arithmetic"},
                    "op": {
                        "type": "string",
                        "enum": ["+", "-", "*", "/", "%"],
                        "maxLength": 2,
                    },
                    "left": operand,
                    "right": operand,
                },
                "required": ["kind", "op", "left", "right"],
                "additionalProperties": False,
            })
            branches.append({
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "const": "call"},
                    "name": {
                        "type": "string",
                        "enum": sorted(_SUPPORTED_STATE_FUNCTIONS),
                    },
                    "args": {
                        "type": "array",
                        "maxItems": 2,
                        "items": operand,
                    },
                },
                "required": ["kind", "name", "args"],
                "additionalProperties": False,
            })
    elif target_kind == "string" and not finite_state_values(variables.get(target_name)):
        string_operands = [
            branch
            for branch in leaf_by_kind
            if branch.get("properties", {}).get("kind", {}).get("const")
            in {"literal", "state_ref", "context_ref"}
        ]
        if string_operands:
            operand = {"oneOf": string_operands}
            branches.append({
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "const": "arithmetic"},
                    "op": {"type": "string", "const": "+"},
                    "left": operand,
                    "right": operand,
                },
                "required": ["kind", "op", "left", "right"],
                "additionalProperties": False,
            })

    # Explicit ordered enum transitions have a real host compiler lowering.
    # An untyped schema describes the same storage shape; typed authoring only
    # offers this operation for a declared finite string domain.
    domain = finite_state_values(variables.get(target_name)) if target_name else ()
    if len(domain) >= 2 or target_kind == "unknown":
        value_schema = ({"type": "string", "enum": list(domain)} if domain
                        else token_budgeted_text({"type": "string", "minLength": 1}))
        values_schema = token_budgeted_array(value_schema, min_items=2)
        if domain:
            values_schema = {"type": "array", "items": value_schema,
                             "minItems": len(domain), "maxItems": len(domain)}
        branches.append({
            "type": "object",
            "properties": {
                "kind": {"type": "string", "const": "enum_cycle"},
                "state": {"type": "object", "properties": {
                    "kind": {"type": "string", "const": "state_ref"},
                    "name": ({"type": "string", "const": target_name}
                             if target_name else _state_name_schema(symbols)),
                }, "required": ["kind", "name"], "additionalProperties": False},
                "values": values_schema,
            },
            "required": ["kind", "state", "values"],
            "additionalProperties": False,
        })
    return branches

def mutations_schema(allowed_state_symbols: Any = None) -> dict[str, Any]:
    symbols = _resolve_state_symbols(allowed_state_symbols)
    authoritative_symbols = _state_symbols_are_authoritative(
        allowed_state_symbols
    )
    if authoritative_symbols and not symbols:
        return {
            "type": "array",
            "minItems": 0,
            "maxItems": 0,
            "items": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        }

    variables = getattr(allowed_state_symbols, "variables", {})
    if symbols:
        item_branches: list[dict[str, Any]] = []
        for target in symbols:
            record = variables.get(target) if isinstance(variables, Mapping) else None
            target_kind = _state_variable_value_kind(record)
            operators = (
                ["=", "+=", "-=", "*=", "/="]
                if target_kind in {"number", "unknown"}
                else ["=", "+="]
                if target_kind == "string" and not finite_state_values(record)
                else ["="]
            )
            item_branches.append({
                "type": "object",
                "properties": {
                    "target": {"type": "string", "const": target},
                    "operator": {
                        "type": "string",
                        "enum": operators,
                        "maxLength": 2,
                    },
                    "value": {
                        "oneOf": _mutation_value_branches(
                            allowed_state_symbols,
                            target_kind=target_kind,
                            target_name=target,
                        )
                    },
                },
                "required": ["target", "operator", "value"],
                "additionalProperties": False,
            })
        item_schema: dict[str, Any] = {"oneOf": item_branches}
    else:
        item_schema = {
            "type": "object",
            "properties": {
                "target": _state_name_schema(symbols),
                "operator": {
                    "type": "string",
                    "enum": ["=", "+=", "-=", "*=", "/="],
                    "maxLength": 2,
                },
                "value": {
                    "oneOf": _mutation_value_branches(
                        allowed_state_symbols,
                        target_kind="unknown",
                    )
                },
            },
            "required": ["target", "operator", "value"],
            "additionalProperties": False,
        }

    # The same transaction schema is used for authoring and storage.
    return token_budgeted_array(item_schema)

def state_expr_schema(allowed_state_symbols: Any = None) -> dict[str, Any]:
    symbols = _resolve_state_symbols(allowed_state_symbols)
    authoritative_symbols = _state_symbols_are_authoritative(
        allowed_state_symbols
    )
    name_schema = _state_name_schema(symbols)
    context_name_schema = token_budgeted_text({
        "type": "string",
        "pattern": r"^[A-Za-z_$][A-Za-z0-9_$.]*$",
        "minLength": 1,
    }, allow_pattern=True)
    function_name_schema = {
        "type": "string",
        "enum": sorted(_SUPPORTED_STATE_FUNCTIONS),
    }
    literal_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "literal"},
            "value": {
                "type": ["string", "boolean", "null"],
                "x-mmm-token-budgeted-text": True,
                "pattern": r"^[^{}\[\]]*$",
                "description": (
                    "One scalar string/boolean/null literal only. Never serialize JSON, "
                    "maps, arrays, or another structured object into this value."
                ),
            },
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    number_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "number"},
            "value": token_budgeted_text({
                "type": "string",
                "pattern": r"^-?[0-9]+(\.[0-9]+)?$",
            }, allow_pattern=True),
        },
        "required": ["kind", "value"],
        "additionalProperties": False,
    }
    state_ref_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "state_ref"},
            "name": name_schema,
        },
        "required": ["kind", "name"],
        "additionalProperties": False,
    }
    context_ref_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "context_ref"},
            "name": context_name_schema,
        },
        "required": ["kind", "name"],
        "additionalProperties": False,
    }
    leaf_operand_branches = [
        *(
            [state_ref_branch]
            if symbols or not authoritative_symbols
            else []
        ),
        context_ref_branch,
        literal_branch,
        number_branch,
    ]
    leaf_operand = {
        "oneOf": leaf_operand_branches,
    }
    arithmetic_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "arithmetic"},
            "op": {"type": "string", "enum": ["+", "-", "*", "/", "%"], "maxLength": 2},
            "left": leaf_operand,
            "right": leaf_operand,
        },
        "required": ["kind", "op", "left", "right"],
        "additionalProperties": False,
    }
    call_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "call"},
            "name": function_name_schema,
            "args": {
                "type": "array",
                "maxItems": 2,
                "items": leaf_operand,
            },
        },
        "required": ["kind", "name", "args"],
        "additionalProperties": False,
    }
    operand_branches = [
        *leaf_operand_branches,
        arithmetic_branch,
        call_branch,
    ]
    operand_schema = {
        "oneOf": operand_branches,
    }
    compare_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "compare"},
            "op": {"type": "string", "enum": ["==", "!=", ">=", "<=", ">", "<"], "maxLength": 2},
            "left": operand_schema,
            "right": operand_schema,
        },
        "required": ["kind", "op", "left", "right"],
        "additionalProperties": False,
    }
    and_or_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["and", "or"], "maxLength": 16},
            "terms": token_budgeted_array({
                "oneOf": [
                    compare_branch,
                    *operand_branches,
                ],
            }, min_items=1),
        },
        "required": ["kind", "terms"],
        "additionalProperties": False,
    }
    not_branch = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "not"},
            "term": operand_schema,
        },
        "required": ["kind", "term"],
        "additionalProperties": False,
    }
    return {
        "oneOf": [
            compare_branch,
            and_or_branch,
            not_branch,
            *operand_branches,
        ]
    }


def state_concern_schema(
    concern: str,
    *,
    allowed_state_symbols: Any = None,
) -> dict[str, Any]:
    # None means the storage/worksheet schema does not yet have an authoritative
    # symbol table. Preserve that open-world state. An explicit empty
    # StateSymbolTable/list/set means something different: zero state variables
    # are authoritatively declared, so mutation arrays must then be empty.
    symbol_source = allowed_state_symbols

    def expression_field() -> dict[str, Any]:
        return state_expr_schema(symbol_source)

    def mutation_field() -> dict[str, Any]:
        return mutations_schema(symbol_source)
    if concern == "variables":
        schema = {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": _STATE_IDENTIFIER_PATTERN,
                    "description": "Stable ASCII internal state identifier consumed by the host state compiler.",
                },
                "owner": token_budgeted_text(),
                "type": {"type": "string", "enum": list(_STATE_SCALAR_TYPES)},
                "unit": {
                    "type": "string", "minLength": 1, "x-mmm-token-budgeted-text": True,
                    "description": (
                        "Measurement unit for this typed value. Preserve any unit defined by "
                        "the requirement. Use unitless when the value has no measurement unit."
                    ),
                },
                "default": state_variable_default_schema(),
                "domain": token_budgeted_text(),
            },
            "required": ["name", "owner", "type", "unit", "default", "domain"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "transitions":
        schema = {
            "type": "object",
            "properties": {
                "from_state": token_budgeted_text(),
                "trigger": token_budgeted_text(),
                "guard": expression_field(),
                "mutation": mutation_field(),
                "to_state": token_budgeted_text(),
            },
            "required": ["from_state", "trigger", "guard", "to_state"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "invariants":
        schema = {
            "type": "object",
            "properties": {
                "condition": expression_field(),
                "enforcement": token_budgeted_text(),
            },
            "required": ["condition", "enforcement"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "initialization":
        schema = {
            "type": "object",
            "properties": {
                "owner": token_budgeted_text(),
                "trigger": token_budgeted_text(),
                "initial_state": mutation_field(),
            },
            "required": ["owner", "trigger", "initial_state"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "updates":
        schema = {
            "type": "object",
            "properties": {
                "trigger": token_budgeted_text(),
                "mutation": mutations_schema(symbol_source),
                "owner": token_budgeted_text(),
            },
            "required": ["trigger", "mutation", "owner"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "cleanup":
        schema = {
            "type": "object",
            "properties": {
                "event": token_budgeted_text(),
                "action": mutation_field(),
                "retained_state": token_budgeted_text(),
            },
            "required": ["event", "action", "retained_state"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    if concern == "concurrency":
        schema = {
            "type": "object",
            "properties": {
                "entry_path": token_budgeted_text(),
                "ownership": token_budgeted_text(),
                "reentrancy_rule": token_budgeted_text(),
            },
            "required": ["entry_path", "ownership", "reentrancy_rule"],
            "additionalProperties": False,
        }
        return constrain_state_record_schema(concern, schema)
    raise ValueError(f"Unknown state concern: {concern!r}")


class StateSymbolTable:
    """Canonical symbol table for state variables declared in state_model."""

    def __init__(
        self,
        variables: Sequence[Mapping[str, Any]] | Sequence[str] | set[str] | StateSymbolTable = (),
    ) -> None:
        if isinstance(variables, StateSymbolTable):
            self.declared_names: set[str] = set(variables.declared_names)
            self.variables: dict[str, Mapping[str, Any]] = dict(variables.variables)
            return

        self.declared_names = set()
        self.variables = {}
        for item in variables or ():
            if isinstance(item, Mapping):
                name = str(item.get("name") or "").strip()
                if name:
                    self.variables[name] = item
                    self.declared_names.add(name)
            elif isinstance(item, str):
                name = item.strip()
                if name:
                    self.declared_names.add(name)

    def contains(self, name: str) -> bool:
        return name in self.declared_names

    def __contains__(self, name: str) -> bool:
        return name in self.declared_names

    def __iter__(self):
        return iter(sorted(self.declared_names))

    def __len__(self) -> int:
        return len(self.declared_names)

    def prompt_text(self) -> str:
        if not self.declared_names:
            return ""
        lines = ["Canonical state symbols:", "variables:"]
        for name in sorted(self.declared_names):
            record = self.variables.get(name)
            kind = _state_variable_value_kind(record)
            authored_type = (
                str(record.get("type") or "").strip()
                if isinstance(record, Mapping)
                else ""
            )
            type_text = authored_type or kind
            values = finite_state_values(record)
            domain = f"; allowed_values={json.dumps(values, ensure_ascii=True)}" if values else ""
            lines.append(f"- {name}: type={type_text}; value_family={kind}{domain}")
        return "\n".join(lines)


def validate_state_concern(
    concern: str,
    records: Sequence[Mapping[str, Any]],
    *,
    symbols: StateSymbolTable | set[str] | Sequence[str] | None = None,
) -> None:
    """Validate a single concern of state_model against the declared symbol table."""
    if isinstance(symbols, StateSymbolTable):
        declared = symbols.declared_names
    elif isinstance(symbols, set):
        declared = symbols
    elif isinstance(symbols, Sequence) and not isinstance(symbols, (str, bytes, bytearray)):
        declared = set(symbols)
    else:
        declared = set()

    if not isinstance(records, Sequence) or isinstance(
        records,
        (str, bytes, bytearray),
    ):
        raise ValueError(
            f"STRUCTURED_STATE_CONCERN_ARRAY_REQUIRED: {concern}"
        )
    rows = tuple(records)
    for index, record in enumerate(rows):
        if not isinstance(record, Mapping):
            raise ValueError(
                f"STRUCTURED_STATE_RECORD_INVALID: {concern}[{index}]"
            )

    if concern == "variables":
        seen: set[str] = set()
        for record in rows:
            name = str(record["name"]).strip()
            if re.fullmatch(_STATE_IDENTIFIER_PATTERN, name) is None:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_NAME: {name!r} is not a stable identifier"
                )
            if name in seen:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DUPLICATE: {name!r}"
                )
            seen.add(name)

            family = _state_variable_value_kind(record)
            default = str(record.get("default") or "").strip()
            if any(0xD800 <= ord(char) <= 0xDFFF for char in default):
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} contains an unpaired surrogate"
                )
            if family == "number" and re.fullmatch(_STATE_NUMBER_PATTERN, default) is None:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} requires a numeric default"
                )
            type_name = str(record.get("type") or "").strip()
            if type_name in {"int", "long"}:
                if re.fullmatch(_STATE_INTEGER_PATTERN, default) is None:
                    raise ValueError(
                        f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} requires an integer default"
                    )
                minimum, maximum = (
                    (-(2**31), 2**31 - 1) if type_name == "int"
                    else (-(2**63), 2**63 - 1)
                )
                if not minimum <= int(default) <= maximum:
                    raise ValueError(
                        f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} integer default out of range"
                    )
            elif type_name == "double" and not math.isfinite(float(default)):
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} requires finite double default"
                )
            if family == "boolean" and default.casefold() not in {"true", "false"}:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} requires true or false"
                )
            if family == "map" and default.casefold() not in {"{}", "empty_map"}:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} supports only an empty map default"
                )
            if family == "list" and default.casefold() not in {"[]", "empty_list", "empty_set"}:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} supports only an empty collection default"
                )
            if family == "string" and any(char in default for char in "{}[]"):
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_DEFAULT: {name!r} may not contain serialized structured data"
                )
        return

    if concern == "transitions":
        for record in rows:
            guard_val = record.get("guard")
            if guard_val is not None:
                validate_state_expr_ir(guard_val, symbols=declared)
                _validate_state_comparisons(guard_val, symbols)
            mut_val = record.get("mutation")
            if mut_val is not None:
                validate_mutation_ir(mut_val, symbols=symbols)
        return

    if concern == "invariants":
        for record in rows:
            cond_val = record.get("condition")
            if cond_val is not None:
                validate_state_expr_ir(cond_val, symbols=declared)
                _validate_state_comparisons(cond_val, symbols)
        return

    if concern in {"initialization", "updates", "cleanup"}:
        field = {
            "initialization": "initial_state",
            "updates": "mutation",
            "cleanup": "action",
        }[concern]
        for record in rows:
            mut_val = record.get(field)
            if mut_val is not None:
                validate_mutation_ir(mut_val, symbols=symbols)
        return


def validate_custom_team_membership(variables):
    """A reserved host scope with an actual canonical per-player membership ABI."""
    if not any(row.get("owner") == "custom_team" for row in variables):
        return
    membership = [row for row in variables if row.get("name") == "custom_team_id"]
    if (len(membership) != 1 or membership[0].get("owner") != "player"
            or membership[0].get("type") != "string" or membership[0].get("default") != ""):
        raise ValueError("CUSTOM_TEAM_MEMBERSHIP_STATE_REQUIRED")


def validate_structured_state_section(specification: Mapping[str, Any]) -> None:
    """Validate one canonical state specification mapping and no alternate shape."""

    if not isinstance(specification, Mapping):
        raise ValueError("STRUCTURED_STATE_SPECIFICATION_OBJECT_REQUIRED")

    variables = specification.get("variables", ())
    validate_state_concern("variables", variables)
    validate_custom_team_membership(variables)
    symbols = StateSymbolTable(variables)

    for concern in (
        "transitions",
        "invariants",
        "initialization",
        "updates",
        "cleanup",
        "concurrency",
    ):
        records = specification.get(concern, ())
        validate_state_concern(concern, records, symbols=symbols)


def _obligations(task: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Decode canonical state obligations and reject any malformed entry."""

    raw = task.get("implementation_obligations")
    if raw is None:
        return {}
    if not isinstance(raw, Sequence) or isinstance(
        raw,
        (str, bytes, bytearray),
    ):
        raise ValueError("STRUCTURED_STATE_OBLIGATIONS_ARRAY_REQUIRED")

    result: dict[str, list[dict[str, Any]]] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, str):
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_STRING_REQUIRED: {index}"
            )
        try:
            outer = json.loads(item)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_JSON_INVALID: {index}"
            ) from exc
        if not isinstance(outer, Mapping):
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_OBJECT_REQUIRED: {index}"
            )

        instruction_raw = outer.get("instruction")
        if not isinstance(instruction_raw, str):
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_INSTRUCTION_REQUIRED: {index}"
            )
        try:
            instruction = json.loads(instruction_raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_INSTRUCTION_INVALID: {index}"
            ) from exc
        if not isinstance(instruction, Mapping):
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_INSTRUCTION_OBJECT_REQUIRED: {index}"
            )

        name = str(instruction.get("concern") or "").strip()
        if not name:
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_CONCERN_REQUIRED: {index}"
            )
        if name in result:
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_DUPLICATE: {name!r}"
            )

        records = outer.get("structured_records")
        if not isinstance(records, list):
            raise ValueError(
                f"STRUCTURED_STATE_OBLIGATION_RECORDS_REQUIRED: {index}"
            )
        copied: list[dict[str, Any]] = []
        for row_index, record in enumerate(records):
            if not isinstance(record, Mapping):
                raise ValueError(
                    "STRUCTURED_STATE_OBLIGATION_RECORD_INVALID: "
                    f"{name}[{row_index}]"
                )
            copied.append({
                str(key): deepcopy(value)
                for key, value in record.items()
            })
        result[name] = copied
    return result


def has_complete_structured_state(
    task: Mapping[str, Any],
    concerns: Sequence[Mapping[str, Any]],
) -> bool:
    available = _obligations(task)
    return bool(concerns) and all(
        str(item.get("concern") or "") in available
        for item in concerns
    )


def _default_value(record: Mapping[str, str]) -> str:
    type_name = str(record["type"]).strip()
    value = str(record["default"]).strip()
    lowered = value.casefold()
    if type_name == "boolean":
        if lowered not in {"true", "false"}:
            raise ValueError("STRUCTURED_STATE_DEFAULT_BOOLEAN_INVALID")
        return "Boolean.TRUE" if lowered == "true" else "Boolean.FALSE"
    if type_name in {"int", "long"}:
        if re.fullmatch(_STATE_INTEGER_PATTERN, value) is None:
            raise ValueError("STRUCTURED_STATE_DEFAULT_INTEGER_INVALID")
        return f"Long.valueOf({_java_string(value)})"
    if type_name == "double":
        if re.fullmatch(_STATE_NUMBER_PATTERN, value) is None:
            raise ValueError("STRUCTURED_STATE_DEFAULT_DOUBLE_INVALID")
        return f"Double.valueOf({_java_string(value)})"
    if type_name == "string":
        return _java_string(value)
    if type_name == "list" and value in {"[]", "empty_list", "empty_set"}:
        return "java.util.List.of()"
    if type_name == "map" and value in {"{}", "empty_map"}:
        return "java.util.Map.of()"
    raise ValueError(
        f"STRUCTURED_STATE_DEFAULT_TYPE_UNSUPPORTED: {type_name!r}"
    )


_COMMON = r"""
private static final java.util.Map<String, Object> $mmmState =
        new java.util.concurrent.ConcurrentHashMap<>();
private static final java.util.Map<String, Object> $mmmDefaults =
        new java.util.concurrent.ConcurrentHashMap<>();
private static final java.util.Map<String, String> $mmmScopedOwners =
        new java.util.concurrent.ConcurrentHashMap<>();
private static final Object $mmmImportOwnerToken = new Object();
private static final java.util.Map<String, String> $mmmDeclaredTypes =
        new java.util.concurrent.ConcurrentHashMap<>();
private static final java.util.Map<String, java.util.Map<String, Object>> $mmmScopedState =
        new java.util.concurrent.ConcurrentHashMap<>();

@FunctionalInterface
private interface $mmmGuard {
    boolean test(java.util.Map<String, Object> context);
}

@FunctionalInterface
private interface $mmmAction {
    void apply(java.util.Map<String, Object> context);
}

private record $mmmTransition(
        String fromState,
        String trigger,
        $mmmGuard guard,
        $mmmAction action,
        String toState
) {}

private record $mmmInvariant(
        $mmmGuard guard, String enforcement, java.util.Set<String> stateRefs
) {}
private record $mmmTriggeredAction(String trigger, $mmmAction action, String owner) {}
private record $mmmCleanupAction(
        String event,
        $mmmAction action,
        String retainedState
) {}

private static final java.util.List<$mmmTransition> $mmmTransitions =
        new java.util.concurrent.CopyOnWriteArrayList<>();
private static final java.util.List<$mmmInvariant> $mmmInvariants =
        new java.util.concurrent.CopyOnWriteArrayList<>();
private static final java.util.List<$mmmTriggeredAction> $mmmInitializers =
        new java.util.concurrent.CopyOnWriteArrayList<>();
private static final java.util.List<$mmmTriggeredAction> $mmmUpdates =
        new java.util.concurrent.CopyOnWriteArrayList<>();
private static final java.util.List<$mmmCleanupAction> $mmmCleanup =
        new java.util.concurrent.CopyOnWriteArrayList<>();
private static final java.util.List<String[]> $mmmConcurrency =
        new java.util.concurrent.CopyOnWriteArrayList<>();

private static final ThreadLocal<Boolean> $mmmInsideTransaction =
        ThreadLocal.withInitial(() -> Boolean.FALSE);
private static final ThreadLocal<java.util.Set<String>> $mmmTouchedStates =
        ThreadLocal.withInitial(java.util.HashSet::new);

private static java.util.List<String> $mmmChangedInvariantFailures(
        java.util.Set<String> touched,
        java.util.Map<String, Object> context
) {
    var failed = new java.util.ArrayList<String>();
    for ($mmmInvariant invariant : $mmmInvariants) {
        if (!invariant.stateRefs().isEmpty()
                && java.util.Collections.disjoint(invariant.stateRefs(), touched)) {
            // An unrelated owner cannot be invalidated by this write.
            continue;
        }
        if (context == null) {
            for (String name : invariant.stateRefs()) {
                if ($mmmScopedOwners.containsKey(name)) {
                    throw new IllegalArgumentException(
                            "STRUCTURED_STATE_INVARIANT_CONTEXT_REQUIRED: " + name);
                }
            }
        }
        if (!invariant.guard().test(context)) failed.add(invariant.enforcement());
    }
    return failed;
}

/**
 * Atomically apply a host-owned state transition. No partially applied
 * balance, cooldown, quest or other rule may survive a failed invariant or
 * arithmetic expression. The context is included because global writes also
 * publish into a mutable event context. External Minecraft/world side effects
 * are NOT rolled back by this state-only transaction.
 */
private static void $mmmAtomicStateAction(
        String operation,
        java.util.Map<String, Object> context,
        Runnable action
) {
    if (Boolean.TRUE.equals($mmmInsideTransaction.get())) {
        action.run();
        return;
    }
    var previousGlobal = new java.util.HashMap<String, Object>($mmmState);
    var previousScoped =
            new java.util.HashMap<String, java.util.Map<String, Object>>();
    for (var entry : $mmmScopedState.entrySet()) {
        previousScoped.put(entry.getKey(), new java.util.HashMap<>(entry.getValue()));
    }
    var previousContext = context == null
            ? null : new java.util.HashMap<String, Object>(context);
    $mmmInsideTransaction.set(Boolean.TRUE);
    $mmmTouchedStates.get().clear();
    try {
        action.run();
        var failures = $mmmChangedInvariantFailures($mmmTouchedStates.get(), context);
        if (!failures.isEmpty()) {
            throw new IllegalStateException(
                    "STRUCTURED_STATE_INVARIANT_VIOLATION: " + operation
                    + ": " + failures);
        }
    } catch (RuntimeException | Error failure) {
        $mmmState.clear();
        $mmmState.putAll(previousGlobal);
        $mmmScopedState.clear();
        for (var entry : previousScoped.entrySet()) {
            $mmmScopedState.put(
                    entry.getKey(), new java.util.HashMap<>(entry.getValue()));
        }
        if (context != null) {
            try {
                context.clear();
                context.putAll(previousContext);
            } catch (UnsupportedOperationException ignored) {
                // Immutable event contexts could not have been modified by setState.
            }
        }
        throw failure;
    } finally {
        $mmmInsideTransaction.remove();
        $mmmTouchedStates.remove();
    }
}

/**
 * Parse numeric operands without first rounding a long to IEEE-754 double.
 * That rounding silently corrupts counters and currency above 2^53.
 */
private static java.math.BigDecimal $mmmDecimal(Object value) {
    if (value == null) {
        throw new IllegalArgumentException("STRUCTURED_STATE_NUMBER_INVALID: null");
    }
    if (value instanceof java.math.BigDecimal decimal) return decimal;
    if (value instanceof java.math.BigInteger integer) {
        return new java.math.BigDecimal(integer);
    }
    if (value instanceof Byte || value instanceof Short
            || value instanceof Integer || value instanceof Long) {
        return java.math.BigDecimal.valueOf(((Number) value).longValue());
    }
    if (value instanceof Float || value instanceof Double) {
        double numeric = ((Number) value).doubleValue();
        if (!Double.isFinite(numeric)) {
            throw new IllegalArgumentException(
                    "STRUCTURED_STATE_NUMBER_INVALID: nonfinite operand");
        }
        return java.math.BigDecimal.valueOf(numeric);
    }
    if (value instanceof Boolean bool) {
        return bool ? java.math.BigDecimal.ONE : java.math.BigDecimal.ZERO;
    }
    if (value instanceof String text) {
        try {
            return new java.math.BigDecimal(text.trim());
        } catch (NumberFormatException ex) {
            throw new IllegalArgumentException(
                    "STRUCTURED_STATE_NUMBER_INVALID: invalid decimal", ex);
        }
    }
    throw new IllegalArgumentException(
            "STRUCTURED_STATE_NUMBER_INVALID: unsupported operand type "
            + value.getClass().getName());
}

// Persisted collection values must be detached from caller-owned objects.
// Otherwise a caller can mutate the state after setState, bypass invariants
// and corrupt the transaction rollback snapshot without another state write.
private static Object $mmmFreezeCollection(
        Object value, java.util.IdentityHashMap<Object, Boolean> ancestors,
        int depth
) {
    if (depth > 48) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_COLLECTION_DEPTH_EXCEEDED");
    }
    if (value instanceof String || value instanceof Boolean
            || value instanceof java.math.BigInteger
            || value instanceof java.math.BigDecimal) {
        return value;
    }
    if (value instanceof Number number) {
        if (!Double.isFinite(number.doubleValue())) {
            throw new IllegalArgumentException(
                    "STRUCTURED_STATE_COLLECTION_NUMBER_NONFINITE");
        }
        return value;
    }
    if (!(value instanceof java.util.Map<?, ?>)
            && !(value instanceof java.util.List<?>)) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_COLLECTION_VALUE_UNSUPPORTED");
    }
    if (ancestors.put(value, Boolean.TRUE) != null) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_COLLECTION_CYCLE");
    }
    try {
        if (value instanceof java.util.Map<?, ?> entries) {
            var copy = new java.util.LinkedHashMap<String, Object>();
            for (var entry : entries.entrySet()) {
                if (!(entry.getKey() instanceof String key)) {
                    throw new IllegalArgumentException(
                            "STRUCTURED_STATE_COLLECTION_KEY_NOT_STRING");
                }
                Object member = entry.getValue();
                if (member == null) {
                    throw new IllegalArgumentException(
                            "STRUCTURED_STATE_COLLECTION_NULL_VALUE");
                }
                copy.put(key, $mmmFreezeCollection(member, ancestors, depth + 1));
            }
            return java.util.Collections.unmodifiableMap(copy);
        }
        var copy = new java.util.ArrayList<Object>();
        for (Object member : (java.util.List<?>) value) {
            if (member == null) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_COLLECTION_NULL_VALUE");
            }
            copy.add($mmmFreezeCollection(member, ancestors, depth + 1));
        }
        return java.util.List.copyOf(copy);
    } finally {
        ancestors.remove(value);
    }
}

private static Object $mmmTypedValue(String name, Object value) {
    String declared = $mmmDeclaredTypes.get(name);
    if (declared == null) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_UNDECLARED_WRITE: " + name);
    }
    if (value == null) return null;
    return switch (declared) {
        case "int", "long" -> {
            final long number;
            try {
                number = $mmmDecimal(value).longValueExact();
            } catch (ArithmeticException ex) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_INTEGER_RANGE_OR_FRACTION: " + name, ex);
            }
            if ("int".equals(declared)) {
                try {
                    Math.toIntExact(number);
                } catch (ArithmeticException ex) {
                    throw new IllegalArgumentException(
                            "STRUCTURED_STATE_INTEGER_RANGE_OR_FRACTION: " + name, ex);
                }
            }
            yield Long.valueOf(number);
        }
        case "double" -> {
            double number = $mmmDecimal(value).doubleValue();
            if (!Double.isFinite(number)) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_NUMBER_INVALID: nonfinite state " + name);
            }
            yield Double.valueOf(number);
        }
        case "boolean" -> {
            if (!(value instanceof Boolean)) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_TYPE_MISMATCH: " + name + " expects boolean");
            }
            yield value;
        }
        case "string" -> {
            if (!(value instanceof String)) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_TYPE_MISMATCH: " + name + " expects string");
            }
            yield value;
        }
        case "list" -> {
            if (!(value instanceof java.util.List<?>)) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_TYPE_MISMATCH: " + name + " expects list");
            }
            yield $mmmFreezeCollection(
                    value, new java.util.IdentityHashMap<>(), 0);
        }
        case "map" -> {
            if (!(value instanceof java.util.Map<?, ?>)) {
                throw new IllegalArgumentException(
                        "STRUCTURED_STATE_TYPE_MISMATCH: " + name + " expects map");
            }
            yield $mmmFreezeCollection(
                    value, new java.util.IdentityHashMap<>(), 0);
        }
        default -> throw new IllegalArgumentException(
                "STRUCTURED_STATE_TYPE_UNSUPPORTED: " + declared);
    };
}

public static synchronized Object getState(String name) {
    if ($mmmScopedOwners.containsKey(name)) {
        throw new IllegalArgumentException("State owner context required: " + name);
    }
    return $mmmState.get(name);
}

public static synchronized void applyCallbackState(
        java.util.Map<String, Object> context, Runnable writes
) {
    $mmmAtomicStateAction("callback", context, writes);
}

public static synchronized void setState(String name, Object value) {
    if (name == null || name.isBlank()) {
        throw new IllegalArgumentException("State name is required");
    }
    if ($mmmScopedOwners.containsKey(name)) {
        throw new IllegalArgumentException("State owner context required: " + name);
    }
    if (!Boolean.TRUE.equals($mmmInsideTransaction.get())
            && !$mmmInvariants.isEmpty()) {
        $mmmAtomicStateAction("setState", null, () -> setState(name, value));
        return;
    }
    Object typed = $mmmTypedValue(name, value);
    if (typed == null) {
        $mmmState.remove(name);
    } else {
        $mmmState.put(name, typed);
    }
    if (Boolean.TRUE.equals($mmmInsideTransaction.get())) {
        $mmmTouchedStates.get().add(name);
    }
}

public static synchronized Object getState(
        String name,
        java.util.Map<String, Object> context
) {
    return $mmmRead(name, context);
}

public static synchronized void setState(
        String name,
        Object value,
        java.util.Map<String, Object> context
) {
    if (name == null || name.isBlank()) {
        throw new IllegalArgumentException("State name is required");
    }
    if (!Boolean.TRUE.equals($mmmInsideTransaction.get())
            && !$mmmInvariants.isEmpty()) {
        $mmmAtomicStateAction("setState", context, () -> setState(name, value, context));
        return;
    }
    Object typed = $mmmTypedValue(name, value);
    String owner = $mmmScopedOwners.get(name);
    if (owner == null) {
        setState(name, typed);
        // The event input map is not a state store. Preserve its original
        // untrusted values so later context_ref reads cannot be overwritten by
        // the host's authoritative state writes.
        return;
    }
    String identity = $mmmOwnerIdentity(name, owner, context);
    var values = $mmmScopedState.computeIfAbsent(name, key -> new java.util.HashMap<>());
    if (typed == null) values.remove(identity);
    else values.put(identity, typed);
    if (Boolean.TRUE.equals($mmmInsideTransaction.get())) {
        $mmmTouchedStates.get().add(name);
    }
}

private static String $mmmOwnerIdentity(
        String name, String owner, java.util.Map<String, Object> context
) {
    Object value = context == null ? null : context.get(owner);
    if ("custom_team".equals(owner)
            && (context == null || context.get("__mmm_import_owner_token") != $mmmImportOwnerToken)) {
        // A caller-supplied custom_team key never establishes membership.
        // Resolve the actual authenticated player through canonical server state.
        Object player = context == null ? null : context.get("player");
        if (!(player instanceof String || player instanceof java.util.UUID) || player.toString().isBlank())
            throw new IllegalArgumentException("Custom team player identity required");
        value = $mmmRead("custom_team_id", java.util.Map.of("player", player));
    }
    if (!(value instanceof String || value instanceof java.util.UUID)
            || value.toString().isBlank()) {
        throw new IllegalArgumentException("State owner identity required: " + name + " (" + owner + ")");
    }
    return value.toString();
}

public static synchronized Object exportState(String name) {
    String owner = $mmmScopedOwners.get(name);
    if (owner == null) return getState(name);
    return $mmmScopedSnapshot(name, $mmmState.get(name),
            java.util.Map.copyOf($mmmScopedState.getOrDefault(name, java.util.Map.of())));
}

private static java.util.Map<String, Object> $mmmScopedSnapshot(
        String name, Object defaultValue, java.util.Map<String, Object> values
) {
    var snapshot = new java.util.LinkedHashMap<String, Object>();
    snapshot.put("__mmm_scoped", Boolean.TRUE);
    snapshot.put("owner", $mmmScopedOwners.get(name));
    snapshot.put("default", defaultValue);
    snapshot.put("values", values);
    return java.util.Collections.unmodifiableMap(snapshot);
}

public static synchronized Object defaultStateSnapshot(String name, Object value) {
    return $mmmScopedOwners.containsKey(name)
            ? $mmmScopedSnapshot(name, value, java.util.Map.of()) : value;
}

public static synchronized void clearScopedState() {
    $mmmScopedState.clear();
    for (String name : $mmmScopedOwners.keySet()) {
        if ($mmmDefaults.containsKey(name)) $mmmState.put(name, $mmmDefaults.get(name));
        else $mmmState.remove(name);
    }
}

public static synchronized void importState(String name, Object value) {
    String owner = $mmmScopedOwners.get(name);
    if (owner == null) {
        setState(name, value);
        return;
    }
    if (!(value instanceof java.util.Map<?, ?> saved)
            || !Boolean.TRUE.equals(saved.get("__mmm_scoped"))
            || !owner.equals(saved.get("owner"))
            || !(saved.get("values") instanceof java.util.Map<?, ?> entries)) {
        throw new IllegalArgumentException(
                "Scoped state snapshot required; legacy global value has no owner: " + name);
    }
    // A persisted snapshot is not trusted implementation authority. Type-check
    // its entire content before touching either the defaults or owner records.
    var restored = new java.util.HashMap<String, Object>();
    for (var entry : entries.entrySet()) {
        if (!(entry.getKey() instanceof String identity) || identity.isBlank()
                || entry.getValue() == null) {
            throw new IllegalArgumentException("Invalid scoped state snapshot: " + name);
        }
        restored.put(identity, $mmmTypedValue(name, entry.getValue()));
    }
    boolean hasFallback = saved.containsKey("default");
    Object restoredFallback = hasFallback
            ? $mmmTypedValue(name, saved.get("default")) : null;
    Object previousFallback = $mmmState.get(name);
    var previousValues = new java.util.HashMap<String, Object>(
            $mmmScopedState.getOrDefault(name, java.util.Map.of())
    );
    try {
        if (hasFallback) {
            if (restoredFallback == null) $mmmState.remove(name);
            else $mmmState.put(name, restoredFallback);
        }
        $mmmScopedState.put(name, restored);
        if (!$mmmInvariants.isEmpty()) {
            // Check each owner's restored value, then the fallback read by
            // owners absent from the saved snapshot; reject on any violation.
            var identities = new java.util.ArrayList<String>(restored.keySet());
            String defaultIdentity = "__mmm_unassigned_validation__";
            while (restored.containsKey(defaultIdentity)) defaultIdentity += "_";
            identities.add(defaultIdentity);
            for (String identity : identities) {
                var context = new java.util.HashMap<String, Object>();
                context.put(owner, identity);
                if ("custom_team".equals(owner)) context.put("__mmm_import_owner_token", $mmmImportOwnerToken);
                var failures = $mmmChangedInvariantFailures(
                        java.util.Set.of(name), context);
                if (!failures.isEmpty()) {
                    throw new IllegalStateException(
                            "STRUCTURED_STATE_IMPORT_INVARIANT_VIOLATION: "
                            + name + " (" + identity + "): " + failures);
                }
            }
        }
    } catch (RuntimeException | Error failure) {
        if (previousFallback == null) $mmmState.remove(name);
        else $mmmState.put(name, previousFallback);
        $mmmScopedState.put(name, previousValues);
        throw failure;
    }
}

private static Object $mmmRead(
        String name,
        java.util.Map<String, Object> context
) {
    String owner = $mmmScopedOwners.get(name);
    if (owner != null) {
        String identity = $mmmOwnerIdentity(name, owner, context);
        return $mmmScopedState.getOrDefault(name, java.util.Map.of())
                .getOrDefault(identity, $mmmState.get(name));
    }
    // A state_ref is authoritative: an event input may never shadow a stored
    // global balance, resource, cooldown or other server-owned state variable.
    return $mmmState.get(name);
}

private static Object $mmmContext(
        String name, java.util.Map<String, Object> context
) {
    // A context_ref is an event input; it must not fall back to server state
    // merely because the user input and an internal variable share a name.
    return context == null ? null : context.get(name);
}

private static double $mmmNumber(Object value) {
    double converted = $mmmDecimal(value).doubleValue();
    if (!Double.isFinite(converted)) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_NUMBER_INVALID: nonfinite number");
    }
    return converted;
}

private static boolean $mmmTruthy(Object value) {
    if (value == null) return false;
    if (value instanceof Boolean bool) return bool;
    if (value instanceof Number) return $mmmDecimal(value).signum() != 0;
    String text = String.valueOf(value);
    return !text.isBlank() && !"false".equalsIgnoreCase(text) && !"0".equals(text);
}

private static Object $mmmEnumCycle(Object current, java.util.List<String> values) {
    int index = values.indexOf(current);
    if (index < 0 || values.size() < 2) {
        throw new IllegalStateException("State is outside its declared cycle: " + current);
    }
    return values.get((index + 1) % values.size());
}

private static Object $mmmArithmetic(String op, Object left, Object right) {
    if ("+".equals(op) && (left instanceof String || right instanceof String)) {
        return String.valueOf(left) + String.valueOf(right);
    }
    var lhs = $mmmDecimal(left);
    var rhs = $mmmDecimal(right);
    return switch (op) {
        case "+" -> lhs.add(rhs);
        case "-" -> lhs.subtract(rhs);
        case "*" -> lhs.multiply(rhs);
        case "/" -> {
            if (rhs.signum() == 0) {
                throw new ArithmeticException("STRUCTURED_STATE_DIVISION_BY_ZERO");
            }
            yield lhs.divide(rhs, java.math.MathContext.DECIMAL128);
        }
        case "%" -> {
            if (rhs.signum() == 0) {
                throw new ArithmeticException("STRUCTURED_STATE_MODULO_BY_ZERO");
            }
            yield lhs.remainder(rhs, java.math.MathContext.DECIMAL128);
        }
        default -> throw new IllegalArgumentException(
                "STRUCTURED_STATE_ARITHMETIC_OPERATOR_INVALID: " + op);
    };
}

private static boolean $mmmEquals(Object left, Object right) {
    if (left instanceof Number && right instanceof Number) {
        return $mmmDecimal(left).compareTo($mmmDecimal(right)) == 0;
    }
    return java.util.Objects.equals(left, right);
}

private static int $mmmCompare(Object left, Object right) {
    // Unknown event inputs are resolved at runtime. They do not gain
    // numeric authority from their spelling, Java truthiness or a fallback
    // lexicographic comparison. Equality retains its separate semantics.
    if (!(left instanceof Number) || !(right instanceof Number)) {
        throw new IllegalArgumentException(
                "STRUCTURED_STATE_ORDERED_OPERAND_TYPE: expected two numeric values");
    }
    return $mmmDecimal(left).compareTo($mmmDecimal(right));
}

private static java.math.BigDecimal $mmmSumValue(Object value) {
    if (value == null) return java.math.BigDecimal.ZERO;
    if (value instanceof java.lang.Iterable<?> iterable) {
        var total = java.math.BigDecimal.ZERO;
        for (Object item : iterable) total = total.add($mmmSumValue(item));
        return total;
    }
    if (value instanceof java.util.Map<?, ?> map) {
        var total = java.math.BigDecimal.ZERO;
        for (Object item : map.values()) total = total.add($mmmSumValue(item));
        return total;
    }
    if (value.getClass().isArray()) {
        var total = java.math.BigDecimal.ZERO;
        int length = java.lang.reflect.Array.getLength(value);
        for (int index = 0; index < length; index++) {
            total = total.add($mmmSumValue(java.lang.reflect.Array.get(value, index)));
        }
        return total;
    }
    return $mmmDecimal(value);
}

private static int $mmmSize(Object value) {
    if (value == null) {
        return 0;
    }
    if (value instanceof java.util.Collection<?> collection) {
        return collection.size();
    }
    if (value instanceof java.util.Map<?, ?> map) {
        return map.size();
    }
    if (value instanceof java.lang.CharSequence text) {
        return text.length();
    }
    if (value.getClass().isArray()) {
        return java.lang.reflect.Array.getLength(value);
    }
    return 1;
}

private static Object $mmmFunction(
        String name,
        java.util.List<Object> args,
        java.util.Map<String, Object> context
) {
    return switch (name) {
        case "sum" -> {
            var total = java.math.BigDecimal.ZERO;
            for (Object arg : args) total = total.add($mmmSumValue(arg));
            yield total;
        }
        case "min" -> {
            java.math.BigDecimal result = null;
            for (Object arg : args) {
                var number = $mmmDecimal(arg);
                result = result == null ? number : result.min(number);
            }
            yield result == null ? java.math.BigDecimal.ZERO : result;
        }
        case "max" -> {
            java.math.BigDecimal result = null;
            for (Object arg : args) {
                var number = $mmmDecimal(arg);
                result = result == null ? number : result.max(number);
            }
            yield result == null ? java.math.BigDecimal.ZERO : result;
        }
        case "abs" -> args.isEmpty()
                ? java.math.BigDecimal.ZERO : $mmmDecimal(args.get(0)).abs();
        case "count", "size", "len" ->
                args.isEmpty() ? 0 : $mmmSize(args.get(0));
        default -> throw new IllegalArgumentException(
                "Unsupported structured-state function: " + name
        );
    };
}

public static synchronized String transition(
        String fromState,
        String trigger,
        java.util.Map<String, Object> context
) {
    for ($mmmTransition transition : $mmmTransitions) {
        if (java.util.Objects.equals(transition.fromState(), fromState)
                && java.util.Objects.equals(transition.trigger(), trigger)
                && transition.guard().test(context)) {
            $mmmAtomicStateAction("transition:" + trigger, context,
                    () -> transition.action().apply(context));
            return transition.toState();
        }
    }
    return fromState;
}

public static synchronized boolean invariantsHold(
        java.util.Map<String, Object> context
) {
    for ($mmmInvariant invariant : $mmmInvariants) {
        if (!invariant.guard().test(context)) {
            return false;
        }
    }
    return true;
}

public static synchronized java.util.List<String> invariantFailures(
        java.util.Map<String, Object> context
) {
    java.util.List<String> failures = new java.util.ArrayList<>();
    for ($mmmInvariant invariant : $mmmInvariants) {
        if (!invariant.guard().test(context)) {
            failures.add(invariant.enforcement());
        }
    }
    return java.util.List.copyOf(failures);
}

public static synchronized void initializeState(
        String trigger,
        java.util.Map<String, Object> context
) {
    $mmmAtomicStateAction("initializeState:" + trigger, context, () -> {
        for ($mmmTriggeredAction row : $mmmInitializers) {
            if (java.util.Objects.equals(row.trigger(), trigger)) {
                row.action().apply(context);
            }
        }
    });
}

public static synchronized void applyUpdate(
        String trigger,
        java.util.Map<String, Object> context
) {
    $mmmAtomicStateAction("applyUpdate:" + trigger, context, () -> {
        for ($mmmTriggeredAction row : $mmmUpdates) {
            if (java.util.Objects.equals(row.trigger(), trigger)) {
                row.action().apply(context);
            }
        }
    });
}

public static synchronized void cleanupState(
        String event,
        java.util.Map<String, Object> context
) {
    $mmmAtomicStateAction("cleanupState:" + event, context, () -> {
        for ($mmmCleanupAction row : $mmmCleanup) {
            if (java.util.Objects.equals(row.event(), event)) {
                row.action().apply(context);
            }
        }
    });
}

public static synchronized java.util.List<String[]> concurrencyRules() {
    java.util.List<String[]> result = new java.util.ArrayList<>();
    for (String[] row : $mmmConcurrency) {
        result.add(row.clone());
    }
    return java.util.List.copyOf(result);
}
""".strip()


def render_state_model_concern(
    task: Mapping[str, Any],
    concern: str,
    *,
    include_runtime: bool,
) -> str | None:
    records_by_concern = _obligations(task)
    if concern not in records_by_concern:
        return None
    records = records_by_concern[concern]
    variables = records_by_concern.get("variables", [])
    declared = {
        str(record["name"]).strip()
        for record in variables
    }
    parts: list[str] = [_COMMON] if include_runtime else []
    # State declarations remain host-owned. Deferred native execution rows
    # remain in the approved worksheet/behavior ABI, but must never become
    # executable host transitions or empty no-op update callbacks.
    from .state_source_draft_repair import validated_source_draft
    symbols = StateSymbolTable(variables)
    executable_records = [
        (index, record) for index, record in enumerate(records)
        if not validated_source_draft(record, symbols, concern)
    ]

    def executable(index: int, record: Mapping[str, Any], field: str) -> str:
        del index
        if field in {"guard", "condition"}:
            return compile_state_condition_ir(
                record[field],
                declared=declared,
            )
        return compile_mutation_ir(record[field], declared=declared)

    if concern == "variables":
        lines = ["static {"]
        for record in records:
            name = str(record.get("name") or "").strip()
            if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", name) is None:
                raise ValueError(
                    f"STRUCTURED_STATE_VARIABLE_NAME: {name!r} is not a stable identifier"
                )
            default = _default_value(record)
            lines.append(
                f"    $mmmDeclaredTypes.put({_java_string(name)}, {_java_string(record['type'])});"
            )
            owner = str(record.get("owner") or "").strip()
            # Server-wide keys are shared; every other owner denotes a
            # distinct instance (player, ship, team, colony, dimension, ...).
            # Silently globalizing unknown owners leaks private state between
            # entities and makes multiplayer/gameplay semantics incorrect.
            if owner not in {"server", "global", "system"}:
                if re.fullmatch(_STATE_IDENTIFIER_PATTERN, owner) is None:
                    raise ValueError(
                        f"STRUCTURED_STATE_OWNER_IDENTIFIER_INVALID: {owner!r}"
                    )
                lines.append(
                    f"    $mmmScopedOwners.put({_java_string(name)}, {_java_string(owner)});"
                )
            if default != "null":
                lines.append(
                    f"    $mmmState.put({_java_string(name)}, {default});"
                )
        lines.append("    $mmmDefaults.putAll($mmmState);")
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "transitions":
        lines = ["static {"]
        for index, record in executable_records:
            guard = executable(index, record, "guard")
            mutation = executable(index, record, "mutation")
            lines.append(
                "    $mmmTransitions.add(new $mmmTransition("
                + ", ".join((
                    _java_string(record["from_state"]),
                    _java_string(record['trigger']),
                    f"context -> ({guard})",
                    f"context -> {{ {mutation} }}",
                    _java_string(record["to_state"]),
                ))
                + "));"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "invariants":
        def referenced_state_names(node: Any) -> set[str]:
            if isinstance(node, Mapping):
                result = (
                    {str(node["name"])}
                    if node.get("kind") == "state_ref" else set()
                )
                for item in node.values():
                    result.update(referenced_state_names(item))
                return result
            if isinstance(node, list):
                result: set[str] = set()
                for item in node:
                    result.update(referenced_state_names(item))
                return result
            return set()

        lines = ["static {"]
        for index, record in enumerate(records):
            condition = executable(index, record, "condition")
            refs = sorted(referenced_state_names(record["condition"]))
            reference_set = (
                "java.util.Set.of(" + ", ".join(_java_string(name) for name in refs) + ")"
            )
            lines.append(
                "    $mmmInvariants.add(new $mmmInvariant("
                f"context -> ({condition}), "
                f"{_java_string(record['enforcement'])}, {reference_set}));"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "initialization":
        lines = ["static {"]
        for index, record in enumerate(records):
            action = executable(index, record, "initial_state")
            lines.append(
                "    $mmmInitializers.add(new $mmmTriggeredAction("
                f"{_java_string(record['trigger'])}, "
                f"context -> {{ {action} }}, "
                f"{_java_string(record['owner'])}));"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "updates":
        lines = ["static {"]
        for index, record in executable_records:
            action = executable(index, record, "mutation")
            lines.append(
                "    $mmmUpdates.add(new $mmmTriggeredAction("
                f"{_java_string(record['trigger'])}, "
                f"context -> {{ {action} }}, "
                f"{_java_string(record['owner'])}));"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "cleanup":
        lines = ["static {"]
        for index, record in enumerate(records):
            action = executable(index, record, "action")
            lines.append(
                "    $mmmCleanup.add(new $mmmCleanupAction("
                f"{_java_string(record['event'])}, "
                f"context -> {{ {action} }}, "
                f"{_java_string(record['retained_state'])}));"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    elif concern == "concurrency":
        lines = ["static {"]
        for record in records:
            values = ", ".join(
                _java_string(record[field])
                for field in ("entry_path", "ownership", "reentrancy_rule")
            )
            lines.append(
                f"    $mmmConcurrency.add(new String[]{{{values}}});"
            )
        lines.append("}")
        parts.append("\n".join(lines))
    else:
        return None
    return "\n\n".join(part for part in parts if part).strip()


PUBLIC_API = (
    "public static synchronized Object getState(String name)",
    "public static synchronized Object getState(String name, java.util.Map<String, Object> context)",
    "public static synchronized void setState(String name, Object value)",
    "public static synchronized void setState(String name, Object value, java.util.Map<String, Object> context)",
    "public static synchronized String transition(String fromState, String trigger, java.util.Map<String, Object> context)",
    "public static synchronized boolean invariantsHold(java.util.Map<String, Object> context)",
    "public static synchronized java.util.List<String> invariantFailures(java.util.Map<String, Object> context)",
    "public static synchronized void initializeState(String trigger, java.util.Map<String, Object> context)",
    "public static synchronized void applyUpdate(String trigger, java.util.Map<String, Object> context)",
    "public static synchronized void cleanupState(String event, java.util.Map<String, Object> context)",
    "public static synchronized java.util.List<String[]> concurrencyRules()",
)


__all__ = [
    "PUBLIC_API",
    "StateSymbolTable",
    "canonicalize_boolean_context_keywords",
    "compile_mutation_ir",
    "compile_state_expr_ir",
    "constrain_state_chunk_schema",
    "constrain_state_record_schema",
    "has_complete_structured_state",
    "mutations_schema",
    "render_state_model_concern",
    "state_concern_schema",
    "state_expr_schema",
    "validate_mutation_ir",
    "validate_state_concern",
    "validate_state_expr_ir",
    "validate_structured_state_section",
]
