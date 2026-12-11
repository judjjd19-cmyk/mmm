"""Transport decisions for closed Java declaration schemas."""
from collections.abc import Mapping

from .llama_finish_reason_contract import (
    CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_kind,
)


def deterministic_page(properties):
    """Resolve closed schema values without a model round trip."""
    if len(properties) != 1:
        return None
    key, field = next(iter(properties.items()))
    if not isinstance(field, Mapping):
        return None
    if "const" in field:
        return {key: field["const"]}
    options = field.get("enum")
    if isinstance(options, list) and len(options) == 1:
        return {key: options[0]}
    if field.get("type") == "array" and field.get("maxItems") == field.get("minItems", 0) == 0:
        return {key: []}
    return None


def accepts_whole_page(properties):
    return len(properties) > 1 or any(
        isinstance(field, Mapping) and field.get("type") in {"object", "array"}
        for field in properties.values()
    )


def parse_whole_page(request, router, messages, name, schema):
    """Use legacy paging only on a positively identified transport boundary."""
    try:
        return request(router, messages, name=name, schema=schema, page_structure=False)
    except Exception as exc:
        if completion_boundary_kind(exc) not in {CONTEXT_PRESSURE, OUTPUT_EXHAUSTED}:
            raise
        return None
