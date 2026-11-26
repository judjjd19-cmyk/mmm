"""Small semantic decisions over host-owned values and inspected API pages."""
from __future__ import annotations

import re
import hashlib
import json

from .host_rule_observation import PAGE_SIZE, choose_rule_data
from .java_operation_ir import PRIMITIVES, parameter_types


_TYPES = ("boolean", "int", "long", "double", "java.lang.String")
_BINARY = ("+", "-", "*", "/", "%", "==", "!=", "<", "<=", ">", ">=", "&&", "||", "&", "|", "^")
_INSTRUCTION = (
    "Implement only the current rule subgoal using host-owned typed values. "
    "Choose one operation or existing value ID. No Java expressions, names, "
    "declarations or statements. Build intermediates before using them. "
    "Preserve the original behavior including every OR branch and state obligation. "
    "A true constant, arbitrary API call or callback return cannot substitute "
    "for the original gameplay condition/effects. The host checks types and "
    "assembles all syntax; it retains older values and shows bounded pages."
)


class RuleAuthor:
    def __init__(self, router, program, *, data_pages=None):
        self.router, self.p = router, program
        self.decisions = 0
        self.phase = "predicate"
        self.data_pages = dict(data_pages or {})
        # The symbol table can contain 870k+ entries. Resolve each bound
        # semantic receiver menu once, not on every model decision.
        self._semantic_runtime_cache = {}

    def ask(self, name, purpose, properties, **context):
        self.decisions += 1
        if self.decisions > 512:
            raise ValueError("RULE_DECISION_BUDGET: " + str(self.p.behavior.get("behavior_id")))
        menu = self.p.menu()
        return choose_rule_data(self.router, name, {
            "behavior": self.p.behavior, "subgoal": purpose,
            "recent_values": menu[-PAGE_SIZE:], "value_count": len(menu),
            "runtime_sources": [{"name": key, "id": ref, "type": self.p.kind(ref)}
                                for key, ref in self.p.behavior.get("runtime_source_values", {}).items()],
            "decision": self.decisions,
            "data_catalog": [{"id": key, "meaning": "Authoritative planning/prerequisite data"}
                             for key in sorted(self.data_pages)], **context,
        }, properties, _INSTRUCTION)

    def data_value(self, purpose):
        data_id = self.ask("rule_data_page", purpose,
            {"data_id": {"type": "string", "enum": sorted(self.data_pages)}})["data_id"]
        pending, scalars = [("", self.data_pages[data_id])], []
        while pending:
            path, value = pending.pop()
            if isinstance(value, dict):
                pending.extend((path + "/" + str(key).replace("~", "~0").replace("/", "~1"), value[key])
                               for key in reversed(sorted(value)))
            elif isinstance(value, (list, tuple)):
                pending.extend((path + "/" + str(i), value[i]) for i in reversed(range(len(value))))
            elif type(value) in {bool, int, float, str}:
                scalars.append((path, value))
        for offset in range(0, len(scalars), PAGE_SIZE):
            page = {"d" + str(i): entry for i, entry in enumerate(scalars[offset:offset + PAGE_SIZE])}
            selected = self.ask("rule_data_value", purpose,
                {"field_id": {"type": "string", "enum": [*page, "next_page"]}},
                data_id=data_id, fields=[{"id": key, "pointer": path, "value": value}
                                        for key, (path, value) in page.items()])["field_id"]
            if selected == "next_page":
                continue
            pointer, value = page[selected]
            kind = ("boolean" if type(value) is bool else "java.lang.String" if type(value) is str
                    else "double" if type(value) is float else "int" if -(2**31) <= value < 2**31 else "long")
            key = self.p.value("literal", type=kind, value=value, purpose=data_id + pointer)
            self.p.ir.append({"value_ref": key, "data_origin": {"data_id": data_id, "pointer": pointer,
                "sha256": hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()}})
            return key
        raise ValueError("RULE_DATA_VALUE_REQUIRED: " + data_id)

    def ref(self, purpose, *, expected=None, candidates=None, depth=0,
            allow_build=False):
        keys = [row["id"] for row in self.p.menu()
                if (expected is None or self.p.checker.assignable(row["type"], expected))
                and (candidates is None or row["id"] in candidates)]
        if not keys:
            if candidates is not None and not allow_build:
                raise ValueError("RULE_COMPATIBLE_OPERAND_REQUIRED: " + purpose)
            return self.value(purpose, expected=expected, depth=depth + 1)
        for offset in range(0, len(keys), PAGE_SIZE):
            page = keys[offset:offset + PAGE_SIZE]
            options = [*page, *( ["next_page"] if offset + len(page) < len(keys) else []),
                       *( ["build"] if candidates is None or allow_build else [])]
            key = self.ask("rule_operand", purpose,
                {"value_ref": {"type": "string", "enum": options}},
                expected_type=expected,
                values=[row for row in self.p.menu() if row["id"] in page])["value_ref"]
            if key == "build":
                return self.value(purpose, expected=expected, depth=depth + 1)
            if key != "next_page":
                return key
        raise ValueError("RULE_OPERAND_REQUIRED: " + purpose)

    def symbol(self, purpose, kind, *, effect=False):
        for _search in range(3):
            query = self.ask("rule_api_query", purpose, {
                "query": {"type": "string", "minLength": 1, "maxLength": 120}},
                instruction="Describe the required API operation/type in a few search words.")["query"]
            # Match whole semantic tokens in callable member names, not
            # arbitrary substrings of package prefixes. Previously a query
            # containing "in" matched unrelated "minecraft" and "inventory"
            # APIs, which made a valid but meaningless call look relevant.
            def tokens(value):
                split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(value))
                return set(re.findall(r"[a-z]{3,}", split.lower()))
            words = tokens(query)
            if not words:
                continue
            pool = []
            for key, row in self.p.symbols.items():
                if row.get("kind") != kind:
                    continue
                name_words = tokens(row.get("name", ""))
                owner_words = tokens(row.get("owner", ""))
                overlap = len(name_words & words)
                if kind == "CONSTRUCTOR":
                    overlap += len(owner_words & words)
                if not overlap:
                    continue
                if not self._source_query_allowed(row):
                    continue
                score = overlap
                if (kind != "CONSTRUCTOR"
                        and not (row.get("static") or int(row.get("access", 0)) & 8)):
                    if not any(self.p.checker.assignable(value["type"], row["owner"])
                               for key2, value in self.p.values.items() if key2 in self.p.active):
                        continue
                if effect and str(row.get("name", "")).startswith(("get", "is", "has", "can", "should", "read", "peek")):
                    continue
                try:
                    self.p._symbol(key, effect=effect, constructor=kind == "CONSTRUCTOR")
                except ValueError:
                    continue
                pool.append((-score, str(row.get("name")), key, row))
            pool.sort(key=lambda item: item[:3])
            if not pool:
                continue
            retry = False
            for offset in range(0, len(pool), PAGE_SIZE):
                page = pool[offset:offset + PAGE_SIZE]
                index = {"s" + str(i): (key, row) for i, (_, _, key, row) in enumerate(page)}
                selected = self.ask("rule_api_page", purpose,
                    {"symbol": {"type": "string", "enum": [*index, "next_page", "search_again"]}},
                    query=query, symbols=[{
                        "id": key, "owner": row["owner"], "name": row.get("name"),
                        "parameters": parameter_types(row), "returns": row.get("return_type"),
                        "static": bool(row.get("static")),
                    } for key, (_ref, row) in index.items()],
                    remaining=len(pool) - offset - len(page))["symbol"]
                if selected == "search_again":
                    retry = True
                    break
                if selected != "next_page":
                    return index[selected]
            if not retry:
                break
        # A prose search for "membership"/"lookup" cannot be expected to
        # match the inspected Java names contains()/containsKey(). Resolve
        # callable capabilities from the types of *already materialized runtime
        # values* before declaring the source unavailable. This is independent
        # of gameplay vocabulary and does not fabricate Java APIs.
        if (not effect and self.phase == "predicate"
                and self.p.behavior.get("runtime_source_values")):
            resolved = self._typed_runtime_symbol(purpose, kind)
            if resolved is not None:
                return resolved
        raise ValueError("RULE_CHECKED_CAPABILITY_REQUIRED: " + purpose)

    def _typed_runtime_symbol(self, purpose, kind):
        """Offer all ABI-checked calls reachable from actual bound runtime types.

        Model-authored semantic search may have no lexical overlap with Java
        member names. A typed source menu is therefore constructed from the
        already known receivers, argument values, and immutable symbol index.
        No candidate is executable unless the ordinary JavaOperations checker
        admits its owner, access, read-only behavior, arity, and arguments.
        """
        if kind not in {"METHOD", "FIELD"}:
            return None
        runtime = self.p.behavior.get("runtime_source_values") or {}
        grounded = set(runtime.values())
        active = {
            ref: value for ref, value in self.p.values.items()
            if ref in self.p.active
        }
        receiver_types = {
            value["type"] for ref, value in active.items()
            if value["type"] not in PRIMITIVES
            and (ref in grounded or self._runtime_grounded(ref))
        }
        if not receiver_types:
            return None

        # Enumerate actual inspected inheritance, not a guessed classpath
        # package or a substring of a textual gameplay description.
        owners = set()
        pending = list(receiver_types)
        while pending:
            owner = pending.pop()
            if owner in owners:
                continue
            owners.add(owner)
            record = self.p.symbols.get(owner, {})
            pending.extend(
                parent for parent in (
                    record.get("superclass"), *(record.get("interfaces") or ())
                ) if isinstance(parent, str) and parent not in owners
            )

        runtime_names = {
            ref: name for name, ref in runtime.items() if ref in active
        }
        candidates = []
        for ref, row in self.p.symbols.items():
            if row.get("kind") != kind or row.get("owner") not in owners:
                continue
            if row.get("static") or int(row.get("access", 0)) & 8:
                continue
            if not self._source_query_allowed(row):
                continue
            receivers = [
                key for key, value in active.items()
                if value["type"] not in PRIMITIVES
                and (key in grounded or self._runtime_grounded(key))
                and self.p.checker.assignable(value["type"], row["owner"])
            ]
            if not receivers:
                continue
            arguments = []
            if kind == "METHOD":
                from .host_rule_source_plan import is_inspected_read_query
                if not is_inspected_read_query(row):
                    continue
                for parameter in parameter_types(row):
                    choices = [
                        key for key, value in active.items()
                        if self.p.checker.assignable(value["type"], parameter)
                    ]
                    if not choices:
                        break
                    arguments.append(choices)
                else:
                    pass
                if len(arguments) != len(parameter_types(row)):
                    continue
            if row.get("return_type") in {None, "void"}:
                continue
            try:
                self.p._symbol(ref)
            except ValueError:
                continue
            # A result with a named bound runtime receiver remains a real
            # observation; the final trigger dependency proof is still required.
            candidates.append((ref, row, receivers, arguments))

        # Prefer methods with explicit, typed runtime inputs over unrelated
        # zero-argument observations, but do not remove any executable option.
        # Every entry is checked and paginated rather than truncated.
        candidates.sort(key=lambda item: (
            0 if item[3] else 1,
            str(item[1].get("name") or ""),
            str(item[1].get("owner") or ""),
            str(item[0]),
        ))
        for offset in range(0, len(candidates), PAGE_SIZE):
            page = candidates[offset:offset + PAGE_SIZE]
            index = {
                "s" + str(i): (ref, row)
                for i, (ref, row, _receivers, _args) in enumerate(page)
            }
            selectable = [*index]
            if offset + PAGE_SIZE < len(candidates):
                selectable.append("next_page")
            chosen = self.ask(
                "rule_runtime_typed_api_page", purpose,
                {"symbol": {"type": "string", "enum": selectable}},
                typed_candidates=[{
                    "id": f"s{i}",
                    "symbol_ref": ref,
                    "owner": row["owner"],
                    "name": row.get("name"),
                    "returns": row.get("return_type"),
                    "receivers": [{
                        "value_ref": value, "type": active[value]["type"],
                        "source": runtime_names.get(value, ""),
                    } for value in receivers],
                    "arguments": [[{
                        "value_ref": value, "type": active[value]["type"],
                        "source": runtime_names.get(value, ""),
                    } for value in choices] for choices in arguments],
                } for i, (ref, row, receivers, arguments) in enumerate(page)],
                remaining=len(candidates) - offset - len(page),
                instruction=(
                    "Select an existing inspected runtime method or field "
                    "whose declared argument types and return value implement "
                    "the original condition. Select next_page to inspect "
                    "other candidates. No invented API names or Java code."
                ),
            )["symbol"]
            if chosen != "next_page":
                return index[chosen]
        return None

    def _source_query_allowed(self, row):
        """Inspect a pinned source object without reopening callback discovery."""
        if self.phase != "predicate" or not self.p.behavior.get("runtime_source_values"):
            return True
        if (row.get("owner") in self.p.state_owners
                and str(row.get("name", "")).startswith("readState_")):
            return True
        if (row.get("kind") not in {"METHOD", "FIELD"}
                or row.get("static") or int(row.get("access", 0)) & 8
                or row.get("name") == "getClass"
                or str(row.get("owner", "")).startswith((
                    "java.lang.Class", "java.lang.reflect.", "java.lang.invoke."))):
            return False
        return any(self._runtime_grounded(ref)
                   and self.p.checker.assignable(self.p.kind(ref), row["owner"])
                   for ref in self.p.active if self.p.kind(ref) not in PRIMITIVES)

    def operands(self, row, purpose, *, constructor=False, depth=0):
        refs = []
        if not constructor and not row.get("static"):
            refs.append(self.ref("Receiver for " + purpose, expected=row["owner"], depth=depth))
        for index, kind in enumerate(parameter_types(row)):
            refs.append(self.ref("Argument " + str(index) + " for " + purpose,
                                 expected=kind, depth=depth))
        return refs

    def _checked_observation_candidates(self, purpose):
        """Find callable runtime observations from actual callback input types.

        Searching the whole classpath for model-authored prose (e.g. an alien
        encounter) cannot reliably recover getGameTime/isReady. Build a short
        typed menu from methods/fields on callback receiver owners and their
        inspected superclasses; the model selects an existing symbol ID.
        """
        receivers = [(key, self.p.values[key]["type"])
                     for key in self.p.active
                     if self.p.values[key]["type"] not in PRIMITIVES]
        available_owners = set()
        for _ref, kind in receivers:
            pending = [kind]
            while pending:
                current = pending.pop()
                if current in available_owners:
                    continue
                available_owners.add(current)
                record = self.p.symbols.get(current, {})
                pending.extend(item for item in (
                    record.get("superclass"), *(record.get("interfaces") or ())
                ) if item)
        wanted = set(re.findall(r"[a-z]{3,}", re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])", " ", purpose).lower()))
        # A repeated Java getter with the same receiver is not a new
        # observation. Reuse its existing value through 'use'; do not let a
        # 9B model append 48 identical isPvpAllowed() nodes as fake progress.
        observed = {(node["attributes"].get("symbol_ref"), tuple(node["input_refs"]))
                    for node in self.p.checker.nodes.values()
                    if node["op"] in {"call", "field"}}
        required = set(self.p.behavior.get("verified_runtime_observers", {}).values())
        pending_name = self.p.behavior.get("required_runtime_observation_name")
        semantic_choices = None
        if pending_name:
            if pending_name not in self._semantic_runtime_cache:
                from .host_rule_provenance import semantic_runtime_candidates
                self._semantic_runtime_cache[pending_name] = set(
                    semantic_runtime_candidates(
                        [pending_name], self.p.symbols,
                        [self.p.values[key]["type"] for key in self.p.inputs]
                    )[pending_name])
            semantic_choices = self._semantic_runtime_cache[pending_name]
        pool = []
        for key, row in self.p.symbols.items():
            if not self._source_query_allowed(row):
                continue
            if required and not self.p.behavior.get("runtime_source_values") and key not in required:
                continue
            if semantic_choices is not None and key not in semantic_choices:
                continue
            kind = row.get("kind")
            if kind not in {"METHOD", "FIELD"}:
                continue
            owner = row.get("owner", "")
            name = str(row.get("name") or "")
            static = bool(row.get("static") or int(row.get("access", 0)) & 8)
            state_read = static and name.startswith("readState_") and owner in self.p.state_owners
            if not state_read and (static or owner not in available_owners):
                continue
            if kind == "METHOD":
                if parameter_types(row) or not name.startswith((
                    "get", "is", "has", "can", "should", "read", "peek"
                )):
                    continue
            result = row.get("return_type")
            if result not in {"boolean", "int", "long", "float", "double",
                              "java.lang.String"}:
                continue
            try:
                self.p._symbol(key)
            except ValueError:
                continue
            receiver = None
            if not static:
                receiver = next((ref for ref, value_type in receivers
                                 if self.p.checker.assignable(value_type, owner)), None)
                if receiver is None:
                    continue
            operand_refs = () if receiver is None else (receiver,)
            if (key, operand_refs) in observed:
                continue
            label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()
            score = len(set(re.findall(r"[a-z]{3,}", label)) & wanted)
            pool.append((-score, 0 if result == "boolean" else 1,
                         name, str(key), receiver, kind, result, owner))
        pool.sort()
        return [{"symbol_ref": reference, "receiver": receiver,
                 "op": "call" if kind == "METHOD" else "field",
                 "name": name, "owner": owner, "return_type": result}
                for _score, _preferred, name, reference, receiver, kind, result, owner
                in pool[:PAGE_SIZE * 8]]

    def _observe(self, purpose):
        options = self._checked_observation_candidates(purpose)
        if not options:
            raise ValueError("RULE_CHECKED_OBSERVATION_UNAVAILABLE: " + purpose)
        for offset in range(0, len(options), PAGE_SIZE):
            page = options[offset:offset + PAGE_SIZE]
            entries = {"o" + str(i): row for i, row in enumerate(page)}
            selected = self.ask("rule_checked_observation", purpose, {
                "observation_id": {"type": "string",
                    "enum": [*entries, *(
                        ["next_page"] if offset + PAGE_SIZE < len(options) else [])]}
            }, candidates=[{"id": key, **row} for key, row in entries.items()],
                remaining=len(options) - offset - len(page))["observation_id"]
            if selected != "next_page":
                item = entries[selected]
                refs = [] if item["receiver"] is None else [item["receiver"]]
                return self.p.value(item["op"], refs,
                    symbol_ref=item["symbol_ref"], purpose=item["name"])
        raise ValueError("RULE_CHECKED_OBSERVATION_UNAVAILABLE: " + purpose)

    def _complete_runtime_predicate(self, purpose):
        """Construct whole, checked boolean calls from bound runtime sources.

        A small model cannot progress by appending v1 == v1 indefinitely.
        This path discovers executable read-only operations from the selected
        callback's types and binds ALL arguments before asking for a choice.
        """
        from itertools import product
        from .host_rule_provenance import (
            RuleMissingRuntimeProducer, observation_words,
        )
        from .host_rule_source_plan import is_inspected_read_query

        sources = self.p.behavior.get("runtime_source_values") or {}
        if len(sources) < 2:
            return None
        bound = {ref: name for name, ref in sources.items()
                 if ref in self.p.active and ref in self.p.values}
        required_words = observation_words(self.p.behavior.get("trigger"))
        required_refs = {ref for ref, name in bound.items()
                         if (words := observation_words(name))
                         and words <= required_words}
        # A whole route must consume actual callback-bound values, never
        # arbitrary planned literals or the previous failed comparison tree.
        active = {ref: self.p.values[ref] for ref in bound}
        owners, pending = set(), [
            value["type"] for value in active.values()
            if value["type"] not in PRIMITIVES
        ]
        while pending:
            owner = pending.pop()
            if owner in owners:
                continue
            owners.add(owner)
            record = self.p.symbols.get(owner, {})
            pending.extend(x for x in (
                record.get("superclass"), *(record.get("interfaces") or ())
            ) if isinstance(x, str) and x not in owners)

        provenance = self.p.behavior.get("runtime_value_type_evidence") or {}
        from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT

        routes = []
        for signature, row in self.p.symbols.items():
            if (row.get("kind") not in {"METHOD", "FIELD"}
                    or row.get("owner") not in owners
                    or row.get("return_type") != "boolean"
                    or row.get("static") or int(row.get("access", 0)) & 8
                    or not self._source_query_allowed(row)):
                continue
            if (row["kind"] == "METHOD"
                    and not is_inspected_read_query(row)):
                continue
            receivers = [
                key for key, value in active.items()
                if value["type"] not in PRIMITIVES
                and self.p.checker.assignable(value["type"], row["owner"])
            ]
            formals = (parameter_types(row) if row["kind"] == "METHOD" else [])
            if len(formals) > 3:
                continue
            # A no-argument boolean on the receiver is not automatically a
            # condition on the requested data. World.isRaining() must not
            # satisfy stamina/sprint simply because World is grounded.
            # Such reads must be selected as an explicitly pinned observer
            # BEFORE this predicate composer, not guessed as a relation.
            pinned_relation = signature in set(
                (self.p.behavior.get("verified_runtime_observers") or {}).values()
            )
            # Collection membership has a host-checked receiver/key ABI.
            # For every OTHER boolean API, require its own semantic concept
            # to be present in the actual trigger or named bound sources,
            # rather than accepting any type-correct boolean in the JVM.
            # The complete method remains a candidate, not runtime proof.
            owned_words = observation_words(self.p.behavior.get("trigger"))
            for bound_name in sources:
                owned_words.update(observation_words(bound_name))
            relation_words = observation_words(row.get("name"))
            collection_relation = (
                row.get("name") in {"contains", "containsKey"}
                and row.get("owner") in {
                    "java.util.Set", "java.util.List", "java.util.Map"}
            )
            if not pinned_relation and (
                not formals
                or (not collection_relation
                    and (not relation_words
                         or not relation_words <= owned_words))
            ):
                continue
            pools = [[key for key, value in active.items()
                      if self.p.checker.assignable(value["type"], formal)]
                     for formal in formals]
            if any(not pool for pool in pools) or not receivers:
                continue
            try:
                self.p._symbol(signature)
            except ValueError:
                continue
            operation = "call" if row["kind"] == "METHOD" else "field"
            for receiver in receivers:
                metadata = provenance.get(bound.get(receiver), {})
                if metadata.get("source_contract") == CLOCK_SCHEDULE_CONTRACT:
                    # Cyclic time data has a dedicated checked recurrence ABI,
                    # not Map.containsKey(any Object) semantics.
                    continue
                for args in product(*pools):
                    # Collection methods can accept Object while the actual
                    # authored immutable keys are String/Long/etc. Enforce
                    # the concrete recorded data types, not Java erasure.
                    method = row.get("name")
                    if args and method in {"contains", "containsKey"}:
                        actual = active[args[0]]["type"]
                        receiver_type = active[receiver]["type"]
                        if (method == "containsKey"
                                and self.p.checker.subtype(
                                    receiver_type, "java.util.Map")
                                and metadata.get("key_types")
                                and not self.p.checker.assignable(
                                    actual, "java.lang.String")):
                            continue
                        items = metadata.get("item_types") or []
                        if (method == "contains"
                                and (self.p.checker.subtype(
                                    receiver_type, "java.util.Set")
                                    or self.p.checker.subtype(
                                        receiver_type, "java.util.List"))
                                and items
                                and not any(self.p.checker.assignable(
                                    actual, kind) for kind in items)):
                            continue
                    refs = [receiver, *args]
                    if (len(set(refs)) != len(refs)
                            or required_refs and not required_refs <= set(refs)):
                        continue
                    try:
                        if self.p._infer(
                            operation, refs, {"symbol_ref": signature}
                        ) != "boolean":
                            continue
                    except ValueError:
                        continue
                    routes.append({
                        "symbol_ref": signature,
                        "operation": operation,
                        "input_refs": refs,
                        "owner": row["owner"],
                        "name": row.get("name"),
                        "receives": bound.get(receiver),
                        "arguments": [bound.get(ref) for ref in args],
                        "parameter_types": list(formals),
                    })
        if not routes:
            if any(
                row.get("key_types") or row.get("item_types")
                or row.get("source_contract") == CLOCK_SCHEDULE_CONTRACT
                for row in provenance.values()
            ):
                from .host_rule_provenance import RuleMissingRuntimeProducer
                raise RuleMissingRuntimeProducer(
                    self.p.behavior.get("behavior_id"), [{
                        "name": ", ".join(sources),
                        "reason": "no_type_compatible_collection_predicate",
                    }],
                )
            return None
        routes.sort(key=lambda item: (
            -sum(bool(v) for v in [item["receives"], *item["arguments"]]),
            str(item["owner"]), str(item["name"]),
            str(item["symbol_ref"]), tuple(item["input_refs"]),
        ))
        for offset in range(0, len(routes), PAGE_SIZE):
            page = routes[offset:offset + PAGE_SIZE]
            indexed = {"r" + str(i): row for i, row in enumerate(page)}
            selectable = [*indexed]
            if offset + PAGE_SIZE < len(routes):
                selectable.append("next_page")
            else:
                selectable.append("source_required")
            choice = self.ask(
                "rule_grounded_runtime_predicate", purpose,
                {"route_id": {"type": "string", "enum": selectable}},
                routes=[{"id": key, **value} for key, value in indexed.items()],
                remaining=len(routes) - offset - len(page),
                instruction=(
                    "Select a complete checked runtime observation matching "
                    "the actual trigger and preconditions. Do not choose "
                    "an unrelated boolean API. source_required means no "
                    "listed candidate implements the real condition."
                ),
            )["route_id"]
            if choice == "source_required":
                raise RuleMissingRuntimeProducer(
                    self.p.behavior.get("behavior_id"), [{
                        "name": ", ".join(sources),
                        "reason": "no_semantically_valid_checked_predicate",
                    }],
                )
            if choice == "next_page":
                continue
            route = indexed[choice]
            result = self.p.value(
                route["operation"], route["input_refs"],
                symbol_ref=route["symbol_ref"], purpose=purpose,
            )
            if not self._runtime_grounded(result):
                raise ValueError("RULE_PREDICATE_SOURCE_NOT_GROUNDED")
            return result
        return None

    def _runtime_grounded(self, key):
        """Require a checked runtime observation in the completed trigger DAG.

        Constants and arbitrary planned data cannot be used to certify a
        gameplay trigger. A verified instance API read, a typed state read, or
        a primitive callback input grounds an expression; derived arithmetic
        inherits that provenance, even through a comparison.
        """
        bound = self.p.behavior.get("runtime_source_values")
        if bound:
            from .host_rule_provenance import expression_dependencies
            return bool(set(bound.values()) & expression_dependencies(self.p, key))
        verified = set(self.p.behavior.get("verified_runtime_observers", {}).values())
        seen = set()

        def walk(ref):
            if ref in seen:
                return False
            seen.add(ref)
            node = self.p.checker.nodes[ref]
            operation = node["op"]
            if operation == "parameter":
                return not verified and self.p.kind(ref) in PRIMITIVES
            if operation in {"call", "field", "array_get"}:
                signature = node.get("attributes", {}).get("symbol_ref")
                if signature is not None:
                    api = self.p.checker.symbol(signature)
                    if api.get("kind") in {"METHOD", "FIELD"}:
                        static = bool(api.get("static") or int(api.get("access", 0)) & 8)
                        if verified:
                            if signature in verified:
                                return True
                        elif not static or api.get("name", "").startswith("readState_"):
                            return True
                if operation == "array_get":
                    return any(walk(child) for child in node.get("input_refs", ()))
            return any(walk(child) for child in node.get("input_refs", ()))

        return walk(key)

    def _literal(self, purpose, expected):
        # A literal does not create or observe a runtime object. Offering the
        # current ServerLevel/Player input type as a literal produced 48
        # ServerLevel=null responses for a required boolean predicate.
        # A specified type is a hard constraint, not merely the first option.
        options = list(_TYPES) if expected is None else [
            kind for kind in dict.fromkeys([expected, *_TYPES])
            if self.p.checker.assignable(kind, expected)
        ]
        if not options:
            raise ValueError("RULE_LITERAL_TYPE_UNAVAILABLE: " + str(expected))
        kind = self.ask("rule_literal_type", purpose,
            {"type": {"type": "string", "enum": options}})["type"]
        bits = {"byte": 8, "short": 16, "int": 32, "long": 64}.get(kind)
        schema = ({"type": "boolean"} if kind == "boolean" else
                  {"anyOf": [{"type": "string", "maxLength": 512}, {"type": "null"}]} if kind == "java.lang.String" else
                  {"type": "string", "minLength": 1, "maxLength": 1} if kind == "char" else
                  {"type": "number"} if kind in {"float", "double"} else
                  {"type": "integer", "minimum": -(2 ** (bits - 1)), "maximum": 2 ** (bits - 1) - 1}
                  if bits else {"type": "null"})
        literal = self.ask("rule_literal", purpose, {"value": schema})["value"]
        return self.p.value("literal", type=kind, value=literal, purpose=purpose)

    def _value_checkpoint(self):
        # A failed recursive operand build is not a completed typed value.
        # Keep all previously accepted nodes, but make this operation atomic.
        p = self.p
        return (set(p.values), set(p.active), len(p.ir),
                {scope: list(values) for scope, values in p.scope_values.items()},
                set(p.read_states))

    def _restore_value_checkpoint(self, checkpoint):
        values, active, ir_size, scopes, reads = checkpoint
        p = self.p
        for ref in set(p.values) - values:
            del p.values[ref]
            p.checker.nodes.pop(ref, None)
            p.checker.types.pop(ref, None)
        p.active.clear()
        p.active.update(active)
        del p.ir[ir_size:]
        p.scope_values.clear()
        p.scope_values.update(scopes)
        p.read_states.clear()
        p.read_states.update(reads)

    def value(self, purpose, *, expected=None, depth=0, require_grounded=False):
        if depth > 8:
            raise ValueError("RULE_VALUE_DEPTH: " + purpose)
        if (depth == 0 and require_grounded and expected == "boolean"
                and self.p.behavior.get("runtime_source_values")
                and (self.p.behavior.get("trigger")
                     or len(self.p.behavior["runtime_source_values"]) >= 2)):
            complete = self._complete_runtime_predicate(purpose)
            if complete is not None:
                return complete
            from .host_rule_provenance import (
                RuleMissingRuntimeProducer, observation_words,
            )
            # An already pinned boolean observation can itself be the
            # predicate, provided its named owner is required by the original
            # occurrence. Never open an unbounded free-operation fallback:
            # with no typed relation the model could guess isRaining(),
            # compare v1 with itself, or loop 48 calls for fake progress.
            trigger_words = observation_words(self.p.behavior.get("trigger"))
            directly_bound = [
                (name, ref) for name, ref in
                self.p.behavior["runtime_source_values"].items()
                if ref in self.p.active and self.p.kind(ref) == "boolean"
                and (words := observation_words(name))
                and words <= trigger_words
            ]
            if len(directly_bound) == 1:
                return directly_bound[0][1]
            raise RuleMissingRuntimeProducer(
                self.p.behavior.get("behavior_id"), [{
                    "name": ", ".join(
                        self.p.behavior["runtime_source_values"]),
                    "reason": "no_verified_trigger_relation",
                }],
            )
        diagnostic = ""
        rejected_operations = {}
        repeated_failure = {}
        for _step in range(48):
            usable = [row["id"] for row in self.p.menu()
                      if (expected is None or self.p.checker.assignable(row["type"], expected))
                      and (not require_grounded or self._runtime_grounded(row["id"]))]
            operations = ["call", "field", "binary", "unary", "ternary",
                          "array_get", "array_length", "cast"]
            if require_grounded and self.p.behavior.get("runtime_source_values"):
                operations = ["binary", "unary", "ternary", "array_get", "array_length", "cast"]
                if any(self.p.kind(ref) not in PRIMITIVES for ref in
                       self.p.behavior["runtime_source_values"].values()):
                    operations = ["call", "field", *operations]
            if require_grounded:
                if not self.p.behavior.get("runtime_source_values"):
                    operations.insert(0, "observe")
            else:
                operations = ["literal", *operations[:2], "new", *operations[2:]]
                if self.data_pages:
                    operations.append("data_value")
            if usable:
                operations.insert(0, "use")
            # Do not present a binary self-comparison when no second grounded
            # primitive operand exists. An unbound literal is not runtime
            # evidence and cannot create a real observation by itself.
            if require_grounded and self.p.behavior.get("runtime_source_values"):
                grounded = [row for row in self.p.menu()
                            if self._runtime_grounded(row["id"])]
                comparable = any(
                    a["id"] != b["id"]
                    and a["type"] in PRIMITIVES
                    and b["type"] in PRIMITIVES
                    and (self.p.checker.assignable(a["type"], b["type"])
                         or self.p.checker.assignable(b["type"], a["type"]))
                    for a in grounded for b in grounded
                )
                if not comparable:
                    operations = [kind for kind in operations
                                  if kind != "binary"]
            frontier = tuple(sorted(self.p.active))
            rejected = rejected_operations.setdefault(frontier, {})
            operations = [op for op in operations if op not in rejected]
            if not operations:
                raise ValueError("RULE_VALUE_UNFINISHED: " + purpose
                                 + "; RULE_VALUE_NONPROGRESS: " + repr(rejected))
            op = self.ask("rule_value_operation", purpose,
                {"operation": {"type": "string", "enum": operations}},
                expected_type=expected, last_diagnostic=diagnostic,
                **({"rejected_operations": rejected} if rejected else {}))["operation"]
            checkpoint = self._value_checkpoint()
            before_count = len(self.p.values)
            try:
                if op == "use":
                    chosen = self.ref(purpose, expected=expected, candidates=usable, depth=depth)
                    if chosen not in usable:
                        raise ValueError("RULE_VALUE_SELECTION_NOT_IN_CHECKED_FRONTIER")
                    return chosen
                if op == "observe":
                    self._observe(purpose)
                elif op == "literal":
                    self._literal(purpose, expected)
                elif op == "data_value":
                    self.data_value(purpose)
                elif op == "cast":
                    types = sorted({*(_TYPES[:-1]),
                                    *[row["type"] for row in self.p.menu()],
                                    *([expected] if expected and expected != "void" else [])})
                    target = self.ask("rule_cast_type", purpose,
                        {"type": {"type": "string", "enum": types}})["type"]
                    valid = [row["id"] for row in self.p.menu()
                             if self.p.checker.castable(row["type"], target)]
                    source = self.ref("Value to cast to " + target, candidates=valid, depth=depth)
                    self.p.value("cast", [source], type_ref=target, purpose=purpose)
                elif op in {"call", "field", "new"}:
                    reference, row = self.symbol(purpose, {"call": "METHOD", "field": "FIELD", "new": "CONSTRUCTOR"}[op])
                    refs = self.operands(row, purpose, constructor=op == "new", depth=depth)
                    self.p.value(op, refs, symbol_ref=reference, purpose=row.get("name", purpose))
                elif op in {"binary", "unary"}:
                    operator = self.ask("rule_" + op + "_operator", purpose,
                        {"operator": {"type": "string", "enum": list(_BINARY if op == "binary" else ("!", "-", "+", "~"))}})["operator"]
                    left = self.ref("Left operand of " + operator, depth=depth)
                    refs = [left]
                    if op == "binary":
                        valid = []
                        for row in self.p.menu():
                            try:
                                self.p._infer(op, [left, row["id"]], {"operator": operator})
                            except ValueError:
                                continue
                            valid.append(row["id"])
                        # A first-time binary expression can require a new
                        # literal or verified call even if no old RHS is usable.
                        right = self.ref("Right operand of " + operator,
                            expected=self.p.kind(left), candidates=valid,
                            depth=depth, allow_build=True)
                        refs.append(right)
                    self.p.value(op, refs, operator=operator, purpose=operator + " on " + ", ".join(refs))
                elif op == "ternary":
                    condition = self.ref("Selection condition", expected="boolean", depth=depth)
                    yes = self.ref("Value when condition is true", expected=expected, depth=depth)
                    no = self.ref("Value when condition is false", expected=self.p.kind(yes), depth=depth)
                    self.p.value(op, [condition, yes, no], purpose=purpose)
                else:
                    arrays = [row["id"] for row in self.p.menu() if row["type"].endswith("[]")]
                    array = self.ref("Array for " + purpose, candidates=arrays, depth=depth)
                    refs = [array]
                    if op == "array_get":
                        refs.append(self.ref("Array index", expected="int", depth=depth))
                    self.p.value(op, refs, purpose=purpose)
                if len(self.p.values) == before_count:
                    raise ValueError("RULE_VALUE_NO_NEW_TYPED_EXPRESSION")
                # Do not manufacture progress by appending the same typed
                # expression repeatedly. This applies within rule authoring;
                # separate native occurrence samples retain their own identity.
                old = checkpoint[0]
                fresh = set(self.p.values) - old
                def key(ref):
                    node = self.p.checker.nodes[ref]
                    return json.dumps([node["op"], node["input_refs"],
                                       node["typed_result"], node["attributes"]],
                                      sort_keys=True, default=str)
                prior = {key(ref) for ref in old}
                if fresh and all(key(ref) in prior for ref in fresh):
                    raise ValueError("RULE_VALUE_DUPLICATE_TYPED_EXPRESSION")
                diagnostic = ""
            except ValueError as exc:
                self._restore_value_checkpoint(checkpoint)
                diagnostic = str(exc)
                from .host_rule_provenance import RuleMissingRuntimeProducer
                if isinstance(exc, RuleMissingRuntimeProducer):
                    raise
                # Reject a repeatedly failed operation only on this exact
                # value frontier. A new proven operand opens it again.
                identity = (frontier, op, diagnostic)
                repeated_failure[identity] = repeated_failure.get(identity, 0) + 1
                # Changing only the diagnostic cannot reset the budget of
                # an unchanged value frontier.
                action_key = (frontier, op)
                repeated_failure[action_key] = repeated_failure.get(action_key, 0) + 1
                if repeated_failure[identity] >= 2 or repeated_failure[action_key] >= 3:
                    rejected[op] = diagnostic
                    diagnostic = "RULE_VALUE_NONPROGRESS: " + diagnostic
            except BaseException:
                self._restore_value_checkpoint(checkpoint)
                raise
        raise ValueError(
            "RULE_VALUE_UNFINISHED: " + purpose
            + "; RULE_VALUE_NO_COMPLETE_TYPED_PREDICATE: "
            + (diagnostic or "no complete predicate selected")
        )

    def _effect_checkpoint(self):
        p = self.p
        return (self._value_checkpoint(), len(p.statements),
                [(set(active), scope) for active, scope in p.blocks],
                p.scope, p.effects, set(p.written_states),
                {name: set(types) for name, types in p.checker.locals.items()})

    def _restore_effect_checkpoint(self, checkpoint):
        values, statements, blocks, scope, effects, writes, locals_ = checkpoint
        self._restore_value_checkpoint(values)
        p = self.p
        del p.statements[statements:]
        p.blocks[:] = blocks
        p.scope = scope
        p.effects = effects
        p.written_states.clear()
        p.written_states.update(writes)
        p.checker.locals.clear()
        p.checker.locals.update(locals_)

    def effects(self):
        self.phase = "effects"
        diagnostic = ""
        rejected_by_frontier = {}
        attempts = {}
        for _step in range(96):
            options = ["call", "assign", "if", "foreach"]
            if self.p.blocks:
                options.append("end")
            elif self.p.effects and set(self.p.behavior.get("state_writes", ())) <= self.p.written_states:
                options.append("complete")
            frontier = (tuple(sorted(self.p.active)), self.p.scope,
                        tuple(scope for _, scope in self.p.blocks),
                        self.p.effects, tuple(sorted(self.p.written_states)))
            rejected = rejected_by_frontier.setdefault(frontier, {})
            options = [op for op in options if op not in rejected]
            if not options:
                raise ValueError("RULE_EFFECTS_UNFINISHED: " + repr(rejected))
            action = self.ask("rule_effect_operation", str(self.p.behavior.get("effects", "")),
                {"operation": {"type": "string", "enum": options}},
                open_blocks=len(self.p.blocks), required_state_writes=self.p.behavior.get("state_writes", []),
                written_states=sorted(self.p.written_states), last_diagnostic=diagnostic,
                **({"rejected_operations": rejected} if rejected else {}))["operation"]
            if action not in options:
                raise ValueError("RULE_EFFECT_SELECTION_NOT_IN_CHECKED_FRONTIER")
            checkpoint = self._effect_checkpoint()
            try:
                if action == "complete":
                    return self.p.render()
                if action == "call":
                    reference, row = self.symbol(str(self.p.behavior.get("effects", "")), "METHOD", effect=True)
                    refs = self.operands(row, row["name"])
                    self.p.effect("call", refs, symbol_ref=reference)
                elif action == "assign":
                    target = self.value("Choose or construct the exact field/array effect target")
                    value = self.ref("Value to assign", expected=self.p.kind(target))
                    operator = self.ask("rule_assignment_operator", "Choose assignment semantics",
                        {"operator": {"type": "string", "enum": ["=", "+=", "-=", "*=", "/=", "%="]}})["operator"]
                    self.p.effect("assign", [target, value], operator=operator)
                elif action == "if":
                    self.p.begin_if(self.value("Condition for only the next effect block", expected="boolean"))
                elif action == "foreach":
                    self.p.begin_each(self.value("Array or inspected generic Iterable to affect"))
                else:
                    self.p.end()
                diagnostic = ""
            except ValueError as exc:
                self._restore_effect_checkpoint(checkpoint)
                from .host_rule_provenance import RuleMissingRuntimeProducer
                if isinstance(exc, RuleMissingRuntimeProducer):
                    raise
                diagnostic = str(exc)
                identity = (frontier, action, diagnostic)
                key = (frontier, action)
                attempts[identity] = attempts.get(identity, 0) + 1
                attempts[key] = attempts.get(key, 0) + 1
                if attempts[identity] >= 2 or attempts[key] >= 3:
                    rejected[action] = diagnostic
                    diagnostic = "RULE_EFFECT_NONPROGRESS: " + diagnostic
            except BaseException:
                self._restore_effect_checkpoint(checkpoint)
                raise
        raise ValueError("RULE_EFFECTS_UNFINISHED: " + diagnostic)
