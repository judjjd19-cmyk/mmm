"""Regression for typed resource identities from the archived blocked run."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.runtime_data_record_views import (
    data_record_view,
    declared_literal_table,
    extend_conversion_table,
)
from minecraft_mod_ai.runtime_source_authority import explicitly_owned_design_data
from minecraft_mod_ai.source_runtime_values import plan_runtime_value

CROP_A = "SeasonalCropSystem crop-seed-to-season-set registry"
CROP_B = "SeasonalCropSystem internal crop-seed-to-season-set registry"
YIELD = "per-crop-type base yield quantity table (root crops: 2, vine crops: 1, grain crops: 3)"
RECIPE = ("CookingService recipe registry: recipe ingredient sets, quantity requirements, "
          "season key, output dish item, buff stat type, magnitude, duration")


def behavior(name, owner="req-crop", bid="read", effect="Read the approved registry"):
    return {"behavior_id": bid, "requirement_id": owner,
            "source_quote": "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘.",
            "trigger": "On the actual callback",
            "intent": "Use the declared data", "effects": effect,
            "runtime_state_reads": [name], "runtime_state_writes": []}


def binding(name):
    return {"binding": "world_state", "original_name": name, "observation": name,
            "semantic_status": "host_classified_unbound_read"}


def crop_record():
    return {"record_ref": "resources_and_ui.data_resources[0]",
            "record": {"kind": "registry", "owner": "seasonal_crop_service",
                       "source_requirement_id": "req-crop",
                       "purpose": ("seasonal_crop_registry — a data-driven table mapping each "
                                   "crop seed item identifier to its designated season set, "
                                   "growth duration in days, stack_count base value "
                                   "(root crops: 2, vine crops: 1, grain crops: 3), "
                                   "and quality_tier thresholds.")}}


def recipe_record():
    return {"record_ref": "resources_and_ui.data_resources[1]",
            "record": {"kind": "seasonal_recipe_registry", "owner": "CookingService",
                       "source_requirement_id": "req-cook",
                       "purpose": "Internal data table owned by CookingService mapping each "
                                  "(season, crop_item_tag[]) combination to a resulting "
                                  "dish_item_id, stat_buff_type, buff_duration_seconds, and "
                                  "dish_icon_identifier.",
                       "runtime_conversion_table_complete": False,
                       "runtime_conversion_table": {
                           "dish1": {"ingredients": ["test:crop", "minecraft:egg"],
                                     "result": "test:dish"}}}}


def test_archived_registry_alias_and_literal_table_have_distinct_proven_views():
    record = crop_record()
    assert data_record_view(CROP_A, record["record"]) == data_record_view(CROP_B, record["record"])
    assert data_record_view(CROP_A, record["record"]) is not None
    assert data_record_view(YIELD, record["record"]) != data_record_view(CROP_A, record["record"])
    for name in (CROP_A, CROP_B, YIELD):
        assert explicitly_owned_design_data(behavior(name), name, binding(name), [record])
    assert declared_literal_table(YIELD, record["record"]) == {
        "root crops": 2, "vine crops": 1, "grain crops": 3}
    assert not explicitly_owned_design_data(
        behavior(CROP_A, effect="Update the crop seed season set registry each tick"),
        CROP_A, binding(CROP_A), [record])
    assert not explicitly_owned_design_data(
        behavior("OtherSystem crop-seed-to-season-set registry"),
        "OtherSystem crop-seed-to-season-set registry", None, [record])
    assert not explicitly_owned_design_data(
        behavior("tile days_tended counter"), "tile days_tended counter", None, [record])


def test_archive_integer_projection_lowers_without_model():
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Existing literal table cannot be sampled")
    b = behavior(YIELD)
    plan = plan_runtime_value(
        NoModel(), behavior=b, source_name=YIELD, binding=binding(YIELD),
        source_records=[crop_record()], callback_params=[], symbols={},
        strict_source=True, allow_source_authoring=True)
    assert plan["java_type"] == "java.util.Map"
    assert plan["design_source_receipt"]["source_value"] == {
        "root crops": 2, "vine crops": 1, "grain crops": 3}
    assert plan_runtime_value(
        NoModel(), behavior=b, source_name=YIELD, binding=binding(YIELD),
        source_records=[crop_record()], callback_params=[], symbols={},
        strict_source=True, allow_source_authoring=True,
        prior_plan=plan)["expression"] == plan["expression"]


def test_registry_alias_reuses_exact_receipt_without_second_inference(monkeypatch):
    from minecraft_mod_ai import (
        host_authored_data_producer,
        source_platform_data_compiler,
    )
    calls = []
    def author(*args, **kwargs):
        calls.append(1)
        return {"root_kind": "map", "root_text": "", "nodes": [
            {"path": "/seed1", "kind": "string", "text": "spring"}]}
    monkeypatch.setattr(source_platform_data_compiler, "_collect_source_data_pages", author)
    # The producer imports its collector from the compiler at call time.
    class NoOtherModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Registry contract already declares map")
    kwargs = {"router": NoOtherModel(), "source_records": [crop_record()],
              "callback_params": [], "symbols": {}, "strict_source": True,
              "allow_source_authoring": True}
    first = plan_runtime_value(**kwargs, behavior=behavior(CROP_A, bid="plant"),
                               source_name=CROP_A, binding=binding(CROP_A))
    second = plan_runtime_value(**kwargs, behavior=behavior(CROP_B, bid="harvest"),
                                source_name=CROP_B, binding=binding(CROP_B),
                                shared_plan=first, required_java_type="java.util.Map")
    assert first["expression"] == second["expression"]
    assert first["design_source_receipt"]["source_value"] == second["design_source_receipt"]["source_value"]
    assert second["design_source_receipt"]["source_name"] == CROP_B
    assert len(calls) == 1
    with pytest.raises(ValueError, match="ALIAS_OWNER_DRIFT"):
        host_authored_data_producer.rebind_requirement_design_data(
            first, behavior=behavior(YIELD), source_name=YIELD, source_records=[crop_record()])


def test_partial_recipe_identities_cannot_be_changed_or_replaced():
    record = recipe_record()
    assert explicitly_owned_design_data(behavior(RECIPE, owner="req-cook"),
                                        RECIPE, binding(RECIPE), [record])
    fixed = record["record"]["runtime_conversion_table"]
    assert extend_conversion_table(fixed, {"dish1": {"duration": 60}}) == {
        "dish1": {"ingredients": ["test:crop", "minecraft:egg"], "result": "test:dish", "duration": 60}}
    for bad in ({"different": {}}, {"dish1": {"ingredients": ["bad:crop"]}},
                {"dish1": {"result": "bad:item"}}, {"dish1": {"output_dish_id": "bad:item"}}):
        with pytest.raises(ValueError, match="DESIGN_CONVERSION"):
            extend_conversion_table(fixed, bad)


def test_partial_recipe_producer_merges_before_receipt_and_rejects_drift(monkeypatch):
    from minecraft_mod_ai import source_platform_data_compiler
    from minecraft_mod_ai.host_authored_data_producer import (
        verify_design_source_receipt,
    )
    def author(*args, **kwargs):
        return {"root_kind": "map", "root_text": "", "nodes": [
            {"path": "/dish1", "kind": "map", "text": ""},
            {"path": "/dish1/duration", "kind": "integer", "text": "60"}]}
    # Exercise the production typed-tree decoder and host merge.
    monkeypatch.setattr(source_platform_data_compiler, "_collect_source_data_pages", author)
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Existing recipe IDs and root are host-owned")
    b = behavior(RECIPE, owner="req-cook")
    plan = plan_runtime_value(
        NoModel(), behavior=b, source_name=RECIPE, binding=binding(RECIPE),
        source_records=[recipe_record()], callback_params=[], symbols={},
        strict_source=True, allow_source_authoring=True)
    assert plan["design_source_receipt"]["source_value"]["dish1"] == {
        "duration": 60, "ingredients": ["test:crop", "minecraft:egg"], "result": "test:dish"}
    mutated = deepcopy(plan)
    from minecraft_mod_ai.host_authored_data_producer import _sha
    fact = mutated["design_source_receipt"]
    fact["source_value"]["dish1"]["result"] = "bad:item"
    fact["source_value_sha256"] = _sha(fact["source_value"])
    with pytest.raises(ValueError, match="DESIGN_CONVERSION"):
        verify_design_source_receipt(mutated, behavior_id=b["behavior_id"], source_name=RECIPE,
                                     source_requirement_id=b["requirement_id"],
                                     original_source_quote=b["source_quote"],
                                     source_records=[recipe_record()])
