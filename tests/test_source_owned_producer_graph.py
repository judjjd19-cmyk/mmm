"""Cross-record source producer integration, independent of gameplay vocabulary."""
import copy
import json

import pytest

from minecraft_mod_ai.source_owned_producers import (
    bind_source_producer_declaration,
    build_source_producer_units,
    source_producer_method,
    source_producer_operations,
    source_producer_owner,
)
from minecraft_mod_ai.source_platform_member_units import (
    source_platform_units,
    verify_source_platform_source,
)


def _records():
    return [{
        "record_ref": "resources_and_ui.assets[7]",
        "record": {
            "kind": "domain source",
            "purpose": "Create ordered values; publish a view; register a callback",
            "source_requirement_id": "source-17",
        },
    }]


def _spec(records):
    return {
        "side": "COMMON",
        "bindings": {
            "request_feature_entrypoint": "test.Generic",
            "class_name": "Generic",
            "source_platform_records_json": json.dumps(records),
        },
    }


def _source_fixture(records, *, side="COMMON"):
    units = source_platform_units(records, side=side)
    support = build_source_producer_units(units)
    assert len(support) == 1
    owner = support[0]["name"]
    parts = []
    producers = []
    for index, unit in enumerate(units):
        name = unit["name"]
        method = unit["host_source_producer_link"]["method"]
        parts.append("private void " + name + "() { " + owner + "." + method + "(); }")
        producers.append("private static void " + method
                         + "() { ExternalSource.put(\"record\", " + str(index) + "); }")
    source = (
        "package test;\npublic final class Generic {\n"
        "public void onInitialize() { "
        + " ".join("this." + unit["name"] + "();" for unit in units)
        + " }\n" + "\n".join(parts) + "\n"
        "private static class " + owner + " {\n"
        + "\n".join(producers) + "\n}\n}\n"
    )
    return source, units, support


def test_atomic_source_obligations_get_a_shared_real_owner_and_distinct_typed_methods():
    records = _records()
    original = copy.deepcopy(records)
    source, units, support = _source_fixture(records)
    assert records == original
    assert len(units) == 3
    assert len(support) == 1
    assert len({unit["name"] for unit in units}) == 3
    assert len(set(source_producer_operations(support))) == 3
    assert support[0]["host_source_producer"]["record_ref"] == records[0]["record_ref"]
    assert all(unit["host_source_producer_link"]["owner"] == support[0]["name"] for unit in units)
    receipt = verify_source_platform_source(source, _spec(records))
    assert len(receipt["records"]) == 3
    assert all(row["producer_body_checked"] for row in receipt["records"])
    assert all(row["effect_structurally_present"] for row in receipt["records"])
    assert receipt["runtime_verified"] is False


@pytest.mark.parametrize("damage,error", [
    ("missing_effect", "SOURCE_PLATFORM_REQUIRED_MEMBER_NO_EFFECT"),
    ("wrong_link", "SOURCE_PLATFORM_PRODUCER_LINK_INVALID"),
    ("nonstatic", "SOURCE_PLATFORM_PRODUCER_METHOD_MISSING"),
    ("missing_producer", "SOURCE_PLATFORM_PRODUCER_METHOD_MISSING"),
    ("same_body", "SOURCE_PLATFORM_ATOMIC_EFFECT_DUPLICATED"),
])
def test_link_receipt_cannot_hide_missing_or_wrong_source_producers(damage,error):
    records = _records()
    source, units, support = _source_fixture(records)
    owner = support[0]["name"]
    a = units[0]["host_source_producer_link"]["method"]
    b = units[1]["host_source_producer_link"]["method"]
    if damage == "missing_effect":
        source = source.replace('ExternalSource.put("record", 0);', 'System.out.println("only a log");')
    elif damage == "wrong_link":
        source = source.replace(owner + "." + a + "();", owner + "." + b + "();")
    elif damage == "nonstatic":
        source = source.replace("private static void " + a, "private void " + a)
    elif damage == "missing_producer":
        source = source.replace("private static void " + a, "private static void missing")
    elif damage == "same_body":
        source = source.replace('ExternalSource.put("record", 1);',
                                'ExternalSource.put("record", 0);')
    with pytest.raises(ValueError, match=error):
        verify_source_platform_source(source, _spec(records))


def test_owner_identity_depends_on_original_source_not_formatting_or_index_guessing():
    records = _records()
    _, units, support = _source_fixture(records)
    owner = support[0]["name"]
    assert source_producer_owner(records[0]["record_ref"], records[0]["record"]) == owner
    revised = copy.deepcopy(records)
    revised[0]["record"]["purpose"] = revised[0]["record"]["purpose"].replace(
        "Create ordered values", "Create sorted values")
    assert source_producer_owner(revised[0]["record_ref"], revised[0]["record"]) != owner
    assert source_producer_method(units[0]["source_platform_atomic"]) != (
        source_producer_method(source_platform_units(revised,side="COMMON")[0]["source_platform_atomic"])
    )


def test_host_injects_required_producer_methods_without_accepting_duplicate_model_symbols():
    units = source_platform_units(_records(), side="COMMON")
    support = build_source_producer_units(units)[0]
    authored = {
        "visibility": "public", "static": False, "superclass": "FakeBase",
        "interfaces": ["FakeInterface"], "fields": [],
        "constructors": [], "methods": [],
    }
    result = bind_source_producer_declaration(support, authored)
    assert result["visibility"] == "private"
    assert result["static"] is True
    assert result["superclass"] == ""
    assert result["interfaces"] == []
    assert len(result["methods"]) == len(units)
    assert all(m["static"] and m["return_type"] == "void" for m in result["methods"])
    # The identical mandatory ABI declaration is canonicalized, not
    # needlessly regenerated. An incompatible declaration must still fail.
    duplicated = {**authored, "methods": [dict(result["methods"][0])]}
    normalized = bind_source_producer_declaration(support, duplicated)
    assert normalized["methods"] == result["methods"]
    # The model never owns a reserved ABI, so an incompatible declaration
    # cannot veto or change the required producer method. Its metadata is
    # dropped and the verified host signature is injected exactly once.
    incompatible = dict(result["methods"][0], static=False)
    clash = {**authored, "methods": [incompatible, incompatible]}
    assert bind_source_producer_declaration(support, clash)["methods"] == result["methods"]
    duplicate_helpers = {**authored, "methods": [
        {"name": "helper", "return_type": "void"},
        {"name": "helper", "return_type": "void"},
    ]}
    with pytest.raises(ValueError, match="SOURCE_PRODUCER_RESERVED_METHOD_COLLISION"):
        bind_source_producer_declaration(support, duplicate_helpers)


def test_materialized_immutable_data_does_not_invent_a_source_producer_type():
    record = {
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {
            "kind": "data", "purpose": "Readonly data",
            "source_requirement_id": "source-18",
            "source_value": {"valid": True},
            "source_value_origin": "materialized_resource",
        },
    }
    import hashlib
    payload = json.dumps(record["record"]["source_value"],
                         ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    record["record"]["source_value_sha256"] = hashlib.sha256(payload.encode()).hexdigest()
    units = source_platform_units([record], side="COMMON")
    assert build_source_producer_units(units) == []
    assert "host_source_producer_link" not in units[0]


@pytest.mark.parametrize("has_helpers", [False, True])
def test_first_pass_emits_checked_producer_owner_before_lifecycle_links(tmp_path, monkeypatch, has_helpers):
    """Exercise the actual generator, not merely a hand-assembled AST receipt."""
    import re
    from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java
    from minecraft_mod_ai.java_region_parser import _parse

    records = _records()
    declared_helpers = []
    if has_helpers:
        from minecraft_mod_ai.source_owned_producers import merge_source_owner_auxiliaries

        def effect_evidence(context, router, atoms, **kwargs):
            return {atom["atomic_ref"]: {
                "target_api": [{"kind": "METHOD", "owner": "example.client.ExternalSource",
                                "name": "put", "parameters": ["java.lang.String", "int"],
                                "return_type": "void", "static": True}],
                "class_members": [], "typed_input_producers": [],
            } for atom in atoms}
        monkeypatch.setattr("minecraft_mod_ai.construction_file_author.source_atom_api_catalogue", effect_evidence)

        def declare_helpers(router, unit, base, *, authored_atoms, **kwargs):
            for index, atom in enumerate(authored_atoms):
                declared_helpers.append({
                    "name": f"applyPart{index}", "purpose": atom["responsibility"],
                    "visibility": "private", "static": True, "return_type": "void",
                    "parameters": [], "throws": [], "annotations": [], "type_parameters": "",
                })
            return merge_source_owner_auxiliaries(unit, base, {"fields": [], "methods": declared_helpers})
        monkeypatch.setattr("minecraft_mod_ai.source_owner_declaration_author.author_source_owner_declarations",
                            declare_helpers)

    class BoundedRouter:
        def __init__(self):
            self.actions = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.actions.append(data_name)
            if data_name.startswith("source_dependency_mode_"):
                mode = "authored_operation" if has_helpers else "native_operation"
                assert mode in parameters["properties"]["mode"]["enum"]
                return {"mode": mode}
            if data_name.startswith("submit_java_declaration_"):
                properties = parameters["properties"]
                if "count" in properties:
                    return {"count": 0}
                values = {
                    "visibility": "private", "static": True, "superclass": "",
                    "return_type": "void", "type_parameters": "",
                    "annotations": [], "throws": [], "parameters": [],
                    "interfaces": [], "fields": [], "methods": [],
                    "constructors": [],
                }
                return {field: values[field] for field in properties}
            if not has_helpers and data_name.endswith("_scoped_source_record_body"):
                part = re.search(r"_method_(\d+)", data_name)
                return {"implementation": f'ExternalSource.put("bound", {part[1]});'}
            if has_helpers and data_name.endswith("_body"):
                request = next(json.loads(message["content"]) for message in reversed(messages)
                               if message["role"] == "user" and '"host_signature"' in message["content"])
                assert request["member_role"] == "source_owned_auxiliary"
                index = next(i for i, helper in enumerate(declared_helpers)
                             if helper["name"] + "(" in request["host_signature"])
                return {"implementation": f'ExternalSource.put("bound", {index});'}
            if has_helpers and data_name.endswith("_effect_helper_calls"):
                request = json.loads(messages[-1]["content"])
                matched = [row["index"] for row in request["candidates"]
                           if row["purpose"] == request["source_duty"]]
                assert len(matched) == 1
                return {"calls": matched}
            if "correction" in data_name:
                raise AssertionError(json.loads(messages[-1]["content"])["diagnostic"])
            raise AssertionError("unexpected data action: " + data_name)

        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("raw Java route retired")

    from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler
    def render_fixture(self, router, messages, *, data_name, frame, **kwargs):
        router.actions.append(data_name + "_typed_graph")
        part = re.search(r"_method_(\d+)", data_name)
        body = ('ExternalSource.put("bound", ' + part.group(1) + ');'
                if part else "return;")
        return frame["prefix"] + body + frame["suffix"]
    monkeypatch.setattr(HostTypedMemberCompiler, "author", render_fixture)

    spec = {
        "language": "java", "side": "COMMON",
        "target_path": "src/main/java/example/client/Gate.java",
        "requirement": "Produce a generic typed source",
        "bindings": {
            "package_name": "example.client",
            "class_name": "Gate",
            "request_feature_entrypoint": True,
            "source_platform_records_json": json.dumps(records),
        },
    }
    router = BoundedRouter()
    source = compose_first_pass_java(
        router, spec, [],
        construction_context={"symbols": {}, "authoring_contract": {}},
        behaviors=[{"behavior_id": "example.effect", "intent": "Implement source"}],
    )
    _raw, parsed = _parse(source)
    assert not parsed.has_error
    owner = source_producer_owner(records[0]["record_ref"], records[0]["record"])
    assert "private static class " + owner in source
    assert source.count("ExternalSource.put(") == 3
    assert source.count("private void linkSourceRecord") == 3
    receipt = verify_source_platform_source(source, spec)
    assert all(row["producer_owner"] == owner for row in receipt["records"])
    assert all(row["producer_body_checked"] for row in receipt["records"])
    expected_route = "effect_helper_calls" if has_helpers else "scoped_source_record_body"
    assert len([action for action in router.actions if re.fullmatch(
        rf"submit_java_implementation_\d+_method_\d+_{expected_route}", action)]) == 3
    if has_helpers:
        assert all(f"applyPart{index}();" in source for index in range(3))
    # Other legitimate Java owners may still request helper methods.
    # The source producer's zero-cardinality ABI is tested independently below.

    # The AST proof is not enough: the resulting owner and links must compile
    # together against an independently supplied runtime interface. No game-
    # specific producer template is injected into the project under test.
    import shutil
    import subprocess
    compiler = shutil.which("javac")
    if compiler is not None:
        impl = tmp_path / "example" / "client"
        impl.mkdir(parents=True)
        real_java = impl / "Gate.java"
        real_java.write_text(source, encoding="utf-8")
        external = impl / "ExternalSource.java"
        external.write_text(
            "package example.client; final class ExternalSource {"
            " static void put(String name, int value) {} }\n",
            encoding="utf-8",
        )
        api = tmp_path / "net" / "fabricmc" / "api"
        api.mkdir(parents=True)
        interface = api / "ModInitializer.java"
        interface.write_text(
            "package net.fabricmc.api; "
            "public interface ModInitializer { void onInitialize(); }\n",
            encoding="utf-8",
        )
        compiled = subprocess.run(
            [compiler, "-encoding", "UTF-8", "-d",
             str(tmp_path / "classes"), str(real_java), str(external),
             str(interface)],
            capture_output=True, text=True, timeout=30,
        )
        assert compiled.returncode == 0, compiled.stderr


@pytest.mark.parametrize("context_full", [False, True])
def test_source_effect_binding_uses_completed_effects_and_journals_the_call_list(tmp_path, context_full):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    from minecraft_mod_ai.llama_finish_reason_contract import CONTEXT_PRESSURE, LlamaCompletionBoundaryError
    from minecraft_mod_ai.source_owned_producers import bind_source_effect_helpers

    frame = {
        "kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
        "host_source_producer_owner": "Publisher", "host_single_source_record": "resources[0]#part0",
        "host_source_owner_fields": ["published"],
        "host_completed_owner_auxiliaries": [
            "private static void noChange() { return; }",
            "private static void applyWithInput(int value) { published = value; }",
            "private static void prepare() { published = 1; }",
            "private static void apply() { published = 7; }",
        ],
    }
    spec = {"language": "java", "target_path": "src/main/java/example/Main.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            assert data_name == "produce_effect_helper_calls"
            assert list(parameters["properties"]) == ["calls"]
            request = json.loads(messages[-1]["content"])
            assert request["atomic_ref"] == frame["host_single_source_record"]
            assert [row["call"] for row in request["candidates"]] == ["prepare()", "apply()"]
            assert "published = 7" in request["candidates"][1]["implementation"]
            if context_full:
                raise LlamaCompletionBoundaryError("Helper prompt exceeds the context", kind=CONTEXT_PRESSURE)
            return {"calls": [0, 1]}

    for _ in range(2):
        journal = JournaledConstructionRouter(Router(), tmp_path, spec, context)
        result = bind_source_effect_helpers(journal, frame=frame, purpose="Apply the published state",
                                            declarations=[], data_name="produce")
        if context_full:
            assert result is None
            assert json.loads(journal.rows[0]["response_json"]) == {"calls": []}
        else:
            assert result == frame["prefix"] + "prepare();\napply();" + frame["suffix"]
            assert json.loads(journal.rows[0]["response_json"]) == {"calls": [0, 1]}
    assert calls == ["produce_effect_helper_calls"]


def test_source_effect_binding_cannot_bypass_an_approved_input_reader():
    from minecraft_mod_ai.source_owned_producers import bind_source_effect_helpers

    frame = {
        "host_source_producer_owner": "Publisher", "host_required_source_readers": [{"name": "read"}],
        "host_completed_owner_auxiliaries": ["private static void apply() { published = 7; }"],
    }
    assert bind_source_effect_helpers(None, frame=frame, purpose="Publish a reader's value",
                                      declarations=[], data_name="produce") is None


def test_client_source_work_must_reach_its_real_producer_from_client_lifecycle():
    records = [{
        "record_ref": "resources_and_ui.displayed_state[0]",
        "record": {
            "kind": "display state",
            "purpose": "Draw externally supplied status; register a view event",
            "source_requirement_id": "r-client",
        },
    }]
    source, units, _ = _source_fixture(records, side="CLIENT")
    source = source.replace("onInitialize()", "onInitializeClient()")
    spec = _spec(records)
    spec["side"] = "CLIENT"
    receipt = verify_source_platform_source(source, spec)
    assert len(receipt["records"]) == 2
    broken = source.replace(
        "this." + units[0]["name"] + "();", "System.out.println(\"not bound\");")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(broken, spec)

def test_host_owned_schema_fixed_members_require_no_model_call():
    from minecraft_mod_ai.first_pass_java_source import _one_structured_action

    class MustNotCallModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("fixed host ABI must not call the model")

    model = MustNotCallModel()
    method_page = {
        "type": "object",
        "properties": {"methods": {
            "type": "array", "minItems": 0, "maxItems": 0,
            "items": {"type": "string", "maxLength": 32},
        }},
        "required": ["methods"], "additionalProperties": False,
    }
    assert _one_structured_action(model, (),
                                  name="methods", schema=method_page) == {"methods": []}

    constant_page = {
        "type": "object",
        "properties": {"static": {"type": "boolean", "const": True}},
        "required": ["static"], "additionalProperties": False,
    }
    assert _one_structured_action(model, (),
                                  name="static", schema=constant_page) == {"static": True}
