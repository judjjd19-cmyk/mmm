"""Contracts for paged Java planning, typed declarations and fixed-source frames.

The fake records the production router interface. These are regression fixtures,
not a second, legacy Java-generation protocol.
"""
from __future__ import annotations

import re

import pytest

from minecraft_mod_ai.first_pass_java_source import (
    _assemble_java_imports,
    can_compose_first_pass_java,
    compose_first_pass_java,
)

SPEC = {
    "language": "java",
    "target_path": "src/main/java/example/client/Gate.java",
    "bindings": {"package_name": "example.client", "class_name": "Gate"},
    "requirement": "Create an operational readiness gate.",
}


@pytest.fixture(autouse=True)
def _isolate_scaffold_from_graph_author(monkeypatch):
    # These tests inspect the first-pass declaration/prompt boundary.
    # The independent typed graph compiler is covered by its own tests.
    from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler
    def render(self, router, messages, *, data_name, frame, **kwargs):
        return router.render_fixture_member("coder", messages, data_name=data_name, source_frame=frame)
    monkeypatch.setattr(HostTypedMemberCompiler, "author", render)


class RecordingJavaRouter:
    """Answer each typed plan page, then complete its immutable source frame."""

    def __init__(self, *, imports=(), superclass="", interfaces="", units=None,
                 fail_on=None):
        self.imports = list(imports)
        self.superclass = superclass
        self.interfaces = interfaces
        self.units = list(units if units is not None else [
            {"kind": "method", "name": "isReady", "purpose": "Expose readiness"}
        ])
        self.fail_on = fail_on
        self.data_calls = []
        self.source_calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.data_calls.append((data_name, parameters))
        if self.fail_on == data_name:
            raise RuntimeError("synthetic model failure")
        assert role == "coder"
        # No obsolete per-call output_token_floor/ceiling override: the
        # centralized model transport budget owns those limits.
        properties = parameters["properties"]
        assert parameters["additionalProperties"] is False
        from java_plan_fixture import plan_page_response
        plan = plan_page_response(data_name, parameters, units=self.units,
                                  imports=self.imports, superclass=self.superclass,
                                  interfaces=self.interfaces)
        if plan is not None:
            return plan
        if data_name == "submit_java_declaration_1":
            assert "name" not in properties
            assert "body" not in properties
            return {
                "visibility": "public",
                "static": False,
                "return_type": "boolean",
                "type_parameters": "",
                "parameters": [],
                "throws": [],
                "annotations": [],
            }
        raise AssertionError("Unexpected first-pass Java data page: " + data_name)

    def render_fixture_member(self, role, messages, *, data_name, source_frame):
        self.source_calls.append((data_name, source_frame))
        if self.fail_on == data_name:
            raise RuntimeError("synthetic model failure")
        assert role == "coder"
        assert source_frame["kind"] == "method"
        if data_name == "submit_java_implementation_1":
            return source_frame["prefix"] + "    return true;" + source_frame["suffix"]
        if data_name == "submit_java_entrypoint_source":
            return source_frame["prefix"] + "    mmmMember1();" + source_frame["suffix"]
        raise AssertionError("Unexpected Java implementation action: " + data_name)


def _data_names(router):
    return [name for name, _ in router.data_calls]


def _source_names(router):
    return [name for name, _ in router.source_calls]


@pytest.mark.parametrize("stage", ["metadata", "body", "lifecycle"])
def test_inspected_target_evidence_reaches_every_authoring_stage(stage):
    evidence = "VERIFIED_TARGET_CONSTRUCTOR_AND_CALLBACK_SIGNATURES"

    class EvidenceRouter(RecordingJavaRouter):
        def generate_structured_data(self, role, messages, **kwargs):
            if stage == "metadata" and kwargs["data_name"] == "submit_java_declaration_1":
                assert evidence in "\n".join(row["content"] for row in messages)
            return super().generate_structured_data(role, messages, **kwargs)

        def render_fixture_member(self, role, messages, **kwargs):
            expected = ("submit_java_entrypoint_source" if stage == "lifecycle"
                        else "submit_java_implementation_1")
            if stage != "metadata" and kwargs["data_name"] == expected:
                assert evidence in "\n".join(row["content"] for row in messages)
            return super().render_fixture_member(role, messages, **kwargs)

    source = compose_first_pass_java(
        EvidenceRouter(), {**SPEC, "side": "CLIENT"},
        [{"role": "user", "content": evidence}],
    )
    assert "onInitializeClient" in source


@pytest.mark.parametrize("grouped", [False, True])
def test_first_pass_builds_complete_java_from_typed_metadata_and_fixed_source(monkeypatch, grouped):
    monkeypatch.setenv("MMM_PROGRESSIVE_BUILDS", "1" if grouped else "0")
    router = RecordingJavaRouter()
    assert can_compose_first_pass_java(SPEC)
    source = compose_first_pass_java(router, SPEC, [], source_context=())
    assert source.startswith("package example.client;\n\npublic class Gate {")
    assert source.count("public boolean isReady() {") == 1
    assert source.count("return true;") == 1
    assert source.rstrip().endswith("}")
    expected = [
        "submit_java_construction_plan_imports_count",
        *(["submit_java_construction_plan_scalar_superclass_interfaces"] if grouped else [
            "submit_java_construction_plan_superclass",
            "submit_java_construction_plan_interfaces",
        ]),
        "submit_java_construction_plan_units_count",
        *(["submit_java_construction_plan_units_1_value_scalar_kind_name_purpose"] if grouped else [
            "submit_java_construction_plan_units_1_value_kind",
            "submit_java_construction_plan_units_1_value_name",
            "submit_java_construction_plan_units_1_value_purpose",
        ]),
        "submit_java_declaration_1",
    ]
    assert _data_names(router) == expected
    assert _source_names(router) == ["submit_java_implementation_1"]
    assert router.source_calls[0][1]["prefix"] == "public boolean isReady() {\n"


def test_failed_source_is_never_replayed_or_regenerated():
    router = RecordingJavaRouter(fail_on="submit_java_implementation_1")
    with pytest.raises(RuntimeError, match="synthetic model failure"):
        compose_first_pass_java(router, SPEC, [])
    assert _source_names(router) == ["submit_java_implementation_1"]
    assert _data_names(router).count("submit_java_declaration_1") == 1


def test_failed_metadata_is_not_retried_as_raw_java():
    router = RecordingJavaRouter(fail_on="submit_java_declaration_1")
    with pytest.raises(RuntimeError, match="synthetic model failure"):
        compose_first_pass_java(router, SPEC, [])
    assert _data_names(router).count("submit_java_declaration_1") == 1
    assert router.source_calls == []


def test_fragment_target_does_not_claim_a_complete_class_boundary():
    assert not can_compose_first_pass_java({
        **SPEC, "java_prefix": "public class Surrounding {",
    })


def test_target_identity_must_match_declared_source_path():
    assert not can_compose_first_pass_java({
        **SPEC,
        "bindings": {**SPEC["bindings"], "class_name": "Other"},
    })


def test_host_owns_class_identity_and_model_only_selects_member_metadata():
    router = RecordingJavaRouter()
    source = compose_first_pass_java(router, SPEC, [])
    assert "package example.client;" in source
    assert "public class Gate {" in source
    assert all("declaration" not in schema["properties"]
               for _, schema in router.data_calls)
    assert "name" not in dict(router.data_calls)["submit_java_declaration_1"]["properties"]


def test_superclass_interfaces_and_imports_are_rendered_by_host():
    router = RecordingJavaRouter(
        imports=["java.util.List", "java.util.Map"],
        superclass="BaseScreen",
        interfaces="Runnable, AutoCloseable",
    )
    source = compose_first_pass_java(router, SPEC, [])
    assert source.startswith(
        "package example.client;\n\nimport java.util.List;\n"
        "import java.util.Map;\n\npublic class Gate "
    )
    assert "extends BaseScreen implements Runnable, AutoCloseable {" in source
    assert _data_names(router)[:3] == [
        "submit_java_construction_plan_imports_count",
        "submit_java_construction_plan_imports_1",
        "submit_java_construction_plan_imports_2",
    ]


def test_invalid_superclass_clause_is_rejected_before_member_generation():
    router = RecordingJavaRouter(superclass="BaseScreen\npublic class Wrong")
    with pytest.raises(ValueError, match="JAVA_FIRST_PASS_TYPE_REFERENCE_INVALID"):
        compose_first_pass_java(router, SPEC, [])
    assert router.source_calls == []
    assert "submit_java_declaration_1" not in _data_names(router)


def test_host_assembles_only_valid_deduplicated_import_references():
    imports = _assemble_java_imports([
        "java.util.List",
        "java.util.Map",
        "import java.util.List;",
        "import net.minecraft.client.gui.screens.Screen; import java.util.Set;",
        "static java.util.Collections.emptyList",
        "net.minecraft.world.entity.*",
        "package unrelated;",
        "public class Oops {",
        "",
    ])
    assert imports.splitlines() == [
        "import java.util.List;",
        "import java.util.Map;",
        "import net.minecraft.client.gui.screens.Screen;",
        "import java.util.Set;",
        "import static java.util.Collections.emptyList;",
        "import net.minecraft.world.entity.*;",
    ]


def test_invalid_import_suggestion_cannot_inject_java_or_trigger_retry():
    router = RecordingJavaRouter(imports=["public class Injected {}", "java.util.List"])
    source = compose_first_pass_java(router, SPEC, [])
    assert "public class Injected" not in source
    assert "import java.util.List;" in source
    assert _data_names(router).count("submit_java_construction_plan_imports_count") == 1
    assert _source_names(router) == ["submit_java_implementation_1"]


def test_client_entrypoint_is_host_owned_and_not_redeclared_by_model():
    router = RecordingJavaRouter()
    client = {**SPEC, "side": "CLIENT"}
    source = compose_first_pass_java(router, client, [])
    assert "public final class Gate implements net.fabricmc.api.ClientModInitializer {" in source
    assert "boolean mmmMember1()" in source
    assert source.count("void onInitializeClient()") == 1
    assert "    mmmMember1();" in source
    assert _source_names(router) == [
        "submit_java_implementation_1",
        "submit_java_entrypoint_source",
    ]
    assert not any("superclass" in name or "interfaces" in name
                   for name in _data_names(router) if name.startswith("submit_java_construction_plan_"))


@pytest.mark.parametrize("plain_header", [False, True])
def test_host_mode_owns_imports_entrypoint_and_all_behavior_registrars(plain_header):
    import hashlib

    behaviors = [
        {"behavior_id": "alien.spawn", "intent": "Register alien spawn", "effects": "spawn"},
        {"behavior_id": "alien.attack", "intent": "Register alien attack", "effects": "attack"},
    ]

    class HostRouter(RecordingJavaRouter):
        def __init__(self):
            super().__init__(units=[])

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "submit_java_construction_plan_count":
                self.data_calls.append((data_name, parameters))
                return {"count": 0}
            if data_name.startswith("submit_java_declaration_"):
                self.data_calls.append((data_name, parameters))
                return {"visibility": "private", "static": False,
                        "return_type": "void", "type_parameters": "",
                        "parameters": [], "throws": [], "annotations": []}
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

        def render_fixture_member(self, role, messages, *, data_name, source_frame):
            self.source_calls.append((data_name, source_frame))
            assert data_name.startswith("submit_java_implementation_")
            import json
            scoped = json.loads(messages[-1]["content"])
            if scoped["member_role"] == "register_callback":
                handler = scoped["handler_signature"].split("(")[0].split()[-1]
                implementation = "this." + handler + "();"
            else:
                implementation = 'System.out.println("behavior implemented");'
            return source_frame["prefix"] + implementation + source_frame["suffix"]

    router = HostRouter()
    spec = {**SPEC, "bindings": {**SPEC["bindings"],
        "request_feature_entrypoint": True}}
    source = compose_first_pass_java(router, spec, [],
        construction_context={"symbols": {}, "authoring_contract": {
            "host_requirements": {"java_class_header": "plain"} if plain_header else {}
        }},
        behaviors=behaviors)
    assert source.count("void onInitialize()") == 1
    assert "implements net.fabricmc.api.ModInitializer" in source
    assert len(router.source_calls) == 2 * len(behaviors)
    # The host knows every required callback and handler: no model-selected
    # speculative fields, helper names or meta-purpose planning pages.
    assert not any(name.startswith("submit_java_construction_plan")
                   for name in _data_names(router))
    assert "mmmMember1" not in source
    assert "submit_java_entrypoint_source" not in _source_names(router)
    assert all("imports" not in name for name in _data_names(router))
    for item in behaviors:
        method = ("registerBehavior"
                  + hashlib.sha256(item["behavior_id"].encode()).hexdigest()[:20])
        handler = ("handleBehavior"
                   + hashlib.sha256(item["behavior_id"].encode()).hexdigest()[:20])
        assert ("private void " + method + "()") in source
        assert ("private void " + handler + "()") in source
        assert ("this." + method + "();") in source
        assert ("this." + handler + "();") in source


def test_host_mode_rejects_missing_required_behavior_scope():
    router = RecordingJavaRouter(units=[])
    spec = {**SPEC, "bindings": {**SPEC["bindings"],
        "request_feature_entrypoint": True}}
    with pytest.raises(ValueError, match="JAVA_HOST_BEHAVIOR_COVERAGE_MISSING"):
        compose_first_pass_java(router, spec, [],
            construction_context={"symbols": {}, "authoring_contract": {}},
            behaviors=[])


def test_host_body_payload_does_not_duplicate_full_verified_source():
    import json

    class ScopedRouter(RecordingJavaRouter):
        def __init__(self):
            super().__init__(units=[])
            self.captured_bodies = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "submit_java_construction_plan_count":
                return {"count": 0}
            if data_name.startswith("submit_java_declaration_"):
                return {"visibility": "private", "static": False,
                        "return_type": "void", "type_parameters": "",
                        "parameters": [], "throws": [], "annotations": []}
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

        def render_fixture_member(self, role, messages, *, data_name, source_frame):
            self.captured_bodies.append(list(messages))
            return source_frame["prefix"] + " return; " + source_frame["suffix"]

    evidence_marker = "VERIFIED_API_SIGNATURES_ARE_PRESENT_ONLY_ONCE"
    evidence = json.dumps({
        "inspected_target_api": evidence_marker + ("A" * 18000),
        "materialized_project_source": "B" * 18000,
    })
    router = ScopedRouter()
    spec = {**SPEC, "bindings": {
        **SPEC["bindings"], "request_feature_entrypoint": True,
    }}
    behaviors = [{"behavior_id": "ship.build", "intent": "Place a verified ship part"}]
    compose_first_pass_java(
        router, spec, [{"role": "user", "content": evidence}],
        construction_context={"symbols": {}, "authoring_contract": {}},
        behaviors=behaviors,
    )
    assert len(router.captured_bodies) == 2
    for messages in router.captured_bodies:
        payload = "\n".join(item["content"] for item in messages)
        assert payload.count(evidence_marker) == 1
        assert len(payload) < len(evidence) + 6000
        scoped_task = json.loads(messages[-1]["content"])
        assert scoped_task["assigned_behavior"]["behavior_id"] == "ship.build"
        assert "prerequisite_source" not in scoped_task
        assert "feature_work_order" not in scoped_task
    assert {json.loads(m[-1]["content"])["member_role"]
            for m in router.captured_bodies} == {
                "implement_callback_effects", "register_callback"}



def test_member_body_scope_keeps_verified_api_without_unrelated_behaviors():
    import json

    from minecraft_mod_ai.first_pass_java_source import (
        _scope_host_implementation_messages,
    )
    own = {"behavior_id": "ship.build", "intent": "Assemble ship",
           "effects": "Add section", "state_reads": ["sections"],
           "state_writes": ["sections"]}
    other = {"behavior_id": "ship.trade", "intent": "Trade resources",
             "effects": "Buy upgrades", "state_reads": ["credits"],
             "state_writes": ["credits"]}
    original = {"requirement": "Assemble ship and trade resources",
                "original_feature_goal": "Assemble ship and trade resources",
                "assigned_behaviors": [own, other],
                "inspected_target_api": {"exact_constructor": "VERIFIED_CONSTRUCTOR"},
                "materialized_project_source": ["VERIFIED_EXISTING_SOURCE"],
                "feature_work_order": {
                    "behavior_ids": ["ship.build", "ship.trade"],
                    "intents": ["Assemble ship", "Trade resources"],
                    "effects": ["Add section", "Buy upgrades"],
                    "state_reads": ["sections", "credits"],
                    "state_writes": ["sections", "credits"],
                    "target": {"minecraft_version": "26.2"},
                }}
    baseline = [{"role": "system", "content": "Implement verified APIs"},
                {"role": "user", "content": json.dumps(original)}]
    scoped = _scope_host_implementation_messages(
        baseline, behavior=own, purpose="Implement building game effects")
    view = json.loads(scoped[-1]["content"])
    assert view["requirement"] == "Implement building game effects"
    assert view["assigned_behaviors"] == [own]
    assert view["feature_work_order"]["behavior_ids"] == ["ship.build"]
    assert view["feature_work_order"]["state_writes"] == ["sections"]
    assert view["inspected_target_api"] == original["inspected_target_api"]
    assert view["materialized_project_source"] == original["materialized_project_source"]
    assert json.loads(baseline[-1]["content"]) == original


def test_java_field_metadata_repeated_host_symbol_is_parsed_as_a_type():
    # Exact response observed in the production MiMo 9B completion:
    # { "visibility":"private", "static":false, "final":false,
    #   "type":"int mmmMember1" }.
    from minecraft_mod_ai.first_pass_java_declarations import (
        canonicalize_field_type_metadata,
        validate_declaration_metadata,
    )
    parts = {"visibility": "private", "static": False, "final": False,
             "type": "int mmmMember1"}
    parsed = canonicalize_field_type_metadata("field", "mmmMember1", parts)
    assert parsed["type"] == "int"
    assert parts["type"] == "int mmmMember1"  # No mutation of raw model trace.
    validate_declaration_metadata("field", "mmmMember1", parsed, owner="Demo")


def test_body_scope_retains_callable_contracts_of_selected_class_anchors():
    import json

    from minecraft_mod_ai.first_pass_java_source import (
        _scope_host_implementation_messages,
    )

    root, nested, unrelated = "proof.Builder", "proof.Key", "unrelated.Builder"
    records = [
        {"verified_class": root, "members": [{"owner": root, "kind": "METHOD",
            "name": "build", "parameters": [nested], "return_type": "proof.Result"}]},
        {"verified_class": nested, "members": [{"owner": nested, "kind": "CONSTRUCTOR",
            "name": "<init>", "parameters": [], "return_type": nested}]},
        {"verified_class": unrelated, "members": [{"owner": unrelated, "kind": "METHOD",
            "name": "build", "parameters": [], "return_type": "void"}]},
    ]
    payload = {"assigned_behaviors": [{"behavior_id": "one"}], "inspected_target_api": {
        "target_api": [{"owner": root, "kind": "CLASS", "name": "Builder"}],
        "class_members": records,
    }}
    messages = [{"role": "user", "content": json.dumps(payload)}]
    result = _scope_host_implementation_messages(
        messages, behavior={"behavior_id": "one"}, purpose="Build a verified value", for_body=True)
    actual = json.loads(result[0]["content"])["inspected_target_api"]["class_members"]
    assert {record["verified_class"] for record in actual} == {root, nested}
    assert next(record for record in actual if record["verified_class"] == root)["members"][0]["name"] == "build"
    assert payload["inspected_target_api"]["class_members"] == records


def test_java_field_metadata_never_guesses_an_unrelated_identifier():
    from minecraft_mod_ai.first_pass_java_declarations import (
        canonicalize_field_type_metadata,
        validate_declaration_metadata,
    )
    parts = {"visibility": "private", "static": False, "final": False,
             "type": "int wrongName"}
    parsed = canonicalize_field_type_metadata("field", "mmmMember1", parts)
    assert parsed["type"] == "int wrongName"
    from minecraft_mod_ai.java_region_parser import JavaRegionParseError
    with pytest.raises(JavaRegionParseError):
        validate_declaration_metadata("field", "mmmMember1", parsed, owner="Demo")


def test_host_metadata_keeps_full_evidence_once_without_duplicate_task():
    import json

    original_payload = json.dumps({
        "inspected_target_api": "VERIFIED_CLASS_API_" + "A" * 24000,
        "materialized_project_source": "B" * 24000,
        "assigned_behaviors": [],
        "requirement": "Implement one verified readiness method",
    })
    seen = []

    class HostMetadataRouter(RecordingJavaRouter):
        def generate_structured_data(self, role, messages, **kwargs):
            if kwargs["data_name"] == "submit_java_declaration_1":
                seen.append(messages)
            return super().generate_structured_data(role, messages, **kwargs)

    router = HostMetadataRouter()
    source = compose_first_pass_java(
        router, {**SPEC, "side": "COMMON"},
        [{"role": "user", "content": original_payload}],
        construction_context={"symbols": {}, "authoring_contract": {}},
    )
    assert "boolean isReady()" in source
    assert len(seen) == 1
    content = "\n".join(message["content"] for message in seen[0])
    assert content.count("VERIFIED_CLASS_API_") == 1
    assert content.count("materialized_project_source") == 1
    assert len(content) < len(original_payload) + 10000
    unit = json.loads(seen[0][-1]["content"])
    assert unit["current_unit"]["name"] == "isReady"
    assert "prerequisite_source" not in unit
    assert "bindings" not in unit


def test_field_type_echo_is_normalized_in_actual_host_source_path():
    class FieldRouter(RecordingJavaRouter):
        def __init__(self):
            super().__init__(units=[{
                "kind": "field", "name": "count",
                "purpose": "Keep track of the actual event counter",
            }])

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "submit_java_declaration_1":
                return {"visibility": "private", "static": False,
                        "final": False, "type": "int count"}
            assert not data_name.startswith("submit_java_implementation_")
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

        def render_fixture_member(self, role, messages, *, data_name, source_frame):
            assert role == "coder"
            assert data_name == "submit_java_implementation_1"
            assert source_frame["kind"] == "field"
            assert source_frame["host_native_field_grammar"] is True
            assert source_frame["host_native_field_max_initializer_chars"] == 1024
            assert source_frame["prefix"] == "private int count = "
            assert source_frame["suffix"] == ";"
            assert source_frame["empty_value"] == "private int count;"
            return source_frame["empty_value"]

    source = compose_first_pass_java(
        FieldRouter(), {**SPEC, "side": "COMMON"}, [],
        construction_context={"symbols": {}, "authoring_contract": {}},
    )
    assert "private int count;" in source
    assert "int count count" not in source


def test_plain_registry_owner_header_cannot_be_model_invented():
    class PlainHeaderRouter(RecordingJavaRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name == "submit_java_construction_plan_count":
                self.data_calls.append((data_name, parameters))
                return {"count": 1}
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

    router = PlainHeaderRouter(
        superclass="java.lang.Object",
        interfaces="net.minecraft.world.entity.EntityType",
    )
    source = compose_first_pass_java(
        router, SPEC, [],
        construction_context={
            "symbols": {},
            "authoring_contract": {
                "canonical_leaf": "minecraft/entity/registry",
                "host_requirements": {"java_class_header": "plain"},
            },
        },
    )
    assert "public class Gate {" in source
    assert "implements net.minecraft.world.entity.EntityType" not in source
    assert "extends java.lang.Object" not in source
    assert not any("superclass" in name or "interfaces" in name
                   for name in _data_names(router) if name.startswith("submit_java_construction_plan_"))
    assert "return true;" in source


def test_body_member_evidence_is_selected_without_repeating_entire_owners():
    import json

    from minecraft_mod_ai.first_pass_java_source import (
        _scope_host_implementation_messages,
    )
    behavior = {"behavior_id": "combat.attack", "intent": "Fight aliens"}
    unrelated = [{"kind": "METHOD", "owner": "javax.tools.StandardLocation",
                  "name": "locationFor", "parameters": ["java.lang.String"]}]
    required = {"kind": "METHOD", "owner": "net.fabricmc.fabric.api.event.Event",
                "name": "register", "parameters": ["net.fabricmc.fabric.api.event.EventCallback"]}
    owner = required["owner"]
    api = {"target_api": [required],
           "class_members": [
               {"verified_class": owner, "evidence": "actual_target_symbol_index",
                "members": [required, *unrelated] * 30},
               {"verified_class": unrelated[0]["owner"],
                "evidence": "actual_target_symbol_index",
                "members": unrelated * 30},
           ],
           "typed_input_producers": [{"verified_producers": [required]}],
           "source": [{"authority": "materialized_prerequisite_source", "signature": "Demo"}]}
    message = {"role": "user", "content": json.dumps({
        "assigned_behaviors": [behavior], "inspected_target_api": api,
        "materialized_project_source": ["DECLARATIONS_OF_PREVIOUS_CLASS"],
    })}
    full = _scope_host_implementation_messages(
        [message], behavior=behavior, purpose="Register callback")
    body = _scope_host_implementation_messages(
        [message], behavior=behavior, purpose="Register callback", for_body=True)
    original = json.loads(message["content"])["inspected_target_api"]
    evidence = json.loads(body[0]["content"])["inspected_target_api"]
    assert evidence["target_api"] == original["target_api"]
    assert evidence["typed_input_producers"] == original["typed_input_producers"]
    assert evidence["source"] == original["source"]
    assert len(evidence["class_members"]) == 1
    assert all(row["name"] == "register"
               for row in evidence["class_members"][0]["members"])
    assert len(body[0]["content"]) < len(full[0]["content"]) / 2
    assert json.loads(message["content"])["inspected_target_api"] == original



def test_host_source_data_record_generates_real_java_reader_not_model_statements():
    import json
    from minecraft_mod_ai.source_platform_member_units import verify_source_platform_source
    from minecraft_mod_ai.java_region_parser import _parse

    data_ref = "resources_and_ui.data_resources[4]"
    payload = {"groups": ["first", "second"],
               "members": {"first": ["example:thing"]}}
    import hashlib
    source_row = {
        "kind": "registry",
        "purpose": "Ordered domain groups and value membership",
        "production_owner": "authoritative_registry_data",
        "source_requirement_id": "request_0001",
        "source_value": payload,
        "source_value_origin": "materialized_resource",
        "source_value_sha256": hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, allow_nan=False,
            separators=(",", ":")).encode("utf-8")).hexdigest(),
    }

    class DataRouter(RecordingJavaRouter):
        def __init__(self):
            super().__init__(units=[])

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.startswith("select_source_producer_"):
                self.data_calls.append((data_name, parameters))
                return {"producer_kind": "immutable_data"}
            if data_name.startswith("materialize_source_data_"):
                self.data_calls.append((data_name, parameters))
                index = sum(name.startswith("materialize_source_data_")
                            for name, _ in self.data_calls) - 1
                data = {
                    "root_kind": "map", "root_text": "",
                    "nodes": [
                        {"path": "/groups", "kind": "list", "text": ""},
                        {"path": "/groups/0", "kind": "string", "text": "first"},
                        {"path": "/groups/1", "kind": "string", "text": "second"},
                        {"path": "/members", "kind": "map", "text": ""},
                        {"path": "/members/first", "kind": "list", "text": ""},
                        {"path": "/members/first/0", "kind": "string",
                         "text": "example:thing"},
                    ],
                }
                nodes = data["nodes"]
                data["nodes"] = nodes[index * 3:index * 3 + 3]
                data["has_more"] = index * 3 + 3 < len(nodes)
                return data
            if data_name == "submit_java_construction_plan_count":
                return {"count": 0}
            if data_name.startswith("submit_java_declaration_"):
                return {"visibility": "private", "static": False,
                        "return_type": "void", "type_parameters": "",
                        "parameters": [], "throws": [], "annotations": []}
            return super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)

        def render_fixture_member(self, role, messages, *, data_name, source_frame):
            if not data_name.startswith("submit_java_implementation_"):
                raise AssertionError("Unexpected Java source action: " + data_name)
            scoped = json.loads(messages[-1]["content"])
            self.source_calls.append((data_name, source_frame))
            if scoped["member_role"] == "register_callback":
                handler = scoped["handler_signature"].split("(")[0].split()[-1]
                statement = "this." + handler + "();"
            else:
                statement = 'java.lang.System.out.println("handler");'
            return source_frame["prefix"] + statement + source_frame["suffix"]

    spec = {**SPEC, "side": "COMMON", "bindings": {
        **SPEC["bindings"],
        "request_feature_entrypoint": True,
        "source_platform_records_json": json.dumps([
            {"record_ref": data_ref, "record": source_row},
        ]),
    }}
    router = DataRouter()
    source = compose_first_pass_java(
        router, spec, [],
        construction_context={"symbols": {}, "authoring_contract": {}},
        behaviors=[{"behavior_id": "demo.inspect", "intent": "Use resolved source data"}],
    )
    _, root = _parse(source)
    assert not root.has_error
    assert "AuthoredProgram.args()" not in source
    assert "mmmSourceRecordData(String recordRef)" in source
    assert "java.util.Map.ofEntries" in source
    assert verify_source_platform_source(source, spec)["records"][0]["source_present"]
    corrupted = source.replace(
        'this.__mmmSourceData.put("resources_and_ui.data_resources[4]"\x2c',
        'this.__mmmSourceData.put("resources_and_ui.data_resources[0]"\x2c',
    )
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_DATA_MATERIALIZATION_UNVERIFIED"):
        verify_source_platform_source(corrupted, spec)
    # Checksum-backed resources must be host-lowered, never hallucinated by
    # model selection or source-data creation from a prose-only asset label.
    assert not any(name.startswith(("materialize_source_data_",
                                   "select_source_producer_"))
                   for name, _ in router.data_calls)


def test_grouped_plan_rejects_missing_required_field_before_java(monkeypatch):
    monkeypatch.setenv("MMM_PROGRESSIVE_BUILDS", "1")

    class IncompleteRouter(RecordingJavaRouter):
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            result = super().generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters)
            if data_name == "submit_java_construction_plan_scalar_superclass_interfaces":
                del result["interfaces"]
            return result

    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    router = IncompleteRouter()
    with pytest.raises(StructuredOutputValidationError, match="interfaces"):
        compose_first_pass_java(router, SPEC, [])
    assert not router.source_calls
    assert "submit_java_declaration_1" not in _data_names(router)
