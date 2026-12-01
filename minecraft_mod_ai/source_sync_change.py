"""Lower a declared domain-state change to an inspected runtime observer.

The worksheet's trigger identifier is not a Java event nor a state key.
Use the exact transition/mutation relationship in the canonical state model.
The observation adapter keeps the original state owner and never publishes
unconditionally on a server tick.
"""
from __future__ import annotations

import re
from collections.abc import Mapping


_EMITTED_SIGNAL = re.compile(
    r"^([A-Za-z_$][\w$]*)\s+(?:is\s+)?(?:emitted|fired|published)\s+by\s+\S",
    re.IGNORECASE,
)


def _signal_id(trigger):
    text = str(trigger or "").strip()
    description = _EMITTED_SIGNAL.match(text)
    return description[1] if description else text


def state_reference_bindings(section, bindings):
    """Carry admitted state identities into every synchronization compiler."""
    declared = {row["name"] for row in (section or {}).get("specification", {}).get("variables", ())}
    return {reference: row["state_name"] for reference, row in (bindings or {}).items()
            if isinstance(row, Mapping) and row.get("original_name") == reference
            and row.get("binding") in {"canonical_state", "new_scalar_state", "registry_collection"}
            and row.get("state_name") in declared}


def section_with_state_references(section, bindings):
    section = dict(section or {})
    aliases = state_reference_bindings(section, bindings)
    if aliases:
        section["resolved_state_references"] = aliases
    return section


def resolve_state_names(names, section):
    """Only reuse an existing binding or an unambiguous canonical identifier."""
    from .construction_behavior_state import _canonical_targets
    variables = (section or {}).get("specification", {}).get("variables", ())
    declared = {row["name"] for row in variables}
    aliases = (section or {}).get("resolved_state_references", {})
    result = []
    for name in names:
        if name in declared:
            target = name
        elif aliases.get(name) in declared:
            target = aliases[name]
        else:
            matches = _canonical_targets(name, variables)
            target = matches[0] if len(matches) == 1 else name
        if target not in result:
            result.append(target)
    return result


def canonical_sync_state_key(row, declared, state_bindings=None):
    """Use identical state identity for routing and packet field selection.

    This does not grant transport permissions: the original recipient and
    the resolved variable's actual owner remain authoritative.
    """
    name = row.get("state")
    if not isinstance(name, str) or not name.strip():
        return name
    name = name.strip()
    if name in declared:
        return name
    section = section_with_state_references(
        {"specification": {"variables": [{**value, "name": key}
                                         for key, value in declared.items()]}}, state_bindings)
    return resolve_state_names([name], section)[0]


def transition_state(work, section):
    """Resolve only a change of a named, declared state, with mutation evidence."""
    from .host_rule_provenance import _canonical_words
    signal = _signal_id(work["trigger"])
    words = _canonical_words(signal)
    if len(words) < 2 or words[-1] not in {"change", "changed", "changes"}:
        return None
    subject = words[:-1]
    specification = (section or {}).get("specification", {})
    declared = {row["name"]: row for row in specification.get("variables", ())}
    # A change observer samples an existing declared value. It does not
    # require the abstract change notification to exist as a native event.
    named = {name for name in declared
             if _canonical_words(name) in {subject, ("current", *subject)}}
    aliases = (section or {}).get("resolved_state_references", {})
    named.update(target for alias, target in aliases.items() if target in declared
                 and _canonical_words(alias) in {subject, ("current", *subject)})
    candidates = set()
    for transition in specification.get("transitions", ()):
        if _canonical_words(_signal_id(transition.get("trigger"))) != words:
            continue
        for mutation in transition.get("mutation", ()):
            target = mutation.get("target")
            if target not in declared:
                continue
            name = _canonical_words(target)
            if name == subject or name == ("current", *subject):
                candidates.add(target)
    # Prefer the exact transition target. When there is no declared
    # transition, a uniquely named stored value is still observable.
    # The observed value and the transmitted payload are separate duties.
    candidates = candidates or named
    if len(candidates) != 1:
        return None
    name, = candidates
    return {"state_name": name, "scope": declared[name]["owner"],
            "original_trigger": work["trigger"]}


def bind_work(work, section):
    resolved = dict(work)
    # Prefer an exact whole-value binding before treating commas as separate
    # names; a canonical alias may itself be a descriptive phrase.
    whole = work["state"].strip()
    canonical = resolve_state_names([whole], section)[0]
    declared = {row["name"] for row in (section or {}).get("specification", {}).get("variables", ())}
    resolved["state_names"] = ([canonical] if canonical in declared else
                               resolve_state_names(work["state_names"] or [whole], section))
    change = transition_state(resolved, section)
    if change is not None and _signal_id(work["state"]) == _signal_id(work["trigger"]):
        resolved["state_names"] = [change["state_name"]]
    return resolved, change


def select_change_event(change, candidates, api):
    """Choose the actual tick SAM and a checked scope-preserving input adapter."""
    from .host_rule_observation import inspected_state_ticks
    from .host_callback_state_context import _getter, _PLAYERS
    ticks = inspected_state_ticks(candidates)
    scope = change["scope"]
    if scope in {"server", "system", "global"}:
        mode = "server_state"
    elif scope in {"world", "dimension"}:
        mode = "world_state"
    elif scope in {"player", "team", "custom_team"}:
        mode = "server_state"
    else:
        raise ValueError("SOURCE_SYNC_CHANGE_SCOPE_UNSUPPORTED: " + str(scope))
    event = ticks.get(mode)
    if event is None:
        raise ValueError("SOURCE_SYNC_CHANGE_OBSERVER_ABI_REQUIRED: " + mode)
    if scope not in {"player", "team", "custom_team"}:
        return event, event, None
    server = event["parameters"][0]
    list_types = ("net.minecraft.server.players.PlayerList",
                  "net.minecraft.server.PlayerManager")
    list_getter = _getter(api, server, ("getPlayerList", "getPlayerManager"), list_types)
    if list_getter is None:
        raise ValueError("SOURCE_SYNC_PLAYER_COLLECTION_ABI_REQUIRED")
    list_name, list_type = list_getter
    # Inspect the generic element type, not only the erased List result.
    from .java_operation_ir import parameter_types
    available = []
    for _, row in api._member_options(list_type):
        if (row.get("kind") == "METHOD" and row.get("name") in {"getPlayers", "getPlayerList"}
                and not row.get("static") and not row.get("throws") and not parameter_types(row)):
            generic = str(row.get("generic_return_type") or "").replace(" ", "")
            for player in _PLAYERS:
                if generic in {"java.util.List<" + player + ">",
                               "java.util.Collection<" + player + ">"}:
                    available.append((row["name"], player))
    available = list(dict.fromkeys(available))
    if len(available) != 1:
        raise ValueError("SOURCE_SYNC_PLAYER_ITERATION_ABI_REQUIRED")
    method, player = available[0]
    callback = {**event, "parameters": [player]}
    return event, callback, {"collection": list_name + "()." + method + "()", "player_type": player}


def observer_field(plan):
    name = "__mmmSyncSeen" + plan["method"].removeprefix("syncSourcePart")
    return {"name": name, "visibility": "private", "static": True, "final": True,
            "type": "java.util.Map<Object, Object>",
            "host_sync_observer_field": True, "initializer": "new java.util.WeakHashMap<>()"}


def change_registration(owner, plan):
    """Render a guarded observer with the actual typed owner as identity.

    First observation seeds the baseline. A subsequent changed scalar calls
    the transfer callback once; the baseline advances only after it returns.
    This is a state-change observer, not a replacement for native events.
    """
    from .first_pass_java_declarations import callback_parameter_metadata
    event = plan["event"]
    change = plan["change_observation"]
    member = plan.get("observation_read") or plan["bound_state_reads"][change["state_name"]]
    value_type = member["java_type"].split("<", 1)[0]
    collection = value_type in {"java.util.List", "java.util.Map", "List", "Map"}
    if not collection and member["java_type"] not in {
            "boolean", "byte", "short", "int", "long", "float", "double", "char",
            "java.lang.String", "String", "java.lang.Boolean", "java.lang.Byte",
            "java.lang.Short", "java.lang.Integer", "java.lang.Long", "java.lang.Float",
            "java.lang.Double", "java.lang.Character"}:
        raise ValueError("SOURCE_SYNC_CHANGE_SCALAR_REQUIRED")
    event_arg = callback_parameter_metadata(event)[0]["name"]
    arg = callback_parameter_metadata(plan["callback_event"])[0]["name"]
    adapter = plan.get("observation_adapter")
    loop = ("for (" + adapter["player_type"] + " " + arg + " : "
            + event_arg + "." + adapter["collection"] + ") { " if adapter else "")
    field = observer_field(plan)["name"]
    expr = member["expression"]
    if collection:
        # Snapshot nested JSON-safe typed state by value; retaining a mutable
        # collection reference can miss in-place changes between ticks.
        expr = "new com.google.gson.Gson().toJsonTree(" + expr + ")"
    # All readers and callback arguments come from the same actual owner.
    guards = " ".join(member.get("guard", ()))
    team_scoped = change["scope"] in {"team", "custom_team"}
    if team_scoped:
        identity = member.get("scope_identity")
        if (not adapter or not isinstance(identity, str)
                or not re.fullmatch(r"__mmmSync(?:Identity|Membership)[a-f0-9]{20}", identity)
                or not guards):
            raise ValueError("SOURCE_SYNC_CHANGE_MEMBERSHIP_IDENTITY_REQUIRED")
        # A player changing membership must not inherit the previous
        # group's baseline. Losing membership removes the old observation.
        # This is per-recipient observation, not a team broadcast.
        guards = guards.replace("return;", "{ " + field + ".remove(" + arg + "); continue; }")
        expr = "java.util.Arrays.asList(" + identity + ", " + expr + ")"
    elif adapter:
        guards = guards.replace("return;", "continue;")
    body = (guards + " " + "final var __mmmObserved = " + expr + "; "
            + "if (!" + field + ".containsKey(" + arg + ")) { "
            + field + ".put(" + arg + ", __mmmObserved); "
            + "} else if (!java.util.Objects.equals(" + field + ".get(" + arg + "), __mmmObserved)) { "
            + owner + "." + plan["method"] + "(" + arg + "); "
            + field + ".put(" + arg + ", __mmmObserved); }")
    return (event["event_owner"].replace("$", ".") + "." + event["event_field"]
            + ".register(" + event_arg + " -> { " + loop + body
            + (" }" if adapter else "") + " });")


def verify_observer_field(raw, nested, plan, producer):
    from .java_region_parser import _parse, _text
    from .first_pass_java_declarations import declaration_header
    field = observer_field(plan)
    expected = declaration_header("field", field["name"], field) + " = " + field["initializer"] + ";"
    def tokens(node, data):
        if node.type in {"line_comment", "block_comment"}:
            return ()
        if node.children:
            return tuple(v for child in node.children for v in tokens(child, data))
        return ((node.type, _text(data, node)),)
    expected_raw, expected_root = _parse("class X { " + expected + " }")
    expected_node = expected_root.named_children[0].child_by_field_name("body").named_children[0]
    fields = [node for node in nested.child_by_field_name("body").named_children
              if node.type == "field_declaration" and any(
                  child.type == "variable_declarator"
                  and _text(raw, child.child_by_field_name("name")) == field["name"]
                  for child in node.named_children)]
    if len(fields) != 1 or tokens(fields[0], raw) != tokens(expected_node, expected_raw):
        raise ValueError("SOURCE_SYNC_CHANGE_OBSERVER_FIELD_DRIFT")
    # No other member may mutate the baseline or call the transfer directly.
    # Otherwise a source author could bypass the host's original trigger.
    for member in nested.child_by_field_name("body").named_children:
        if member == producer or member == fields[0]:
            continue
        pending = [member]
        while pending:
            node = pending.pop()
            if node.type == "identifier" and _text(raw, node) == field["name"]:
                raise ValueError("SOURCE_SYNC_CHANGE_BASELINE_FOREIGN_ACCESS")
            if node.type in {"method_invocation", "method_reference"}:
                name = (node.child_by_field_name("name") if node.type == "method_invocation"
                        else node.named_children[-1] if node.named_children else None)
                if name is not None and _text(raw, name) == plan["method"]:
                    raise ValueError("SOURCE_SYNC_CHANGE_TRANSFER_BYPASS")
            pending.extend(node.named_children)
