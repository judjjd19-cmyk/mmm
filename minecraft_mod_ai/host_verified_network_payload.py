"""Host-owned Fabric play payload registration, not gameplay implementation.

Internal graph channels use a target-verified structured document. External
layouts keep their ordered fields. Only legacy unbound packets need inference.
The construction pipeline compiles the result against the target classpath.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .host_registry_contract import _member
from .host_verified_particle_registry import _class, _field

_LEAF = "minecraft/network_payload/registration"
_REGISTRY = "net.fabricmc.fabric.api.networking.v1.PayloadTypeRegistry"
_PAYLOAD = "net.minecraft.network.protocol.common.custom.CustomPacketPayload"
_TYPE = _PAYLOAD + ".Type"
_CODEC = "net.minecraft.network.codec.StreamCodec"
_ENCODER = "net.minecraft.network.codec.StreamEncoder"
_DECODER = "net.minecraft.network.codec.StreamDecoder"
_CODECS = "net.minecraft.network.codec.ByteBufCodecs"
_BUFFER = "net.minecraft.network.RegistryFriendlyByteBuf"
_IDENTIFIER = "net.minecraft.resources.Identifier"
_STRING = "java.lang.String"
_OBJECT = "java.lang.Object"
_JAVA_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_PATH = re.compile(r"[a-z0-9_./-]+")

# Each candidate is an actual codec constant and corresponding Java type.
# Only constants present on this target are offered in the field schema.
_FIELD_CODECS = {
    "boolean": ("boolean", _CODECS, ("BOOL",)),
    "int": ("int", _CODECS, ("VAR_INT", "INT")),
    "long": ("long", _CODECS, ("VAR_LONG", "LONG")),
    "float": ("float", _CODECS, ("FLOAT",)),
    "double": ("double", _CODECS, ("DOUBLE",)),
    "string": ("String", _CODECS, ("STRING_UTF8",)),
    "compound_tag": ("net.minecraft.nbt.CompoundTag", _CODECS, ("COMPOUND_TAG",)),
    "block_pos": ("net.minecraft.core.BlockPos", "net.minecraft.core.BlockPos", ("STREAM_CODEC",)),
    "identifier": (_IDENTIFIER, _IDENTIFIER, ("STREAM_CODEC",)),
    "uuid": ("java.util.UUID", "net.minecraft.core.UUIDUtil", ("STREAM_CODEC",)),
}

_DIRECTION = {
    "serverbound": "serverbound", "client_to_server": "serverbound",
    "client-to-server": "serverbound", "c2s": "serverbound",
    "clientbound": "clientbound", "server_to_client": "clientbound",
    "server-to-client": "clientbound", "s2c": "clientbound",
}


def _require_member(symbols, owner, name, parameters, returns, **kwargs):
    if not _member(symbols, owner, name, parameters, returns, **kwargs):
        raise ValueError("HOST_NETWORK_ABI_UNVERIFIED: " + owner + "#" + name)


def _verified_codecs(symbols):
    for owner in (_REGISTRY, _PAYLOAD, _TYPE, _CODEC, _ENCODER, _DECODER,
                  _CODECS, _BUFFER, _IDENTIFIER):
        if _class(symbols, owner) is None:
            raise ValueError("HOST_NETWORK_CLASS_UNVERIFIED: " + owner)
    _require_member(symbols, _IDENTIFIER, "fromNamespaceAndPath", (_STRING, _STRING),
                    (_IDENTIFIER,), static=True)
    _require_member(symbols, _TYPE, "<init>", (_IDENTIFIER,), ("void",), constructor=True)
    _require_member(symbols, _PAYLOAD, "type", (), (_TYPE,))
    _require_member(symbols, _CODEC, "of", (_ENCODER, _DECODER), (_CODEC,), static=True)
    _require_member(symbols, _ENCODER, "encode", (_OBJECT, _OBJECT), ("void",))
    _require_member(symbols, _DECODER, "decode", (_OBJECT,), (_OBJECT,))
    _require_member(symbols, _REGISTRY, "register", (_TYPE, _CODEC),
                    ("void", _PAYLOAD + ".TypeAndCodec"))
    result = {}
    for kind, (java_type, owner, constants) in _FIELD_CODECS.items():
        if not _class(symbols, owner):
            continue
        if "." in java_type and not _class(symbols, java_type):
            continue
        for constant in constants:
            if _field(symbols, owner, constant, _CODEC):
                result[kind] = (java_type, owner + "." + constant)
                break
    if not result:
        raise ValueError("HOST_NETWORK_FIELD_CODECS_UNVERIFIED")
    return result


def _direction(config):
    raw = config.get("direction")
    key = raw.strip().casefold() if isinstance(raw, str) else ""
    key = key.replace(" ", "_")
    result = _DIRECTION.get(key)
    if result is None:
        raise ValueError("HOST_NETWORK_DIRECTION_UNRESOLVED: " + repr(raw))
    return result


def declared_direction(obligations):
    """A leading protocol label is a declaration. Do not mine arbitrary prose."""
    directions = set()
    for text in obligations:
        if not isinstance(text, str):
            continue
        words = text.casefold().split()
        for n in (1, 3):
            label = "_".join(words[:n]).rstrip(":,")
            if label in _DIRECTION:
                directions.add(_DIRECTION[label])
                break
    if len(directions) > 1:
        raise ValueError("HOST_NETWORK_DIRECTION_CONFLICT")
    return next(iter(directions), None)


def content_module_config(item, adapter):
    from copy import deepcopy

    config = deepcopy(dict(item["config"]))
    if item["kind"] == "networking" and str(adapter.minecraft_version).startswith("26."):
        return bind_internal_channel(config)
    return config


def bind_internal_channel(config):
    """Seal generated channels before job creation, including saved content graphs.

    An app-owned packet without a prescribed binary layout carries one native
    document. Its keys and repeated values belong to the endpoints. Do not
    invent scalar offsets, use trusted decoders, or rewrite explicit layouts.
    """
    if ("payload_fields" in config or not config.get("channel") or not config.get("packet_name")
            or not config.get("requirement_refs") or not config.get("implementation_obligations")):
        return config
    direction = declared_direction(config["implementation_obligations"]) or _direction(config)
    return {**config, "direction": direction,
            "payload_fields": [{"name": "data", "type": "compound_tag"}]}


def _checked_field_pairs(fields, codecs):
    names = set()
    for field, kind in fields:
        if (not isinstance(field, str) or not _FIELD_NAME.fullmatch(field)
                or field in names or not isinstance(kind, str) or kind not in codecs):
            raise ValueError("HOST_NETWORK_PAYLOAD_FIELD_INVALID: " + repr((field, kind)))
        names.add(field)
    return fields


def _semantic_fields(router, config, source, codecs):
    """Return ordered (wire name, verified type) pairs, not source code.

    Legacy plans specify packet semantics in implementation_obligations but
    may have no structured fields. Bind those exact obligations once with a
    closed schema. Existing explicit field maps never need a model call.
    """
    if "payload_fields" in config:
        raw = config["payload_fields"]
        if isinstance(raw, Mapping):
            fields = list(raw.items())
        elif isinstance(raw, list) and all(isinstance(row, Mapping) and
                set(row) == {"name", "type"} for row in raw):
            fields = [(row["name"], row["type"]) for row in raw]
        else:
            raise ValueError("HOST_NETWORK_PAYLOAD_FIELDS_INVALID")
    else:
        obligations = config.get("implementation_obligations")
        if (not isinstance(obligations, list) or not obligations
                or any(not isinstance(x, str) or not x.strip() for x in obligations)):
            raise ValueError("HOST_NETWORK_PAYLOAD_SOURCE_REQUIRED")
        from jsonschema import Draft202012Validator

        from .fixed_template_generation import generate_fixed_planner_value
        from .model_output_atomicity_contract import (
            effective_structured_output_token_ceiling,
        )
        from .token_budgeted_text import token_budgeted_array
        schema = {
            "type": "object", "additionalProperties": False,
            "required": ["mode", "fields"],
            "properties": {
                "mode": {"type": "string", "enum": ["data", "signal", "unresolved"]},
                "fields": token_budgeted_array({
                    "type": "object", "additionalProperties": False,
                    "required": ["name", "type"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1, "maxLength": 48,
                                 "pattern": "^[a-z][a-z0-9_]{0,47}$"},
                        "type": {"type": "string", "enum": list(codecs)},
                    },
                }),
            },
        }
        # The host's existing token-budgeted array reserves the real decoder
        # budget instead of multiplying a conservative escaped-string bound
        # by an arbitrary fixed field count. Partial JSON cannot be accepted.
        ceiling = effective_structured_output_token_ceiling(schema)
        def validate_contract(value):
            Draft202012Validator(schema).validate(value)
            if (value["mode"] == "unresolved"
                    or (value["mode"] == "data" and not value["fields"])
                    or (value["mode"] == "signal" and value["fields"])):
                raise ValueError("HOST_NETWORK_PAYLOAD_FIELD_CONTRACT_UNRESOLVED")
            _checked_field_pairs(
                [(row["name"], row["type"]) for row in value["fields"]], codecs)

        value = generate_fixed_planner_value(
            router, (
                {"role": "system", "content": (
                    "Bind the data contract of this one already approved packet. "
                    "Return every transmitted field required by its own obligations, "
                    "in wire order, choosing only verified codec types. Do not copy "
                    "fields of other packets from the shared original source. "
                    "Do not choose a direction, Java code, registry name, event or "
                    "new behavior. Use signal only for an explicitly data-free "
                    "notification. Use unresolved if fields are ambiguous, exceed "
                    "the schema capacity, or cannot be represented by the verified "
                    "types; never omit required fields or invent defaults."
                )},
                {"role": "user", "content": json.dumps({
                    "packet": config.get("packet_name"),
                    "direction": _direction(config),
                    "obligations": obligations,
                    "source": source,
                }, ensure_ascii=False)},
            ), response_schema=schema,
            output_token_ceiling=ceiling,
            validate_planner_value=validate_contract,
        )
        validate_contract(value)
        fields = [(row["name"], row["type"]) for row in value["fields"]]
    return _checked_field_pairs(fields, codecs)


def verified_network_payload_source(router, spec, contract, symbols, *,
                                    package, name, behaviors=()):
    if contract.get("canonical_leaf") != _LEAF:
        return None
    bindings = spec.get("bindings") or {}
    # This renderer is the native/unobfuscated Fabric 26.x transport.
    # Older mapping/transport families keep their independent authoring path.
    if not str(bindings.get("minecraft_version", "")).startswith("26."):
        return None
    if (behaviors or any(bindings.get(key) for key in (
            "request_feature_entrypoint", "source_platform_records_json",
            "source_behavior_completion_exports_json", "source_completion_bridge_exports_json"))):
        raise ValueError("HOST_NETWORK_PAYLOAD_OWNERSHIP_CONFLICT")
    if str(spec.get("side") or "").upper() != "COMMON":
        raise ValueError("HOST_NETWORK_COMMON_SIDE_REQUIRED")
    if (not package or any(not _JAVA_NAME.fullmatch(p) for p in package.split("."))
            or not _JAVA_NAME.fullmatch(name)):
        raise ValueError("HOST_NETWORK_JAVA_IDENTITY_INVALID")
    identity = contract.get("bindings") or {}
    mod_id, path = identity.get("mod_id"), identity.get("registry_path")
    if (not isinstance(mod_id, str) or not _NAMESPACE.fullmatch(mod_id)
            or not isinstance(path, str) or not _PATH.fullmatch(path)
            or bindings.get("mod_id", mod_id) != mod_id
            or bindings.get("registry_path", path) != path
            or identity.get("fact_type", bindings.get("fact_type")) != "NETWORK_PACKET"
            or (contract.get("identifiers") or {}).get("network_payload_identity") != mod_id + ":" + path):
        raise ValueError("HOST_NETWORK_PAYLOAD_IDENTITY_DRIFT")
    config = json.loads(bindings.get("module_config_json") or "{}")
    if not isinstance(config, dict):
        raise ValueError("HOST_NETWORK_PAYLOAD_CONFIG_INVALID")
    if config.get("protocol_phase", "play") != "play":
        raise ValueError("HOST_NETWORK_PAYLOAD_PHASE_UNSUPPORTED")
    # Direct execution of an older canonical job can bypass graph lowering.
    config = bind_internal_channel(config)
    direction = _direction(config)
    registry_method = direction + "Play"
    codecs = _verified_codecs(symbols)
    _require_member(symbols, _REGISTRY, registry_method, (), (_REGISTRY,), static=True)
    fields = _semantic_fields(router, config, bindings.get("source_requirement") or
                              spec.get("requirement", ""), codecs)
    # Prefix Java accessor names to avoid keywords/Object methods while
    # retaining a stable bijection to the original field identity.
    parameters = ", ".join(codecs[kind][0] + " field_" + field for field, kind in fields)
    encode = "\n".join(
        "            " + codecs[kind][1] + ".encode(buffer, payload.field_" + field + "());"
        for field, kind in fields)
    decode = ", ".join(codecs[kind][1] + ".decode(buffer)" for field, kind in fields)
    print("HOST_NETWORK_PAYLOAD: " + json.dumps({
        "id": mod_id + ":" + path, "direction": direction,
        "fields": [{"name": f, "type": k} for f, k in fields],
        "runtime_verified": False,
    }, ensure_ascii=False), flush=True)
    return (
        f"package {package};\n\n"
        f"public final class {name} {{\n"
        f"    private {name}() {{}}\n"
        f"    public static final {_TYPE}<Payload> TYPE = new {_TYPE}<>("
        f'{_IDENTIFIER}.fromNamespaceAndPath("{mod_id}", "{path}"));\n'
        f"    public record Payload({parameters}) implements {_PAYLOAD} {{\n"
        f"        @Override public {_TYPE}<Payload> type() {{ return TYPE; }}\n"
        "    }\n"
        f"    public static final {_CODEC}<{_BUFFER}, Payload> CODEC =\n"
        f"        {_CODEC}.of((buffer, payload) -> {{\n"
        + (encode + "\n" if encode else "") +
        f"        }}, buffer -> new Payload({decode}));\n"
        "    private static boolean registered;\n"
        "    public static synchronized void register() {\n"
        "        if (registered) return;\n"
        f"        {_REGISTRY}.{registry_method}().register(TYPE, CODEC);\n"
        "        registered = true;\n"
        "    }\n"
        "}\n"
    )
