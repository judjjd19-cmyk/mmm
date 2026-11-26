import json
import pytest
from minecraft_mod_ai.source_presentation_units import required_presentation_recipient_units


def test_host_allocates_one_exact_class_for_multiple_fields():
    ref = "resources_and_ui.assets[0]"
    endpoint = {"class_name": "MmmUiRecipient123", "presentation_ref": ref,
                "recipient": "Example", "state": "a", "getter": "readA",
                "owner": "test.AuthoredNetworkClient"}
    spec = {"side": "CLIENT", "bindings": {
        "source_presentation_entrypoint": "test.Init",
        "source_platform_records_json": json.dumps([{"record_ref": ref, "record": {"kind": "ui"}}]),
        "source_presentation_delivery_json": json.dumps([
            endpoint, dict(endpoint, state="b", getter="readB")])}}
    units = required_presentation_recipient_units(spec)
    assert len(units) == 1
    assert units[0]["name"] == endpoint["class_name"]
    assert len(units[0]["host_presentation_recipient"]["endpoints"]) == 2
    assert "test.AuthoredNetworkClient.readA()" in units[0]["purpose"]
    assert "test.AuthoredNetworkClient.readB()" in units[0]["purpose"]
    spec["side"] = "COMMON"
    with pytest.raises(ValueError, match="SIDE_INVALID"):
        required_presentation_recipient_units(spec)
