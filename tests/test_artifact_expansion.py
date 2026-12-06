from __future__ import annotations

import pytest

from minecraft_mod_ai.artifact_expansion import (
    ArtifactExpansionError,
    expand_facts_to_jobs as _expand_facts_to_jobs,
    validate_expansion_catalog,
)
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.prompt_fact_types import FactType, PromptFact


def expand_facts_to_jobs(*args, **kwargs):
    # Exercise lowering against a real, reviewed HOST binding, not an
    # invented versionless template admission. The production guard stays on.
    kwargs.setdefault("version_context", host_target("auto").version_context)
    return _expand_facts_to_jobs(*args, **kwargs)


def test_expansion_refuses_missing_resolved_version_context():
    with pytest.raises(ArtifactExpansionError, match="RESOLVED_VERSION_CONTEXT_REQUIRED"):
        _expand_facts_to_jobs(
            [PromptFact(fact_id="item", fact_type=FactType.ITEM_EXISTS, subject="item")],
            mod_id="space", package_name="com.foo.space",
        )


def test_expansion_catalog_contains_only_executable_tested_leaves():
    validate_expansion_catalog()


def test_expand_item_and_explicit_stack_limit_without_defaults():
    facts = [
        PromptFact(
            fact_id="fact_001",
            fact_type=FactType.ITEM_EXISTS,
            subject="raw_lunite",
            source_clause="raw lunite item exists",
        ),
        PromptFact(
            fact_id="fact_002",
            fact_type=FactType.ITEM_STACK_LIMIT,
            subject="raw_lunite",
            value=16,
            source_clause="stack limit is 16",
        ),
    ]

    jobs = expand_facts_to_jobs(facts, mod_id="space", package_name="com.foo.space")

    assert len(jobs) == 7
    template_ids = [j.template_id for j in jobs]
    assert "fabric/item/key_identifier" in template_ids
    assert "fabric/item/register_keyed" in template_ids
    assert "minecraft/resource/item/client_item" in template_ids
    assert "minecraft/resource/item/model_generated" in template_ids
    assert "fabric/item/lang_en" in template_ids
    assert "fabric/item/initializer" in template_ids
    assert "fabric/item/settings_max_stack" in template_ids

    key_job = next(j for j in jobs if j.template_id == "fabric/item/key_identifier")
    assert key_job.target_path == "src/main/java/com/foo/space/registry/ModItemIds.java"

    register_job = next(j for j in jobs if j.template_id == "fabric/item/register_keyed")
    assert register_job.target_path == "src/main/java/com/foo/space/registry/ModItems.java"
    assert register_job.produces == (
        "raw_lunite.registry_id",
        "raw_lunite.java_symbol",
    )

    model_job = next(j for j in jobs if j.template_id == "minecraft/resource/item/model_generated")
    assert model_job.requires == ("raw_lunite.registry_id",)

    stack_job = next(j for j in jobs if j.template_id == "fabric/item/settings_max_stack")
    assert stack_job.requires == ("raw_lunite.java_symbol",)
    assert stack_job.deterministic_inputs["stack_limit"] == 16


def test_expand_facts_for_block_and_drop():
    facts = [
        PromptFact(
            fact_id="fact_001",
            fact_type=FactType.BLOCK_EXISTS,
            subject="lunite_ore",
            source_clause="lunite ore block exists",
        ),
        PromptFact(
            fact_id="item",
            fact_type=FactType.ITEM_EXISTS,
            subject="raw_lunite",
            source_clause="raw lunite is a registered local item",
        ),
        PromptFact(
            fact_id="fact_002",
            fact_type=FactType.BLOCK_DROP,
            subject="lunite_ore",
            object="raw_lunite",
            source_clause="drops raw lunite",
        ),
    ]

    jobs = expand_facts_to_jobs(facts, mod_id="space", package_name="com.foo.space")

    template_ids = [j.template_id for j in jobs]
    assert "fabric/block/key" in template_ids
    assert "fabric/block/register_basic" in template_ids
    assert "minecraft/resource/block/blockstate_simple" in template_ids
    assert "minecraft/resource/block/model_cube_all" in template_ids
    assert "fabric/block/lang_en" in template_ids
    assert "fabric/block/initializer" in template_ids
    assert "fabric/loot/block_drop" in template_ids


def test_missing_numeric_fact_is_not_replaced_by_magic_default():
    with pytest.raises(ArtifactExpansionError, match="ARTIFACT_FACT_VALUE_REQUIRED"):
        expand_facts_to_jobs(
            [
                PromptFact(
                    fact_id="fact_001",
                    fact_type=FactType.ITEM_STACK_LIMIT,
                    subject="raw_lunite",
                    value=None,
                    source_clause="make a special stack size",
                )
            ],
            mod_id="space",
            package_name="com.foo.space",
        )


def test_unimplemented_fact_fails_closed_instead_of_referencing_missing_template():
    with pytest.raises(ArtifactExpansionError, match="ARTIFACT_FACT_UNSUPPORTED"):
        expand_facts_to_jobs(
            [
                PromptFact(
                    fact_id="fact_001",
                    fact_type=FactType.ITEM_DURABILITY,
                    subject="raw_lunite",
                    value=100,
                    source_clause="durability is 100",
                )
            ],
            mod_id="space",
            package_name="com.foo.space",
        )


def test_invalid_registry_subject_is_rejected_before_render():
    with pytest.raises(ArtifactExpansionError, match="ARTIFACT_SUBJECT_INVALID"):
        expand_facts_to_jobs(
            [
                PromptFact(
                    fact_id="fact_001",
                    fact_type=FactType.ITEM_EXISTS,
                    subject="Raw Lunite",
                )
            ],
            mod_id="space",
            package_name="com.foo.space",
        )


def test_catalog_drives_targets_dependencies_and_scoped_ports(monkeypatch):
    import minecraft_mod_ai.artifact_expansion as expansion
    original = expansion.load_template

    def load(identifier):
        template = original(identifier)
        if identifier == "minecraft/resource/item/model_generated":
            template["target"]["file"] = "src/main/resources/assets/{{mod_id}}/models/item/custom_{{subject}}.json"
            template["dependencies"] = ["{{subject}}.java_symbol"]
            template["produces"][0]["binding"] = "{{subject}}.custom_model"
        return template

    monkeypatch.setattr(expansion, "load_template", load)
    # A rewritten catalog template has a different digest; the immutable HOST
    # admission MUST reject it rather than silently yielding a new target or port.
    from minecraft_mod_ai.resolved_version_context import VersionContextError

    with pytest.raises(VersionContextError, match="HOST_TEMPLATE_NOT_ADMITTED"):
        expand_facts_to_jobs(
            [PromptFact(fact_id="one", fact_type=FactType.ITEM_EXISTS, subject="widget")],
            mod_id="sample", package_name="org.sample",
        )


def test_block_drop_cannot_invent_a_drop_target():
    with pytest.raises(ArtifactExpansionError, match="ARTIFACT_DROP_TARGET_REQUIRED"):
        expand_facts_to_jobs(
            [PromptFact(fact_id="drop", fact_type=FactType.BLOCK_DROP, subject="ore")],
            mod_id="sample", package_name="org.sample",
        )


@pytest.mark.parametrize("owner_type, drop_type, template_id, table_type, directory", [
    (FactType.BLOCK_EXISTS, FactType.BLOCK_DROP,
     "fabric/loot/block_drop", "minecraft:block", "blocks"),
    (FactType.ENTITY_EXISTS, FactType.ENTITY_LOOT,
     "fabric/loot/entity_drop", "minecraft:entity", "entities"),
])
def test_multi_loot_one_owner_job_all_item_ports_and_independent_pools(
        owner_type, drop_type, template_id, table_type, directory):
    import json
    from minecraft_mod_ai.task_template_catalog import load_template
    from minecraft_mod_ai.implementation_template_renderer import render_template
    from minecraft_mod_ai.artifact_template_runner import _validate_loot_target_ports
    from minecraft_mod_ai.artifact_ports import PortRegistry, PortKind

    targets = [f"reward_{i}" for i in range(9)]
    facts = [PromptFact("owner", owner_type, "owner")]
    facts.extend(PromptFact(f"item_{item}", FactType.ITEM_EXISTS, item)
                 for item in targets)
    facts.extend(PromptFact(f"drop_{item}", drop_type, "owner", object=item)
                 for item in reversed(targets))
    # Equivalent repeat evidence must not create a duplicate pool or file.
    facts.append(PromptFact("repeat", drop_type, "owner", object=targets[0]))
    version = host_target("auto").version_context
    jobs = expand_facts_to_jobs(facts, mod_id="space", package_name="com.foo.space",
                               version_context=version)
    loot = [job for job in jobs if job.template_id == template_id]
    assert len(loot) == 1
    job = loot[0]
    assert job.target_path.endswith(f"/{directory}/owner.json")
    assert job.deterministic_inputs["drop_items"] == sorted(targets)
    assert len(job.produces) == 1
    assert {f"{item}.registry_id" for item in targets} <= set(job.requires)
    ports = {port["name"]: port for port in job.required_ports}
    for item in targets:
        assert ports[f"{item}.registry_id"]["target_type"] == "Item"

    template = load_template(template_id)
    rendered = render_template(template, job.deterministic_inputs)
    table = json.loads(rendered)
    assert table["type"] == table_type
    assert len(table["pools"]) == len(targets)
    assert all(pool["rolls"] == 1 and len(pool["entries"]) == 1
               for pool in table["pools"])
    assert {pool["entries"][0]["name"] for pool in table["pools"]} == {
        f"space:{item}" for item in targets
    }
    if owner_type == FactType.BLOCK_EXISTS:
        assert all(pool["conditions"] == [{"condition": "minecraft:survives_explosion"}]
                   for pool in table["pools"])
    else:
        assert all("conditions" not in pool for pool in table["pools"])
    version.validate_artifact(template, rendered)

    registry = PortRegistry()
    for item in targets[:-1]:
        registry.register(f"{item}.registry_id", f"space:{item}", PortKind.REGISTRY_ID, "Item")
    with pytest.raises(ValueError, match="PORT_MISSING"):
        _validate_loot_target_ports(job, job.deterministic_inputs, registry)
    registry.register(f"{targets[-1]}.registry_id", f"space:{targets[-1]}",
                      PortKind.REGISTRY_ID, "Item")
    _validate_loot_target_ports(job, job.deterministic_inputs, registry)
    # Reordered source facts produce the same table and dependency list.
    reordered = expand_facts_to_jobs(list(reversed(facts)), mod_id="space",
                                    package_name="com.foo.space", version_context=version)
    other = next(j for j in reordered if j.template_id == template_id)
    assert other.to_dict() == job.to_dict()


def test_all_drop_targets_are_validated_before_grouping():
    facts = [
        PromptFact("owner", FactType.BLOCK_EXISTS, "ore"),
        PromptFact("valid", FactType.ITEM_EXISTS, "gem"),
        PromptFact("good_drop", FactType.BLOCK_DROP, "ore", object="gem"),
        PromptFact("bad_drop", FactType.BLOCK_DROP, "ore", object="missing"),
    ]
    with pytest.raises(ArtifactExpansionError, match="ARTIFACT_DROP_TARGET_UNREGISTERED"):
        expand_facts_to_jobs(facts, mod_id="space", package_name="com.foo.space")


def test_grouped_loot_render_rejects_duplicate_and_unbound_targets():
    from minecraft_mod_ai.task_template_catalog import load_template
    from minecraft_mod_ai.implementation_template_renderer import render_template, TemplateRenderError
    template = load_template("fabric/loot/block_drop")
    values = dict(template["fixture"]["input"])
    for bad in ([values["drop_item"], values["drop_item"]], ["foreign:item"], []):
        with pytest.raises(TemplateRenderError, match="RENDER_LOOT_ITEMS_INVALID"):
            render_template(template, {**values, "drop_items": bad})
    # A single grouped entry is byte-identical to the existing admitted mold.
    assert render_template(template, values) == render_template(
        template, {**values, "drop_items": [values["drop_item"]]}
    )
