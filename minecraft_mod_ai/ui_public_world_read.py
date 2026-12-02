"""Recipient-bound native public world observations, not arbitrary world access."""
from __future__ import annotations

from collections.abc import Mapping

_PLAYER = "net.minecraft.server.level.ServerPlayer"
_LEVELS = {"net.minecraft.server.level.ServerLevel", "net.minecraft.world.level.Level"}
# Only public environment values, not entity collections, world storage,
# other players, arbitrary block positions or server-global internals.
_PUBLIC_READS = {
    "getGameTime": "long", "getDayTime": "long",
    "isDay": "boolean", "isNight": "boolean",
    "isRaining": "boolean", "isThundering": "boolean",
    "getRainLevel": "float", "getThunderLevel": "float",
    "getMoonPhase": "int",
}


def public_world_read(name, params, symbols, *, binding=None, planner=None):
    from .host_rule_provenance import observation_words
    from .runtime_source_graph import _receiver_owners
    if len(params) != 1 or params[0].get("type") != _PLAYER:
        return None
    wanted = observation_words(name) - {"world", "level", "dimension"}
    if not wanted or not any(observation_words(method) == wanted for method in _PUBLIC_READS):
        return None
    pin = (binding or {}).get("verified_symbol_ref")
    if (binding or {}).get("binding") not in {None, "world_state"}:
        return None
    def usable(row):
        return (isinstance(row, Mapping) and row.get("kind") == "METHOD"
                and int(row.get("access") or 0) & 9 == 1
                and not row.get("parameters") and not row.get("throws"))
    owners = _receiver_owners(_PLAYER, symbols)
    bridges = [(ref, row) for ref, row in symbols.items()
               if usable(row) and row.get("owner") in owners
               and row.get("name") in {"level", "serverLevel", "getLevel"}
               and row.get("return_type") in _LEVELS]
    # Prefer the actual receiver declaration over inherited covariant
    # bridges; several equivalent getters are not competing data owners.
    own = [(ref, row) for ref, row in bridges if row["owner"] == _PLAYER]
    bridges = own or bridges
    results = {}
    for bridge, row in bridges:
        level = row["return_type"]
        level_owners = _receiver_owners(level, symbols)
        for ref, member in symbols.items():
            if (not usable(member) or member.get("owner") not in level_owners
                    or member.get("name") not in _PUBLIC_READS
                    or member.get("return_type") != _PUBLIC_READS[member["name"]]
                    or (pin is not None and pin != ref)
                    or observation_words(member["name"]) != wanted):
                continue
            expression = params[0]["name"] + "." + row["name"] + "()." + member["name"] + "()"
            results[expression] = {
                "expression": expression, "java_type": member["return_type"],
                "source_symbol_refs": [bridge, ref],
                "provenance": "checked_callback_member_type_unverified",
                "key_types": {}, "item_types": [], "runtime_verified": False,
            }
    if not results:
        return None
    # Prefer one standard level() accessor when several covariant bridge
    # methods expose exactly the same public datum.
    canonical = [row for row in results.values() if ".level()." in row["expression"]]
    return canonical[0] if len(canonical) == 1 else (
        next(iter(results.values())) if len(results) == 1 else None)
