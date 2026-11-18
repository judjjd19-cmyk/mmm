"""Source-record data needs an actual materialized producer, not a guessed Java API."""
import json
import pytest

from minecraft_mod_ai.java_region_parser import _parse
from minecraft_mod_ai.structured_output import StructuredOutputValidationError
from minecraft_mod_ai.source_platform_data_compiler import (
    source_data_candidate, select_source_producer,
    materialize_source_data, source_data_support_members,
)


def _wire(value):
    """Test fixture converts arbitrary JSON domain values to typed rows."""
    def kind(item):
        if isinstance(item, dict):
            return "map"
        if isinstance(item, list):
            return "list"
        if isinstance(item, str):
            return "string"
        if isinstance(item, bool):
            return "boolean"
        if isinstance(item, int):
            return "integer"
        if isinstance(item, float):
            return "number"
        raise ValueError("Cannot encode unsupported source datum")

    def text(item):
        if isinstance(item, (dict, list)):
            return ""
        if isinstance(item, bool):
            return "true" if item else "false"
        return str(item)

    rows = []
    def walk(parent, container):
        values = container.items() if isinstance(container, dict) else enumerate(container)
        for key, child in values:
            part = str(key).replace("~", "~0").replace("/", "~1")
            path = parent + "/" + part
            rows.append({"path": path, "kind": kind(child), "text": text(child)})
            if isinstance(child, (dict, list)):
                walk(path, child)
    if isinstance(value, (dict, list)):
        walk("", value)
    return {
        "root_kind": kind(value),
        "root_text": text(value),
        "nodes": rows,
    }


class StaticDataRouter:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        index = len(self.calls)
        self.calls.append((role, messages, data_name, parameters))
        wire = _wire(self.data)
        offset = index * 3
        all_nodes = wire["nodes"]
        wire["nodes"] = all_nodes[offset:offset + 3]
        wire["has_more"] = offset + 3 < len(all_nodes)
        return wire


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
    assert len(router.calls) >= 1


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



def test_source_data_transport_is_typed_nodes_not_escaped_json_text():
    router = StaticDataRouter({"season_start_days": {"spring": 0, "summer": 90}})
    output = materialize_source_data(router, _unit(),
        original_requirement="Use authored values")
    schema = router.calls[0][3]
    assert "json_value" not in schema["properties"]
    assert schema["properties"]["nodes"]["items"]["properties"]["kind"]["enum"]
    assert "java.util.Map.ofEntries(" in output["member_source"]
    assert '"season_start_days"' in output["member_source"]


@pytest.mark.parametrize("bad_wire", [
    # The exact old failure: string containing syntactically invalid nested JSON.
    {"json_value": '{"season_start_days":["spring":0,"summer":90]}'},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/crops/0", "kind": "string", "text": "wheat"}]},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/crops", "kind": "list", "text": ""},
        {"path": "/crops/1", "kind": "string", "text": "wheat"}]},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/season", "kind": "string", "text": "spring"},
        {"path": "/season", "kind": "string", "text": "summer"}]},
    {"root_kind": "map", "root_text": "not a map", "nodes": [
        {"path": "/season", "kind": "string", "text": "spring"}]},
    {"root_kind": "number", "root_text": "not-a-number", "nodes": []},
    {"root_kind": "list", "root_text": "", "nodes": [
        {"path": "/01", "kind": "string", "text": "invalid-index"}]},
])
def test_invalid_source_data_tree_fails_closed_before_java_emission(bad_wire):
    class BadRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return bad_wire
    with pytest.raises((ValueError, StructuredOutputValidationError)):
        materialize_source_data(BadRouter(), _unit(),
            original_requirement="Any actual source configuration")


def test_unordered_nodes_reassemble_parent_first_and_preserve_pointer_escapes():
    wire = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/a~1b/0", "kind": "string", "text": "value"},
        {"path": "/a~1b", "kind": "list", "text": ""},
        {"path": "/literal~0key", "kind": "integer", "text": "42"},
    ]}
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {**wire, "has_more": False}
    output = materialize_source_data(Router(), _unit(),
        original_requirement="Preserve source keys and array order")
    assert "a/b" in output["member_source"]
    assert "literal~key" in output["member_source"]
    assert "42L" in output["member_source"]


def test_nested_source_data_values_do_not_alias_model_transport():
    answer = {
        "seasons": [
            {"id": "spring", "crops": ["wheat", "carrot"]},
            {"id": "summer", "crops": ["melon"]},
        ]
    }
    output = materialize_source_data(StaticDataRouter(answer), _unit(),
        original_requirement="Preserve nested values")
    assert output["java_type"] == "java.util.Map"
    assert "java.util.List.of(" in output["member_source"]



def test_source_node_model_schema_is_closed_and_finitely_transportable():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_model_transport_schema,
        structured_output_token_ceiling,
    )
    from minecraft_mod_ai.source_platform_data_compiler import _SOURCE_DATA_PAGE_SCHEMA
    assert_atomic_model_schema(_SOURCE_DATA_PAGE_SCHEMA, surface="source-data page")
    schema = effective_model_transport_schema(_SOURCE_DATA_PAGE_SCHEMA)
    bound = structured_output_token_ceiling(schema, absolute_ceiling=None)
    assert 0 < bound <= 4_096


def test_source_data_accepts_log_scale_nested_domain_without_double_json():
    record = {
        "ids": ["first", "second", "third", "fourth"],
        "cycle": ["first", "second", "third", "fourth"],
        "start": {"first": 0, "second": 90, "third": 180, "fourth": 270},
        "members": {
            "first": ["one", "two", "three"],
            "second": ["four", "five", "six"],
            "third": ["seven", "eight", "nine"],
            "fourth": ["ten", "eleven", "twelve"],
        },
    }
    wire = _wire(record)
    assert len(wire["nodes"]) == 32
    compiled = materialize_source_data(StaticDataRouter(record), _unit(),
        original_requirement="Retain all authored values and relationships")
    assert compiled["java_type"] == "java.util.Map"
    assert "twelve" in compiled["member_source"]
    assert "270L" in compiled["member_source"]



def test_source_data_pages_must_progress_and_preserve_root():
    values = [
        [
            {"root_kind":"map","root_text":"","nodes":[
                {"path":"/alpha","kind":"string","text":"one"},
            ],"has_more":True},
            {"root_kind":"list","root_text":"","nodes":[
                {"path":"/beta","kind":"string","text":"two"},
            ],"has_more":False},
        ],
        [
            {"root_kind":"map","root_text":"","nodes":[
                {"path":"/alpha","kind":"string","text":"one"},
            ],"has_more":True},
            {"root_kind":"map","root_text":"","nodes":[
                {"path":"/alpha","kind":"string","text":"two"},
            ],"has_more":False},
        ],
        [
            {"root_kind":"map","root_text":"","nodes":[
                {"path":"/alpha","kind":"string","text":"one"},
            ],"has_more":True},
            {"root_kind":"map","root_text":"","nodes":[],"has_more":False},
        ],
    ]
    for pages in values:
        class Router:
            def __init__(self, rows):
                self.rows=rows
            def generate_structured_data(self, role, messages, *, data_name, parameters):
                page = int(data_name.rsplit("_page_", 1)[1])
                return self.rows[page]
        with pytest.raises(ValueError):
            materialize_source_data(Router(pages), _unit(),
                original_requirement="Preserve source data")


def test_paged_source_data_uses_unique_model_request_ids():
    router=StaticDataRouter({"items": list(range(12))})
    materialize_source_data(router, _unit(),
        original_requirement="Retain ordered items")
    assert len(router.calls) > 3
    assert len({row[2] for row in router.calls}) == len(router.calls)
    assert all(row[3]["properties"]["nodes"]["maxItems"] == 3 for row in router.calls)



def test_paged_continuation_includes_accepted_parent_types_and_recent_data():
    router = StaticDataRouter({
        "outer": [{"id": "first"}, {"id": "second"}],
    })
    result = materialize_source_data(
        router, _unit(), original_requirement="Preserve all nested domain facts")
    assert result["runtime_verified"] is False
    assert len(router.calls) >= 2
    second_page_messages = router.calls[1][1]
    import json
    context = json.loads(second_page_messages[-1]["content"])
    assert context["page"] == 1
    assert {"path": "/outer", "kind": "list"} in context["accepted_containers"]
    assert {"path": "/outer/0", "kind": "map"} in context["accepted_containers"]
    assert {"path": "/outer/0/id", "kind": "string", "text": "first"} in (
        context["recent_accepted_nodes"])
    assert "/outer/0/id" in context["accepted_node_paths"]



def test_canonical_registry_ownership_cannot_be_lowered_to_detached_java_data():
    """A registry concern needs real registration, not a model-chosen map."""
    unit = _unit()
    unit["source_platform_record_ref"] = "resources_and_ui.registries[3]"
    assert not source_data_candidate(unit)

    class MisleadingModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Native registry routing must not ask model to reclassify")

    model = MisleadingModel()
    assert select_source_producer(
        model, unit, original_requirement="Register a new item"
    ) == "native_or_live"
    with pytest.raises(ValueError, match="SOURCE_DATA_CANONICAL_RECORD_REQUIRED"):
        materialize_source_data(
            model, unit, original_requirement="Register a new item"
        )
