"""Consolidate provisional numeric block fields against named storage authority.

Only generated scalar declarations with the same exact owner/type/unit/default,
one requirement, and one explicitly named persisted field can enter an alias
transaction. A closed semantic decision distinguishes equivalent descriptions
from genuinely independent counters. A second decision may retire an explicit
delegation to the same daily writer; the original obligation remains in the
receipt and its required reads are carried into that writer.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from jsonschema import Draft202012Validator

from .block_instance_day_cadence import daily_evidence

KEY = "block_state_identity_receipts"
SCHEMA = "mmm/block-state-identity-v1"
_FIELDS = ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes")
_NUMERIC = {"int", "long", "double"}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_DELEGATE = re.compile(r"\b(?:through|via|as part of)\s+(?:the\s+)?(?:normal|existing|same|regular)\s+[^.;\n]{1,120}", re.I)
_NO_REPEAT = re.compile(r"\b(?:no|without)\s+[^.;\n]{0,100}\brepeat\b[^.;\n]{0,80}\b(?:daily|day)\b", re.I)
_RELATIVE = re.compile(r"\b(?:increment\w*|decrement\w*|increas\w*|decreas\w*|advanc\w*)\b", re.I)
_INDEXED_VARIABLE_REF = re.compile(r"\bstate_model\.variables\[\d+\]")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _variables(sections):
    return sections.get("state_model", {}).get("specification", {}).get("variables", ())


def _port(variable):
    return tuple(variable.get(key) for key in ("owner", "type", "unit", "default"))


def _bounded_numeric_port(variable):
    """Exact finite interval; never infer compatible units from prose.

    Widening int/long to double is admitted only where every integral value
    is exactly representable. A double's fractional values cannot be
    silently narrowed to an integer. This is a storage ABI candidate, not
    evidence of equivalent gameplay values.
    """
    if variable.get("owner") != "block" or variable.get("type") not in _NUMERIC:
        return None
    number = r"[+-]?\d+(?:\.\d+)?"
    match = re.fullmatch(r"\s*(" + number + r")\s*(?:to|[-–—])\s*(" +
                         number + r")\s*", str(variable.get("domain") or ""), re.I)
    if not match:
        return None
    try:
        low, high = map(Decimal, match.groups())
        default = Decimal(str(variable.get("default")))
    except (InvalidOperation, ValueError):
        return None
    if not default.is_finite() or not low <= default <= high:
        return None
    kind = variable["type"]
    if kind != "double":
        bits = 32 if kind == "int" else 64
        if any(x != x.to_integral_value() for x in (low, high, default)):
            return None
        if low < -(2 ** (bits - 1)) or high >= 2 ** (bits - 1):
            return None
    # Exact decimal endpoint identity across the differently spelled ranges.
    if max(abs(low), abs(high)) > 2 ** 53:
        return None
    unit = variable.get("unit")
    if not isinstance(unit, str) or not unit.strip():
        return None
    return (unit, str(low.normalize()), str(high.normalize()), str(default.normalize()))


def _numeric_survivors(variables, anchored):
    ranks = {"int": 0, "long": 1, "double": 2}
    widest = max(ranks[v["type"]] for v in variables)
    names = [v["name"] for v in variables if ranks[v["type"]] == widest]
    return sorted(set(names) & set(anchored) if anchored else names)


def _spellings(name):
    return {name, "block." + name, "block:" + name}


def _has_reference(value, names=(), *, indexed=False):
    if isinstance(value, Mapping):
        return any(_has_reference(k, names, indexed=indexed) or
                   _has_reference(v, names, indexed=indexed) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(_has_reference(v, names, indexed=indexed) for v in value)
    return isinstance(value, str) and (value in names or
                                       (indexed and bool(_INDEXED_VARIABLE_REF.search(value))))


def _storage_records(sections, requirement):
    records = sections.get("persistence", {}).get("specification", {}).get("stored_state", ())
    return [{"index": i, "record": deepcopy(row)} for i, row in enumerate(records)
            if row.get("source_requirement_id") == requirement]


def _storage_names(records, names):
    result = set()
    for item in records:
        # State is the named data declaration, not a merely related purpose.
        text = str(item["record"].get("state") or "")
        for name in names:
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text):
                result.add(name)
    return result


def candidate_groups(plan):
    if getattr(plan, "existing_input_sha256", ""):
        # An existing project's published storage needs a real data migration.
        return []
    if (_has_reference(plan.content_design, indexed=True)
            or _has_reference(plan.typed_plan_ir, indexed=True)):
        # Removing a variable must not renumber an external worksheet owner.
        return []
    scope = plan.request_scope
    rows = scope.get("behavior_requirements", ())
    bindings = scope.get("behavior_state_bindings", {})
    variables = _variables(plan.structured_sections)
    generated = {row.get("state_name") for ref, row in bindings.items()
                 if isinstance(row, Mapping) and row.get("binding") == "new_scalar_state"
                 and row.get("original_name") == ref
                 and row.get("variable") in variables
                 and ref in _spellings(str(row.get("state_name") or ""))}
    groups = defaultdict(list)
    intervals = defaultdict(list)
    for variable in variables:
        name = variable.get("name", "")
        if (name not in generated or not _IDENT.fullmatch(name)
                or variable.get("owner") != "block" or variable.get("type") not in _NUMERIC):
            continue
        spellings = _spellings(name)
        uses = [r for r in rows if spellings.intersection(
            (*r.get("state_reads", ()), *r.get("state_writes", ())))]
        parents = {r.get("requirement_id") for r in uses}
        if (len(parents) != 1 or None in parents
                or not any(name in r.get("state_writes", ()) for r in uses)
                or any(r.get("source_status", "grounded") != "grounded" for r in uses)):
            continue
        # No unowned semantic aliases, native bindings or precompiled uses
        # are allowed to disappear through a scalar identity decision.
        if any(ref not in spellings or row.get("binding") not in {"new_scalar_state", "canonical_state"}
               for ref, row in bindings.items()
               if isinstance(row, Mapping) and row.get("state_name") == name):
            continue
        outside = {**plan.structured_sections,
                   "state_model": {"specification": {k: v for k, v in
                       plan.structured_sections.get("state_model", {}).get("specification", {}).items()
                       if k != "variables"}}}
        if (_has_reference(outside, spellings)
                or _has_reference(plan.typed_plan_ir, spellings)
                or _has_reference(plan.content_design, spellings)):
            continue
        parent = next(iter(parents))
        groups[(parent, _port(variable))].append(deepcopy(variable))
        interval = _bounded_numeric_port(variable)
        if interval is not None:
            intervals[(parent, interval)].append(deepcopy(variable))
    result = []
    for (parent, _), group in groups.items():
        if len(group) < 2:
            continue
        names = {v["name"] for v in group}
        records = _storage_records(plan.structured_sections, parent)
        anchored = _storage_names(records, names)
        requirements = [r for r in scope.get("requirements", ()) if r.get("requirement_id") == parent]
        if len(requirements) != 1 or not anchored or anchored == names:
            continue
        result.append({"requirement": deepcopy(requirements[0]), "variables": group,
                       "stored_records": records, "stored_names": sorted(anchored),
                       "uses": [deepcopy(r) for r in rows if r.get("requirement_id") == parent]})
    # A persisted declaration may name a logical value in prose, while the
    # provisional scalar fields use different names and numeric types. Offer
    # that complete same-instance group to the semantic identity resolver.
    # Exact old-style named groups retain priority and are never double-owned.
    claimed = {v["name"] for group in result for v in group["variables"]}
    for (parent, interval), group in intervals.items():
        group = [v for v in group if v["name"] not in claimed]
        if len(group) < 2:
            continue
        names = {v["name"] for v in group}
        records = _storage_records(plan.structured_sections, parent)
        anchored = _storage_names(records, names)
        canonical = _numeric_survivors(group, anchored)
        requirements = [r for r in scope.get("requirements", ()) if r.get("requirement_id") == parent]
        if (len(requirements) != 1 or not records or len(anchored) > 1
                or not canonical or not names - set(anchored or canonical[:1])):
            continue
        result.append({"requirement": deepcopy(requirements[0]), "variables": group,
                       "stored_records": records, "stored_names": sorted(anchored),
                       "identity_basis": "bounded_numeric_storage",
                       "interval": list(interval), "canonical_candidates": canonical,
                       "uses": [deepcopy(r) for r in rows if r.get("requirement_id") == parent]})
    return result


def _merged_variable(originals, canonical):
    survivor = next(v for v in originals if v["name"] == canonical)
    intervals = {_bounded_numeric_port(v) for v in originals}
    if len(intervals) == 1 and None not in intervals:
        # Equivalent normalized bounds need one declaration, not two
        # concatenated domain expressions that the runtime cannot parse.
        return deepcopy(survivor)
    # Keep all domain clauses, not just the name or the weakest constraint.
    domains = []
    for v in [survivor, *(v for v in originals if v["name"] != canonical)]:
        domain = str(v.get("domain") or "")
        for original in originals:
            name = original["name"]
            domain = re.sub(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])",
                            canonical, domain)
        if domain and domain not in domains:
            domains.append(domain)
    return {**survivor, "domain": "\n".join(domains)}


def _normalize_row(row, canonical, aliases):
    result = deepcopy(row)
    remap = {ref: canonical for alias in aliases for ref in _spellings(alias)}
    for field in ("state_reads", "state_writes"):
        if field in result:
            result[field] = list(dict.fromkeys(remap.get(name, name) for name in result[field]))
    # Relative numeric updates cannot read a different default slot.
    if canonical in result.get("state_writes", ()) and _RELATIVE.search(str(result.get("effects") or "")):
        result["state_reads"] = list(dict.fromkeys([*result.get("state_reads", ()), canonical]))
    return result


def _delegation_evidence(source, target, canonical):
    if (source["behavior_id"] == target["behavior_id"]
            or source.get("requirement_id") != target.get("requirement_id")
            or source.get("source_status", "grounded") != "grounded"
            or source.get("event_binding") or source.get("source_site_ref")
            or source.get("runtime_state_writes")
            or set(source.get("state_writes", ())) != {canonical}
            or set(target.get("state_writes", ())) != {canonical}
            or not daily_evidence(target) or daily_evidence(source)):
        return None
    from .source_occurrence_integrity import occurrence_family
    from .host_action_occurrence import select_original_player_action
    if occurrence_family(source) or select_original_player_action(source):
        return None
    effects = str(source.get("effects") or "")
    through, no_repeat = _DELEGATE.search(effects), _NO_REPEAT.search(effects)
    if not through or not no_repeat:
        return None
    return {"through": through.group(0), "no_repeat": no_repeat.group(0)}


def _merged_rows(uses, canonical, aliases, delegations):
    rows = [_normalize_row(row, canonical, aliases) for row in uses]
    active = {row["behavior_id"]: row for row in rows}
    removed = set()
    for decision in delegations:
        source, target = decision["source"], decision["target"]
        if (source not in active or target not in active or source in removed
                or target in removed or target in {r["source"] for r in delegations}
                or _delegation_evidence(active[source], active[target], canonical) != decision.get("evidence")):
            raise ValueError("BLOCK_STATE_DELEGATION_AUTHORITY_DRIFT")
        for field in ("state_reads", "runtime_state_reads"):
            merged = list(dict.fromkeys([*active[target].get(field, ()), *active[source].get(field, ())]))
            if merged:
                active[target][field] = merged
        removed.add(source)
    return [row for row in rows if row["behavior_id"] not in removed]


def _choose_aliases(router, group):
    from .model_finite_selection import membership_schema, selected_members
    names = [v["name"] for v in group["variables"]]
    bounded = group.get("identity_basis") == "bounded_numeric_storage"
    canonical_candidates = group.get("canonical_candidates", group["stored_names"])
    candidates = [name for name in names if name not in group["stored_names"]]
    def branch(survivors, alias_names):
        properties = {"canonical": {"type": "string", "enum": survivors},
                      "aliases": membership_schema(alias_names)}
        if bounded:
            properties["storage_witness"] = {"type": "integer",
                "enum": [r["index"] for r in group["stored_records"]]}
        return {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}
    branches = ([branch([name], [alias for alias in candidates if alias != name])
                 for name in canonical_candidates] if bounded
                else [branch(canonical_candidates, candidates)])
    schema = branches[0] if len(branches) == 1 else {"anyOf": branches}
    context = group
    answer = router.generate_structured_data("planner", [
        {"role": "system", "content": (
            "Adjudicate storage identity, not similar names. The supplied fields have compatible "
            "scalar ABIs and belong to one original requirement. Choose a named persisted field "
            "and only aliases that represent its identical per-instance value at every lifecycle "
            "stage, with the same reset, update, bounds and readers. Separate counters, timers, "
            "flags, temporary stages and distinct stored fields must remain separate. If uncertain "
            "set every alias port false. When no alias is selected the host keeps all "
            "fields separate and ignores the unused canonical selector. Each candidate "
            "has exactly one boolean port; true includes it and false keeps it separate. "
            "For bounded numeric storage, select the exact persisted record describing one "
            "logical value. Choose only aliases with identical value, lifecycle and scale, "
            "even if their provisional ABI differs. The canonical candidate is lossless. "
            "Do not include the canonical field in its own alias set. If the persistence "
            "record is ambiguous or describes independent values, keep them separate. "
            "Do not change original operations or write Java.")},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        data_name="resolve_block_scalar_identity_" + _digest(context)[:20], parameters=schema)
    Draft202012Validator(schema).validate(answer)
    alias_names = [name for name in candidates if not bounded or name != answer["canonical"]]
    aliases = selected_members(alias_names, answer["aliases"])
    return {"canonical": answer["canonical"] if aliases else "KEEP_SEPARATE",
            "aliases": aliases,
            **({"storage_witness": answer["storage_witness"]} if bounded else {})}


def _choose_delegations(router, scope, uses, canonical, aliases):
    normalized = [_normalize_row(row, canonical, aliases) for row in uses]
    # Never remove an occurrence owned by an external action, event, or
    # a finalized requirement/source receipt.
    other = {k: v for k, v in scope.items() if k not in {
        "behavior_requirements", "block_instance_sampling", KEY}}
    result = []
    for source in normalized:
        if _has_reference(other, {source["behavior_id"]}):
            continue
        options = [{"source": source["behavior_id"], "target": target["behavior_id"], "evidence": evidence}
                   for target in normalized if (evidence := _delegation_evidence(source, target, canonical))]
        if not options:
            continue
        schema = {"type": "object", "properties": {"choice": {"type": "integer",
                   "enum": [-1, *range(len(options))]}}, "required": ["choice"], "additionalProperties": False}
        context = {"source": source, "same_requirement_writers": normalized, "options": options}
        answer = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "The source explicitly delegates its update to an existing recurring operation and "
                "disclaims a separate daily repeat. Select a target ONLY if its original predicate "
                "and effects cover ALL source conditions and results, with no extra native mutation, "
                "notification, lifecycle or ordering obligation. The host merges the original read "
                "dependencies and retains the source receipt; the target executes only once. If any "
                "separate effect or uncertainty exists, select -1. Do not invent code.")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
            data_name="resolve_redundant_block_writer_" + _digest(context)[:20], parameters=schema)
        Draft202012Validator(schema).validate(answer)
        if answer["choice"] != -1:
            result.append(options[answer["choice"]])
    return result


def _validate_receipt(receipt, variables):
    if not isinstance(receipt, Mapping) or receipt.get("schema") != SCHEMA:
        raise ValueError("BLOCK_STATE_IDENTITY_RECEIPT_INVALID")
    evidence, decision = receipt.get("evidence"), receipt.get("decision")
    if (not isinstance(evidence, Mapping) or not isinstance(decision, Mapping)
            or receipt.get("evidence_sha256") != _digest(evidence)
            or receipt.get("runtime_verified") is not False):
        raise ValueError("BLOCK_STATE_IDENTITY_EVIDENCE_DRIFT")
    canonical, aliases = decision["canonical"], decision["aliases"]
    originals = evidence["variables"]
    names = {v["name"] for v in originals}
    anchored = _storage_names(evidence["stored_records"], names)
    if evidence.get("identity_basis") == "bounded_numeric_storage":
        ports = {_bounded_numeric_port(v) for v in originals}
        abi_valid = (len(ports) == 1 and None not in ports
                     and list(next(iter(ports))) == evidence.get("interval")
                     and anchored <= {canonical}
                     and canonical in _numeric_survivors(originals, anchored)
                     and decision.get("storage_witness") in
                         {r["index"] for r in evidence["stored_records"]})
    else:
        abi_valid = len({_port(v) for v in originals}) == 1 and anchored == {canonical}
    if (not isinstance(aliases, list) or aliases != sorted(set(aliases)) or not aliases
            or canonical in aliases or names != {canonical, *aliases}
            or len(names) != len(originals)
            or not abi_valid
            or any(v.get("owner") != "block" or v.get("type") not in _NUMERIC for v in originals)
            or any(r.get("requirement_id") != evidence["requirement"]["requirement_id"]
                   for r in evidence["uses"])):
        raise ValueError("BLOCK_STATE_IDENTITY_DECLARATION_DRIFT")
    merged = _merged_variable(originals, canonical)
    if ([v for v in variables if v.get("name") == canonical] != [merged]
            or any(v.get("name") in aliases for v in variables)):
        raise ValueError("BLOCK_STATE_IDENTITY_DECLARATION_DRIFT")
    _merged_rows(evidence["uses"], canonical, aliases, decision["delegations"])
    return canonical, aliases, merged


def alias_binding_valid(reference, binding, variables):
    receipt = binding.get("block_state_identity_receipt")
    if receipt is None:
        return False
    canonical, aliases, _ = _validate_receipt(receipt, variables)
    return binding.get("state_name") == canonical and any(reference in _spellings(alias) for alias in aliases)


def _install_alias_bindings(scope, receipt, variables):
    canonical, aliases, merged = _validate_receipt(receipt, variables)
    bindings = scope.setdefault("behavior_state_bindings", {})
    for ref, binding in list(bindings.items()):
        if binding.get("state_name") == canonical and binding.get("binding") == "new_scalar_state":
            bindings[ref] = {**binding, "variable": deepcopy(merged)}
    for alias in aliases:
        for ref in _spellings(alias):
            previous = bindings.get(ref)
            if (previous is not None and previous.get("state_name") not in {alias, canonical}
                    or previous is not None and previous.get("binding") not in {"new_scalar_state", "canonical_state"}):
                raise ValueError("BLOCK_STATE_ALIAS_BINDING_CONFLICT: " + ref)
            bindings[ref] = {"original_name": ref, "binding": "canonical_state",
                             "state_name": canonical, "semantic_status": "host_reconciled_block_scalar_identity",
                             "block_state_identity_receipt": deepcopy(receipt)}


def restore_block_state_alias_bindings(plan):
    receipts = plan.request_scope.get(KEY)
    if not receipts:
        return plan
    scope = deepcopy(plan.request_scope)
    for receipt in receipts.values():
        _install_alias_bindings(scope, receipt, _variables(plan.structured_sections))
    return replace(plan, request_scope=scope) if scope != plan.request_scope else plan


def restore_block_state_declarations_for_replanning(plan):
    """Retire a behavior-bound alias decision before replacing its graph.

    The old declaration was merged by this host receipt, not removed from
    the source design. Restore its original exact ports so new behavior
    inference cannot encounter an orphaned receipt or invent a new alias.
    """
    receipts = plan.request_scope.get(KEY)
    if not receipts:
        return plan
    sections = deepcopy(plan.structured_sections)
    variables = sections["state_model"]["specification"]["variables"]
    for receipt in receipts.values():
        canonical, aliases, _ = _validate_receipt(receipt, variables)
        originals = deepcopy(receipt["evidence"]["variables"])
        offset = next(i for i, v in enumerate(variables) if v["name"] == canonical)
        variables[offset:offset + 1] = originals
    scope = deepcopy(plan.request_scope)
    scope.pop(KEY, None)
    # The caller retires the complete behavior graph and all of its access
    # receipts atomically. The typed state store is rederived from the
    # restored declarations, not left with the previous storage ABI.
    from .construction_behavior_state import _rebind_state_stores
    from .structured_state_runtime import validate_structured_state_section
    validate_structured_state_section(sections["state_model"]["specification"])
    return replace(plan, structured_sections=sections, request_scope=scope,
                   typed_plan_ir=_rebind_state_stores(plan, sections))


def validate_block_state_identity(plan):
    """Prove all retained owners and migrated ports before lowering/replay."""
    scope = plan.request_scope
    from .autonomous_native_partition import validate_partitions
    validate_partitions(plan)
    receipts = scope.get(KEY, {})
    if not isinstance(receipts, dict):
        raise ValueError("BLOCK_STATE_IDENTITY_LEDGER_INVALID")
    rows = {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}
    variables = _variables(plan.structured_sections)
    binding_table = scope.get("behavior_state_bindings", {})
    used_aliases = set()
    for key, receipt in receipts.items():
        canonical, aliases, _ = _validate_receipt(receipt, variables)
        evidence, decision = receipt["evidence"], receipt["decision"]
        parent = evidence["requirement"]["requirement_id"]
        if (key != canonical or used_aliases.intersection({canonical, *aliases})
                or [r for r in scope.get("requirements", ()) if r.get("requirement_id") == parent] != [evidence["requirement"]]
                or _storage_records(plan.structured_sections, parent) != evidence["stored_records"]):
            raise ValueError("BLOCK_STATE_IDENTITY_SOURCE_DRIFT")
        used_aliases.update({canonical, *aliases})
        for alias in aliases:
            for ref in _spellings(alias):
                binding = binding_table.get(ref, {})
                if binding.get("block_state_identity_receipt") != receipt or not alias_binding_valid(ref, binding, variables):
                    raise ValueError("BLOCK_STATE_ALIAS_BINDING_DRIFT: " + ref)
        expected = _merged_rows(evidence["uses"], canonical, aliases, decision["delegations"])
        # Permit only later inspected event binding and additional verified
        # dependency edges; all original effects, triggers and writes remain.
        for row in expected:
            actual = rows.get(row["behavior_id"])
            # An exact source partition preserves the original semantic
            # envelope in its own validated receipt while moving later
            # physical effects to an independent callback.
            projected = scope.get("autonomous_native_partitions", {}).get(row["behavior_id"])
            semantic = projected["original_behavior"] if projected else actual
            if actual is None or semantic is None or any(semantic.get(k) != row.get(k) for k in
                                     ("requirement_id", "intent", "trigger", "effects", "source_quote")):
                raise ValueError("BLOCK_STATE_IDENTITY_CONSUMER_DRIFT: " + row["behavior_id"])
            if any(not set(row.get(field, ())) <= set(actual.get(field, ())) for field in _FIELDS):
                raise ValueError("BLOCK_STATE_IDENTITY_ACCESS_LOST: " + row["behavior_id"])
        for item in decision["delegations"]:
            if item["source"] in rows:
                raise ValueError("BLOCK_STATE_DELEGATED_WRITER_REAPPEARED: " + item["source"])
        if any(set(ref for alias in aliases for ref in _spellings(alias)).intersection(
                (*r.get("state_reads", ()), *r.get("state_writes", ()),
                 *r.get("runtime_state_reads", ()), *r.get("runtime_state_writes", ()))) for r in rows.values()):
            raise ValueError("BLOCK_STATE_RETIRED_PORT_REAPPEARED: " + canonical)
    for ref, binding in binding_table.items():
        if isinstance(binding, Mapping) and binding.get("block_state_identity_receipt") is not None:
            if binding["block_state_identity_receipt"] not in receipts.values():
                raise ValueError("BLOCK_STATE_ALIAS_RECEIPT_UNOWNED: " + ref)


def reconcile_block_state_identity(router, plan):
    if plan.request_scope.get(KEY):
        validate_block_state_identity(plan)
        return plan
    if router is None:
        return plan
    groups = candidate_groups(plan)
    if not groups:
        return plan
    scope, sections = deepcopy(plan.request_scope), deepcopy(plan.structured_sections)
    receipts = {}
    for group in groups:
        choice = _choose_aliases(router, group)
        if choice["canonical"] == "KEEP_SEPARATE":
            continue
        canonical, aliases = choice["canonical"], sorted(choice["aliases"])
        originals = [v for v in group["variables"] if v["name"] in {canonical, *aliases}]
        # Restrict the receipt to rows affected by this identity or delegation.
        # The model sees the entire requirement, while unrelated owners remain
        # outside the persistent transformation and retain their own changes.
        uses = [r for r in group["uses"] if {canonical, *aliases}.intersection(
            (*r.get("state_reads", ()), *r.get("state_writes", ())))]
        # Groups with overlapping behavior rows require a joint decision, not
        # two independently applied transformations.
        affected = {r["behavior_id"] for r in uses}
        if any(affected.intersection(r["behavior_id"] for r in item["evidence"]["uses"])
               for item in receipts.values()):
            raise ValueError("BLOCK_STATE_IDENTITY_OVERLAPPING_GROUPS")
        delegations = _choose_delegations(router, scope, uses, canonical, aliases)
        evidence = {**group, "variables": originals, "uses": uses}
        receipt = {"schema": SCHEMA, "evidence": evidence, "evidence_sha256": _digest(evidence),
                   "decision": {"canonical": canonical, "aliases": aliases, "delegations": delegations,
                                **({"storage_witness": choice["storage_witness"]}
                                   if "storage_witness" in choice else {})},
                   "runtime_verified": False}
        state = sections["state_model"]["specification"]
        merged = _merged_variable(originals, canonical)
        state["variables"] = [merged if v["name"] == canonical else v
                              for v in state["variables"] if v["name"] not in aliases]
        replacements = {r["behavior_id"]: r for r in _merged_rows(uses, canonical, aliases, delegations)}
        scope["behavior_requirements"] = [
            replacements.get(r["behavior_id"], r) for r in scope["behavior_requirements"]
            if r["behavior_id"] not in affected or r["behavior_id"] in replacements]
        _install_alias_bindings(scope, receipt, state["variables"])
        receipts[canonical] = receipt
        # Changed accesses invalidate only their earlier instance decisions.
        sampled = scope.get("block_instance_sampling")
        if isinstance(sampled, dict):
            for identity in affected:
                sampled.pop(identity, None)
        # The exact field ABI and access graph changed. Rebuild only this
        # requirement's physical state contract before freezing artifact jobs.
        placed = scope.get("placed_instance_state_contracts")
        if isinstance(placed, dict):
            placed.pop(group["requirement"]["requirement_id"], None)
    if not receipts:
        return plan
    scope[KEY] = receipts
    from .construction_behavior_state import _rebind_state_stores, _audit_saved_bindings
    from .structured_state_runtime import validate_structured_state_section
    validate_structured_state_section(sections["state_model"]["specification"])
    _audit_saved_bindings(scope, _variables(sections))
    updated = replace(plan, structured_sections=sections, request_scope=scope,
                      typed_plan_ir=_rebind_state_stores(plan, sections))
    validate_block_state_identity(updated)
    return updated
