"""Source-record data needs an actual materialized producer, not a guessed Java API."""
import json
import pytest

from minecraft_mod_ai.java_region_parser import _parse
from minecraft_mod_ai.source_platform_data_compiler import (
    source_data_candidate, select_source_producer,
    materialize_source_data, source_data_support_members,
)


class StaticDataRouter:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((role, messages, data_name, parameters))
        return {"json_value": json.dumps(self.data, ensure_ascii=False)}


def _unit(kind="registry", owner="authoritative_registry_data"):
    return {
        "kind": "method",
        "name": "linkSourceRecord123456789",
        "source_platform_record_ref": "resources_and_ui.assets[4]",
        "source_platform_record": {
            "kind": kind, "purpose": "Ordered domain value list and group membership",
            "production_owner": owner,
            "source_requirement_id": "request_0001",
        },
    }


def test_materialize_actual_registry_values_and_expose_a_reader():
    router = StaticDataRouter({
        "ordered_groups": ["spring", "summer", "autumn", "winter"],
        "members": {"spring": ["demo:seed_one", "demo:seed_two"],
                    "winter": ["demo:seed_three"]},
    })
    generated = materialize_source_data(router, _unit(),
        original_requirement="Provide four groups and group-specific values")
    members = source_data_support_members()
    source = "class RegistryData {\n" + "\n".join(members) + "\n" + generated["member_source"] + "}"
    raw, root = _parse(source)
    assert not root.has_error
    assert "AuthoredProgram.args()" not in source
    assert "java.util.Map.ofEntries(" in source
    assert "__mmmSourceData.put" in source
    assert "mmmSourceRecordData(String recordRef)" in source
    assert generated["provenance"] == "authored_configuration_unverified"
    assert generated["runtime_verified"] is False
    assert len(router.calls) == 1


def test_generic_source_producer_classification_does_not_key_on_kind_or_owner():
    assert source_data_candidate(_unit()) is True
    assert source_data_candidate(_unit(owner="anything")) is True
    assert source_data_candidate(_unit(kind="unfamiliar_record_type")) is True
    outside = _unit()
    outside["source_platform_record_ref"] = "resources_and_ui.displayed_state[4]"
    assert source_data_candidate(outside) is False

    class Router:
        def __init__(self, answer):
            self.answer = answer
        def generate_structured_data(self, *args, **kwargs):
            return {"producer_kind": self.answer}

    for owner in ("external", "internal", "unknown"):
        unit = _unit(owner=owner)
        assert select_source_producer(Router("native_or_live"), unit,
            original_requirement="Bind an actual native runtime object") == "native_or_live"
        assert select_source_producer(Router("immutable_data"), unit,
            original_requirement="Persist a nonempty static configuration") == "immutable_data"


@pytest.mark.parametrize("bad", [
    {},
    {"record_ref": "resources_and_ui.assets[4]", "record": {"kind": "registry"}},
    {"implementation_obligations": ["Copy the prompt"]},
    [None],
])
def test_rejects_metadata_echo_and_empty_values(bad):
    with pytest.raises(ValueError):
        materialize_source_data(StaticDataRouter(bad), _unit(),
                                original_requirement="Provide actual source data")



@pytest.mark.parametrize("value,type_name", [
    (["north", "south"], "java.util.List"),
    ("catalog-v1", "java.lang.String"),
    (7, "long"),
    (False, "boolean"),
    ({"a": ["v"]}, "java.util.Map"),
])
def test_any_immutable_json_value_is_compiled_as_host_owned_data(value, type_name):
    router = StaticDataRouter(value)
    source = materialize_source_data(
        router, _unit(kind="arbitrary_opaque_kind", owner="arbitrary_owner"),
        original_requirement="Preserve the original data without generating Java",
    )
    assert source["java_type"] == type_name
    assert source["statement"].startswith("this.__mmmSourceData.put(")
    assert source["runtime_verified"] is False
