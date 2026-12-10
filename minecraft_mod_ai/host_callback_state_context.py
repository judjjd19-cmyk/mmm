"""Bind canonical state to the world or actor on a verified server callback."""
from __future__ import annotations

import json

from .construction_type_contracts import inspected_subtype
from .host_verified_callback_ops import _callback_parameters
from .java_operation_ir import parameter_types


def state_owners(section):
    return {row["name"].strip(): row["owner"].strip()
            for row in section.get("specification", {}).get("variables", ())}


_LEVELS = ("net.minecraft.server.level.ServerLevel", "net.minecraft.server.world.ServerWorld")
_PLAYERS = ("net.minecraft.server.level.ServerPlayer", "net.minecraft.server.network.ServerPlayerEntity")
_SOURCES = ("net.minecraft.commands.CommandSourceStack", "net.minecraft.server.command.ServerCommandSource")
_KEYS = ("net.minecraft.resources.ResourceKey", "net.minecraft.registry.RegistryKey")
_TEAMS = ("net.minecraft.world.scores.PlayerTeam", "net.minecraft.world.scores.Team",
          "net.minecraft.scoreboard.Team", "net.minecraft.scoreboard.AbstractTeam")
_IDS = ("net.minecraft.resources.Identifier", "net.minecraft.resources.ResourceLocation",
        "net.minecraft.util.Identifier")
_BASE_TYPES = {
    _LEVELS[0]: "net.minecraft.world.level.Level",
    _LEVELS[1]: "net.minecraft.world.World",
    _PLAYERS[0]: "net.minecraft.world.entity.player.Player",
    _PLAYERS[1]: "net.minecraft.entity.player.PlayerEntity",
}


def _getter(api, kind, names, returns):
    members = api._member_options(kind)
    for name in names:
        for _, member in members:
            if (member["kind"] == "METHOD" and member.get("name") == name
                    and not member.get("static") and not member.get("throws")
                    and not parameter_types(member) and member.get("return_type") in returns):
                return name, member["return_type"]
    return None


def _receivers(api, inputs, types):
    receivers = [(kind, name) for kind, name in inputs if kind in types]
    if receivers:
        return receivers
    return [
        (target, f"({name} instanceof {target} ? ({target}) {name} : null)")
        for parent, name in inputs for target in types
        if parent == _BASE_TYPES[target] and api._accessible(target)
        and inspected_subtype(api.type_symbols, target, parent)
    ]


def _block_identity(api, inputs):
    """Prove one server dimension and one real block coordinate, not a player position.

    The returned identity is compatible with the existing owner-context
    lowering. It is null on a client-side callback and is never globalized.
    """
    world = _identity(api, inputs, "world")
    if world is None:
        return None
    positions = ("net.minecraft.core.BlockPos", "net.minecraft.util.math.BlockPos")
    hits = ("net.minecraft.world.phys.BlockHitResult", "net.minecraft.util.hit.BlockHitResult")
    targets = [(kind, name) for kind, name in inputs if kind in positions + hits]
    if len(targets) != 1:
        return None
    kind, target = targets[0]
    position = target
    if kind in hits:
        getter = _getter(api, kind, ("getBlockPos",), positions)
        if getter is None:
            return None
        position, kind = f"{target}.{getter[0]}()", getter[1]
    packed = _getter(api, kind, ("asLong",), ("long",))
    if packed is None:
        return None
    receiver, dimension_getter = world
    guard = f"{receiver} == null || {target} == null"
    if position != target:
        guard += f" || {position} == null"
    return (
        f'({guard} ? null : {receiver}.{dimension_getter} + ":" + {position}.{packed[0]}())',
        "toString()",
    )


def _identity(api, inputs, scope):
    if scope == "block":
        return _block_identity(api, inputs)
    if scope == "custom_team":
        return _identity(api, inputs, "player")
    types = _PLAYERS if scope in {"player", "team"} else _LEVELS
    direct = _receivers(api, inputs, types)
    sources = [(kind, name) for kind, name in inputs if kind in _SOURCES]
    if len(direct) > 1 or (not direct and len(sources) > 1):
        return None
    if len(direct) == 1:
        kind, receiver = direct[0]
    elif sources:
        kind, source = sources[0]
        methods = ("getPlayer",) if scope in {"player", "team"} else ("getLevel", "getWorld")
        bridge = _getter(api, kind, methods, types)
        if bridge is None:
            return None
        method, kind = bridge
        receiver = f"{source}.{method}()"
    elif scope not in {"player", "team"}:
        players = _receivers(api, inputs, _PLAYERS)
        if len(players) != 1:
            return None
        player_type, player = players[0]
        bridge = _getter(api, player_type, ("level", "serverLevel", "getServerWorld"), types)
        if bridge is None:
            return None
        method, kind = bridge
        receiver = f"({player} == null ? null : {player}.{method}())"
    else:
        return None
    if scope == "team":
        team = _getter(api, kind, ("getTeam", "getScoreboardTeam"), _TEAMS)
        if team is None:
            return None
        name = _getter(api, team[1], ("getName",), ("java.lang.String",))
        if name is None:
            return None
        return (f"({receiver} == null ? null : {receiver}.{team[0]}())", name[0] + "()")
    if scope == "player":
        uuid = _getter(api, kind, ("getUUID", "getUuid"), ("java.util.UUID",))
        return (receiver, f"{uuid[0]}()") if uuid else None
    key = _getter(api, kind, ("dimension", "getRegistryKey"), _KEYS)
    if key is None:
        return None
    identifier = _getter(api, key[1], ("identifier", "location", "getValue"), _IDS)
    return (receiver, f"{key[0]}().{identifier[0]}().toString()") if identifier else None


def callback_state_owner_conflicts(event, behavior, owners, api):
    """Validate the entire canonical state identity contract on one inspected SAM.

    A model-selected scope is not proof that a callback can name its owner.
    Reuse the SAME identity resolver used by Java state access, before event
    selection and before any Java body/model generation. Never infer a player
    from a server tick or replace missing ownership with a global map.
    """
    if not isinstance(event, dict):
        raise ValueError("CALLBACK_STATE_EVENT_CONTRACT_REQUIRED")
    parameters = event.get("parameters")
    if not isinstance(parameters, (tuple, list)):
        raise ValueError("CALLBACK_STATE_EVENT_PARAMETERS_REQUIRED")
    required = set(behavior.get("state_reads") or ()) | set(behavior.get("state_writes") or ())
    scoped = {
        owners[name] for name in required if name in owners
        and owners[name] not in {"server", "global", "system"}
    }
    if not scoped:
        return ()
    inputs = [(kind, "__mmmSourceArg" + str(index))
              for index, kind in enumerate(parameters)]
    # All required scopes must resolve on the SAME callback, not separately
    # on unrelated events. A custom identity is unbound without its verified
    # source adapter, even if its label resembles a Minecraft class.
    return tuple(sorted(
        scope for scope in scoped
        if scope not in {"player", "world", "dimension", "team", "custom_team", "block"}
        or _identity(api, inputs, scope) is None
    ))


def require_callback_state_write_accessors(event, behavior, owners, api, contracts):
    """Validate the final typed state-writer ABI at event selection time.

    This is the same slot resolver that the effect compiler uses, not a
    separately inferred accessor signature. Model work cannot make an
    undeclared writer or missing player/world identity appear.
    """
    if not behavior.get("state_writes"):
        return {}
    if not contracts:
        raise ValueError("CALLBACK_REQUIRED_STATE_ACCESS_CONTRACT_MISSING")
    names = set(behavior.get("state_reads") or ()) | set(behavior.get("state_writes") or ())
    params = event.get("parameters") or ()
    inputs = [(kind, "__mmmSourceArg" + str(i)) for i, kind in enumerate(params)]
    scoped = {owners[name] for name in names if name in owners}
    contexts = {
        scope: evidence
        for scope in sorted(scoped & {"player", "world", "dimension", "team", "custom_team", "block"})
        if (evidence := _identity(api, inputs, scope)) is not None
    }
    from .host_callback_body import _required_state_write_slots
    return _required_state_write_slots({
        "host_behavior_contract": behavior,
        "host_state_access": contracts,
        "host_callback_state_owners": owners,
        "host_callback_state_contexts": contexts,
    })


def require_callback_state_owner_contract(event, behavior, owners, api):
    """Enforce the chosen callback's state identity contract before authoring."""
    missing = callback_state_owner_conflicts(event, behavior, owners, api)
    if missing:
        raise ValueError(
            "CALLBACK_STATE_OWNER_SOURCE_REQUIRED: "
            + str(behavior.get("behavior_id") or "")
            + " [" + ", ".join(missing) + "]"
            + " on " + str(event.get("event_id") or "<unnamed>")
        )


def bind_callback_state_context(frame, api, *, owners=None):
    behavior = frame.get("host_behavior_contract") or {}
    if owners is None:
        owners = {name: scope for contract in frame.get("host_state_access", ())
                  for name, scope in contract.get("state_owners", {}).items()}
    relevant = set(behavior.get("state_writes") or ()) | set(behavior.get("state_reads") or ())
    runtime_values = {row["name"] for row in frame.get("host_runtime_value_inputs", ())}
    inputs = [(kind, name) for kind, name in _callback_parameters(frame) if name not in runtime_values]
    contexts = {}
    for scope in sorted({owners[name] for name in relevant if name in owners}):
        if scope in {"world", "dimension", "player", "team", "custom_team", "block"}:
            identity = _identity(api, inputs, scope)
            if identity is not None:
                contexts[scope] = identity
    frame["host_callback_state_owners"] = owners
    frame["host_callback_state_contexts"] = contexts


def render_callback_state_context(frame, *, failure_return="return false;"):
    """Sample the real owner once, then use the same identity for every write."""
    if failure_return not in {"return false;", "return;"}:
        raise ValueError("CALLBACK_STATE_CONTEXT_FAILURE_RETURN_INVALID")
    contexts = frame.get("host_callback_state_contexts") or {}
    if not contexts:
        return [], "java.util.Map.of()"
    reserved = {name for _, name in _callback_parameters(frame)}

    def local(name):
        while name in reserved:
            name += "_"
        reserved.add(name)
        return name

    code, entries, receivers = [], [], {}
    seen_keys = set()
    for scope, (expression, getter) in contexts.items():
        key = "player" if scope == "custom_team" else scope
        if key in seen_keys:
            continue
        seen_keys.add(key)
        receiver = receivers.get(expression)
        if receiver is None:
            receiver = receivers[expression] = local("__mmmStateOwner")
            code.extend([f"final var {receiver} = {expression};", f"if ({receiver} == null) {failure_return}"])
        entries.append(f"java.util.Map.entry({json.dumps(key)}, {receiver}.{getter})")
    context = local("__mmmStateContext")
    code.append(f"final var {context} = java.util.Map.<String, Object>ofEntries({', '.join(entries)});")
    return code, context


def callback_state_reads(frame, *, java_types, context):
    """Expose only materialized readers for the current behavior's state keys."""
    from .host_typed_state_access import verified_state_accessor_symbols

    declared = frame.get("host_behavior_contract") or {}
    allowed = set(declared.get("state_reads") or ())
    if not allowed:
        return []
    owners = frame.get("host_callback_state_owners") or {}
    scopes = frame.get("host_callback_state_contexts") or {}
    methods = verified_state_accessor_symbols(frame.get("host_state_access", ()))
    values = {}
    for row in methods.values():
        name = row.get("name", "")
        if not name.startswith("readState_") or row.get("return_type") not in java_types:
            continue
        state = name.removeprefix("readState_")
        if state not in allowed:
            continue
        arguments = row["parameters"]
        receiver = row["owner"] + "." + name
        if arguments == ["java.util.Map"] and owners.get(state) in scopes:
            values[state] = f"{receiver}({context})"
        elif not arguments:
            values.setdefault(state, f"{receiver}()")
    return list(values.values())


def typed_state_context_bindings(calls, frame):
    """Only expose accessors whose owner identity the current callback supplies."""
    owners = frame.get("host_callback_state_owners") or {}
    scopes = frame.get("host_callback_state_contexts") or {}
    parameter = frame.get("host_typed_state_context")
    available, bound = set(), {}
    for call in calls:
        _, method, types = call
        name = method.removeprefix("readState_").removeprefix("writeState_")
        scope = owners.get(name)
        if scope is None:
            continue
        contextual = bool(types and types[-1] == "java.util.Map")
        if contextual:
            if parameter and (scope in scopes or scope in {"server", "global", "system"}):
                available.add(call)
                bound[call] = parameter
        elif scope in {"server", "global", "system"}:
            available.add(call)
    return available, bound


def validate_typed_state_context_graph(nodes, symbols):
    """Revalidate fresh and restored graphs against the host-owned context."""
    by_id = {node["node_id"]: node for node in nodes}
    required = {row["host_state_context_parameter"] for row in symbols.values()
                if row.get("host_state_context_parameter")}
    for node in nodes:
        attrs = node.get("attributes") or {}
        refs = node.get("input_refs") or ()
        parameter = symbols.get(attrs.get("symbol_ref"), {}).get("host_state_context_parameter")
        if parameter:
            arg = by_id.get(refs[-1]) if refs else None
            if (node.get("op") != "call" or not arg or arg.get("op") != "parameter"
                    or arg.get("attributes", {}).get("name") != parameter
                    or arg.get("typed_result") != "java.util.Map"):
                raise ValueError("CALLBACK_STATE_CONTEXT_OPERAND_DRIFT")
        if node.get("op") == "assign" and refs:
            target = by_id.get(refs[0], {})
            if target.get("op") == "parameter" and target.get("attributes", {}).get("name") in required:
                raise ValueError("CALLBACK_STATE_CONTEXT_REASSIGNMENT")
