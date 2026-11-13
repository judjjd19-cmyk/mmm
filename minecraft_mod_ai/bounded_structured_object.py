"""Host-owned fixed-object paging for structured model outputs.

Split only at whole top-level fields. Do not weaken or truncate a field's
schema, fabricate absent values, or assume a model's token budget can exceed
the proven atomic JSON bound. Reassembly preserves all original constraints.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator


def bounded_object_pages(schema: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    """Make deterministic schema-valid pages under the host atomic bound."""
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling

    if (
        schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
        or not isinstance(schema.get("properties"), Mapping)
    ):
        raise ValueError("BOUNDED_OBJECT_FIXED_CLOSED_SCHEMA_REQUIRED")
    properties = schema["properties"]
    required = schema.get("required")
    if (
        not properties
        or not isinstance(required, list)
        or set(required) != set(properties)
        or len(required) != len(properties)
    ):
        raise ValueError("BOUNDED_OBJECT_ALL_FIELDS_REQUIRED")

    def make_page(names: Sequence[str]) -> dict[str, Any]:
        page = dict(schema)
        page["properties"] = {key: properties[key] for key in names}
        page["required"] = list(names)
        return page

    pages: list[dict[str, Any]] = []
    pending: list[str] = []
    for field in properties:
        proposal = [*pending, field]
        try:
            effective_structured_output_token_ceiling(make_page(proposal))
        except ValueError as exc:
            if "structured schema exceeds the global atomic output bound" not in str(exc):
                raise
            if not pending:
                raise ValueError(
                    "BOUNDED_OBJECT_ATOMIC_FIELD_EXCEEDS_LIMIT: " + field
                ) from exc
            pages.append(make_page(pending))
            pending = [field]
            try:
                effective_structured_output_token_ceiling(make_page(pending))
            except ValueError as single_exc:
                raise ValueError(
                    "BOUNDED_OBJECT_ATOMIC_FIELD_EXCEEDS_LIMIT: " + field
                ) from single_exc
        else:
            pending = proposal
    if pending:
        pages.append(make_page(pending))
    if [name for page in pages for name in page["properties"]] != list(properties):
        raise ValueError("BOUNDED_OBJECT_PAGE_COVERAGE_DRIFT")
    return tuple(pages)


def generate_bounded_fixed_object(
    router: Any,
    role: str,
    messages: Sequence[Mapping[str, str]],
    *,
    response_schema: Mapping[str, Any],
    description: str,
) -> dict[str, Any]:
    """Generate/validate all fixed fields, never skipping or silently clipping.

    Prior accepted values are forwarded as data for coherence, not as a new
    user requirement. Each call is a JSON-schema-constrained atomic page.
    """
    from .fixed_template_generation import generate_fixed_template_value
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling

    pages = bounded_object_pages(response_schema)
    accepted: dict[str, Any] = {}
    for index, page in enumerate(pages):
        page_messages = list(messages)
        if accepted:
            page_messages.insert(len(page_messages) - 1, {
                "role": "user",
                "content": (
                    "Previously accepted fixed fields are immutable context, "
                    "not new requirements. Emit only the next schema fields.\n"
                    + json.dumps(accepted, ensure_ascii=False, sort_keys=True)
                ),
            })
        reply = generate_fixed_template_value(
            router, role, tuple(page_messages),
            response_schema=page,
            enable_tools=False,
            description=f"{description} [fields {index + 1}/{len(pages)}]",
            output_token_ceiling=effective_structured_output_token_ceiling(page),
        )
        if not isinstance(reply, Mapping):
            raise ValueError("BOUNDED_OBJECT_RESPONSE_MAPPING_REQUIRED")
        # Never discard unexpected model fields. Even when required keys exist,
        # an extra key may carry user-requested semantics that were incorrectly
        # assigned to an unsupported location. Validate the WHOLE model reply
        # before merging it into accepted immutable pages.
        Draft202012Validator(page).validate(dict(reply))
        if set(reply) & set(accepted):
            raise ValueError("BOUNDED_OBJECT_DUPLICATE_FIELD")
        accepted.update(reply)
    Draft202012Validator(response_schema).validate(accepted)
    return accepted
