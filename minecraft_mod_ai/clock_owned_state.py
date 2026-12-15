"""A single authoritative, persisted-world-clock producer for finite phase state.

Admission is based on the canonical persistence declaration, an exact finite
state identity, the original behavior graph and an inspected platform ABI.
The model may adjudicate contradictory drafts and author phase lengths; it
cannot choose arbitrary Java APIs, extra writers, or additional state values.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace

from jsonschema import Draft202012Validator

KEY = "clock_owned_state_policies"
SCHEMA = "mmm/save-clock-phase-state-v1"
SERVER = "net.minecraft.server.MinecraftServer"
LEVEL = "net.minecraft.server.level.ServerLevel"
CONSTANTS = "net.minecraft.SharedConstants"
EVENT_OWNER = "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents"
EVENT_FIELD = "START_SERVER_TICK"
EVENT_ID = EVENT_OWNER + "#" + EVENT_FIELD
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _name_pattern(name):
    return r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])"


def _persistence_rows(sections, concern):
    return sections.get("persistence", {}).get("specification", {}).get(concern, ())


def _evidence(sections, variable):
    """Find a unique named scalar with explicit save-wide, clock-derived scope."""
    name = variable.get("name", "")
    if not _IDENT.fullmatch(name):
        return None
    pattern = _name_pattern(name)
    stored = []
    for i, row in enumerate(_persistence_rows(sections, "stored_state")):
        declaration = str(row.get("state") or "")
        text = declaration + "\n" + str(row.get("scope") or "")
        explicit_global = (
            re.search(r"\b(?:single\s+)?(?:global|shared|server[- ]wide)\s+"
                      r"(?:scalar|enum|value)\s+" + pattern, declaration, re.I)
            and re.search(r"\b(?:per[- ]world save|world[- ]save|server[- ]wide save)\b", text, re.I)
            and re.search(r"\bnot\s+per[- ]player\b", text, re.I)
            and re.search(r"\bnot\s+per[- ]dimension\b", text, re.I))
        # A record may describe a collection and a scalar together. Use only
        # the named scalar's explicit scope sentence, never the other value's
        # owner. The save-level qualifier distinguishes dimensions from saves.
        named_save_value = (
            re.search(pattern, declaration, re.I)
            and re.search(pattern + r"\s+is\s+(?:a\s+)?single\s+"
                          r"(?:world[- ]level|save[- ]wide|server[- ]wide|global)\s+"
                          r"(?:scalar|enum|value)\b", text, re.I)
            and re.search(r"\b(?:per[- ]save[- ]file|per[- ]world save|world[- ]save|server[- ]wide save)\b",
                          text, re.I)
            and (re.search(r"\bno\s+cross[- ]dimensional\s+or\s+cross[- ]player\s+scoping\b", text, re.I)
                 or (re.search(r"\bnot\s+per[- ]player\b", text, re.I)
                     and re.search(r"\bnot\s+per[- ]dimension\b", text, re.I))))
        if (explicit_global or named_save_value) and row.get("source_requirement_id"):
            stored.append((i, row, bool(explicit_global)))
    if len(stored) != 1:
        return None
    i, store, explicit_global = stored[0]
    clocks = []
    for j, row in enumerate(_persistence_rows(sections, "load_behavior")):
        if row.get("source_requirement_id") != store["source_requirement_id"]:
            continue
        for clause in re.split(r"(?<=[.!?])\s+|\n", str(row.get("action") or "")):
            if not re.search(pattern, clause, re.I):
                continue
            derived = re.search(r"\b(?:recomput\w*|comput\w*|deriv\w*)\b", clause, re.I)
            formula = (derived and re.search(r"\belapsed\s+(?:in[- ]game\s+)?day(?:s|\s+count)\b", clause, re.I)
                       and re.search(r"\bmodulo\b", clause, re.I))
            # Preserve the explicit world-clock dependency even when the
            # worksheet left the cycle length to design authoring.
            named_clock = (not explicit_global and derived and
                re.search(r"\b(?:world|game|in[- ]game)\s+clock\b", clause, re.I))
            if formula or named_clock:
                clocks.append((j, row, clause))
    if len(clocks) != 1:
        return None
    j, clock, clause = clocks[0]
    result = {"stored_index": i, "stored_record": deepcopy(store),
              "load_index": j, "load_record": deepcopy(clock), "clock_clause": clause}
    if not explicit_global:
        from .compound_runtime_interactions import project_runtime_interactions, sampled_clock_trigger
        records = sections.get("resources_and_ui", {}).get("specification", {}).get("interactions", ())
        occurrences = [deepcopy(row) for row in project_runtime_interactions(records)
                       if row.get("source_requirement_id") == store["source_requirement_id"]
                       and sampled_clock_trigger(row.get("trigger"))]
        if not occurrences:
            return None
        result["clock_occurrences"] = occurrences
    return result


def _missing_producer_evidence(sections, variable):
    """Stable, exact approved dependency records for an existing server enum.

    A derived server value need not have its own persistence declaration.
    Its owner can reconstruct it from persisted world time. This is a
    candidate catalog, not proof that an arbitrary enum follows a clock.
    """
    if variable.get("owner") != "server" or not _finite_values(variable):
        return None
    if _mutations(sections, variable) != []:
        return None
    pattern = _name_pattern(variable["name"])
    owned_records = {}
    direct_owners = set()
    for section, concerns in (
        ("algorithm", ("steps", "branches", "formulae", "iterations")),
        ("integration", ("responsibilities", "module_interfaces", "entry_points")),
        ("behavior_contract", ("ordering_and_timing", "outputs", "entry_conditions")),
        ("resources_and_ui", ("registries", "data_resources")),
    ):
        specification = sections.get(section, {}).get("specification", {})
        for concern in concerns:
            for index, record in enumerate(specification.get(concern, ())):
                if not isinstance(record, dict) or not record.get("source_requirement_id"):
                    continue
                ref = f"{section}.{concern}[{index}]"
                owned_records[ref] = record
                if re.search(pattern, json.dumps(record, ensure_ascii=False)):
                    direct_owners.add(record["source_requirement_id"])
    records = {ref: deepcopy(record) for ref, record in owned_records.items()
               if record["source_requirement_id"] in direct_owners}
    # There must be an approved inter-module dependency to resolve, not
    # merely a finite default and consumers in a generated graph.
    if not any(ref.startswith(("integration.responsibilities[", "integration.module_interfaces["))
               for ref in records):
        return None
    return {"kind": "missing_server_state_producer", "records": records}


def _world_clock_candidate_evidence(sections, variable):
    """Collect exact named persistence clauses for a world-owned finite value.

    This is only a candidate ledger. World scope is not automatically save
    scope: the closed producer review must distinguish one save-wide clock
    from dimension-local, manual, random and other legitimate producers.
    No gameplay-name vocabulary or English sentence template owns the route.
    """
    if variable.get("owner") != "world" or not _finite_values(variable):
        return None
    pattern = _name_pattern(variable["name"])
    records = {}
    for concern in ("stored_state", "load_behavior"):
        for i, row in enumerate(_persistence_rows(sections, concern)):
            if (isinstance(row, Mapping) and row.get("source_requirement_id")
                    and re.search(pattern, json.dumps(row, ensure_ascii=False))):
                records[f"persistence.{concern}[{i}]"] = deepcopy(row)
    if not records:
        return None
    return {"kind": "world_clock_source_candidate", "records": records}


def _world_witness_valid(evidence, original, ref):
    if not isinstance(ref, str):
        return False
    record = evidence.get("records", {}).get(ref)
    return (re.fullmatch(r"persistence\.(?:stored_state|load_behavior)\[\d+\]", ref)
            and isinstance(record, Mapping) and bool(record.get("source_requirement_id"))
            and bool(re.search(_name_pattern(original["name"]),
                               json.dumps(record, ensure_ascii=False))))


def _policy_evidence(sections, original, policy):
    from .source_phase_authority import KIND, candidate_evidence, valid_witness
    if policy.get("evidence", {}).get("kind") == KIND:
        evidence = candidate_evidence(sections, original)
        if evidence is None or not valid_witness(evidence, policy.get("producer_witness_ref")):
            return None
        return evidence
    if policy.get("evidence", {}).get("kind") == "world_clock_source_candidate":
        evidence = _world_clock_candidate_evidence(sections, original)
        if evidence is None or not _world_witness_valid(
                evidence, original, policy.get("producer_witness_ref")):
            return None
        return evidence
    if policy.get("evidence", {}).get("kind") == "missing_server_state_producer":
        evidence = _missing_producer_evidence(sections, original)
        if evidence is None or policy.get("producer_witness_ref") not in evidence["records"]:
            return None
        return evidence
    return _evidence(sections, original)


def _read_member(symbols, owner, name, returns, *, static=False, field=False):
    """Require a uniquely inspected, public zero-argument member."""
    if symbols.get(owner, {}).get("kind") not in {"CLASS", "INTERFACE"}:
        return None
    pending, seen = [owner], set()
    while pending:
        next_owners = []
        matches = []
        for kind in pending:
            if kind in seen:
                continue
            seen.add(kind)
            for ref, row in symbols.items():
                if (isinstance(row, Mapping) and row.get("owner") == kind
                        and row.get("name") == name and row.get("return_type") == returns
                        and row.get("kind") == ("FIELD" if field else "METHOD")
                        and int(row.get("access", 0)) & 1
                        and bool(int(row.get("access", 0)) & 8 or row.get("static")) == static
                        and not row.get("parameters") and not row.get("throws")
                        and (not field or int(row.get("access", 0)) & 16)
                        and row.get("provenance") != "construction_plan"):
                    matches.append(str(ref))
            cls = symbols.get(kind, {})
            if not field:
                next_owners.extend(x for x in (cls.get("superclass"), *(cls.get("interfaces") or ()))
                                   if isinstance(x, str) and x not in seen)
        if matches:
            # Equivalent declarations inherited from several interfaces have
            # the same callable ABI; ambiguous duplicate entries do not.
            return matches[0] if len(matches) == 1 else None
        pending = list(dict.fromkeys(next_owners))
    return None


def inspected_clock_abi(inventory):
    if not isinstance(inventory, Mapping):
        return None
    symbols = inventory.get("symbols") or {}
    events = [r for r in inventory.get("events", ()) if r.get("event_id") == EVENT_ID
              and r.get("event_owner") == EVENT_OWNER and r.get("event_field") == EVENT_FIELD
              and r.get("method") == "onStartTick" and list(r.get("parameters") or ()) == [SERVER]
              and r.get("return_type") == "void"]
    refs = [_read_member(symbols, SERVER, "overworld", LEVEL),
            _read_member(symbols, LEVEL, "getGameTime", "long"),
            _read_member(symbols, CONSTANTS, "TICKS_PER_GAME_DAY", "int", static=True, field=True)]
    if len(events) != 1 or not all(refs):
        return None
    return {"event_id": EVENT_ID, "source_symbol_refs": refs,
            "clock": "server.overworld().getGameTime()", "day_ticks": CONSTANTS + ".TICKS_PER_GAME_DAY"}


def _finite_values(variable):
    from .structured_state_runtime import finite_state_values
    values = finite_state_values(variable)
    if (not 2 <= len(values) <= 128 or variable.get("default") != values[0]
            or any(not isinstance(x, str) or not x or len(x) > 128 for x in values)):
        return ()
    return tuple(values)


def _typed_mentions(plan_ir, names):
    def visit(value):
        if isinstance(value, dict):
            return any(visit(child) for child in value.values())
        if isinstance(value, (list, tuple)):
            return any(visit(child) for child in value)
        return isinstance(value, str) and value in names
    return any(visit(plan_ir.get(key, ())) for key in ("functions", "initialize", "event_bindings"))


def _aliases(variable):
    name, owner = variable["name"], variable["owner"]
    return {name, owner + "." + name, owner + ":" + name, "server." + name, "server:" + name}


def _policy_aliases(policy):
    from .source_phase_authority import KIND
    original = policy["original_variable"]
    aliases = _aliases(original)
    if policy["evidence"].get("kind") == KIND:
        # A reviewed save-wide clock is independent of a dimension/player
        # receiver. The world/server-qualified forms name the SAME scalar.
        name = original["name"]
        aliases.update({"world." + name, "world:" + name})
    return aliases


def _mutations(sections, variable, *, allow_context_alias=False):
    """Identify only safe-to-adjudicate finite cycles and self-copies.

    Other executable writes, initialization or cleanup semantics require a
    different owner contract; never discard them using this backend.
    """
    state = sections.get("state_model", {}).get("specification", {})
    name, values = variable["name"], list(_finite_values(variable))
    result = []
    for concern, field in (("updates", "mutation"), ("transitions", "mutation"),
                           ("initialization", "initial_state"), ("cleanup", "action")):
        for index, row in enumerate(state.get(concern, ())):
            for offset, assignment in enumerate(row.get(field, ()) or ()):
                if assignment.get("target") != name:
                    continue
                value = assignment.get("value") or {}
                cycle = (value.get("kind") == "enum_cycle"
                         and value.get("state") == {"kind": "state_ref", "name": name}
                         and value.get("values") == values)
                copy = (value == {"kind": "context_ref", "name": name}
                        or (allow_context_alias and value.get("kind") == "context_ref"
                            and isinstance(value.get("name"), str)))
                if (concern not in {"updates", "transitions"} or assignment.get("operator", "=") != "="
                        or not (cycle or copy)):
                    return None
                result.append({"concern": concern, "index": index, "offset": offset,
                               "trigger": row.get("trigger", ""), "assignment": deepcopy(assignment)})
    return result


def _policy_shape(policy, variable):
    if not isinstance(policy, Mapping) or policy.get("schema") != SCHEMA:
        raise ValueError("CLOCK_STATE_POLICY_INVALID")
    original = policy.get("original_variable")
    if (not isinstance(original, dict) or original.get("owner") not in {"player", "server", "global", "system", "world"}
            or variable != {**original, "owner": "server"}
            or not _IDENT.fullmatch(str(variable.get("name") or ""))
            or policy.get("values") != list(_finite_values(variable))
            or policy.get("runtime_verified") is not False):
        raise ValueError("CLOCK_STATE_VARIABLE_DRIFT")
    days = policy.get("phase_days")
    if (not isinstance(days, list) or len(days) != len(policy["values"])
            or any(type(x) is not int or not 1 <= x <= 10000 for x in days)):
        raise ValueError("CLOCK_STATE_PHASE_DURATION_INVALID")
    abi = policy.get("clock_abi") or {}
    if (abi.get("event_id") != EVENT_ID
            or abi.get("clock") != "server.overworld().getGameTime()"
            or abi.get("day_ticks") != CONSTANTS + ".TICKS_PER_GAME_DAY"
            or not isinstance(abi.get("source_symbol_refs"), list)
            or len(abi["source_symbol_refs"]) != 3
            or any(not isinstance(x, str) or not x for x in abi["source_symbol_refs"])):
        raise ValueError("CLOCK_STATE_ABI_INVALID")
    return original


def validate_policies(policies, sections, *, inventory=None):
    variables = {r["name"]: r for r in sections.get("state_model", {}).get("specification", {}).get("variables", ())}
    if not isinstance(policies, Mapping):
        raise ValueError("CLOCK_STATE_POLICIES_INVALID")
    for name, policy in policies.items():
        original = _policy_shape(policy, variables.get(name, {}))
        evidence = _policy_evidence(sections, original, policy)
        if evidence is None or policy.get("evidence") != evidence or policy.get("evidence_sha256") != _digest(evidence):
            raise ValueError("CLOCK_STATE_PERSISTENCE_AUTHORITY_DRIFT")
        if _mutations(sections, variables[name]) != []:
            raise ValueError("CLOCK_STATE_MULTIPLE_WRITERS")
        if inventory is not None and inspected_clock_abi(inventory) != policy["clock_abi"]:
            raise ValueError("CLOCK_STATE_INSPECTED_ABI_DRIFT")


def alias_is_valid(reference, binding, variables):
    policy = binding.get("clock_owner_policy")
    if policy is None:
        return False
    name = binding.get("state_name")
    matches = [v for v in variables if v.get("name") == name]
    if len(matches) != 1:
        return False
    original = _policy_shape(policy, matches[0])
    # Only the former exact owner-qualified identity is migrated; similar
    # state names or other player-owned values cannot borrow this receipt.
    evidence = policy.get("evidence")
    from .source_phase_authority import KIND, valid_witness
    if isinstance(evidence, dict) and evidence.get("kind") == KIND:
        return (reference in _policy_aliases(policy) - {name, "server." + name, "server:" + name}
                and policy.get("evidence_sha256") == _digest(evidence)
                and valid_witness(evidence, policy.get("producer_witness_ref")))
    if isinstance(evidence, dict) and evidence.get("kind") == "world_clock_source_candidate":
        return (reference in {original["owner"] + "." + name, original["owner"] + ":" + name}
                and policy.get("evidence_sha256") == _digest(evidence)
                and _world_witness_valid(evidence, original, policy.get("producer_witness_ref")))
    return (reference in {original["owner"] + "." + name, original["owner"] + ":" + name}
            and isinstance(evidence, dict) and policy.get("evidence_sha256") == _digest(evidence)
            and _evidence({"persistence": {"specification": {
                "stored_state": [evidence["stored_record"]],
                "load_behavior": [evidence["load_record"]],
            }}, "resources_and_ui": {"specification": {
                "interactions": evidence.get("clock_occurrences", ()),
            }}}, original) is not None)


def _restore_aliases(scope, policies):
    bindings = scope.setdefault("behavior_state_bindings", {})
    for name, policy in policies.items():
        references = _policy_aliases(policy) - {name, "server." + name, "server:" + name}
        for reference in sorted(references):
            old = bindings.get(reference)
            if old is not None and old.get("state_name") != name:
                raise ValueError("CLOCK_STATE_ALIAS_OWNER_CONFLICT: " + reference)
            bindings[reference] = {"binding": "canonical_state", "state_name": name,
                "original_name": reference, "semantic_status": "host_clock_owner_reconciled",
                "clock_owner_policy": deepcopy(policy)}


def validate_clock_state_writers(plan):
    policies = plan.request_scope.get(KEY, {})
    validate_policies(policies, plan.structured_sections)
    for name, policy in policies.items():
        aliases = _policy_aliases(policy)
        if _typed_mentions(plan.typed_plan_ir, aliases):
            raise ValueError("CLOCK_STATE_UNRECONCILED_TYPED_ACCESS: " + name)
        for row in plan.request_scope.get("behavior_requirements", ()):
            if aliases.intersection((*row.get("state_writes", ()), *row.get("runtime_state_writes", ()))):
                raise ValueError("CLOCK_STATE_MULTIPLE_WRITERS: " + name + "/" + row["behavior_id"])


def _approved_clock_writer(row, evidence):
    from .source_phase_authority import KIND
    if evidence.get("kind") == KIND:
        from .compound_runtime_interactions import sampled_clock_trigger
        return (row.get("source_status", "grounded") == "grounded"
                and not row.get("source_site_ref") and not row.get("event_binding")
                and sampled_clock_trigger(row.get("trigger"))
                and any(row.get("requirement_id") == occurrence.get("source_requirement_id")
                        and row.get("trigger") == occurrence.get("trigger")
                        for occurrence in evidence.get("clock_occurrences", ())))
    if evidence.get("kind") in {"missing_server_state_producer", "world_clock_source_candidate"}:
        # These paths create a producer from source evidence; they never
        # absorb an already independently authored behavior writer.
        return False
    from .compound_runtime_interactions import sampled_clock_trigger
    if (row.get("requirement_id") != evidence["stored_record"]["source_requirement_id"]
            or row.get("source_status", "grounded") != "grounded"
            or row.get("source_site_ref") or row.get("event_binding")
            or not sampled_clock_trigger(row.get("trigger"))):
        return False
    # A legacy explicit-formula receipt without a recorded occurrence
    # cannot transfer a separately authored behavior's write permission.
    return any(row.get("trigger") == occurrence.get("trigger")
               for occurrence in evidence.get("clock_occurrences", ()))


def clock_epoch_port(name):
    """Absolute phase identity, not a repeating display label."""
    return "mmm_clock_epoch_" + hashlib.sha256(name.encode()).hexdigest()[:16]


def clock_epoch_getter(name):
    return "getMmmClockEpoch_" + clock_epoch_port(name).rsplit("_", 1)[1]


def _project_clock_consumer_reads(row, aliases, name):
    for field in ("state_writes", "runtime_state_writes"):
        if field in row:
            row[field] = [value for value in row[field] if value not in aliases]
    row["state_reads"] = list(dict.fromkeys([*row.get("state_reads", ()), name]))


def _preserve_clock_write_provenance(delegates, prior):
    # Already delegated state writes must not be regenerated when reusing a
    # finalized scope. Preserve the original accepted write provenance.
    for bid, entries in delegates.items():
        for name, entry in entries.items():
            old = prior.get(bid, {}).get(name)
            if (old is not None and not entry["original_write_refs"]
                    and all(old.get(key) == entry[key] for key in
                            ("state_name", "clock_policy_sha256", "trigger", "effects"))):
                entry["original_write_refs"] = old["original_write_refs"]


def bind_clock_behavior_consumers(plan):
    """Move a verified clock-derived write to its single host lifecycle.

    Keep the original occurrence and all other writes/effects. The consumer
    receives a real observation of the authoritative value (not a copy or
    an independently incremented state). Store the exact delegation so the
    source compiler can distinguish the already executed clock assignment.
    """
    policies = plan.request_scope.get(KEY, {})
    if not policies:
        return plan
    scope = deepcopy(plan.request_scope)
    bindings = scope.setdefault("behavior_state_bindings", {})
    delegates = {}
    from .source_phase_authority import KIND
    read_projections = deepcopy(scope.get("clock_consumer_projections", {}))
    for row in scope.get("behavior_requirements", ()):
        for name, policy in policies.items():
            aliases = _policy_aliases(policy)
            writes = aliases.intersection((*row.get("state_writes", ()),
                                           *row.get("runtime_state_writes", ())))
            approved_boundary = _approved_clock_writer(row, policy["evidence"])
            from .compound_runtime_interactions import clock_unit
            # A daily (or finer) consumer is NOT a phase-transition consumer.
            # Even when a draft mixed in the global clock assignment, preserve
            # its independent cadence instead of replacing it with epoch changes.
            independent_cadence = clock_unit(row.get("trigger")) in {
                "tick", "second", "minute", "hour", "day"}
            if writes and (not approved_boundary or independent_cadence):
                if policy["evidence"].get("kind") != KIND and not approved_boundary:
                    raise ValueError("CLOCK_STATE_INDEPENDENT_WRITER: " + row["behavior_id"] + "/" + name)
                # The early producer review established that this exact scalar
                # has no independently authorized writer. Consumer drafts
                # can observe it, but cannot manufacture a write port.
                _project_clock_consumer_reads(row, aliases, name)
                read_projections.setdefault(row["behavior_id"], {})[name] = {
                    "original_write_refs": sorted(writes),
                    "clock_policy_sha256": _digest(policy),
                    "trigger": row.get("trigger"), "effects": row.get("effects"),
                }
            if not approved_boundary or independent_cadence:
                continue
            if not (writes or aliases.intersection((*row.get("state_reads", ()),
                                                    *row.get("runtime_state_reads", ())))):
                continue
            original = deepcopy(row)
            _project_clock_consumer_reads(row, aliases, name)
            # The phase label repeats every cycle; use the absolute epoch
            # so a persisted receiver can catch up after unloaded cycles.
            epoch = clock_epoch_port(name)
            binding = {"binding": "world_state", "observation": epoch,
                       "original_name": epoch, "semantic_status": "host_clock_epoch",
                       "clock_state_name": name, "clock_policy_sha256": _digest(policy)}
            if epoch in bindings and bindings[epoch] != binding:
                raise ValueError("CLOCK_EPOCH_BINDING_CONFLICT: " + epoch)
            bindings[epoch] = binding
            row["runtime_state_reads"] = list(dict.fromkeys([*row.get("runtime_state_reads", ()), epoch]))
            delegates.setdefault(row["behavior_id"], {})[name] = {
                "state_name": name, "epoch_port": epoch, "clock_policy_sha256": _digest(policy),
                "original_write_refs": sorted(writes),
                "trigger": original.get("trigger"), "effects": original.get("effects"),
            }
    if read_projections:
        scope["clock_consumer_projections"] = read_projections
    if not delegates:
        return replace(plan, request_scope=scope) if scope != plan.request_scope else plan
    prior = scope.get("clock_behavior_delegations", {})
    _preserve_clock_write_provenance(delegates, prior)
    scope["clock_behavior_delegations"] = delegates
    return replace(plan, request_scope=scope) if scope != plan.request_scope else plan


def bind_clock_owned_state(router, plan, version, *, resolve_missing_producers=False,
                           resolve_source_candidates=False):
    """Reconcile the owner and retire contradictory drafts transactionally."""
    if version != "26.2":
        return plan
    inventory = getattr(router, "_mmm_callback_abi_preflight", None)
    scope = deepcopy(plan.request_scope)
    policies = deepcopy(scope.get(KEY, {}))
    from .source_phase_authority import (
        KIND, REVIEW, candidate_evidence, review_identity, valid_witness,
    )
    reviews = deepcopy(scope.get(REVIEW, {}))
    sections = deepcopy(plan.structured_sections)
    from .source_state_producer_authority import KEY as PRODUCER_OWNERS, validate_source_state_producer_owners
    validate_source_state_producer_owners(plan)
    if policies:
        validate_policies(policies, sections, inventory=inventory)
        _restore_aliases(scope, policies)
    state = sections.get("state_model", {}).get("specification", {})
    for variable in state.get("variables", ()):
        name = variable["name"]
        # A proven independent per-world producer cannot be delegated to
        # this save-wide overworld-clock backend.
        if (name in policies or name in scope.get(PRODUCER_OWNERS, {})
                or variable.get("owner") not in {"player", "server", "global", "system", "world"}):
            continue
        values = _finite_values(variable)
        source_candidate = candidate_evidence(sections, variable) if values else None
        if source_candidate is not None and reviews.get(name) == review_identity(variable, source_candidate, sections):
            continue
        evidence = source_candidate if resolve_source_candidates else None
        if evidence is None:
            evidence = _evidence(sections, variable) if values else None
        if evidence is None and resolve_missing_producers and values:
            evidence = _missing_producer_evidence(sections, variable)
        if evidence is None and values and not resolve_source_candidates:
            evidence = _world_clock_candidate_evidence(sections, variable)
        if evidence is None:
            continue
        source_review = evidence.get("kind") == KIND
        missing_producer = evidence.get("kind") == "missing_server_state_producer"
        world_candidate = evidence.get("kind") == "world_clock_source_candidate"
        needs_witness = missing_producer or world_candidate or source_review
        aliases = _aliases(variable)
        if _typed_mentions(plan.typed_plan_ir, aliases):
            continue
        uses = [r for r in scope.get("behavior_requirements", ())
                if aliases.intersection((*r.get("state_reads", ()), *r.get("state_writes", ()),
                                         *r.get("runtime_state_reads", ()), *r.get("runtime_state_writes", ())))]
        writers = [r for r in uses if aliases.intersection(
            (*r.get("state_writes", ()), *r.get("runtime_state_writes", ())))]
        # Only the exact approved autonomous occurrence can delegate its
        # derived clock write. All independently authored writers retain
        # authority and prevent the clock-only backend.
        if missing_producer and (writers or not any(
                r.get("source_status", "grounded") == "grounded"
                and aliases.intersection((*r.get("state_reads", ()),
                                          *r.get("runtime_state_reads", ()))) for r in uses)):
            continue
        if any(not _approved_clock_writer(r, evidence) for r in writers):
            continue
        retire = _mutations(sections, variable, allow_context_alias=source_review)
        if retire is None:
            # The narrow clock backend cannot replace independently executable
            # assignments. Retain the original program and do not infer a
            # clock owner merely from a named finite value.
            if source_review:
                reviews[name] = review_identity(variable, evidence, sections)
            continue
        owner_ids = ({record["source_requirement_id"] for record in evidence["records"].values()}
                     if needs_witness else {evidence["stored_record"]["source_requirement_id"]})
        requirements = [r for r in scope.get("requirements", ())
                        if r.get("requirement_id") in owner_ids]
        if not requirements or {r.get("requirement_id") for r in requirements} != owner_ids:
            continue
        abi = inspected_clock_abi(inventory)
        if abi is None and (inventory is None or not (world_candidate or source_review)):
            if inventory is None:
                continue
            raise ValueError("CLOCK_STATE_INSPECTED_ABI_REQUIRED: " + name)
        # The new world candidate ledger is not proof that clock lowering
        # is needed. Do not reject an unrelated/manual world enum merely
        # because the target has no inspected clock ABI.
        schema = {"type": "object", "properties": {
            "resolution": {"type": "string", "enum": ["clock_owned", "keep_existing"]},
            "phase_days": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 10000},
                           "minItems": len(values), "maxItems": len(values)}},
            "required": ["resolution", "phase_days"], "additionalProperties": False}
        if needs_witness:
            schema["properties"]["producer_witness_ref"] = {"type": "string", "enum": (
                list(evidence["named_refs"]) if source_review else list(evidence["records"]))}
            schema["required"].append("producer_witness_ref")
        context = {"original_request": plan.requested_prompt, "requirement": (
                       [r["statement"] for r in requirements] if needs_witness else requirements[0]["statement"]),
                   "variable": variable, "values_in_order": list(values), "persistence_evidence": evidence,
                   "original_behavior_uses": uses, "contradictory_mutations": retire,
                   "approved_timing": sections.get("behavior_contract", {}).get("specification", {}).get("ordering_and_timing", ()),
                   # Include transitions and quarantined original drafts too;
                   # hiding one writer can incorrectly certify a sole producer.
                   "approved_state_actions": {key: state.get(key, ()) for key in
                                               ("updates", "transitions", "initialization", "cleanup")},
                   "approved_algorithm": sections.get("algorithm", {}).get("specification", {})}
        answer = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                ("Resolve the missing producer of this existing server enum. The host found actual "
                 "consumers but no writer. Choose clock_owned only when the selected approved dependency "
                 "record establishes the ordered repeating phase as a function of elapsed in-game world "
                 "days. The chosen record must identify that dependency, not merely mention a consumer. "
                 "If the value is static, manually chosen, random, or depends on another producer, "
                 "choose keep_existing. Select the exact witness reference. "
                 if missing_producer else
                 "Resolve the source of this exact finite value BEFORE consumer and typed action authoring. "
                 "The worksheet is a design draft; a named variable or a write expression is not proof "
                 "of its intended producer. Examine the exact producer evidence and ALL draft assignments. "
                 "Choose clock_owned only when the original requirements and selected named source record "
                 "establish one save-wide ordered phase determined solely by elapsed world time, with "
                 "no independent user-required writes, and the exact absolute world-day backend "
                 "preserves its timing and persistence semantics. A manually advanced timer, externally "
                 "set enum, per-dimension clock, or separately persisted phase offset is not equivalent. "
                 "A producer's real timing/harvest/UI effects must remain; only contradictory duplicate "
                 "scalar assignments may retire. Choose keep_existing if that equivalence is unproven. "
                 if source_review else
                 "Resolve this world-owned finite value using the exact persistence record selected "
                 "as the witness. World ownership alone does not establish save-wide ownership. "
                 "Choose clock_owned only if the witness and original source establish one "
                 "shared ordered phase derived from persisted elapsed world time, rather than a "
                 "per-dimension, per-player, manual, event-counted, or randomly chosen value. "
                 "A contradictory consumer draft that writes the clock-derived value cannot be "
                 "its source of truth. Keep independent user-required writes with keep_existing. "
                 if world_candidate else
                 "Resolve the exact named finite phase variable. The host proved a save-wide scalar "
                 "and an explicit dependency on the save's world clock. ") +
                "Select clock_owned ONLY "
                "if elapsed world days determine this ordered repeating phase and the clock is "
                "its sole authoritative writer. A mixed clock occurrence may delegate only the "
                "clock-derived scalar assignment; keep its independent gameplay effects. "
                "Preserve independent user-authorized manual or per-player writes with keep_existing. "
                "Phase durations are positive in-game days in the supplied order. Respect all "
                "explicit duration and ordering constraints. If unspecified, durations are a new "
                "design choice, not a fact from the user. No code.")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
            data_name="bind_save_clock_phase_" + _digest(context)[:20], parameters=schema)
        Draft202012Validator(schema).validate(answer)
        if answer["resolution"] != "clock_owned":
            if source_review:
                reviews[name] = review_identity(variable, evidence, sections)
            continue
        if source_review and not valid_witness(evidence, answer["producer_witness_ref"]):
            raise ValueError("CLOCK_STATE_SOURCE_WITNESS_INVALID")
        if abi is None:
            raise ValueError("CLOCK_STATE_INSPECTED_ABI_REQUIRED: " + name)
        original = deepcopy(variable)
        policy = {"schema": SCHEMA, "original_variable": original, "values": list(values),
                  "phase_days": list(answer["phase_days"]), "clock_abi": abi,
                  "evidence": evidence, "evidence_sha256": _digest(evidence),
                  "retired_mutations": retire, "runtime_verified": False}
        if needs_witness:
            policy["producer_witness_ref"] = answer["producer_witness_ref"]
        for item in reversed(retire):
            row = state[item["concern"]][item["index"]]
            if row["mutation"][item["offset"]] != item["assignment"]:
                raise ValueError("CLOCK_STATE_RETIRED_ASSIGNMENT_DRIFT")
            del row["mutation"][item["offset"]]
        variable["owner"] = "server"
        policies[name] = policy
    if reviews:
        scope[REVIEW] = reviews
    if not policies:
        return replace(plan, request_scope=scope) if scope != plan.request_scope else plan
    scope[KEY] = policies
    _restore_aliases(scope, policies)
    validate_policies(policies, sections, inventory=inventory)
    from .construction_behavior_state import _rebind_state_stores, _audit_saved_bindings
    from .structured_state_runtime import validate_structured_state_section
    validate_structured_state_section(state)
    _audit_saved_bindings(scope, state.get("variables", ()))
    updated = replace(plan, structured_sections=sections, request_scope=scope,
                      typed_plan_ir=(_rebind_state_stores(plan, sections)
                                     if sections != plan.structured_sections else plan.typed_plan_ir))
    updated = bind_clock_behavior_consumers(updated)
    validate_clock_state_writers(updated)
    return plan if updated == plan else updated


def render_clock_lifecycle(policies, sections):
    """Host-only Java lowering. Every reader sees one save-clock state."""
    if not policies:
        return "", ""
    validate_policies(policies, sections)
    members, lines = [], []
    for name, policy in sorted(policies.items()):
        suffix = hashlib.sha256(name.encode()).hexdigest()[:16]
        values, days = policy["values"], policy["phase_days"]
        body = [f"        long phaseDay = java.lang.Math.floorMod(day, {sum(days)}L);"]
        end = 0
        for value, length in zip(values[:-1], days[:-1], strict=True):
            end += length
            body.append(f"        if (phaseDay < {end}L) return {json.dumps(value, ensure_ascii=True)};")
        body.append(f"        return {json.dumps(values[-1], ensure_ascii=True)};")
        members.append("    private static String clockPhase_" + suffix + "(long day) {\n"
                       + "\n".join(body) + "\n    }\n")
        epoch_field = "clockEpoch_" + suffix
        epoch_body = [f"        long phaseDay = java.lang.Math.floorMod(day, {sum(days)}L);",
                      f"        long base = java.lang.Math.floorDiv(day, {sum(days)}L) * {len(days)}L;"]
        end = 0
        for index, length in enumerate(days[:-1]):
            end += length
            epoch_body.append(f"        if (phaseDay < {end}L) return base + {index}L;")
        epoch_body.append(f"        return base + {len(days)-1}L;")
        members.append(f"    private static volatile long {epoch_field};\n"
                       + f"    public static long {clock_epoch_getter(name)}() {{ return {epoch_field}; }}\n"
                       + f"    private static long computeEpoch_{suffix}(long day) {{\n"
                       + "\n".join(epoch_body) + "\n    }\n")
        local = "next_" + suffix
        lines.extend([f"        String {local} = clockPhase_{suffix}(day);",
                      f"        if (!java.util.Objects.equals(AuthoredStateModel.readState_{name}(), {local})) {{",
                      f"            AuthoredStateModel.writeState_{name}({local});", "        }",
                      f"        {epoch_field} = computeEpoch_{suffix}(day);"])
    members.append("    private static void refreshClockStates(" + SERVER + " server) {\n"
                   "        long day = java.lang.Math.floorDiv(server.overworld().getGameTime(), (long) "
                   + CONSTANTS + ".TICKS_PER_GAME_DAY);\n" + "\n".join(lines) + "\n    }\n")
    registration = ("\n        " + EVENT_OWNER + "." + EVENT_FIELD
                    + ".register(AuthoredStateLifecycle::refreshClockStates);")
    return "\n".join(members), registration
