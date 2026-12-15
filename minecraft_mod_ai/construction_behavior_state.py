"""Resolve behavior state ownership before freezing production source jobs.

State references originate in semantic planning, after the saved state model
was authored. The Java writer must not resolve that disagreement by inventing
an accessor, changing another value, or treating world blocks as a string.
This boundary obtains explicit semantic bindings, validates canonical scalar
declarations and retains event/world obligations separately from host storage.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import replace

from .construction_direct_writer import _digest, _read_checkpoint, _save_checkpoint
from .fixed_template_generation import _validate_native_arguments
from .structured_state_runtime import (
    state_concern_schema,
    state_variable_default_schema,
    validate_structured_state_section,
)
from .typed_host_generation_contract import (
    canonical_typed_state_store_config,
    normalize_typed_state_store_config,
)
from .typed_platform_ir import validate_platform_modules


from .scoped_behavior_identity import (
    allocate_qualified_name, conflicting_fields, field_parts as _identifier_parts,
    scoped_state_name, storage_name_matches,
)


def _explicit_state_identity(reference):
    """A qualified state path is an owner and a stable field, never prose.

    The owner vocabulary is the same contract exposed to the callback
    compiler. In particular a block field is not a world-wide scalar.
    """
    from .structured_state_runtime import CALLBACK_STATE_REACHABLE_SCOPES
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)[.:]([A-Za-z_][A-Za-z0-9_]{0,127})",
                         str(reference))
    if match and match[1] in CALLBACK_STATE_REACHABLE_SCOPES:
        return match[1], match[2]
    return None


def _legacy_scope_placeholder(reference):
    """The former planner instruction exposed a metasyntactic owner name."""
    match = re.fullmatch(r"supported_owner_scope[.:]([A-Za-z_][A-Za-z0-9_]{0,127})",
                         str(reference))
    return match[1] if match else None


def _canonical_targets(reference, variables):
    parts = _identifier_parts(reference)
    if not parts:
        return ()
    matches = set()
    qualified = _explicit_state_identity(reference)
    for row in variables:
        name = _identifier_parts(row["name"])
        owner = _identifier_parts(row.get("owner", ""))
        if qualified:
            if row.get("owner") == qualified[0] and (
                    name == _identifier_parts(qualified[1])
                    or row["name"] == scoped_state_name(*qualified)):
                matches.add(row["name"])
        elif (parts == name or (owner and parts == owner + name)
              or (row.get("owner") and row["name"] == scoped_state_name(row["owner"], reference))):
            matches.add(row["name"])
    return tuple(sorted(matches))


_BINDING_KINDS = frozenset({"canonical_state", "new_scalar_state", "world_state", "registry_collection"})


def _native_scoped_field(owner, field):
    """Recognize actual native fields, not arbitrary words inside a mod field.

    A scope selects a storage identity; it is not a declaration that all
    fields on that scope belong to Minecraft. Keep the native clock,
    entity, position and inventory boundaries exact for qualified names.
    """
    owner = str(owner or "").casefold()
    parts = _identifier_parts(field)
    if parts and parts[0] == owner:
        parts = parts[1:]
    if owner in {"world", "dimension", "server", "level", "game"}:
        return parts in {
            ("time",), ("game", "time"), ("day", "time"), ("world", "time"),
            ("current", "time"), ("current", "game", "time"),
            ("tick",), ("ticks",), ("tick", "count"),
            ("game", "ticks"), ("current", "game", "ticks"),
            ("current", "tick"), ("current", "ticks"), ("position",),
            ("current", "world"), ("active", "world"),
        } or (owner == "game" and parts == ("mode",))
    if owner in {"player", "entity", "mob", "living", "alien"}:
        return parts in {
            ("health",), ("current", "health"), ("max", "health"),
            ("hunger",), ("durability",), ("armor", "durability"),
            ("weapon", "damage"), ("damage",), ("position",),
            ("inventory",), ("alive",), ("game", "mode"),
        }
    if owner in {"item", "stack", "weapon", "armor"}:
        return parts in {("durability",), ("damage",), ("count",)}
    if owner == "block":
        return parts in {("position",), ("state",), ("id",)}
    return False


def _runtime_owned_state_reference(reference, variables=()):
    """Use the same ownership classification for planning and replay.

    Exact owner-qualified fields and declared identifiers use the field
    identity. The historical prose classifier is only a compatibility hint
    for unresolved, unqualified observations. It cannot turn a declared
    custom state into a native observation merely because it contains
    words such as 'world', 'current', 'health', or 'time'.
    """
    qualified = re.fullmatch(
        r"([A-Za-z_][A-Za-z0-9_]*)[.:]([A-Za-z_][A-Za-z0-9_]{0,127})",
        str(reference))
    if qualified is not None:
        return _native_scoped_field(*qualified.groups())
    targets = _canonical_targets(reference, variables)
    if len(targets) == 1:
        row = next(row for row in variables if row["name"] == targets[0])
        logical = reference if row["name"] == scoped_state_name(row["owner"], reference) else row["name"]
        return _native_scoped_field(row.get("owner"), logical)
    words = set(_identifier_parts(reference))
    if not words:
        return False
    if "hunger" in words or "durability" in words:
        return True
    # Minecraft clocks/tick counters belong to the active world/server,
    # never to a detached, immutable source table or scalar clone.
    if ((words & {"time", "tick", "ticks"})
            and (words & {"game", "world", "server", "level"})):
        return True
    if "position" in words and ({"player", "entity", "world"} & words):
        return True
    if "health" in words and ({"player", "alien", "entity", "mob", "living"} & words):
        return True
    if "damage" in words and ({"combat", "weapon", "player", "entity", "alien"} & words):
        return True
    if "inventory" in words and ({"player", "entity", "weapon"} & words):
        return True
    if "mode" in words and "game" in words:
        return True
    if _identifier_parts(reference) in {
            ("current", "world"), ("active", "world"), ("world", "current"),
            ("world", "active")}:
        return True
    if "alive" in words and ({"alien", "entity", "mob"} & words):
        return True
    if "particles" in words and "combat" in words:
        return True
    if "available" in words and "planets" in words:
        return True
    return False


def _valid_state_owner(owner):
    """Only named runtime identities may own a scalar, not planner/UI prose."""
    return (
        isinstance(owner, str)
        and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*(?:[.:][A-Za-z_][A-Za-z0-9_]*)*",
            owner,
        ) is not None
        and owner.casefold() not in _BINDING_KINDS
    )


def _validate_replayed_binding(reference, binding, variables):
    """Revalidate saved LLM choices against the current state authority."""
    if not isinstance(binding, dict) or binding.get("original_name") != reference:
        raise ValueError("BEHAVIOR_STATE_BINDING_SOURCE_MISMATCH")
    kind = binding.get("binding")
    if _runtime_owned_state_reference(reference, variables) and kind != "world_state":
        raise ValueError("BEHAVIOR_STATE_NATIVE_RUNTIME_OWNER_NOT_SCALAR: " + reference)
    if kind == "canonical_state":
        if binding.get("block_state_identity_receipt") is not None:
            from .block_state_identity import alias_binding_valid
            if not alias_binding_valid(reference, binding, variables):
                raise ValueError("BLOCK_STATE_ALIAS_AUTHORITY_DRIFT: " + reference)
            return
        if binding.get("clock_owner_policy") is not None:
            from .clock_owned_state import alias_is_valid
            if not alias_is_valid(reference, binding, variables):
                raise ValueError("CLOCK_STATE_ALIAS_AUTHORITY_DRIFT: " + reference)
            return
        targets = _canonical_targets(reference, variables)
        if len(targets) != 1 or binding.get("state_name") != targets[0]:
            raise ValueError("BEHAVIOR_STATE_CANONICAL_MEANING_UNPROVEN: " + reference)
    elif kind == "world_state":
        observation = binding.get("observation")
        if not isinstance(observation, str) or not observation.strip():
            raise ValueError("BEHAVIOR_STATE_WORLD_OBSERVATION_REQUIRED: " + reference)
    elif kind == "new_scalar_state":
        row = binding.get("variable")
        if not isinstance(row, dict) or row.get("name") != binding.get("state_name"):
            raise ValueError("BEHAVIOR_STATE_NEW_SCALAR_INVALID: " + reference)
        if not _valid_state_owner(row.get("owner")):
            raise ValueError("BEHAVIOR_STATE_OWNER_CONTROL_LABEL: " + reference)
        qualified = _explicit_state_identity(reference)
        if qualified is not None and (row.get("owner") != qualified[0]
                or not storage_name_matches(row["name"], *qualified)):
            raise ValueError("BEHAVIOR_STATE_QUALIFIED_OWNER_DRIFT: " + reference)
        placeholder = _legacy_scope_placeholder(reference)
        if placeholder is not None:
            from .structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES
            if (row.get("owner") not in CALLBACK_STATE_SCOPE_CHOICES
                    or not storage_name_matches(row["name"], row["owner"], placeholder)
                    or _native_scoped_field(row["owner"], placeholder)):
                raise ValueError("BEHAVIOR_STATE_PLACEHOLDER_OWNER_DRIFT: " + reference)
    elif kind == "registry_collection":
        if not isinstance(binding.get("producer"), dict):
            raise ValueError("REGISTRY_COLLECTION_STATE_OWNER_DRIFT: " + reference)
    else:
        raise ValueError("BEHAVIOR_STATE_BINDING_KIND_INVALID: " + reference)


def _choose(router, field, schema, context):
    page = {"type": "object", "properties": {field: schema},
            "required": [field], "additionalProperties": False}
    response = router.generate_structured_data(
        "planner", [{"role": "system", "content": (
            "Resolve ONE behavior state reference before the host compiles Java. "
            "The host resolves existing canonical identifiers deterministically, not "
            "by guessing synonyms. new_scalar_state declares a genuinely missing scalar "
            "owned by the host. world_state keeps event/world/entity/inventory/block/UI "
            "observations and mutations in their existing runtime owner. Do not create "
            "a duplicate scalar for world objects or encode collections as strings. "
            "Preserve every original read/write obligation. Author only the requested "
            "field; no Java source or wrapper. Choices are semantic planning, not "
            "runtime verification.")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        data_name="resolve_behavior_state_" + field, parameters=page,
    )
    return _validate_native_arguments(response, page)[field]


def _choose_group(router, fields, context):
    """One bounded semantic decision page for related state fields.

    The model never decides the state name, field count or JSON structure.
    Split only where a later field depends on an earlier chosen type.
    """
    from .model_output_atomicity_contract import assert_atomic_model_schema

    page = {"type": "object", "properties": dict(fields),
            "required": list(fields), "additionalProperties": False}
    assert_atomic_model_schema(page, surface="behavior state binding page")
    response = router.generate_structured_data(
        "planner", [{"role": "system", "content": (
            "Author only the declared, host-bounded related fields for one "
            "genuinely new scalar state variable. Preserve the original "
            "requirement and source ownership; do not invent unrelated "
            "mechanics, duplicate existing Minecraft runtime state or add fields."
        )}, {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        data_name="resolve_behavior_state_group_" + "_".join(fields), parameters=page,
    )
    return _validate_native_arguments(response, page)


def _choose_verified_owner(router, schema, context, row, variables):
    """Choose a known runtime scope; never ask for an unconstrained label."""
    from .structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES
    owners = list(dict.fromkeys(["server", "player", "world", "entity", *CALLBACK_STATE_SCOPE_CHOICES]))
    for variable in variables:
        owner = variable.get("owner")
        if _valid_state_owner(owner) and owner not in owners:
            owners.append(owner)
    return _choose(
        router, "owner", {**schema, "enum": owners},
        {**context, "fixed_variable": row, "permitted_owners": owners},
    )


def _declare_missing_scalar(router, name, context, variables, *, conflicts=()):
    """Compile one host-owned scalar declaration from verified field decisions."""
    qualified = _explicit_state_identity(name)
    if qualified is not None and _canonical_targets(name, variables):
        raise ValueError("BEHAVIOR_STATE_IDENTIFIER_COLLISION: " + name)
    target_name = (allocate_qualified_name(qualified, variables, conflicts) if qualified is not None else
                   name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name)
                   else "state_" + hashlib.sha256(name.encode()).hexdigest()[:20])
    if target_name in {row["name"] for row in variables}:
        raise ValueError("BEHAVIOR_STATE_IDENTIFIER_COLLISION: " + name)
    row = {"name": target_name}
    schema = state_concern_schema("variables")["properties"]
    from .registry_projection_contract import collection_type
    if collection_type(name, None):
        schema["type"] = {"type": "string", "enum": ["list"]}
    from .structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES
    owners = list(dict.fromkeys(["server", "player", "world", "entity", *CALLBACK_STATE_SCOPE_CHOICES]))
    for variable in variables:
        owner = variable.get("owner")
        if _valid_state_owner(owner) and owner not in owners:
            owners.append(owner)
    if qualified is not None:
        row["owner"] = qualified[0]
        row["type"] = _choose(router, "type", schema["type"],
                              {**context, "fixed_variable": row})
    else:
        row.update(_choose_group(router, {
            "owner": {**schema["owner"], "enum": owners},
            "type": schema["type"],
        }, {**context, "fixed_variable": row, "permitted_owners": owners}))
    row.update(_choose_group(router, {
        "unit": schema["unit"],
        "default": state_variable_default_schema(row["type"]),
        "domain": schema["domain"],
    }, {**context, "fixed_variable": row}))
    validate_structured_state_section({"variables": [*variables, row]})
    return row


def _resolve_unbound_state(router, name, uses, context, variables, *, conflicts=()):
    placeholder = _legacy_scope_placeholder(name)
    if placeholder is not None and any(use["access"] == "state_writes" for use in uses):
        # The old planner explicitly reserved this spelling for NEW mod-owned
        # fields with a writer. It is not a live Minecraft owner. Ask for the
        # concrete scope and keep the original writer/reader obligations intact.
        from .structured_state_runtime import CALLBACK_STATE_SCOPE_CHOICES
        owner = _choose(router, "owner", {
            "type": "string", "enum": list(CALLBACK_STATE_SCOPE_CHOICES)}, {
            **context, "instruction": (
                "Resolve the actual scope of this declared new mod-owned field. "
                "Choose block for independent placed-block state, not world/server. "
                "Use a shared scope only if the approved behavior requires it. "
                "Do not substitute a native field or invent a writer."),
            "fixed_field": placeholder,
        })
        if _native_scoped_field(owner, placeholder):
            raise ValueError("BEHAVIOR_STATE_PLACEHOLDER_NATIVE_COLLISION: " + name)
        row = _declare_missing_scalar(router, owner + "." + placeholder, context, variables, conflicts=conflicts)
        return {"original_name": name, "binding": "new_scalar_state",
                "state_name": row["name"], "variable": row,
                "semantic_status": "model_authored_unverified"}
    if _runtime_owned_state_reference(name, variables):
        # The owner is a live Minecraft object, not another host-created
        # scalar. Preserve reads AND writes as explicit runtime obligations.
        return {"original_name": name, "binding": "world_state",
                "observation": name, "semantic_status": "host_native_runtime_owner"}
    if not any(use["access"] == "state_writes" for use in uses):
        # Without a canonical declaration or writer, a read-only reference has
        # no source for a fabricated stored value. Preserve it as an explicit
        # runtime observation instead of inventing a persistent scalar.
        return {"original_name": name, "binding": "world_state",
                "observation": name,
                "semantic_status": "host_classified_unbound_read"}
    if _explicit_state_identity(name) is not None:
        # Qualified writer names are the planner's explicit declaration of a
        # new mod-owned field. The native identity test above already excluded
        # known Minecraft fields. A free-text observation cannot supply storage.
        row = _declare_missing_scalar(router, name, context, variables, conflicts=conflicts)
        return {"original_name": name, "binding": "new_scalar_state",
                "state_name": row["name"], "variable": row,
                "semantic_status": "model_authored_unverified"}
    kind = _choose(router, "binding", {
        "type": "string", "enum": ["new_scalar_state", "world_state"]}, context)
    result = {"original_name": name, "binding": kind,
              "semantic_status": "model_authored_unverified"}
    if kind == "world_state":
        from .token_budgeted_text import token_budgeted_text
        result["observation"] = _choose(router, "observation",
            token_budgeted_text({"type": "string", "minLength": 1}), context)
    else:
        # The reference is semantic data, not necessarily an identifier. Keep
        # it in the binding record while the host fixes one legal stable name.
        row = _declare_missing_scalar(router, name, context, variables, conflicts=conflicts)
        result.update(state_name=row["name"], variable=row)
    return result

def _binding(router, name, uses, variables, *, conflicts=()):
    # Exact canonical ownership is decided by the host, not the model.
    context = {"original_state_reference": name, "required_uses": uses}
    targets = _canonical_targets(name, variables)
    if len(targets) > 1:
        raise ValueError("BEHAVIOR_STATE_CANONICAL_IDENTIFIER_AMBIGUOUS: " + name)
    if targets and not _runtime_owned_state_reference(name, variables):
        return {"original_name": name, "binding": "canonical_state",
                "state_name": targets[0],
                "semantic_status": "host_verified_identifier_match"}
    return _resolve_unbound_state(router, name, uses, context, variables, conflicts=conflicts)


def _rebind_state_stores(plan, sections):
    """Validate the old storage contract before deriving one for new authority.

    Schema versions and migration destinations are host-owned projections of
    canonical state. Updating them is part of the state planning transaction,
    never a relaxation of the production drift gate.
    """
    typed_plan = deepcopy(plan.typed_plan_ir)
    for module in typed_plan.get("platform_modules", ()):
        if module.get("kind") != "state_store":
            continue
        normalize_typed_state_store_config(
            module["config"], structured_sections=plan.structured_sections,
            covers=module.get("covers", ()),
        )
        validate_platform_modules([module])
        derived = canonical_typed_state_store_config(structured_sections=sections)
        # Only authority-dependent fields change. Carry other settings verbatim
        # so deriving a new schema cannot sanitize an invalid saved contract.
        module["config"].update(schema_version=derived["schema_version"],
                                migrations=derived["migrations"])
    return typed_plan


def _audit_saved_bindings(scope, variables):
    prior_bindings = scope.get("behavior_state_bindings", {})
    if not isinstance(prior_bindings, dict):
        raise ValueError("BEHAVIOR_STATE_SAVED_BINDINGS_INVALID")
    for reference, prior in prior_bindings.items():
        _validate_replayed_binding(reference, prior, variables)
        if prior["binding"] == "new_scalar_state":
            matching = [row for row in variables if row.get("name") == prior["state_name"]]
            if matching != [prior["variable"]]:
                raise ValueError("BEHAVIOR_STATE_SAVED_DECLARATION_DRIFT: " + reference)


def _migrate_legacy_native_scalars(scope, sections):
    """Repair previous model-authored native clones in saved plans, not just cache.

    Earlier designs persisted health/durability/damage as arbitrary state_* fields.
    Correct them only if they match the exact host-generated SHA identifier and
    recorded scalar bytes; never silently delete an explicitly authored variable.
    """
    bindings = scope.get("behavior_state_bindings") or {}
    if not isinstance(bindings, dict):
        raise ValueError("BEHAVIOR_STATE_SAVED_BINDINGS_INVALID")
    state = (sections.get("state_model") or {}).get("specification") or {}
    variables = state.get("variables")
    if not isinstance(variables, list):
        return False
    removed = False
    for reference, binding in list(bindings.items()):
        if not _runtime_owned_state_reference(reference, variables):
            continue
        if not isinstance(binding, dict):
            raise ValueError("BEHAVIOR_STATE_SAVED_BINDINGS_INVALID")
        if binding.get("binding") == "world_state":
            continue
        expected_name = "state_" + hashlib.sha256(reference.encode()).hexdigest()[:20]
        old_name = binding.get("state_name")
        if (binding.get("binding") != "new_scalar_state"
                or old_name != expected_name
                or not isinstance(binding.get("variable"), dict)):
            raise ValueError("BEHAVIOR_STATE_NATIVE_RUNTIME_OWNER_NOT_SCALAR: " + reference)
        matching = [row for row in variables if row.get("name") == old_name]
        if len(matching) != 1 or matching[0] != binding["variable"]:
            raise ValueError("BEHAVIOR_STATE_NATIVE_SCALAR_MIGRATION_UNSAFE: " + reference)
        if any(other != reference and record.get("state_name") == old_name
               for other, record in bindings.items() if isinstance(record, dict)):
            raise ValueError("BEHAVIOR_STATE_NATIVE_SCALAR_SHARED_OWNER: " + reference)
        variables.remove(matching[0])
        for behavior in scope.get("behavior_requirements", ()):
            for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                         ("state_writes", "runtime_state_writes")):
                original = list(behavior.get(field) or ())
                if old_name not in original:
                    continue
                behavior[field] = [item for item in original if item != old_name]
                behavior[runtime_field] = list(dict.fromkeys(
                    [*(behavior.get(runtime_field) or ()), reference]))
        bindings[reference] = {
            "original_name": reference, "binding": "world_state",
            "observation": reference,
            "semantic_status": "host_migrated_native_runtime_owner",
        }
        removed = True
    if removed:
        validate_structured_state_section(state)
        scope["behavior_state_bindings"] = bindings
    return removed


def _restore_placeholder_writers(scope):
    """Undo only unverified runtime bindings of the old placeholder syntax.

    Never remove a pinned producer, existing declaration, or read-only
    observation. Reconciliation must obtain a real scoped declaration before
    the source planner can consume the reference.
    """
    bindings = scope.get("behavior_state_bindings", {})
    if not isinstance(bindings, dict):
        raise ValueError("BEHAVIOR_STATE_SAVED_BINDINGS_INVALID")
    behaviors = scope.get("behavior_requirements", ())
    written = {name for behavior in behaviors
               for field in ("state_writes", "runtime_state_writes")
               for name in behavior.get(field, ()) if _legacy_scope_placeholder(name)}
    for name in sorted(written):
        prior = bindings.get(name)
        if prior is not None:
            if not isinstance(prior, dict) or prior.get("binding") != "world_state":
                continue
            if prior.get("original_name") != name or prior.get("verified_symbol_ref"):
                raise ValueError("BEHAVIOR_STATE_PLACEHOLDER_PINNED_OWNER: " + name)
            del bindings[name]
        for behavior in behaviors:
            for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                         ("state_writes", "runtime_state_writes")):
                runtime = list(behavior.get(runtime_field, ()))
                if name in runtime:
                    behavior[field] = list(dict.fromkeys([*behavior.get(field, ()), name]))
                    behavior[runtime_field] = [ref for ref in runtime if ref != name]


def _restore_unproved_scoped_writers(scope, variables):
    """Reopen only unpinned model-authored qualified fields with real writers.

    This is the same declaration contract used for new plans. Existing native
    fields, read-only observations, verified source pins and canonical owners
    retain their own authority. Never turn a runtime observation into storage
    merely because its name contains a scope.
    """
    bindings = scope.get("behavior_state_bindings", {})
    behaviors = scope.get("behavior_requirements", ())
    written = {name for behavior in behaviors
               for field in ("state_writes", "runtime_state_writes")
               for name in behavior.get(field, ())
               if _explicit_state_identity(name) is not None
               and not _runtime_owned_state_reference(name, variables)}
    for name in sorted(written):
        prior = bindings.get(name)
        if prior is None or prior.get("binding") != "world_state" or prior.get("verified_symbol_ref"):
            continue
        if prior.get("semantic_status") not in {"model_authored_unverified", "host_classified_unbound_read"}:
            continue
        del bindings[name]
        for behavior in behaviors:
            for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                         ("state_writes", "runtime_state_writes")):
                if name in behavior.get(runtime_field, ()):
                    behavior[field] = list(dict.fromkeys([*behavior.get(field, ()), name]))
                    behavior[runtime_field] = [ref for ref in behavior[runtime_field] if ref != name]


def _restore_declared_runtime_aliases(scope, variables):
    """Promote only provisional observations with exact declared identities.

    This uses the canonical field table, not a model's similar-sounding
    label. Pinned native observations and native owner fields remain live.
    """
    bindings = scope.get("behavior_state_bindings", {})
    known = {row["name"] for row in variables}
    changed = False
    for behavior in scope.get("behavior_requirements", ()):
        for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                     ("state_writes", "runtime_state_writes")):
            canonical = list(behavior.get(field, ()))
            remaining = []
            for name in behavior.get(runtime_field, ()):
                prior = bindings.get(name)
                provisional = (isinstance(prior, dict)
                               and prior.get("binding") == "world_state"
                               and (prior.get("semantic_status") == "host_classified_unbound_read"
                                    or (prior.get("semantic_status") == "host_native_runtime_owner"
                                        and prior.get("observation") == name))
                               and not prior.get("verified_symbol_ref"))
                if provisional and not _runtime_owned_state_reference(name, variables):
                    targets = _canonical_targets(name, variables)
                    if len(targets) > 1:
                        raise ValueError("BEHAVIOR_STATE_CANONICAL_IDENTIFIER_AMBIGUOUS: " + name)
                    if len(targets) == 1:
                        prior = {"original_name": name, "binding": "canonical_state",
                                 "state_name": targets[0],
                                 "semantic_status": "host_verified_identifier_match"}
                        bindings[name] = prior
                if (isinstance(prior, dict) and prior.get("binding") == "canonical_state"
                        and prior.get("state_name") in known
                        and not _runtime_owned_state_reference(name, variables)):
                    canonical.append(prior["state_name"])
                    changed = True
                else:
                    remaining.append(name)
            if len(remaining) != len(behavior.get(runtime_field, ())):
                behavior[field] = list(dict.fromkeys(canonical))
                behavior[runtime_field] = remaining
    return changed


def _reconcile_scoped_drafts(router, scope, sections, variables):
    """Admit a common logical owner only before allocating provisional state."""
    from .scoped_behavior_identity import (
        KEY, apply_decision, conflict_groups, decision_schema, replay_decisions, validate_decision,
    )
    from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    from .construction_journal import JournaledConstructionRouter

    changed = replay_decisions(scope, sections, _explicit_state_identity)
    groups = conflict_groups(
        scope, sections, variables, identity=_explicit_state_identity,
        canonical_targets=_canonical_targets, native_reference=_runtime_owned_state_reference)
    groups = {key: value for key, value in groups.items() if key not in scope.get(KEY, {})}
    if not groups:
        return changed
    checkpoint = BehaviorPlanningCheckpoint(scope, router)
    decision_router = router.router if isinstance(router, JournaledConstructionRouter) else router
    with checkpoint.claim():
        for key, group in groups.items():
            identity = _digest({"schema": "mmm/scoped-field-resolution-v1", "group": group})
            path = checkpoint.root / "scope-field-decisions" / (identity + ".json") if checkpoint.enabled else None
            cached = _read_checkpoint(path, identity) if path is not None else {}
            schema = decision_schema(group)
            if cached:
                answer = json.loads(cached["decision"])
            else:
                answer = decision_router.generate_structured_data(
                    "planner", [
                        {"role": "system", "content": (
                            "Resolve the ownership of the listed provisional state accesses using the "
                            "exact original requirement and approved source records. Equal names alone "
                            "are not evidence of identity. Select share:<reference> only if every "
                            "listed access refers to one logical value and the chosen owner is "
                            "supported by the selected source witness. Select distinct when the "
                            "source defines independent values on the different scopes. If the "
                            "source does not establish either, select source_required. Never change "
                            "the action, value type, effects or an already-declared variable.")},
                        {"role": "user", "content": json.dumps(group, ensure_ascii=False)},
                    ], data_name="resolve_scoped_state_identity", parameters=schema)
            validate_decision(group, answer)
            if path is not None and not cached:
                _save_checkpoint(path, identity, {"decision": json.dumps(answer, sort_keys=True)})
            apply_decision(scope, group, answer)
            scope.setdefault(KEY, {})[key] = {"group": group, "decision": answer}
            changed = True
    return changed


def reconcile_behavior_state(router, plan):
    """Return a resolved plan; never mutate the saved user design in place.

    Accepted resolutions are cached under the same scope lock as behavior
    planning, with an identity containing the exact variables and behaviors.
    Every missing concept is resolved once even when many behaviors share it.
    """
    from .source_state_producer_authority import project_retired_player_alias_reads
    plan = project_retired_player_alias_reads(plan)
    scope = deepcopy(plan.request_scope)
    behaviors = scope.get("behavior_requirements", [])
    if not behaviors:
        return plan
    sections = deepcopy(plan.structured_sections)
    from .registry_collection_state import collection_writes, reconcile_registry_collections
    native_migrated = _migrate_legacy_native_scalars(scope, sections)
    projected = reconcile_registry_collections(scope, sections, plan.typed_plan_ir)
    if native_migrated or projected:
        # The original saved plan is left untouched. State-store schema
        # and migration authority are rebuilt before the early-return path.
        content = plan.content_design
        if projected:
            from .source_cross_side_reads import rebind_projected_state_fields
            from .source_platform_partitions import PARTITION_KEY
            if PARTITION_KEY in content:
                content = {**content, PARTITION_KEY: rebind_projected_state_fields(
                    content[PARTITION_KEY], plan.structured_sections, sections, projected,
                    collection_writes(scope, sections))}
        plan = replace(plan, request_scope=scope, structured_sections=sections,
                       content_design=content, typed_plan_ir=_rebind_state_stores(plan, sections))
    section = sections.get("state_model") or {"specification": {"variables": []}}
    specification = section.get("specification")
    if not isinstance(specification, dict):
        raise TypeError("BEHAVIOR_STATE_CANONICAL_SPECIFICATION_REQUIRED")
    variables = deepcopy(specification.get("variables", []))
    original_variables = deepcopy(variables)
    validate_structured_state_section(specification)
    # Old serialized plans can already contain a wrongly chosen canonical alias.
    # Audit it BEFORE the no-unresolved-references fast return.
    _audit_saved_bindings(scope, variables)
    _restore_placeholder_writers(scope)
    _restore_unproved_scoped_writers(scope, variables)
    collection_writes(scope, sections)
    known = {row["name"] for row in variables}
    # Earlier plans may put a reference into the runtime list even after its
    # exact canonical owner has been accepted. Normalize that reference using
    # the audited binding before the no-unresolved-state fast return. Never
    # guess a canonical owner solely from a similar native observation name.
    restored_canonical = _restore_declared_runtime_aliases(scope, variables)
    scoped_drafts_changed = _reconcile_scoped_drafts(router, scope, sections, variables)
    saved_bindings = scope.get("behavior_state_bindings", {})
    for behavior in behaviors:
        for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                     ("state_writes", "runtime_state_writes")):
            canonical = list(behavior.get(field, ()))
            runtime = []
            for name in behavior.get(runtime_field, ()):
                binding = saved_bindings.get(name)
                if (binding is not None and binding["binding"] != "world_state"
                        and binding.get("state_name") in known):
                    canonical.append(binding["state_name"])
                    restored_canonical = True
                else:
                    runtime.append(name)
            if len(runtime) != len(behavior.get(runtime_field, ())):
                behavior[field] = list(dict.fromkeys(canonical))
                behavior[runtime_field] = list(dict.fromkeys(runtime))
    uses = {}
    for behavior in behaviors:
        for field in ("state_reads", "state_writes"):
            for name in behavior.get(field, ()):
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("BEHAVIOR_STATE_REFERENCE_INVALID")
                if name not in known:
                    uses.setdefault(name, []).append({
                        "access": field, "behavior_id": behavior["behavior_id"],
                        "intent": behavior["intent"], "trigger": behavior.get("trigger", ""),
                        "effects": behavior["effects"], "source_quote": behavior["source_quote"],
                    })
    if not uses:
        return replace(plan, request_scope=scope) if restored_canonical or scoped_drafts_changed else plan
    conflicts = conflicting_fields(uses, _explicit_state_identity)

    from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint
    checkpoint = BehaviorPlanningCheckpoint(scope, router)
    identity = _digest({"schema": "mmm/behavior-state-bindings-v10",
                        "variables": variables, "behaviors": behaviors})
    path = (checkpoint.root / "state-bindings" / (identity + ".json")
            if checkpoint.enabled else None)
    with checkpoint.claim():
        stored = _read_checkpoint(path, identity) if path is not None else {}
        # Cache entries outside this request's unresolved references have
        # no authority over already-declared canonical state or other jobs.
        accepted = {name: json.loads(stored[name]) for name in uses if name in stored}
        # Scalar binding is a multi-decision transaction. Let its validated
        # state-bindings checkpoint own durability, not the construction
        # inference journal's individual unchecked field decisions. Otherwise
        # an invalid owner/default is replayed forever after downstream
        # validation rejects the complete state.
        from .construction_journal import JournaledConstructionRouter
        decision_router = (router.router if isinstance(
            router, JournaledConstructionRouter) else router)
        prior_bindings = scope.get("behavior_state_bindings", {})
        # Resolve declarations before their consumers; lexical sorting can
        # otherwise freeze a read-only alias before its writer exists.
        for name in sorted(uses, key=lambda ref: (
                not any(use["access"] == "state_writes" for use in uses[ref]),
                _explicit_state_identity(ref) is None, ref)):
            prior = prior_bindings.get(name)
            binding = prior if prior is not None else accepted.get(name)
            if prior is not None and name in accepted and accepted[name] != prior:
                raise ValueError("BEHAVIOR_STATE_CHECKPOINT_BINDING_DRIFT: " + name)
            newly_generated = binding is None
            if newly_generated:
                binding = _binding(decision_router, name, uses[name], variables, conflicts=conflicts)
            # The durable checkpoint is a publication boundary. Previously
            # _save_checkpoint ran BEFORE validation, permanently caching a
            # bad owner/binding or an incompatible state default.
            _validate_replayed_binding(name, binding, variables)
            next_variables = variables
            if binding["binding"] == "new_scalar_state":
                if prior is None:
                    next_variables = [*variables, deepcopy(binding["variable"])]
                    validate_structured_state_section({
                        **specification, "variables": next_variables})
                # A saved scalar already has one audited canonical declaration.
                # Reusing it must not allocate it again.
            if binding["binding"] == "registry_collection" and not any(
                    row["name"] == binding.get("state_name") for row in variables):
                raise ValueError("REGISTRY_COLLECTION_STATE_OWNER_DRIFT: " + name)
            accepted[name] = binding
            if newly_generated:
                if path is not None:
                    _save_checkpoint(path, identity, {
                        key: json.dumps(value, ensure_ascii=False, sort_keys=True)
                        for key, value in accepted.items()})
            variables = next_variables

    for behavior in behaviors:
        for field, runtime_field in (("state_reads", "runtime_state_reads"),
                                     ("state_writes", "runtime_state_writes")):
            canonical = []
            runtime = list(behavior.get(runtime_field, ()))
            for name in behavior.get(field, ()):
                binding = accepted.get(name)
                if binding is None:
                    canonical.append(name)
                elif binding["binding"] == "world_state":
                    runtime.append(name)
                else:
                    canonical.append(binding["state_name"])
            behavior[field] = list(dict.fromkeys(canonical))
            if runtime:
                behavior[runtime_field] = list(dict.fromkeys(runtime))
    specification["variables"] = variables
    validate_structured_state_section(specification)
    sections["state_model"] = section
    scope["behavior_state_bindings"] = {**scope.get("behavior_state_bindings", {}), **accepted}
    _restore_declared_runtime_aliases(scope, variables)
    typed_plan = (_rebind_state_stores(plan, sections)
                  if variables != original_variables else plan.typed_plan_ir)
    print("CONSTRUCTION_BEHAVIOR_STATE_BOUND: " + json.dumps({
        "references": len(accepted), "new_variables": sum(
            b["binding"] == "new_scalar_state" for b in accepted.values()),
        "runtime_observations": sum(b["binding"] == "world_state" for b in accepted.values()),
        "runtime_verified": False,
    }), flush=True)
    return replace(plan, request_scope=scope, structured_sections=sections,
                   typed_plan_ir=typed_plan)


def _respawn_transfer_state_names(sections):
    """Keep only player-respawn transfer obligations, not other transfers.

    The same Fabric-native event set is authoritative for persistence and
    callback planning. A transfer worksheet field alone cannot turn a
    world/entity transfer into a per-player respawn requirement.
    """
    from .persistence_transfer_semantics import _NATIVE_PLAYER_RESPAWN_EVENTS

    persistence = (sections.get("persistence") or {}).get("specification") or {}
    return {
        str(name)
        for transfer in persistence.get("transfers") or ()
        if isinstance(transfer, dict)
        and str(transfer.get("event") or "").strip().casefold()
            in _NATIVE_PLAYER_RESPAWN_EVENTS
        for name in (transfer.get("transfer_state_names") or ())
        if isinstance(name, str) and name.strip()
    }


def bind_inspected_behavior_occurrences(router, plan):
    """Bind real occurrence ABIs before choosing their state identity scope.

    A missing runtime observation is independent SOURCE WORK, not proof that
    a native event is unusable. SOURCE_REQUIRED remains source work; no hook
    ID is ever invented and a requested UI action stays on its own producer.
    """
    inventory = getattr(router, "_mmm_callback_abi_preflight", None)
    if not isinstance(inventory, dict) or not inventory.get("events"):
        return plan
    scope = deepcopy(plan.request_scope)
    behaviors = scope.get("behavior_requirements")
    if not isinstance(behaviors, (list, tuple)):
        return plan
    behaviors = [dict(row) if isinstance(row, dict) else row for row in behaviors]
    from .source_owned_hook import choose_source_hook, SourceHookUnavailable
    from .host_action_occurrence import select_original_player_action
    from .source_occurrence_integrity import occurrence_family

    transferred = _respawn_transfer_state_names(plan.structured_sections)
    state_vars = (
        (plan.structured_sections.get("state_model") or {})
        .get("specification", {}).get("variables") or ()
    )
    owners = {
        row["name"]: row.get("owner")
        for row in state_vars if isinstance(row, dict) and row.get("name")
    }
    # Ownership is a semantic property of canonical state, NOT something
    # inferred by intersecting whatever unrelated callbacks the model picked.
    # Check the existing state identity on every candidate BEFORE allowing a
    # model to choose a callback. Never silently turn world/player state global.
    from .structured_state_runtime import CALLBACK_STATE_REACHABLE_SCOPES
    api = None
    if inventory.get("symbols"):
        from .construction_file_api_evidence import FileAPIEvidence
        api = FileAPIEvidence(
            inventory["symbols"],
            target_path="src/main/java/mmm/preflight/OwnerProbe.java",
            owner="mmm.preflight.OwnerProbe",
        )
    from .source_ui_state_planning import planned_ui_events
    ui_events = planned_ui_events(scope)
    from .registry_collection_state import collection_writes
    from .registry_projection_contract import clock_projection_trigger
    from .host_rule_observation import inspected_world_clock_event

    projections = {row["behavior_id"]: row for row in collection_writes(
        scope, plan.structured_sections).values()}
    from .source_behavior_presentation import presentation_behavior_ids
    client_owned = presentation_behavior_ids(scope)
    from .block_instance_sampling_plan import checked_sampling_plan
    instance_owned = set(checked_sampling_plan(plan))
    from .autonomous_native_partition import break_owner
    changed = False
    for behavior in behaviors:
        if isinstance(behavior, dict) and break_owner(scope, behavior["behavior_id"]) is not None:
            from .source_operation_graph import detached_event
            candidate = detached_event(inventory["events"])
            if candidate is None:
                raise ValueError("PLACED_STATE_REMOVED_EVENT_ABI_REQUIRED")
            if behavior.get("event_binding") != candidate["event_id"]:
                behavior["event_binding"] = candidate["event_id"]
                changed = True
            continue
        if isinstance(behavior, dict) and behavior.get("event_binding") == "net.fabricmc.fabric.api.event.player.UseBlockCallback#EVENT":
            from .source_occurrence_integrity import inspected_event_matches_original
            events = inventory["events"]
            if (not any(e["event_id"] == behavior["event_binding"] for e in events)
                    and any(inspected_event_matches_original(behavior, e) for e in events
                            if e["event_id"].startswith("net.fabricmc.fabric.api.event.player.BlockEvents#"))):
                # The old inspected callback no longer exists on this target.
                # Preserve the source operation; reselect only a verified split ABI.
                behavior.pop("event_binding")
                changed = True
        if (not isinstance(behavior, dict) or behavior.get("event_binding")
                or behavior.get("behavior_id") in client_owned
                or behavior.get("behavior_id") in instance_owned
                or behavior.get("behavior_id") in ui_events
                or behavior.get("source_site_ref")
                or behavior.get("source_status") == "source_preserved_unresolved"
                or not str(behavior.get("trigger") or "").strip()):
            continue
        if (occurrence_family(behavior) is None
                and select_original_player_action(behavior) is not None):
            continue
        state_names = {
            *(behavior.get("state_reads") or ()),
            *(behavior.get("state_writes") or ()),
        }
        required_scopes = {
            owners.get(name) for name in state_names
            if owners.get(name) in CALLBACK_STATE_REACHABLE_SCOPES
            and owners.get(name) not in {"server", "system", "global"}
        }
        if state_names & transferred:
            required_scopes.add("player")
        # Check all required owners together on ONE real callback. A Fabric
        # server tick with a MinecraftServer input does not supply the owner
        # identity for arbitrary per-world/per-player state. If no candidate
        # can provide it, leave the original event as unbound source work.
        def preserves_state_owners(event, *, row=behavior):
            if not required_scopes:
                return True
            if api is None:
                return False
            scoped = _verified_callback_owner_scopes(
                {**row, "event_binding": event["event_id"]}, inventory, api)
            return scoped is not None and required_scopes <= scoped
        # A runtime value that changes over time is not, by itself, a
        # Fabric event. Resolve its observation kind first, then attach the
        # real inspected tick ABI; event-specific occurrences still use the
        # original source-owned callback picker. All candidates are scoped
        # to the EXISTING state owners before either decision.
        from .source_owned_hook import _event_candidates_for_occurrence
        candidate_events = [
            event for event in _event_candidates_for_occurrence(
                behavior, inventory["events"])
            if preserves_state_owners(event)
        ]
        if not candidate_events:
            continue
        projection = projections.get(behavior["behavior_id"])
        if (projection is not None and occurrence_family(behavior) is None
                and clock_projection_trigger(behavior.get("trigger"), projection["unit"])):
            # A verified clock-backed collection uses the world snapshot as
            # its occurrence. A UI reading it keeps its own separate callback.
            # Other branches, native actions and incomplete clock evidence
            # still require their original occurrence owner.
            event = inspected_world_clock_event(candidate_events, inventory.get("symbols"))
            if event is not None:
                behavior["event_binding"] = event["event_id"]
                changed = True
                continue
        if (occurrence_family(behavior) is None
                and behavior.get("runtime_state_reads")):
            from .host_rule_observation import select_source_observation
            observation = select_source_observation(
                router, behavior, candidate_events)
            if observation["mode"] == "source_required":
                continue
            if observation["event"] is not None:
                chosen = observation["event"]
            else:
                try:
                    chosen = choose_source_hook(
                        router, behavior, candidate_events)
                except SourceHookUnavailable:
                    continue
        else:
            try:
                chosen = choose_source_hook(
                    router, behavior, candidate_events)
            except SourceHookUnavailable:
                continue
        behavior["event_binding"] = chosen["event_id"]
        changed = True
    if changed:
        scope["behavior_requirements"] = behaviors
    return replace(plan, request_scope=scope) if changed else plan


def _verified_callback_owner_scopes(behavior, inventory, api, *, planned_event=None):
    """Owner identities proved by the selected ABI; unknown sources stay pending."""
    event_id = str(behavior.get("event_binding") or "")
    event = planned_event if planned_event is not None else next((row for row in inventory["events"]
                  if row.get("event_id") == event_id), None)
    if event is None:
        return None
    from .host_callback_state_context import _identity
    parameters = event.get("parameters") or ()
    inputs = [(kind, "__mmmOwnerArg" + str(index))
              for index, kind in enumerate(parameters)]
    return {"server"} | {
        owner for owner in ("world", "dimension", "player", "team", "custom_team", "block")
        if _identity(api, inputs, owner) is not None
    }


def rebind_unreachable_callback_state_owners(router, plan):
    """Resolve stale model-authored UI/custom state scopes BEFORE Java jobs exist.

    This is an explicit semantic design decision, not an invented accessor or
    a silent conversion to server-global storage. A custom entity identity can
    be selected as a required source obligation, in which case we stop before
    an hours-long build instead of converting it to another entity.
    """
    from .structured_state_runtime import (
        CALLBACK_STATE_REACHABLE_SCOPES, CALLBACK_STATE_SCOPE_CHOICES,
    )

    scope = deepcopy(plan.request_scope)
    behaviors = tuple(scope.get("behavior_requirements") or ())
    if not behaviors:
        return plan
    references = {}
    for b in behaviors:
        if not isinstance(b, dict):
            continue
        for field in ("state_reads", "state_writes"):
            for name in b.get(field) or ():
                references.setdefault(name, []).append({
                    "access": field,
                    "intent": b.get("intent", ""),
                    "trigger": b.get("trigger", ""),
                    "effects": b.get("effects", ""),
                    "source_quote": b.get("source_quote", ""),
                })
    if not references:
        return plan

    sections = deepcopy(plan.structured_sections)
    specification = (sections.get("state_model") or {}).get("specification")
    if not isinstance(specification, dict):
        raise ValueError("CALLBACK_STATE_SCOPE_CANONICAL_SPECIFICATION_REQUIRED")
    variables = specification.get("variables")
    if not isinstance(variables, list):
        raise ValueError("CALLBACK_STATE_SCOPE_CANONICAL_VARIABLES_REQUIRED")
    inventory = getattr(router, "_mmm_callback_abi_preflight", None)
    api = None
    if (isinstance(inventory, dict) and inventory.get("symbols")
            and inventory.get("events")):
        from .construction_file_api_evidence import FileAPIEvidence
        api = FileAPIEvidence(
            inventory["symbols"],
            target_path="src/main/java/mmm/preflight/OwnerProbe.java",
            owner="mmm.preflight.OwnerProbe",
        )
    # A scope is executable only when EVERY selected callback that reads or
    # writes the same canonical variable can resolve the scope's identity.
    # This is one shared owner contract; never globalize a per-player value
    # because a model happened to choose an unrelated server tick.
    from .source_ui_state_planning import planned_ui_events
    ui_events = planned_ui_events(scope)
    available = {}
    for row in variables:
        if not isinstance(row, dict) or row.get("name") not in references:
            continue
        candidate_scopes = None
        for behavior in behaviors:
            if (not isinstance(behavior, dict)
                    or row["name"] not in {
                        *(behavior.get("state_reads") or ()),
                        *(behavior.get("state_writes") or ()),
                    }):
                continue
            observed = (
                _verified_callback_owner_scopes(behavior, inventory, api,
                    planned_event=ui_events.get(behavior.get("behavior_id")))
                if api is not None else None
            )
            if observed is not None:
                candidate_scopes = (
                    observed if candidate_scopes is None
                    else candidate_scopes & observed
                )
        if candidate_scopes is not None:
            available[row["name"]] = tuple(
                owner for owner in CALLBACK_STATE_SCOPE_CHOICES
                if owner in candidate_scopes
            )
    transfers = _respawn_transfer_state_names(sections)
    for row in variables:
        if (isinstance(row, dict) and row.get("name") in transfers
                and row.get("owner") == "player"
                and row["name"] in available
                and "player" not in available[row["name"]]):
            raise ValueError(
                "CALLBACK_PLAYER_TRANSFER_OWNER_OCCURRENCE_INCOMPATIBLE: "
                + row["name"]
            )
    # A canonical owner is not a permission to change the meaning of state
    # just because a selected callback lacks that receiver. Such a mismatch
    # is a callback/source obligation, never an owner rebinding choice.
    mismatched = [
        row for row in variables
        if isinstance(row, dict) and row.get("name") in references
        and row.get("owner") in CALLBACK_STATE_REACHABLE_SCOPES
        and row["name"] in available
        and row.get("owner") not in (
            *available[row["name"]], "global", "system"
        )
    ]
    if mismatched:
        raise ValueError(
            "CALLBACK_BOUND_EVENT_STATE_OWNER_MISMATCH: "
            + ", ".join(str(row["name"]) + " (" + str(row["owner"]) + ")"
                        for row in mismatched)
        )
    # Only an *unrecognized* owner label needs a semantic owner decision.
    # Already canonical world/player/dimension state is immutable here.
    unresolved = [
        row for row in variables
        if isinstance(row, dict) and row.get("name") in references
        and row.get("owner") not in CALLBACK_STATE_REACHABLE_SCOPES
    ]
    if not unresolved:
        return plan

    # A complete model-authored state variable can have a valid *identifier*
    # for its owner while lacking any callable owner instance. Source
    # generation cannot repair this after the state-store ABI is frozen.
    from .construction_behavior_checkpoint import BehaviorPlanningCheckpoint

    checkpoint = BehaviorPlanningCheckpoint(scope, router)
    identity = _digest({
        "schema": "mmm/callback-state-scope-design-v1",
        "variables": variables, "behaviors": behaviors,
        "request": plan.requested_prompt,
    })
    path = (checkpoint.root / "state-owner-scopes" / (identity + ".json")
            if checkpoint.enabled else None)
    evidence = {}
    with checkpoint.claim():
        stored = _read_checkpoint(path, identity) if path is not None else {}
        accepted = {row["name"]: json.loads(stored[row["name"]])
                    for row in unresolved if row["name"] in stored}
        for row in unresolved:
            name = row["name"]
            record = accepted.get(name)
            if record is None:
                context = {
                    "original_user_request": plan.requested_prompt,
                    "canonical_state_variable": row,
                    "original_owner_label": row["owner"],
                    "required_callback_uses": references[name],
                    "verified_scope_choices": list(
                        available.get(name, CALLBACK_STATE_SCOPE_CHOICES)),
                    "inspected_callback_ids": sorted({
                        str(b.get("event_binding")) for b in behaviors
                        if isinstance(b, dict)
                        and name in {
                            *(b.get("state_reads") or ()),
                            *(b.get("state_writes") or ()),
                        }
                        and b.get("event_binding")
                    }),
                    "custom_identity_option": "requires_runtime_owner",
                }
                choices = available.get(name, CALLBACK_STATE_SCOPE_CHOICES)
                chosen = _choose(router, "owner", {
                    "type": "string",
                    "enum": [*choices, "requires_runtime_owner"],
                }, context)
                record = {
                    "name": name,
                    "original_owner": row["owner"],
                    "resolved_scope": chosen,
                    "semantic_status": "model_authored_owner_rebinding_unverified",
                }
            if (not isinstance(record, dict) or record.get("name") != name
                    or record.get("original_owner") != row["owner"]
                    or record.get("resolved_scope") not in (
                        *available.get(name, CALLBACK_STATE_SCOPE_CHOICES),
                        "requires_runtime_owner")):
                raise ValueError("CALLBACK_STATE_SCOPE_REPLAY_DRIFT: " + name)
            chosen = record["resolved_scope"]
            if chosen == "requires_runtime_owner":
                raise ValueError(
                    "CALLBACK_CUSTOM_STATE_IDENTITY_SOURCE_REQUIRED: " + name
                    + " (" + str(row["owner"]) + ")"
                )
            if name not in accepted:
                accepted[name] = record
                if path is not None:
                    _save_checkpoint(path, identity, {
                        key: json.dumps(value, ensure_ascii=False, sort_keys=True)
                        for key, value in accepted.items()
                    })
            evidence[name] = record

    for row in unresolved:
        row["owner"] = evidence[row["name"]]["resolved_scope"]
    for key, binding in (scope.get("behavior_state_bindings") or {}).items():
        if not isinstance(binding, dict):
            continue
        target = binding.get("state_name")
        if target in evidence and binding.get("binding") == "new_scalar_state":
            existing = binding.get("variable")
            if not isinstance(existing, dict):
                raise ValueError("CALLBACK_STATE_SCOPE_SCALAR_BINDING_INVALID: " + key)
            existing["owner"] = evidence[target]["resolved_scope"]
    specification["variables"] = variables
    validate_structured_state_section(specification)
    # Re-authored ownership must still satisfy every checkpointed canonical
    # state reference, including owner-qualified names. Previously a scope
    # conversion could pass schema validation but fail on the next resumed run.
    _audit_saved_bindings(scope, variables)
    scope["callback_state_owner_rebindings"] = {
        **scope.get("callback_state_owner_rebindings", {}), **evidence
    }
    return replace(
        plan, structured_sections=sections, request_scope=scope,
        typed_plan_ir=_rebind_state_stores(plan, sections),
    )
