"""Exact source-platform execution duties are re-proven from Java AST."""
import json

import pytest

from minecraft_mod_ai.source_platform_member_units import (
    source_platform_units, verify_source_platform_source,
)


def _source_and_spec(*, kind="arbitrary model data"):
    records = [{
        "record_ref": "resources_and_ui.data_resources[0]",
        "record": {"kind": kind, "purpose": "Store a live value",
                   "source_requirement_id": "request-1"},
    }]
    specs = {
        "side": "COMMON",
        "bindings": {
            "request_feature_entrypoint": "test.SourceOwner",
            "class_name": "SourceOwner",
            "source_platform_records_json": json.dumps(records),
        },
    }
    name = source_platform_units(records, side="COMMON")[0]["name"]
    source = (
        "package test;\n"
        "public final class SourceOwner {\n"
        " public void onInitialize() { this." + name + "(); }\n"
        " private void " + name + "() { Registry.register(\"x\", new Object()); }\n"
        "}\n"
    )
    return source, specs, name


@pytest.mark.parametrize("kind", [
    "custom data format", "registry + UI + record", "외부 데이터 연결",
])
def test_exact_record_and_initializer_path_produces_source_only_receipt(kind):
    source, spec, name = _source_and_spec(kind=kind)
    result = verify_source_platform_source(source, spec)
    assert result["schema_version"] == "mmm/source-platform-member-proof-v1"
    assert result["records"][0]["method"] == name
    assert result["records"][0]["lifecycle_called"] is True
    assert result["runtime_verified"] is False


def test_absent_or_renamed_member_fails_even_if_java_parses():
    source, spec, name = _source_and_spec()
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(
            source.replace("private void " + name, "private void unrelated"), spec)


def test_unconnected_member_fails_even_if_it_contains_effectful_java():
    source, spec, name = _source_and_spec()
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(
            source.replace("this." + name + "();", "System.out.println(\"startup\");"), spec)


@pytest.mark.parametrize("replacement", [
    "System.out.println(\"installed\");",
    "int local = 7;",
    "if (false) { Registry.register(\"x\", new Object()); }",
])
def test_logging_local_or_unreachable_code_does_not_prove_effect(replacement):
    source, spec, _ = _source_and_spec()
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NO_EFFECT"):
        verify_source_platform_source(
            source.replace('Registry.register("x", new Object());', replacement), spec)


def test_duplicate_member_cannot_fake_exact_ownership():
    source, spec, name = _source_and_spec()
    extra = "private void " + name + "() { Registry.register(\"y\", new Object()); }"
    # Insert a second method only at the class-body tail. Replacing every
    # brace would corrupt Java syntax and test the parser instead of ownership.
    duplicated = source.rsplit("}\n", 1)[0] + extra + "\n}\n"
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(duplicated, spec)


def test_helpers_in_an_unrelated_nested_owner_do_not_prove_source_work():
    source, spec, name = _source_and_spec()
    nested = "private static class Inner { private void " + name + "() {} }"
    tampered = source.replace(
        "private void " + name + "() { Registry.register(\"x\", new Object()); }",
        nested,
    )
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(tampered, spec)


def test_other_work_categories_do_not_receive_incorrect_platform_receipt():
    source, spec, _ = _source_and_spec()
    spec = {**spec, "side": "CLIENT"}
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_UNIT_SIDE_MISMATCH"):
        verify_source_platform_source(source, spec)
    spec = {**spec, "bindings": {**spec["bindings"], "source_platform_records_json": "[]"}}
    assert verify_source_platform_source(source, spec) is None


@pytest.mark.parametrize("prefix", [
    "if (false) ",
    "if (true) ",
    "while (false) ",
])
def test_guarded_lifecycle_call_is_not_independent_source_registration(prefix):
    source, spec, name = _source_and_spec()
    altered = source.replace("this." + name + "();", prefix + "this." + name + "();")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(altered, spec)


def test_duplicate_lifecycle_calls_cannot_prove_exactly_once_registration():
    source, spec, name = _source_and_spec()
    altered = source.replace("this." + name + "();",
                             "this." + name + "(); this." + name + "();")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(altered, spec)


@pytest.mark.parametrize("exit_statement", ["return;", "throw new RuntimeException();"])
def test_lifecycle_cannot_claim_source_work_after_unconditional_exit(exit_statement):
    source, spec, name = _source_and_spec()
    altered = source.replace("this." + name + "();",
                             exit_statement + " this." + name + "();")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NOT_CALLED"):
        verify_source_platform_source(altered, spec)


def test_source_record_content_change_invalidates_old_method_proof():
    source, spec, original_name = _source_and_spec()
    records = json.loads(spec["bindings"]["source_platform_records_json"])
    records[0]["record"]["purpose"] = "A different requested effect"
    changed_spec = {**spec, "bindings": {
        **spec["bindings"], "source_platform_records_json": json.dumps(records),
    }}
    changed_name = source_platform_units(records, side="COMMON")[0]["name"]
    assert changed_name != original_name
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(source, changed_spec)


def test_source_record_key_order_does_not_change_method_identity():
    records = [{"record_ref": "resources_and_ui.data_resources[1]",
                "record": {"purpose": "record", "kind": "free text",
                           "source_requirement_id": "r"}}]
    rearranged = [{"record": {
        "source_requirement_id": "r", "kind": "free text", "purpose": "record",
    }, "record_ref": "resources_and_ui.data_resources[1]"}]
    assert source_platform_units(records, side="COMMON")[0]["name"] == (
        source_platform_units(rearranged, side="COMMON")[0]["name"])



@pytest.mark.parametrize("fake_connection", [
    "example.AuthoredProgram.initialize();",
    'example.AuthoredProgram.invoke("operation", java.util.Map.of());',
    'example.AuthoredStateModel.applyUpdate("operation", java.util.Map.of());',
])
def test_indirect_program_calls_do_not_prove_source_record_ownership(fake_connection):
    source, spec, name = _source_and_spec()
    source = source.replace('Registry.register("x", new Object());', fake_connection)
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_NO_EFFECT"):
        verify_source_platform_source(source, spec)


def test_source_platform_unit_preserves_exact_record_intent_for_implementation():
    from minecraft_mod_ai.source_platform_member_units import source_platform_units

    record = {
        "kind": "registry",
        "purpose": "Provide a stateful seasonal calendar and recipe registry",
        "production_owner": "gameplay",
        "source_requirement_id": "arbitrary-requirement",
    }
    units = source_platform_units([{
        "record_ref": "resources_and_ui.assets[2]",
        "record": record,
    }], side="COMMON")
    assert len(units) == 1
    assert units[0]["source_platform_record"] == record
    assert "Record kind: registry" in units[0]["purpose"]
    assert record["purpose"] in units[0]["purpose"]


def test_host_api_retrieval_includes_independent_source_record_work(tmp_path, monkeypatch):
    import json
    from minecraft_mod_ai.construction_host_source import _build_host_java_prompt
    from test_construction_host_source import SPEC, _context

    chosen_intents = []
    monkeypatch.setattr(
        "minecraft_mod_ai.construction_file_author._evidence",
        lambda ctx, intent, **kwargs: (
            chosen_intents.append(intent) or {"target_api": []}
        ),
    )
    record = {
        "kind": "registry",
        "purpose": "Provide a stateful seasonal calendar and recipe registry",
        "production_owner": "gameplay",
        "source_requirement_id": "arbitrary-requirement",
    }
    spec = {
        **SPEC,
        "bindings": {
            **SPEC["bindings"],
            "request_feature_entrypoint": True,
            "source_platform_records_json": json.dumps([{
                "record_ref": "resources_and_ui.assets[2]",
                "record": record,
            }]),
        },
    }
    _, _, _, result, _ = _build_host_java_prompt(
        None, spec, _context(tmp_path), package="example",
        name="Bridge", owner="example.Bridge",
        behaviors=[{"behavior_id": "b", "intent": "Do background game update"}],
        source_context=(),
    )
    assert len(chosen_intents) == 1
    assert "stateful seasonal calendar" in chosen_intents[0]
    assert "registry" in chosen_intents[0]
    assert result["inspected_target_api"] == {"target_api": []}



def test_record_native_apis_are_scoped_to_inspected_target_registry():
    from minecraft_mod_ai.source_platform_member_units import inspected_source_record_apis
    symbols = {
        "awt#isShowing": {
            "kind": "METHOD", "owner": "java.awt.Component",
            "name": "isShowing", "static": False, "access": 1},
        "mc#register": {
            "kind": "METHOD", "owner": "net.minecraft.core.Registry",
            "name": "register", "static": True, "access": 9,
            "return_type": "java.lang.Object", "parameters": []},
        "mc#unverified": {
            "kind": "METHOD", "owner": "net.minecraft.core.Registry",
            "name": "register", "static": True, "access": 2,
            "return_type": "java.lang.Object", "parameters": []},
    }
    records = [
        {"kind": "registry", "purpose": "Any future content catalog"},
        {"kind": "ui_contract", "purpose": "Open a screen"},
    ]
    registered = inspected_source_record_apis(records[0], symbols)
    assert [item["symbol_id"] for item in registered] == ["mc#register"]
    assert inspected_source_record_apis(records[1], symbols) == []


def test_native_registry_abi_requires_registry_concern_not_asset_label():
    from minecraft_mod_ai.source_platform_member_units import inspected_source_record_apis

    symbols = {
        "mc#register": {
            "kind": "METHOD", "owner": "net.minecraft.core.Registry",
            "name": "register", "static": True, "access": 9,
            "return_type": "java.lang.Object", "parameters": [
                "net.minecraft.core.Registry", "java.lang.String", "java.lang.Object",
            ],
        }
    }
    record = {"kind": "registry", "purpose": "Independent data catalog and UI binding"}
    assert inspected_source_record_apis(
        record, symbols, record_ref="resources_and_ui.assets[2]") == []
    assert [row["symbol_id"] for row in inspected_source_record_apis(
        record, symbols, record_ref="resources_and_ui.registries[0]")] == [
            "mc#register"
        ]


def test_materialized_data_proof_recompiles_approved_value_and_reserved_members():
    import hashlib
    from minecraft_mod_ai.source_platform_data_compiler import (
        materialize_source_data, source_data_support_members,
    )
    value = {"config": ["hello world", 31]}
    records = [{"record_ref": "resources_and_ui.data_resources[0]", "record": {
        "kind": "configuration", "purpose": "Approved value",
        "source_requirement_id": "r", "source_value": value,
        "source_value_origin": "accepted_design_value",
        "source_value_sha256": hashlib.sha256(json.dumps(
            value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
    }}]
    unit = source_platform_units(records, side="COMMON")[0]
    method = materialize_source_data(None, unit, original_requirement="")["member_source"]
    support = source_data_support_members()
    spec = {"side": "COMMON", "bindings": {"request_feature_entrypoint": True,
        "class_name": "Generic", "source_platform_records_json": json.dumps(records)}}
    source = ("class Generic { public void onInitialize() { this." + unit["name"]
              + "(); } " + method + "\n".join(support) + "}")
    receipt = verify_source_platform_source(source, spec)
    assert receipt["records"][0]["materialized_data_verified"] is True
    assert receipt["records"][0]["data_source_sha256"] == records[0]["record"]["source_value_sha256"]
    variants = [
        source.replace('"hello world"', '"hello  world"'),
        source.replace("31L", "32L"),
        source.replace("return this.__mmmSourceData.get(recordRef);", "return null;"),
        source[:-1] + "void corrupt() { this.__mmmSourceData.clear(); }}",
        source.replace("new java.util.LinkedHashMap<>()", "new java.util.HashMap<>()"),
    ]
    for changed in variants:
        assert changed != source
        with pytest.raises(ValueError, match="SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED"):
            verify_source_platform_source(changed, spec)
    assert verify_source_platform_source(source.replace("public void onInitialize()", "public  void onInitialize()"), spec)


def test_structured_source_record_without_purpose_has_real_implementation_duty():
    row = {"record_ref": "authority_and_network.synchronization[0]",
           "record": {"state": "value", "recipients": ["Observer"],
                      "trigger": "update", "source_requirement_id": "r"}}
    atom = source_platform_units([row], side="COMMON")[0]["source_platform_atomic"]
    assert atom["source_text"] == ""
    assert atom["start"] == atom["end"] == 0
    assert json.loads(atom["responsibility"]) == {
        "state": "value", "recipients": ["Observer"], "trigger": "update"}


def test_partitioned_registry_client_obligation_cannot_disappear_from_verification():
    from minecraft_mod_ai.source_platform_partitions import record_digest
    from minecraft_mod_ai.source_platform_member_units import required_source_platform_units
    record = {"kind": "registry", "purpose": "Publish shared device state",
              "source_requirement_id": "r"}
    rows = [{"record_ref": "resources_and_ui.assets[0]", "record": record,
             "source_partition": {"record_sha256": record_digest(record),
                                  "routes": ["COMMON_CLIENT"], "side": "CLIENT"}}]
    spec = {"side": "CLIENT", "bindings": {
        "class_name": "View", "source_presentation_entrypoint": "example.View",
        "source_platform_records_json": json.dumps(rows)}}
    unit, = required_source_platform_units(spec, host_mode=True)
    assert unit["source_platform_atomic"]["atomic_ref"].endswith("#client")
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_REQUIRED_MEMBER_MISSING"):
        verify_source_platform_source(
            "package example; class View { public void onInitializeClient() {} }", spec)
    method = unit["name"]
    java = ("package example; class View { public void onInitializeClient() {"
            + method + "();} private void " + method
            + "() { ExternalUi.register(\"fixture\"); }}")
    proof = verify_source_platform_source(java, spec)
    assert proof["records"][0]["atomic_ref"] == unit["source_platform_atomic"]["atomic_ref"]
    assert proof["runtime_verified"] is False


@pytest.mark.parametrize("concern,kind,side", [
    ("data_resources", "data", "CLIENT"),
    ("registries", "registry", "CLIENT"),
    ("displayed_state", "", "COMMON"),
    ("assets", "ui_contract", "COMMON"),
    ("assets", "registry", "CLIENT"),
])
def test_wrong_execution_side_is_rejected_before_authoring_and_verification(concern, kind, side):
    rows = [{"record_ref": f"resources_and_ui.{concern}[0]",
             "record": {"kind": kind, "purpose": "real work", "source_requirement_id": "r"}}]
    spec = {"side": side, "bindings": {"request_feature_entrypoint": True,
            "class_name": "Owner", "source_platform_records_json": json.dumps(rows)}}
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_UNIT_SIDE_MISMATCH"):
        source_platform_units(rows, side=side)
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_UNIT_SIDE_MISMATCH"):
        verify_source_platform_source("class Owner {}", spec)
