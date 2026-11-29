"""Bind recurring registry collections to one canonical state and one producer."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping

from .registry_projection_contract import (
    collection_type,
    domain_words,
    recurrence_evidence,
    registry_matches,
)

KIND = "registry_collection"


def _registry_rows(sections):
    from .authored_structured_design import active_concern_records

    spec = (sections.get("resources_and_ui") or {}).get("specification") or {}
    if not spec.get("registries"):
        return []
    rows = active_concern_records(sections, "resources_and_ui").get("registries", ())
    return [{"record_ref": f"resources_and_ui.registries[{i}]", "record": row}
            for i, row in enumerate(rows)]


def _identifier(name):
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
        return name
    return "state_" + hashlib.sha256(name.encode()).hexdigest()[:20]


def _producer(behavior, output_name, registries, bindings, variables):
    # A pure projection must have a declared registry and recurring input for
    # this behavior. A mutable collection requires its own writer instead.
    from .runtime_registry_projection import _registry_records
    from .runtime_source_authority import original_source_mutates_named_value
    from .source_platform_partitions import record_digest

    if (not behavior.get("source_quote") or len(behavior.get("state_writes", ())) != 1
            or behavior.get("runtime_state_writes")
            or original_source_mutates_named_value(behavior, output_name)):
        return None
    inputs = (set(behavior.get("runtime_state_reads", ())) | set(behavior.get("state_reads", ()))) - variables.keys()
    choices = []
    for name in sorted(inputs - {output_name}):
        previous = bindings.get(name)
        if not collection_type(name, None) or (previous and (
                previous.get("semantic_status") != "host_classified_unbound_read"
                or previous.get("verified_symbol_ref"))):
            continue
        candidates = _registry_records(behavior, name, registries)
        if len(candidates) != 1 or not registry_matches(output_name, candidates[0]["record"]):
            continue
        record = candidates[0]
        choices.append({"behavior_id": behavior["behavior_id"], "source_name": name,
                        "requirement_id": behavior["requirement_id"],
                        "record_ref": record["record_ref"], "record_sha256": record_digest(record["record"]),
                        "output": output_name, "unit": recurrence_evidence(behavior, record["record"])["unit"]})
    return choices[0] if len(choices) == 1 else None


def reconcile_registry_collections(scope, sections, typed_plan):
    """Bind declared collections and migrate older generated scalar aliases."""
    from .runtime_registry_projection import _registry_records
    from .runtime_source_authority import original_source_mutates_named_value

    spec = (sections.get("state_model") or {}).get("specification") or {}
    variable_rows = spec.get("variables", [])
    variables = {row["name"]: row for row in variable_rows}
    bindings = dict(scope.get("behavior_state_bindings") or {})
    behaviors = scope.get("behavior_requirements", ())
    registries = _registry_rows(sections)
    if not registries:
        return {}
    generated = {row["state_name"]: label for label, row in bindings.items()
                 if isinstance(row, Mapping) and row.get("binding") == "new_scalar_state"
                 and row.get("original_name") == label and row.get("state_name") == _identifier(label)
                 and row.get("variable") == variables.get(row["state_name"])
                 and row.get("variable", {}).get("owner") in {"world", "dimension"}}
    # A correctly declared list can use the same deterministic input producer as
    # an older plan that needed type repair. Preserve its store and all consumers.
    remap = {}
    writers = defaultdict(list)
    for behavior in behaviors:
        for name in behavior.get("state_writes", ()):
            writers[name].append(behavior)
    bound = {row.get("state_name") for row in bindings.values()
             if isinstance(row, Mapping) and row.get("binding") == KIND}
    for name, variable in variables.items():
        if (variable.get("type") != "list" or variable.get("owner") not in {"world", "dimension"}
                or name in bound or name in bindings or len(writers[name]) != 1):
            continue
        writer = writers[name][0]
        producer = _producer(writer, name, registries, bindings, variables)
        if producer is None:
            continue
        bindings[name] = {"original_name": name, "binding": KIND, "state_name": name,
                          "producer": producer}
        _bind_registry_input(writer, producer["source_name"], bindings)
        remap[name] = name

    groups = defaultdict(list)
    for behavior in behaviors:
        for name in behavior.get("state_writes", ()):
            if name in variables and name not in generated:
                continue
            label = generated.get(name, name)
            stem = frozenset(domain_words(label))
            if stem and (label not in bindings or label in generated.values()):
                groups[stem].append((behavior, name, label))

    def mentions(value, names):
        if isinstance(value, dict):
            return bool(names & value.keys()) or any(mentions(child, names) for child in value.values())
        if isinstance(value, (list, tuple)):
            return any(mentions(child, names) for child in value)
        return isinstance(value, str) and value in names

    for group in groups.values():
        candidates = [(behavior, name, label, producer) for behavior, name, label in group
                      if collection_type(label, None)
                      and (producer := _producer(behavior, label, registries, bindings, variables))]
        if len(candidates) != 1:
            continue
        writer, _name, _label, producer = candidates[0]
        scopes = {variables[name]["owner"] for _, name, _ in group if name in variables}
        if len(scopes) > 1:
            continue
        owned_scope = next(iter(scopes), "world")
        # The registry, recurrence, scope, and original requirement span must
        # corroborate an alias in a separate behavior. A similar name alone
        # cannot merge registries or authorize a different owner.
        if any((behavior.get("source_quote") != writer["source_quote"]
                or (behavior.get("event_binding") and writer.get("event_binding")
                    and behavior["event_binding"] != writer["event_binding"])
                or original_source_mutates_named_value(behavior, label)
                or not any(recurrence_evidence(behavior, row["record"])["unit"] == producer["unit"]
                           for row in _registry_records(behavior, label, registries)))
               for behavior, _, label in group):
            continue
        old = {name for _, name, _ in group}
        labels = {label for _, _, label in group}
        if any(label not in labels and row.get("state_name") in old
               for label, row in bindings.items() if isinstance(row, Mapping)):
            continue
        if mentions({key: value for key, value in spec.items() if key != "variables"}, old) or mentions(typed_plan, old):
            # A separately compiled mutation or typed consumer is an existing
            # contract. Merging it requires an explicit ownership decision.
            continue
        legal = sorted(label for label in labels if label == _identifier(label)
                       and (label not in variables or label in old))
        state_name = legal[0] if legal else _identifier(producer["output"])
        if state_name in variables and state_name not in old:
            raise ValueError("REGISTRY_COLLECTION_STATE_NAME_COLLISION: " + state_name)
        variable = {"name": state_name, "owner": owned_scope, "type": "list", "unit": "registry identifiers",
                    "default": "empty_list", "domain": "projected registry membership"}
        variable_rows[:] = [row for row in variable_rows if row["name"] not in old] + [variable]
        spec["variables"] = variable_rows
        for label in labels:
            bindings[label] = {"original_name": label, "binding": KIND, "state_name": state_name,
                               "producer": producer}
        for behavior in behaviors:
            reads = [state_name if name in old else name for name in behavior.get("state_reads", ())]
            writes = list(behavior.get("state_writes", ()))
            if old.intersection(writes) and behavior is not writer:
                reads.append(state_name)
            behavior["state_reads"] = list(dict.fromkeys(reads))
            behavior["state_writes"] = list(dict.fromkeys(
                [name for name in writes if name not in old] + ([state_name] if behavior is writer else [])))
        _bind_registry_input(writer, producer["source_name"], bindings)
        remap.update({name: state_name for name in old})
    if remap:
        sections.setdefault("state_model", {})["specification"] = spec
        scope["behavior_state_bindings"] = bindings
    return remap


def _bind_registry_input(writer, name, bindings):
    writer["state_reads"] = [read for read in writer.get("state_reads", ()) if read != name]
    writer["runtime_state_reads"] = list(dict.fromkeys([*writer.get("runtime_state_reads", ()), name]))
    bindings.setdefault(name, {"original_name": name, "binding": "world_state",
        "observation": name, "semantic_status": "host_classified_unbound_read"})


def collection_writes(scope, sections):
    """Revalidate stored projection ownership before using the body compiler."""
    bindings = scope.get("behavior_state_bindings") or {}
    projects = {label: row for label, row in bindings.items()
                if isinstance(row, Mapping) and row.get("binding") == KIND}
    if not projects:
        return {}
    variables = {row["name"]: row for row in (sections.get("state_model") or {}).get(
        "specification", {}).get("variables", ())}
    behaviors = scope.get("behavior_requirements", ())
    registries = _registry_rows(sections)
    result = {}
    for label, row in projects.items():
        producer = row.get("producer")
        name = row.get("state_name")
        writer = [behavior for behavior in behaviors if name in behavior.get("state_writes", ())]
        variable = variables.get(name, {})
        if (not isinstance(producer, Mapping) or row.get("original_name") != label
                or len(writer) != 1 or variable.get("type") != "list"
                or variable.get("owner") not in {"world", "dimension"}
                or domain_words(label) != domain_words(producer.get("output"))
                or (producer.get("output") != name and not collection_type(producer.get("output"), None))
                or producer.get("source_name") not in writer[0].get("runtime_state_reads", ())
                or _producer(writer[0], producer["output"], registries, bindings, variables) != producer):
            raise ValueError("REGISTRY_COLLECTION_STATE_OWNER_DRIFT: " + label)
        if name in result and result[name] != producer:
            raise ValueError("REGISTRY_COLLECTION_STATE_OWNER_AMBIGUOUS: " + name)
        result[name] = dict(producer)
    return result


def projection_activation(producer, event, runtime_inputs):
    """Publish a full snapshot on first observation and on membership changes."""
    from .sampled_value_transition import activation_options

    matches = [mode for mode, option in activation_options(event, runtime_inputs).items()
               if option["observation"] == producer["source_name"]
               and option["snapshot_strategy"] in {"list", "set"}
               and option["apply_initial"] and not option["guarded"]]
    if len(matches) != 1:
        raise ValueError("REGISTRY_COLLECTION_STATE_ACTIVATION_UNBOUND: " + producer["source_name"])
    return matches[0]


def projected_writes(projections, behavior_id, runtime_inputs, plans, prerequisite_api):
    """Serialize the exact observed members of the checked registry producer."""
    owned = {name: row for name, row in projections.items() if row["behavior_id"] == behavior_id}
    if not owned:
        return {}
    from .runtime_source_scheduler import verify_runtime_source_execution_receipt
    from .source_platform_partitions import record_digest
    from .source_runtime_values import runtime_value_local

    declarations = [(page["source_sha256"], row) for page in prerequisite_api
        if page.get("authority") == "materialized_prerequisite_declarations"
        for row in page.get("types", ()) if row.get("publicly_accessible") is True]
    identifiers = {row["owner"] + "#" + key: value for _, row in declarations
                   for key, value in row.get("identifier_fields", {}).items()}
    keys = {("materialized:" + row["owner"] + "#" + field, source_hash): key
            for source_hash, row in declarations
            for field, key in row.get("registration_keys", {}).items()
            if field in row.get("registered_fields", ())}
    result = {}
    for name, binding in owned.items():
        source_name = binding["source_name"]
        local = runtime_value_local(behavior_id, source_name)
        plan = plans.get(source_name, {})
        fact = plan.get("clock_registry_projection") or {}
        registry = fact.get("registry") or {}
        if (registry.get("record_ref") != binding["record_ref"]
                or record_digest(registry.get("record")) != binding["record_sha256"]
                or fact.get("original_requirement_id") != binding["requirement_id"]
                or (fact.get("recurrence_evidence") or {}).get("unit") != binding["unit"]
                or plan.get("java_type") not in {"java.util.List", "java.util.Set"}
                or not any(row.get("observation") == source_name and row.get("name") == local
                           and row.get("type") == plan["java_type"] for row in runtime_inputs)):
            raise ValueError("REGISTRY_COLLECTION_STATE_PRODUCER_DRIFT: " + name)
        verify_runtime_source_execution_receipt(plan, behavior_id=behavior_id, source_name=source_name)
        entries = []
        seen = set()
        for field in fact["fields"]:
            key = keys.get((field["ref"], field["source_hash"]), {})
            identifier = key.get("id") or identifiers.get(key.get("ref"))
            if (not isinstance(identifier, str) or identifier in seen
                    or not re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", identifier)):
                raise ValueError("REGISTRY_COLLECTION_MEMBER_KEY_UNPROVEN: " + field["ref"])
            seen.add(identifier)
            java_member = field["owner"] + "." + field["name"]
            entries.append("java.util.Map.entry(" + java_member + ", " + json.dumps(identifier) + ")")
        # A key is carried only when the corresponding registered object was
        # actually returned by this callback's verified collection producer.
        # A phase change updates both the runtime member set and the UI IDs.
        sort = ".sorted()" if plan["java_type"] == "java.util.Set" else ""
        result[name] = ("((java.util.Collection<?>) " + local + ").stream().map("
                        + "java.util.Map.ofEntries(" + ", ".join(entries) + ")::get)" + sort + ".toList()")
    return result


def verify_projected_writes(raw, methods, projections, plans, prerequisite_api, state_contracts):
    """On compilation and replay, verify the real effect still consumes the exact list."""
    from .java_region_parser import _text, class_body_token_identity
    from .source_runtime_values import runtime_value_local

    for name, producer in projections.items():
        behavior_id = producer["behavior_id"]
        source_name = producer["source_name"]
        suffix = hashlib.sha256(behavior_id.encode()).hexdigest()[:20]
        effect = methods.get("applyBehavior" + suffix)
        if effect is None:
            raise ValueError("REGISTRY_COLLECTION_STATE_EFFECT_MISSING: " + name)
        local = runtime_value_local(behavior_id, source_name)
        observed = [{"name": local, "observation": source_name,
                     "type": _text(raw, param.child_by_field_name("type"))}
                    for param in effect.child_by_field_name("parameters").named_children
                    if param.type == "formal_parameter" and _text(raw, param.child_by_field_name("name")) == local]
        generated = projected_writes({name: producer}, behavior_id, observed,
                                     (plans or {}).get(behavior_id, {}), prerequisite_api)[name]
        writer = "writeState_" + name
        owners = {row["owner"] for row in state_contracts
                  if any(method["name"] == writer for method in row["methods"])}
        calls = []
        # This behavior's only effect is its state write. The call is an
        # unconditional statement in the effect, before its success receipt.
        for statement in effect.child_by_field_name("body").named_children:
            if statement.type == "return_statement":
                break
            if statement.type != "expression_statement":
                continue
            call = statement.named_children[0]
            if call.type == "method_invocation" and _text(raw, call.child_by_field_name("name")) == writer:
                calls.append(call)
        if len(calls) != 1 or len(owners) != 1:
            raise ValueError("REGISTRY_COLLECTION_STATE_WRITE_MISSING: " + name)
        receiver = calls[0].child_by_field_name("object")
        args = calls[0].child_by_field_name("arguments").named_children
        if (receiver is None or _text(raw, receiver) not in owners or len(args) != 2
                or class_body_token_identity("Object value() { return " + _text(raw, args[0]) + "; }")
                != class_body_token_identity("Object value() { return " + generated + "; }")):
            raise ValueError("REGISTRY_COLLECTION_STATE_WRITE_DISCONNECTED: " + name)
