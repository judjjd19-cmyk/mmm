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
        if (re.search(r"\b(?:single\s+)?(?:global|shared|server[- ]wide)\s+"
                      r"(?:scalar|enum|value)\s+" + pattern, declaration, re.I)
                and re.search(r"\b(?:per[- ]world save|world[- ]save|server[- ]wide save)\b", text, re.I)
                and re.search(r"\bnot\s+per[- ]player\b", text, re.I)
                and re.search(r"\bnot\s+per[- ]dimension\b", text, re.I)
                and row.get("source_requirement_id")):
            stored.append((i, row))
    if len(stored) != 1:
        return None
    i, store = stored[0]
    clocks = []
    for j, row in enumerate(_persistence_rows(sections, "load_behavior")):
        if row.get("source_requirement_id") != store["source_requirement_id"]:
            continue
        for clause in re.split(r"(?<=[.!?])\s+|\n", str(row.get("action") or "")):
            if (re.search(pattern, clause, re.I)
                    and re.search(r"\b(?:recomput\w*|comput\w*|deriv\w*)\b", clause, re.I)
                    and re.search(r"\belapsed\s+(?:in[- ]game\s+)?day(?:s|\s+count)\b", clause, re.I)
                    and re.search(r"\bmodulo\b", clause, re.I)):
                clocks.append((j, row, clause))
    if len(clocks) != 1:
        return None
    j, clock, clause = clocks[0]
    return {"stored_index": i, "stored_record": deepcopy(store),
            "load_index": j, "load_record": deepcopy(clock), "clock_clause": clause}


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


def _mutations(sections, variable):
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
                copy = value == {"kind": "context_ref", "name": name}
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
    if (not isinstance(original, dict) or original.get("owner") not in {"player", "server", "global", "system"}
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
        evidence = _evidence(sections, original)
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
    return (reference in {original["owner"] + "." + name, original["owner"] + ":" + name}
            and isinstance(evidence, dict) and policy.get("evidence_sha256") == _digest(evidence)
            and _evidence({"persistence": {"specification": {
                "stored_state": [evidence["stored_record"]],
                "load_behavior": [evidence["load_record"]],
            }}}, original) is not None)


def _restore_aliases(scope, policies):
    bindings = scope.setdefault("behavior_state_bindings", {})
    for name, policy in policies.items():
        original = policy["original_variable"]
        if original["owner"] == "server":
            continue
        for separator in (".", ":"):
            reference = original["owner"] + separator + name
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
        aliases = _aliases(policy["original_variable"])
        if _typed_mentions(plan.typed_plan_ir, aliases):
            raise ValueError("CLOCK_STATE_UNRECONCILED_TYPED_ACCESS: " + name)
        for row in plan.request_scope.get("behavior_requirements", ()):
            if aliases.intersection((*row.get("state_writes", ()), *row.get("runtime_state_writes", ()))):
                raise ValueError("CLOCK_STATE_MULTIPLE_WRITERS: " + name + "/" + row["behavior_id"])


def bind_clock_owned_state(router, plan, version):
    """Reconcile the owner and retire contradictory drafts transactionally."""
    if version != "26.2":
        return plan
    inventory = getattr(router, "_mmm_callback_abi_preflight", None)
    scope = deepcopy(plan.request_scope)
    policies = deepcopy(scope.get(KEY, {}))
    sections = deepcopy(plan.structured_sections)
    if policies:
        validate_policies(policies, sections, inventory=inventory)
        _restore_aliases(scope, policies)
    state = sections.get("state_model", {}).get("specification", {})
    for variable in state.get("variables", ()):
        name = variable["name"]
        if name in policies or variable.get("owner") not in {"player", "server", "global", "system"}:
            continue
        values = _finite_values(variable)
        evidence = _evidence(sections, variable) if values else None
        if evidence is None:
            continue
        aliases = _aliases(variable)
        if _typed_mentions(plan.typed_plan_ir, aliases):
            continue
        uses = [r for r in scope.get("behavior_requirements", ())
                if aliases.intersection((*r.get("state_reads", ()), *r.get("state_writes", ()),
                                         *r.get("runtime_state_reads", ()), *r.get("runtime_state_writes", ())))]
        if any(aliases.intersection((*r.get("state_writes", ()), *r.get("runtime_state_writes", ()))) for r in uses):
            # The previous behavior graph has a real writer obligation.
            # Do not delete it; a distinct reconciliation must prove it.
            continue
        retire = _mutations(sections, variable)
        if retire is None:
            continue
        requirements = [r for r in scope.get("requirements", ())
                        if r.get("requirement_id") == evidence["stored_record"]["source_requirement_id"]]
        if len(requirements) != 1:
            continue
        abi = inspected_clock_abi(inventory)
        if abi is None:
            if inventory is None:
                continue
            raise ValueError("CLOCK_STATE_INSPECTED_ABI_REQUIRED: " + name)
        schema = {"type": "object", "properties": {
            "resolution": {"type": "string", "enum": ["clock_owned", "keep_existing"]},
            "phase_days": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 10000},
                           "minItems": len(values), "maxItems": len(values)}},
            "required": ["resolution", "phase_days"], "additionalProperties": False}
        context = {"original_request": plan.requested_prompt, "requirement": requirements[0]["statement"],
                   "variable": variable, "values_in_order": list(values), "persistence_evidence": evidence,
                   "original_behavior_uses": uses, "contradictory_mutations": retire}
        answer = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Resolve the exact named finite phase variable. The host proved a save-wide scalar "
                "and a formula based on elapsed world days modulo a cycle. Select clock_owned ONLY "
                "if this clock is the sole authoritative writer and the listed draft cycle/self-copy "
                "assignments are erroneous or redundant. Preserve independent user-authorized "
                "manual or per-player writes by choosing keep_existing. Phase durations are positive "
                "in-game days in the provided order; preserve any explicitly requested durations. "
                "If unspecified, they are a new design choice, not a fact from the user. No code.")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
            data_name="bind_save_clock_phase_" + _digest(context)[:20], parameters=schema)
        Draft202012Validator(schema).validate(answer)
        if answer["resolution"] != "clock_owned":
            continue
        original = deepcopy(variable)
        policy = {"schema": SCHEMA, "original_variable": original, "values": list(values),
                  "phase_days": list(answer["phase_days"]), "clock_abi": abi,
                  "evidence": evidence, "evidence_sha256": _digest(evidence),
                  "retired_mutations": retire, "runtime_verified": False}
        for item in reversed(retire):
            row = state[item["concern"]][item["index"]]
            if row["mutation"][item["offset"]] != item["assignment"]:
                raise ValueError("CLOCK_STATE_RETIRED_ASSIGNMENT_DRIFT")
            del row["mutation"][item["offset"]]
        variable["owner"] = "server"
        policies[name] = policy
    if not policies:
        return plan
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
        local = "next_" + suffix
        lines.extend([f"        String {local} = clockPhase_{suffix}(day);",
                      f"        if (!java.util.Objects.equals(AuthoredStateModel.readState_{name}(), {local})) {{",
                      f"            AuthoredStateModel.writeState_{name}({local});", "        }"])
    members.append("    private static void refreshClockStates(" + SERVER + " server) {\n"
                   "        long day = java.lang.Math.floorDiv(server.overworld().getGameTime(), (long) "
                   + CONSTANTS + ".TICKS_PER_GAME_DAY);\n" + "\n".join(lines) + "\n    }\n")
    registration = ("\n        " + EVENT_OWNER + "." + EVENT_FIELD
                    + ".register(AuthoredStateLifecycle::refreshClockStates);")
    return "\n".join(members), registration
