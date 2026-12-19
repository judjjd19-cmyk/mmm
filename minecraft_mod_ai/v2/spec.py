"""Single-source-of-truth schema and deterministic validator for MMM v2."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

ID_PATTERN = r"^[a-z][a-z0-9_]{1,47}$"
MOD_ID_PATTERN = r"^[a-z][a-z0-9_]{2,31}$"
STATE_NAME_PATTERN = r"^[a-z][a-z0-9_]{1,47}$"
RESOURCE_REF_PATTERN = r"^(?:[a-z][a-z0-9_]{1,31}:)?[a-z][a-z0-9_/-]{1,63}$"

_INT_RE = re.compile(r"^-?[0-9]+$")
_LONG_RE = re.compile(r"^-?[0-9]+[lL]?$")
_FLOAT_RE = re.compile(r"^-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$")

SUPPORTED_EVENTS = (
    "END_LEVEL_TICK",
    "END_SERVER_TICK",
    "USE_BLOCK",
    "USE_ITEM_ON",
    "ATTACK_BLOCK",
    "BREAK_BLOCK",
    "SERVER_STARTED",
    "PLAYER_JOIN",
)

SUPPORTED_CODECS = (
    "string",
    "int",
    "long",
    "float",
    "double",
    "boolean",
    "compound_tag",
)

SUPPORTED_STATE_TYPES = ("String", "int", "long", "double", "boolean")


class ModSpecV2Error(ValueError):
    """Raised when a ModSpecV2 document violates schema or cross-reference rules."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("MOD_SPEC_V2_INVALID: " + "; ".join(errors[:8]))


MOD_SPEC_V2_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "schema_version": {"type": "string", "const": "mmm/mod-spec-v2"},
        "mod_id": {"type": "string", "pattern": MOD_ID_PATTERN},
        "display_name": {"type": "string", "minLength": 1, "maxLength": 80},
        "description": {"type": "string", "minLength": 1, "maxLength": 240},
        "items": {
            "type": "array",
            "maxItems": 32,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "display_name": {"type": "string", "minLength": 1, "maxLength": 64},
                    "kind": {"type": "string", "enum": ["generic", "food", "seed"]},
                    "max_stack_size": {"type": "integer", "minimum": 1, "maximum": 64},
                    "nutrition": {"type": "integer", "minimum": 1, "maximum": 20},
                    "saturation": {"type": "number", "minimum": 0.0, "maximum": 2.0},
                    "plants_block": {"type": "string", "pattern": ID_PATTERN},
                    "effect": {"type": "string", "pattern": ID_PATTERN},
                    "effect_duration_ticks": {"type": "integer", "minimum": 20, "maximum": 24000},
                    "effect_amplifier": {"type": "integer", "minimum": 0, "maximum": 4},
                },
                "required": ["id", "display_name", "kind"],
                "additionalProperties": False,
            },
        },
        "blocks": {
            "type": "array",
            "maxItems": 24,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "display_name": {"type": "string", "minLength": 1, "maxLength": 64},
                    "kind": {"type": "string", "enum": ["block", "crop", "station"]},
                    "hardness": {"type": "number", "minimum": 0.0, "maximum": 50.0},
                    "has_block_entity": {"type": "boolean"},
                    "drop_item": {"type": "string", "pattern": ID_PATTERN},
                },
                "required": ["id", "display_name", "kind"],
                "additionalProperties": False,
            },
        },
        "data_components": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "codec": {"type": "string", "enum": list(SUPPORTED_CODECS)},
                },
                "required": ["id", "codec"],
                "additionalProperties": False,
            },
        },
        "status_effects": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "display_name": {"type": "string", "minLength": 1, "maxLength": 64},
                    "category": {"type": "string", "enum": ["BENEFICIAL", "HARMFUL", "NEUTRAL"]},
                    "color": {"type": "integer", "minimum": 0, "maximum": 16777215},
                },
                "required": ["id", "display_name", "category", "color"],
                "additionalProperties": False,
            },
        },
        "recipes": {
            "type": "array",
            "maxItems": 24,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "type": {"type": "string", "enum": ["shapeless", "shaped"]},
                    "ingredients": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 9,
                        "items": {"type": "string", "pattern": RESOURCE_REF_PATTERN},
                    },
                    "pattern": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "items": {"type": "string", "minLength": 1, "maxLength": 3},
                    },
                    "key": {
                        "type": "object",
                        "additionalProperties": {"type": "string", "pattern": RESOURCE_REF_PATTERN},
                    },
                    "result": {"type": "string", "pattern": RESOURCE_REF_PATTERN},
                    "count": {"type": "integer", "minimum": 1, "maximum": 64},
                },
                "required": ["id", "type", "result", "count"],
                "additionalProperties": False,
            },
        },
        "world_state": {
            "type": "array",
            "maxItems": 16,
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "pattern": STATE_NAME_PATTERN},
                    "java_type": {"type": "string", "enum": list(SUPPORTED_STATE_TYPES)},
                    "default_literal": {"type": "string", "minLength": 1, "maxLength": 64},
                },
                "required": ["name", "java_type", "default_literal"],
                "additionalProperties": False,
            },
        },
        "hooks": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": ID_PATTERN},
                    "event": {"type": "string", "enum": list(SUPPORTED_EVENTS)},
                    "target_block": {"type": "string", "pattern": RESOURCE_REF_PATTERN},
                    "target_item": {"type": "string", "pattern": RESOURCE_REF_PATTERN},
                    "reads_state": {
                        "type": "array",
                        "items": {"type": "string", "pattern": STATE_NAME_PATTERN},
                    },
                    "writes_state": {
                        "type": "array",
                        "items": {"type": "string", "pattern": STATE_NAME_PATTERN},
                    },
                    "spec": {"type": "string", "minLength": 8, "maxLength": 600},
                },
                "required": ["id", "event", "reads_state", "writes_state", "spec"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "schema_version",
        "mod_id",
        "display_name",
        "description",
        "items",
        "blocks",
        "data_components",
        "status_effects",
        "recipes",
        "world_state",
        "hooks",
    ],
    "additionalProperties": False,
}

_VALIDATOR = Draft202012Validator(MOD_SPEC_V2_SCHEMA)


def _check_unique(rows: list[dict[str, Any]], key: str, label: str, errors: list[str]) -> set[str]:
    seen: set[str] = set()
    for row in rows:
        value = str(row[key])
        if value in seen:
            errors.append(f"duplicate {label} {key}: {value}")
        seen.add(value)
    return seen


def _is_known_ref(ref: str, mod_ids: set[str], mod_id: str) -> bool:
    if ":" not in ref:
        return ref in mod_ids
    ns, path = ref.split(":", 1)
    if ns == "minecraft":
        return bool(path)
    return ns == mod_id and path in mod_ids


def _validate_literal(java_type: str, literal: str) -> bool:
    text = literal.strip()
    if java_type == "boolean":
        return text in {"true", "false"}
    if java_type == "int":
        return bool(_INT_RE.fullmatch(text))
    if java_type == "long":
        return bool(_LONG_RE.fullmatch(text))
    if java_type == "double":
        return bool(_FLOAT_RE.fullmatch(text))
    if java_type == "String":
        return len(text) >= 2 and text[0] == '"' and text[-1] == '"' and "\n" not in text
    return False


def _check_items_and_blocks(
    spec: Mapping[str, Any],
    item_ids: set[str],
    block_ids: set[str],
    effect_ids: set[str],
    errors: list[str],
) -> None:
    for dup in sorted(item_ids & block_ids):
        errors.append(f"id cannot appear in both items and blocks (blocks auto-register a BlockItem): {dup}")
    for item in spec["items"]:
        plants = item.get("plants_block")
        if plants and plants not in block_ids:
            errors.append(f"item {item['id']} references unknown plants_block: {plants}")
        effect = item.get("effect")
        if effect and effect not in effect_ids:
            errors.append(f"item {item['id']} references unknown effect: {effect}")
    for block in spec["blocks"]:
        drop = block.get("drop_item")
        if drop and drop not in item_ids and drop not in block_ids:
            errors.append(f"block {block['id']} references unknown drop_item: {drop}")


def _check_shaped_recipe(
    recipe: Mapping[str, Any],
    all_item_refs: set[str],
    mod_id: str,
    errors: list[str],
) -> None:
    rid = recipe["id"]
    pattern = recipe.get("pattern") or []
    key_map = recipe.get("key") or {}
    if not pattern or not key_map:
        errors.append(f"shaped recipe {rid} requires both pattern and key")
        return
    if len({len(row) for row in pattern}) != 1:
        errors.append(f"shaped recipe {rid} pattern rows must have equal length")
    symbols = {ch for row in pattern for ch in row if ch != " "}
    missing = sorted(symbols - set(key_map))
    if missing:
        errors.append(f"shaped recipe {rid} missing key entries for: {','.join(missing)}")
    for sym, target in key_map.items():
        if len(sym) != 1 or sym == " ":
            errors.append(f"shaped recipe {rid} invalid key symbol: {sym!r}")
        if not _is_known_ref(target, all_item_refs, mod_id):
            errors.append(f"shaped recipe {rid} key {sym} references unknown item: {target}")


def _check_recipes(
    spec: Mapping[str, Any],
    all_item_refs: set[str],
    errors: list[str],
) -> None:
    mod_id = spec["mod_id"]
    for recipe in spec["recipes"]:
        rid = recipe["id"]
        if not _is_known_ref(recipe["result"], all_item_refs, mod_id):
            errors.append(f"recipe {rid} references unknown result: {recipe['result']}")
        if recipe["type"] == "shapeless":
            ings = recipe.get("ingredients") or []
            if not ings:
                errors.append(f"shapeless recipe {rid} requires non-empty ingredients")
            for ing in ings:
                if not _is_known_ref(ing, all_item_refs, mod_id):
                    errors.append(f"recipe {rid} references unknown ingredient: {ing}")
        else:
            _check_shaped_recipe(recipe, all_item_refs, mod_id, errors)


def _check_state_and_hooks(
    spec: Mapping[str, Any],
    item_ids: set[str],
    block_ids: set[str],
    state_names: set[str],
    errors: list[str],
) -> None:
    mod_id = spec["mod_id"]
    for entry in spec["world_state"]:
        if not _validate_literal(entry["java_type"], entry["default_literal"]):
            errors.append(
                f"world_state {entry['name']} default_literal {entry['default_literal']!r} "
                f"does not match java_type {entry['java_type']}"
            )
    for hook in spec["hooks"]:
        hid = hook["id"]
        tb = hook.get("target_block")
        if tb and not _is_known_ref(tb, block_ids, mod_id):
            errors.append(f"hook {hid} references unknown target_block: {tb}")
        ti = hook.get("target_item")
        if ti and not _is_known_ref(ti, item_ids | block_ids, mod_id):
            errors.append(f"hook {hid} references unknown target_item: {ti}")
        for name in (*hook["reads_state"], *hook["writes_state"]):
            if name not in state_names:
                errors.append(f"hook {hid} references undeclared world_state: {name}")


def validate_mod_spec_v2(raw: Any) -> dict[str, Any]:
    """Validate schema and deterministic cross-references; fail closed on errors."""
    if not isinstance(raw, Mapping):
        raise ModSpecV2Error(["spec root must be a JSON object"])
    schema_errors = [
        f"{'.'.join(str(p) for p in err.path) or '<root>'}: {err.message}"
        for err in sorted(_VALIDATOR.iter_errors(raw), key=lambda e: list(e.path))
    ]
    if schema_errors:
        raise ModSpecV2Error(schema_errors)

    spec = dict(raw)
    errors: list[str] = []
    item_ids = _check_unique(spec["items"], "id", "item", errors)
    block_ids = _check_unique(spec["blocks"], "id", "block", errors)
    _check_unique(spec["data_components"], "id", "data_component", errors)
    effect_ids = _check_unique(spec["status_effects"], "id", "status_effect", errors)
    _check_unique(spec["recipes"], "id", "recipe", errors)
    state_names = _check_unique(spec["world_state"], "name", "world_state", errors)
    _check_unique(spec["hooks"], "id", "hook", errors)

    _check_items_and_blocks(spec, item_ids, block_ids, effect_ids, errors)
    _check_recipes(spec, item_ids | block_ids, errors)
    _check_state_and_hooks(spec, item_ids, block_ids, state_names, errors)
    if errors:
        raise ModSpecV2Error(errors)
    return spec
