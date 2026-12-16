"""Register an effect identity on the official 26.x API. Application belongs to its consumer."""
from __future__ import annotations

import re

from .host_registry_contract import (
    _BUILTIN,
    _IDENTIFIER,
    _OBJECT,
    _REGISTRY,
    _STRING,
    _member,
    _registration_config,
    _registration_identity,
)
from .host_verified_particle_registry import _class, _field, _method, _target_record

LEAF = "minecraft/effect/registry"
_EFFECT = "net.minecraft.world.effect.MobEffect"
_CATEGORY = _EFFECT + "Category"
_HOLDER = "net.minecraft.core.Holder"


def _properties(config):
    category = str(config.get("category", "")).upper()
    beneficial = str(config.get("beneficial", "")).lower()
    # Ambient is a display property. It does not determine the effect category.
    if category in ("", "AMBIENT") and beneficial == "true":
        category = "BENEFICIAL"
    if category not in {"BENEFICIAL", "HARMFUL", "NEUTRAL"}:
        return None
    if beneficial and beneficial != str(category == "BENEFICIAL").lower():
        raise ValueError("HOST_EFFECT_CATEGORY_CONFLICT")
    color = str(config.get("color", ""))
    if not re.fullmatch(r"(?:0[xX][0-9a-fA-F]{1,6}|[0-9]{1,8})", color):
        return None
    rgb = int(color, 16 if color.lower().startswith("0x") else 10)
    if rgb > 0xFFFFFF:
        raise ValueError("HOST_EFFECT_COLOR_INVALID")
    return category, rgb


def _verify_effect(symbols, category):
    for owner in (_EFFECT, _CATEGORY, _HOLDER, _REGISTRY, _BUILTIN, _IDENTIFIER):
        if not _class(symbols, owner):
            raise ValueError("HOST_EFFECT_CLASS_UNVERIFIED: " + owner)
    # A subclass may call the protected (category, RGB) constructor.
    key = _EFFECT + "#<init>(L" + _CATEGORY.replace(".", "/") + ";I)V"
    ctor = _target_record(symbols, key, owner=_EFFECT, kind="CONSTRUCTOR", name="<init>", visibility=5)
    if (not ctor or tuple(ctor.get("parameters", ())) != (_CATEGORY, "int")
            or ctor.get("return_type") != "void" or ctor.get("throws") or ctor.get("static")
            or symbols[_EFFECT]["access"] & 16):
        raise ValueError("HOST_EFFECT_CONSTRUCTOR_UNVERIFIED")
    if not (_field(symbols, _CATEGORY, category, _CATEGORY)
            and _field(symbols, _BUILTIN, "MOB_EFFECT", _REGISTRY)
            and _method(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING), _IDENTIFIER)
            and _member(symbols, _REGISTRY, "registerForHolder", (_REGISTRY, _IDENTIFIER, _OBJECT),
                        (_HOLDER + ".Reference",), static=True)):
        raise ValueError("HOST_EFFECT_REGISTRY_ABI_UNVERIFIED")


def verified_effect_registry_source(spec, contract, symbols, *, package, name, behaviors=()):
    config = _registration_config(spec, contract, LEAF, "STATUS_EFFECT", behaviors)
    properties = _properties(config) if config else None
    if properties is None:
        return None
    category, rgb = properties
    mod, path = _registration_identity(spec, contract, package, name, "effect_identity")
    _verify_effect(symbols, category)
    return (
        f"package {package};\n\n"
        f"public final class {name} extends {_EFFECT} {{\n"
        f"    private {name}() {{ super({_CATEGORY}.{category}, 0x{rgb:06X}); }}\n"
        f"    public static final {_HOLDER}<{_EFFECT}> EFFECT =\n"
        f"        {_REGISTRY}.registerForHolder({_BUILTIN}.MOB_EFFECT,\n"
        f'            {_IDENTIFIER}.fromNamespaceAndPath("{mod}", "{path}"), new {name}());\n'
        "    public static void register() { java.util.Objects.requireNonNull(EFFECT); }\n"
        "}\n"
    )
