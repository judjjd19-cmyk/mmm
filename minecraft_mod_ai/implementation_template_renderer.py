from __future__ import annotations

"""Deterministic host-side template renderer for Java, JSON, and resource molds."""

import json
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from .template_contract_validation import PLACEHOLDER, validate_template_contract
from .version_template_context import resolved_template_values


class TemplateRenderError(ValueError):
    pass


_PLACEHOLDER_PATTERN = PLACEHOLDER


def _substitute_string(template_str: str, values: Mapping[str, Any]) -> str:
    def replacer(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            raise TemplateRenderError(
                f"RENDER_MISSING_VALUE: Required placeholder '{{{{{key}}}}}' is missing from values"
            )
        return str(values[key])

    return _PLACEHOLDER_PATTERN.sub(replacer, template_str)


def _substitute_json_data(data: Any, values: Mapping[str, Any]) -> Any:
    if isinstance(data, str):
        match = _PLACEHOLDER_PATTERN.fullmatch(data)
        if match and match.group(1) in values:
            return deepcopy(values[match.group(1)])
        return _substitute_string(data, values)
    if isinstance(data, Mapping):
        return {
            _substitute_string(str(k), values): _substitute_json_data(v, values)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_substitute_json_data(item, values) for item in data]
    return data


_LOOT_TEMPLATES = frozenset({"fabric/loot/block_drop", "fabric/loot/entity_drop"})


def loot_items_for_render(values: Mapping[str, Any]) -> tuple[str, ...]:
    """Read the host-owned, complete target set. Old single-drop jobs still work."""
    items = values.get("drop_items", [values.get("drop_item")])
    if (
        not isinstance(items, (list, tuple)) or not items
        or any(not isinstance(item, str) or not re.fullmatch(r"[a-z0-9_.-]+", item)
               for item in items)
        or len(items) != len(set(items))
        or values.get("drop_item") != items[0]
    ):
        raise TemplateRenderError("RENDER_LOOT_ITEMS_INVALID")
    return tuple(items)


def _render_loot_table(body: Mapping[str, Any], values: Mapping[str, Any]) -> dict:
    """Compose one independent pool set per item from the admitted single-drop mold.

    One pool with several entries and rolls=1 would choose just one item.
    Reusing the exact mold for every item keeps the block explosion conditions
    and the entity/block table distinction, without a second template authority.
    """
    table = None
    for item in loot_items_for_render(values):
        part = _substitute_json_data(body, {**values, "drop_item": item})
        pools = part.pop("pools", None)
        if not isinstance(pools, list) or not pools:
            raise TemplateRenderError("RENDER_LOOT_TEMPLATE_POOLS_INVALID")
        if table is None:
            table = {**part, "pools": []}
        elif part != {key: value for key, value in table.items() if key != "pools"}:
            raise TemplateRenderError("RENDER_LOOT_TEMPLATE_METADATA_CONFLICT")
        table["pools"].extend(pools)
    return table


def render_template(template: Mapping[str, Any], values: Mapping[str, Any]) -> str:
    validate_template_contract(template)
    has_resolved_context = "resolved_version_context" in values
    render_values = resolved_template_values(values)
    if "inputs" in template:
        contracts = template["inputs"]
        schema = {
            "type": "object",
            "properties": {
                name: {key: value for key, value in spec.items() if key != "required"}
                for name, spec in contracts.items()
            },
            "required": [name for name, spec in contracts.items() if spec.get("required") is True],
            "additionalProperties": False,
        }
        if has_resolved_context:
            # A resolved execution context intentionally carries immutable HOST facts and
            # unrelated project metadata.  Validate only the inputs this leaf declares;
            # required version inputs may be satisfied by HOST injection above.
            contract_values = {
                name: render_values[name]
                for name in contracts
                if name in render_values
            }
        else:
            # Direct renderer calls remain fail-closed: undeclared caller values are not
            # execution metadata and must still be rejected as accidental/invented input.
            contract_values = dict(values)
        try:
            Draft202012Validator(schema).validate(contract_values)
        except Exception as exc:
            raise TemplateRenderError(f"RENDER_INPUT_CONTRACT: {exc}") from exc
    render_spec = template.get("render")
    if render_spec is None:
        raise TemplateRenderError(
            f"RENDER_NO_SPEC: Template {template.get('id', '<unknown>')} declares no 'render' section"
        )
    if isinstance(render_spec, str):
        return _substitute_string(render_spec, render_values)
    if not isinstance(render_spec, Mapping):
        raise TemplateRenderError(
            "RENDER_INVALID_SPEC: 'render' section must be a string or mapping"
        )

    language = str(render_spec.get("language", "text")).lower()
    body = render_spec.get("body")
    if body is None:
        raise TemplateRenderError("RENDER_NO_BODY: 'render' section must declare 'body'")

    if language == "json":
        if isinstance(body, (Mapping, list)):
            if (template.get("id") in _LOOT_TEMPLATES
                    and "drop_items" in render_values):
                if not isinstance(body, Mapping):
                    raise TemplateRenderError("RENDER_LOOT_TEMPLATE_BODY_INVALID")
                substituted = _render_loot_table(body, render_values)
            else:
                substituted = _substitute_json_data(body, render_values)
            return json.dumps(
                substituted, indent=2, sort_keys=True, ensure_ascii=False
            ) + "\n"
        if isinstance(body, str):
            rendered_str = _substitute_string(body, render_values)
            try:
                parsed = json.loads(rendered_str)
            except Exception as exc:
                raise TemplateRenderError(
                    f"RENDER_INVALID_JSON: Rendered JSON is invalid: {exc}"
                ) from exc
            return json.dumps(parsed, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        raise TemplateRenderError(
            "RENDER_INVALID_JSON_BODY: JSON body must be mapping, list, or string"
        )

    if isinstance(body, str):
        return _substitute_string(body, render_values)
    raise TemplateRenderError(
        f"RENDER_UNSUPPORTED_LANGUAGE: Language {language!r} is not supported"
    )
