"""Compile new source-owned cyclic registry projections from real Java inputs.

The target game cannot have a getter for every newly requested mod feature.
A projection is neither a guessed native getter nor an immutable substitute
for live state: the clock is inspected, the members already exist in accepted
prerequisite Java, and the host compiles the finite policy into a live read.
Unspecified policy choices are new design, not verified gameplay observations.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import PurePosixPath

from .registry_membership_constraints import (
    feasible_membership_masks,
    validate_complete_membership,
)
from .registry_projection_contract import (
    collection_type,
    field_matches,
    recurrence_evidence,
    registry_matches,
)

LEGACY_CLOCK_REGISTRY_PROJECTION = "mmm/clock-indexed-registry-projection-v4"
_CONTRACT = "mmm/clock-indexed-registry-projection-v5"
_MEMBERSHIP_RULES = ("varying", "pairwise_distinct")
_MEMBERSHIP_INSTRUCTION = (
    "Read the original approved requirement and registry purpose as whole texts. "
    "Select pairwise_distinct only when they require every pair of phases in one "
    "cycle to have different sets of members. Shared individual members are allowed. "
    "Select varying if a set can recur in different phases, or if an overall change "
    "is specified without ruling out repeat sets. Honor exceptions and negation. "
    "The original approved requirement takes precedence over the registry purpose. "
    "Give the ID of the supplied evidence that establishes the rule. If neither "
    "text defines a rule about repeat sets, select varying and cite original_source."
)
_GAME_DAY_TICKS_REF = "net.minecraft.SharedConstants#TICKS_PER_GAME_DAYI"
_GAME_DAY_TICKS_JAVA = "net.minecraft.SharedConstants.TICKS_PER_GAME_DAY"
_FQCN = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_MAX_FIELDS = 128


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _registry_records(behavior, source_name, source_records):
    records = {}
    for entry in source_records:
        if not isinstance(entry, Mapping):
            continue
        ref, record = entry.get("record_ref"), entry.get("record")
        if (not isinstance(ref, str)
                or not re.fullmatch(r"resources_and_ui\.registries\[\d+\]", ref)
                or not isinstance(record, Mapping)
                or record.get("source_requirement_id") != behavior.get("requirement_id")
                or not registry_matches(source_name, record)
                or recurrence_evidence(behavior, record) is None):
            continue
        row = {"record_ref": ref, "record": dict(record)}
        if ref in records and records[ref] != row:
            raise ValueError("CLOCK_REGISTRY_SOURCE_RECORD_DRIFT")
        records[ref] = row
    return [records[ref] for ref in sorted(records)]



def _select_registry_policy(behavior, source_name, source_records):
    """Select the authoritative source policy, not the consumer's UI trigger.

    The preflight supplies the original sibling feature behaviors. A panel
    opening or an item interaction can sample a periodic producer even if
    its own occurrence is not a clock boundary. Never invent a trigger or
    borrow a policy from an unrelated requirement.
    """
    direct = _registry_records(behavior, source_name, source_records)
    if direct:
        return (behavior, direct) if len(direct) == 1 else (None, [])
    candidates = []
    for candidate in behavior.get("_source_policy_behaviors", ()):
        if (not isinstance(candidate, Mapping)
                or candidate.get("requirement_id") != behavior.get("requirement_id")):
            continue
        matches = _registry_records(candidate, source_name, source_records)
        if len(matches) == 1:
            candidates.append((candidate, matches))
    # An explicit declaration of the same observation takes precedence over
    # other same-requirement policies. Ambiguous authorities stay unresolved.
    exact = [pair for pair in candidates
             if source_name in (pair[0].get("runtime_state_reads") or ())]
    if exact:
        candidates = exact
    distinct = {}
    for candidate, records in candidates:
        identity = _digest([records, {key: candidate.get(key) for key in (
            "requirement_id", "source_quote", "trigger", "intent", "effects")}])
        distinct[identity] = (candidate, records)
    return next(iter(distinct.values())) if len(distinct) == 1 else (None, [])


def _fields(declarations):
    from .host_prerequisite_api import inspected_prerequisite_symbols
    trusted = [
        row for row in declarations if isinstance(row, Mapping)
        and row.get("authority") == "materialized_prerequisite_declarations"
        and isinstance(row.get("path"), str)
        and row["path"].startswith("src/main/java/")
        and row["path"].endswith(".java")
        and ".." not in PurePosixPath(row["path"]).parts
        and isinstance(row.get("source_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"])
    ]
    symbols = inspected_prerequisite_symbols(trusted)
    result = []
    for ref, row in sorted(symbols.items()):
        if (not isinstance(row, Mapping)
                or row.get("kind") != "FIELD"
                or row.get("provenance") != "materialized_prerequisite_declaration"
                or row.get("static") is not True
                or row.get("final") is not True
                or row.get("registered") is not True
                or not int(row.get("access") or 0) & 1):
            continue
        owner, name, kind = row.get("owner"), row.get("name"), row.get("return_type")
        cls = symbols.get(owner, {})
        if (not isinstance(owner, str) or not _FQCN.fullmatch(owner)
                or not isinstance(name, str) or not _IDENT.fullmatch(name)
                or not isinstance(kind, str) or not _FQCN.fullmatch(kind)
                or kind.startswith(("java.", "javax."))
                or cls.get("kind") != "CLASS"
                or cls.get("provenance") != "materialized_prerequisite_declaration"
                or not isinstance(cls.get("source_hash"), str)):
            continue
        result.append({"ref": ref, "owner": owner, "name": name,
                       "type": kind, "source_hash": cls["source_hash"]})
    return result


def resolve_inspected_clock(callback_params, symbols, inspected_planner=None, *, source="game_time"):
    """Resolve a clock on the authoritative level of the inspected callback."""
    from .runtime_source_graph import unique_inspected_runtime_read
    from .runtime_source_scheduler import _inspected_chain_candidates
    from .ui_public_world_read import public_world_read
    clock = public_world_read(source, callback_params, symbols)
    if clock is None:
        clock = unique_inspected_runtime_read(source, callback_params, symbols, "long")
    if clock is None:
        options = _inspected_chain_candidates(
            source, callback_params, symbols, "long",
            inspected_planner=inspected_planner)
        if len(options) == 1:
            clock = options[0]
    return clock


def inspected_game_clock(callback_params, symbols, inspected_planner=None, *, source="game_time"):
    """Return the checked clock in the registry projection's receipt format."""
    clock = resolve_inspected_clock(callback_params, symbols, inspected_planner, source=source)
    if not isinstance(clock, Mapping) or clock.get("java_type") != "long":
        return None
    refs = list(clock.get("source_symbol_refs") or [clock.get("source_symbol_ref")])
    expression = clock.get("expression")
    if (not refs or any(not isinstance(ref, str) or ref not in symbols for ref in refs)
            or not isinstance(expression, str)
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*\(\))+", expression)):
        return None
    return {"expression": expression, "refs": sorted(set(refs)), "java_type": "long"}


def _projection_clock(unit, callback_params, symbols, inspected_planner):
    if unit != "day":
        return inspected_game_clock(callback_params, symbols, inspected_planner)
    # A Minecraft date follows the world's calendar clock, which can be
    # advanced or paused independently of the server's elapsed game ticks.
    field = symbols.get(_GAME_DAY_TICKS_REF, {})
    if (field.get("kind") != "FIELD" or field.get("return_type") != "int"
            or int(field.get("access") or 0) & 0x19 != 0x19):
        return None
    for source in ("overworld_clock_time", "day_time"):
        clock = inspected_game_clock(callback_params, symbols, inspected_planner, source=source)
        if clock is not None:
            return {**clock, "phase_duration_ref": _GAME_DAY_TICKS_REF}
    return None


def _membership_sources(source_quote, registry_record):
    texts = {"original_source": source_quote, "registry_purpose": registry_record.get("purpose")}
    return {name: value for name, value in texts.items()
            if isinstance(value, str) and value.strip()}


def _distinct_memberships(policy, sources):
    if (not isinstance(policy, Mapping) or set(policy) != {"rule", "evidence_source"}
            or policy["rule"] not in _MEMBERSHIP_RULES
            or policy["evidence_source"] not in tuple(sources)):
        raise ValueError("CLOCK_REGISTRY_MEMBERSHIP_RULE_INVALID")
    return policy["rule"] == "pairwise_distinct"


def _lower(fact):
    if (not isinstance(fact, Mapping)
            or fact.get("schema") not in (_CONTRACT, LEGACY_CLOCK_REGISTRY_PROJECTION)
            or fact.get("runtime_verified") is not False):
        raise ValueError("CLOCK_REGISTRY_RECEIPT_INVALID")
    fields, masks = fact["fields"], fact["masks"]
    phases, ticks = fact["phase_count"], fact["ticks_per_phase"]
    if (type(phases) is not int or not 2 <= phases <= 8
            or not isinstance(fields, list) or not 1 <= len(fields) <= _MAX_FIELDS
            or not isinstance(masks, list) or len(fields) != len(masks)
            or any(type(mask) is not int or not 0 <= mask < (1 << phases)
                   for mask in masks)):
        raise ValueError("CLOCK_REGISTRY_POLICY_INVALID")
    if (len({field["ref"] for field in fields}) != len(fields)
            or len({field["type"] for field in fields}) != 1):
        raise ValueError("CLOCK_REGISTRY_FIELD_ABI_CONFLICT")
    if not isinstance(fact.get("recurrence_evidence"), Mapping):
        raise ValueError("CLOCK_REGISTRY_RECURRENCE_EVIDENCE_REQUIRED")
    if not registry_matches(fact["source_name"], fact["registry"]["record"]):
        raise ValueError("CLOCK_REGISTRY_SOURCE_DOMAIN_MISMATCH")
    for field in fields:
        if (not field_matches(fact["source_name"], field)
                or not _FQCN.fullmatch(field["owner"])
                or not _IDENT.fullmatch(field["name"])
                or field["ref"] != "materialized:" + field["owner"] + "#" + field["name"]):
            raise ValueError("CLOCK_REGISTRY_FIELD_IDENTITY_INVALID")
    # Old receipts can reproduce their accepted Java and digest. They have
    # no stored membership rule and are re-planned for active authoring.
    distinct_phases = False
    if fact["schema"] == _CONTRACT:
        distinct_phases = _distinct_memberships(
            fact.get("membership_rule"),
            _membership_sources(fact["source_quote"], fact["registry"]["record"]))
    elif "membership_rule" in fact:
        raise ValueError("CLOCK_REGISTRY_RECEIPT_INVALID")
    validate_complete_membership(phases, len(fields), masks, distinct_phases=distinct_phases)
    groups = [
        [field for field, mask in zip(fields, masks) if mask & (1 << phase)]
        for phase in range(phases)
    ]
    clock = fact["clock"]
    if (clock.get("java_type") != "long" or not clock.get("refs")
            or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*\(\))+", clock["expression"])):
        raise ValueError("CLOCK_REGISTRY_LIVE_CLOCK_INVALID")
    refs = set(clock["refs"])
    if fact["schema"] == _CONTRACT and fact["recurrence_evidence"].get("unit") == "day":
        if (ticks is not None or clock.get("phase_duration_ref") != _GAME_DAY_TICKS_REF
                or not clock["expression"].endswith((".getOverworldClockTime()", ".getDayTime()"))):
            raise ValueError("CLOCK_REGISTRY_GAME_DAY_CLOCK_INVALID")
        refs.add(_GAME_DAY_TICKS_REF)
        cycle = str(phases) + "L * " + _GAME_DAY_TICKS_JAVA
        duration = _GAME_DAY_TICKS_JAVA
    else:
        if type(ticks) is not int or not 1 <= ticks <= 2147483647:
            raise ValueError("CLOCK_REGISTRY_PHASE_TICKS_INVALID")
        cycle = str(phases * ticks) + "L"
        duration = str(ticks) + "L"
    # The value is selected on each actual callback invocation, not cached as
    # a fixed list and not derived from wall-clock time. FloorMod handles
    # negative game time, and the host bounds the cycle before emitting Java.
    kind = fact["result_type"]
    if kind not in {"java.util.List", "java.util.Set"}:
        raise ValueError("CLOCK_REGISTRY_RESULT_TYPE_INVALID")
    # List.of is appropriate for registered object values. Set.copyOf also
    # tolerates aliases of the same registered object, unlike Set.of.
    groups_java = ["java.util.List.of(" + ", ".join(
        field["owner"] + "." + field["name"] for field in group) + ")"
        for group in groups]
    if kind == "java.util.Set":
        groups_java = ["java.util.Set.copyOf(" + group + ")" for group in groups]
    expression = ("java.util.List.of(" + ", ".join(groups_java)
                  + ").get((int) (java.lang.Math.floorMod("
                  + clock["expression"] + ", " + cycle + ") / " + duration + "))")
    return {
        "java_type": kind, "expression": expression,
        "provenance": "host_authored_checked_source_unverified",
        "source_symbol_refs": sorted(refs | {
            field["ref"] for group in groups for field in group
        }),
        "key_types": {}, "item_types": [fields[0]["type"]],
        # Immutable container of registered object identities: a snapshot ABI.
        "snapshot_kind": "stable_membership",
        "clock_registry_projection": dict(fact),
        "clock_registry_projection_sha256": _digest(fact),
        "runtime_verified": False,
    }


def _decision(delegate, schema, context, name, *, instruction=""):
    from .fixed_template_generation import _validate_native_arguments
    return _validate_native_arguments(delegate.generate_structured_data(
        "coder", [{"role": "system", "content": (
            "Author one bounded decision for a new source-owned registry "
            "projection. All reference IDs are host-owned, not proposed "
            "Java names. The host has already selected a periodic source "
            "contract. Author only its requested policy page; do not replace "
            "live mutable storage or invent registry entries. Unspecified "
            "cycle lengths and memberships are new unverified design choices. " + instruction)},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False,
                                                  sort_keys=True)}],
        data_name=name, parameters=schema,
    ), schema)


def _schema(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _int(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def try_clock_registry_projection(
    router, *, graph, behavior, callback_params, symbols, source_records,
    materialized_prerequisite_api, inspected_planner=None, shared_plan=None,
):
    """Return a live typed collection plan, or None when this route is inapplicable."""
    from .construction_behavior_state import _runtime_owned_state_reference
    from .runtime_source_authority import original_source_mutates_named_value
    name = graph.get("source_name")
    binding = graph.get("binding")
    requested = graph.get("required_java_type")
    if (not isinstance(behavior, Mapping) or not isinstance(name, str)
            or requested not in (None, "java.util.List", "java.util.Set")
            or name not in (behavior.get("runtime_state_reads") or ())
            or name in (behavior.get("runtime_state_writes") or ())
            or _runtime_owned_state_reference(name)
            or original_source_mutates_named_value(behavior, name)
            or not behavior.get("source_quote")
            or (binding is not None and (
                not isinstance(binding, Mapping)
                or binding.get("semantic_status") != "host_classified_unbound_read"
                or binding.get("original_name") != name
                or binding.get("verified_symbol_ref")))):
        return None
    if shared_plan is not None:
        fact = shared_plan["clock_registry_projection"]
        if (fact.get("schema") == _CONTRACT
                and fact["source_name"] == name
                and fact["original_requirement_id"] == behavior.get("requirement_id")
                and requested in (None, fact["result_type"])):
            clock = _projection_clock(fact["recurrence_evidence"]["unit"],
                                      callback_params, symbols, inspected_planner)
            if clock is not None:
                policy = fact.get("policy_behavior") or shared_plan.get("policy_behavior")
                if not isinstance(policy, Mapping):
                    raise ValueError("CLOCK_REGISTRY_SHARED_POLICY_REQUIRED")
                rebound = {
                    **fact, "clock": clock, "policy_behavior": dict(policy),
                    "consumer_source_quote": str(behavior["source_quote"]).strip(),
                }
                plan = _lower(rebound)
                verify_clock_registry_projection(
                    plan, graph=graph, behavior=behavior, callback_params=callback_params,
                    symbols=symbols, source_records=source_records,
                    materialized_prerequisite_api=materialized_prerequisite_api,
                    inspected_planner=inspected_planner)
                return plan
        return None
    policy_behavior, registries = _select_registry_policy(behavior, name, source_records)
    # A single canonical source owner must be known before policy authoring.
    # Do not let the model choose between competing registry authorities.
    if len(registries) != 1:
        return None
    recurrence = recurrence_evidence(policy_behavior, registries[0]["record"])
    clock = _projection_clock(recurrence["unit"], callback_params, symbols, inspected_planner)
    if clock is None:
        return None
    all_fields = [row for row in _fields(materialized_prerequisite_api)
                  if field_matches(name, row)]
    from collections import Counter
    counts = Counter(row["type"] for row in all_fields)
    types = sorted(kind for kind, count in counts.items() if 2 <= count <= _MAX_FIELDS)
    if not types:
        return None
    all_fields = [row for row in all_fields if row["type"] in types]
    membership_sources = _membership_sources(policy_behavior["source_quote"], registries[0]["record"])
    evidence = {
        "source_name": name,
        "original_requirement_id": behavior.get("requirement_id"),
        "original_source_quote": policy_behavior["source_quote"],
        "behavior_intent": policy_behavior.get("intent"),
        "behavior_trigger": policy_behavior.get("trigger"),
        "behavior_effects": policy_behavior.get("effects"),
        "registry_records": registries,
        "recurrence_evidence": recurrence,
        "real_clock": clock,
        "available_registry_element_types": types,
        "registered_fields": all_fields,
        "required_type": requested,
    }
    ident = _digest([_CONTRACT, evidence])[:20]
    # A transaction is journaled only after the complete selected policy
    # lowers successfully. Partially authored masks must never become durable.
    selected_type = collection_type(name, requested)
    formats = [
        label for label, kind in (
            ("clock_indexed_list", "java.util.List"),
            ("clock_indexed_set", "java.util.Set"),
        ) if selected_type in (None, kind)
    ]
    select_schema = _schema({
        "registry_index": _int(0, 0),
        "element_type_index": _int(0, len(types)-1),
        "format": {"type": "string", "enum": formats},
    })
    membership_schema = _schema({
        "rule": {"type": "string", "enum": list(_MEMBERSHIP_RULES)},
        "evidence_source": {"type": "string", "enum": list(membership_sources)},
    })
    # Source ownership, recurrence, registered fields and collection ABI
    # are host facts. If they determine a unique executable route, never
    # ask a model to reclassify that route or to return a successful no-op.
    host_selection = (
        {"registry_index": 0, "element_type_index": 0, "format": formats[0]}
        if len(types) == 1 and len(formats) == 1 else None
    )

    def materialize(policy):
        if not isinstance(policy, Mapping) or set(policy) != {
                "selection", "membership_rule", "phase_count", "ticks_per_phase", "masks"}:
            raise ValueError("CLOCK_REGISTRY_POLICY_SHAPE_INVALID")
        from .fixed_template_generation import _validate_native_arguments
        selected = _validate_native_arguments(policy["selection"], select_schema)
        if host_selection is not None and selected != host_selection:
            raise ValueError("CLOCK_REGISTRY_HOST_SELECTION_DRIFT")
        kind = ("java.util.List" if selected["format"] == "clock_indexed_list"
                else "java.util.Set")
        if requested not in (None, kind):
            raise ValueError("CLOCK_REGISTRY_REQUESTED_TYPE_DRIFT")
        fields = [row for row in all_fields
                  if row["type"] == types[selected["element_type_index"]]]
        fact = {
            "schema": _CONTRACT,
            "original_requirement_id": behavior.get("requirement_id"),
            "source_name": name,
            "registry": registries[selected["registry_index"]],
            "recurrence_evidence": recurrence,
            "source_quote": str(policy_behavior["source_quote"]).strip(),
            "membership_rule": policy["membership_rule"],
            "fields": fields, "clock": clock, "result_type": kind,
            "phase_count": policy["phase_count"],
            "ticks_per_phase": policy["ticks_per_phase"],
            "masks": policy["masks"],
            "runtime_verified": False,
        }
        if policy_behavior is not behavior:
            fact["policy_behavior"] = {key: policy_behavior.get(key) for key in (
                "requirement_id", "source_quote", "trigger", "intent", "effects")}
            fact["consumer_source_quote"] = str(behavior["source_quote"]).strip()
        return _lower(fact)

    def infer(delegate):
        selected = host_selection
        if selected is None:
            selected = _decision(delegate, select_schema, evidence,
                                 "registry_projection_kind_" + ident)
        fields = [row for row in all_fields
                  if row["type"] == types[selected["element_type_index"]]]
        membership = _decision(delegate, membership_schema, {
            "recurrence_unit": recurrence["unit"], "approved_texts": membership_sources,
        }, "registry_projection_membership_rule_" + ident, instruction=_MEMBERSHIP_INSTRUCTION)
        distinct_phases = _distinct_memberships(membership, membership_sources)
        max_phases = min(8, (1 << len(fields)) - 1) if distinct_phases else 8
        timing_properties = {"phase_count": _int(2, max_phases)}
        if "phase_duration_ref" not in clock:
            timing_properties["ticks_per_phase"] = _int(1, 2147483647)
        context = {**evidence, "membership_rule": membership["rule"],
                   "selected_registry": registries[selected["registry_index"]],
                   "selected_fields": fields, "selected_format": selected["format"]}
        timing = dict(_decision(delegate, _schema(timing_properties), context,
                                "registry_projection_timing_" + ident))
        timing.setdefault("ticks_per_phase", None)
        phases = timing["phase_count"]
        masks = []
        for offset, field in enumerate(fields):
            # An independent numeric range for each page admits assignments
            # that make the global policy impossible. Project the exact
            # remaining feasible domain into the sampler's closed enum BEFORE
            # inference. Every admitted prefix has a valid completion.
            allowed = feasible_membership_masks(phases, len(fields), masks, distinct_phases=distinct_phases)
            if not allowed:
                raise ValueError("MEMBERSHIP_CONSTRAINT_NO_COMPLETION")
            page_schema = _schema({
                "mask": {"type": "integer", "enum": list(allowed)},
            })
            covered = 0
            for accepted in masks:
                covered |= accepted
            result = _decision(delegate, page_schema, {
                **context, **timing,
                "membership_field": field,
                "accepted_memberships": [
                    {"ref": previous["ref"], "mask": mask}
                    for previous, mask in zip(fields, masks)
                ],
                "uncovered_phases": [
                    phase for phase in range(phases)
                    if not covered & (1 << phase)
                ],
                "remaining_fields": len(fields) - offset - 1,
                "mask_contract": (
                    "Each bit denotes membership in its zero-based phase. "
                    "Choose the creative membership from the admitted domain "
                    "for this registered object. The host owns feasibility."
                ),
            }, "registry_projection_member_" + ident + "_" + str(offset))
            mask = result["mask"]
            if type(mask) is not int or mask not in allowed:
                raise ValueError("MEMBERSHIP_CONSTRAINT_UNADMITTED_CHOICE")
            masks.append(mask)
        policy = {"selection": selected, "membership_rule": membership, **timing, "masks": masks}
        return policy, materialize(policy)

    from .construction_journal import JournaledConstructionRouter
    from .source_owner_inference_cache import infer_shared_source_owner
    def author():
        if isinstance(router, JournaledConstructionRouter):
            return router.generate_validated_structured_data(
                "coder", [{"role": "user", "content": json.dumps(evidence, sort_keys=True, ensure_ascii=False)}],
                data_name="registry_projection_complete_" + ident,
                parameters=select_schema, validate=materialize, infer=infer)
        return infer(router)[1]
    return infer_shared_source_owner(router, _CONTRACT, ident, author)


def verify_clock_registry_projection(plan, *, graph, behavior=None,
                                     callback_params=None, symbols=None,
                                     source_records=None, materialized_prerequisite_api=None,
                                     inspected_planner=None):
    """Recompile the actual policy; on replay verify the input Java inventory too."""
    fact = plan.get("clock_registry_projection")
    if (not isinstance(fact, Mapping)
            or fact.get("source_name") != graph.get("source_name")
            or fact.get("original_requirement_id") != graph.get("source_requirement_id")
            or fact.get("consumer_source_quote", fact.get("source_quote"))
               != graph.get("original_source_quote")
            or fact.get("registry", {}).get("record_ref") not in graph.get("available_source_record_refs", ())):
        raise ValueError("CLOCK_REGISTRY_SOURCE_OWNER_DRIFT")
    expected = _lower(fact)
    if any(plan.get(key) != value for key, value in expected.items()):
        raise ValueError("CLOCK_REGISTRY_EXPRESSION_OR_POLICY_DRIFT")
    policy = fact.get("policy_behavior")
    if policy is not None and (
            not isinstance(policy, Mapping)
            or "consumer_source_quote" not in fact
            or policy.get("requirement_id") != fact["original_requirement_id"]
            or str(policy.get("source_quote") or "").strip() != fact["source_quote"]
            or fact["recurrence_evidence"] != recurrence_evidence(policy, fact["registry"]["record"])):
        raise ValueError("CLOCK_REGISTRY_SHARED_POLICY_DRIFT")
    if behavior is not None:
        if (fact["original_requirement_id"] != behavior.get("requirement_id")
                or fact.get("consumer_source_quote", fact["source_quote"])
                   != str(behavior.get("source_quote") or "").strip()):
            raise ValueError("CLOCK_REGISTRY_ORIGINAL_REQUIREMENT_DRIFT")
        policy_owner = policy if policy is not None else behavior
        if fact["registry"] not in _registry_records(policy_owner, fact["source_name"], source_records or ()):
            raise ValueError("CLOCK_REGISTRY_SOURCE_RECORD_DRIFT")
        if fact["recurrence_evidence"] != recurrence_evidence(
                policy_owner, fact["registry"]["record"]):
            raise ValueError("CLOCK_REGISTRY_RECURRENCE_DRIFT")
        current = [row for row in _fields(materialized_prerequisite_api or ())
                   if field_matches(fact["source_name"], row)]
        if fact["fields"] != [row for row in current if row["type"] == fact["fields"][0]["type"]]:
            raise ValueError("CLOCK_REGISTRY_MATERIALIZED_FIELD_DRIFT")
        unit = (fact["recurrence_evidence"]["unit"]
                if fact["schema"] == _CONTRACT else None)
        if fact["clock"] != _projection_clock(unit, callback_params or (), symbols or {}, inspected_planner):
            raise ValueError("CLOCK_REGISTRY_LIVE_CLOCK_DRIFT")


def try_registered_tags(*, graph, behavior, source_records, materialized_prerequisite_api):
    """Verify the actual registered fields before compiling an immutable tag read."""
    from .registry_collection_state import registered_identifiers
    from .runtime_registry_tags import registered_tag_contract
    contract = registered_tag_contract(graph, behavior, source_records)
    if not contract:
        return None
    items = contract["items"]
    keys = registered_identifiers(materialized_prerequisite_api)
    fields = _fields(materialized_prerequisite_api)
    members, entries = [], []
    for item in sorted(items):
        matches = [f for f in fields if f["type"] == "net.minecraft.world.item.Item"
                   and f["name"] == item.upper()]
        if len(matches) != 1:
            return None
        field = matches[0]
        key = keys.get((field["ref"], field["source_hash"]))
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_.-]+:" + re.escape(item), key):
            return None
        label = items[item]
        members.append({**field, "identifier": key, "tag": label})
        entries.append(f'java.util.Map.entry({field["owner"]}.{field["name"]}, {json.dumps(label)})')
    if (len({f["owner"] for f in members}) != 1
            or len({f["identifier"].split(":")[0] for f in members}) != 1):
        return None
    return {"java_type": "java.util.Map", "expression": "java.util.Map.ofEntries(" + ", ".join(entries) + ")",
            "provenance": "host_authored_checked_source_unverified", "runtime_verified": False,
            "source_symbol_refs": sorted(f["ref"] for f in members),
            "registered_tag_projection": {"members": members, "contract": contract,
                                          "source_sha256": _digest(graph["original_source_quote"])}}

def project_registry_read(router, *, graph, behavior, callback_params, symbols,
                          source_records, materialized_prerequisite_api, inspected_planner, fresh):
    tags = try_registered_tags(
        graph=graph, behavior=behavior, source_records=source_records,
        materialized_prerequisite_api=materialized_prerequisite_api)
    if tags is not None and fresh([tags]):
        return tags
    return try_clock_registry_projection(
        router, graph=graph, behavior=behavior, callback_params=callback_params, symbols=symbols,
        source_records=source_records, materialized_prerequisite_api=materialized_prerequisite_api,
        inspected_planner=inspected_planner)


def check_registry_receipts(plan, result, graph):
    if plan.get("registered_tag_projection") != result.get("registered_tag_projection"):
        raise ValueError("REGISTERED_TAG_EXECUTION_RECEIPT_DRIFT")
    if plan.get("clock_registry_projection") != result.get("clock_registry_projection"):
        raise ValueError("CLOCK_REGISTRY_EXECUTION_RECEIPT_DRIFT")
    if plan.get("clock_registry_projection") is not None:
        verify_clock_registry_projection(plan, graph=graph)


def replay_registry_read(plan, *, binding, required_java_type, behavior, source_records,
                         materialized_prerequisite_api, compiler_diagnostic):
    if plan.get("registered_tag_projection") is None:
        return
    current = try_registered_tags(
        graph={**plan["source_work_receipt"]["graph"], "binding": binding,
               "required_java_type": required_java_type,
               "original_source_quote": behavior.get("source_quote")},
        behavior=behavior, source_records=source_records,
        materialized_prerequisite_api=materialized_prerequisite_api)
    if not current or any(plan.get(k) != v for k, v in current.items()):
        raise ValueError("REGISTERED_TAG_SOURCE_DRIFT")
    if compiler_diagnostic:
        raise ValueError("REGISTERED_TAG_HOST_COMPILER_REPAIR_REQUIRED")
