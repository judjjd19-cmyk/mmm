"""Plan complete callback-derived observations before authoring rule predicates.

The small model chooses a complete inspected path, never searches the JVM
classpath or constructs arbitrary arguments to discover a runtime producer.
These are structural source plans, not certification of gameplay semantics.
"""
from __future__ import annotations

from collections import defaultdict, deque

from .host_rule_observation import PAGE_SIZE, choose_rule_data
from .host_rule_provenance import (
    RuleMissingRuntimeProducer,
    _canonical_words,
    materialized_type_evidence,
    observation_words,
    resolve_materialized_entity_presence,
)
from .java_operation_ir import PRIMITIVES, parameter_types


MAX_OBSERVER_HOPS = 3
_LEVEL_CLOCK_READS = tuple(observation_words(name) for name in (
    "game_time", "day_time", "overworld_clock_time", "default_clock_time"))

# These rules are shared by discovery AND lowering. A checked ABI proves
# type/access/arity, not purity: never treat arbitrary no-arg methods as reads.
_READ_PREFIXES = ("get", "is", "has", "can", "should", "read", "peek")
_READ_NAMES = frozenset({
    "size", "contains", "containsKey", "containsValue", "count",
    "length", "indexOf", "lastIndexOf", "equals", "matches",
    "startsWith", "endsWith", "isEmpty",
})
_EFFECT_PREFIXES = (
    "set", "add", "remove", "delete", "clear", "reset", "reload",
    "load", "unload", "save", "write", "put", "spawn", "tick",
    "update", "advance", "start", "stop", "close", "open",
    "init", "create", "destroy", "mutate", "apply", "compute",
    "change", "mark", "fire", "trigger", "send", "broadcast",
    "schedule", "register", "unregister", "enable", "disable",
)
# JavaBean-like names do not themselves establish absence of mutations.
_MUTATING_READ_NAMES = ("getOrCreate", "getAnd", "getOrCompute", "getOrLoad",
                        "getOrAdd", "getOrInitialize", "getOrRegister")


def is_inspected_read_query(row):
    if row.get("kind") != "METHOD":
        return False
    name = str(row.get("name") or "")
    return (bool(name)
            and not name.startswith(_MUTATING_READ_NAMES)
            and (name.startswith(_READ_PREFIXES) or name in _READ_NAMES))


def is_inspected_noun_navigation(row, symbols):
    """Allow a host-selected, checked object receiver step, never a generic rule call.

    Java signature inspection cannot prove purity. Fail closed for methods with
    mutating names; restrict this capability to host-owned complete source paths.
    """
    if row.get("kind") != "METHOD" or not int(row.get("access", 0)) & 1:
        return False
    name, output = str(row.get("name") or ""), row.get("return_type")
    if (not name or not name.isidentifier()
            or is_inspected_read_query(row)
            or name.startswith(_EFFECT_PREFIXES + _MUTATING_READ_NAMES)
            or row.get("static") or int(row.get("access", 0)) & 8
            or parameter_types(row) or row.get("throws")
            or not isinstance(output, str) or output in PRIMITIVES
            or output == "java.lang.Class"
            or output.startswith(("java.lang.reflect.", "java.lang.invoke."))
            or symbols.get(output, {}).get("kind") not in {"CLASS", "INTERFACE"}):
        return False
    return True


class RuntimeSourcePlanner:
    def __init__(self, symbols):
        self.symbols = symbols
        self.members = defaultdict(list)
        self.navigation = defaultdict(list)
        self.argument_reads = defaultdict(list)
        self.materialized_producers = []
        self._ancestors = {}
        self._plans = {}
        self._entity_symbols = {}
        for ref, row in symbols.items():
            kind = row.get("kind")
            if kind == "CLASS" or (kind == "METHOD" and row.get("name") == "getAllEntities"):
                self._entity_symbols[ref] = row
            if kind not in {"METHOD", "FIELD"} or not int(row.get("access", 0)) & 1:
                continue
            if row.get("throws"):
                continue
            if row.get("return_type") in {None, "void"}:
                continue
            if kind == "METHOD" and not is_inspected_read_query(row):
                # Navigation cannot itself certify the requested observation.
                # Lowering uses precisely the same check, avoiding paths that
                # are discovered successfully but fail during code emission.
                if is_inspected_noun_navigation(row, symbols):
                    self.navigation[row["owner"]].append((ref, row))
                continue
            if row.get("static") or int(row.get("access", 0)) & 8:
                if (row.get("provenance") in {"materialized_source", "materialized_prerequisite_declaration"}
                        and materialized_type_evidence(symbols.get(row["owner"], {}))
                        and not row["owner"].endswith(".AuthoredStateModel")):
                    self.materialized_producers.append((ref, row))
            elif kind == "FIELD" or not parameter_types(row):
                self.members[row["owner"]].append((ref, row))
            else:
                self.argument_reads[row["owner"]].append((ref, row))

    def ancestors(self, kind):
        if kind not in self._ancestors:
            seen, pending = set(), [kind]
            while pending:
                current = pending.pop()
                if current in seen:
                    continue
                seen.add(current)
                row = self.symbols.get(current, {})
                pending.extend(parent for parent in (
                    row.get("superclass"), *(row.get("interfaces") or ()))
                    if isinstance(parent, str))
            self._ancestors[kind] = seen
        return self._ancestors[kind]

    def _payload_getters(self, kind, required):
        """Project nominal components from an event payload, never an unrelated query."""
        seen = set()
        for owner in sorted(self.ancestors(kind), key=lambda t: (t != kind, t)):
            for ref, member in self.members.get(owner, ()):
                output = member["return_type"]
                if output not in required or output in PRIMITIVES:
                    continue
                name = member["name"]
                if (member["kind"] == "METHOD" and name == "get" + output.rsplit(".", 1)[-1]
                        and (name, output) not in seen):
                    seen.add((name, output))
                    yield ref, output

    def _bind_operands(self, declared, input_types, receiver):
        from .producer_port_graph import unique_argument_indices
        operands = [(i, None, t) for i, t in enumerate(input_types) if i != receiver]
        types = [t for _, _, t in operands]
        indices = unique_argument_indices(declared, types, self.symbols)
        if indices is None:
            # Only supply missing types. Two competing direct inputs must
            # remain ambiguous, even if a third source can also produce one.
            missing = set(declared) - {t for kind in types for t in self.ancestors(kind)}
            operands.extend((i, ref, output) for i, kind in enumerate(input_types) if i != receiver
                            for ref, output in self._payload_getters(kind, missing))
            indices = unique_argument_indices(declared, [t for _, _, t in operands], self.symbols)
        if indices is None:
            return None
        result = {"argument_indices": [operands[i][0] for i in indices]}
        getters = [operands[i][1] for i in indices]
        if any(getters):
            result["argument_getters"] = getters
        return result

    def _argument_read_paths(self, wanted, input_types):
        for index, kind in enumerate(input_types):
            for owner in sorted(self.ancestors(kind), key=lambda t: (t != kind, t)):
                for ref, row in self.argument_reads.get(owner, ()):
                    if observation_words(row["name"]) != wanted:
                        continue
                    operands = self._bind_operands(parameter_types(row), input_types, index)
                    if operands is not None:
                        yield {"input_index": index, "symbol_refs": [ref], **operands,
                               "return_type": row["return_type"]}

    def plans(self, name, input_types):
        identity = (name, tuple(input_types))
        if identity in self._plans:
            return self._plans[identity]
        wanted = observation_words(name)
        if not wanted:
            return []

        def can_finish_checked_path(current, words, visited, remaining):
            """Bounded lookahead across checked getters AND noun receivers.

            The old one-hop test asked if a noun step's immediate receiver
            already had a terminal getter. It rejected valid multi-hop chains
            such as Server.overworld().getLevelData().getGameTime() even when
            MAX_OBSERVER_HOPS allowed every step. Look ahead only through the
            same inspected member/navigation indexes used by real lowering.
            Never turn an intermediate noun into a source receipt by itself.
            """
            if remaining <= 0:
                return False
            for owner in sorted(self.ancestors(current)):
                for _ref, member in self.members.get(owner, ()):
                    output = member["return_type"]
                    terminal_words = observation_words(member.get("name")) | observation_words(output.rsplit(".", 1)[-1])
                    semantic = words | terminal_words
                    if wanted <= semantic and wanted & terminal_words:
                        return True
                    if (remaining > 1 and output not in PRIMITIVES
                            and output not in visited and output in self.symbols
                            and output != "java.lang.Class"
                            and not output.startswith((
                                "java.lang.reflect.", "java.lang.invoke.",
                            )) and can_finish_checked_path(
                                output, semantic, visited | {output},
                                remaining - 1)):
                        return True
                if remaining > 1:
                    for _ref, member in self.navigation.get(owner, ()):
                        output = member["return_type"]
                        if output in visited:
                            continue
                        semantic = (words | observation_words(member.get("name"))
                                    | observation_words(output.rsplit(".", 1)[-1]))
                        if can_finish_checked_path(
                            output, semantic, visited | {output},
                            remaining - 1):
                            return True
            return False

        found = list(self._argument_read_paths(wanted, input_types))
        for index, kind in enumerate(input_types):
            queue = deque([(kind, (), observation_words(kind.rsplit(".", 1)[-1]), {kind})])
            while queue:
                current, steps, words, visited = queue.popleft()
                if not steps and wanted <= words:
                    found.append({"input_index": index, "symbol_refs": [],
                                  "return_type": current})
                    # The callback input itself can be a complete source.
                    continue
                # Queued nonempty paths are unfinished getter or noun receiver
                # navigation. A noun receiver is never a terminal observation,
                # even if its name happens to contain every requested word.
                if len(steps) >= MAX_OBSERVER_HOPS:
                    continue
                for owner in sorted(self.ancestors(current)):
                    for ref, row in self.members.get(owner, ()):
                        output = row["return_type"]
                        terminal_words = observation_words(row.get("name")) | observation_words(output.rsplit(".", 1)[-1])
                        semantic = words | terminal_words
                        next_steps = (*steps, ref)
                        if wanted <= semantic and wanted & terminal_words:
                            found.append({"input_index": index, "symbol_refs": list(next_steps),
                                          "return_type": output})
                        elif output not in PRIMITIVES and output not in visited and output in self.symbols:
                            # Object introspection is not a game-state receiver.
                            if output.startswith(("java.lang.reflect.", "java.lang.invoke.")) or output == "java.lang.Class":
                                continue
                            queue.append((output, next_steps, semantic, visited | {output}))
                # Target-directed, single-hop receiver navigation: only
                # traverse an inspected noun-style method when an inspected
                # terminal getter/field on the result can finish this source
                # request. This avoids searching arbitrary no-arg methods or
                # treating a receiver alone as proof of the requested value.
                if len(steps) + 2 <= MAX_OBSERVER_HOPS:
                    for owner in sorted(self.ancestors(current)):
                        for ref, row in self.navigation.get(owner, ()):
                            output = row["return_type"]
                            if output in visited:
                                continue
                            semantic = (words | observation_words(row.get("name"))
                                        | observation_words(output.rsplit(".", 1)[-1]))
                            completes = can_finish_checked_path(
                                output, semantic, visited | {output},
                                MAX_OBSERVER_HOPS - len(steps) - 1,
                            )
                            if not completes:
                                continue
                            queue.append((output, (*steps, ref), semantic,
                                          visited | {output}))
        # A source content type + inspected world enumeration is a complete
        # executable producer even though no getter has the planning label.
        for index, kind in enumerate(input_types):
            entity = resolve_materialized_entity_presence(name, self._entity_symbols, [kind])
            if entity:
                observer = self.symbols[entity["observer_ref"]]
                if observer["owner"] in self.ancestors(kind):
                    found.append({"input_index": index,
                                  "symbol_refs": [entity["observer_ref"]],
                                  "entity_owner": entity["entity_owner"], "return_type": "boolean"})
        # A data/registry producer can be a prerequisite rather than a method
        # on Minecraft's event receiver. Only inspected materialized source
        # with an exact producer name can supply this path.
        for ref, row in self.materialized_producers:
            if wanted != observation_words(row.get("name")):
                continue
            from .producer_port_graph import unique_argument_indices
            arguments = unique_argument_indices(
                parameter_types(row) if row["kind"] == "METHOD" else (),
                input_types, self.symbols)
            if arguments is not None:
                found.append({"input_index": None, "symbol_refs": [ref],
                              "argument_indices": arguments, "return_type": row["return_type"]})
        unique = {}
        for path in found:
            key = (path["input_index"], tuple(path["symbol_refs"]),
                   tuple(path.get("argument_indices", ())), path.get("entity_owner"))
            unique[key] = path
        result = sorted(unique.values(), key=lambda p: (
            len(p["symbol_refs"]), p["input_index"] if p["input_index"] is not None else len(input_types),
            p["symbol_refs"], p.get("entity_owner", "")))
        if wanted in _LEVEL_CLOCK_READS:
            from .host_callback_state_context import _LEVELS, _SOURCES
            command_indices = [i for i, kind in enumerate(input_types) if kind in _SOURCES]
            if command_indices and not any(kind in _LEVELS for kind in input_types):
                # A command's level is authoritative. A player's nullable
                # entity or another dimension on the same server is not.
                result = [] if len(command_indices) != 1 else [
                    path for path in result
                    if path["input_index"] == command_indices[0]
                    and path["return_type"] == "long"
                    and len(path["symbol_refs"]) >= 2
                    and (member := self.symbols[path["symbol_refs"][0]]).get("name")
                        in {"getLevel", "getWorld"}
                    and member.get("return_type") in _LEVELS
                ]
                if result:
                    # A direct level getter dominates redundant traversal
                    # through that same level's data wrapper.
                    shortest = len(result[0]["symbol_refs"])
                    result = [path for path in result if len(path["symbol_refs"]) == shortest]
        self._plans[identity] = result
        return result


def bind_runtime_sources(behavior, bindings, planner, events):
    """Require the intersection of sources on one actual callback ABI."""
    names = tuple(dict.fromkeys(behavior.get("runtime_state_reads", ())))
    # World-state names are semantic requests, not executable sources.
    # Requiring an LLM-produced `binding=world_state` *before* looking up
    # real callback receiver APIs makes an actual target method invisible
    # whenever its planning tag was omitted. The symbol graph, not this
    # worksheet label, is authority: discover complete inspected paths for
    # every declared runtime read, then require a concrete path for *each*
    # name on one registered callback. Explicit verified_symbol_ref pins
    # still narrow the result; a contradictory binding is rejected.
    unsupported = [
        name for name in names
        if isinstance(bindings.get(name), dict)
        and bindings[name].get("binding") not in (None, "world_state")
    ]
    if unsupported:
        raise RuleMissingRuntimeProducer(behavior.get("behavior_id", ""), [
            {"name": name, "reason": "runtime_binding_namespace_conflict"}
            for name in unsupported])
    per_event, eligible, available = {}, [], set()
    for event in events:
        sources = {}
        for name in names:
            paths = planner.plans(name, event.get("parameters", ()))
            declared = (bindings.get(name) or {}).get("verified_symbol_ref")
            if declared:
                paths = [path for path in paths if path["symbol_refs"] == [declared]]
            sources[name] = paths
            if paths:
                available.add(name)
        if all(sources.values()):
            eligible.append(event)
            per_event[event["event_id"]] = sources
    if names and not eligible:
        missing = [name for name in names if name not in available]
        reason = ("no_inspected_semantic_source" if missing
                  else "no_single_callback_supplies_required_sources")
        raise RuleMissingRuntimeProducer(behavior.get("behavior_id", ""), [
            {"name": name, "reason": reason,
             "required_action": "implement an observer on the producing runtime owner"}
            for name in (missing or names)])
    return eligible, per_event


def path_symbols(path):
    yield from path["symbol_refs"]
    yield from filter(None, path.get("argument_getters", ()))


def _accessible_paths(program, paths):
    for path in paths:
        try:
            for ref in path_symbols(path):
                program.checker.symbol(ref)
        except ValueError:
            continue
        yield path


def _preferred_paths(program, name, paths):
    """Preserve all words in an exact accessor before broad semantic matching.

    An inherited method and its override denote one Java invocation when
    receiver, signature and operands are identical.
    """
    available = list(_accessible_paths(program, paths))
    exact, related = {}, []
    words = _canonical_words(name)
    for path in available:
        if len(path["symbol_refs"]) != 1 or path.get("entity_owner"):
            continue
        symbol = program.symbols[path["symbol_refs"][0]]
        if symbol["kind"] != "METHOD":
            continue
        method = symbol["name"]
        tokens = _canonical_words(method)
        if tokens[:1] in {("get",), ("is",), ("read",)}:
            tokens = tokens[1:]
        if tokens == words:
            receiver = path["input_index"]
            signature = (receiver, symbol["owner"] if receiver is None else None,
                         method, tuple(parameter_types(symbol)), symbol["return_type"],
                         tuple(path.get("argument_indices", ())), tuple(path.get("argument_getters", ())))
            exact.setdefault(signature, path)
        elif observation_words(method) == observation_words(name):
            related.append(path)
    return list(exact.values()) or related or available


def _read_operands(program, choice, shared, require_receiver):
    indices = choice.get("argument_indices", ())
    getters = choice.get("argument_getters", [None] * len(indices))
    operands = []
    for index, getter in zip(indices, getters, strict=True):
        value = program.inputs[index]
        if getter:
            require_receiver(value)
            identity = (index, (getter,), ())
            if identity not in shared:
                shared[identity] = program.value(
                    "call", [value], symbol_ref=getter, purpose="Callback argument")
            value = shared[identity]
        if program.kind(value) not in PRIMITIVES:
            require_receiver(value)
        operands.append(value)
    return operands


def materialize_runtime_sources(router, program, source_plans):
    """Emit whole typed paths; only ambiguous complete paths need a model choice."""
    values, selected, shared, guarded = {}, {}, {}, set()
    guards = []

    def require_receiver(ref):
        if ref in guarded:
            return
        guarded.add(ref)
        null = program.value("literal", type=program.kind(ref), value=None)
        guards.append(program.value("binary", [ref, null], operator="!=",
                                    purpose="Runtime source receiver exists"))

    for name, paths in source_plans.items():
        paths = _preferred_paths(program, name, paths)
        choice = paths[0] if len(paths) == 1 else None
        for offset in range(0, len(paths), PAGE_SIZE) if choice is None else ():
            page = {"p" + str(i): path for i, path in enumerate(paths[offset:offset + PAGE_SIZE])}
            key = choose_rule_data(router, "rule_runtime_source", {
                "behavior": program.behavior, "source_name": name,
                "paths": [{"id": key, **path} for key, path in page.items()],
                "later_paths": len(paths) - offset - len(page)},
                {"source_id": {"type": "string", "enum": [
                    *page, "unavailable", *(["next_page"] if offset + PAGE_SIZE < len(paths) else [])]}},
                "Choose one COMPLETE inspected observation path for this exact concept. "
                "The host emits every receiver and call. Select unavailable if none "
                "represents the original behavior. No Java or API search.")["source_id"]
            if key == "unavailable":
                break
            if key != "next_page":
                choice = page[key]
                break
        if choice is None:
            raise RuleMissingRuntimeProducer(program.behavior.get("behavior_id", ""), [
                {"name": name, "reason": "no_selected_complete_runtime_source"}])
        input_index = choice["input_index"]
        value = program.inputs[input_index] if input_index is not None else None
        operands = _read_operands(program, choice, shared, require_receiver)
        if value is not None and operands:
            # Parameterized instance paths are one exact admitted call.
            # Never silently apply one argument list to an intermediate getter.
            if len(choice["symbol_refs"]) != 1 or value in operands:
                raise ValueError("RULE_OBSERVATION_ARGUMENT_PATH_INVALID")
        prefix = ()
        for ref in choice["symbol_refs"]:
            symbol = program.symbols[ref]
            # Guard the initial callback receiver too. Guarding only after
            # the first dereference still evaluates a nullable input before
            # any of the later checks can run. Static producers have no
            # instance receiver and are deliberately exempt.
            if (value is not None
                    and not (symbol.get("static") or int(symbol.get("access", 0)) & 8)):
                require_receiver(value)
            prefix = (*prefix, ref)
            identity = (choice["input_index"], prefix, tuple(operands))
            if identity not in shared:
                if is_inspected_noun_navigation(symbol, program.symbols):
                    if value is None or len(prefix) == len(choice["symbol_refs"]):
                        raise RuleMissingRuntimeProducer(
                            program.behavior.get("behavior_id", ""),
                            [{"name": name, "reason": "incomplete_noun_navigation"}])
                    shared[identity] = program.observation_navigation(
                        ref, value, purpose="Runtime receiver: " + name)
                else:
                    shared[identity] = program.value(
                        "call" if symbol["kind"] == "METHOD" else "field",
                        [value, *operands] if value is not None else operands,
                        symbol_ref=ref, purpose="Runtime read: " + name)
            value = shared[identity]
        if choice.get("entity_owner"):
            require_receiver(value)
            value = program.value("entity_presence", [value], entity_owner=choice["entity_owner"],
                                  purpose="Runtime read: " + name)
        values[name] = value
        selected[name] = choice
    program.behavior["runtime_source_values"] = values
    program.behavior["runtime_source_guards"] = guards
    return values, selected
