from __future__ import annotations

"""Host-owned fixed-template generation for every structured model response.

Planner design records use schema-constrained JSON with no model-visible function
protocol. Action-producing roles retain host-owned native function arguments when the
router supports them. The deterministic ``mock`` profile keeps its fixture transport.
"""

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from .execution_contract_policy import SCHEMA_CONTRACT_PROFILE_KEY
from .model_reasoning import repair_reasoning_metadata
from .model_output_atomicity_contract import (
    assert_atomic_model_schema,
    structured_output_token_ceiling,
)
from .structured_output import validate_structured_output

_JSON_FIXTURE_FORMAT = "json"
_ROLE_TOOL_STAGE = {
    "researcher": "research",
    "coder": "generation",
    "coder_safe": "quality",
    "visual_critic": "quality",
}
_DEFAULT_TOOL_NAME = "submit_fixed_template"


def _role_config(router: Any, role: str) -> Any:
    try:
        return router.registry.role(router.profile, role)
    except Exception:
        return None


def _adapter_name(router: Any, role: str) -> str:
    return str(getattr(_role_config(router, role), "adapter", "") or "")


def _structured_text_transport_required(router: Any, role: str) -> bool:
    return _architecture_impl__structured_text_transport_required((router, role))


def _structured_text_generator(router: Any):
    generate_text = getattr(router, "generate_text", None)
    if not callable(generate_text):
        raise RuntimeError(
            "FIXED_TEMPLATE_TRANSPORT_UNAVAILABLE: router exposes neither "
            "generate_tool_decision nor generate_text"
        )
    return generate_text


def _semantic_prelude_required(
    router: Any,
    role: str,
    *,
    media_paths: Sequence[str | Path],
    tool_stage: str | None,
    enable_tools: bool,
) -> bool:
    if media_paths:
        return True
    if not enable_tools:
        return False
    enabled = getattr(router, "_tools_enabled", None)
    if not callable(enabled):
        return False
    stage = str(tool_stage or _ROLE_TOOL_STAGE.get(role, "") or "").strip().lower()
    return bool(
        enabled(
            enable_tools=True,
            stage=stage,
            adapter_name=_adapter_name(router, role),
        )
    )


def _tool_parameters(response_schema: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    if response_schema.get("type") == "object" or "properties" in response_schema:
        return dict(response_schema), False
    value_schema = dict(response_schema)
    # A scalar becomes a native argument field; its contract profile still
    # belongs to the schema root, while its string class stays on the field.
    profile = value_schema.pop(SCHEMA_CONTRACT_PROFILE_KEY, None)
    parameters = {
        "type": "object",
        "properties": {"value": value_schema},
        "required": ["value"],
        "additionalProperties": False,
    }
    if profile is not None:
        parameters[SCHEMA_CONTRACT_PROFILE_KEY] = profile
    return parameters, True


def _template_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    semantic_output: str,
) -> tuple[dict[str, Any], ...]:
    copied = tuple(dict(message) for message in messages)
    if not semantic_output.strip():
        return copied
    return (
        *copied,
        {
            "role": "system",
            "content": (
                "The semantic/tool/media pass is complete. Use the result only as evidence "
                "when filling the supplied fixed template. Do not reproduce serialization "
                "syntax or protocol prose.\n\nCompleted semantic result:\n"
                + semantic_output
            ),
        },
    )


def _schema_repair_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    failure: BaseException,
    directive: str,
) -> tuple[dict[str, Any], ...]:
    """Feed a rejected schema call back to the model without inventing semantic content."""

    copied = tuple(dict(message) for message in messages)
    return (
        *copied,
        {
            "role": "system",
            "content": (
                "The previous fixed-template function call was rejected by the host schema. "
                "Regenerate the function arguments from the declared schema instead of "
                "repeating the rejected argument shape. Populate every required field, use "
                "only declared fields, and preserve the requested semantics. "
                f"Repair obligation: {directive}. "
                f"Host validation error: {type(failure).__name__}: {failure}"
            ),
        },
    )


def _schema_required_paths(
    schema: Mapping[str, Any],
    *,
    path: str = "$",
) -> tuple[str, ...]:
    """Enumerate every required obligation reachable through required containers."""

    paths: list[str] = []
    schema_type = schema.get("type")
    properties = schema.get("properties")
    required = schema.get("required")

    if (schema_type == "object" or isinstance(properties, Mapping)) and isinstance(
        properties, Mapping
    ):
        required_fields = (
            tuple(str(item) for item in required if isinstance(item, str) and item.strip())
            if isinstance(required, list)
            else ()
        )
        for field in required_fields:
            field_path = f"{path}.{field}"
            paths.append(field_path)
            child = properties.get(field)
            if isinstance(child, Mapping):
                paths.extend(_schema_required_paths(child, path=field_path))
        return tuple(dict.fromkeys(paths))

    if schema_type == "array" or "items" in schema:
        items = schema.get("items")
        if isinstance(items, Mapping):
            paths.extend(_schema_required_paths(items, path=f"{path}[]"))
    return tuple(dict.fromkeys(paths))


def _schema_repair_directives(parameters: Mapping[str, Any]) -> tuple[str, ...]:
    """Build a finite repair frontier directly from all schema-required obligations."""

    required_paths = sorted(
        _schema_required_paths(parameters),
        key=lambda item: (item.count(".") + item.count("[]"), len(item)),
        reverse=True,
    )
    directives = [
        "reconstruct the complete object while explicitly satisfying required schema path "
        f"{required_path!r}"
        for required_path in required_paths
    ]
    directives.append("reconstruct the complete argument object from the schema from scratch")
    return tuple(directives)


def _reject_undeclared_fields(
    raw: str,
    schema: Mapping[str, Any],
) -> None:
    """Fail closed before generic transport recovery projects away extra keys."""

    from .structured_output import StructuredOutputValidationError

    try:
        candidates = [json.loads(raw)]
    except json.JSONDecodeError:
        # A llama.cpp transport may wrap one JSON response in harmless prose
        # or a thinking delimiter. Inspect embedded candidates BEFORE the
        # generic recovery parser can drop unrecognized keys from them.
        decoder = json.JSONDecoder()
        candidates = []
        for offset, character in enumerate(raw):
            if character not in "{[":
                continue
            try:
                decoded, _ = decoder.raw_decode(raw[offset:])
            except json.JSONDecodeError:
                continue
            if isinstance(decoded, (dict, list)):
                # A complete outer object already covers its nested children.
                # Checking nested substrings as new *root* objects would reject
                # valid wrapped nested JSON against the wrong schema level.
                candidates.append(decoded)
                break

    def visit(value: Any, shape: Mapping[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        if isinstance(value, Mapping):
            properties = shape.get("properties")
            if isinstance(properties, Mapping):
                if shape.get("additionalProperties") is False:
                    extras = set(value) - set(properties)
                    errors.extend(
                        f"{path}.{field}: field not declared by host schema"
                        for field in sorted(extras)
                    )
                for field, child in properties.items():
                    if field in value and isinstance(child, Mapping):
                        errors.extend(visit(value[field], child, f"{path}.{field}"))
        elif isinstance(value, list):
            item_schema = shape.get("items")
            if isinstance(item_schema, Mapping):
                for index, item in enumerate(value):
                    errors.extend(visit(item, item_schema, f"{path}[{index}]"))
        return errors

    for candidate in candidates:
        errors = visit(candidate, schema, "$")
        if errors:
            raise StructuredOutputValidationError(output=raw, errors=tuple(errors))


def _validate_native_arguments(
    arguments: Mapping[str, Any],
    parameters: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Run the exact host validator before a native call can leave the repair frontier."""

    encoded = json.dumps(dict(arguments), ensure_ascii=False, separators=(",", ":"))
    _reject_undeclared_fields(encoded, parameters)
    validated = validate_structured_output(
        encoded,
        response_format=_JSON_FIXTURE_FORMAT,
        response_schema=parameters,
    )
    value = json.loads(validated)
    if not isinstance(value, Mapping):
        raise ValueError("fixed-template function call did not validate to an argument mapping")
    return value


def _object_field_schemas(
    parameters: Mapping[str, Any],
) -> tuple[tuple[str, dict[str, Any]], ...]:
    """Project a failed multi-field object into deterministic one-field repair schemas."""

    properties = parameters.get("properties")
    if parameters.get("type") != "object" or not isinstance(properties, Mapping):
        return ()
    if len(properties) <= 1:
        return ()
    # A forced per-field call can invent values for OPTIONAL fields, or produce
    # incompatible branches of a conditional schema. Isolate only objects
    # whose whole top-level shape is mandatory under the host contract.
    required = parameters.get("required")
    if (not isinstance(required, list)
            or len(required) != len(properties)
            or set(required) != set(properties)):
        return ()
    if any(keyword in parameters for keyword in ("oneOf", "anyOf", "if", "then", "else", "not")):
        return ()

    projected: list[tuple[str, dict[str, Any]]] = []
    for raw_name, raw_schema in properties.items():
        if not isinstance(raw_name, str) or not isinstance(raw_schema, Mapping):
            return ()
        field_schema: dict[str, Any] = {
            "type": "object",
            "properties": {raw_name: deepcopy(dict(raw_schema))},
            # Once the host isolates a field for recovery, that field becomes the
            # complete obligation for this call even when the parent schema expressed
            # alternatives through anyOf. This prevents an empty {} repair from
            # passing locally and failing again only after merge.
            "required": [raw_name],
            "additionalProperties": False,
        }
        profile = parameters.get(SCHEMA_CONTRACT_PROFILE_KEY)
        if isinstance(profile, str) and profile.strip():
            field_schema[SCHEMA_CONTRACT_PROFILE_KEY] = profile.strip()
        for keyword in ("$defs", "definitions"):
            definitions = parameters.get(keyword)
            if isinstance(definitions, Mapping):
                field_schema[keyword] = deepcopy(dict(definitions))
        assert_atomic_model_schema(
            field_schema,
            surface=f"fixed-template isolated field {raw_name!r}",
        )
        projected.append((raw_name, field_schema))
    return tuple(projected)


def _safe_tool_component(value: str) -> str:
    safe = "".join(character if character.isalnum() or character == "_" else "_" for character in value)
    return safe.strip("_") or "field"


def _model_transport_schema(schema: Any, *, is_properties_map: bool = False) -> Any:
    if isinstance(schema, dict):
        return {
            key: _model_transport_schema(value, is_properties_map=(key == "properties"))
            for key, value in schema.items()
            if not (key == "pattern" and not is_properties_map)
        }
    if isinstance(schema, list):
        return [_model_transport_schema(value) for value in schema]
    return schema


def _generate_native_arguments_by_field(
    router: Any,
    role: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    tool_name: str,
    parameters: Mapping[str, Any],
    description: str,
    failure: BaseException,
) -> Mapping[str, Any]:
    """Recover a failed multi-field call without regenerating the same invalid object shape."""

    field_schemas = _object_field_schemas(parameters)
    if not field_schemas:
        raise ValueError("fixed-template schema cannot be isolated by top-level field")

    merged: dict[str, Any] = {}
    for field_index, (field_name, field_schema) in enumerate(field_schemas, start=1):
        field_messages = _schema_repair_messages(
            messages,
            failure=failure,
            directive=(
                f"recover only top-level field {field_name!r}; do not emit sibling fields"
            ),
        )
        field_tool_name = (
            f"{tool_name}_field_{field_index}_{_safe_tool_component(field_name)}"
        )
        host_field_schema = field_schema
        transport_field_schema = _model_transport_schema(host_field_schema)
        arguments = router.generate_tool_decision(
            role,
            field_messages,
            tool_name=field_tool_name,
            parameters=transport_field_schema,
            description=(
                description
                + f" Isolated fixed-template recovery for field {field_name!r}. "
                "Populate only the declared field."
            ),
        )
        if not isinstance(arguments, Mapping):
            raise ValueError(
                f"fixed-template isolated field {field_name!r} did not return an argument mapping"
            )
        validated = _validate_native_arguments(arguments, host_field_schema)
        merged.update(validated)

    return _validate_native_arguments(merged, parameters)


def _generate_native_template_arguments(
    router: Any,
    role: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    tool_name: str,
    parameters: Mapping[str, Any],
    description: str,
) -> Mapping[str, Any]:
    'Generate host-valid tool arguments using bounded, schema-derived recovery.'
    return _architecture_impl__generate_native_template_arguments((router, role, messages, tool_name, parameters, description))


def _planner_output_ceiling(router, response_schema, effective_schema, output_token_ceiling):
    role = "planner"
    try:
        # A caller may prove a larger, *still finite* single-record
        # decoder budget before inference. This is used for atomic
        # full-row authoring; ordinary planner field pages retain the
        # original 4096-token ceiling and all host-side validation.
        from .execution_contract_policy import (
            PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING,
            PLANNER_COMPOUND_PAGE_OUTPUT_TOKEN_CEILING,
            SCHEMA_PLANNER_BUDGET_PROFILE_KEY,
            PLANNER_BUDGET_PROFILE_COMPOUND,
        )
        profile = response_schema.get(SCHEMA_PLANNER_BUDGET_PROFILE_KEY)
        if profile not in (None, "", PLANNER_BUDGET_PROFILE_COMPOUND):
            raise ValueError(
                "UNKNOWN_PLANNER_BUDGET_PROFILE: " + str(profile)
            )
        # The host schema owns which pre-paged compound responses may
        # exceed one ordinary field page. Every actual decode ceiling is
        # still proven here against the EFFECTIVE llama transport schema.
        base_ceiling = (
            PLANNER_COMPOUND_PAGE_OUTPUT_TOKEN_CEILING
            if profile == PLANNER_BUDGET_PROFILE_COMPOUND
            else PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
        )
        ceiling = (
            max(base_ceiling, int(output_token_ceiling))
            if output_token_ceiling is not None
            else base_ceiling
        )
        required_ceiling = structured_output_token_ceiling(
            effective_schema, absolute_ceiling=ceiling)
    except ValueError as exc:
        raise ValueError(
            "MODEL_TRANSPORT_NOT_FINITE: effective decoder schema lost "
            f"required lexical bound: {exc}"
        ) from exc
    from .token_budgeted_text import has_token_budgeted_text
    open_text = has_token_budgeted_text(effective_schema)
    if open_text:
        from .model_context_budget import effective_context_tokens
        config = _role_config(router, role)
        if config is not None:
            runtime_context = effective_context_tokens(config)
            if runtime_context > 0:
                required_ceiling = max(required_ceiling, runtime_context)
    if output_token_ceiling is not None and not open_text:
        requested_ceiling = max(1, int(output_token_ceiling))
        if requested_ceiling < required_ceiling:
            raise ValueError(
                "FIXED_TEMPLATE_OUTPUT_BUDGET_TOO_SMALL: planner structured "
                "output requires the schema-proven decode bound before inference: "
                f"requested={requested_ceiling} required={required_ceiling}"
            )

    return required_ceiling


def _fixed_schema_exact_duplicate_projection(raw, schema):
    """Remove exact JSON duplicate entries ONLY on explicitly unique arrays.

    No semantic coercion, inferred equality, field repair, or guessed union
    branch. The caller must still run the original validator on the result.
    """
    import hashlib

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate object key")
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite JSON")))
    except (TypeError, ValueError):
        return raw, ()
    removed = []

    def walk(value, node, path):
        if not isinstance(node, Mapping):
            return value
        # Ambiguous alternatives and reference schemas are left untouched;
        # no branch-specific cardinality may be guessed.
        if any(k in node for k in ("$ref", "anyOf", "oneOf", "if")):
            return value
        if isinstance(value, dict):
            properties = node.get("properties", {})
            return {k: walk(v, properties.get(k, {}), path + (k,))
                    for k, v in value.items()}
        if isinstance(value, list):
            kept = []
            seen = set()
            for i, item in enumerate(value):
                # Compare the original exact JSON typed structure before
                # any nested duplicate projection can alter equality.
                key = json.dumps(item, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
                if node.get("uniqueItems") is True and key in seen:
                    removed.append({"path": list(path), "index": i,
                                    "sha256": hashlib.sha256(key.encode()).hexdigest()})
                    continue
                seen.add(key)
                kept.append(walk(item, node.get("items", {}), path + (len(kept),)))
            return kept
        return value

    result = walk(value, schema, ())
    if not removed:
        return raw, ()
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False), tuple(removed)


def recover_host_schema_value(generate, decode, messages, response_schema):
    """One correction for host-validated, side-effect-free schema data.

    Callers own exact transport and original semantic validation. Journal
    replay and source/tool actions must not enter this recovery boundary.
    """
    from jsonschema import Draft202012Validator
    from .structured_output import GeneratedOutputJSONDecodeError, StructuredOutputValidationError
    from jsonschema.exceptions import ValidationError

    def attempt(current_messages):
        try:
            raw = generate(current_messages)
        except (StructuredOutputValidationError, GeneratedOutputJSONDecodeError) as exc:
            return None, None, exc, exc.output
        # Only this host-owned decode/semantic callback is eligible for
        # bounded correction. Configuration, tool, or network failures
        # are never converted into semantic retry requests.
        try:
            return raw, decode(raw), None, raw
        except (StructuredOutputValidationError, ValidationError, ValueError) as exc:
            return None, None, exc, raw

    raw, value, error, invalid_raw = attempt(messages)
    if error is None:
        return raw, value
    first_error = error
    _, prior_duplicates = _fixed_schema_exact_duplicate_projection(invalid_raw, response_schema)
    if prior_duplicates:
        diagnostic = "Host validation found duplicate entries in an explicitly unique array. Return every distinct required entry exactly once, preserving coverage and quantities."
    elif isinstance(error, (StructuredOutputValidationError, ValidationError, json.JSONDecodeError)):
        diagnostic = "Host validation rejected the response against its original JSON contract. Correct the shape, values, cardinality and required fields."
    else:
        diagnostic = "Host semantic validation rejected the response. Correct the source ownership, evidence, coverage and relationships without inventing facts."
    # Identify original host schema keywords/paths, never echo the
    # generated invalid values as instructions. Bound diagnostic size
    # independently from the source and response token budget.
    try:
        invalid_value = json.loads(invalid_raw)
        diagnostics = []
        for issue in Draft202012Validator(response_schema).iter_errors(invalid_value):
            record = {"keyword": str(issue.validator),
                      "schema_path": list(issue.absolute_schema_path)}
            if record not in diagnostics:
                diagnostics.append(record)
            if len(diagnostics) >= 8:
                break
        if diagnostics:
            diagnostic += " Host schema violations: " + json.dumps(diagnostics, ensure_ascii=False, separators=(",", ":"))[:1024]
    except (TypeError, ValueError):
        pass
    # The diagnostic is host-authored, not copied from untrusted output.
    corrected_messages = (*messages, {"role": "user", "content":
        diagnostic + " Re-answer the original request using the unchanged schema and original source authority. Do not omit distinct obligations."})
    raw, value, error, invalid_raw = attempt(corrected_messages)
    if error is None:
        return raw, value
    if prior_duplicates and isinstance(error, (StructuredOutputValidationError, ValidationError)):
        projected, duplicates = _fixed_schema_exact_duplicate_projection(invalid_raw, response_schema)
        if duplicates:
            # Never publish until ALL original shape and semantic
            # invariants accept the canonical result. Invalid survivors,
            # conflicting values, or lost minimum cardinality fail closed.
            try:
                accepted = decode(projected)
            except (StructuredOutputValidationError, ValidationError, ValueError) as exc:
                exc.repair_attempts = 1
                raise
            print("FIXED_PLANNER_EXACT_DUPLICATES_REMOVED: " + json.dumps(duplicates, ensure_ascii=False), flush=True)
            return projected, accepted
    # Only errors captured from the host decoder/semantic validator, or
    # ModelRouter's typed validation of generated data, reach this point.
    # Transport, cancellation and schema/config failures are not marked.
    error.repair_attempts = 1
    raise error from first_error


def _infer_planner_page(generate, decode, messages, response_schema, *, single_pass):
    """Leave the first rejection intact when the caller owns typed repair and its budget."""
    if single_pass:
        raw = generate(messages)
        return raw, decode(raw)
    return recover_host_schema_value(generate, decode, messages, response_schema)


def generate_fixed_planner_value(
    router: Any,
    messages: Sequence[Mapping[str, Any]],
    *,
    response_schema: Mapping[str, Any],
    output_token_ceiling: int | None = None,
    allow_repair_reasoning: bool = False,
    validate_planner_value: Any = None,
    single_pass: bool = False,
) -> Any:
    """Generate bounded planner data and validate before publication or replay."""
    if validate_planner_value is not None and not callable(validate_planner_value):
        raise TypeError("fixed-template semantic validator must be callable")
    if not isinstance(response_schema, Mapping):
        raise TypeError("fixed-template generation requires a response_schema mapping")
    role = "planner"
    # Model transport uses the projected decoder schema; the original
    # logical host schema (including allOf and cross-field constraints)
    # remains the final validation authority. Checking the unprojected
    # schema as if it were a decoder rejects legitimate host-only rules
    # before inference can ever begin.
    from jsonschema import Draft202012Validator
    from .model_output_atomicity_contract import (
        effective_model_transport_schema,
    )
    Draft202012Validator.check_schema(response_schema)
    effective_schema = effective_model_transport_schema(response_schema)
    assert_atomic_model_schema(
        effective_schema, surface="fixed planner template",
    )
    # Planner output is data, never an action. No semantic prelude,
    # native function call, or unconstrained source authoring.
    required_ceiling = _planner_output_ceiling(
        router, response_schema, effective_schema, output_token_ceiling,
    )
    force_non_thinking = True
    if allow_repair_reasoning and repair_reasoning_metadata():
        from .qwen_family_capabilities import qwen_family_name

        # Only an explicitly scoped semantic repair can opt into Qwen4's
        # separate reasoning channel while retaining the same JSON sampler.
        force_non_thinking = qwen_family_name(_role_config(router, role)) != "qwen4"

    def decode(raw):
        _reject_undeclared_fields(raw, response_schema)
        validated = validate_structured_output(
            raw,
            response_format=_JSON_FIXTURE_FORMAT,
            response_schema=response_schema,
        )
        value = json.loads(validated)
        # The unprojected host contract and caller's semantic checks
        # remain authoritative even when replaying a previously accepted
        # decoder response.
        Draft202012Validator(response_schema).validate(value)
        if validate_planner_value is not None:
            validate_planner_value(value)
        return value

    def infer(delegate):
        def generate(current_messages):
            return _structured_text_generator(delegate)(
                role, current_messages, media_paths=(),
                response_format=_JSON_FIXTURE_FORMAT,
                response_schema=effective_schema, enable_tools=False,
                output_token_ceiling=required_ceiling,
                force_non_thinking=force_non_thinking,
            )
        return _infer_planner_page(
            generate, decode, messages, response_schema, single_pass=single_pass,
        )

    from .construction_journal import JournaledConstructionRouter
    if isinstance(router, JournaledConstructionRouter):
        # The construction router deliberately retires raw generate_text.
        # Use its validated inference transaction, never an unjournaled
        # bypass or a native tool call for a planner data record.
        return router.generate_validated_structured_data(
            role, messages, data_name="fixed_planner_template",
            parameters=response_schema, validate=decode, infer=infer,
            transport_schema=effective_schema,
            output_token_ceiling=required_ceiling,
            force_non_thinking=force_non_thinking,
        )
    return infer(router)[1]



def generate_fixed_template_value(
    router: Any,
    role: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    response_schema: Mapping[str, Any],
    media_paths: Sequence[str | Path] = (),
    tool_stage: str | None = None,
    enable_tools: bool = True,
    tool_name: str = _DEFAULT_TOOL_NAME,
    description: str = "",
    output_token_ceiling: int | None = None,
    single_pass: bool = False,
    allow_repair_reasoning: bool = False,
) -> Any:
    """Return host-validated structured data through exactly one role transport."""
    if role == "planner":
        return generate_fixed_planner_value(
            router, messages, response_schema=response_schema,
            output_token_ceiling=output_token_ceiling,
            allow_repair_reasoning=allow_repair_reasoning,
            single_pass=single_pass,
        )
    if not isinstance(response_schema, Mapping):
        raise TypeError("fixed-template generation requires a response_schema mapping")
    assert_atomic_model_schema(response_schema, surface=f"fixed template for role {role!r}")

    if _structured_text_transport_required(router, role):
        generate_text = _structured_text_generator(router)
        raw = generate_text(
            role,
            messages,
            media_paths=media_paths,
            response_format=_JSON_FIXTURE_FORMAT,
            response_schema=response_schema,
            enable_tools=enable_tools,
            **({"tool_stage": tool_stage} if tool_stage is not None else {}),
        )
        _reject_undeclared_fields(raw, response_schema)
        validated = validate_structured_output(
            raw,
            response_format=_JSON_FIXTURE_FORMAT,
            response_schema=response_schema,
        )
        return json.loads(validated)

    semantic_output = ""
    if _semantic_prelude_required(
        router,
        role,
        media_paths=media_paths,
        tool_stage=tool_stage,
        enable_tools=enable_tools,
    ):
        semantic_output = router.generate_text(
            role,
            messages,
            media_paths=media_paths,
            response_format="text",
            response_schema=None,
            tool_stage=tool_stage,
            enable_tools=enable_tools,
        )

    parameters, unwrap_value = _tool_parameters(response_schema)
    native_messages = _template_messages(messages, semantic_output=semantic_output)
    native_description = (
        description.strip()
        or "Fill the host-supplied fixed response template exactly once. "
        "Populate only declared fields."
    )
    if single_pass:
        # First-pass generation must not hide a bad initial action behind
        # full-object schema repair calls or more output tokens.
        raw_arguments = router.generate_tool_decision(
            role,
            native_messages,
            tool_name=str(tool_name or _DEFAULT_TOOL_NAME),
            parameters=_model_transport_schema(parameters),
            description=native_description,
            output_token_ceiling=output_token_ceiling,
            force_non_thinking=True,
        )
        if not isinstance(raw_arguments, Mapping):
            raise ValueError("fixed-template single-pass tool omitted its arguments")
        arguments = _validate_native_arguments(raw_arguments, parameters)
    else:
        arguments = _generate_native_template_arguments(
            router,
            role,
            native_messages,
            tool_name=str(tool_name or _DEFAULT_TOOL_NAME),
            parameters=parameters,
            description=native_description,
        )
    value: Any = arguments.get("value") if unwrap_value else arguments
    if unwrap_value and "value" not in arguments:
        raise ValueError("fixed-template function call omitted wrapped value")

    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    _reject_undeclared_fields(encoded, response_schema)
    validated = validate_structured_output(
        encoded,
        response_format=_JSON_FIXTURE_FORMAT,
        response_schema=response_schema,
    )
    return json.loads(validated)


__all__ = ["generate_fixed_template_value", "generate_fixed_planner_value"]

def _architecture_impl__structured_text_transport_required(_ctx):
    (router, role) = _ctx
    return (
        _adapter_name(router, role) == "mock"
        or not callable(getattr(router, "generate_tool_decision", None))
    )


def _architecture_impl__generate_native_template_arguments(_ctx):
    (router, role, messages, tool_name, parameters, description) = _ctx
    """Generate host-valid tool arguments using bounded, schema-derived recovery."""

    initial_messages = tuple(dict(message) for message in messages)
    host_parameters = parameters
    transport_parameters = _model_transport_schema(host_parameters)
    try:
        arguments = router.generate_tool_decision(
            role,
            initial_messages,
            tool_name=tool_name,
            parameters=transport_parameters,
            description=description,
        )
        if not isinstance(arguments, Mapping):
            raise ValueError("fixed-template function call did not return an argument mapping")
        return _validate_native_arguments(arguments, host_parameters)
    except Exception as initial_error:
        # Output/context exhaustion is a model transport failure, not a schema
        # validation failure. Replaying an identical large fixed template with
        # extra repair instructions only wastes inference and hides the cause.
        from .llama_finish_reason_contract import completion_boundary_error

        if completion_boundary_error(initial_error) is not None:
            raise

        current: BaseException | None = initial_error
        while current is not None:
            if "Failed to initialize samplers: failed to parse grammar" in str(current):
                raise RuntimeError(
                    "FIXED_TEMPLATE_NATIVE_GRAMMAR_INVALID: "
                    "model-visible tool schema is not accepted by llama.cpp"
                ) from initial_error
            current = getattr(current, "cause", None) or current.__cause__ or current.__context__

        # A multi-field schema can enter a deterministic invalid attractor when one field is
        # repeatedly malformed. Do not regenerate the same object again. Project the failed
        # object into one-field forced calls, merge the host-validated fields, then validate
        # the complete object exactly once.
        if _object_field_schemas(host_parameters):
            try:
                return _generate_native_arguments_by_field(
                    router,
                    role,
                    initial_messages,
                    tool_name=tool_name,
                    parameters=host_parameters,
                    description=description,
                    failure=initial_error,
                )
            except Exception as field_error:
                raise RuntimeError(
                    "FIXED_TEMPLATE_SCHEMA_REPAIR_FRONTIER_EXHAUSTED: model could not satisfy "
                    "the host schema after deterministic field-isolated recovery"
                ) from field_error

        last_error: BaseException = initial_error
        current_messages = initial_messages
        directives = _schema_repair_directives(host_parameters)
        for repair_index, directive in enumerate(directives, start=1):
            current_messages = _schema_repair_messages(
                messages,
                failure=last_error,
                directive=directive,
            )
            try:
                arguments = router.generate_tool_decision(
                    role,
                    current_messages,
                    tool_name=f"{tool_name}_repair_{repair_index}",
                    parameters=transport_parameters,
                    description=(
                        description
                        + " The prior function arguments failed host schema validation. "
                        + directive
                        + "."
                    ),
                )
                if not isinstance(arguments, Mapping):
                    raise ValueError(
                        "fixed-template function call did not return an argument mapping"
                    )
                return _validate_native_arguments(arguments, host_parameters)
            except Exception as exc:
                last_error = exc

    raise RuntimeError(
        "FIXED_TEMPLATE_SCHEMA_REPAIR_FRONTIER_EXHAUSTED: model could not satisfy every "
        "host-schema obligation across the schema-derived repair frontier"
    ) from last_error

