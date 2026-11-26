"""A split UI read reaches the existing typed transport, not a detached map."""
from dataclasses import replace
import pytest
from test_source_ui_delivery import fixture
from minecraft_mod_ai.source_cross_side_reads import _catalogue, _digest, cross_side_ui_routes
from minecraft_mod_ai.source_platform_partitions import PARTITION_KEY, record_digest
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
