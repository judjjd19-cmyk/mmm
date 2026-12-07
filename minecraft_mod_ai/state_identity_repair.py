"""Repair a diagnosed identity write without replacing the saved worksheet."""
from collections.abc import Mapping
from copy import deepcopy
import json

from jsonschema import Draft202012Validator

from .fixed_template_generation import generate_fixed_template_value
from .model_output_atomicity_contract import effective_structured_output_token_ceiling
from .model_reasoning import repair_reasoning_scope
from .structured_state_runtime import (
    StateSymbolTable, finite_state_values, mutations_schema, validate_mutation_ir,
)


def _identity_write(assignment):
    if not isinstance(assignment, Mapping):
        return False
    value = assignment.get("value")
    return (
        assignment.get("operator", "=") == "="
        and isinstance(value, Mapping)
        and value.get("kind") == "state_ref"
        and value.get("name") == assignment.get("target")
    )


def _replacement_schema(symbols, target):
    # Keep target and operator host-owned. Exclude the direct identity
    # reference without excluding arithmetic that legitimately reads target.
    items = mutations_schema(symbols)["items"]["oneOf"]
    branch = next(item for item in items
                  if item["properties"]["target"]["const"] == target)
    domain = finite_state_values(symbols.variables.get(target))
    alternatives = []
    for candidate in branch["properties"]["value"]["oneOf"]:
        candidate = deepcopy(candidate)
        props = candidate["properties"]
        kind = props["kind"].get("const")
        if domain and kind == "literal":
            if props["value"].get("type") != "string":
                continue
            props["value"] = {"type": "string", "enum": list(domain)}
        if domain and kind == "arithmetic":
            continue
        if kind == "state_ref":
            names = [name for name in props["name"]["enum"] if name != target
                     and (not domain or set(finite_state_values(
                         symbols.variables.get(name))) <= set(domain)
                         and finite_state_values(symbols.variables.get(name)))]
            if not names:
                continue
            props["name"]["enum"] = names
        alternatives.append(candidate)
    return {
        "type": "object",
        "properties": {"value": {"oneOf": alternatives}},
        "required": ["value"],
        "additionalProperties": False,
    }


def repair_state_identity_mutations(router, sections, checking, request_scope, *,
                                    requested_prompt="", budget=None):
    """Repair diagnosed RHS expressions or discard source-owned zero-effect drafts.

    The filtered checking worksheet defines which records are executable here.
    Deferred source-owned UI drafts remain untouched. The original worksheet
    is unchanged if correction fails, and the normal production preflight
    must still accept the result before it can proceed.
    """
    state = sections.get("state_model", {}).get("specification", {})
    checked = checking.get("state_model", {}).get("specification", {})
    jobs = []
    for concern, field in (("transitions", "mutation"), ("updates", "mutation"),
                           ("initialization", "initial_state"), ("cleanup", "action")):
        for i, row in enumerate(state.get(concern, ())):
            if row not in checked.get(concern, ()):
                continue
            for j, assignment in enumerate(row.get(field, ()) or ()):
                if _identity_write(assignment):
                    jobs.append((concern, field, i, j))
    if not jobs:
        return sections
    source = str(request_scope.get("requested_prompt") or requested_prompt).strip()
    features = {row.get("requirement_id"): row
                for row in request_scope.get("requirements", ())
                if isinstance(row, Mapping)}
    if not source:
        raise ValueError("STATE_IDENTITY_MUTATION: source-grounded repair unavailable")
    result = deepcopy(sections)
    state = result["state_model"]["specification"]
    symbols = StateSymbolTable(state.get("variables", ()))
    # A self-assignment has no executable effect. For an actual source-owned
    # gameplay row, retaining the original trigger, guard, source owner and
    # observable output is more faithful than inventing a new state change.
    # The existing runtime ownership pipeline will implement the original
    # operation, including real inventory/world effects. This is not a
    # success receipt and never removes a whole runtime record.
    outputs = result.get("behavior_contract", {}).get("specification", {}).get("outputs", ())
    source_output_owners = {
        item.get("source_requirement_id") for item in outputs
        if isinstance(item, Mapping) and str(item.get("side_effect") or "").strip()
    }
    deferred = set()
    for concern, field, i, j in jobs:
        row = state[concern][i]
        owner = row.get("source_requirement_id")
        feature = features.get(owner, {})
        if (concern in {"transitions", "updates"} and owner in source_output_owners
                and feature.get("implementation_role", "gameplay") == "gameplay"
                and str(feature.get("statement") or "").strip()
                and str(row.get("trigger") or "").strip()):
            deferred.add((concern, field, i))
    for concern, field, i in sorted(deferred):
        row = state[concern][i]
        before = row[field]
        row[field] = [assignment for assignment in before if not _identity_write(assignment)]
        print(f"STATE_IDENTITY_SOURCE_OWNER: state_model.{concern}[{i}].{field} "
              f"removed_no_effect={len(before) - len(row[field])} "
              f"owner={row['source_requirement_id']} implementation_pending=true", flush=True)

    for concern, field, i, j in jobs:
        if (concern, field, i) in deferred:
            continue
        if router is None:
            raise ValueError("STATE_IDENTITY_MUTATION: source-grounded repair unavailable")
        row = state[concern][i]
        assignment = row[field][j]
        target = assignment["target"]
        path = f"state_model.{concern}[{i}].{field}[{j}].value"
        owner = row.get("source_requirement_id")
        if owner and owner not in features:
            raise ValueError("STATE_IDENTITY_MUTATION: unknown source owner at " + path)
        schema = _replacement_schema(symbols, target)
        diagnostic = f"STATE_IDENTITY_MUTATION: {path} assigns {target!r} to itself"
        for attempt in range(2):
            if budget is not None:
                budget.consume("structured.state_model.identity_repair")
            context = {
                "original_request": source,
                "source_requirement": features.get(owner),
                "path": path,
                "diagnostic": diagnostic,
                "row": row,
                "fixed_target": target,
                "fixed_operator": assignment.get("operator", "="),
                "state_symbols": symbols.prompt_text(),
            }
            messages = [
                {"role": "system", "content":
                 "Correct only the diagnosed right-hand state expression. Preserve "
                 "the original action, guard, target, owner and all other writes. "
                 "Use a source-supported value or expression that actually implements "
                 "the requested transition. Do not invent inputs, state variables, "
                 "or a replacement action. Return exactly the value object."},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]
            print(f"STATE_IDENTITY_REPAIR: {path} attempt={attempt + 1}", flush=True)
            try:
                with repair_reasoning_scope():
                    raw = generate_fixed_template_value(
                        router, "planner", messages,
                        response_schema=schema, enable_tools=False,
                        description="Repair one diagnosed state mutation value.",
                        allow_repair_reasoning=True,
                        output_token_ceiling=effective_structured_output_token_ceiling(schema),
                    )
                error = next(Draft202012Validator(schema).iter_errors(raw), None)
                if error is not None:
                    raise ValueError(error.message)
                candidate = {**assignment, "value": deepcopy(raw["value"])}
                if _identity_write(candidate):
                    raise ValueError("replacement is still an identity mutation")
                transaction = deepcopy(row[field])
                transaction[j] = candidate
                validate_mutation_ir(transaction, symbols=symbols)
            except ValueError as exc:
                diagnostic = f"{path}: {exc}"
                continue
            row[field][j] = candidate
            print(f"STATE_IDENTITY_REPAIR: {path} validated", flush=True)
            break
        else:
            raise ValueError("STATE_IDENTITY_REPAIR_EXHAUSTED: " + diagnostic)
    return result
