"""Source-based admission of vague resource bundles: never skip real assets."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.asset_requirement_semantics import (
    resolve_auxiliary_asset_bundles,
)


def _fixture(*, prompt="Grow crops and cook dishes.", kind="assets"):
    rid = "feature_a"
    rows = [
        {"kind": "registry", "purpose": "register crop items",
         "source_requirement_id": rid, "production_owner": "world"},
        {"kind": kind, "purpose": "custom art and models inferred by a designer",
         "source_requirement_id": rid, "production_owner": "player"},
        {"kind": "registry", "purpose": "connect cooking recipes",
         "source_requirement_id": rid, "production_owner": "world"},
    ]
    sections = {
        "resources_and_ui": {
            "specification": {"assets": rows},
            "constraint_evidence_refs": [],
        },
        "behavior_contract": {
            "specification": {"outputs": [
                {"effect": "cook a harvested crop", "source_requirement_id": rid},
            ]},
        },
        "verification": {
            "specification": {"success_cases": [
                {"scenario": "crop becomes a dish", "source_requirement_id": rid},
            ]},
        },
    }
    scope = {
        "requested_prompt": prompt,
        "requirements": [{
            "requirement_id": rid,
            "statement": prompt,
            "source_span": {"start": 0, "end": len(prompt), "text": prompt},
        }],
    }
    return sections, scope


def test_generic_model_invented_asset_bundle_does_not_require_fake_image_backend(monkeypatch):
    sections, scope = _fixture()
    captured = []

    def reply(_router, _role, messages, **kwargs):
        captured.append(messages[-1]["content"])
        assert kwargs["response_schema"]["properties"]["independent_asset_required"] == {
            "type": "boolean"}
        return {"independent_asset_required": False}

    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        reply,
    )
    resolved, audit = resolve_auxiliary_asset_bundles(object(), sections, scope)
    assert [row["kind"] for row in resolved["resources_and_ui"]["specification"]["assets"]] == [
        "registry", "registry",
    ]
    assert len(audit) == 1
    assert audit[0]["source_requirement_id"] == "feature_a"
    assert audit[0]["record"] == sections["resources_and_ui"]["specification"]["assets"][1]
    assert audit[0]["artifact_produced"] is False
    assert "custom art and models inferred by a designer" not in captured[0]
    assert sections["resources_and_ui"]["specification"]["assets"][1]["kind"] == "assets"
    assert resolved["behavior_contract"] == sections["behavior_contract"]
    assert resolved["verification"] == sections["verification"]


def test_genuine_independent_asset_request_remains_required(monkeypatch):
    sections, scope = _fixture(prompt="Create bespoke crop and cooking station textures.")
    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        lambda *_a, **_k: {"independent_asset_required": True},
    )
    resolved, audit = resolve_auxiliary_asset_bundles(object(), sections, scope)
    assert not audit
    assert resolved == sections


@pytest.mark.parametrize("kind", ["texture", "model", "sound", "ui_contract"])
def test_concrete_assets_cannot_be_discarded_by_generic_asset_semantics(kind):
    sections, scope = _fixture(kind=kind)
    resolved, audit = resolve_auxiliary_asset_bundles(None, sections, scope)
    assert not audit
    assert resolved == sections


def test_media_ownership_or_missing_verification_never_waives_assets(monkeypatch):
    sections, scope = _fixture()
    assert resolve_auxiliary_asset_bundles(
        None, sections, scope, media_paths=("reference.png",),
    ) == (sections, [])
    sections["verification"]["specification"]["success_cases"] = []
    assert resolve_auxiliary_asset_bundles(None, sections, scope) == (sections, [])
    sections, scope = _fixture()
    scope["requirements"][0]["source_span"]["start"] = 1
    assert resolve_auxiliary_asset_bundles(None, sections, scope) == (sections, [])


def test_only_generic_rows_are_removed_from_a_mixed_source_requirement(monkeypatch):
    sections, scope = _fixture()
    sections["resources_and_ui"]["specification"]["assets"].append({
        "kind": "texture", "purpose": "a specific new painting",
        "production_owner": "artist", "source_requirement_id": "feature_a",
    })
    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        lambda *_a, **_k: {"independent_asset_required": False},
    )
    result, audit = resolve_auxiliary_asset_bundles(object(), sections, scope)
    assert [r["kind"] for r in result["resources_and_ui"]["specification"]["assets"]] == [
        "registry", "registry", "texture",
    ]
    assert len(audit) == 1


def test_asset_semantics_replay_is_idempotent(monkeypatch):
    sections, scope = _fixture()
    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        lambda *_a, **_k: {"independent_asset_required": False},
    )
    result, removed = resolve_auxiliary_asset_bundles(object(), sections, scope)
    again, next_removed = resolve_auxiliary_asset_bundles(None, result, scope)
    assert removed and not next_removed and again == result


def test_declassified_bundle_still_routes_every_real_registry_as_source_work(monkeypatch):
    """No unexplained Typed IR coverage: original registry rows keep source jobs."""
    from minecraft_mod_ai.host_version_catalog import host_target
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )
    sections, scope = _fixture()
    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        lambda *_a, **_k: {"independent_asset_required": False},
    )
    resolved, audit = resolve_auxiliary_asset_bundles(object(), sections, scope)
    plan = SimpleNamespace(
        requested_prompt=scope["requested_prompt"],
        request_scope=scope,
        structured_sections={
            "resources_and_ui": {
                "specification": {
                    **{name: [] for name in DETAIL_RECORDS["resources_and_ui"]},
                    "assets": resolved["resources_and_ui"]["specification"]["assets"],
                    "inapplicable_concerns": [],
                },
                "constraint_evidence_refs": [],
            },
        },
        typed_plan_ir={},
        content_design={},
    )
    work = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    assets = [item for item in work if item.concern_ref == "resources_and_ui.assets"]
    assert len(assets) == 2
    assert [item.record_ref for item in assets] == [
        "resources_and_ui.assets[0]", "resources_and_ui.assets[1]",
    ]
    assert all(item.side == "COMMON" for item in assets)
    assert "resources_and_ui.assets" in fully_routed_source_platform_refs(plan, work)
    assert len(audit) == 1 and audit[0]["artifact_produced"] is False


def test_global_explicit_asset_instruction_is_shown_without_draft_asset_row(monkeypatch):
    prompt = "All content must have custom textures. Grow crops and cook dishes."
    sections, scope = _fixture(prompt=prompt)
    scope["requirements"][0]["source_span"] = {
        "start": len("All content must have custom textures. "),
        "end": len(prompt),
        "text": "Grow crops and cook dishes.",
    }
    observed = []

    def reply(_router, _role, messages, **_kwargs):
        observed.append(messages[-1]["content"])
        return {"independent_asset_required": True}

    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        reply,
    )
    resolved, audit = resolve_auxiliary_asset_bundles(object(), sections, scope)
    assert resolved == sections and not audit
    assert "All content must have custom textures." in observed[0]
    assert "custom art and models inferred by a designer" not in observed[0]
