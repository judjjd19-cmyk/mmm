"""Shared target ABI and graph identity checks for native registry owners."""
from __future__ import annotations

import json
import re

from .host_verified_particle_registry import _target_record

_REGISTRY = "net.minecraft.core.Registry"
_BUILTIN = "net.minecraft.core.registries.BuiltInRegistries"
_IDENTIFIER = "net.minecraft.resources.Identifier"
_STRING = "java.lang.String"
_OBJECT = "java.lang.Object"
_JAVA_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_PATH = re.compile(r"[a-z0-9_./-]+")


def _member(symbols, owner, name, parameters, returns, *, static=False, constructor=False):
    kind = "CONSTRUCTOR" if constructor else "METHOD"
    prefix = owner + "#" + name + "("
    for key in symbols:
        if not key.startswith(prefix):
            continue
        row = _target_record(symbols, key, owner=owner, kind=kind, name=name)
        if (row is not None and tuple(row.get("parameters", ())) == tuple(parameters)
                and row.get("return_type") in returns and not row.get("throws")
                and bool(int(row.get("access") or 0) & 8) == static):
            return row
    return None


def _registration_config(spec, contract, leaf, fact, behaviors):
    if contract.get("canonical_leaf") != leaf or spec.get("leaf_id", leaf) != leaf:
        return None
    bindings = spec.get("bindings") or {}
    identity = contract.get("bindings") or {}
    if (not str(bindings.get("minecraft_version") or identity.get("minecraft_version") or "").startswith("26.")
            or behaviors or any(bindings.get(key) for key in (
                "request_feature_entrypoint", "source_platform_records_json",
                "source_behavior_completion_exports_json", "source_completion_bridge_exports_json"))):
        return None
    if identity.get("fact_type", bindings.get("fact_type")) != fact or bindings.get("fact_type", fact) != fact:
        return None
    config = json.loads(bindings.get("module_config_json") or "{}")
    if not isinstance(config, dict):
        raise ValueError("HOST_REGISTRATION_CONFIG_INVALID")
    return config


def _registration_identity(spec, contract, package, name, port):
    bindings = spec.get("bindings") or {}
    identity = contract.get("bindings") or {}
    for row in (bindings, identity):
        if row.get("package_name", package) != package or row.get("class_name", name) != name:
            raise ValueError("HOST_REGISTRATION_JAVA_IDENTITY_DRIFT")
    if str(spec.get("side") or "").upper() != "COMMON":
        raise ValueError("HOST_REGISTRATION_COMMON_SIDE_REQUIRED")
    if (not package or any(not _JAVA_NAME.fullmatch(part) for part in package.split("."))
            or not _JAVA_NAME.fullmatch(name)):
        raise ValueError("HOST_REGISTRATION_JAVA_IDENTITY_INVALID")
    return _registry_path(bindings, identity, contract, port)


def _registry_path(bindings, identity, contract, port):
    mod, path = identity.get("mod_id"), identity.get("registry_path")
    if (not isinstance(mod, str) or not _NAMESPACE.fullmatch(mod)
            or not isinstance(path, str) or not _PATH.fullmatch(path)):
        raise ValueError("HOST_REGISTRATION_REGISTRY_IDENTITY_INVALID")
    if bindings.get("mod_id", mod) != mod or bindings.get("registry_path", path) != path:
        raise ValueError("HOST_REGISTRATION_REGISTRY_IDENTITY_DRIFT")
    if (contract.get("identifiers") or {}).get(port) != mod + ":" + path:
        raise ValueError("HOST_REGISTRATION_REGISTRY_PORT_IDENTITY_DRIFT")
    return mod, path
