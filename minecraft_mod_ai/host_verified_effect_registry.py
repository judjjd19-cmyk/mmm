"""Materialize status-effect identity using the target registry ABI.

This leaf creates a concrete MobEffect. Applying it, changing attributes,
tick logic and UI remain separate source-owned obligations, never implied by
a successful registry write. No prompt-dependent branch or canned effect.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .content_design_contract import content_property_value_constraints
from .host_verified_registry_value import (
    _class, _field, verified_subclass_constructor, registry_value_expression,
)

_LEAF = "minecraft/effect/registry"
_EFFECT = "net.minecraft.world.effect.MobEffect"
_CATEGORY = "net.minecraft.world.effect.MobEffectCategory"
_JAVA_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_PATH = re.compile(r"[a-z0-9_./-]+")
_COLOR = re.compile(r"#?[0-9A-Fa-f]{6}")


def _properties(router, config, source, categories):
    """Repair only obsolete lexical/type bindings; do not invent gameplay."""
    category = config.get("category")
    beneficial = config.get("beneficial")
    if isinstance(beneficial, str) and beneficial in ("true", "false"):
        beneficial = beneficial == "true"
    if type(beneficial) is not bool:
        beneficial = None
    known_categories = content_property_value_constraints("status_effect", "category")["enum"]
    if category in known_categories and category not in categories:
        # An absent target API is not permission to change accepted semantics.
        raise ValueError("HOST_EFFECT_CATEGORY_ABI_UNVERIFIED: " + category)
    if category not in categories:
        # A previously accepted explicit true has exactly one category.
        # It disambiguates legacy cross-kind category values without inference.
        if beneficial is True and "beneficial" in categories:
            category = "beneficial"
        else:
            options = [name for name in categories
                       if beneficial is None or (name == "beneficial") == beneficial]
            if not options:
                raise ValueError("HOST_EFFECT_CATEGORY_UNRESOLVED")
            if beneficial is not None and set(options) == {"beneficial"}:
                category = "beneficial"
            else:
                from .fixed_template_generation import generate_fixed_template_value
                category = generate_fixed_template_value(
                    router, "planner", (
                        {"role": "system", "content": (
                            "Resolve the category of the already approved status effect "
                            "from its source obligations and properties. Select only a "
                            "verified category, or unresolved if the evidence conflicts. "
                            "Do not invent a mechanic, identity or numeric property.")},
                        {"role": "user", "content": json.dumps(
                            {"source": source, "properties": config}, ensure_ascii=False)},
                    ), response_schema={"type": "string", "enum": [*options, "unresolved"]},
                    enable_tools=False, description="Bind the effect category to the target ABI.",
                )
                if category not in options:
                    raise ValueError("HOST_EFFECT_CATEGORY_UNRESOLVED")
    if beneficial is not None and (category == "beneficial") != beneficial:
        raise ValueError("HOST_EFFECT_CATEGORY_CONFLICT")
    color = config.get("color")
    if not isinstance(color, str) or not _COLOR.fullmatch(color):
        # No arbitrary default for a missing/malformed design property.
        from .fixed_template_generation import generate_fixed_template_value
        color = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Resolve only the RGB color of this approved status effect. "
                    "Use its design evidence, not a default or an unrelated mechanic. "
                    "Return unresolved if it cannot be grounded.")},
                {"role": "user", "content": json.dumps(
                    {"source": source, "properties": config}, ensure_ascii=False)},
            ), response_schema={"type": "string", "minLength": 7, "maxLength": 10,
                                "pattern": r"^(?:#[0-9A-Fa-f]{6}|unresolved)$"},
            enable_tools=False, description="Resolve the typed effect color.",
        )
    if not isinstance(color, str) or not _COLOR.fullmatch(color):
        raise ValueError("HOST_EFFECT_COLOR_UNRESOLVED")
    return category, color.removeprefix("#").upper()


def verified_effect_registry_source(router, spec, contract, symbols, *,
                                    package, name, behaviors=()):
    if contract.get("canonical_leaf") != _LEAF:
        return None
    bindings = spec.get("bindings") or {}
    if not str(bindings.get("minecraft_version") or "").startswith("26."):
        return None
    if (behaviors or any(bindings.get(key) for key in (
            "request_feature_entrypoint", "source_platform_records_json",
            "source_behavior_completion_exports_json", "source_completion_bridge_exports_json"))):
        raise ValueError("HOST_EFFECT_REGISTRY_OWNERSHIP_CONFLICT")
    if str(spec.get("side") or "").upper() != "COMMON":
        raise ValueError("HOST_EFFECT_COMMON_SIDE_REQUIRED")
    if not package or any(not _JAVA_NAME.fullmatch(p) for p in package.split(".")) or not _JAVA_NAME.fullmatch(name):
        raise ValueError("HOST_EFFECT_JAVA_IDENTITY_INVALID")
    identity = contract.get("bindings") or {}
    mod_id, path = identity.get("mod_id"), identity.get("registry_path")
    if (not isinstance(mod_id, str) or not _NAMESPACE.fullmatch(mod_id)
            or not isinstance(path, str) or not _PATH.fullmatch(path)
            or identity.get("fact_type", bindings.get("fact_type")) != "STATUS_EFFECT"
            or bindings.get("mod_id", mod_id) != mod_id
            or bindings.get("registry_path", path) != path
            or (contract.get("identifiers") or {}).get("effect_identity") != mod_id + ":" + path):
        raise ValueError("HOST_EFFECT_REGISTRY_IDENTITY_DRIFT")
    config = json.loads(bindings.get("module_config_json") or "{}")
    if not isinstance(config, Mapping):
        raise ValueError("HOST_EFFECT_CONFIG_INVALID")
    if (_class(symbols, _CATEGORY) is None
            or verified_subclass_constructor(symbols, _EFFECT, (_CATEGORY, "int")) is None):
        raise ValueError("HOST_EFFECT_CONSTRUCTOR_ABI_UNVERIFIED")
    categories = [
        value for value in content_property_value_constraints("status_effect", "category")["enum"]
        if _field(symbols, _CATEGORY, value.upper(), _CATEGORY)
    ]
    if not categories:
        raise ValueError("HOST_EFFECT_CATEGORY_ABI_UNVERIFIED")
    category, color = _properties(router, config,
        bindings.get("source_requirement") or spec.get("requirement", ""), categories)
    value_type = "RegisteredEffect" if name != "RegisteredEffect" else "RegisteredEffectValue"
    factory = f"new {value_type}({_CATEGORY}.{category.upper()}, 0x{color})"
    registration = registry_value_expression(
        symbols, registry_field="MOB_EFFECT", mod_id=mod_id, path=path,
        factory=factory, error_prefix="HOST_EFFECT")
    return (
        f"package {package};\n\n"
        f"public final class {name} {{\n"
        f"    private {name}() {{}}\n"
        f"    private static final class {value_type} extends {_EFFECT} {{\n"
        f"        private {value_type}({_CATEGORY} category, int color) {{\n"
        "            super(category, color);\n"
        "        }\n"
        "    }\n"
        f"    public static final {_EFFECT} EFFECT =\n"
        f"        {registration};\n"
        "    public static void register() {\n"
        "        java.util.Objects.requireNonNull(EFFECT);\n"
        "    }\n"
        "}\n"
    )
