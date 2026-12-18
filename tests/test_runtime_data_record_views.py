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
    def author(router, messages, *args, **kwargs):
        import json
        payload = json.loads(messages[-1]["content"])
        assert payload["current_fixed_row_id"] == "dish1"
        assert payload["immutable_row"] == {"ingredients": ["test:crop", "minecraft:egg"], "result": "test:dish"}
        assert kwargs["fixed_root_kind"] == "map"
        return {"root_kind": "map", "root_text": "", "nodes": [
            {"path": "/duration", "kind": "integer", "text": "60"}]}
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

def test_exact_record_reference_resolves_only_the_declared_owner():
    from minecraft_mod_ai.runtime_source_authority import resolve_owned_design_data_resource
    ref = "resources_and_ui.data_resources[4]"
    record = {"record_ref": ref, "record": {
        "kind": "energy_distribution_registry", "owner": "server_authoritative",
        "source_requirement_id": "req-energy",
        "purpose": "Static table of energy network connections, read-only during gameplay."}}
    other = {"record_ref": "resources_and_ui.data_resources[5]", "record": {
        **record["record"], "purpose": "Separate power-source ratings."}}
    records = [record, other]
    names = [ref, "server_authoritative." + ref]
    for name in names:
        b = behavior(name, owner="req-energy", effect="Read the selected energy table.")
        assert resolve_owned_design_data_resource(b, name, binding(name), records) == record
        assert data_record_view(name, record["record"], ref) == "record:" + ref
        assert resolve_owned_design_data_resource(
            b, name, binding(name), records + [record]) is None
        for write in names + ["energy distribution registry"]:
            assert resolve_owned_design_data_resource(
                {**b, "runtime_state_writes": [write]}, name, binding(name), records) is None
        assert resolve_owned_design_data_resource(
            {**b, "effects": "Update the energy distribution registry every tick"},
            name, binding(name), records) is None
        assert resolve_owned_design_data_resource(
            {**b, "effects": "Update " + ref + " every tick"},
            name, binding(name), records) is None
        assert resolve_owned_design_data_resource(
            {**b, "requirement_id": "req-unrelated"}, name, binding(name), records) is None
    wrong = "client." + ref
    assert resolve_owned_design_data_resource(
        behavior(wrong, owner="req-energy"), wrong, binding(wrong), records) is None
    missing = "resources_and_ui.data_resources[999]"
    assert resolve_owned_design_data_resource(
        behavior(missing, owner="req-energy"), missing, binding(missing), records) is None


def test_direct_record_alias_producer_reuses_exact_selected_record():
    from minecraft_mod_ai.host_authored_data_producer import verify_design_source_receipt
    ref = "resources_and_ui.data_resources[4]"
    record = {"record_ref": ref, "record": {
        "kind": "distribution_registry", "owner": "server",
        "source_requirement_id": "req-power",
        "purpose": "A static map of energy channels, read-only."}}
    other = {"record_ref": "resources_and_ui.data_resources[5]", "record": {
        **record["record"], "purpose": "A completely separate mapping."}}
    calls = []
    class Registry:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            import json
            payload = json.loads(messages[-1]["content"])
            assert payload["source_records"] == [record]
            assert payload["type"] == "map"
            assert data_name.startswith("design_registry_entries_")
            calls.append(data_name)
            return {"entries": [{"key": "channel", "value": {"numeric": "8"}}]}
    kwargs = dict(router=Registry(), callback_params=[], symbols={},
                  source_records=[record, other], strict_source=True,
                  allow_source_authoring=True)
    b1 = behavior(ref, owner="req-power", bid="first", effect="Read the approved mapping.")
    first = plan_runtime_value(**kwargs, behavior=b1, source_name=ref, binding=binding(ref))
    alias = "server." + ref
    b2 = behavior(alias, owner="req-power", bid="second", effect="Read the approved mapping.")
    second = plan_runtime_value(**kwargs, behavior=b2, source_name=alias,
                                binding=binding(alias), shared_plan=first,
                                required_java_type="java.util.Map")
    assert first["expression"] == second["expression"]
    assert first["design_source_receipt"]["source_value"] == {"channel": 8}
    assert first["design_source_receipt"]["owned_source_refs"] == [ref]
    assert second["design_source_receipt"]["owned_source_refs"] == [ref]
    assert len(calls) == 1
    verify_design_source_receipt(
        second, behavior_id=b2["behavior_id"], source_name=alias,
        source_requirement_id="req-power", original_source_quote=b2["source_quote"],
        source_records=[record, other])
    with pytest.raises(ValueError, match="DESIGN_DATA_SOURCE_EVIDENCE_DRIFT"):
        verify_design_source_receipt(
            second, behavior_id=b2["behavior_id"], source_name=alias,
            source_requirement_id="req-power", original_source_quote=b2["source_quote"],
            source_records=[{**record, "record": {**record["record"], "purpose": "Changed!"}}, other])

def test_materialized_record_ref_reuses_digest_bound_value_without_model():
    import hashlib
    import json
    ref = "resources_and_ui.data_resources[9]"
    value = {"channel_a": 12, "channel_b": 4}
    record = {"record_ref": ref, "record": {
        "kind": "registry", "owner": "server",
        "source_requirement_id": "req-power",
        "purpose": "Static mapping of channel ratings.",
        "source_value": value, "source_value_name": ref,
        "source_value_origin": "materialized_resource",
        "source_value_sha256": hashlib.sha256(json.dumps(
            value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()}}
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Materialized value cannot be sampled again")
    results = []
    for name in (ref, "server." + ref):
        b = behavior(name, owner="req-power", effect="Read the channel ratings.")
        plan = plan_runtime_value(
            NoModel(), behavior=b, source_name=name, binding=binding(name),
            callback_params=[], symbols={}, source_records=[record], strict_source=True,
            allow_source_authoring=True)
        assert plan["source_record_ref"] == ref
        assert plan["provenance"] == "bound_canonical_source_value_unverified"
        results.append(plan["expression"])
    assert results[0] == results[1]
    changed = deepcopy(record)
    changed["record"]["source_value"]["channel_a"] = 13
    with pytest.raises(ValueError, match="SOURCE_DATA_MATERIALIZED_DIGEST_MISMATCH"):
        plan_runtime_value(
            NoModel(), behavior=b, source_name=name, binding=binding(name),
            callback_params=[], symbols={}, source_records=[changed], strict_source=True,
            allow_source_authoring=True)



@pytest.mark.parametrize("form", ["prefix", "embedded"])
def test_schema_annotated_record_uses_one_exact_approved_owner(form):
    from minecraft_mod_ai.runtime_data_record_views import (
        direct_record_view, record_reference_from_name,
    )
    from minecraft_mod_ai.runtime_source_authority import resolve_owned_design_data_resource
    ref = "resources_and_ui.data_resources[3]"
    row = {"record_ref": ref, "record": {
        "kind": "network_route_registry",
        "owner": "server",
        "source_requirement_id": "req-network",
        "purpose": ("Each entry declares route_id, allowed_nodes with region tags, "
                    "destination_id, cost. Server-loaded read-only registry."),
    }}
    if form == "prefix":
        name = (ref + ": server-loaded network route registry "
                "(route_id, allowed_nodes with region tags, destination_id, cost) "
                "read read-only by RoutingService to populate the screen")
    else:
        name = ("server-side network_route_registry (" + ref + ") "
                "read-only lookup of route id, allowed_nodes and destination id")
    b = behavior(name, owner="req-network", effect="Read the approved routing table.")
    assert record_reference_from_name(name) == ref
    assert direct_record_view(name, row["record"], ref) == "record:" + ref
    assert data_record_view(ref, row["record"], ref) == data_record_view(name, row["record"], ref)
    assert resolve_owned_design_data_resource(b, name, binding(name), [row]) == row
    for invalid in (
        name.replace("network", "current network", 1),
        name.replace("allowed_nodes", "player_health"),
        name.replace(ref, "client." + ref),
        name + "; update registry",
        name + " " + ref,
    ):
        assert record_reference_from_name(invalid) == ref
        assert direct_record_view(invalid, row["record"], ref) is None
        assert data_record_view(invalid, row["record"], ref) is None
        assert resolve_owned_design_data_resource(
            behavior(invalid, owner="req-network"), invalid, binding(invalid), [row]) is None
    assert resolve_owned_design_data_resource(
        {**b, "runtime_state_writes": ["network route registry"]},
        name, binding(name), [row]) is None
    assert resolve_owned_design_data_resource(
        {**b, "requirement_id": "other"}, name, binding(name), [row]) is None
    assert resolve_owned_design_data_resource(b, name, binding(name), [row, row]) is None
    assert resolve_owned_design_data_resource(
        {**b, "effects": "Update network route registry every tick"},
        name, binding(name), [row]) is None


@pytest.mark.parametrize("duplicate", [False, True])
def test_season_registry_authors_nested_values_in_one_request(duplicate):
    ref = "resources_and_ui.data_resources[0]"
    record = {"record_ref": ref, "record": {
        "kind": "crop_registry", "owner": "server", "source_requirement_id": "req-crop",
        "purpose": "A read-only map of seasons to ordered lists of crop records."}}
    calls = []
    entry = {"key": "spring", "value": [{"fields": [
        {"key": "crop/id~", "value": "001"},
        {"key": "days", "value": {"numeric": "3"}},
        {"key": "chance", "value": {"numeric": "0.25"}},
        {"key": "available", "value": True}]}]}

    class Registry:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            assert len(calls) == 1
            assert data_name.startswith("design_registry_entries_")
            return {"entries": [entry, entry] if duplicate else [entry]}

    def author():
        return plan_runtime_value(
            router=Registry(), callback_params=[], symbols={}, source_records=[record],
            strict_source=True, allow_source_authoring=True, source_name=ref, binding=binding(ref),
            behavior=behavior(ref, owner="req-crop", effect="Read the approved mapping."))

    if duplicate:
        with pytest.raises(ValueError, match="REGISTRY_RECORD_INVALID_OR_DUPLICATE_KEY"):
            author()
    else:
        assert author()["design_source_receipt"]["source_value"] == {
            "spring": [{"crop/id~": "001", "days": 3, "chance": 0.25, "available": True}]}
    assert len(calls) == 1


def test_exact_item_catalog_uses_declared_keys_and_pins_registry_evidence():
    from minecraft_mod_ai.host_authored_data_producer import verify_design_source_receipt
    ref = "resources_and_ui.data_resources[0]"
    data = {"record_ref": ref, "record": {"kind": "seasonal_crop_seed_item",
            "owner": "Farm", "source_requirement_id": "req-crop",
            "purpose": "Item registration for each distinct seed (e.g., imaginary_seed)."}}
    registry = {"record_ref": "resources_and_ui.registries[1]", "record": {
        "source_requirement_id": "req-crop", "identifier": "farm_entries",
        "binding_requirement": "Register seed items for each season—berry_seed, apple_seed—each with duration."}}
    records = [data, registry]
    b = behavior(ref)
    assert explicitly_owned_design_data(b, ref, binding(ref), records)
    for invalid in ([data], [data, registry, deepcopy(registry)],
                    [data, {**registry, "record": {**registry["record"], "source_requirement_id": "other"}}],
                    [data, {**registry, "record": {**registry["record"], "binding_requirement":
                                                  "Register seed items: apple_seed, apple_seed."}}]):
        assert not explicitly_owned_design_data(b, ref, binding(ref), invalid)
    alias = "Farm.seasonal_crop_seed_item"
    assert not explicitly_owned_design_data(behavior(alias), alias, binding(alias), records)
    calls = []

    class Catalog:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert set(parameters["required"]) == {"berry_seed", "apple_seed"}
            assert not parameters["additionalProperties"]
            calls.append(data_name)
            return {key: [{"key": "duration", "value": {"numeric": "300"}}]
                    for key in parameters["required"]}

    plan = plan_runtime_value(Catalog(), behavior=b, source_name=ref, callback_params=[], symbols={},
                              binding=binding(ref), source_records=records, strict_source=True,
                              allow_source_authoring=True)
    assert len(calls) == 1
    assert plan["design_source_receipt"]["source_value"] == {
        "apple_seed": {"duration": 300}, "berry_seed": {"duration": 300}}
    args = dict(behavior_id=b["behavior_id"], source_name=ref,
                source_requirement_id="req-crop", original_source_quote=b["source_quote"])
    verify_design_source_receipt(plan, **args, source_records=records)
    with pytest.raises(ValueError, match="EVIDENCE_DRIFT"):
        verify_design_source_receipt(plan, **args, source_records=[data])
