"""No FLUX / standalone resource-pack branch is reachable from new M.M.M plans."""
from pathlib import Path
import json
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.capability_plugins import buildable_plugin_ids
from minecraft_mod_ai.complete_spec import AssetRequest, SpecValidationError
from minecraft_mod_ai.extended_content_generator import _block_resources, _item_resources
from minecraft_mod_ai.resource_asset_production import attach_generation_plan
from minecraft_mod_ai.visual_generation_policy import (
    AI_TEXTURE_GENERATION_ENABLED,
    STANDALONE_RESOURCE_PACK_GENERATION_ENABLED,
    reject_generated_assets,
)


def test_no_image_backend_or_standalone_resourcepack_capability():
    assert not AI_TEXTURE_GENERATION_ENABLED
    assert not STANDALONE_RESOURCE_PACK_GENERATION_ENABLED
    assert "asset-generation" not in buildable_plugin_ids()
    with pytest.raises(ValueError, match="AI_TEXTURE_GENERATION_REMOVED"):
        reject_generated_assets([object()])


def test_saved_standalone_resource_pack_is_rejected():
    row = AssetRequest(
        asset_id="pack_texture", kind="item", visual_description="iron ore icon",
        render_kind="item.generated", subject_id="ore",
        container="resource_pack",
    )
    with pytest.raises(SpecValidationError, match="STANDALONE_RESOURCE_PACK_GENERATION_REMOVED"):
        row.validate()


def test_image_plan_never_initializes_router_or_flux():
    proposal = SimpleNamespace(assets=[object()])
    with pytest.raises(ValueError, match="AI_TEXTURE_GENERATION_REMOVED"):
        attach_generation_plan(None, proposal)


def test_direct_asset_generation_function_was_deleted():
    from minecraft_mod_ai import mcp_tools, resource_asset_production
    from minecraft_mod_ai.structural_routing_contract import (
        CANONICAL_ARTIFACT_KINDS, FLAG_TO_ARTIFACT,
    )
    import ast

    assert not hasattr(resource_asset_production, "generate_assets")
    assert not hasattr(mcp_tools, "_minecraft_texture")
    assert not hasattr(mcp_tools.MMMToolService, "generate_assets")
    # The MCP servers depend on a separately installed transport library.
    # AST inspection proves their endpoints are absent without installing or
    # invoking a server (which could accidentally expose removed tools).
    root = Path(mcp_tools.__file__).resolve().parent
    for file in ("mcp_server.py", "mod_generation_mcp_server.py"):
        source = (root / file).read_text(encoding="utf-8")
        symbols = {
            item.name for item in ast.walk(ast.parse(source))
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert "generate_assets" not in symbols
        assert '"generate_assets"' not in source
        assert "'generate_assets'" not in source
    assert "texture" not in CANONICAL_ARTIFACT_KINDS
    assert "texture" not in FLAG_TO_ARTIFACT


def test_extended_content_model_json_uses_vanilla_texture_fallbacks():
    item = _item_resources("modid", "special_sword", "weapon", {})
    item_model = json.loads(item["src/main/resources/assets/modid/models/item/special_sword.json"])
    assert item_model["textures"]["layer0"] == "minecraft:item/iron_sword"
    block = _block_resources("modid", "new_ore", "block", {})
    block_model = json.loads(block["src/main/resources/assets/modid/models/block/new_ore.json"])
    assert block_model["textures"]["all"] == "minecraft:block/stone"
    crop = _block_resources("modid", "example_crop", "crop", {})
    crop_model = json.loads(crop["src/main/resources/assets/modid/models/block/example_crop_stage0.json"])
    assert crop_model["textures"]["crop"] == "minecraft:block/wheat_stage0"


def test_colab_installer_does_not_request_image_stack():
    from minecraft_mod_ai import visual_generation_policy as visual
    root = Path(visual.__file__).resolve().parents[1]
    config = (root / "requirements-colab.txt").read_text(encoding="utf-8")
    assert ",image" not in config
    installer = (root / "tools/colab_runtime_setup.py").read_text(encoding="utf-8")
    assert '.[ui,local-model,rag,image' not in installer
    assert 'from diffusers import Flux2KleinPipeline' not in installer


def test_default_proposal_constructor_never_derives_image_requests():
    import inspect
    from minecraft_mod_ai.complete_spec import complete_proposal_from_parts
    source = inspect.getsource(complete_proposal_from_parts)
    assert "derive_module_asset_specs(" not in source
    assert "reject_generated_assets(assets)" in source


def test_no_custom_texture_leaf_and_no_generated_model_png_reference():
    from minecraft_mod_ai.task_template_catalog import load_template
    from minecraft_mod_ai.minecraft_template_steps import responsibility_ids_for_artifact
    from minecraft_mod_ai.structural_routing_contract import validate_artifact_kinds

    assert all(
        "texture" not in leaf
        for kind in ("item", "block")
        for leaf in responsibility_ids_for_artifact(kind)
    )
    with pytest.raises(ValueError, match="unknown canonical artifact"):
        validate_artifact_kinds(("texture",))
    item = load_template("minecraft/resource/item/model_generated")
    assert item["render"]["body"]["textures"]["layer0"] == "minecraft:item/iron_ingot"
    block = load_template("minecraft/resource/block/model_cube_all")
    assert block["render"]["body"]["textures"]["all"] == "minecraft:block/stone"


def test_published_host_context_contains_no_executable_texture_leaves():
    from minecraft_mod_ai.host_version_catalog import host_target

    target = host_target("26.2")
    bindings = target.version_context.facts["leaf_bindings"]
    retired = (
        "minecraft/item/texture", "minecraft/block/texture",
        "minecraft/texture/",
    )
    assert not any(
        name in {"minecraft/item/texture", "minecraft/block/texture"}
        or name.startswith("minecraft/texture/")
        for name in bindings
    )


def test_published_vanilla_visual_migration_rejects_unknown_implementation_hash():
    """Template and leaf implementation fingerprints must migrate together."""
    from minecraft_mod_ai.host_version_catalog import load_host_catalog
    from minecraft_mod_ai.host_generator_catalog_migration import _PUBLISHED_CATALOG_SHA256
    from minecraft_mod_ai.host_vanilla_visual_catalog_migration import (
        migrate_published_vanilla_visual_authority,
    )
    from minecraft_mod_ai.resolved_version_context import VersionRequest

    resolver, bundles = load_host_catalog()
    assert len(bundles) == 43
    catalog = {
        "schema_version": "mmm/host-version-catalog-v1",
        "auto_context_id": resolver.resolve(VersionRequest()).context_id,
        "bundles": [bundle.to_dict() for bundle in bundles],
    }
    leaf = catalog["bundles"][0]["host_facts"]["leaf_bindings"]["minecraft/item/model"]
    leaf["implementation"]["implementation_sha256"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="VANILLA_VISUAL_IMPLEMENTATION_HASH_UNRECOGNIZED"):
        migrate_published_vanilla_visual_authority(
            catalog, published_catalog_sha256=_PUBLISHED_CATALOG_SHA256,
        )


def test_retired_texture_caches_and_bundle_finalizers_cannot_return():
    """Do not resurrect removed generators just to satisfy historical tests."""
    import importlib.util
    import inspect
    from minecraft_mod_ai.complete_orchestrator import CompleteProductionOrchestrator

    assert importlib.util.find_spec(
        "minecraft_mod_ai.asset_resume_efficiency_contract"
    ) is None
    assert not hasattr(CompleteProductionOrchestrator, "_cached_asset_shard")
    assert not hasattr(CompleteProductionOrchestrator, "_finalize_resource_pack_bundle")
    source = inspect.getsource(CompleteProductionOrchestrator._execute_generation_work)
    assert "image_pool" not in source
    assert "AI_TEXTURE_GENERATION_REMOVED" in source
