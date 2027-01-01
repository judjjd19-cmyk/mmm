from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import validators
from jsonschema.exceptions import SchemaError


def _preview_diagnostic(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    tail = limit // 4
    return value[:limit - tail - 3] + "..." + value[-tail:]


class GeneratedOutputJSONDecodeError(json.JSONDecodeError):
    """Malformed final model bytes, distinct from malformed transport envelopes."""

    @property
    def output(self) -> str:
        return self.doc


def validate_generated_json_syntax(output: str) -> None:
    """Fail closed on malformed JSON while handing exact bytes to the owner."""
    try:
        json.loads(output)
    except json.JSONDecodeError as error:
        raise GeneratedOutputJSONDecodeError(error.msg, error.doc, error.pos) from error


class StructuredOutputValidationError(RuntimeError):
    """Raised when one completed model response violates its JSON contract."""

    def __init__(
        self,
        *,
        output: str,
        errors: Sequence[str],
    ) -> None:
        self.output = output
        self.errors = tuple(errors)
        self.repair_attempts = 0
        details = "; ".join(_preview_diagnostic(error, 768) for error in self.errors[:8])
        if len(self.errors) > 8:
            details += f" ({len(self.errors) - 8} more errors)"
        super().__init__(f"structured output is invalid: {details}")


def _json_path(parts: Sequence[Any]) -> str:
    path = "$"
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f"[{json.dumps(str(part), ensure_ascii=False)}]"
    return path


def _validator_for(schema: Mapping[str, Any]):
    from .native_string_exclusions import decoded_validation_schema
    schema_dict = decoded_validation_schema(schema)
    validator_cls = validators.validator_for(schema_dict)
    try:
        validator_cls.check_schema(schema_dict)
    except SchemaError as exc:
        raise ValueError(f"invalid response_schema: {exc.message}") from exc
    return validator_cls(schema_dict)


def decode_bounded_numeric_transport(data: Any, schema: Mapping[str, Any] | None) -> tuple[Any, bool]:
    """Decode bounded lexical strings into original int/float types with range validation."""
    if schema is None or not isinstance(schema, Mapping):
        return data, False

    if data is None:
        return None, False

    for keyword in ("oneOf", "anyOf"):
        branches = schema.get(keyword)
        if (
            isinstance(branches, Sequence)
            and not isinstance(branches, (str, bytes, bytearray))
            and branches
        ):
            matches: list[tuple[Any, bool]] = []
            for branch in branches:
                if not isinstance(branch, Mapping):
                    continue
                try:
                    candidate, changed = decode_bounded_numeric_transport(
                        data,
                        branch,
                    )
                except ValueError:
                    continue
                validator = _validator_for(branch)
                if not tuple(validator.iter_errors(candidate)):
                    matches.append((candidate, changed))
            if keyword == "oneOf":
                if len(matches) == 1:
                    return matches[0]
            elif matches:
                return matches[0]

    all_of = schema.get("allOf")
    if (
        isinstance(all_of, Sequence)
        and not isinstance(all_of, (str, bytes, bytearray))
        and all_of
    ):
        candidate = data
        changed_any = False
        for branch in all_of:
            if not isinstance(branch, Mapping):
                continue
            candidate, changed = decode_bounded_numeric_transport(
                candidate,
                branch,
            )
            changed_any = changed_any or changed
        return candidate, changed_any

    schema_type = schema.get("type")
    is_int_schema = schema_type == "integer" or (isinstance(schema_type, (list, tuple)) and "integer" in schema_type)
    is_num_schema = schema_type == "number" or (isinstance(schema_type, (list, tuple)) and "number" in schema_type)

    if is_int_schema and isinstance(data, str):
        import re
        if re.fullmatch(r"^-?(?:0|[1-9][0-9]{0,18})$", data):
            int_val = int(data)
            if "minimum" in schema and int_val < schema["minimum"]:
                raise ValueError(f"NUMERIC_TRANSPORT_RANGE_ERROR: {int_val} < minimum {schema['minimum']}")
            if "maximum" in schema and int_val > schema["maximum"]:
                raise ValueError(f"NUMERIC_TRANSPORT_RANGE_ERROR: {int_val} > maximum {schema['maximum']}")
            return int_val, True

    if is_num_schema and isinstance(data, str):
        import re, math
        if re.fullmatch(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$", data):
            float_val = float(data)
            if math.isfinite(float_val):
                if "minimum" in schema and float_val < schema["minimum"]:
                    raise ValueError(f"NUMERIC_TRANSPORT_RANGE_ERROR: {float_val} < minimum {schema['minimum']}")
                if "maximum" in schema and float_val > schema["maximum"]:
                    raise ValueError(f"NUMERIC_TRANSPORT_RANGE_ERROR: {float_val} > maximum {schema['maximum']}")
                return float_val, True

    if isinstance(data, Mapping):
        changed_any = False
        res = dict(data)
        props = schema.get("properties")
        if isinstance(props, Mapping):
            for key, prop_schema in props.items():
                if key in res and isinstance(prop_schema, Mapping):
                    sub_val, sub_changed = decode_bounded_numeric_transport(res[key], prop_schema)
                    if sub_changed:
                        res[key] = sub_val
                        changed_any = True
        return res, changed_any

    if isinstance(data, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, Mapping):
            changed_any = False
            new_list = []
            for item in data:
                sub_val, sub_changed = decode_bounded_numeric_transport(item, items_schema)
                new_list.append(sub_val)
                if sub_changed:
                    changed_any = True
            return new_list, changed_any

    return data, False


def _sha256_text(value: str) -> str:
    # Raw model text can legally contain JSON escape sequences that decode into an
    # unpaired surrogate. Diagnostics must never fail before reporting that response.
    payload = value.encode("utf-8", errors="backslashreplace")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


_DESIGN_SECTION_FIELDS = frozenset(
    {
        "title",
        "pitch",
        "core_loop",
        "progression",
        "combat",
        "mod_context",
        "modules",
        "assets",
        "acceptance_tests",
        "art_direction",
    }
)


def _parser_owned_research_schema(schema: Mapping[str, Any] | None) -> bool:
    """Identify the intentionally loose envelope whose semantics are host-parser owned."""

    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return False
    if schema.get("required"):
        return False
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return False
    note = properties.get("research_note")
    return (
        isinstance(note, Mapping)
        and note.get("type") == "object"
        and not note.get("required")
        and note.get("additionalProperties") is True
    )


def _parser_owned_design_section_schema(schema: Mapping[str, Any] | None) -> bool:
    """Recognize section envelopes whose semantic normalization is owned downstream.

    Game-design section workers deliberately accept semantically equivalent model shapes
    (for example a list of combat mechanics) and normalize them in the section owner before
    final game-design validation. Transport validation must therefore verify only that the
    model returned a JSON object; it must not reject a recoverable semantic shape first.
    """

    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return False
    required = schema.get("required")
    if required != ["section"]:
        return False
    properties = schema.get("properties")
    if not isinstance(properties, Mapping) or set(properties) != {"section"}:
        return False
    section = properties.get("section")
    if not isinstance(section, Mapping) or section.get("type") != "object":
        return False
    section_properties = section.get("properties")
    section_required = section.get("required")
    if not isinstance(section_properties, Mapping) or not isinstance(section_required, list):
        return False
    fields = set(str(key) for key in section_properties)
    return bool(fields) and fields.issubset(_DESIGN_SECTION_FIELDS) and set(section_required) == fields


def _extract_embedded_object(output: str) -> dict[str, Any] | None:
    """Only recover one independent object, never choose among AI drafts."""
    decoder = json.JSONDecoder()
    decoded = []
    for index in _top_level_json_starts(output, ("{",)):
        try:
            value, _end = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            decoded.append(value)
    return decoded[0] if len(decoded) == 1 else None


def _canonical_research_envelope(value: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize transport aliases only; research semantics remain parser-owned."""

    nested = value.get("research_note")
    if isinstance(nested, Mapping):
        return {"research_note": dict(nested)}

    raw_claims = value.get("claims")
    if not isinstance(raw_claims, list):
        raw_claims = value.get("pre_design_claims")
    if not isinstance(raw_claims, list):
        raw_claims = []

    claims: list[Any] = []
    for raw in raw_claims:
        if isinstance(raw, Mapping):
            item = dict(raw)
            if not str(item.get("claim") or item.get("text") or "").strip():
                content = str(item.get("content") or "").strip()
                if content:
                    item["claim"] = content
            claims.append(item)
        else:
            claims.append(raw)

    gaps = value.get("gaps")
    if not isinstance(gaps, list):
        gaps = []
    next_queries = value.get("next_queries")
    if not isinstance(next_queries, list):
        next_queries = []

    deferred = value.get("deferred_questions")
    if isinstance(deferred, list):
        for raw in deferred:
            if isinstance(raw, Mapping):
                text = str(raw.get("content") or raw.get("question") or "").strip()
            else:
                text = str(raw).strip()
            if text:
                next_queries.append(text)

    sufficient = value.get("sufficient")
    if type(sufficient) is not bool:
        # Having a claim is not an independent finding that the research is
        # sufficient. A small model can omit an explicit verdict while still
        # providing incomplete evidence. Preserve the claims but fail closed.
        sufficient = False

    note = {
        "domain_id": str(value.get("domain_id") or "").strip(),
        "claims": claims,
        "gaps": gaps,
        "next_queries": next_queries,
        "procedures": value.get("procedures") if isinstance(value.get("procedures"), list) else [],
        "sufficient": sufficient,
    }
    return {"research_note": note}


def _emit_validation_failure(
    *,
    output: str,
    errors: Sequence[str],
    response_format: str,
    response_schema: Mapping[str, Any] | None,
) -> None:
    payload = {
        "event": "structured_output_validation_failure",
        "response_format": response_format,
        "output_sha256": _sha256_text(output),
        "output_chars": len(output),
        "output": output,
        "errors": list(errors),
        "response_schema": dict(response_schema) if response_schema is not None else None,
    }
    serialized = json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str)
    if len(serialized) > 4096:
        from .planner_trace_artifacts import save_trace_artifact
        from .root_cause_trace import durable_trace_path

        try:
            report = save_trace_artifact(payload, durable_trace_path().parent / "artifacts")
        except (OSError, ValueError) as exc:
            # If durable diagnostics are unavailable, keep the exact evidence on stdout.
            payload["report_save_error"] = type(exc).__name__
        else:
            payload.pop("response_schema")
            payload["output"] = _preview_diagnostic(output, 1024)
            payload["errors"] = [_preview_diagnostic(error, 256) for error in errors[:8]]
            payload["error_count"] = len(errors)
            payload["report_artifact"] = report
        serialized = json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str)
    print("MODEL STRUCTURED OUTPUT FAILURE: " + serialized, flush=True)


def _emit_parser_owned_recovery(
    output: str,
    value: Mapping[str, Any],
    *,
    authority: str,
) -> None:
    print(
        "MODEL STRUCTURED OUTPUT RECOVERED: "
        + json.dumps(
            {
                "event": "parser_owned_embedded_json_recovery",
                "output_sha256": _sha256_text(output),
                "output_chars": len(output),
                "output": output,
                "recovered_value": dict(value),
                "authority": authority,
            },
            ensure_ascii=True,
            sort_keys=True,
            default=str,
        ),
        flush=True,
    )


def _normalize_unicode_scalars(value: Any) -> tuple[Any, bool]:
    """Replace only unpaired UTF-16 surrogate code points in decoded model data.

    Valid surrogate pairs are already combined by json.loads. A remaining surrogate
    therefore cannot represent a Unicode scalar value and will break later UTF-8,
    parser, hashing, or source-generation boundaries.
    """

    if isinstance(value, str):
        normalized = "".join(
            "\uFFFD" if 0xD800 <= ord(char) <= 0xDFFF else char
            for char in value
        )
        return normalized, normalized != value
    if isinstance(value, list):
        changed = False
        items = []
        for item in value:
            normalized, item_changed = _normalize_unicode_scalars(item)
            items.append(normalized)
            changed = changed or item_changed
        return items, changed
    if isinstance(value, Mapping):
        changed = False
        result: dict[Any, Any] = {}
        for key, item in value.items():
            normalized_key, key_changed = _normalize_unicode_scalars(key)
            normalized_item, item_changed = _normalize_unicode_scalars(item)
            result[normalized_key] = normalized_item
            changed = changed or key_changed or item_changed
        return result, changed
    return value, False


def _schema_errors(
    value: Any,
    response_schema: Mapping[str, Any],
) -> tuple[str, ...]:
    validator = _validator_for(response_schema)
    validation_errors = sorted(
        validator.iter_errors(value),
        key=lambda error: (
            tuple(str(part) for part in error.absolute_path),
            error.message,
        ),
    )
    return tuple(
        f"{_json_path(tuple(error.absolute_path))}: {error.message}"
        for error in validation_errors
    )


def _top_level_json_starts(output: str, starts: tuple[str, ...]) -> list[int]:
    """Find only top-level JSON roots, never children of a malformed parent.

    A small decoder may wrap an otherwise valid value in prose or markdown.
    However, taking a schema-valid nested value out of a broken outer object
    would silently discard the intended output envelope and its obligations.
    Track delimiters while ignoring braces inside quoted JSON strings.
    """
    depth: list[str] = []
    quoted = False
    escaped = False
    candidates: list[int] = []
    for index, char in enumerate(output):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in "{[":
            if not depth and char in starts:
                candidates.append(index)
            depth.append(char)
        elif char in "}]":
            if not depth:
                continue
            expected = "}" if depth[-1] == "{" else "]"
            if char != expected:
                # Malformed parent: do not reclassify its nested children as
                # independent top-level candidates.
                return candidates
            depth.pop()
    return candidates


def _extract_schema_valid_embedded_value(
    output: str,
    response_schema: Mapping[str, Any],
) -> Any | None:
    """Recover one embedded JSON value only when the host schema proves it valid."""
    root_type = response_schema.get("type")
    starts: tuple[str, ...]
    if root_type == "array":
        starts = ("[",)
    elif root_type == "object" or "properties" in response_schema:
        starts = ("{",)
    else:
        return None

    decoder = json.JSONDecoder()
    decoded: list[Any] = []
    for index in _top_level_json_starts(output, starts):
        try:
            value, _end = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        decoded.append(value)
        if len(decoded) > 1:
            # A schema-invalid first draft and schema-valid second draft are
            # still contradictory model output. The host may not silently
            # decide which top-level answer the user intended.
            return None
    if len(decoded) != 1:
        return None
    value, _unicode_changed = _normalize_unicode_scalars(decoded[0])
    return value if not _schema_errors(value, response_schema) else None


def validate_structured_output(
    output: str,
    *,
    response_format: str,
    response_schema: Mapping[str, Any] | None,
) -> str:
    """Validate transport shape while leaving parser-owned semantics to their owner."""

    if response_schema is None and response_format != "json":
        return output
    if response_schema is not None and not isinstance(response_schema, Mapping):
        raise ValueError("response_schema must be a mapping")

    parser_owned_research = _parser_owned_research_schema(response_schema)
    parser_owned_section = _parser_owned_design_section_schema(response_schema)
    try:
        value = json.loads(output)
    except json.JSONDecodeError as exc:
        if parser_owned_research or parser_owned_section:
            embedded = _extract_embedded_object(output)
            if embedded is not None:
                if parser_owned_research:
                    canonical = _canonical_research_envelope(embedded)
                    canonical, _unicode_changed = _normalize_unicode_scalars(canonical)
                    errors = _schema_errors(canonical, response_schema)
                    if errors:
                        _emit_validation_failure(
                            output=output,
                            errors=errors,
                            response_format=response_format,
                            response_schema=response_schema,
                        )
                        raise StructuredOutputValidationError(
                            output=output,
                            errors=errors,
                        ) from exc
                    authority = "research_host_parser"
                else:
                    canonical = dict(embedded)
                    canonical, _unicode_changed = _normalize_unicode_scalars(canonical)
                    authority = "game_design_section_owner"
                _emit_parser_owned_recovery(output, canonical, authority=authority)
                return json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
        if response_schema is not None:
            recovered = _extract_schema_valid_embedded_value(output, response_schema)
            if recovered is not None:
                recovered, _unicode_changed = _normalize_unicode_scalars(recovered)
                errors = _schema_errors(recovered, response_schema)
                if errors:
                    recovered = None
            if recovered is not None:
                _emit_parser_owned_recovery(
                    output,
                    recovered if isinstance(recovered, Mapping) else {"value": recovered},
                    authority="host_schema_transport_recovery",
                )
                return json.dumps(recovered, ensure_ascii=False, separators=(",", ":"))
        errors = (
            f"$: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}",
        )
        _emit_validation_failure(
            output=output,
            errors=errors,
            response_format=response_format,
            response_schema=response_schema,
        )
        raise StructuredOutputValidationError(
            output=output,
            errors=errors,
        ) from exc

    value, unicode_changed = _normalize_unicode_scalars(value)

    if response_schema is None:
        return (
            json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if unicode_changed
            else output
        )

    if parser_owned_research and isinstance(value, Mapping):
        canonical = _canonical_research_envelope(value)
        errors = _schema_errors(canonical, response_schema)
        if errors:
            _emit_validation_failure(
                output=output,
                errors=errors,
                response_format=response_format,
                response_schema=response_schema,
            )
            raise StructuredOutputValidationError(
                output=output,
                errors=errors,
            )
        return json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))

    if parser_owned_section:
        if not isinstance(value, Mapping):
            errors = ("$: game-design section transport must be a JSON object",)
            _emit_validation_failure(
                output=output,
                errors=errors,
                response_format=response_format,
                response_schema=response_schema,
            )
            raise StructuredOutputValidationError(output=output, errors=errors)
        # The downstream section owner normalizes semantic aliases/types and the final
        # game-design validator owns acceptance. Do not pre-empt it with a duplicate
        # transport-layer semantic validator.
        return json.dumps(dict(value), ensure_ascii=False, separators=(",", ":"))

    changed = unicode_changed
    if response_schema is not None and isinstance(response_schema, Mapping):
        try:
            value, numeric_changed = decode_bounded_numeric_transport(value, response_schema)
            changed = changed or numeric_changed
        except ValueError as exc:
            errors = (f"$: numeric transport decode error: {exc}",)
            _emit_validation_failure(
                output=output,
                errors=errors,
                response_format=response_format,
                response_schema=response_schema,
            )
            raise StructuredOutputValidationError(output=output, errors=errors) from exc


    errors = _schema_errors(value, response_schema)
    if errors:
        _emit_validation_failure(
            output=output,
            errors=errors,
            response_format=response_format,
            response_schema=response_schema,
        )
        raise StructuredOutputValidationError(
            output=output,
            errors=errors,
        )
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) if changed else output


__all__ = [
    "StructuredOutputValidationError",
    "validate_structured_output",
]
