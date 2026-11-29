import json
import pytest

from minecraft_mod_ai.source_owner_declaration_author import (
    DeclarationTypeInventory, author_source_owner_declarations, author_checked_metadata,
)
from minecraft_mod_ai.java_authoring_prompt import java_data_messages
from minecraft_mod_ai.first_pass_java_declarations import metadata_schema

def inventory():
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1} for name in
               ("java.lang.String", "java.util.List", "example.Result", "net.minecraft.client.Test")}
    return DeclarationTypeInventory(symbols, target_path="src/main/java/example/Owner.java",
                                    owner="example.Owner", local_types=["Owner", "Nested"])

def fixture():
    atom = {"atomic_ref": "r[0]", "record_ref": "r[0]", "responsibility": "produce a real result",
            "record": {"source_requirement_id": "r"}, "source_text": "produce a real result"}
    unit = {"name": "Nested", "host_source_producer": {"atoms": [atom], "record_ref": "r[0]"}}
    base = {"visibility": "private", "static": True, "superclass": "", "interfaces": [],
            "fields": [], "constructors": [], "methods": []}
    return atom, unit, base

def method(type_="example.Result", **overrides):
    return {"name": "produceResult", "return_type": type_, "type_parameters": "",
            "parameters": [{"type": "java.lang.String", "name": "input"}], "throws": [], **overrides}

def test_owner_declarations_are_whole_validated_members_and_corrected_without_dropping_work():
    atom, unit, base = fixture()
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append((data_name, messages, parameters))
            if data_name.endswith("_counts"):
                return {"field_count": 0, "method_count": 1}
            if "_correction_" not in data_name:
                return method(parameters=[{"type": "data_page", "name": "input"}])
            assert "JAVA_DECLARATION_TYPE_UNRESOLVED" in messages[-1]["content"]
            return method()
    result = author_source_owner_declarations(
        Router(), unit, base, authored_atoms=[atom], atom_api_catalogue={},
        inventory=inventory(), data_name="test_owner")
    assert len(calls) == 3
    for _, messages, _ in calls:
        payload = json.loads(messages[1]["content"])
        assert payload["source_work"][0]["atom"] == atom
        assert "fixed_members" in payload
    assert result["methods"][0]["parameters"] == [{"type": "java.lang.String", "name": "input"}]
    assert result["methods"][0]["annotations"] == []
    assert result["methods"][0]["host_source_auxiliary"]
    assert base["methods"] == []


def test_empty_source_abi_recovery_requires_real_signature_or_new_input():
    atom, unit, base = fixture()
    previous_failure = {"atomic_ref": atom["atomic_ref"], "code": "SOURCE_MEMBER_EFFECT_AUTHORING_STALLED",
                        "diagnostic": "CONSTRUCTION_TYPED_DECISION_BUDGET; SOURCE_EFFECT_NO_OWNED_VALUE_ABI"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if "_counts_correction_" in data_name:
                assert "SOURCE_OWNER_EMPTY_ABI_REPLAY_FORBIDDEN" in messages[-1]["content"]
                return {"field_count": 0, "method_count": 1}
            if data_name.endswith("_counts"):
                return {"field_count": 0, "method_count": 0}
            return method()

    kwargs = dict(authored_atoms=[atom], atom_api_catalogue={}, inventory=inventory(), data_name="owner")
    assert author_source_owner_declarations(Router(), unit, base, **kwargs)["methods"] == []
    calls.clear()
    recovered = author_source_owner_declarations(Router(), unit, base, **kwargs, recovery=previous_failure)
    assert calls == ["owner_counts", "owner_counts_correction_1", "owner_method_0"]
    assert recovered["methods"][0]["name"] == "produceResult"
    calls.clear()
    result = author_source_owner_declarations(Router(), unit, base, **kwargs, recovery=previous_failure,
        source_inputs={atom["atomic_ref"]: [{"java_type": "java.lang.String"}]})
    assert calls == ["owner_counts"]
    assert result["methods"] == []

@pytest.mark.parametrize("row", [
    method("net.minecraft.client.Test"),
    method("void", parameters=[{"type": "void", "name": "input"}]),
    method(type_parameters="none"),
    method(parameters=[{"type": "String", "name": "a"}, {"type": "String", "name": "a"}]),
])
def test_owner_declaration_type_and_generic_contract_rejects_invalid_metadata(row):
    with pytest.raises(ValueError):
        inventory().verify_member("method", {**row, "visibility": "private", "static": True,
                                              "annotations": []}, owner="Nested")

def test_generic_helper_real_type_variables_admitted():
    row = method("java.util.List<T>", type_parameters="T",
                 parameters=[{"type": "T", "name": "input"}])
    inventory().verify_member("method", {**row, "visibility": "private", "static": True,
                                         "annotations": []}, owner="Nested")

def test_general_declaration_metadata_corrects_whole_invalid_signature():
    schema = metadata_schema("method", "helper")
    calls = []
    def author(router, messages, *, name, schema, page_structure):
        calls.append(name)
        return {"visibility": "private", "static": True, "return_type": "int",
                "type_parameters": "", "parameters": [], "throws": [],
                "annotations": ["package example;"] if len(calls) == 1 else []}
    result = author_checked_metadata(object(), [], kind="method", member_name="helper",
        owner="Owner", name="declaration", schema=schema, page_structure=False, author=author)
    assert result["annotations"] == []
    assert calls == ["declaration", "declaration_correction_1"]

def test_source_metadata_projection_preserves_actual_owner_and_page():
    messages = [{"role": "user", "content": json.dumps({"host_java_authoring": True,
        "source_work": [{"record_ref": "a"}], "fixed_members": [{"name": "real"}],
        "owner": "Owner", "current_fields": ["name", "return_type"],
        "metadata_correction": {"error": "bad type"}})}]
    task = json.loads(java_data_messages(messages, "submit_java_declaration_1")[-1]["content"])
    assert task["source_work"] == [{"record_ref": "a"}]
    assert task["fixed_members"] == [{"name": "real"}]
    assert task["current_fields"] == ["name", "return_type"]
    assert task["metadata_correction"]["error"] == "bad type"


def test_context_overflow_splits_owner_work_at_atom_boundary_and_retains_signatures():
    from minecraft_mod_ai.llama_finish_reason_contract import CONTEXT_PRESSURE, LlamaCompletionBoundaryError
    atom, unit, base = fixture()
    other = {**atom, "atomic_ref": "r[1]", "responsibility": "consume result"}
    unit["host_source_producer"]["atoms"].append(other)
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[1]["content"])
            refs = [item["atom"]["atomic_ref"] for item in task["source_work"]]
            calls.append((refs, data_name))
            if len(refs) > 1:
                raise LlamaCompletionBoundaryError("measured capacity", kind=CONTEXT_PRESSURE)
            if refs == ["r[1]"]:
                assert "produceResult" in [row["name"] for row in task["fixed_members"]]
            if data_name.endswith("_counts"):
                return {"field_count": 0, "method_count": 1}
            return method(name="produceResult" if refs == ["r[0]"] else "consumeResult")
    result = author_source_owner_declarations(Router(), unit, base,
        authored_atoms=[atom, other], atom_api_catalogue={}, inventory=inventory(),
        data_name="split_owner")
    assert [row["name"] for row in result["methods"]] == ["produceResult", "consumeResult"]
    assert base["methods"] == []
    assert calls[0][0] == ["r[0]", "r[1]"]
