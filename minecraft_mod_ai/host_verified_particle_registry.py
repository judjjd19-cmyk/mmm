"""Host-owned simple particle registration using the exact target classpath.

A particle registry leaf publishes a type identity, not a client renderer, an
animation, or gameplay. Keep those obligations with the feature owner.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

_REGISTRY = "net.minecraft.core.Registry"
_BUILTIN = "net.minecraft.core.registries.BuiltInRegistries"
_IDENTIFIER = "net.minecraft.resources.Identifier"
_FACTORY = "net.fabricmc.fabric.api.particle.v1.FabricParticleTypes"
_SIMPLE = "net.minecraft.core.particles.SimpleParticleType"
_PARTICLE = "net.minecraft.core.particles.ParticleType"
_STRING = "java.lang.String"
_OBJECT = "java.lang.Object"
_JAVA_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_MOD_ID = re.compile(r"[a-z0-9_.-]+")
_PATH = re.compile(r"[a-z0-9_./-]+")


def _descriptor(type_name):
    if type_name == "boolean":
        return "Z"
    return "L" + type_name.replace(".", "/") + ";"


def _target_record(symbols, key, *, owner, kind, name, visibility=1):
    row = symbols.get(key)
    if not isinstance(row, Mapping):
        return None
    if (row.get("owner") != owner or row.get("kind") != kind
            or row.get("name") != name
            or row.get("provenance") == "construction_plan"
            or not row.get("source_hash") or not row.get("source_path")
            or row.get("namespace") != "OFFICIAL"
            or str(row.get("side") or "").upper() not in {"COMMON", "BOTH"}
            or not int(row.get("access") or 0) & visibility):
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


def _limiter(config):
    """Only explicit booleans can request a limiter override.

    Older planner pages could place arbitrary text (including durations) in
    this engine-only slot. Do not interpret them as truthy; preserve the
    original requirement and use the native factory's normal limiter policy.
    New planner schemas constrain the field to true/false.
    """
    raw = config.get("override_limiter")
    if isinstance(raw, bool):
        return raw
    if raw in ("true", "false"):
        return raw == "true"
    if raw is not None:
        print("HOST_PARTICLE_LIMITER_POLICY: invalid legacy engine flag; "
              "using normal particle limiter, original requirement retained",
              flush=True)
    return None


def verified_particle_registry_source(
    spec: Mapping, contract: Mapping, symbols: Mapping, *,
    package: str, name: str, behaviors=(),
) -> str | None:
    if contract.get("canonical_leaf") != "minecraft/particle/registry":
        return None
    bindings = spec.get("bindings") or {}
    if (not str(bindings.get("minecraft_version") or
                (contract.get("bindings") or {}).get("minecraft_version") or "").startswith("26.")
            or behaviors or any(bindings.get(key) for key in (
                "request_feature_entrypoint", "source_platform_records_json",
                "source_behavior_completion_exports_json",
                "source_completion_bridge_exports_json"))):
        return None
    if str(spec.get("side") or "").upper() != "COMMON":
        raise ValueError("HOST_PARTICLE_COMMON_SIDE_REQUIRED")
    if not package or any(not _JAVA_NAME.fullmatch(p) for p in package.split(".")) or not _JAVA_NAME.fullmatch(name):
        raise ValueError("HOST_PARTICLE_JAVA_IDENTITY_INVALID")
    identity = contract.get("bindings") or {}
    mod_id, path = identity.get("mod_id"), identity.get("registry_path")
    if (not isinstance(mod_id, str) or not _MOD_ID.fullmatch(mod_id)
            or not isinstance(path, str) or not _PATH.fullmatch(path)):
        raise ValueError("HOST_PARTICLE_REGISTRY_IDENTITY_INVALID")
    if bindings.get("mod_id", mod_id) != mod_id or bindings.get("registry_path", path) != path:
        raise ValueError("HOST_PARTICLE_REGISTRY_IDENTITY_DRIFT")
    bound_id = (contract.get("identifiers") or {}).get("particle_identity")
    if bound_id is not None and bound_id != mod_id + ":" + path:
        raise ValueError("HOST_PARTICLE_REGISTRY_PORT_IDENTITY_DRIFT")
    if identity.get("fact_type", bindings.get("fact_type")) != "PARTICLE_TYPE":
        return None
    try:
        config = json.loads(bindings.get("module_config_json") or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError("HOST_PARTICLE_CONFIG_INVALID") from exc
    if not isinstance(config, dict):
        raise ValueError("HOST_PARTICLE_CONFIG_INVALID")
    # The existing PARTICLE_TYPE contract owns payload-free identity only.
    # Never downgrade an explicitly authored custom options/codec contract.
    if any(config.get(key) or bindings.get(key) for key in (
            "particle_options", "particle_options_type", "option_type",
            "particle_codec", "codec", "stream_codec", "particle_parameters")):
        return None

    for owner in (_REGISTRY, _BUILTIN, _FACTORY, _SIMPLE, _PARTICLE):
        if _class(symbols, owner) is None:
            raise ValueError("HOST_PARTICLE_CLASS_UNVERIFIED: " + owner)
    if _class(symbols, _SIMPLE).get("superclass") != _PARTICLE:
        raise ValueError("HOST_PARTICLE_FACTORY_TYPE_UNVERIFIED")
    if _field(symbols, _BUILTIN, "PARTICLE_TYPE", _REGISTRY) is None:
        raise ValueError("HOST_PARTICLE_REGISTRY_FIELD_UNVERIFIED")
    limiter = _limiter(config)
    if limiter is None and _method(symbols, _FACTORY, "simple", (), _SIMPLE):
        factory = _FACTORY + ".simple()"
    elif _method(symbols, _FACTORY, "simple", ("boolean",), _SIMPLE):
        factory = _FACTORY + ".simple(" + ("true" if limiter is True else "false") + ")"
    else:
        raise ValueError("HOST_PARTICLE_FACTORY_ABI_UNVERIFIED")
    # Different target versions expose different overloads. Select only an
    # exact bytecode member; the String overload is also a real registry ABI.
    if (_class(symbols, _IDENTIFIER)
            and _method(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING), _IDENTIFIER)
            and _method(symbols, _REGISTRY, "register", (_REGISTRY, _IDENTIFIER, _OBJECT), _OBJECT)):
        registry_id = f'{_IDENTIFIER}.fromNamespaceAndPath("{mod_id}", "{path}")'
    elif _method(symbols, _REGISTRY, "register", (_REGISTRY, _STRING, _OBJECT), _OBJECT):
        registry_id = f'"{mod_id}:{path}"'
    else:
        raise ValueError("HOST_PARTICLE_REGISTER_ABI_UNVERIFIED")

    return (
        f"package {package};\n\n"
        f"public final class {name} {{\n"
        f"    private {name}() {{}}\n"
        f"    public static final {_SIMPLE} PARTICLE_TYPE =\n"
        f"        {_REGISTRY}.register({_BUILTIN}.PARTICLE_TYPE,\n"
        f"            {registry_id}, {factory});\n"
        "    public static void register() {\n"
        "        java.util.Objects.requireNonNull(PARTICLE_TYPE);\n"
        "    }\n"
        "}\n"
    )
