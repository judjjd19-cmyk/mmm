"""Reusable exact-target ABI and value-registration renderer.

The semantic owner supplies a verified registry slot, a validated identity and
a host-rendered value expression. This module never consumes a user prompt.
Every emitted native symbol must be backed by the inspected target inventory.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_REGISTRY = "net.minecraft.core.Registry"
_BUILTIN = "net.minecraft.core.registries.BuiltInRegistries"
_IDENTIFIER = "net.minecraft.resources.Identifier"
_STRING = "java.lang.String"
_OBJECT = "java.lang.Object"


def _descriptor(type_name):
    primitive = {"boolean": "Z", "byte": "B", "short": "S", "char": "C",
                 "int": "I", "long": "J", "float": "F", "double": "D", "void": "V"}
    if type_name.endswith("[]"):
        return "[" + _descriptor(type_name[:-2])
    return primitive.get(type_name) or "L" + type_name.replace(".", "/") + ";"


def _target_record(symbols, key, *, owner, kind, name, subclass_constructor=False):
    row = symbols.get(key)
    if not isinstance(row, Mapping):
        return None
    if (row.get("owner") != owner or row.get("kind") != kind
            or row.get("name") != name
            or row.get("provenance") == "construction_plan"
            or not row.get("source_hash") or not row.get("source_path")
            or row.get("namespace") != "OFFICIAL"
            or str(row.get("side") or "").upper() not in {"COMMON", "BOTH"}
            or not int(row.get("access") or 0) & (5 if subclass_constructor and kind == "CONSTRUCTOR" else 1)):
        return None
    return row


def _class(symbols, owner):
    return _target_record(symbols, owner, owner=owner, kind="CLASS",
                          name=owner.rsplit(".", 1)[-1])


def _method(symbols, owner, name, parameters, returns):
    descriptor = ("(" + "".join(_descriptor(p) for p in parameters)
                  + ")" + _descriptor(returns))
    row = _target_record(symbols, owner + "#" + name + descriptor,
                         owner=owner, kind="METHOD", name=name)
    if (row is None or not int(row.get("access") or 0) & 8
            or tuple(row.get("parameters", ())) != tuple(parameters)
            or row.get("return_type") != returns or row.get("throws")):
        return None
    return row


def _field(symbols, owner, name, returns):
    row = _target_record(symbols, owner + "#" + name + _descriptor(returns),
                         owner=owner, kind="FIELD", name=name)
    if (row is None or not int(row.get("access") or 0) & 8
            or row.get("return_type") != returns):
        return None
    return row



def verified_subclass_constructor(symbols, owner, parameters):
    """A protected constructor is accessible through the generated subclass."""
    cls = _class(symbols, owner)
    if cls is None or int(cls.get("access") or 0) & 0x0010:
        return None
    key = owner + "#<init>(" + "".join(_descriptor(p) for p in parameters) + ")V"
    row = _target_record(symbols, key, owner=owner, kind="CONSTRUCTOR",
                         name="<init>", subclass_constructor=True)
    if (row is None or int(row.get("access") or 0) & 8
            or tuple(row.get("parameters", ())) != tuple(parameters)
            or row.get("return_type") != "void" or row.get("throws")):
        return None
    return row


def registry_value_expression(symbols, *, registry_field, mod_id, path,
                              factory, error_prefix):
    """Lower a verified concrete value to the target's real registry write."""
    if (not isinstance(mod_id, str) or not re.fullmatch(r"[a-z0-9_.-]+", mod_id)
            or not isinstance(path, str) or not re.fullmatch(r"[a-z0-9_./-]+", path)):
        raise ValueError(error_prefix + "_REGISTRY_IDENTITY_INVALID")
    if _class(symbols, _REGISTRY) is None or _class(symbols, _BUILTIN) is None:
        raise ValueError(error_prefix + "_REGISTRY_CLASS_UNVERIFIED")
    if _field(symbols, _BUILTIN, registry_field, _REGISTRY) is None:
        raise ValueError(error_prefix + "_REGISTRY_FIELD_UNVERIFIED")
    if (_class(symbols, _IDENTIFIER)
            and _method(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING), _IDENTIFIER)
            and _method(symbols, _REGISTRY, "register", (_REGISTRY, _IDENTIFIER, _OBJECT), _OBJECT)):
        registry_id = f'{_IDENTIFIER}.fromNamespaceAndPath("{mod_id}", "{path}")'
    elif _method(symbols, _REGISTRY, "register", (_REGISTRY, _STRING, _OBJECT), _OBJECT):
        registry_id = f'"{mod_id}:{path}"'
    else:
        raise ValueError(error_prefix + "_REGISTER_ABI_UNVERIFIED")
    return (f"{_REGISTRY}.register({_BUILTIN}.{registry_field},\n"
            f"            {registry_id}, {factory})")
