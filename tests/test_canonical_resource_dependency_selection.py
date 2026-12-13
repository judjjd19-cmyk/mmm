"""Canonical producer selection is independent of model-authored read labels."""
from types import SimpleNamespace

from minecraft_mod_ai.runtime_data_record_views import data_record_view
from minecraft_mod_ai.runtime_source_authority import resolve_owned_design_data_resource
from minecraft_mod_ai.source_ui_state_planning import (
    _resource_dependencies, _canonical_resource_selection,
)


def test_exact_resource_selection_and_legacy_identity():
    ref = "resources_and_ui.data_resources[0]"
    record = {"kind": "TransportRegistry — static table of approved routes",
              "owner": "TransitService", "source_requirement_id": "req",
              "purpose": "Mapping of route identifiers to immutable transport definitions"}
    entry = {"record_ref": ref, "record": record}
    plan = SimpleNamespace(structured_sections={"resources_and_ui": {
        "specification": {"data_resources": [record, {
            **record, "source_requirement_id": "another"}]}}})
    resources = _resource_dependencies(plan, "req")
    assert set(resources) == {ref}
    # Finite ID selection ignores the model-authored descriptive name.
    assert _canonical_resource_selection(resources[ref], "some display name", resources)["name"] == ref
    aliases = [ref, f"read-only reference to {ref} (TransportRegistry)",
               f"read-only resource reference: {ref} (TransitService TransportRegistry)"]
    for alias in aliases:
        assert data_record_view(alias, record, ref) == "record:" + ref
        assert _canonical_resource_selection(None, alias, resources)["name"] == ref
        behavior = {"requirement_id": "req", "source_quote": "Create transport routes.",
                    "effects": "Read the approved mapping.", "runtime_state_reads": [alias]}
        assert resolve_owned_design_data_resource(behavior, alias, None, [entry]) == entry
        # An explicitly writable reference, even with an invalid annotation,
        # must not be treated as immutable design data.
        assert resolve_owned_design_data_resource(
            {**behavior, "runtime_state_writes": [f"mutate {ref}"]}, alias, None, [entry]) is None
        assert resolve_owned_design_data_resource(
            {**behavior, "requirement_id": "another"}, alias, None, [entry]) is None
    for invalid in (f"read-only reference to {ref} (ForeignRegistry)",
                    f"read-only reference to {ref} (TransportRegistry filtered subset)",
                    f"read-only reference to {ref} (TransportRegistry current)",
                    f"read-only reference to {ref} (Registry Transport)",
                    f"read-only reference to {ref} (TransportRegistry {ref})",
                    "read-only reference to resources_and_ui.data_resources[1] (TransportRegistry)"):
        assert data_record_view(invalid, record, ref) is None
        assert _canonical_resource_selection(None, invalid, resources) is None
