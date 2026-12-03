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

def _typed_method(task, purpose):
    ids = {value: key for key, value in task["type_choices"].items()}
    return {"purpose": purpose, "return_type": {"container":"direct","value":ids["example.Result"],"key":"none"},
            "type_parameters": "", "parameters": [{"container":"direct","value":ids["java.lang.String"],"key":"none"}],
            "throws": []}


def test_owner_declarations_allocate_unique_host_names_and_preserve_fixed_work():
    atom, unit, base = fixture()
    fixed = {**method("void", name="produceSourcePart" + "a"*20, parameters=[]),
             "visibility":"private","static":True,"annotations":[]}
    base["methods"] = [fixed]
    calls = []
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[-1]["content"])
            calls.append(data_name)
            if "fields" in parameters["properties"]:
                return {"fields":[]}
            assert "name" not in parameters["properties"]["methods"]["items"]["properties"]
            assert task["fixed_members"]
            first = _typed_method(task, fixed["name"])
            return {"methods":[first, first, _typed_method(task,"read a different result")]}
    # Source catalog includes the real return type as a local admitted type.
    inv = inventory()
    inv.local_types.add("example.Result")
    result = author_source_owner_declarations(
        Router(), unit, base, authored_atoms=[atom], atom_api_catalogue={},
        inventory=inv, data_name="test_owner")
    assert len(calls) == 2
    assert result["methods"][0] == fixed
    names = [row["name"] for row in result["methods"]]
    assert len(names) == len(set(names)) == 3
    assert all(name.startswith("mmmAux_") for name in names[1:])
    assert all(row["host_source_auxiliary"] for row in result["methods"][1:])
    assert base["methods"] == [fixed]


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
            task = json.loads(messages[-1]["content"])
            refs = [item["atom"]["atomic_ref"] for item in task["source_work"]]
            calls.append((refs, data_name))
            if len(refs) > 1:
                raise LlamaCompletionBoundaryError("measured capacity", kind=CONTEXT_PRESSURE)
            if "fields" in parameters["properties"]:
                return {"fields":[]}
            if refs == ["r[1]"]:
                assert any(row["name"].startswith("mmmAux_produceResult_") for row in task["fixed_members"])
            purpose = "produceResult" if refs == ["r[0]"] else "consumeResult"
            return {"methods": [_typed_method(task,purpose)]}
    inv = inventory()
    inv.local_types.add("example.Result")
    result = author_source_owner_declarations(Router(), unit, base,
        authored_atoms=[atom, other], atom_api_catalogue={}, inventory=inv,
        data_name="split_owner")
    assert [row["purpose"] for row in result["methods"]] == ["produceResult", "consumeResult"]
    assert base["methods"] == []
    assert calls[0][0] == ["r[0]", "r[1]"]


def test_dynamic_storage_and_effects_share_owner_declaration_planning():
    from minecraft_mod_ai.source_owner_declaration_author import source_atoms_needing_authoring
    atoms = [{"atomic_ref": ref} for ref in ("live", "compiled", "effect", "legacy")]
    base = {"methods": [
        {"host_storage_write": {"atomic_ref": "live", "kind": "list"}},
        {"host_storage_write": {"atomic_ref": "compiled", "kind": "list",
                                "registered_writes": ["real.add(value);"]}},
    ]}
    graph = {"live": {"mode": "list"}, "compiled": {"mode": "list"},
             "effect": {"mode": "authored_operation"}, "legacy": {"mode": "native_operation"}}
    assert source_atoms_needing_authoring(atoms, base, graph) == [atoms[0], atoms[2]]
