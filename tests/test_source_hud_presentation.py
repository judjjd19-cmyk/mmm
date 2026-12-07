"""HUD source routing and runtime-presentation regressions."""
import json
from copy import deepcopy

import pytest

from test_source_platform_production import _plan
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.source_platform_work import source_platform_work, complete_source_record_refs
from minecraft_mod_ai.source_platform_partitions import asset_records, record_digest, validate_partition, _ROUTES
from minecraft_mod_ai.source_platform_member_units import _atomic_source_spans
from minecraft_mod_ai.production_backend_preflight import assert_unassigned_asset_resources_have_backend
from minecraft_mod_ai.source_ui_delivery import _ui_candidates
from minecraft_mod_ai.canonical_java_target_contract import assert_canonical_java_target


HUD = {
    "kind": "ui_hud_overlay_element",
    "purpose": "Persistent HUD overlay widget rendered in the top-left corner of the player's screen displaying the current season name and associated crop list; subscribes to season-transition events and refreshes within one game tick; includes localized season label, season icon sprite (spring_blossom, summer_sun, fall_leaf, winter_snowflake), and a comma-separated crop availability string sourced from seasonal_crop_availability",
    "production_owner": "client_mod_renderer",
}


def test_logged_hud_record_routes_to_registered_client_producer():
    plan = _plan(extra_asset=HUD)
    adapter = host_target("26.2")
    work = source_platform_work(plan, adapter, deterministic_kinds=())
    ref = "resources_and_ui.assets[1]"
    hud, = [row for row in work if row.record_ref == ref]
    assert hud.side == "CLIENT"
    assert hud.record == plan.structured_sections["resources_and_ui"]["specification"]["assets"][1]
    assert ref in complete_source_record_refs(work)
    assert asset_records(plan)[ref] == hud.record
    assert _ui_candidates(plan.structured_sections, {})[ref] == hud.record
    assert_unassigned_asset_resources_have_backend(plan.structured_sections, work, deterministic_kinds=())
    routes = ["COMMON"] * len(_atomic_source_spans(hud.record))
    with pytest.raises(ValueError, match="SOURCE_HUD_CLIENT_PARTITION_REQUIRED"):
        validate_partition(hud.record, {"record_sha256": record_digest(hud.record), "routes": routes})


def test_independent_icon_texture_still_requires_real_resource_producer():
    plan = _plan(extra_asset={"kind": "texture", "purpose": "Original hand-painted HUD icon texture",
                              "production_owner": "artist"})
    work = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    with pytest.raises(ValueError, match="SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE"):
        assert_unassigned_asset_resources_have_backend(plan.structured_sections, work, deterministic_kinds=())


def _spec():
    return {"side": "CLIENT", "leaf_id": "minecraft/screen/registration",
            "target_path": "src/client/java/test/SeasonHud.java",
            "bindings": {"minecraft_version": "26.2",
                         "source_presentation_entrypoint": "test.SeasonHud",
                         "source_platform_records_json": json.dumps([
                             {"record_ref": "resources_and_ui.assets[0]", "record": HUD}])}}


SOURCE = """package test;
import net.fabricmc.fabric.api.client.rendering.v1.hud.HudElementRegistry;
public final class SeasonHud implements ClientModInitializer {
    public void onInitializeClient() {
        HudElementRegistry.addLast(HudIds.SEASON, (graphics, delta) -> {
            graphics.text(font, Component.literal("Season: " + Snapshot.season()), 2, 2, -1, false);
        });
    }
}
"""


def test_persistent_hud_hook_and_dynamic_draw_are_required():
    assert_canonical_java_target(SOURCE, _spec())
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_HUD_HOOK_REQUIRED"):
        assert_canonical_java_target(SOURCE.replace("HudElementRegistry.addLast", "MenuScreens.register"), _spec())
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_HUD_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(SOURCE.replace("Snapshot.season()", '"spring"'), _spec())
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_HUD_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(SOURCE.replace(
            'graphics.text(font, Component.literal("Season: " + Snapshot.season()), 2, 2, -1, false);',
            'if (false) graphics.text(font, Component.literal("Season: " + Snapshot.season()), 2, 2, -1, false);'), _spec())


def test_unrelated_live_screen_does_not_discharge_static_hud():
    bad = SOURCE.replace("Snapshot.season()", '"spring"').replace(
        'HudElementRegistry.addLast', 'MenuScreens.register(HudIds.SEASON, (graphics, delta) -> {\n'
        'graphics.text(font, Component.literal("Season: " + Snapshot.season()), 2, 2, -1, false);\n'
        '});\n        HudElementRegistry.addLast')
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_HUD_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(bad, _spec())
