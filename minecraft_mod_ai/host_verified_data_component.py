"""Lower scalar item-data component registrations from verified native ABI.

The graph owns the registry ID; the declared value type owns the codec.
Neither an English display name nor a generated API spelling is a Java
symbol. Composite or custom codecs retain their separate authoring path.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .host_verified_particle_registry import _class, _field, _method
from .host_verified_network_payload import _member

LEAF = "minecraft/component/type"
_COMPONENT = "net.minecraft.core.component.DataComponentType"
_BUILDER = _COMPONENT + ".Builder"
_REGISTRY = "net.minecraft.core.Registry"
_BUILTIN = "net.minecraft.core.registries.BuiltInRegistries"
_IDENTIFIER = "net.minecraft.resources.Identifier"
_CODEC = "com.mojang.serialization.Codec"
_STREAM = "net.minecraft.network.codec.StreamCodec"
_BYTE_CODECS = "net.minecraft.network.codec.ByteBufCodecs"
_STRING = "java.lang.String"
_OBJECT = "java.lang.Object"
_JAVA_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_PATH = re.compile(r"[a-z0-9_./-]+")

# These are native scalar storage families, not feature or prompt names.
# All chosen codec fields must also exist in the inspected target index.
_SCALARS = {
    "string": ("String", "STRING", ("STRING_UTF8",), ("stringcodec.utf8", "string_utf8")),
    "int": ("Integer", "INT", ("VAR_INT", "INT"), ("integer", "varint", "var_int")),
    "long": ("Long", "LONG", ("VAR_LONG", "LONG"), ("varlong", "var_long")),
    "float": ("Float", "FLOAT", ("FLOAT",), ()),
    "double": ("Double", "DOUBLE", ("DOUBLE",), ()),
    "boolean": ("Boolean", "BOOL", ("BOOL",), ("bool",)),
}
_ALIASES = {"integer": "int", "bool": "boolean"}


def _scalar(config):
    raw = config.get("value_type")
    if not isinstance(raw, str):
        return None
    kind = raw.strip().casefold().removeprefix("java.lang.")
    kind = _ALIASES.get(kind, kind)
    scalar = _SCALARS.get(kind)
    if scalar is None:
        return None
    value, persistent, network, legacy = scalar
    # Do not replace an explicitly custom codec/validation policy with a
    # less restrictive primitive merely to produce compilable Java.
    if any(config.get(key) for key in ("custom_codec", "codec_schema", "codec_constraints",
                                       "stream_codec", "network_codec", "value_constraints")):
        return None
    codec = config.get("codec")
    if codec is not None and not isinstance(codec, str):
        return None
    spelling = (codec or "").strip().casefold()
    allowed = {"", kind, value.casefold(), persistent.casefold(),
               "codec." + persistent.casefold(),
               (_CODEC + "." + persistent).casefold(), *legacy}
    if spelling not in allowed:
        return None
    return scalar


def _require_instance(symbols, owner, method, params, returns):
    if not _member(symbols, owner, method, params, (returns,), static=False):
        raise ValueError("HOST_COMPONENT_ABI_UNVERIFIED: " + owner + "#" + method)


def verified_data_component_source(spec: Mapping, contract: Mapping, symbols: Mapping, *,
                                   package: str, name: str, behaviors=()) -> str | None:
    if contract.get("canonical_leaf") != LEAF:
        return None
    bindings = spec.get("bindings") or {}
    identity = contract.get("bindings") or {}
    if (not str(bindings.get("minecraft_version") or identity.get("minecraft_version") or "").startswith("26.")
            or behaviors or any(bindings.get(key) for key in (
                "request_feature_entrypoint", "source_platform_records_json",
                "source_behavior_completion_exports_json", "source_completion_bridge_exports_json"))):
        return None
    if identity.get("fact_type", bindings.get("fact_type")) != "DATA_COMPONENT":
        return None
    config = json.loads(bindings.get("module_config_json") or "{}")
    if not isinstance(config, dict):
        raise ValueError("HOST_COMPONENT_CONFIG_INVALID")
    scalar = _scalar(config)
    if scalar is None:
        return None
    value, persistent, network, _ = scalar
    if str(spec.get("side") or "").upper() != "COMMON":
        raise ValueError("HOST_COMPONENT_COMMON_SIDE_REQUIRED")
    if (not package or any(not _JAVA_NAME.fullmatch(part) for part in package.split("."))
            or not _JAVA_NAME.fullmatch(name)):
        raise ValueError("HOST_COMPONENT_JAVA_IDENTITY_INVALID")
    mod, path = identity.get("mod_id"), identity.get("registry_path")
    if (not isinstance(mod, str) or not _NAMESPACE.fullmatch(mod)
            or not isinstance(path, str) or not _PATH.fullmatch(path)):
        raise ValueError("HOST_COMPONENT_REGISTRY_IDENTITY_INVALID")
    if bindings.get("mod_id", mod) != mod or bindings.get("registry_path", path) != path:
        raise ValueError("HOST_COMPONENT_REGISTRY_IDENTITY_DRIFT")
    if (contract.get("identifiers") or {}).get("component_identity") != mod + ":" + path:
        raise ValueError("HOST_COMPONENT_REGISTRY_PORT_IDENTITY_DRIFT")
    # Validate complete owner, static/instance dispatch, erased parameter and
    # return types, accessibility, target provenance, and side before emitting
    # any source. Full javac still checks the parameterized types.
    for owner in (_COMPONENT, _BUILDER, _REGISTRY, _BUILTIN, _IDENTIFIER,
                  _CODEC, _STREAM, _BYTE_CODECS):
        if _class(symbols, owner) is None:
            raise ValueError("HOST_COMPONENT_CLASS_UNVERIFIED: " + owner)
    if not _member(symbols, _COMPONENT, "builder", (), (_BUILDER,), static=True):
        raise ValueError("HOST_COMPONENT_BUILDER_ABI_UNVERIFIED")
    _require_instance(symbols, _BUILDER, "persistent", (_CODEC,), _BUILDER)
    _require_instance(symbols, _BUILDER, "networkSynchronized", (_STREAM,), _BUILDER)
    _require_instance(symbols, _BUILDER, "build", (), _COMPONENT)
    if _field(symbols, _BUILTIN, "DATA_COMPONENT_TYPE", _REGISTRY) is None:
        raise ValueError("HOST_COMPONENT_REGISTRY_FIELD_UNVERIFIED")
    if _field(symbols, _CODEC, persistent, _CODEC) is None:
        raise ValueError("HOST_COMPONENT_PERSISTENT_CODEC_UNVERIFIED: " + persistent)
    stream = next((key for key in network if _field(symbols, _BYTE_CODECS, key, _STREAM)), None)
    if stream is None:
        raise ValueError("HOST_COMPONENT_NETWORK_CODEC_UNVERIFIED: " + value)
    if (_method(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING), _IDENTIFIER)
            and _method(symbols, _REGISTRY, "register", (_REGISTRY, _IDENTIFIER, _OBJECT), _OBJECT)):
        registry_id = f'{_IDENTIFIER}.fromNamespaceAndPath("{mod}", "{path}")'
    elif _method(symbols, _REGISTRY, "register", (_REGISTRY, _STRING, _OBJECT), _OBJECT):
        registry_id = f'"{mod}:{path}"'
    else:
        raise ValueError("HOST_COMPONENT_REGISTER_ABI_UNVERIFIED")
    return (
        f"package {package};\n\n"
        f"public final class {name} {{\n"
        f"    private {name}() {{}}\n"
        f"    public static final {_COMPONENT}<{value}> DATA_COMPONENT_TYPE =\n"
        f"        {_REGISTRY}.register({_BUILTIN}.DATA_COMPONENT_TYPE,\n"
        f"            {registry_id},\n"
        f"            {_COMPONENT}.<{value}>builder()\n"
        f"                .persistent({_CODEC}.{persistent})\n"
        f"                .networkSynchronized({_BYTE_CODECS}.{stream})\n"
        "                .build());\n"
        "    public static void register() {\n"
        "        java.util.Objects.requireNonNull(DATA_COMPONENT_TYPE);\n"
        "    }\n"
        "}\n"
    )
