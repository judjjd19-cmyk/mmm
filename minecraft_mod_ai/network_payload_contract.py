"""Deterministic play channel contracts shared by design, recovery and code generation."""

from copy import deepcopy


_DIRECTION = {
    "serverbound": "serverbound", "client_to_server": "serverbound",
    "client-to-server": "serverbound", "c2s": "serverbound",
    "clientbound": "clientbound", "server_to_client": "clientbound",
    "server-to-client": "clientbound", "s2c": "clientbound",
}


def packet_direction(config):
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
    direction = declared_direction(config["implementation_obligations"]) or packet_direction(config)
    return {**config, "direction": direction,
            "payload_fields": [{"name": "data", "type": "compound_tag"}]}
