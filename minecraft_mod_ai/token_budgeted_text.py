"""Plain semantic strings use the request token budget, not a character cap.

The annotation is host-owned; it must survive repeated transport projection.
It does not relax typed identifiers, domain enums, or the JSON object shape.
"""
from collections.abc import Mapping, Sequence

TOKEN_BUDGETED_TEXT = "x-mmm-token-budgeted-text"
TOKEN_BUDGETED_ARRAY = "x-mmm-token-budgeted-array"
SOURCE_BOUNDED_OPTIONAL_ARRAY = "x-mmm-source-bounded-optional-array"


def token_budgeted_array(items, *, min_items=0, source_max_items=None):
    result = {"type": "array", "items": dict(items), "minItems": min_items,
              TOKEN_BUDGETED_ARRAY: True}
    if source_max_items is not None:
        # Optional source-derived frontier: enforce the real finite upper
        # bound at decode and host validation, reserve only mandatory layout.
        # Fixed cardinality is deliberately NOT eligible for this marker.
        if type(source_max_items) is not int or not 0 <= min_items < source_max_items:
            raise ValueError("SOURCE_BOUNDED_OPTIONAL_ARRAY_REQUIRES_OPTIONAL_ITEMS")
        result.update(maxItems=source_max_items, **{SOURCE_BOUNDED_OPTIONAL_ARRAY: True})
    return result


def is_token_budgeted_array(schema):
    if not isinstance(schema, Mapping):
        return False
    types = schema.get("type")
    return ((types == "array" or (isinstance(types, (list, tuple)) and "array" in types))
            and schema.get(TOKEN_BUDGETED_ARRAY) is True
            and ("maxItems" not in schema or (
                schema.get(SOURCE_BOUNDED_OPTIONAL_ARRAY) is True
                and type(schema.get("maxItems")) is int
                and type(schema.get("minItems", 0)) is int
                and 0 <= schema.get("minItems", 0) < schema["maxItems"])))


def token_budgeted_text(schema=None, *, allow_pattern=False):
    result = dict(schema or {"type": "string", "minLength": 1})
    if any(k in result for k in ("enum", "const")) or ("pattern" in result and not allow_pattern):
        raise ValueError("TOKEN_BUDGETED_TEXT_REQUIRES_PLAIN_STRING")
    result.pop("maxLength", None)
    result[TOKEN_BUDGETED_TEXT] = True
    return result


def is_token_budgeted_text(schema):
    return (isinstance(schema, Mapping)
            and schema.get(TOKEN_BUDGETED_TEXT) is True
            and (schema.get("type") == "string"
                 or (isinstance(schema.get("type"), (list, tuple)) and "string" in schema["type"]))
            and "maxLength" not in schema
            and not any(k in schema for k in ("enum", "const")))


def has_token_budgeted_text(schema):
    if isinstance(schema, Mapping):
        if is_token_budgeted_text(schema) or is_token_budgeted_array(schema):
            return True
        return any(has_token_budgeted_text(child) for child in schema.values())
    if isinstance(schema, Sequence) and not isinstance(schema, (str, bytes, bytearray)):
        return any(has_token_budgeted_text(child) for child in schema)
    return False
