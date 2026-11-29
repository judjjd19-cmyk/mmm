"""A split UI read reaches the existing typed transport, not a detached map."""
from copy import deepcopy
import json

import pytest
from test_source_ui_delivery import fixture
from minecraft_mod_ai.source_cross_side_reads import (
    _catalogue, _digest, cross_side_ui_routes, verified_common_snapshots,
)
from minecraft_mod_ai.source_platform_member_units import source_platform_units, verify_source_platform_source
from minecraft_mod_ai.source_platform_partitions import record_digest
from minecraft_mod_ai.typed_network_mojang import render_mojang_network_policy_files
from minecraft_mod_ai.source_ui_delivery import presentation_endpoints


def test_split_snapshot_materializes_owned_state_and_exact_client_getter():
    plan = fixture()
    record = plan.structured_sections["resources_and_ui"]["specification"]["assets"][0]
    record["purpose"] = "Expose live gauge data to the client"
    ref = "resources_and_ui.assets[0]"
    catalogue = _catalogue(plan.structured_sections)
    assert "pressure" in catalogue
    partition = {"record_sha256": record_digest(record), "routes": ["COMMON_CLIENT"],
        "read_bindings": {"catalogue_sha256": _digest(catalogue), "atoms": {"0": {
            "source_sha256": _digest(record["purpose"]), "mode": "snapshot",
            "fields": [{"name": "pressure", "sha256": _digest(catalogue["pressure"])}]}}}}
    routes = cross_side_ui_routes(plan.structured_sections, {ref: partition}, {}, {})
    route, = routes.values()
    assert route["fields"] == {"pressure": {"type": catalogue["pressure"]["type"],
                                            "scope": catalogue["pressure"]["owner"]}}
    assert route["source_cross_side_atom"]["index"] == 0
    endpoints = presentation_endpoints(routes, [ref], package_name="proof")
    assert endpoints[0]["owner"] == "proof.AuthoredNetworkClient"
    assert endpoints[0]["state"] == "pressure"
    from minecraft_mod_ai.source_ui_delivery_java import render_ui_delivery_members
    rendered = render_ui_delivery_members(routes)
    assert "AuthoredStateModel.readState_pressure(context)" in rendered["server_members"]
    assert endpoints[0]["getter"] in rendered["client_members"]
    partition["read_bindings"]["atoms"]["0"]["fields"][0]["sha256"] = "f" * 64
    with pytest.raises(ValueError, match="SOURCE_CROSS_SIDE_STATE_FIELD_DRIFT"):
        cross_side_ui_routes(plan.structured_sections, {ref: partition}, {}, {})


def test_private_global_is_not_a_cross_side_candidate():
    plan = fixture(scope="server")
    assert "pressure" not in _catalogue(plan.structured_sections)


def test_common_snapshot_reuses_registered_host_transport_and_preserves_client_work(tmp_path):
    plan = fixture()
    ref = "resources_and_ui.assets[0]"
    record = plan.structured_sections["resources_and_ui"]["specification"]["assets"][0]
    common_text = "Maintain a sensor index;"
    display_text = " Display the current reading to the client"
    record["purpose"] = common_text + display_text
    state = _catalogue(plan.structured_sections)["pressure"]
    partition = {"record_sha256": record_digest(record), "routes": ["COMMON", "COMMON_CLIENT"],
        "read_bindings": {"catalogue_sha256": _digest(_catalogue(plan.structured_sections)), "atoms": {"1": {
            "source_sha256": _digest(display_text), "mode": "snapshot",
            "fields": [{"name": "pressure", "sha256": _digest(state)}]}}}}
    routes = cross_side_ui_routes(plan.structured_sections, {ref: partition}, {}, {})
    server = "src/main/java/example/AuthoredNetworkSync.java"
    java = render_mojang_network_policy_files(package_name="example", mod_id="test",
        field_types={}, interval=1, max_bytes=1000, ui_deliveries=routes)[server]
    publisher = tmp_path / server
    publisher.parent.mkdir(parents=True)
    publisher.write_text(java, encoding="utf-8")
    entry = publisher.with_name("Main.java")
    main = "package example; class Main { public void onInitialize() { AuthoredNetworkSync.register(); } }"
    entry.write_text(main, encoding="utf-8")
    metadata = tmp_path / "src/main/resources/fabric.mod.json"
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({"schemaVersion": 1, "id": "test", "version": "1.0.0",
                                    "entrypoints": {"main": ["example.Main"]}}), encoding="utf-8")

    row = {"record_ref": ref, "record": record, "source_partition": {**partition, "side": "COMMON"}}
    spec = {"side": "COMMON", "bindings": {"class_name": "Feature", "request_feature_entrypoint": "example.Feature",
        "source_platform_records_json": json.dumps([row]), "source_cross_side_delivery_json": json.dumps(routes),
        "shared_state_contract_json": json.dumps(plan.structured_sections["state_model"]),
        "required_content_source_paths_json": json.dumps([server])}}
    index, snapshot = source_platform_units([row], side="COMMON")
    proof = verified_common_snapshots(spec, [index, snapshot], project_root=tmp_path)
    assert set(proof) == {snapshot["name"]}
    assert proof[snapshot["name"]]["route_ids"] == [route["route_id"] for route in routes.values()]
    client_rows = [{**row, "source_partition": {**partition, "side": "CLIENT"}}]
    client_units = source_platform_units(client_rows, side="CLIENT")
    assert [u["source_platform_atomic"]["index"] for u in client_units] == [1]
    assert not verified_common_snapshots({**spec, "side": "CLIENT"}, client_units, project_root=tmp_path)

    method = index["name"]
    feature = (f"class Feature {{ public void onInitialize() {{ this.{method}(); }} "
               f"private void {method}() {{ example.Registry.register(registry, key, value); }} }}")
    result = verify_source_platform_source(feature, spec, project_root=tmp_path)
    assert result["records"][1]["snapshot_transport_connected"]
    assert result["runtime_verified"] is False

    wrong_routes = deepcopy(routes)
    next(iter(wrong_routes.values()))["source_cross_side_atom"]["source_sha256"] = "a" * 64
    wrong_spec = {**spec, "bindings": {**spec["bindings"], "source_cross_side_delivery_json": json.dumps(wrong_routes)}}
    assert not verified_common_snapshots(wrong_spec, [snapshot], project_root=tmp_path)

    publisher.write_text(java.replace("readState_pressure(context)", "readState_unrelated(context)"), encoding="utf-8")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(feature, spec, project_root=tmp_path)
    publisher.write_text(java, encoding="utf-8")
    entry.write_text(main.replace("AuthoredNetworkSync.register();", "if (false) AuthoredNetworkSync.register();"),
                     encoding="utf-8")
    assert not verified_common_snapshots(spec, [snapshot], project_root=tmp_path)
