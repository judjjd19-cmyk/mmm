"""Requirement-bound content records and fail-closed lowering to atomic facts."""

import json
import re
from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256

from .authored_content_contract import data_resource_source_json
from .content_relation_projection import collect_records, relation_fact_value
from .spec_identity import SPEC_ID_MAX_LENGTH, canonical_spec_id

class SlotFillError(RuntimeError):
    pass

ALL_DESIGN_SLOTS: tuple[str, ...] = (
    "design/audio_identity",
    "design/combat_role",
    "design/content_scale",
    "design/core_action",
    "design/core_loop",
    "design/core_loop_step",
    "design/crafting_role",
    "design/economy_sink",
    "design/economy_source",
    "design/enemy_role",
    "design/exploration_target",
    "design/failure_condition",
    "design/first_goal",
    "design/goal_prerequisite",
    "design/machine_role",
    "design/network_requirement",
    "design/npc_role",
    "design/persistence_requirement",
    "design/player_fantasy",
    "design/progression_condition",
    "design/progression_edge",
    "design/progression_node",
    "design/resource_sink",
    "design/resource_source",
    "design/reward",
    "design/risk",
    "design/theme",
    "design/ui_requirement",
    "design/unlock",
    "design/visual_identity",
    "design/world_interaction",
)


def _sanitize_stem(name: str) -> str:
    cleaned = "".join(c if (c.isascii() and c.isalnum()) else "_" for c in name.lower())
    parts = [p for p in cleaned.split("_") if p]
    stem = "_".join(parts)
    if not stem:
        stem = f"mmm_{sha256(name.encode('utf-8')).hexdigest()[:10]}"
    if not stem[0].isalpha() or not stem[0].isascii():
        stem = f"mod_{stem}"
    return stem[:30]


_CONTENT_ENTITY_ID_MAX_LENGTH = SPEC_ID_MAX_LENGTH


def _collision_safe_entity_id(
    node: Mapping,
    requirement_id: str,
    entities: Mapping[str, Mapping],
) -> str:
    """Keep global identity host-owned without conflating distinct requested items.

    An ID is a stable semantic reference. The same kind and descriptive role
    alone are NOT proof of identity: two ores may both be 'crafting material'.
    A reused ID and kind refer to the same registered content even when
    different requirements describe different duties. Retain every duty.
    Different registry kinds still need distinct host identities.
    """

    entity_id = str(node["entity_id"])
    prior = entities.get(entity_id)
    if prior is None or (
        prior.get("kind") == node.get("kind")
    ):
        return entity_id

    seed = "\x1f".join(
        (
            requirement_id,
            entity_id,
            str(node.get("kind", "")),
            str(node.get("role", "")),
        )
    )
    digest = sha256(seed.encode("utf-8")).hexdigest()
    stem = entity_id.rstrip("_") or "entity"

    # The model only proposes a readable stem. Global uniqueness is a host
    # responsibility: preserve as much of that stem as possible and bind the
    # conflicting semantic record to a deterministic hash suffix.
    for suffix_length in range(10, len(digest) + 1, 2):
        prefix_budget = _CONTENT_ENTITY_ID_MAX_LENGTH - suffix_length - 1
        prefix = stem[:prefix_budget].rstrip("_") or "entity"
        resolved = f"{prefix}_{digest[:suffix_length]}"
        collision = entities.get(resolved)
        if collision is None:
            return resolved
        if (
            collision.get("kind") == node.get("kind")
        ):
            return resolved

    raise SlotFillError(f"CONTENT_ENTITY_ID_EXHAUSTED: {entity_id}")


def _native_resource_module_config(
    fact_type,
    normalized_inputs: Mapping[str, object],
    node: Mapping[str, object],
) -> dict[str, object]:
    config: dict[str, object] = {
        "requirement_refs": list(node["requirement_refs"]),
        "implementation_obligations": list(node["implementation_obligations"]),
        "reason": node["role"],
    }
    if fact_type in {FactType.CRAFTING_RECIPE, FactType.SMELTING_RECIPE}:
        # The canonical fact graph renders the same checked recipe through
        # an artifact job. The module's data-only native route MUST also carry
        # the complete, version-current resource JSON; an empty recipe config
        # silently dropped the result at its second execution boundary.
        result_id = normalized_inputs["result_id"]
        if fact_type == FactType.SMELTING_RECIPE:
            config["json"] = {
                "type": "minecraft:" + normalized_inputs["cooking_type"],
                "ingredient": normalized_inputs["ingredient"],
                "result": {"id": result_id, "count": 1},
                "experience": normalized_inputs["experience"],
                "cookingtime": normalized_inputs["cookingtime"],
            }
        else:
            mode = normalized_inputs["kind"]
            payload = {"type": "minecraft:crafting_" + mode}
            if mode == "shapeless":
                payload["ingredients"] = list(normalized_inputs["ingredients"])
            elif mode == "shaped":
                payload["pattern"] = list(normalized_inputs["pattern"])
                payload["key"] = dict(normalized_inputs["key"])
            else:
                raise SlotFillError("CONTENT_RECIPE_NATIVE_MODE_INVALID")
            payload["result"] = {
                "id": result_id, "count": int(normalized_inputs["count"]),
            }
            config["json"] = payload
    if fact_type == FactType.REGISTRY_TAG:
        registry = {
            "item": "items",
            "block": "blocks",
            "entity_type": "entity_types",
        }.get(str(normalized_inputs.get("registry_kind") or ""))
        values = normalized_inputs.get("members")
        if registry is None or not isinstance(values, list) or not values:
            raise SlotFillError("CONTENT_TAG_NATIVE_CONFIG_INVALID")
        config.update({
            "registry": registry,
            "values": list(values),
            "replace": False,
        })
    return config


def _resource_definition_has_targets(kind: str, entities: Mapping[str, Mapping]) -> bool:
    if kind in {"crafting_recipe", "smelting_recipe"}:
        return any(node.get("kind") in {"item", "block"} for node in entities.values())
    if kind == "registry_tag":
        return any(
            node.get("kind") in {"item", "block", "entity"}
            for node in entities.values()
        )
    return False


def _typed_resource_definition_kind(
    row: Mapping[str, object],
    requirements: Mapping[str, str],
    entities: Mapping[str, Mapping[str, object]],
    *,
    router: object | None,
    progress: Mapping[str, object] | None,
    checkpoint,
    execution_behaviors=(),
    registry_records=(),
    require_transfer=False,
) -> str | None:
    """Classify an ambiguous data row using its original, exact owner.

    Native tags require a tag resource declaration. A generic lookup can
    describe executable conversions, which need concrete ingredient/result
    relationships before they can be emitted as recipes.
    """
    kind = resource_definition_kind_for_data_resource(
        str(row.get("kind") or ""),
    )
    if kind is not None:
        return kind
    source_id = row.get("source_requirement_id")
    if not isinstance(source_id, str) or source_id not in requirements:
        return None
    target_rows = [
        {
            "entity_id": entity_id,
            "kind": node["kind"],
            "role": str(node.get("role") or ""),
        }
        for entity_id, node in sorted(entities.items())
        if node.get("kind") in {"item", "block", "entity"}
    ]
    choices = [] if require_transfer else ["none"]
    # A material-transfer owner may require new item identities at its ports.
    # Absence from the initial catalogue is not evidence of a data-only source.
    if require_transfer or any(node["kind"] in {"item", "block"} for node in target_rows):
        choices.extend(("crafting_recipe", "smelting_recipe", "recipe_collection", "recipe_components", "runtime_conversion"))
    if len(choices) == 1:
        return None
    source = {
        "original_requirement_id": source_id,
        "original_requirement": requirements[source_id],
        "canonical_data_record": dict(row),
        "source_execution_behaviors": list(execution_behaviors),
        "source_registry_definitions": list(registry_records),
        "existing_concrete_targets": target_rows,
        "material_transfer_already_admitted": require_transfer,
    }
    binding = "resource-kind-typed-v6:" + sha256(
        json.dumps(
            {"source": source, "choices": choices},
            sort_keys=True, ensure_ascii=False, default=str,
        ).encode("utf-8")
    ).hexdigest()
    saved = (progress or {}).get(binding)
    if saved is not None:
        answer = saved
    else:
        if router is None or not callable(getattr(router, "generate_text", None)):
            return None
        from .fixed_template_generation import generate_fixed_template_value

        schema = {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": choices},
            },
            "required": ["kind"],
            "additionalProperties": False,
        }
        answer = generate_fixed_template_value(
            router, "planner",
            (
                {
                    "role": "system",
                    "content": (
                        "Classify one existing data-resource worksheet record "
                        "against the original user-authored requirement. Choose "
                        "one crafting/smelting recipe ONLY "
                        "when the source specifies exactly one such artifact. "
                        "Select recipe_collection ONLY when the original "
                        "resource is wholly implemented by multiple recipe files. "
                        "Select recipe_components when independent recipe files accompany "
                        "live rules. Select runtime_conversion when this exact record owns "
                        "concrete item conversions that require a live guard or custom action. "
                        + ("This source is already a material-transfer owner. Choose only "
                           "its representation; do not erase its mappings. "
                           if require_transfer else
                           "A generic catalog, UI, or feature family without concrete conversions is none. ")
                        + "Preserve separate recipes and use existing item identities."
                    ),
                },
                {"role": "user", "content": json.dumps(
                    source, ensure_ascii=False, sort_keys=True,
                )},
            ),
            response_schema=schema,
            enable_tools=False,
            description="Classify a source-bound resource producer or leave unbound",
        )
        if checkpoint is not None:
            checkpoint(binding, dict(answer))
    if (not isinstance(answer, Mapping)
            or set(answer) != {"kind"}
            or answer["kind"] not in choices):
        raise SlotFillError(
            f"CONTENT_RESOURCE_KIND_NOT_SOURCE_BOUND: {source_id}"
        )
    return None if answer["kind"] == "none" else str(answer["kind"])


def _materialize_authored_resource_definitions(
    entities: dict[str, dict],
    host_constraints: Mapping[str, object],
    owned_requirements: list[dict],
    *,
    router: object | None = None,
    progress: Mapping[str, object] | None = None,
    checkpoint=None,
    runtime_conversions=None,
    resource_roles=None,
    material_sources=None,
) -> tuple[str, ...]:
    """Derive resource-definition nodes only after primary content exists.

    Engineering data-resource rows never become semantic requirements.  When a row
    explicitly names a recipe/tag kind and compatible primary targets exist, the host
    may introduce the resource node and bind its provenance to the already-authored
    concrete content requirements.  No synthetic requirement IDs are invented.
    """

    rows = host_constraints.get("data_resources")
    if not isinstance(rows, list) or not rows:
        return ()

    requirements = {
        context["requirement_id"]: context["requirement"]
        for context in owned_requirements
        if isinstance(context.get("requirement_id"), str)
        and context["requirement_id"].strip()
        and isinstance(context.get("requirement"), str)
        and context["requirement"].strip()
    }
    if not requirements:
        return ()

    created: list[str] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        execution_behaviors = [
            behavior for behavior in host_constraints.get("resource_execution_behaviors", ())
            if isinstance(behavior, Mapping)
            and behavior.get("requirement_id") == row.get("source_requirement_id")
        ]
        # A data file and its declared registry share a source feature.
        # The registry's concrete definitions are authoritative identity
        # evidence, not a second independently invented set of recipes.
        registry_records = [
            deepcopy(record) for record in host_constraints.get("registries", ())
            if isinstance(record, Mapping)
            and record.get("source_requirement_id") == row.get("source_requirement_id")
        ]
        explicit_kind = resource_definition_kind_for_data_resource(str(row.get("kind") or ""))
        resource_role = None
        source_id = row.get("source_requirement_id")
        if explicit_kind is None and source_id in requirements and callable(getattr(router, "generate_text", None)):
            from .source_recipe_collection import recipe_source_context
            from .conversion_material_admission import resolve_resource_role
            source = recipe_source_context(
                row, requirements[source_id], entities,
                execution_behaviors=execution_behaviors, registry_records=registry_records)
            # Decide the role before asking how to represent a conversion.
            # The shape selector cannot silently turn a known transfer into none.
            resource_role = resolve_resource_role(
                router, source, progress=progress, checkpoint=checkpoint)
            if resource_roles is not None:
                resource_roles[str(index)] = {
                    "source_record_sha256": sha256(data_resource_source_json(row).encode("utf-8")).hexdigest(),
                    "resource_role": resource_role,
                }
            if resource_role == "read_only_data":
                continue
        kind = _typed_resource_definition_kind(
            row, requirements, entities,
            router=router, progress=progress, checkpoint=checkpoint,
            execution_behaviors=execution_behaviors, registry_records=registry_records,
            require_transfer=resource_role == "material_transfer",
        )
        # A worksheet's resource label is not permission to publish a native
        # conversion. Explicit and inferred recipes use the same source-owned
        # ingredient/result and execution-owner producer.
        if kind in {"recipe_collection", "recipe_components", "crafting_recipe", "smelting_recipe", "runtime_conversion"}:
            source_id = row.get("source_requirement_id")
            if (not isinstance(source_id, str)
                    or source_id not in requirements or router is None):
                continue
            from .source_recipe_collection import materialize_recipe_collection

            # A generic data registry has no independent native execution
            # authority when its source owns live runtime reads or writes.
            # Preserve the mapping for the real action rather than publishing
            # a second unguarded crafting/furnace mechanism.
            runtime_owned = explicit_kind is None and any(
                behavior.get("runtime_state_reads") or behavior.get("runtime_state_writes")
                or (behavior.get("source_section") == "state_model"
                    and behavior.get("source_concern") in {"transitions", "updates"}
                    and (behavior.get("record", {}).get("guard")
                         or behavior.get("record", {}).get("mutation")))
                or (behavior.get("source_section") == "resources_and_ui"
                    and behavior.get("source_concern") == "interactions"
                    and behavior.get("record", {}).get("server_action"))
                for behavior in execution_behaviors)
            for recipe in materialize_recipe_collection(
                    row, requirements[source_id], entities,
                    source_record_index=index, router=router,
                    owns_record=not runtime_owned and kind not in {"recipe_components", "runtime_conversion"},
                    progress=progress, checkpoint=checkpoint,
                    runtime_conversions=runtime_conversions,
                    runtime_only=runtime_owned or kind == "runtime_conversion",
                    execution_behaviors=execution_behaviors,
                    registry_records=registry_records,
                    require_resource_authority=explicit_kind is None,
                    resource_role=resource_role,
                    material_sources=material_sources or {},
                    required_recipe=explicit_kind in {"crafting_recipe", "smelting_recipe"}
                                    or resource_role == "material_transfer"):
                entity_id = recipe["entity_id"]
                if entity_id in entities:
                    raise SlotFillError(
                        "CONTENT_RECIPE_COLLECTION_ID_COLLISION: " + entity_id)
                entities[entity_id] = recipe
                created.append(entity_id)
            continue
        if kind is None or not _resource_definition_has_targets(kind, entities):
            continue
        source_id = row.get("source_requirement_id")
        if source_id and source_id not in requirements:
            continue
        requirement_refs = [source_id] if source_id else list(requirements)
        source_clauses = [requirements[ref] for ref in requirement_refs]

        encoded = json.dumps(
            {
                "index": index,
                "record": dict(row),
                "kind": kind,
                "requirement_refs": requirement_refs,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = sha256(encoded.encode("utf-8")).hexdigest()[:12]
        role = str(row.get("purpose") or f"{kind} resource").strip()
        if not role:
            role = f"{kind} resource"
        # Persist the exact canonical worksheet row identity. A role text
        # alone cannot distinguish two otherwise identical resources or prove
        # that a renamed recipe still satisfies the original obligation.
        source_record_sha256 = sha256(data_resource_source_json(row).encode("utf-8")).hexdigest()
        stem = _sanitize_stem(str(row.get("owner") or role or kind))
        entity_id = canonical_spec_id(f"{stem}_{kind}_{digest}")

        prior = entities.get(entity_id)
        if prior is None:
            entities[entity_id] = {
                "entity_id": entity_id,
                "kind": kind,
                "role": role,
                "requirement_refs": list(requirement_refs),
                "source_clauses": list(source_clauses),
                "implementation_obligations": [role],
                "host_derived_resource_definition": True,
                "source_resource_record_index": index,
                "source_resource_record_sha256": source_record_sha256,
                **({
                    "typed_resource_selection_v1": kind,
                } if resource_definition_kind_for_data_resource(
                    row.get("kind", ""),
                ) is None else {}),
            }
            created.append(entity_id)
            continue

        if prior.get("kind") != kind:
            raise SlotFillError(
                f"CONTENT_RESOURCE_ID_CONFLICT: {entity_id}: "
                f"{prior.get('kind')} != {kind}"
            )
        prior_digest = prior.get("source_resource_record_sha256")
        prior_index = prior.get("source_resource_record_index")
        if prior_digest not in (None, source_record_sha256) or prior_index not in (
            None, index
        ):
            raise SlotFillError(
                f"CONTENT_RESOURCE_SOURCE_IDENTITY_CONFLICT: {entity_id}"
            )
        # Upgrade older equivalent candidate graphs only after the canonical
        # source and deterministic entity ID agree.
        prior["source_resource_record_index"] = index
        prior["source_resource_record_sha256"] = source_record_sha256
        for requirement_id in requirement_refs:
            if requirement_id not in prior["requirement_refs"]:
                prior["requirement_refs"].append(requirement_id)
        for statement in source_clauses:
            if statement not in prior["source_clauses"]:
                prior["source_clauses"].append(statement)
        if role not in prior["implementation_obligations"]:
            prior["implementation_obligations"].append(role)

    return tuple(created)


from .complete_spec import ProductionModule
from .content_design_contract import (
    CONTENT_FACT_TO_PRODUCTION_KIND,
    REGISTRY_TAG_KIND_TO_TARGET_FACT_TYPE,
    fact_type_for_content_kind,
    resource_definition_kind_for_data_resource,
)
from .implementation_fact import FactProvenance, FactType, ImplementationFact
from .task_template_runner import run_record_template


def _lower_drop_relation(
    edge: Mapping[str, object],
    capabilities: Mapping[str, FactType],
    facts: list[ImplementationFact],
) -> ImplementationFact:
    """Bind a drops edge to its registered source and concrete item target."""

    source = str(edge["source_id"])
    target = str(edge["target_id"])
    source_type = capabilities.get(source)
    if capabilities.get(target) not in {FactType.ITEM_EXISTS, FactType.BLOCK_EXISTS} or source_type not in {
        FactType.BLOCK_EXISTS, FactType.ENTITY_EXISTS,
    }:
        raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
    if any(
        fact.fact_type in {FactType.BLOCK_DROP, FactType.ENTITY_LOOT}
        and fact.subject == source and fact.object == target
        for fact in facts
    ):
        raise SlotFillError(f"CONTENT_DROP_CONFLICT: {source} -> {target}")
    proof = edge.get("transfer_evidence")
    if proof is not None:
        expected_event = "block_break" if source_type == FactType.BLOCK_EXISTS else "entity_death"
        if (not isinstance(proof, Mapping) or proof.get("event") != expected_event
                or not str(proof.get("source_clause") or "").strip()):
            raise SlotFillError(f"CONTENT_DROP_CAUSE_INVALID: {source} -> {target}")
    return ImplementationFact(
        fact_id=f"{source}.drop.{target}",
        fact_type=(
            FactType.BLOCK_DROP
            if source_type == FactType.BLOCK_EXISTS
            else FactType.ENTITY_LOOT
        ),
        subject=source,
        object=target,
        provenance=FactProvenance.DESIGN,
        parent_requirement=str(edge["parent_requirement"]),
        source_clause=str(proof["source_clause"]) if proof is not None else "",
    )


def _lower_content_relations(modules, facts, relations, capabilities):
    """Shared projection for initial authoring and saved-graph repair."""
    module_by_id = {m.module_id: m for m in modules}

    def require_relation_codegen(module_id, relation_type, target_id):
        module = module_by_id.get(module_id)
        if module is None:
            return
        module.config["requires_custom_generation"] = True
        binding = {"relation": relation_type, "target": target_id}
        bindings = module.config.setdefault("executable_relations", [])
        if binding not in bindings:
            bindings.append(binding)

    def preserve_relation_targets(module_id, plural_key, legacy_key, target_id):
        module = module_by_id.get(module_id)
        if module is None:
            return
        targets = module.config.setdefault(plural_key, [])
        if target_id not in targets:
            targets.append(target_id)
        if len(targets) == 1:
            module.config[legacy_key] = targets[0]
        else:
            # A scalar cannot accurately represent multiple valid targets.
            module.config.pop(legacy_key, None)

    for edge in relations:
        source, target = edge["source_id"], edge["target_id"]
        rel_type = edge["relation_type"]
        src_cap = capabilities.get(source)
        tgt_cap = capabilities.get(target)
        if src_cap in {
            FactType.CRAFTING_RECIPE,
            FactType.SMELTING_RECIPE,
            FactType.REGISTRY_TAG,
        }:
            continue

        if rel_type == "drops":
            # A loot resource is attached to an already registered entity; it
            # cannot be authored as an independent identity without an item.
            # Keep entity and block loot templates distinct.
            facts.append(_lower_drop_relation(edge, capabilities, facts))
            if source in module_by_id:
                config = module_by_id[source].config
                drops = config.setdefault("drops", [])
                drops.append(target)
                # Retain the legacy scalar only when it represents the complete
                # authored set. Never let the last edge overwrite prior drops.
                if len(drops) == 1:
                    config["drop"] = target
                else:
                    config.pop("drop", None)

        elif rel_type == "runtime_item_output":
            proof = edge.get("transfer_evidence")
            if (src_cap not in {FactType.BLOCK_EXISTS, FactType.ENTITY_EXISTS}
                    or tgt_cap not in {FactType.ITEM_EXISTS, FactType.BLOCK_EXISTS}
                    or not isinstance(proof, Mapping)
                    or proof.get("event") != "runtime_item_output"
                    or not str(proof.get("source_clause") or "").strip()):
                raise SlotFillError(f"CONTENT_RUNTIME_ITEM_OUTPUT_INVALID: {edge}")
            # Keep the concrete result and its source event for code generation.
            # This is not a native loot artifact and does not discharge the
            # original executable worksheet/runtime conversion obligations.
            facts.append(ImplementationFact(
                fact_id=f"{source}.runtime_item_output.{target}",
                fact_type=FactType.CONTENT_RELATION,
                subject=source,
                object=target,
                value={"relation": rel_type, "transfer_evidence": dict(proof)},
                provenance=FactProvenance.DESIGN,
                parent_requirement=edge["parent_requirement"],
                source_clause=proof["source_clause"],
            ))
            if source in module_by_id:
                module_by_id[source].config.setdefault("runtime_item_outputs", []).append(target)
                require_relation_codegen(source, rel_type, target)

        elif rel_type in {"requires", "upgrades"}:
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.{rel_type}.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value=relation_fact_value(edge, src_cap, tgt_cap),
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                module_by_id[source].config.setdefault(rel_type, []).append(target)
                require_relation_codegen(source, rel_type, target)

        elif rel_type == "unlocks":
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.unlocks.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "unlocks"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if target in module_by_id:
                module_by_id[target].config.setdefault("unlocked_by", []).append(source)
                require_relation_codegen(target, "unlocked_by", source)

        elif rel_type == "opens":
            if tgt_cap != FactType.GUI_EXISTS:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.opens.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "opens"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                preserve_relation_targets(source, "opens_guis", "opens_gui", target)
                require_relation_codegen(source, "opens", target)

        elif rel_type == "controls":
            if tgt_cap not in {FactType.BLOCK_ENTITY_EXISTS, FactType.ENTITY_EXISTS}:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.controls.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "controls"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                preserve_relation_targets(source, "controlled_targets", "controls", target)
                require_relation_codegen(source, "controls", target)

        elif rel_type == "spawns":
            if tgt_cap != FactType.ENTITY_EXISTS:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.spawns.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "spawns"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                preserve_relation_targets(source, "spawn_targets", "spawns", target)
                require_relation_codegen(source, "spawns", target)

        elif rel_type == "transports_to":
            if tgt_cap not in {FactType.DIMENSION, FactType.BIOME}:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.transports_to.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "transports_to"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                preserve_relation_targets(source, "transport_targets", "transports_to", target)
                require_relation_codegen(source, "transports_to", target)

        elif rel_type == "displays":
            if src_cap != FactType.GUI_EXISTS:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.displays.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "displays"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                module_by_id[source].config.setdefault("displays", []).append(target)
                require_relation_codegen(source, "displays", target)

        elif rel_type == "synchronizes":
            if tgt_cap != FactType.NETWORK_PACKET:
                raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")
            facts.append(
                ImplementationFact(
                    fact_id=f"{source}.synchronizes.{target}",
                    fact_type=FactType.CONTENT_RELATION,
                    subject=source,
                    object=target,
                    value={"relation": "synchronizes"},
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=edge["parent_requirement"],
                )
            )
            if source in module_by_id:
                preserve_relation_targets(source, "sync_packets", "sync_packet", target)
                require_relation_codegen(source, "synchronizes", target)

        else:
            raise SlotFillError(f"CONTENT_RELATION_UNSUPPORTED: {edge}")



def _strip_semantic_content_build_dependencies(
    modules,
    facts=(),
) -> tuple[ProductionModule, ...]:
    """Drop gameplay-only scheduling edges, preserving true build prerequisites.

    A gameplay 'unlocks', 'displays' or 'upgrades' relation does not order
    compilation. An explicit 'requires' edge does; likewise an unclassified
    pre-existing dependency (such as recipe -> generated item) remains until
    independently proven semantic. Previously this erased *all* dependencies,
    allowing genuine prerequisites to run in arbitrary order.
    """

    # Relation pairs are undirected for *classification* because older design
    # plans projected relations into the scheduling DAG in either direction.
    # Explicit requires relations remain directional and take precedence.
    semantic_pairs: set[frozenset[str]] = set()
    required_edges: set[tuple[str, str]] = set()
    for fact in facts or ():
        kind = getattr(fact, "fact_type", None)
        if kind != FactType.CONTENT_RELATION:
            continue
        subject = str(getattr(fact, "subject", "") or "")
        target = str(getattr(fact, "object", "") or "")
        payload = getattr(fact, "value", None)
        if not subject or not target or not isinstance(payload, Mapping):
            continue
        relation = str(payload.get("relation") or "")
        if relation == "requires":
            required_edges.add((subject, target))
        elif relation:
            semantic_pairs.add(frozenset((subject, target)))

    normalized: list[ProductionModule] = []
    for module in modules:
        kept = tuple(
            target
            for target in module.depends_on
            if (module.module_id, target) in required_edges
            or frozenset((module.module_id, target)) not in semantic_pairs
        )
        if kept == module.depends_on:
            normalized.append(module)
            continue
        rewritten = ProductionModule(
            module_id=module.module_id,
            kind=module.kind,
            config=deepcopy(module.config),
            depends_on=kept,
            required_gates=module.required_gates,
        )
        rewritten.validate()
        normalized.append(rewritten)
    return tuple(normalized)



# The source graph stays authoritative and complete in the host. Only the
# exact llama.cpp token boundary (not a guessed number of UTF-8 bytes) can
# require partitioning a model-facing resource concern.
def _authored_requirement_source_clause(context: Mapping) -> str:
    """Keep the full original obligation in output provenance, not model prefill.

    Content discovery receives the concern-scoped text and source_records
    separately. Implementation source clauses must still carry the exact
    authored rows, or later code generators would receive only the short
    transport header and silently lose implementation intent.
    """
    statement = str(context["requirement"])
    if "source_records" not in context:
        return statement
    return (
        statement + "\nAuthoritative authored source_records: "
        + json.dumps(context["source_records"], ensure_ascii=False, sort_keys=True)
    )


def _content_entity_model_context(context: Mapping) -> dict:
    """Send source-owned content semantics, not the same entire request twice.

    The original source and unmodified design_context stay in the host ledger
    for relation planning and implementation provenance. Gameplay entity
    requests already carry their actual feature statement in "requirement";
    resource concerns carry full canonical authored "source_records". The
    nested duplicate "requested_prompt" can be much larger than one active
    llama.cpp context slot, even for a single independent source record.
    """
    scoped = dict(context)
    design = scoped.get("design_context")
    if isinstance(design, Mapping) and "requested_prompt" in design:
        scoped["design_context"] = {
            key: deepcopy(value)
            for key, value in design.items() if key != "requested_prompt"
        }
    return scoped


def _author_content_entity_records(records, context: dict) -> list[dict]:
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, completion_boundary_error,
    )

    minimum = context.get("minimum_entity_count", 0)
    if type(minimum) is not int or minimum < 0:
        raise SlotFillError("CONTENT_ENTITY_INVALID_MINIMUM")

    def visit(scoped: dict) -> list[dict]:
        try:
            return records("design/content_entity", scoped)
        except BaseException as exc:
            boundary = completion_boundary_error(exc)
            if boundary is None or boundary.kind != CONTEXT_PRESSURE:
                raise
            remaining = scoped.get("source_records")
            if not isinstance(remaining, list) or len(remaining) < 2:
                raise SlotFillError(
                    "CONTENT_ENTITY_CONTEXT_INDIVISIBLE: the exact model context "
                    "does not fit one authored source obligation; requires "
                    "source-scoped retrieval, not silent truncation"
                ) from exc
            middle = len(remaining) // 2
            base = {**scoped, "minimum_entity_count": 0}
            # Each original source row is passed to exactly one descendant.
            return [
                *visit({**base, "source_records": remaining[:middle]}),
                *visit({**base, "source_records": remaining[middle:]}),
            ]

    # No host-selected byte ceiling can declare a prompt unrepresentable. The
    # live model measures full chat-template tokens, including schema overhead.
    # The original context and every source record are immutable.
    raw = visit(dict(context))
    result: list[dict] = []
    admitted: set[tuple[str, str, str]] = set()
    for node in raw:
        identity = (
            str(node["entity_id"]), str(node["kind"]), str(node["role"])
        )
        if identity not in admitted:
            admitted.add(identity)
            result.append(node)
    if len(result) < minimum:
        raise SlotFillError(
            "CONTENT_ENTITY_MINIMUM_UNRESOLVED: all source partitions were "
            f"considered but only {len(result)} unique content owners were "
            f"authored; required={minimum}"
        )
    return result


def compile_content_graph(
    prompt,
    router,
    *,
    request_catalog=None,
    research=None,
    progress=None,
    checkpoint=None,
    mod_id: str | None = None,
):
    from .design_requirement_contract import _active_requirement_ledger

    if router is None:
        raise SlotFillError("CONTENT_GRAPH_UNRESOLVED: no router supplied")
    catalog = request_catalog or {}
    requirements = catalog.get("requirements")
    host_constraints = catalog.get("host_constraints", {})
    if not isinstance(host_constraints, Mapping):
        raise SlotFillError("CONTENT_HOST_CONSTRAINTS_INVALID")
    if requirements is None:
        requirements = list(_active_requirement_ledger(prompt))
    if request_catalog is not None and not requirements:
        raise SlotFillError(
            "CONTENT_REQUIREMENT_UNRESOLVED: explicit catalog has no requirements"
        )
    if not requirements:
        requirements = [
            {
                "requirement_id": "req_" + sha256(prompt.encode()).hexdigest()[:16],
                "statement": prompt,
            }
        ]
    # Fail on malformed catalog input before issuing any costly model calls.
    # Log the exact offending input (and both sides of a duplicate) to the
    # Colab/production failure log. No silent truncation or generic error only.
    def invalid_requirement(reason, index, row, *, first_index=None, first_row=None):
        details = {
            "reason": reason,
            "index": index,
            "requirement_id": row.get("requirement_id") if isinstance(row, Mapping) else None,
            "requirement": row,
        }
        if first_index is not None:
            details["first_index"] = first_index
            details["first_requirement"] = first_row
        print(
            "CONTENT_REQUIREMENT_DIAGNOSTIC: "
            + json.dumps(details, ensure_ascii=False, sort_keys=True, default=str),
            flush=True,
        )
        raise SlotFillError(
            f"CONTENT_REQUIREMENT_INVALID: reason={reason}, index={index}, "
            f"id={details['requirement_id']!r}"
            + (f", first_index={first_index}" if first_index is not None else "")
        )

    preflight_ids: dict[str, int] = {}
    for index, req in enumerate(requirements):
        if not isinstance(req, Mapping):
            invalid_requirement("not_a_mapping", index, req)
        rid = req.get("requirement_id")
        span = req.get("source_span") or {}
        if not isinstance(span, Mapping):
            invalid_requirement("invalid_source_span", index, req)
        statement = (
            req.get("statement") or req.get("semantic_statement")
            or req.get("authored_text") or span.get("text")
        )
        if not isinstance(rid, str) or not rid.strip():
            invalid_requirement("missing_id", index, req)
        if rid in preflight_ids:
            first_index = preflight_ids[rid]
            invalid_requirement(
                "duplicate_id", index, req,
                first_index=first_index, first_row=requirements[first_index],
            )
        if not isinstance(statement, str) or not statement.strip():
            invalid_requirement("missing_statement", index, req)
        preflight_ids[rid] = index

    entities, relations, decisions = {}, [], []
    requirement_ids = set()
    relation_keys = set()
    progress = progress if progress is not None else {}

    def save(binding, accepted):
        progress[binding] = accepted
        if checkpoint is not None:
            checkpoint(binding, accepted)

    from functools import partial
    relation_metadata = {}
    records = partial(collect_records, run_record_template, relation_metadata, router, progress, save)

    # First discover nodes for each requirement; then bind edges against the complete host graph.
    owned = []
    content_requirements = []
    research_facts = []
    for req in requirements:
        rid = req.get("requirement_id")
        span = req.get("source_span") or {}
        statement = (
            req.get("statement")
            or req.get("semantic_statement")
            or req.get("authored_text")
            or span.get("text")
        )
        if (
            not isinstance(rid, str)
            or not rid
            or rid in requirement_ids
            or not isinstance(statement, str)
            or not statement.strip()
        ):
            raise SlotFillError(
                "CONTENT_REQUIREMENT_INVALID: unique ID and authored statement required"
            )
        requirement_ids.add(rid)
        context = {"requirement_id": rid, "requirement": statement}
        if isinstance(req.get("design_context"), Mapping):
            context["design_context"] = deepcopy(req["design_context"])
        if "coverage_ref" in req:
            from .authored_content_contract import CONTENT_CONCERN_MINIMUM_ENTITY_COUNT
            from .content_design_contract import CONTENT_CONCERN_KINDS

            ref = req["coverage_ref"]
            concern = str(ref).removeprefix("resources_and_ui.")
            from .authored_content_contract import CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS

            if concern in CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS:
                raise SlotFillError(
                    f"CONTENT_HOST_CONSTRAINT_AS_REQUIREMENT: {rid}: {ref}"
                )
            expected_minimum = CONTENT_CONCERN_MINIMUM_ENTITY_COUNT.get(concern)
            if (
                ref != f"resources_and_ui.{concern}"
                or concern not in CONTENT_CONCERN_KINDS
                or expected_minimum is None
                or req.get("allowed_content_kinds") != list(CONTENT_CONCERN_KINDS[concern])
                or req.get("minimum_entity_count") != expected_minimum
                or not req.get("source_records")
            ):
                raise SlotFillError(f"CONTENT_REQUIREMENT_BINDING_INVALID: {rid}")
            context.update({
                "coverage_ref": ref,
                "allowed_content_kinds": list(CONTENT_CONCERN_KINDS[concern]),
                "minimum_entity_count": expected_minimum,
                "source_records": deepcopy(req["source_records"]),
            })
            content_requirements.append({
                "requirement_id": rid,
                "coverage_ref": ref,
                "source_records": deepcopy(req["source_records"]),
            })
        grounded = []
        requested_refs = req.get("evidence_refs", ())
        matched_refs = set()
        for evidence in (research or {}).get("evidence", ()):
            if not isinstance(evidence, Mapping):
                raise SlotFillError("CONTENT_RESEARCH_EVIDENCE_INVALID")
            ref = evidence.get("evidence_id") or evidence.get("source_ref")
            owner = evidence.get("parent_requirement") or evidence.get("requirement_id")
            if owner != rid and ref not in requested_refs:
                continue
            if not isinstance(ref, str) or not ref:
                raise SlotFillError("CONTENT_RESEARCH_SOURCE_REQUIRED")
            matched_refs.add(ref)
            for fact in records(
                "design/research_fact",
                {**context, "source_ref": ref, "evidence_shard": dict(evidence)},
            ):
                row = {
                    **fact,
                    "parent_requirement": rid,
                    "source_ref": ref,
                    "source_locator": evidence.get(
                        "source_locator", evidence.get("url", "")
                    ),
                }
                grounded.append(row)
                research_facts.append(row)
        if set(requested_refs) - matched_refs:
            raise SlotFillError(
                f"CONTENT_RESEARCH_SOURCE_MISSING: {set(requested_refs) - matched_refs}"
            )
        if grounded:
            context["research_facts"] = grounded

        # The complete entity ledger remains in host memory. Re-serializing
        # all prior entities into each new model call makes prompt size grow
        # with cumulative output and eventually defeats every source page.
        # Identity reuse and collision handling are host-owned below.
        entity_context = _content_entity_model_context(context)
        # Only the original feature's identity-discovery pass needs the
        # full definitions. Subsequent steps reuse the resulting catalogue.
        # Keep these exact rows separate from executable action obligations.
        if context.get("design_context", {}).get("source_section") == "request_scope":
            definition_rows = [
                {"concern": concern, "record": deepcopy(row)}
                for concern in ("registries", "data_resources")
                for row in host_constraints.get(concern, ())
                if isinstance(row, Mapping) and row.get("source_requirement_id") == rid
            ]
            if definition_rows:
                entity_context["design_context"]["owned_resource_definitions"] = definition_rows
        if host_constraints.get("content_identity_policy") == "material_and_runtime_separate_v1":
            from .content_design_contract import MATERIAL_DISCOVERY_KINDS
            allowed = entity_context.get("allowed_content_kinds", MATERIAL_DISCOVERY_KINDS)
            entity_context["allowed_content_kinds"] = [
                kind for kind in allowed if kind in MATERIAL_DISCOVERY_KINDS
            ]
        entity_context["existing_content_entities"] = [
            {key: node[key] for key in ("entity_id", "kind", "role")}
            for node in entities.values()
        ]
        nodes = _author_content_entity_records(records, entity_context)
        # The content catalogue declares concrete objects; it does not
        # implement every algorithm step. The executable planner owns actions.
        # Do not force an extra item-use/block-interaction when a source is
        # implemented by a server event or a GUI action instead.
        if len(nodes) < context.get("minimum_entity_count", 0):
            raise SlotFillError(f"CONTENT_REQUIREMENT_UNIMPLEMENTED: {rid}")
        # Entity discovery is optional; canonical resource/UI obligations
        # remain in _content_requirements even if this stage created no
        # primary content. Only a verified content fact or later executable
        # Typed PlanIR/platform backend may cover those obligations. Zero
        # new entities must not be mislabeled as fulfilled implementation.
        for node in nodes:
            if ("allowed_content_kinds" in entity_context
                    and node["kind"] not in entity_context["allowed_content_kinds"]):
                raise SlotFillError("CONTENT_ENTITY_KIND_OUTSIDE_DISCOVERY_CONTRACT: " + node["kind"])
            eid = _collision_safe_entity_id(node, rid, entities)
            if eid != node["entity_id"]:
                node = {**node, "entity_id": eid}
            prior = entities.get(eid)
            if prior is None:
                entities[eid] = {
                    **node, "requirement_refs": [], "source_clauses": [],
                    "implementation_obligations": [],
                }
            if node["role"] not in entities[eid]["implementation_obligations"]:
                entities[eid]["implementation_obligations"].append(node["role"])
            if rid not in entities[eid]["requirement_refs"]:
                entities[eid]["requirement_refs"].append(rid)
            clause = _authored_requirement_source_clause(context)
            if clause not in entities[eid]["source_clauses"]:
                entities[eid]["source_clauses"].append(clause)
        owned.append(context)

    # Inventory items do not provide a placed-instance receiver. Complete
    # the physical material catalogue from the exact native/clock source
    # obligations BEFORE assigning relations, properties and registry facts.
    # The block-only pass cannot invent a screen or an item as a substitute.
    for rid, physical in host_constraints.get("physical_instance_obligations", {}).items():
        original = next((ctx for ctx in owned if ctx["requirement_id"] == rid), None)
        if original is None:
            raise SlotFillError("CONTENT_PHYSICAL_SOURCE_OWNER_UNKNOWN: " + rid)
        candidates = [{"entity_id": node["entity_id"], "kind": node["kind"], "role": node["role"]}
                      for node in entities.values()]
        context = {
            "requirement_id": rid, "requirement": original["requirement"],
            "design_context": {"source_section": "physical_instance_lifetime",
                               "source_concern": "registered_block_owners",
                               "approved_occurrences": physical["occurrences"],
                               "source_records": physical["source_records"],
                               "policy": ("Identify the complete set of concrete custom placed block types "
                                          "needed to actually create, observe, grow/update, and remove the "
                                          "persisted instances. Reuse existing IDs for the same block. "
                                          "An inventory item alone is not a placed block. "
                                          "Do not register vanilla substrates as new mod blocks. "
                                          "If the actual source needs only native world objects, "
                                          "do not invent a custom object.")},
            "allowed_content_kinds": ["block"], "minimum_entity_count": 0,
            "existing_content_entities": candidates,
        }
        nodes = _author_content_entity_records(records, context)
        for node in nodes:
            if node["kind"] != "block":
                raise SlotFillError("CONTENT_PHYSICAL_NONBLOCK_OWNER: " + rid)
            eid = _collision_safe_entity_id(node, rid, entities)
            if eid not in entities:
                entities[eid] = {**node, "entity_id": eid, "requirement_refs": [],
                                 "source_clauses": [], "implementation_obligations": []}
            entry = entities[eid]
            if rid not in entry["requirement_refs"]:
                entry["requirement_refs"].append(rid)
            if node["role"] not in entry["implementation_obligations"]:
                entry["implementation_obligations"].append(node["role"])
            clause = _authored_requirement_source_clause(original)
            if clause not in entry["source_clauses"]:
                entry["source_clauses"].append(clause)

    runtime_conversions = {}
    resource_roles = {}
    from .material_source_ports import producer_records, bind_material_source_ports
    material_requirements = {ctx["requirement_id"]: ctx["requirement"] for ctx in owned}
    material_sources = producer_records(
        host_constraints.get("resource_execution_behaviors", ()), material_requirements)
    _materialize_authored_resource_definitions(
        entities,
        host_constraints,
        owned,
        router=router,
        progress=progress,
        checkpoint=save,
        runtime_conversions=runtime_conversions,
        resource_roles=resource_roles,
        material_sources=material_sources,
    )
    material_source_ports = bind_material_source_ports(
        router, entities, runtime_conversions, material_requirements, material_sources,
        progress=progress, checkpoint=save)
    # Preserve exact selected producer evidence for the existing relation
    # and property authoring backends, before their IDs are frozen.
    for entry in material_source_ports.values():
        if "witness" not in entry:
            continue
        context = next(ctx for ctx in owned if ctx["requirement_id"] == entry["producer_requirement"])
        records_for_owner = context.setdefault("source_records", [])
        record = entry["witness"]["record"]
        if record not in records_for_owner:
            records_for_owner.append(deepcopy(record))
    data_resource_rows = host_constraints.get("data_resources", ())
    resource_sources = {
        eid: deepcopy(data_resource_rows[node["source_resource_record_index"]])
        for eid, node in entities.items()
        if node.get("host_derived_resource_definition") is True
    }

    # Discover each ordered entity pair once, with all of its authored context.
    # Repeating the full pair graph for every concern multiplied model work and
    # made shared relations look like duplicate declarations.
    shared_contexts = []
    for context in owned:
        shared = context.get("design_context")
        if shared is not None and shared not in shared_contexts:
            shared_contexts.append(shared)
    source_owned_recipe_relations = [
        edge
        for node in entities.values()
        for edge in node.get("recipe_collection_links", ())
    ]
    relation_records = records("design/content_relation", {
        "relation_discovery_contract": "typed_endpoint_batch_v2",
        "requirement": prompt,
        "requirements": [
            {
                **{key: context[key] for key in ("requirement_id", "requirement")},
                **({"source_records": deepcopy(context["source_records"])}
                   if "source_records" in context else {}),
            }
            for context in owned
        ],
        "design_contexts": shared_contexts,
        # Keep provenance alongside shared contexts so relation selectors can
        # use only clauses owned by their endpoint entities.  Clauses without
        # entity owners remain global and must never disappear from a selector.
        "requirement_design_contexts": [
            {"requirement_id": context["requirement_id"],
             "design_context": context["design_context"]}
            for context in owned
            if "design_context" in context
        ],
        "entity_ids": list(entities),
        "entities": [
            {
                **{key: node[key] for key in (
                    "entity_id", "kind", "role", "implementation_obligations"
                )},
                "requirement_refs": list(dict.fromkeys(node["requirement_refs"])),
                **({"source_resource_record": resource_sources[node["entity_id"]]}
                   if node["entity_id"] in resource_sources else {}),
            }
            for node in entities.values()
        ],
        "source_owned_recipe_relations": source_owned_recipe_relations,
        "source_owned_recipe_ids": [node["entity_id"] for node in entities.values()
                                    if "recipe_collection_result" in node],
    })
    for edge in relation_records:
        if edge["source_id"] not in entities or edge["target_id"] not in entities:
            raise SlotFillError(f"CONTENT_RELATION_DANGLING: {edge}")
        key = (edge["relation_type"], edge["source_id"], edge["target_id"])
        if key in relation_keys:
            continue
        relation_keys.add(key)
        parents = list(dict.fromkeys(
            entities[edge["source_id"]]["requirement_refs"]
            + entities[edge["target_id"]]["requirement_refs"]
        ))
        proof = edge.get("relation_evidence") or edge.get("transfer_evidence")
        proof_owner = proof.get("requirement_id") if isinstance(proof, Mapping) else None
        if proof_owner and proof_owner not in requirement_ids:
            raise SlotFillError(f"CONTENT_RELATION_EVIDENCE_OWNER_UNKNOWN: {proof_owner}")
        if proof_owner and proof_owner not in parents:
            parents.append(proof_owner)
        relations.append({
            **edge, "parent_requirement": proof_owner or parents[0], "requirement_refs": parents,
        })

    for context in owned:
        allowed = [name.split("/")[-1] for name in ALL_DESIGN_SLOTS]
        decision_slots = set()
        for decision in records(
            "design/decision", {**context, "allowed_slots": allowed}
        ):
            if decision["slot_id"] not in allowed:
                raise SlotFillError(f"CONTENT_DECISION_UNKNOWN: {decision['slot_id']}")
            if decision["slot_id"] in decision_slots:
                raise SlotFillError(
                    f"CONTENT_DECISION_CONFLICT: {context['requirement_id']}.{decision['slot_id']}"
                )
            decision_slots.add(decision["slot_id"])
            decisions.append(
                {**decision, "parent_requirement": context["requirement_id"]}
            )

    entity_contexts = {}
    for eid, node in entities.items():
        related = [
            context for context in owned
            if context["requirement_id"] in node["requirement_refs"]
        ]
        design_contexts = []
        for context in related:
            design_context = context.get("design_context")
            if design_context is not None and design_context not in design_contexts:
                design_contexts.append(design_context)
        entity_contexts[eid] = {
            "entity": {
                key: node[key]
                for key in ("entity_id", "kind", "role", "implementation_obligations")
            },
            "requirements": [
                {
                    **{key: context[key] for key in ("requirement_id", "requirement")},
                    **({"source_records": deepcopy(context["source_records"])}
                       if "source_records" in context else {}),
                }
                for context in related
            ],
            "design_contexts": design_contexts,
            "relations": [
                edge
                for edge in relations
                if eid in (edge["source_id"], edge["target_id"])
            ],
            "design_decisions": [
                decision
                for decision in decisions
                if decision["parent_requirement"] in node["requirement_refs"]
            ],
            "research_facts": [
                fact
                for fact in research_facts
                if fact["parent_requirement"] in node["requirement_refs"]
            ],
            **({"source_resource_record": resource_sources[eid]} if eid in resource_sources else {}),
        }

    # Entity kind is already schema-bound to the authoritative host vocabulary.
    # Do not spend a model call asking it to repeat a deterministic kind->FactType map.
    capabilities = {}
    for eid, node in entities.items():
        try:
            capabilities[eid] = fact_type_for_content_kind(node["kind"])
        except ValueError as exc:
            raise SlotFillError(
                f"CONTENT_CAPABILITY_UNSUPPORTED: {eid}: {node.get('kind')!r}"
            ) from exc

    facts, modules, assets = [], [], []
    effective_mod_id = str(mod_id or "").strip() or (_sanitize_stem(prompt) + "_mod")
    properties_by_id = {}
    for eid, node in entities.items():
        context = entity_contexts[eid]
        fact_type = capabilities[eid]
        props = {}
        visual_properties = {
            "shape",
            "material",
            "main_color",
            "accent",
            "surface",
            "silhouette",
        }
        allowed_properties = {
            FactType.ITEM_EXISTS: visual_properties | {"display_name", "stack_limit"},
            FactType.BLOCK_EXISTS: visual_properties | {"display_name"},
            FactType.ENTITY_EXISTS: visual_properties
            | {
                "display_name",
                "category",
                "health",
                "speed",
                "tracking_range",
                "width",
                "height",
                "archetype",
                "behavior",
            },
            FactType.GUI_EXISTS: visual_properties
            | {"display_name", "screen_type", "slot_count"},
            FactType.NETWORK_PACKET: {"display_name", "packet_name", "channel", "direction"},
            FactType.BLOCK_ENTITY_EXISTS: {
                "display_name",
                "sync_type",
                "container_size",
            },
            FactType.DATA_COMPONENT: {
                "display_name",
                "component_name",
                "value_type",
                "codec",
            },
            FactType.WORLDGEN_FEATURE: {
                "display_name",
                "feature_type",
                "step",
                "biomes",
            },
            FactType.DIMENSION: {
                "display_name",
                "dimension_type",
                "ambient_light",
                "coordinate_scale",
            },
            FactType.BIOME: {"display_name", "temperature", "downfall", "precipitation"},
            FactType.STATUS_EFFECT: {"display_name", "category", "color", "beneficial"},
            FactType.SOUND_EVENT: {"display_name", "sound_id", "subtitle", "category"},
            FactType.PARTICLE_TYPE: {
                "display_name",
                "particle_name",
                "override_limiter",
            },
            FactType.ENTITY_LOOT: {"display_name", "loot_table_id", "type"},
            FactType.ADVANCEMENT: {"display_name", "parent", "frame_type"},
            FactType.EQUIPMENT_ARMOR: visual_properties
            | {"display_name", "slot", "defense", "toughness"},
            FactType.CUSTOM_ITEM_BEHAVIOR: {"display_name", "action", "cooldown"},
            FactType.CUSTOM_BLOCK_BEHAVIOR: {"display_name", "trigger", "interaction"},
            FactType.CRAFTING_RECIPE: {"count"},
            FactType.SMELTING_RECIPE: {"cooking_type", "experience", "cookingtime"},
            FactType.REGISTRY_TAG: set(),
        }[fact_type]
        required_properties = {
            FactType.ITEM_EXISTS: {"display_name", "main_color", "shape"},
            FactType.BLOCK_EXISTS: {"display_name", "main_color"},
            FactType.ENTITY_EXISTS: {
                "display_name", "category", "health", "speed", "tracking_range",
                "width", "height", "archetype", "behavior", "main_color",
            },
            FactType.GUI_EXISTS: {"display_name", "screen_type", "main_color"},
            FactType.NETWORK_PACKET: {"display_name", "packet_name", "channel", "direction"},
            FactType.BLOCK_ENTITY_EXISTS: {"display_name", "sync_type", "container_size"},
            FactType.DATA_COMPONENT: {"display_name", "component_name", "value_type", "codec"},
            FactType.WORLDGEN_FEATURE: {"display_name", "feature_type", "step", "biomes"},
            # Resolve optional environment numbers in the target-bound resource
            # schema, rather than forcing arbitrary string facts at design time.
            FactType.DIMENSION: {"display_name", "dimension_type"},
            FactType.BIOME: {"display_name", "temperature", "downfall", "precipitation"},
            FactType.STATUS_EFFECT: {"display_name", "category", "color", "beneficial"},
            FactType.SOUND_EVENT: {"display_name", "sound_id", "category"},
            FactType.PARTICLE_TYPE: {"display_name", "particle_name", "override_limiter"},
            FactType.ENTITY_LOOT: {"display_name", "loot_table_id", "type"},
            FactType.ADVANCEMENT: {"display_name", "frame_type"},
            FactType.EQUIPMENT_ARMOR: {"display_name", "slot", "defense", "toughness", "main_color"},
            FactType.CUSTOM_ITEM_BEHAVIOR: {"display_name", "action", "cooldown"},
            FactType.CUSTOM_BLOCK_BEHAVIOR: {"display_name", "trigger", "interaction"},
            FactType.CRAFTING_RECIPE: {"count"},
            FactType.SMELTING_RECIPE: {"cooking_type", "experience", "cookingtime"},
            FactType.REGISTRY_TAG: set(),
        }[fact_type]
        for prop in records(
            "design/content_property",
            {
                **context,
                "allowed_properties": sorted(allowed_properties),
                "required_properties": sorted(required_properties),
            },
        ):
            key, value = prop["property"], prop["value"]
            if key in props:
                raise SlotFillError(f"CONTENT_PROPERTY_DUPLICATE: {eid}.{key}")
            if key not in allowed_properties:
                raise SlotFillError(f"CONTENT_PROPERTY_UNSUPPORTED: {eid}.{key}")
            props[key] = value

        if fact_type == FactType.CRAFTING_RECIPE:
            recipe_edges = [
                edge
                for edge in relations
                if edge["source_id"] == eid
            ]
            key_edges = sorted(
                (
                    edge
                    for edge in recipe_edges
                    if edge["relation_type"].startswith("key_")
                ),
                key=lambda edge: edge["relation_type"],
            )
            if key_edges:
                props["recipe_kind"] = "shaped"
                symbols = [edge["relation_type"][-1] for edge in key_edges]
                packed = "".join(symbols)
                props["pattern"] = [
                    packed[index:index + 3].ljust(3)
                    for index in range(0, len(packed), 3)
                ]
            else:
                props["recipe_kind"] = "shapeless"

        if fact_type == FactType.REGISTRY_TAG:
            member_edges = [
                edge
                for edge in relations
                if edge["source_id"] == eid and edge["relation_type"] == "contains"
            ]
            member_types = {
                capabilities.get(edge["target_id"])
                for edge in member_edges
            }
            inverse_registry_kinds = {
                target_type: registry_kind
                for registry_kind, target_type
                in REGISTRY_TAG_KIND_TO_TARGET_FACT_TYPE.items()
            }
            if (
                not member_edges
                or len(member_types) != 1
                or next(iter(member_types)) not in inverse_registry_kinds
            ):
                raise SlotFillError(f"CONTENT_TAG_MEMBERS_INVALID: {eid}")
            props["registry_kind"] = inverse_registry_kinds[next(iter(member_types))]

        if fact_type == FactType.ENTITY_EXISTS:
            behavior_value = str(props.get("behavior", "")).strip().lower()
            if behavior_value in {"hostile_melee", "neutral_melee"} and "attack_damage" not in props:
                combat_rows = records(
                    "design/content_property",
                    {
                        **context,
                        "allowed_properties": ["attack_damage"],
                        "required_properties": ["attack_damage"],
                    },
                )
                if len(combat_rows) != 1 or combat_rows[0]["property"] != "attack_damage":
                    raise SlotFillError(f"CONTENT_PROPERTY_UNRESOLVED: {eid}.attack_damage")
                props["attack_damage"] = combat_rows[0]["value"]

        if fact_type in {
            FactType.CRAFTING_RECIPE,
            FactType.SMELTING_RECIPE,
            FactType.REGISTRY_TAG,
        }:
            properties_by_id[eid] = props
            continue
        if "display_name" not in props:
            raise SlotFillError(f"CONTENT_PROPERTY_UNRESOLVED: {eid}.display_name")
        if fact_type == FactType.ENTITY_EXISTS:
            required_entity_properties = {
                "category",
                "health",
                "speed",
                "tracking_range",
                "width",
                "height",
                "archetype",
                "behavior",
                "main_color",
            }
            missing_entity_properties = sorted(required_entity_properties - set(props))
            if missing_entity_properties:
                raise SlotFillError(
                    f"CONTENT_PROPERTY_UNRESOLVED: {eid} missing {missing_entity_properties}"
                )
            for numeric_key in (
                "health",
                "speed",
                "tracking_range",
                "width",
                "height",
            ):
                try:
                    numeric_value = float(props[numeric_key])
                except (TypeError, ValueError) as exc:
                    raise SlotFillError(
                        f"CONTENT_PROPERTY_INVALID: {eid}.{numeric_key}"
                    ) from exc
                if numeric_value <= 0:
                    raise SlotFillError(
                        f"CONTENT_PROPERTY_INVALID: {eid}.{numeric_key}"
                    )
            if "attack_damage" in props:
                try:
                    attack_damage = float(props["attack_damage"])
                except (TypeError, ValueError) as exc:
                    raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.attack_damage") from exc
                if attack_damage < 0 or (
                    props["behavior"].strip().lower() in {"hostile_melee", "neutral_melee"}
                    and attack_damage <= 0
                ):
                    raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.attack_damage")
            elif props["behavior"].strip().lower() in {"hostile_melee", "neutral_melee"}:
                raise SlotFillError(f"CONTENT_PROPERTY_UNRESOLVED: {eid}.attack_damage")

            if props["category"].strip().lower() not in {
                "monster",
                "creature",
                "ambient",
                "water_creature",
                "misc",
            }:
                raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.category")
            if props["archetype"].strip().lower() not in {
                "biped",
                "quadruped",
                "flying",
                "serpentine",
                "construct",
            }:
                raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.archetype")
            if props["behavior"].strip().lower() not in {
                "hostile_melee",
                "neutral_melee",
                "passive",
                "npc",
            }:
                raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.behavior")
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", props["main_color"].strip()):
                raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.main_color")
        properties_by_id[eid] = props
        facts.append(
            ImplementationFact(
                fact_id=f"{eid}.exists",
                fact_type=fact_type,
                subject=eid,
                provenance=FactProvenance.DESIGN,
                parent_requirement=node["requirement_refs"][0],
                source_clause=node["source_clauses"][0],
                display_name=props["display_name"],
            )
        )
        # An item/block interaction fragment needs a real registered owner
        # with the SAME subject. An interaction fact alone is only a dangling
        # Java fragment, not an interactable Minecraft item or block.
        if fact_type in {
            FactType.CUSTOM_ITEM_BEHAVIOR, FactType.CUSTOM_BLOCK_BEHAVIOR,
        }:
            base_fact_type = (
                FactType.ITEM_EXISTS
                if fact_type == FactType.CUSTOM_ITEM_BEHAVIOR
                else FactType.BLOCK_EXISTS
            )
            facts.append(ImplementationFact(
                fact_id=f"{eid}.interaction_owner",
                fact_type=base_fact_type,
                subject=eid,
                provenance=FactProvenance.DESIGN,
                parent_requirement=node["requirement_refs"][0],
                source_clause=node["source_clauses"][0],
                display_name=props["display_name"],
            ))
        kind = CONTENT_FACT_TO_PRODUCTION_KIND[fact_type]
        config = {
            "name": props["display_name"],
            "requirement_refs": node["requirement_refs"],
            "implementation_obligations": list(node["implementation_obligations"]),
            "reason": node["role"],
        }
        if kind == "integration":
            config["integration_type"] = "artifact_graph_owned"
        for prop_key, prop_val in props.items():
            if prop_key not in visual_properties and prop_key not in {
                "display_name",
                "stack_limit",
            }:
                config[prop_key] = prop_val
        if fact_type == FactType.ENTITY_EXISTS:
            config.update(
                {
                    "max_health": float(props["health"]),
                    "attack_damage": float(props.get("attack_damage", "0")),
                    "movement_speed": float(props["speed"]),
                    "follow_range": float(props["tracking_range"]),
                    "entity_width": float(props["width"]),
                    "entity_height": float(props["height"]),
                    "archetype": props["archetype"].strip().lower(),
                    "behavior": props["behavior"].strip().lower(),
                    "spawn_group": props["category"].strip().lower(),
                    "main_color": props["main_color"].strip(),
                }
            )
        if "stack_limit" in props:
            raw = props["stack_limit"]
            if kind != "item" or not raw.isdecimal() or not 1 <= int(raw) <= 64:
                raise SlotFillError(f"CONTENT_PROPERTY_INVALID: {eid}.stack_limit")
            config["stack_limit"] = int(raw)
            facts.append(
                ImplementationFact(
                    fact_id=f"{eid}.stack",
                    fact_type=FactType.ITEM_STACK_LIMIT,
                    subject=eid,
                    value=int(raw),
                    provenance=FactProvenance.DESIGN,
                    parent_requirement=node["requirement_refs"][0],
                    source_clause=node["source_clauses"][0],
                )
            )
        visual = {k: v for k, v in props.items() if k in visual_properties}
        visual_spec = {
            "role": str(props.get("display_name") or eid),
            "silhouette": str(visual.get("silhouette") or visual.get("shape") or ""),
            "materials": [visual["material"]] if visual.get("material") else [],
            "motifs": [visual["surface"]] if visual.get("surface") else [],
            "palette": {
                key: visual[source]
                for key, source in (("primary", "main_color"), ("accent", "accent"))
                if visual.get(source)
            },
        }

        # GUI sprites and fixed-UV entity textures are structurally bound assets:
        # geometry/layout, protected regions/UV schema, and the exact consumer
        # binding must be owned by HOST. This semantic content pass does not have
        # that authority, so preserve the visual intent on the module and defer
        # the texture request until a concrete host binding exists.
        if visual and kind in {"gui", "entity", "boss", "npc"}:
            config["visual_spec"] = visual_spec

        modules.append(ProductionModule(eid, kind, config))
        # Retired: no AI image/texture asset request is authored here.
        # Keep gameplay modules and semantic visual hints, but never create a
        # FLUX task or standalone resource pack from them.

    _lower_content_relations(modules, facts, relations, capabilities)

    for eid, fact_type in capabilities.items():
        if fact_type not in {
            FactType.CRAFTING_RECIPE,
            FactType.SMELTING_RECIPE,
            FactType.REGISTRY_TAG,
        }:
            continue
        props = properties_by_id[eid]
        edges = [edge for edge in relations if edge["source_id"] == eid]
        node = entities[eid]
        if fact_type == FactType.REGISTRY_TAG:
            registry_kind = props.get("registry_kind")
            expected = REGISTRY_TAG_KIND_TO_TARGET_FACT_TYPE.get(registry_kind)
            if expected is None or any(
                edge["relation_type"] != "contains"
                or capabilities[edge["target_id"]] != expected
                for edge in edges
            ):
                raise SlotFillError(f"CONTENT_TAG_MEMBERS_INVALID: {eid}")
            value = {
                "registry_kind": registry_kind,
                "members": [edge["target_id"] for edge in edges],
            }
            kind = CONTENT_FACT_TO_PRODUCTION_KIND[fact_type]
        else:
            if any(
                capabilities[edge["target_id"]] not in {FactType.ITEM_EXISTS, FactType.BLOCK_EXISTS}
                for edge in edges
            ):
                raise SlotFillError(f"CONTENT_RECIPE_ITEM_REQUIRED: {eid}")
            outputs = [
                edge["target_id"]
                for edge in edges
                if edge["relation_type"] == "produces"
            ]
            if "recipe_collection_result" in node:
                # Local endpoints have graph edges; external vanilla Item IDs
                # are already registry references and have no mod-owned node.
                outputs = [node["recipe_collection_result"]]
            if len(outputs) != 1:
                raise SlotFillError(f"CONTENT_RECIPE_RESULT_REQUIRED: {eid}")
            inputs = [
                edge["target_id"]
                for edge in edges
                if edge["relation_type"] == "consumes"
            ]
            if "recipe_collection_ingredients" in node:
                inputs = list(node["recipe_collection_ingredients"])
            try:
                if fact_type == FactType.SMELTING_RECIPE:
                    if len(inputs) != 1 or any(
                        edge["relation_type"] not in {"consumes", "produces"}
                        for edge in edges
                    ):
                        raise ValueError("one ingredient required")
                    value = {
                        "cooking_type": props["cooking_type"],
                        "ingredient": inputs[0],
                        "result_id": outputs[0],
                        "experience": float(props["experience"]),
                        "cookingtime": int(props["cookingtime"]),
                    }
                else:
                    mode = props["recipe_kind"]
                    value = {
                        "kind": mode,
                        "result_id": outputs[0],
                        "count": int(props["count"]),
                    }
                    if mode == "shapeless":
                        if any(
                            edge["relation_type"] not in {"consumes", "produces"}
                            for edge in edges
                        ):
                            raise ValueError("unsupported recipe relation")
                        ingredients = node.get("recipe_collection_ingredients", inputs)
                        # Local edges are an ownership projection, not a
                        # second independent recipe specification.
                        value["ingredients"] = list(ingredients)
                    elif mode == "shaped":
                        if any(
                            edge["relation_type"] != "produces"
                            and not (
                                edge["relation_type"].startswith("key_")
                                and len(edge["relation_type"]) == 5
                            )
                            for edge in edges
                        ):
                            raise ValueError("shaped recipe needs key_X relations")
                        pattern = props.get("pattern")
                        if (
                            not isinstance(pattern, list)
                            or not 1 <= len(pattern) <= 3
                            or any(
                                not isinstance(row, str) or len(row) != 3
                                for row in pattern
                            )
                        ):
                            raise ValueError("host-shaped pattern required")
                        value["pattern"] = list(pattern)
                        bindings = [
                            edge
                            for edge in edges
                            if edge["relation_type"].startswith("key_")
                        ]
                        if len({edge["relation_type"] for edge in bindings}) != len(
                            bindings
                        ):
                            raise ValueError("conflicting pattern key")
                        value["key"] = {
                            edge["relation_type"][-1]: edge["target_id"]
                            for edge in bindings
                        }
                    else:
                        raise ValueError("unsupported recipe kind")
            except (KeyError, ValueError) as exc:
                raise SlotFillError(f"CONTENT_RECIPE_UNRESOLVED: {eid}: {exc}") from exc
            kind = CONTENT_FACT_TO_PRODUCTION_KIND[fact_type]
        from .resource_fact_inputs import resource_inputs

        fact = ImplementationFact(
            fact_id=f"{eid}.resource",
            fact_type=fact_type,
            subject=eid,
            value=value,
            provenance=FactProvenance.DESIGN,
            parent_requirement=node["requirement_refs"][0],
            source_clause=data_resource_source_json(resource_sources[eid]),
        )
        _, normalized_resource_inputs = resource_inputs(fact, effective_mod_id)
        facts.append(fact)
        modules.append(
            ProductionModule(
                eid,
                kind,
                _native_resource_module_config(
                    fact_type,
                    normalized_resource_inputs,
                    node,
                ),
            )
        )

    # Enforce the contract at the graph boundary as well as at each relation
    # lowering site. This makes future relation kinds fail safe: semantic edges
    # can never silently become production scheduling edges.
    modules = list(_strip_semantic_content_build_dependencies(modules, facts))

    by_slot = {}
    for decision in decisions:
        by_slot.setdefault(decision["slot_id"], []).append(decision["value"])
    request_requirements = [deepcopy(req) for req in requirements
                            if req.get("design_context", {}).get("source_section") == "request_scope"]
    content_bound_refs = {ref for node in entities.values() for ref in node["requirement_refs"]}
    design = {
        "title": prompt,
        "pitch": prompt,
        "core_loop": by_slot.get("core_loop", []),
        "progression": [
            d["value"]
            for d in decisions
            if d["slot_id"] in {"first_goal", "progression_condition", "reward"}
        ],
        "combat": {},
        "mod_context": {"prompt": prompt},
        "modules": modules,
        "assets": assets,
        "acceptance_tests": [
            role for node in entities.values()
            for role in node["implementation_obligations"]
        ],
        "_design_slots": by_slot,
        "_design_decisions": decisions,
        "_implementation_facts": facts,
        "_content_domains": sorted({m.kind for m in modules}),
        "_content_entities": list(entities.values()),
        "_runtime_item_conversions": runtime_conversions,
        "_material_resource_roles": resource_roles,
        "_material_source_ports": material_source_ports,
        **({"_request_requirements": request_requirements,
            "_residual_request_features": [req for req in request_requirements
                                           if req["requirement_id"] not in content_bound_refs]}
           if request_requirements else {}),
        **({"_content_requirements": content_requirements} if content_requirements else {}),
        "_content_relations": relations,
        **relation_metadata,
        "_research_facts": research_facts,
        "_mod_id": effective_mod_id,
    }
    from .content_relation_adjudication import AUDIT_VERSION, RESOURCE_KINDS, audit_identity
    if all(entities[e["source_id"]]["kind"] in RESOURCE_KINDS
           or e.get("relation_evidence", {}).get("contract") == AUDIT_VERSION
           for e in relations):
        design["_relation_audit"] = audit_identity(design)
    from .runtime_material_contract import stamp_authored_material_graph
    stamp_authored_material_graph(design)
    return design
