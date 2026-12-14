"""Quarantine demonstrably invalid state drafts as explicit source work.

A source obligation is not an executable state expression or a success
receipt. Preserve the original source trigger, rejected IR and state access
requirements; only the original gameplay owner may implement the obligation.
"""
from collections.abc import Mapping
from copy import deepcopy

from .structured_state_runtime import StateSymbolTable, finite_state_values

SOURCE_DRAFT = "source_execution_required"


def guard_nonboolean_refs(expr, types):
    """Known nonboolean values in predicate positions, not comparison operands."""
    if not isinstance(expr, Mapping):
        return []
    kind = expr.get("kind")
    if kind in {"and", "or"}:
        return [item for term in expr.get("terms", ())
                for item in guard_nonboolean_refs(term, types)]
    if kind == "not":
        return guard_nonboolean_refs(expr.get("term") or expr.get("operand")
                                     or expr.get("left"), types)
    if kind in {"state_ref", "context_ref"}:
        name = expr.get("name")
        return [name] if name in types and types[name] != "boolean" else []
    if kind == "literal" and not isinstance(expr.get("value"), bool):
        return ["nonboolean literal"]
    if kind in {"number", "empty_map", "empty_list", "arithmetic", "enum_cycle", "call"}:
        return [kind]
    return []


def predicate_context_refs(expr):
    """A direct context operand in a predicate has a Boolean obligation.

    The same occurrence cannot assign that value to a scalar of a different
    family. A comparison operand is not itself a predicate.
    """
    if not isinstance(expr, Mapping):
        return set()
    kind = expr.get("kind")
    if kind in {"and", "or"}:
        return set().union(*(predicate_context_refs(term) for term in expr.get("terms", ())))
    if kind == "not":
        return predicate_context_refs(expr.get("term") or expr.get("operand") or expr.get("left"))
    if kind == "context_ref" and isinstance(expr.get("name"), str):
        return {expr["name"]}
    return set()


def predicate_context_write_conflicts(row, symbols):
    from .structured_state_runtime import _state_variable_value_kind
    predicates = predicate_context_refs(row.get("guard"))
    conflicts = {}
    for i, assignment in enumerate(row.get("mutation") or ()):
        if not isinstance(assignment, Mapping):
            continue
        value = assignment.get("value") or {}
        if (not isinstance(value, Mapping) or value.get("kind") != "context_ref"
                or value.get("name") not in predicates):
            continue
        target = assignment.get("target")
        family = _state_variable_value_kind(symbols.variables.get(target))
        if family not in {"boolean", "unknown"}:
            conflicts[i] = (target, value["name"])
    return conflicts


def has_predicate_context_write_conflict(sections):
    symbols = StateSymbolTable(sections.get("state_model", {}).get(
        "specification", {}).get("variables", ()))
    for concern, _, row in _rows(sections):
        if SOURCE_DRAFT not in row and predicate_context_write_conflicts(row, symbols):
            return True
        if SOURCE_DRAFT in row:
            marker = row[SOURCE_DRAFT]
            if not isinstance(marker, Mapping):
                continue
            original = {**row, "guard": marker.get("rejected_guard"),
                        "mutation": marker.get("rejected_mutation")}
            conflicts = predicate_context_write_conflicts(original, symbols)
            if conflicts and not any(str(d).startswith("STATE_PREDICATE_CONTEXT_WRITE_CONFLICT:")
                                     for d in marker.get("diagnostics", ())):
                return True
    return False


def overwritten_enum_targets(mutations, symbols):
    """Detect consecutive incompatible constant assignments in one transaction.

    A sequence of different unconditional enum writes is not a guarded
    state machine. Restrict detection to adjacent writes so independently
    observable/intermediate arithmetic dependencies are not discarded.
    """
    result = set()
    last_target = None
    last_value = None
    for write in mutations or ():
        target = write.get("target")
        value = write.get("value") or {}
        domain = finite_state_values(symbols.variables.get(target))
        if (domain and write.get("operator", "=") == "="
                and value.get("kind") == "literal" and value.get("value") in domain):
            if last_target == target and last_value != value["value"]:
                result.add(target)
            last_target, last_value = target, value["value"]
        else:
            last_target, last_value = None, None
    return sorted(result)


def _identity(write):
    value = write.get("value") or {}
    return (write.get("operator", "=") == "="
            and value.get("kind") == "state_ref"
            and value.get("name") == write.get("target"))


def _reads(node):
    if isinstance(node, Mapping):
        if node.get("kind") == "state_ref":
            return {node["name"]}
        return set().union(*(_reads(value) for value in node.values()))
    if isinstance(node, (tuple, list)):
        return set().union(*(_reads(value) for value in node))
    return set()


def _scope_owners(sections, scope):
    features = {row.get("requirement_id"): row for row in scope.get("requirements", ())}
    outputs = sections.get("behavior_contract", {}).get("specification", {}).get("outputs", ())
    return {item.get("source_requirement_id") for item in outputs
            if isinstance(item, Mapping) and str(item.get("side_effect") or "").strip()
            and features.get(item.get("source_requirement_id"), {}).get(
                "implementation_role", "gameplay") == "gameplay"
            and str(features.get(item.get("source_requirement_id"), {}).get(
                "statement") or "").strip()}


def incompatible_guard_comparisons(expr, symbols):
    """Reject comparisons with statically disjoint families, not unknown event inputs.

    Collection equality to a scalar is always false in the host comparator.
    Ordered operands must be numeric. Null equality remains an explicit
    existence/reset check, and comparisons of compatible families are retained.
    """
    from .structured_state_runtime import _state_expr_value_family
    invalid = []
    if isinstance(expr, Mapping):
        if expr.get("kind") == "compare":
            lhs = _state_expr_value_family(expr.get("left"), symbols)
            rhs = _state_expr_value_family(expr.get("right"), symbols)
            op = expr.get("op")
            if op in {"==", "!="}:
                if lhs != rhs and {lhs, rhs}.isdisjoint({"unknown", "null"}):
                    invalid.append(f"{lhs} {op} {rhs}")
            elif op in {"<", "<=", ">", ">="}:
                if any(kind not in {"number", "unknown"} for kind in (lhs, rhs)):
                    invalid.append(f"{lhs} {op} {rhs}")
        for value in expr.values():
            invalid.extend(incompatible_guard_comparisons(value, symbols))
    elif isinstance(expr, (list, tuple)):
        for child in expr:
            invalid.extend(incompatible_guard_comparisons(child, symbols))
    return invalid


def _draft_for(row, symbols, *, legacy=False, legacy_context=False):
    types = {name: rec.get("type") for name, rec in symbols.variables.items()}
    guard = row.get("guard")
    mutations = row.get("mutation") or []
    bad = guard_nonboolean_refs(guard, types)
    incompatible = [] if legacy else incompatible_guard_comparisons(guard, symbols)
    overwritten = overwritten_enum_targets(mutations, symbols)
    identities = [write for write in mutations if _identity(write)]
    conflicts = {} if legacy or legacy_context else predicate_context_write_conflicts(row, symbols)
    # Do not strip arbitrary real writes merely because one redundant write
    # shares their transaction. Only standalone no-effect rows or structurally
    # invalid predicates/overwritten enum transactions need source execution.
    if not (bad or incompatible or overwritten or conflicts
            or (identities and len(identities) == len(mutations))):
        return None
    diagnostics = []
    if bad:
        diagnostics.append("STATE_GUARD_NONBOOLEAN: " + ", ".join(bad))
    if incompatible:
        diagnostics.append("STATE_GUARD_INCOMPATIBLE_COMPARISON: " + ", ".join(incompatible))
    if overwritten:
        diagnostics.append("STATE_ENUM_OVERWRITTEN: " + ", ".join(overwritten))
    if identities:
        diagnostics.append("STATE_IDENTITY_MUTATION")
    if conflicts:
        diagnostics.append("STATE_PREDICATE_CONTEXT_WRITE_CONFLICT: " + ", ".join(
            f"{target} <- Boolean predicate {name}" for target, name in conflicts.values()))
    writes = set(overwritten)
    for i, write in enumerate(mutations):
        value = write.get("value") or {}
        # An invalid predicate-to-scalar assignment is not authority to write
        # that scalar. Other valid writes in the same source remain obligations.
        if i in conflicts or _identity(write):
            continue
        if (bad and write.get("operator", "=") == "="
                and value.get("kind") == "context_ref"
                and value.get("name") == write.get("target")):
            # This apparent alias is not proof of a genuine runtime write.
            # The source owner must establish whether a write is requested.
            diagnostics.append("STATE_CONTEXT_ALIAS_WRITE_UNPROVEN")
            continue
        writes.add(write["target"])
    reads = _reads(guard) | _reads(mutations) | set(overwritten)
    return {
        "diagnostics": diagnostics,
        "rejected_guard": deepcopy(guard),
        "rejected_mutation": deepcopy(mutations),
        "required_state_reads": sorted(reads & symbols.declared_names),
        "required_state_writes": sorted(writes),
        "instruction": (
            "Implement the original source trigger, conditions and observable effects "
            "on the verified Minecraft event owner. Rejected expressions are evidence "
            "of a failed draft, never executable instructions. Do not turn a missing "
            "predicate into true or invent writes. For an overwritten enum transaction, "
            "resolve the source-defined next value using the current value and actual "
            "event boundary; perform only the appropriate update, never all literals "
            "in sequence. Preserve real writes and all other source obligations."
        ),
    }


def validated_source_draft(row, symbols, concern):
    """Shared exact receipt boundary for planning AND host Java lowering.

    A draft is not a true/false guard, an empty action or proof of runtime
    completion. Reject forged/modified markers and never silently skip a bare
    missing condition. Ownership is independently checked against the actual
    request and native feature in assert_source_draft_owners.
    """
    if SOURCE_DRAFT not in row:
        return False
    marker = row[SOURCE_DRAFT]
    if (concern not in {"transitions", "updates"}
            or not isinstance(marker, Mapping)
            or not str(row.get("source_requirement_id") or "").strip()
            or not str(row.get("trigger") or "").strip()
            or row.get("mutation") != []
            or row.get("guard") is not None
            or "rejected_guard" not in marker or "rejected_mutation" not in marker
            or not isinstance(marker["rejected_mutation"], list)):
        raise ValueError("STATE_SOURCE_DRAFT_RECEIPT_INVALID")
    original = {**row, "guard": marker["rejected_guard"],
                "mutation": marker["rejected_mutation"]}
    if all(marker != _draft_for(original, symbols, **options) for options in (
            {}, {"legacy_context": True}, {"legacy": True})):
        raise ValueError("STATE_SOURCE_DRAFT_RECEIPT_INVALID")
    return True


def _rows(sections):
    state = sections.get("state_model", {}).get("specification", {})
    for concern in ("transitions", "updates"):
        for index, row in enumerate(state.get(concern, ())):
            yield concern, index, row


def repair_source_state_drafts(sections, request_scope):
    """Move invalid source-owned draft IR out of the executable worksheet.

    Non-source-owned errors remain errors for the strict typed preflight.
    No model call, guessed enum value or fake boolean is required.
    """
    result = deepcopy(sections)
    state = result.get("state_model", {}).get("specification", {})
    symbols = StateSymbolTable(state.get("variables", ()))
    owners = _scope_owners(result, request_scope)
    changed = False
    for concern, index, row in _rows(result):
        if SOURCE_DRAFT in row:
            if row.get("source_requirement_id") not in owners:
                raise ValueError("STATE_SOURCE_DRAFT_RECEIPT_INVALID")
            validated_source_draft(row, symbols, concern)
            marker = row[SOURCE_DRAFT]
            original = {**row, "guard": marker["rejected_guard"],
                        "mutation": marker["rejected_mutation"]}
            if predicate_context_write_conflicts(original, symbols):
                corrected = _draft_for(original, symbols)
                if corrected != marker:
                    row[SOURCE_DRAFT] = corrected
                    changed = True
            continue
        marker = _draft_for(row, symbols)
        if marker is None or row.get("source_requirement_id") not in owners:
            continue
        if not str(row.get("trigger") or "").strip():
            continue
        row[SOURCE_DRAFT] = marker
        if concern == "transitions":
            row["guard"] = None
        row["mutation"] = []
        changed = True
        print(f"STATE_SOURCE_EXECUTION_REQUIRED: state_model.{concern}[{index}] "
              f"owner={row['source_requirement_id']} diagnostics={marker['diagnostics']} "
              "implementation_pending=true", flush=True)
    return result if changed else sections


def assert_source_draft_owners(sections, scope, owners):
    """A deferred draft must have exactly one real feature owner, never Typed UI."""
    repair_source_state_drafts(sections, scope)
    for concern, index, row in _rows(sections):
        if SOURCE_DRAFT not in row:
            continue
        ref = f"state_model.{concern}[{index}]"
        selected = [owner.get("feature_id") for owner in owners
                    if ref in owner.get("worksheet_record_refs", ())]
        if selected != [row.get("source_requirement_id")]:
            raise ValueError("STATE_SOURCE_DRAFT_OWNER_UNBOUND: " + ref)


def _source_draft_records(sections):
    grouped = {}
    for concern, index, row in _rows(sections):
        if SOURCE_DRAFT in row:
            grouped.setdefault(row["source_requirement_id"], []).append({
                "record_ref": f"state_model.{concern}[{index}]", "record": row})
    return grouped


def restore_source_draft_remainders(plan):
    """Undo only legacy permissions copied onto a non-executable raw envelope.

    Run before any state/registry inference. The immutable worksheet draft
    remains the authority for these accesses, and is not consumed here.
    """
    from dataclasses import replace

    grouped = _source_draft_records(plan.structured_sections)
    if not grouped:
        return plan
    scope = deepcopy(plan.request_scope)
    changed = False
    for row in scope.get("behavior_requirements", ()):
        items = grouped.get(row.get("requirement_id"))
        if not items or row.get("source_status") != "source_preserved_unresolved":
            continue
        required_by_field = {
            field: {name for item in items for name in item["record"][SOURCE_DRAFT][required]}
            for field, required in (("state_reads", "required_state_reads"),
                                    ("state_writes", "required_state_writes"))
        }
        if (not row.get("trigger") and not row.get("event_binding")
                and not row.get("runtime_state_reads") and not row.get("runtime_state_writes")
                and str(row.get("intent") or "").strip() == str(row.get("source_quote") or "").strip()
                and str(row.get("effects") or "").strip() == str(row.get("source_quote") or "").strip()
                and all(set(row.get(field) or ()) <= names
                        for field, names in required_by_field.items())):
            for field in required_by_field:
                if row.get(field):
                    row[field] = []
                    changed = True
    return replace(plan, request_scope=scope) if changed else plan


def bind_source_draft_accesses(plan, router):
    """Carry source-required state accesses into the actual behavior ABI."""
    from dataclasses import replace
    from .construction_ownership import assign_behavior_records

    plan = restore_source_draft_remainders(plan)
    grouped = _source_draft_records(plan.structured_sections)
    if not grouped:
        return plan
    scope = deepcopy(plan.request_scope)
    behaviors = scope.get("behavior_requirements", ())
    by_id = {row["behavior_id"]: row for row in behaviors}
    for owner, items in grouped.items():
        owned = [row for row in behaviors if row.get("requirement_id") == owner]
        candidates = [row for row in owned
                      if row.get("source_status", "grounded") == "grounded"]
        if not candidates:
            # No executable producer exists yet. Keep the raw source and
            # deferred worksheet record intact; a source review can
            # recover the missing behavior without granting fake access.
            continue
        assignments = assign_behavior_records(router, candidates, items)
        for item in items:
            behavior = by_id[assignments[item["record_ref"]]]
            marker = item["record"][SOURCE_DRAFT]
            clock_names = set(scope.get("clock_owned_state_policies", {}))
            # A rejected draft is not a grant of write access to the sole
            # host producer. Preserve all real state obligations; clock
            # consumers observe the already-owned value.
            clock_reads = clock_names.intersection(marker["required_state_writes"])
            for field, required in (("state_reads", "required_state_reads"),
                                    ("state_writes", "required_state_writes")):
                obligations = list(marker[required])
                if field == "state_writes":
                    obligations = [name for name in obligations if name not in clock_names]
                else:
                    obligations.extend(sorted(clock_reads))
                behavior[field] = list(dict.fromkeys([
                    *(behavior.get(field) or ()), *obligations]))
    return replace(plan, request_scope=scope)
