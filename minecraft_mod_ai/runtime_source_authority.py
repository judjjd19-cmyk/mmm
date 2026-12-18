"""Runtime-data provenance gate shared by planner and producer compilation.

A typed value is not evidence of its *meaning*. In particular, a source name
that does not happen to match a built-in Minecraft state name cannot be
presumed immutable just because the planning model omitted its write.
New immutable design data may be authored for a source record whose exact
name or same-requirement original purpose independently identifies the named
read-only value. Mere same-feature resource ownership does not authorize it.
Otherwise runtime producer work remains unresolved.
"""
from __future__ import annotations
from collections.abc import Mapping, Sequence
import re


# A planner-authored kind/purpose is not positive evidence that a value may be
# frozen. Require original-user wording to describe a policy/data artifact.
# This is a deliberately conservative admission gate; it cannot certify
# semantic truth or replace actual Minecraft runtime observation.
_DESIGN_DECLARATION = re.compile(
    r"(?i)\b(?:configuration|configured|settings?|presets?|constants?|"
    r"immutabl(?:e|ity)|read[ -]?only|static|policy|policies|"
    r"tables?|mappings?|registries|registry|schedules?|"
    r"boundaries|boundary|recipes?|definitions?|"
    r"fixed|predefined|design(?:[ -]?data)?)\b|"
    r"(?:설정|고정|불변|상수|읽기\s*전용|데이터\s*표|규칙표|"
    r"구성표|정책|사전\s*정의|기준표|경계값)",
)
_CHANGE_ACTION = re.compile(
    r"(?i)\b(?:decreas\w*|increas\w*|chang\w*|modif\w*|"
    r"updat\w*|drain\w*|decay\w*|regenerat\w*|"
    r"consum\w*|recharg\w*|replenish\w*|"
    r"reset\w*|spend\w*|lose\w*|lost|gain\w*|"
    r"grow\w*|shrink\w*|accumulat\w*|"
    r"fluctuat\w*|deplet\w*|recover\w*|"
    r"add(?:ed|ing|s)?|remov\w*|subtract\w*|"
    r"tick(?:ed|ing|s)?|increment\w*|decrement\w*)\b|"
    r"(?:감소|증가|변경|변화|갱신|회복|소모|소진|충전|"
    r"누적|재생|차감|추가|제거|깎|줄어|늘어|매\s*틱|"
    r"매초|실시간|매\s*프레임)",
)


def original_source_mutates_named_value(
    behavior: Mapping, source_name: str,
) -> bool:
    """Source-owned data must never stand in for an originally changing value.

    A materialized digest proves the payload identity, not its gameplay meaning.
    The named mutation must be checked against the original user source.
    """
    from .host_rule_provenance import observation_words

    wanted = observation_words(source_name)
    if not wanted:
        return False
    quote = str(behavior.get("source_quote") or "")
    return any(
        wanted <= observation_words(clause) and _CHANGE_ACTION.search(clause)
        for clause in re.split(r"[.;!?\n]", quote)
    )


def _original_source_proves_static_intent(
    behavior: Mapping, source_name: str,
) -> bool:
    """Reject unproven newly invented static values before model generation.

    The original quote must affirm a design-policy data obligation. Runtime
    changes explicitly targeting the missing value take precedence over the
    model's possibly fabricated static resource kind and omitted state write.
    A different game mechanic's changing state must not invalidate an
    independent, explicitly authored configuration.
    """
    from .host_rule_provenance import observation_words

    quote = str(behavior.get("source_quote") or "")
    if not _DESIGN_DECLARATION.search(quote):
        return False
    return bool(observation_words(source_name)) and not original_source_mutates_named_value(
        behavior, source_name,
    )


_LIVE_VALUE_REFERENCE = re.compile(
    r"(?i)\b(?:current|currently|live|real[- ]?time|now|"
    r"momentary|on[- ]?going)\b|"
    r"(?:현재|지금|실시간|수시로)"
)


def _original_source_requires_live_domain(
    behavior: Mapping, source_name: str,
) -> bool:
    """Refuse a new *static* source for an explicitly changing/live domain.

    A planner may name an unbound live value stamina_registry instead of
    stamina. Its generated resource kind cannot turn a changing user value
    into a constant. Compare domain nouns after removing only canonical
    data-surface terms. This guard is intentionally conservative for implicit
    creative data; explicit original policies are decided separately.
    """
    from .host_rule_provenance import observation_words

    surface = {
        "registry", "registries", "table", "tables", "mapping",
        "map", "settings", "configuration", "config", "policy",
        "policies", "definition", "definitions", "data", "dataset",
        "schedule", "schedules",
    }
    domain = observation_words(source_name) - surface
    if not domain:
        return False
    quote = str(behavior.get("source_quote") or "")
    return any(
        domain <= observation_words(clause)
        and (_CHANGE_ACTION.search(clause)
             or _LIVE_VALUE_REFERENCE.search(clause))
        for clause in re.split(r"[.;!?\n]", quote)
    )


def _owned_resource_names_value(
    source_name: str, record: Mapping, record_ref: str | None = None,
) -> bool:
    """Match a *named* creative data resource using its declared kind+purpose.

    The canonical resource worksheet does not store a source_value_name.
    Requiring that missing field (or an English word such as 'table' in a
    Korean original request) made newly requested game content impossible to
    produce. We permit a composed match from the record's independent
    kind and purpose, but NEVER match on requirement-ID alone.

    This is positive ownership of an UNVERIFIED generated design datum, not
    evidence of a Minecraft API method or of correct gameplay behavior.
    """
    from .host_rule_provenance import observation_words

    from .runtime_data_record_views import data_record_view
    if data_record_view(source_name, record, record_ref) is not None:
        return True
    expected = observation_words(source_name)
    if not expected:
        return False
    declared = (
        observation_words(record.get("purpose") or "")
        | observation_words(record.get("kind") or "")
    )
    if expected <= declared:
        return True

    # Common inflections are equivalent only within the record's complete
    # domain noun, not through arbitrary substring similarity. This is
    # purpose/kind identity for new content, never JVM symbol matching.
    def related(noun: str, candidate: str) -> bool:
        if noun == candidate:
            return True
        return candidate in {
            noun + "s", noun + "es", noun + "al", noun + "ally",
        } or (noun.endswith("y") and candidate == noun[:-1] + "ies")

    return all(any(related(word, seen) for seen in declared)
               for word in expected)


def _design_kind(record, static_kinds, direct_ref, source_records):
    from .runtime_data_record_views import is_registry_record
    return (record.get("kind") in static_kinds or is_registry_record(record)
            or (direct_ref is not None and _declared_resource(record, source_records)))


def _declared_resource(record, source_records):
    from .item_registration_data import registration_evidence
    from .runtime_data_record_views import declared_table
    return declared_table(record) or registration_evidence(record, source_records) is not None


def resolve_owned_design_data_resource(
    behavior: Mapping, source_name: str, binding: Mapping | None,
    source_records: Sequence[Mapping],
) -> Mapping | None:
    if (not isinstance(behavior, Mapping) or not isinstance(source_name, str)
            or not source_name or source_name in
            (behavior.get("runtime_state_writes") or ())):
        return None
    owner = behavior.get("requirement_id")
    quote = behavior.get("source_quote")
    if (not isinstance(owner, str) or not owner
            or not isinstance(quote, str) or not quote.strip()):
        return None
    if (binding is not None and (
        not isinstance(binding, Mapping)
        or binding.get("binding") != "world_state"
        or binding.get("semantic_status") != "host_classified_unbound_read"
        or binding.get("original_name") != source_name
        or binding.get("verified_symbol_ref")
    )):
        return None
    from .host_rule_provenance import observation_words

    static_kinds = {
        "configuration", "registry", "mapping", "table", "schedule",
        "constant", "data", "settings", "list", "set",
    }
    # An explicit user policy is one admission path. A uniquely named,
    # same-requirement creative data resource is another. The model is allowed
    # to invent NEW recipes/registries needed to implement a source request,
    # but those generated values remain unverified design data. Never infer
    # immutable state from a mere same-owner resource with no value identity.
    explicit_static = _original_source_proves_static_intent(
        behavior, source_name,
    )
    # The complete target identity in the effect is evidence of a mutable
    # value; overlapping one word (e.g. current season vs a season registry)
    # is not proof that the registry itself is being mutated.
    name_words = observation_words(source_name)
    effect_words = observation_words(behavior.get("effects") or "")
    if not name_words:
        return None
    mentioned_in_effect = name_words <= effect_words
    from .runtime_data_record_views import (
        data_record_view, direct_record_view,
        owned_record_reference, view_mutation_is_possible,
    )
    direct_ref = owned_record_reference(source_name, source_records, owner)
    if direct_ref is not None and sum(
            isinstance(entry, Mapping) and entry.get("record_ref") == direct_ref
            for entry in source_records) != 1:
        return None
    if (not explicit_static
            and _original_source_requires_live_domain(behavior, source_name)):
        return None

    exact = []
    inferred = []
    for entry in source_records:
        if (not isinstance(entry, Mapping)
                or not str(entry.get("record_ref") or "").startswith(
                    "resources_and_ui.data_resources[")
                or not isinstance(entry.get("record"), Mapping)):
            continue
        record = entry["record"]
        if (record.get("source_requirement_id") != owner
                or not _design_kind(record, static_kinds, direct_ref, source_records)
                or record.get("source_value_owner") in {
                    "runtime", "world", "entity", "player", "inventory"}):
            continue
        explicit = record.get("source_value_name")
        ref = entry["record_ref"]
        if direct_ref is not None:
            if (direct_record_view(source_name, record, ref) is None
                    or original_source_mutates_named_value(behavior, record.get("kind", ""))
                    or _original_source_requires_live_domain(behavior, record.get("kind", ""))):
                continue
        view = data_record_view(source_name, record, ref)
        if view is not None and view_mutation_is_possible(behavior, source_name, record, ref):
            continue
        if mentioned_in_effect and view is None:
            continue
        if explicit == source_name or (direct_ref is not None and not explicit):
            exact.append(entry)
        elif direct_ref is not None and direct_record_view(explicit, record, ref) is not None:
            exact.append(entry)
        elif not explicit:
            # The canonical worksheet currently contains only kind, purpose
            # and owner; it cannot invent a source_value_name that was never
            # part of its accepted schema. Match a uniquely named source
            # concept in the existing original-purpose field instead. This
            # does not use the number/order of resources or a shared owner
            # as evidence; every source-name concept must actually be named.
            if view is not None or _owned_resource_names_value(source_name, record, ref):
                inferred.append(entry)
    # Never break a tie by model ordering or use the only resource in a
    # requirement if its purpose doesn't name the requested source.
    # A source that never specified an immutable table can still require
    # one as NEW creative content. In that case the exact canonical resource
    # identity is mandatory; no model-selected static kind alone can prove it.
    # Both paths still reject writable/native/live-pinned and mutated values.
    if len(exact) == 1 and (explicit_static or not inferred):
        return exact[0]
    if not exact and len(inferred) == 1:
        return inferred[0]
    return None


def explicitly_owned_design_data(
    behavior: Mapping, source_name: str, binding: Mapping | None,
    source_records: Sequence[Mapping],
) -> bool:
    """One admission decision and one exact record for all source stages."""
    return resolve_owned_design_data_resource(
        behavior, source_name, binding, source_records,
    ) is not None
