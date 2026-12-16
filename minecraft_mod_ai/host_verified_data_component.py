"""Lower typed item-data component registrations from verified native ABI.

The graph owns the registry ID; the declared value type owns the codec.
Neither an English display name nor a generated API spelling is a Java
symbol. Unrecognized codecs retain their separate authoring path.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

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
from .host_verified_particle_registry import _class, _field, _method

LEAF = "minecraft/component/type"
_COMPONENT = "net.minecraft.core.component.DataComponentType"
_BUILDER = _COMPONENT + ".Builder"
_CODEC = "com.mojang.serialization.Codec"
_STREAM = "net.minecraft.network.codec.StreamCodec"
_BYTE_CODECS = "net.minecraft.network.codec.ByteBufCodecs"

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


def _custom_storage(config):
    return any(config.get(key) for key in ("custom_codec", "codec_schema", "codec_constraints",
                                           "stream_codec", "network_codec", "value_constraints"))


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
    if _custom_storage(config):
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


def _component_registry_id(symbols, mod, path):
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
    if (_method(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING), _IDENTIFIER)
            and _method(symbols, _REGISTRY, "register", (_REGISTRY, _IDENTIFIER, _OBJECT), _OBJECT)):
        registry_id = f'{_IDENTIFIER}.fromNamespaceAndPath("{mod}", "{path}")'
    elif _method(symbols, _REGISTRY, "register", (_REGISTRY, _STRING, _OBJECT), _OBJECT):
        registry_id = f'"{mod}:{path}"'
    else:
        raise ValueError("HOST_COMPONENT_REGISTER_ABI_UNVERIFIED")
    return registry_id


def _codec_field(symbols, persistent):
    primitive = "com.mojang.serialization.codecs.PrimitiveCodec"
    if not any(_field(symbols, _CODEC, persistent, owner) for owner in (_CODEC, primitive)):
        raise ValueError("HOST_COMPONENT_PERSISTENT_CODEC_UNVERIFIED: " + persistent)
    return _CODEC + "." + persistent


def _storage(config, bindings, symbols):
    scalar = _scalar(config)
    if scalar is None:
        return _compound_storage(config, bindings, symbols)
    value, persistent, network, _ = scalar
    codec = _codec_field(symbols, persistent)
    stream = next((key for key in network if _field(symbols, _BYTE_CODECS, key, _STREAM)), None)
    if stream is None:
        raise ValueError("HOST_COMPONENT_NETWORK_CODEC_UNVERIFIED: " + value)
    return value, codec, _BYTE_CODECS + "." + stream, ""


def verified_data_component_source(spec: Mapping, contract: Mapping, symbols: Mapping, *,
                                   package: str, name: str, behaviors=()) -> str | None:
    config = _registration_config(spec, contract, LEAF, "DATA_COMPONENT", behaviors)
    if config is None:
        return None
    storage = _storage(config, spec["bindings"], symbols)
    if storage is None:
        return None
    value, codec, stream, declaration = storage
    mod, path = _registration_identity(spec, contract, package, name, "component_identity")
    registry_id = _component_registry_id(symbols, mod, path)
    return (
        f"package {package};\n\n"
        f"public final class {name} {{\n"
        f"    private {name}() {{}}\n"
        f"{declaration}"
        f"    public static final {_COMPONENT}<{value}> DATA_COMPONENT_TYPE =\n"
        f"        {_REGISTRY}.register({_BUILTIN}.DATA_COMPONENT_TYPE,\n"
        f"            {registry_id},\n"
        f"            {_COMPONENT}.<{value}>builder()\n"
        f"                .persistent({codec})\n"
        f"                .networkSynchronized({stream})\n"
        "                .build());\n"
        "    public static void register() {\n"
        "        java.util.Objects.requireNonNull(DATA_COMPONENT_TYPE);\n"
        "    }\n"
        "}\n"
    )


_RECORD = "com.mojang.serialization.codecs.RecordCodecBuilder"
_MAP = "com.mojang.serialization.MapCodec"
_RESULT = "com.mojang.serialization.DataResult"
_FUNCTION = "java.util.function.Function"


def _schema(raw):
    if isinstance(raw, str) and raw.strip().startswith("{"):
        raw = json.loads(raw)
    return raw if isinstance(raw, dict) else {}


def _plain_compound(raw):
    if raw == "compound":
        return True
    value = _schema(raw)
    return value.get("type") == "compound" and not value.keys() - {"type", "int_provider"}


def _compound_fields(config):
    if _custom_storage(config):
        return None
    if not _plain_compound(config.get("value_type")):
        return None
    schema = _schema(config.get("codec"))
    # Editor hints are not codec implementations. Unknown policies and
    # nonempty fallbacks must stay on the custom authoring path.
    if schema.keys() - {"type", "size", "elements", "provider", "fallback_entries",
                        "element_editor_range", "lenient_compound_provider", "nbt_trait"}:
        return None
    fields = schema.get("elements")
    if schema.get("type") != "compound" or not isinstance(fields, list):
        return None
    if (not 1 <= len(fields) <= 16 or schema.get("size", len(fields)) != len(fields)
            or schema.get("fallback_entries")):
        return None
    return fields


def _enum_domain(key, evidence):
    # Uppercase enum constants are not resource locations. Only accept an
    # explicit, unambiguous domain tied to this exact field.
    pattern = rf"\b{re.escape(key)} (?:enum )?field \(([A-Z][A-Z0-9_]*(?:,\s*[A-Z][A-Z0-9_]*)+)\)"
    domains = {frozenset(re.split(r",\s*", row)) for row in re.findall(pattern, evidence)}
    if len(domains) > 1:
        raise ValueError("HOST_COMPONENT_ENUM_DOMAIN_CONFLICT")
    return sorted(next(iter(domains), ()))


def _validated_string(symbols, key, domain):
    _require_instance(symbols, _CODEC, "validate", (_FUNCTION,), _CODEC)
    if not (_method(symbols, _RESULT, "success", (_OBJECT,), _RESULT)
            and _method(symbols, _RESULT, "error", ("java.util.function.Supplier",), _RESULT)):
        raise ValueError("HOST_COMPONENT_VALIDATION_UNVERIFIED")
    values = ", ".join(map(json.dumps, domain))
    codec = _codec_field(symbols, "STRING")
    return (f'{codec}.validate(v -> java.util.Set.of({values}).contains(v) ? '
            f'{_RESULT}.success(v) : {_RESULT}.error(() -> "Invalid {key}"))')


def _field_storage(symbols, key, kind, evidence):
    domain = _enum_domain(key, evidence)
    if domain and kind in ("identifier", "string", "enum"):
        return "String", _validated_string(symbols, key, domain)
    if kind == "identifier" and _field(symbols, _IDENTIFIER, "CODEC", _CODEC):
        return _IDENTIFIER, _IDENTIFIER + ".CODEC"
    scalar = _SCALARS.get(_ALIASES.get(kind, kind))
    if scalar is None or domain:
        return None
    return scalar[0], _codec_field(symbols, scalar[1])


def _record_columns(fields):
    from .java_operation_ir import identifier

    columns = {}
    for field in fields:
        if not isinstance(field, dict) or field.keys() - {"name", "type", "element_type"}:
            return None
        key = identifier(field.get("name"))
        if key in columns or key in {"clone", "finalize", "getClass", "hashCode", "notify",
                                    "notifyAll", "toString", "wait"}:
            raise ValueError("HOST_COMPONENT_RECORD_FIELD_INVALID")
        columns[key] = str(field.get("type"))
    return columns


def _compound_storage(config, bindings, symbols):
    fields = _compound_fields(config)
    if not fields:
        return None
    evidence = str(bindings.get("source_requirement")) + "\n" + str(config.get("implementation_obligations"))
    types = _record_columns(fields)
    if not types:
        return None
    columns = {key: _field_storage(symbols, key, kind, evidence) for key, kind in types.items()}
    if None in columns.values():
        return None
    if not (_class(symbols, _RECORD) and _method(symbols, _RECORD, "create", (_FUNCTION,), _CODEC)
            and _method(symbols, _BYTE_CODECS, "fromCodec", (_CODEC,), _STREAM)):
        raise ValueError("HOST_COMPONENT_RECORD_ABI_UNVERIFIED")
    _require_instance(symbols, _CODEC, "fieldOf", (_STRING,), _MAP)
    _require_instance(symbols, _MAP, "forGetter", (_FUNCTION,), _RECORD)
    params = ", ".join(f"{java} {key}" for key, (java, _) in columns.items())
    getters = ",\n                ".join(
        f'{codec}.fieldOf("{key}").forGetter(Value::{key})' for key, (_, codec) in columns.items())
    declaration = (
        f"    public record Value({params}) {{\n"
        f"        public static final {_CODEC}<Value> CODEC =\n"
        f"            {_RECORD}.create(instance -> instance.group(\n"
        f"                {getters}\n"
        "            ).apply(instance, Value::new));\n"
        "    }\n")
    return "Value", "Value.CODEC", _BYTE_CODECS + ".fromCodec(Value.CODEC)", declaration
