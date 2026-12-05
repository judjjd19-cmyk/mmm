"""Typed member bridge regression tests (no raw Java model output)."""
import json
from collections import deque
from types import SimpleNamespace
import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler, parsed_member_inventory
from minecraft_mod_ai.typed_generic_flow import iterable_element_type, validate_receiver_arguments
from minecraft_mod_ai.construction_operation_contracts import result_fits
from minecraft_mod_ai.model_router import ModelRouter


def cls(name, **kw):
    return {"kind": "CLASS", "owner": name, "name": name.rsplit(".", 1)[-1],
            "access": 1, "superclass": "java.lang.Object" if name != "java.lang.Object" else "",
            "interfaces": [], **kw}


def test_callback_scope_exposes_source_values_without_lifecycle_commands():
    link = "linkSourceRecord" + "1" * 20
    read = "linkSourceRecord" + "2" * 20
    producer = "produceSourcePart" + "3" * 20
    declarations, headers = parsed_member_inventory(
        "package example; public class Host {"
        "private void " + link + "() { Source." + producer + "(); }"
        "private int " + read + "(int input) { return input; }"
        "private static class Source { private static void " + producer + "() {} }"
        "}")
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    frame = {"kind": "method", "prefix": "private boolean matches() {", "suffix": "}",
             "host_behavior_contract": {"behavior_id": "callback"}}

    symbols, _, _ = compiler.scope([], frame, owner="Host", declarations=declarations,
                                  class_headers=headers)
    names = {row["name"] for row in symbols.values()}
    assert read in names
    assert not {link, producer} & names


def node(key, op, type_, refs=(), **attrs):
    return {"node_id": key, "op": op, "typed_result": type_, "input_refs": list(refs),
            "attributes": attrs}


def test_static_callback_connects_the_inspected_receiver_and_argument():
    from minecraft_mod_ai.host_typed_callback import CallbackTypedBackend

    trigger = "example.Trigger"
    world = "example.World"
    host = "example.Host"
    snapshot = trigger + "#readWorld()"
    publish = host + "#publish(" + world + ")"
    unrelated = host + "#updateUnsafe(" + world + ")"
    symbols = {name: cls(name) for name in ("java.lang.Object", trigger, world, "example.Wrong")}
    symbols[snapshot] = {
        "kind": "METHOD", "owner": trigger, "name": "readWorld",
        "parameters": [], "return_type": world, "access": 1, "static": False,
    }
    declarations = [
        {"kind": "method", "owner": "Host", "name": "publish",
         "signature": "private static void publish(example.World world)"},
        {"kind": "method", "owner": "Host", "name": "updateUnsafe",
         "signature": "private void updateUnsafe(example.World world)"},
    ]

    class Router:
        calls = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                slot = prompt["slot_context"]["node_id"]
                self.calls += 1
                if self.calls == 1:
                    return {"action": "call", "node_id": slot, "purpose": "Publish the world snapshot"}
                if self.calls == 2:
                    assert prompt["slot_context"]["consumers"][0]["expected_type"] == world
                    return {"action": "call", "node_id": slot, "purpose": "Read the event's world"}
                assert self.calls == 3
                return {"action": "complete", "purpose": "Published the observed world"}
            if data_name == "construction_operation_bind":
                possible = [branch["properties"].get("symbol_ref", {}).get("const")
                            for branch in parameters["oneOf"]]
                assert unrelated not in possible
                key = publish if self.calls == 1 else snapshot
                assert key in possible
                return {"action": "api", "symbol_ref": key, "intended_contribution": "Publish the observed world",
                        "input_purposes": ["The event's world" if self.calls == 1 else "The actual event parameter"]}
            assert data_name == "construction_operation_api_operand"
            validator = Draft202012Validator(parameters)
            assert prompt["signature_inputs"][0]["role"] == "receiver"
            assert set(prompt["construction_state"]) == {"phase", "revision", "graph"}
            assert "api_candidates" not in prompt and "authoring_contract" not in prompt
            assert not validator.is_valid({"value_ref": "parameter:wrong"})
            assert not validator.is_valid({"value_ref": host})
            assert validator.is_valid({"value_ref": "parameter:event"})
            return {"value_ref": "parameter:event"}

    compiler = HostTypedMemberCompiler(symbols, outer_owner=host,
                                       target_path="src/main/java/example/Host.java")
    frame = {"kind": "method", "prefix": "private static boolean onEvent(example.Trigger event, example.Wrong wrong) {\n",
             "suffix": "\n}", "host_behavior_contract": {"effects": "Publish the world snapshot"}}
    result = CallbackTypedBackend(compiler, owner="Host", declarations=declarations).effect(
        Router(), [], data_name="event", frame=frame, receipt=True)
    assert "Host.publish(event.readWorld());" in result
    assert "return __mmmTypedEffectApplied;" in result


def test_block_plans_typed_statements_with_host_allocated_references():
    class Router:
        step = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                self.step += 1
                if self.step == 2:
                    assert prompt["slot_context"]["node_id"].startswith("operand_")
                    assert prompt["slot_context"]["local_purpose"] == "Publish the event using its registered sink"
                    assert not Draft202012Validator(parameters).is_valid({
                        "action": "literal", "node_id": prompt["slot_context"]["node_id"], "purpose": "7",
                    })
                if self.step <= 2:
                    return {"action": "block" if self.step == 1 else "call",
                            "node_id": prompt["slot_context"]["node_id"], "purpose": "Publish an event"}
                return {"action": "complete", "purpose": "Published the event"}
            if data_name == "construction_operation_bind":
                return {"action": "write"}
            if data_name == "construction_block_size":
                return {"count": 1}
            assert data_name == "construction_block_statement_page"
            assert not Draft202012Validator(parameters).is_valid({
                "purposes": ["Publish again", "Invent another node"],
            })
            return {"purposes": ["Publish the event using its registered sink"]}

    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
                                       outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    result = compiler.author(Router(), [], data_name="effect", owner="Host",
        frame={"kind": "method", "prefix": "private static void emit() {\n", "suffix": "\n}"},
        purpose="Publish an event", declarations=[{"kind": "method", "owner": "Host",
            "name": "publish", "signature": "private static void publish()"}])
    assert result.count("Host.publish();") == 1


def test_source_owner_allows_local_setup_but_requires_effect_for_completion():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations

    delivery = java_api_declarations(
        "package example; public class Delivery { public static void register() {} }",
        path="src/main/java/example/Delivery.java",
    )
    frame = {
        "kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[0]#part0",
        "host_source_producer_owner": "Publisher",
        "host_verified_prerequisite_api": [delivery],
    }

    class Router:
        selected = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                slot = prompt["slot_context"]["node_id"]
                self.selected += 1
                assert self.selected == 1, "Review the bound effect before asking for another operation"
                assert Draft202012Validator(parameters).is_valid({
                    "action": "declare", "node_id": slot, "purpose": "Declare an available set",
                })
                assert not Draft202012Validator(parameters).is_valid({
                    "action": "complete", "purpose": "No effect yet",
                })
                return {"action": "call", "node_id": slot, "purpose": "Register the delivery"}
            if data_name == "construction_source_effect_coverage":
                assert prompt["checked_member"].count("example.Delivery.register();") == 1
                assert not Draft202012Validator(parameters).is_valid({"action": "call"})
                return {"action": "complete"}
            assert data_name == "construction_operation_bind"
            register = next(branch["properties"]["symbol_ref"]["const"]
                            for branch in parameters["oneOf"]
                            if "#register(" in branch["properties"].get("symbol_ref", {}).get("const", ""))
            return {"action": "api", "symbol_ref": register,
                    "intended_contribution": "Register the delivery", "input_purposes": []}

    router = Router()
    compiler = HostTypedMemberCompiler(
        {"java.lang.Object": cls("java.lang.Object")}, outer_owner="example.Host",
        target_path="src/main/java/example/Host.java", prerequisites=[delivery],
    )
    result = compiler.author(router, [], data_name="delivery", owner="Publisher", frame=frame,
                             purpose="Register the delivery", require_effect=True)
    assert result.count("example.Delivery.register();") == 1
    assert router.selected == 1


def test_source_owner_can_use_the_same_api_for_distinct_inputs():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations

    delivery = java_api_declarations(
        "package example; public class Delivery { public static void register(String name) {} }",
        path="src/main/java/example/Delivery.java",
    )

    class Router:
        effect = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                self.effect += 1
                assert self.effect <= 2
                if self.effect == 2:
                    assert prompt["slot_context"]["local_purpose"] == "Register the second name"
                return {"action": "call", "node_id": prompt["slot_context"]["node_id"],
                        "purpose": "Register the delivery"}
            if data_name == "construction_source_effect_coverage":
                assert "example.Delivery.register(first);" in prompt["checked_member"]
                if "example.Delivery.register(second);" in prompt["checked_member"]:
                    return {"action": "complete"}
                return {"action": "append_missing", "purpose": "Register the second name"}
            if data_name == "construction_operation_bind":
                symbol = next(branch["properties"]["symbol_ref"]["const"]
                              for branch in parameters["oneOf"] if "symbol_ref" in branch["properties"]
                              and "const" in branch["properties"]["symbol_ref"])
                return {"action": "api", "symbol_ref": symbol,
                        "intended_contribution": "Register this input", "input_purposes": ["The input name"]}
            assert data_name == "construction_operation_api_operand"
            return {"value_ref": "parameter:first" if self.effect == 1 else "parameter:second"}

    compiler = HostTypedMemberCompiler({name: cls(name) for name in ("java.lang.Object", "java.lang.String")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java", prerequisites=[delivery])
    frame = {"kind": "method", "prefix": "private static void produce(String first, String second) {\n",
             "suffix": "\n}", "host_single_source_record": "source[0]",
             "host_source_producer_owner": "Publisher", "host_verified_prerequisite_api": [delivery]}
    result = compiler.author(Router(), [], data_name="delivery", owner="Publisher", frame=frame,
                             purpose="Register both names", require_effect=True)
    assert "example.Delivery.register(first);" in result
    assert "example.Delivery.register(second);" in result


def test_source_coverage_extension_does_not_reappend_a_call_with_new_operand_ids():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations

    delivery = java_api_declarations(
        "package example; public class Delivery { public static int register(int key) { return key; } "
        "public static void publish() {} }", path="src/main/java/example/Delivery.java")

    class Router:
        attempts = 0
        reviews = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                self.attempts += 1
                assert self.attempts <= 3
                if self.attempts == 3:
                    assert "CONSTRUCTION_SOURCE_CALL_REPEATED" in json.dumps(prompt)
                return {"action": "call", "node_id": prompt["slot_context"]["node_id"],
                        "purpose": "Register the key" if self.attempts < 3 else "Publish the snapshot"}
            if data_name == "construction_operation_bind":
                method = "#register(" if self.attempts < 3 else "#publish("
                found = next(branch["properties"]["symbol_ref"]["const"] for branch in parameters["oneOf"]
                             if method in branch["properties"].get("symbol_ref", {}).get("const", ""))
                return {"action": "api", "symbol_ref": found, "intended_contribution": "Register the key",
                        "input_purposes": ["Use the actual key parameter"] if self.attempts < 3 else []}
            if data_name == "construction_operation_api_operand":
                return {"value_ref": "parameter:key"}
            assert data_name == "construction_source_effect_coverage"
            self.reviews += 1
            assert prompt["checked_member"].count("example.Delivery.register(key);") == 1
            if self.reviews == 1:
                return {"action": "append_missing", "purpose": "Publish the snapshot"}
            assert "example.Delivery.publish();" in prompt["checked_member"]
            return {"action": "complete"}

    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java", prerequisites=[delivery])
    frame = {"kind": "method", "prefix": "private static void produce(int key) {\n",
             "suffix": "\n}", "host_single_source_record": "source[0]",
             "host_source_producer_owner": "Publisher", "host_verified_prerequisite_api": [delivery]}
    router = Router()
    result = compiler.author(router, [], data_name="publish", owner="Publisher", frame=frame,
                             purpose="Register the key once and publish a snapshot", require_effect=True)
    assert router.attempts == 3 and router.reviews == 2
    assert result.count("example.Delivery.register(key);") == 1
    assert result.count("example.Delivery.publish();") == 1


def test_source_owner_stall_does_not_repeat_an_identical_symbol_frontier(monkeypatch):
    from minecraft_mod_ai import construction_author
    from minecraft_mod_ai.generation_source_recovery import SourceDependencyFailure

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {}

    scopes = []

    def repeat_question(router, task, context):
        scopes.append(context["symbols"])
        for _ in range(2):
            router.generate_structured_data("coder", [], data_name="unchanged", parameters={})

    monkeypatch.setattr(construction_author, "author_task_operations", repeat_question)
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    frame = {"kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
             "host_single_source_record": "source[0]", "host_source_producer_owner": "Publisher"}
    with pytest.raises(SourceDependencyFailure) as exc:
        compiler.author(Router(), [], data_name="producer", frame=frame, owner="Publisher",
                        purpose="Publish a live value", require_effect=True)
    assert exc.value.code == "SOURCE_MEMBER_EFFECT_AUTHORING_STALLED"
    assert exc.value.atomic_ref == "source[0]"
    assert "CONSTRUCTION_TYPED_DECISION_NO_PROGRESS" in exc.value.detail
    assert len(scopes) == 1


@pytest.mark.parametrize(("receiver_op", "receiver_type", "attributes", "failure"), [
    ("parameter", "example.Wrong", {"name": "other"}, "CONSTRUCTION_RECEIVER_TYPE"),
    ("literal", "example.Input", {"value": None}, "CONSTRUCTION_NULL_RECEIVER"),
])
def test_partial_graph_checks_known_receivers_with_an_open_argument(
        receiver_op, receiver_type, attributes, failure):
    from minecraft_mod_ai.construction_task import ConstructionTask
    from minecraft_mod_ai.java_operation_ir import JavaOperations

    host, input_type, wrong = "example.Host", "example.Input", "example.Wrong"
    target = "src/main/java/example/Host.java"
    member, method = host + "#run(" + wrong + ")", input_type + "#apply(int)"
    symbols = {name: cls(name) for name in ("java.lang.Object", host, input_type, wrong)}
    symbols[member] = {"kind": "METHOD", "owner": host, "name": "run", "access": 9,
                       "static": True, "return_type": "void",
                       "parameters": [{"name": "other", "type": wrong}]}
    symbols[method] = {"kind": "METHOD", "owner": input_type, "name": "apply", "access": 1,
                       "static": False, "return_type": "void", "parameters": ["int"]}
    task = ConstructionTask("test", ("test",), "logic", "Run registered action",
                            target_path=target, owner_symbol=member, output_symbols=(member,),
                            allowed_writes=(target,))
    graph = [node("call", "call", "void", ["receiver", "unresolved"], symbol_ref=method),
             node("receiver", receiver_op, receiver_type, **attributes)]
    with pytest.raises(ValueError, match=failure):
        JavaOperations(task, graph, symbols, partial=True)


@pytest.mark.parametrize(("child", "refs", "diagnostic"), [
    (node("value", "declare", "int", name="season"), ["value", "pending_case"],
     "CONSTRUCTION_EXPRESSION_REQUIRED: value"),
    (node("value", "literal", "int", value=7), ["pending_selector", "value"],
     "CONSTRUCTION_STATEMENT_REQUIRED: value"),
    (node("value", "literal", "short", value=7), ["value", "pending_case"],
     "CONSTRUCTION_SWITCH_TYPE"),
])
def test_partial_switch_validates_an_existing_operand_before_accepting_the_other_hole(child, refs, diagnostic):
    from minecraft_mod_ai.construction_task import ConstructionTask
    from minecraft_mod_ai.java_operation_ir import JavaOperations

    target, owner, member = "src/main/java/example/Host.java", "example.Host", "example.Host#produce()"
    symbols = {owner: cls(owner), member: {
        "kind": "METHOD", "owner": owner, "name": "produce",
        "static": True, "return_type": "void", "parameters": [],
    }}
    task = ConstructionTask("switch", ("source",), "logic", "Dispatch the registered season",
                            target_path=target, owner_symbol=member, output_symbols=(member,),
                            allowed_writes=(target,))
    switch = node("dispatch", "switch", "void", refs, selector_type="int", cases=[{"kind": "default"}])
    with pytest.raises(ValueError, match=diagnostic) as caught:
        JavaOperations(task, [child, switch], symbols, partial=True)
    assert caught.value.node_id == "dispatch"


@pytest.mark.parametrize("missing_argument", [0, 1, 2])
@pytest.mark.parametrize("writable", [False, True], ids=["static-registry", "writable-registry"])
def test_native_registration_requires_actual_registry_key_and_value(missing_argument, writable):
    from minecraft_mod_ai.construction_operation_contracts import pending_input_contracts
    from minecraft_mod_ai.construction_task import ConstructionTask
    from minecraft_mod_ai.java_operation_ir import JavaOperations

    target, host = "src/main/java/example/Host.java", "example.Host"
    registry = "net.minecraft.core.WritableRegistry" if writable else "net.minecraft.core.Registry"
    string, obj_type = "java.lang.String", "java.lang.Object"
    arguments = (["net.minecraft.resources.ResourceKey", obj_type, "net.minecraft.core.RegistrationInfo"]
                 if writable else [registry, string, obj_type])
    member, register = host + "#publish()", registry + "#register"
    symbols = {name: cls(name) for name in [host, registry, *arguments]}
    symbols[member] = {"kind": "METHOD", "owner": host, "name": "publish", "static": True,
                       "return_type": "void", "parameters": []}
    symbols[register] = {"kind": "METHOD", "owner": registry, "name": "register", "access": 1 if writable else 9,
                         "static": not writable, "return_type": obj_type, "parameters": arguments}
    task = ConstructionTask("registry", ("source",), "logic", "Register the supplied value",
                            target_path=target, owner_symbol=member, output_symbols=(member,),
                            allowed_writes=(target,))
    refs = (["receiver"] if writable else []) + ["first", "second", "third"]
    call = node("effect", "call", obj_type, refs, symbol_ref=register)
    assert all(rows[0]["requires_instance"] for rows in pending_input_contracts(
        [call], symbols[member], symbols).values())
    null = node(refs[missing_argument + int(writable)], "literal", arguments[missing_argument], value=None)
    with pytest.raises(ValueError, match=f"CONSTRUCTION_NULL_ARGUMENT: {missing_argument}$"):
        JavaOperations(task, [null, call], symbols, partial=True)


def test_member_compiler_renders_typed_graph_without_raw_java(monkeypatch):
    from minecraft_mod_ai import construction_author
    calls = []
    def choose_graph(router, task, context):
        calls.append(task.owner_symbol)
        nodes = [node("value", "literal", "int", value=7)]
        context["completion_validator"](nodes)
        return nodes
    monkeypatch.setattr(construction_author, "author_task_operations", choose_graph)
    class Router:
        def generate_java_source(self, *args, **kwargs):
            pytest.fail("raw Java must not be requested")
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    source = compiler.author(Router(), [], data_name="field",
        frame={"kind": "field", "prefix": "private static final int COUNT = ", "suffix": ";"},
        owner="Host", purpose="Supply the checked integer value")
    assert source == "private static final int COUNT = 7;"
    assert len(calls) == 1


@pytest.mark.parametrize(("selector_type", "label", "java_label"), [
    ("int", 7, "7"),
    ("java.lang.String", "ready", '"ready"'),
])
def test_member_compiler_authors_switch_after_reading_declarations(monkeypatch, selector_type, label, java_label):
    frame = {"kind": "method", "prefix": (
        f"public static int select({selector_type} code, int matched, int fallback) {{\n"
    ), "suffix": "\n}"}
    decisions = deque([
        ("construction_operation_next", {"action": "switch", "node_id": "operation_0",
                                         "purpose": "Select the matching result"}),
        ("construction_operation_bind", {"action": "write"}),
        ("construction_switch_selector_type", {"action": "declarations", "query": "", "offset": 0}),
        ("construction_switch_selector_type", {"action": "select_type", "selector_type": selector_type}),
        ("construction_switch_shape", {"value_case_count": 1, "default_case": True}),
        ("construction_switch_label", {"value": label}),
        ("construction_control_operand", {"value_ref": "parameter:code"}),
    ])
    for node_id, op, type_, refs, attrs in (
        ("match_result", "return", "void", ["matched"], {}),
        ("fallback_result", "return", "void", ["fallback"], {}),
        ("matched", "parameter", "int", [], {"name": "matched"}),
        ("fallback", "parameter", "int", [], {"name": "fallback"}),
    ):
        decisions.extend([
            ("construction_operation_next", {"action": op, "node_id": node_id, "purpose": node_id}),
            ("construction_operation_bind", {"action": "write"}),
            ("construction_operation_" + op, {"node_id": node_id, "typed_result": type_,
                                              "input_refs": refs, "attributes": attrs}),
        ])
    decisions.append(("construction_operation_next", {"action": "complete", "purpose": "All cases return"}))

    class RecordedDecisions:
        def generate(self, request):
            expected, choice = decisions.popleft()
            assert request.metadata["mmm_data_page"] == expected
            if choice.get("node_id") in {"match_result", "fallback_result"}:
                user = next(message["content"] for message in reversed(request.messages)
                            if message["role"] == "user")
                slot = json.loads(user)["slot_context"]
                assert slot["node_id"].startswith("operand_")
                assert slot["consumers"][0]["case_label"] == (
                    {"kind": "value", "value": label} if choice["node_id"] == "match_result" else {"kind": "default"})
                choice = {**choice, "node_id": slot["node_id"]}
            return json.dumps(choice)

    router = ModelRouter(profile="t4_local")
    monkeypatch.setattr(router, "_new_text_adapter", lambda *args, **kwargs: RecordedDecisions())
    compiler = HostTypedMemberCompiler({name: cls(name) for name in ("java.lang.Object", "java.lang.String")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    source = compiler.author(router, [], data_name="switch_member", frame=frame,
        owner="Host", purpose="Return matched for the matching case, or fallback otherwise")
    assert source == (frame["prefix"] + f"switch (code) {{\ncase {java_label} -> {{\nreturn matched;\n}}\n"
                      "default -> {\nreturn fallback;\n}\n}" + frame["suffix"])
    assert not decisions


def test_if_binds_boolean_and_branch_roles_without_model_authored_references():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations

    delivery = java_api_declarations(
        "package example; public class Delivery { public static void publish() {} }",
        path="src/main/java/example/Delivery.java")
    seen = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            seen.append(data_name)
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                if seen.count(data_name) == 3:
                    return {"action": "complete", "purpose": "Published only when ready"}
                slot = prompt["slot_context"]
                if seen.count(data_name) == 1:
                    return {"action": "if", "node_id": slot["node_id"], "purpose": "Publish only if ready"}
                assert slot["consumers"][0]["mode"] == "statement"
                assert not Draft202012Validator(parameters).is_valid({
                    "action": "literal", "node_id": slot["node_id"], "purpose": "Insert a value",
                })
                return {"action": "call", "node_id": slot["node_id"], "purpose": "Publish the result"}
            if data_name == "construction_operation_bind":
                return {"action": "write"}
            if data_name == "construction_control_shape":
                return {"has_else": False}
            assert data_name == "construction_control_operand"
            assert prompt["signature_inputs"][0]["allowed_types"] == ["boolean"]
            assert set(prompt["operand_choices"]) == {"compose", "parameter:ready"}
            return {"value_ref": "parameter:ready"}

    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java", prerequisites=[delivery])
    source = compiler.author(Router(), [], data_name="publish_when_ready", owner="Host",
        frame={"kind": "method", "prefix": "public static void produce(boolean ready) {\n", "suffix": "\n}"},
        purpose="Publish when ready")
    assert "if (ready) {\nexample.Delivery.publish();\n}" in source
    assert "construction_operation_if" not in seen


def test_repair_inventory_comes_from_parsed_source():
    rows, headers = parsed_member_inventory(
        "package example; public class Host { private static class Storage { "
        "private static int value = 1; public static int read() { return value; } } }")
    assert set(headers) == {"Host", "Storage"}
    assert {(r["owner"], r["name"]) for r in rows} == {("Storage", "read"), ("Storage", "value")}


def graph_fixture():
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        "java.lang.String": cls("java.lang.String"),
        "java.lang.Integer": cls("java.lang.Integer"),
        "java.lang.Iterable": cls("java.lang.Iterable", type_parameters=["T"]),
        "java.util.Collection": cls("java.util.Collection", interfaces=["java.lang.Iterable"],
            generic_interfaces=["java.lang.Iterable<E>"], type_parameters=["E"]),
        "java.util.List": cls("java.util.List", interfaces=["java.util.Collection"],
            generic_interfaces=["java.util.Collection<E>"], type_parameters=["E"]),
        "java.util.Map": cls("java.util.Map", type_parameters=["K", "V"]),
    }
    nodes = [
        node("items", "parameter", "java.util.List", name="items"),
        node("mapping", "parameter", "java.util.Map", name="mapping"),
        node("key", "literal", "java.lang.String", value="key"),
        node("wrong", "literal", "java.lang.String", value="wrong"),
        node("right", "parameter", "java.lang.Integer", name="right"),
    ]
    declaration = {"parameters": [
        {"name": "items", "type": "java.util.List", "generic_type": "java.util.List<java.lang.String>"},
        {"name": "mapping", "type": "java.util.Map", "generic_type": "java.util.Map<java.lang.String, java.lang.Integer>"},
        {"name": "right", "type": "java.lang.Integer"},
    ]}
    return SimpleNamespace(symbols=symbols, known_types=set(symbols),
        nodes={v["node_id"]: v for v in nodes}, types={v["node_id"]: v["typed_result"] for v in nodes},
        declaration=declaration, assignable=lambda a, b: a == b or b == "java.lang.Object")


def test_iterable_type_follows_inspected_generic_inheritance():
    g = graph_fixture()
    assert iterable_element_type(g, "items") == "java.lang.String"
    g.declaration["parameters"][0].pop("generic_type")
    assert iterable_element_type(g, "items") == "java.lang.Object"


def test_map_receiver_rejects_mismatched_generic_value():
    g = graph_fixture()
    method = {"owner": "java.util.Map", "static": False, "generic_parameters": ["K", "V"]}
    validate_receiver_arguments(g, {"input_refs": ["mapping", "key", "right"]}, method)
    with pytest.raises(ValueError, match="CONSTRUCTION_GENERIC_ARGUMENT_TYPE"):
        validate_receiver_arguments(g, {"input_refs": ["mapping", "key", "wrong"]}, method)


def test_iterable_retrieval_still_checks_array_element_type():
    index = SimpleNamespace(assignable=lambda a,b: a == b or (a,b) == ("java.util.List", "java.lang.Iterable"))
    contract = [{"mode": "expression", "required_shape": "iterable", "expected_element_type": "java.lang.String"}]
    assert result_fits("java.util.List", contract, index)
    assert result_fits("java.lang.String[]", contract, index)
    assert not result_fits("java.lang.Integer[]", contract, index)
    assert not result_fits("java.lang.String", contract, index)


@pytest.mark.parametrize(("op", "symbol", "inputs", "result_type", "expected"), [
    ("call", "static", ["x"], "long", "return sample.Probe.twice(((long) x));"),
    ("call", "instance", ["outer", "x"], "long", "return outer.add(((long) x));"),
    ("new", "inner", ["outer", "x"], "sample.Probe.Inner",
     "return ((sample.Probe) outer).new Inner(((long) x));"),
    ("new", "plain", ["x"], "sample.Probe.Plain",
     "return new sample.Probe.Plain(((long) x));"),
])
def test_renderer_aligns_formals_after_receiver_and_enclosing_instance(
        op, symbol, inputs, result_type, expected):
    from minecraft_mod_ai.construction_java import render_task_member
    from minecraft_mod_ai.construction_task import ConstructionTask

    owner = "sample.Probe"
    key = owner + "#test(sample.Probe,int)"
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        owner: cls(owner),
        owner + ".Inner": cls(owner + ".Inner", enclosing_owner=owner),
        owner + ".Plain": cls(owner + ".Plain", enclosing_owner=owner),
        key: {"kind": "METHOD", "owner": owner, "name": "test", "access": 9,
              "static": True, "return_type": result_type,
              "parameters": [{"name": "outer", "type": owner}, {"name": "x", "type": "int"}]},
        "static": {"kind": "METHOD", "owner": owner, "name": "twice", "access": 9,
                   "static": True, "parameters": ["long"], "return_type": "long"},
        "instance": {"kind": "METHOD", "owner": owner, "name": "add", "access": 1,
                     "static": False, "parameters": ["long"], "return_type": "long"},
        "inner": {"kind": "CONSTRUCTOR", "owner": owner + ".Inner", "name": "<init>",
                  "access": 1, "parameters": ["long"], "return_type": "void",
                  "enclosing_instance_type": owner},
        "plain": {"kind": "CONSTRUCTOR", "owner": owner + ".Plain", "name": "<init>",
                  "access": 1, "parameters": ["long"], "return_type": "void"},
    }
    task = ConstructionTask("test_renderer", ("renderer",), "logic", "Return a typed call",
                            target_path="src/main/java/sample/Probe.java", owner_symbol=key)
    nodes = [node("outer", "parameter", owner, name="outer"), node("x", "parameter", "int", name="x")]
    nodes = [n for n in nodes if n["node_id"] in inputs]
    nodes.extend([node("call", op, result_type, inputs, symbol_ref=symbol),
                  node("result", "return", "void", ["call"])])
    assert render_task_member(task, nodes, symbols, body_only=True, host_source=True) == expected


@pytest.mark.parametrize("ending", ["", " {", " { ... }"])
def test_class_header_forms_preserve_exact_owner_in_typed_scope(ending):
    symbols = {
        "java.lang.Object": cls("java.lang.Object"),
        "example.Base": cls("example.Base"),
        "example.Listener": cls("example.Listener"),
    }
    compiler = HostTypedMemberCompiler(symbols, outer_owner="example.Host",
        target_path="src/main/java/example/Host.java")
    frame = {"kind": "method", "prefix": "public int read() {\n", "suffix": "\n}"}
    result, key, _ = compiler.scope([], frame, owner="Host", class_headers={
        "Host": {"declaration": "public final class Host extends example.Base implements example.Listener" + ending},
        "Nested": {"declaration": "private static class Nested"},
    })
    assert key == "example.Host#read()"
    assert result["example.Host"]["superclass"] == "example.Base"
    assert result["example.Host"]["interfaces"] == ["example.Listener"]
    assert result["example.Host.Nested"]["access"] == 2


@pytest.mark.parametrize("header", [
    "public class Wrong",
    "public class Host {} class Other",
    "public class Host { int injected; }",
    "public class Host implements",
])
def test_invalid_class_header_cannot_enter_typed_scope(header):
    from minecraft_mod_ai.host_typed_member_author import _parse_class_header
    with pytest.raises(ValueError):
        _parse_class_header(header, "Host")


def test_materialized_prerequisite_and_state_abi_reach_real_retrieval_index():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations, inspected_prerequisite_symbols
    from minecraft_mod_ai.host_typed_state_access import state_access_contract, verified_state_accessor_symbols
    from minecraft_mod_ai.construction_retrieval import ConstructionEvidenceIndex

    page = java_api_declarations(
        "package sample; public class AuthoredStateModel {"
        "private static int value; public static int getState() { return value; }"
        "public static int readState_count() { return value; }"
        "public static void writeState_count(int next) { value = next; } }",
        path="src/main/java/sample/AuthoredStateModel.java")
    contracts = state_access_contract([page], state_owners={"count": "global"})
    owner = "sample.AuthoredStateModel"
    assert inspected_prerequisite_symbols([page])[owner]["name"] == "AuthoredStateModel"
    state_symbols = verified_state_accessor_symbols(contracts)
    assert state_symbols[owner]["name"] == "AuthoredStateModel"
    assert any(row.get("name") == "writeState_count" for row in state_symbols.values())
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="sample.Host", target_path="src/main/java/sample/Host.java",
        prerequisites=[page], state_contracts=contracts)
    frame = {"kind": "method", "prefix": "public int value() {\n", "suffix": "\n}",
             "host_state_access": contracts}
    symbols, key, _ = compiler.scope([], frame, owner="Host")
    assert symbols[key]["owner"] == "sample.Host"
    index = ConstructionEvidenceIndex(symbols, {}, SimpleNamespace(),
        target_path="src/main/java/sample/Host.java", owner="sample.Host", authoring_contract={})
    assert owner in index.aliases["authoredstatemodel"]
    assert any(symbols[ref].get("name") == "readState_count" for ref in index.by_owner[owner])


def test_legacy_class_lookup_uses_real_owner_without_inventing_symbols():
    from minecraft_mod_ai.construction_retrieval import ConstructionEvidenceIndex

    owners = ("sample.one.Shared", "sample.two.Shared", "sample.Outer$Nested")
    symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1} for owner in owners}
    original = {key: dict(value) for key, value in symbols.items()}
    index = ConstructionEvidenceIndex(symbols, {}, SimpleNamespace(),
        target_path="src/main/java/sample/Host.java", owner="sample.Host", authoring_contract={})
    assert index.aliases["shared"] == set(owners[:2])
    assert index.aliases["nested"] == {owners[2]}
    assert index.aliases["sample.outer.nested"] == {owners[2]}
    assert symbols == original


@pytest.mark.parametrize("behavior,expected", [
    (None, {"readState_first", "writeState_first", "readState_second", "writeState_second"}),
    ({"behavior_id": "empty", "state_reads": [], "state_writes": []}, set()),
    ({"behavior_id": "read", "state_reads": ["first"], "state_writes": []}, {"readState_first"}),
    ({"behavior_id": "write", "state_reads": [], "state_writes": ["second"]}, {"readState_second", "writeState_second"}),
])
@pytest.mark.parametrize("expanded", [False, True])
def test_typed_scope_matches_behavior_state_provenance(behavior, expected, expanded):
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.host_typed_state_access import state_access_contract, validate_behavior_state_provenance
    from minecraft_mod_ai.construction_retrieval import ConstructionEvidenceIndex

    owner = "sample.AuthoredStateModel"
    page = java_api_declarations(
        "package sample; public class AuthoredStateModel {"
        "public static int getState() { return 1; }"
        "public static int readState_first() { return 1; }"
        "public static int readState_second() { return 2; }"
        "public static void writeState_first(int value) { }"
        "public static void writeState_second(int value) { } }",
        path="src/main/java/sample/AuthoredStateModel.java")
    contracts = state_access_contract([page])
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="sample.Host", target_path="src/main/java/sample/Host.java",
        prerequisites=[page], state_contracts=contracts)
    frame = {"kind": "method", "prefix": "public int value() {\n", "suffix": "\n}",
             "host_state_access": contracts, "host_behavior_contract": behavior}
    symbols, key, _ = compiler.scope([], frame, owner="Host", expanded=expanded)
    index = ConstructionEvidenceIndex(symbols, {}, SimpleNamespace(),
        target_path="src/main/java/sample/Host.java", owner="sample.Host", authoring_contract={})
    actual = {symbols[ref]["name"] for ref in index.by_owner.get(owner, ())
              if symbols[ref]["kind"] == "METHOD"}
    assert actual == expected
    for method in ("readState_first", "readState_second", "writeState_first", "writeState_second"):
        source = "void check() { " + owner + "." + method + ("(1);" if method.startswith("write") else "();") + " }"
        if method in expected:
            validate_behavior_state_provenance(source, contracts, behavior)
        else:
            with pytest.raises(ValueError, match="JAVA_BEHAVIOR_STATE_PROVENANCE_MISMATCH"):
                validate_behavior_state_provenance(source, contracts, behavior)


def test_unresolved_api_dependency_cycle_rewinds_actual_ancestor():
    from minecraft_mod_ai.construction_feedback import unresolved_api_cycle_parent

    def call(key, symbol, *refs):
        return {"node_id": key, "op": "call", "typed_result": "T",
                "attributes": {"symbol_ref": symbol}, "input_refs": list(refs)}

    def validation(validated, deferred):
        return SimpleNamespace(validated_node_ids=validated, deferred_node_ids=deferred)

    nodes = [call("root", "A#lookup", "middle"),
             call("middle", "B#factory", "missing"),
             call("independent", "A#lookup", "other")]
    candidate = call("missing", "A#lookup", "new-input")
    previous = validation(("independent",), ("root", "middle"))
    assert unresolved_api_cycle_parent(
        nodes, candidate, previous_validation=previous,
        candidate_validation=validation(("independent",), ("root", "middle", "missing")),
    ) == "root"
    # Closed calls and real validation progress are not a dependency stall.
    assert unresolved_api_cycle_parent(
        nodes, candidate, previous_validation=previous,
        candidate_validation=validation(("independent", "missing"), ("root", "middle")),
    ) is None
    # An unrelated completed node must not hide the same unresolved ancestor.
    assert unresolved_api_cycle_parent(
        nodes, candidate, previous_validation=previous,
        candidate_validation=validation(("independent", "other-completed"),
                                        ("root", "middle", "missing")),
    ) == "root"
    # A real newly grounded operand of this candidate is legitimate progress.
    partially_grounded = call("missing", "A#lookup", "new-input", "grounded")
    assert unresolved_api_cycle_parent(
        nodes, partially_grounded, previous_validation=previous,
        candidate_validation=validation(("independent", "grounded"),
                                        ("root", "middle", "missing")),
    ) is None
    sibling = call("unrelated", "A#lookup", "another")
    assert unresolved_api_cycle_parent(
        nodes, sibling, previous_validation=previous,
        candidate_validation=validation(("independent",), ("root", "middle", "unrelated")),
    ) is None


@pytest.mark.parametrize("receiver", ["AuthoredStateModel", "sample.AuthoredStateModel",
                                      "sample /* qualifier */ . AuthoredStateModel"])
def test_behavior_state_provenance_checks_method_references(receiver):
    from minecraft_mod_ai.host_typed_state_access import (
        validate_behavior_state_provenance, validate_host_state_access,
    )
    contracts = [{"owner": "sample.AuthoredStateModel", "methods": [
        {"name": "readState_first"}, {"name": "writeState_second"}]}]
    behavior = {"behavior_id": "reader", "state_reads": ["first"], "state_writes": []}
    read = "void check() { java.util.function.IntSupplier f = " + receiver + "::readState_first; }"
    write = "void check() { java.util.function.IntConsumer f = " + receiver + "::writeState_second; }"
    validate_host_state_access(read, contracts)
    validate_behavior_state_provenance(read, contracts, behavior)
    validate_host_state_access(write, contracts)
    with pytest.raises(ValueError, match="JAVA_BEHAVIOR_STATE_PROVENANCE_MISMATCH"):
        validate_behavior_state_provenance(write, contracts, behavior)


def test_source_member_input_contract_preserves_original_reader_meaning():
    from minecraft_mod_ai.host_typed_member_author import source_member_input_contract
    suffix = "a" * 20
    reader = {"owner": "Producer", "name": "readSourcePart" + suffix,
              "field": "__mmmSourceSlot" + suffix, "java_type": "java.util.List",
              "atomic_ref": "source[0]#part0", "source_definition": "The selected registered members",
              "signature": "public static java.util.List readSourcePart" + suffix + "()"}
    frame = {"host_required_source_readers": [reader]}
    rows = source_member_input_contract(frame)
    assert rows[0]["name"] == "__mmmSourceInput0"
    assert rows[0]["java_type"] == "java.util.List"
    assert rows[0]["producer_atomic_ref"] == reader["atomic_ref"]
    assert rows[0]["source_definition"] == reader["source_definition"]
    sync = source_member_input_contract({"host_source_sync_callback": True,
        "host_required_source_readers": [reader],
        "host_sync_value_sources": {"count": {"java_type": "int", "expression": "read()"}}})
    assert len(sync) == 1 and sync[0]["name"] == "__mmmSyncValue0"
    assert sync[0]["source_name"] == "count"


def test_source_owner_can_repeat_zero_argument_effect_when_required():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    delivery = java_api_declarations(
        "package example; public class Delivery { private static int delivered; public static void publish() { delivered++; } }",
        path="src/main/java/example/Delivery.java")
    class Router:
        effects = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                self.effects += 1
                assert self.effects <= 2, "valid repeated effect did not complete"
                return {"action": "call", "node_id": prompt["slot_context"]["node_id"],
                        "purpose": "Publish step " + str(self.effects)}
            if data_name == "construction_source_effect_coverage":
                if prompt["checked_member"].count("example.Delivery.publish();") == 1:
                    return {"action": "repeat", "node_ref": "operation_0",
                            "purpose": "Publish once more to fulfill the requested count"}
                return {"action": "complete"}
            assert data_name == "construction_operation_bind"
            symbol = next(branch["properties"]["symbol_ref"]["const"]
                          for branch in parameters["oneOf"]
                          if "#publish(" in branch["properties"].get("symbol_ref", {}).get("const", ""))
            return {"action": "api", "symbol_ref": symbol, "input_purposes": [],
                    "intended_contribution": "Publish step " + str(self.effects)}
    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java",
        prerequisites=[delivery])
    frame = {"kind": "method", "prefix": "private static void produce() {\\n", "suffix": "\\n}",
             "host_single_source_record": "source[0]", "host_source_producer_owner": "Publisher",
             "host_verified_prerequisite_api": [delivery]}
    # The immutable frame uses actual line breaks.
    frame["prefix"] = frame["prefix"].replace("\\n", "\n")
    frame["suffix"] = frame["suffix"].replace("\\n", "\n")
    result = compiler.author(Router(), [], data_name="repeat", owner="Publisher",
                             frame=frame, purpose="Publish twice", require_effect=True)
    assert result.count("example.Delivery.publish();") == 2


def test_source_owner_repairs_repeated_call_after_failed_effect_proof():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    delivery = java_api_declarations(
        "package example; public class Delivery { private static int delivered; "
        "public static void advance() {} "
        "public static void publish() { delivered++; } }",
        path="src/main/java/example/Delivery.java")

    class Router:
        selections = 0

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                self.selections += 1
                assert self.selections <= 3, "failed effect caused unbounded graph growth"
                if self.selections == 2:
                    assert "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED" in prompt["body_progress"]["source_effect_diagnostic"]
                slot = prompt["slot_context"]["node_id"]
                if self.selections == 3:
                    assert slot == "operation_0", "repair must target the original root"
                return {"action": "call", "node_id": slot,
                        "purpose": "Publish the source effect" if self.selections == 3 else "Advance"}
            if data_name == "construction_source_effect_coverage":
                assert "example.Delivery.publish();" in prompt["checked_member"]
                assert "example.Delivery.advance();" not in prompt["checked_member"]
                return {"action": "complete"}
            assert data_name == "construction_operation_bind"
            method = "publish" if self.selections == 3 else "advance"
            symbol = next(branch["properties"]["symbol_ref"]["const"]
                          for branch in parameters["oneOf"]
                          if "#" + method + "(" in branch["properties"].get("symbol_ref", {}).get("const", ""))
            return {"action": "api", "symbol_ref": symbol, "input_purposes": [],
                    "intended_contribution": method}

    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java",
        prerequisites=[delivery])
    frame = {"kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
             "host_single_source_record": "source[0]", "host_source_producer_owner": "Publisher",
             "host_verified_prerequisite_api": [delivery]}
    router = Router()
    result = compiler.author(router, [], data_name="repair_repeat", owner="Publisher",
                             frame=frame, purpose="Publish the source effect", require_effect=True)
    assert router.selections == 3
    assert result.count("example.Delivery.publish();") == 1
    assert "example.Delivery.advance();" not in result


@pytest.mark.parametrize("repair", ["wrong-api", "wrong-argument", "duplicate-call"])
def test_source_review_can_replace_the_rejected_choice(repair):
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema

    replace_api = repair == "wrong-api"
    registry_sources = [java_api_declarations(
        f"package example; public class {owner} {{ private static String registered; "
        f"public static void {action}(String id) {{ registered = id; }} }}",
        path=f"src/main/java/example/{owner}.java")
        for owner, action in [("RecipeTypes", "store"), ("CropRegistry", "publish")]]
    original, corrected = "seasonal_recipe", "seasonal_crop_harvest_recipe"

    class Router:
        reviews = 0
        rejected_option = False
        revising = False

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                slot = prompt["slot_context"]["node_id"]
                observation = prompt.get("operation_observation") or {}
                if not self.revising and observation.get("diagnostic", "").startswith("CONSTRUCTION_SOURCE_CALL_REPEATED"):
                    self.revising = True
                    return {"action": "revise_node", "node_ref": "operation_0", "purpose": "Use the distinct crop ID"}
                return {"action": "call" if slot.startswith("operation_") else "literal", "node_id": slot,
                        "purpose": "Publish the ingredient mapping" if self.reviews else "Record the recipe"}
            if data_name == "construction_operation_bind":
                candidates = {ref.split("#")[1].split("(")[0]: ref for branch in parameters["oneOf"]
                              if (ref := branch["properties"].get("symbol_ref", {}).get("const"))}
                if not self.reviews and replace_api and not self.rejected_option:
                    self.rejected_option = True
                    return {"action": "reject_api", "symbol_ref": candidates["publish"],
                            "reason": "The original recipe is being recorded, not published"}
                if self.reviews and replace_api:
                    assert "store" not in candidates
                    assert prompt["operation_goal"]["purpose"] == "Publish the required ingredient mapping"
                return {"action": "api", "symbol_ref": candidates["publish" if self.reviews and replace_api else "store"],
                        "intended_contribution": "Store the selected ID", "input_purposes": ["Exact recipe ID"]}
            if data_name == "construction_operation_api_operand":
                if self.reviews and not replace_api:
                    if repair == "duplicate-call" and not self.revising:
                        return {"value_ref": next(key for key in prompt["operand_choices"] if key.startswith("node:"))}
                    assert all(value.get("source") != "graph" for value in prompt["operand_choices"].values())
                return {"value_ref": "compose"}
            if data_name == "construction_operation_literal":
                slot = prompt["operation_goal"]["node_id"]
                row = {"node_id": slot, "typed_result": "java.lang.String", "input_refs": [],
                       "attributes": {"value": original}}
                if self.reviews and not replace_api:
                    assert_atomic_model_schema(parameters, surface=data_name)
                    assert not Draft202012Validator(parameters).is_valid(row)
                if self.reviews:
                    row["attributes"]["value"] = corrected
                return row
            assert data_name == "construction_source_effect_coverage"
            self.reviews += 1
            if self.reviews == 1:
                if repair == "duplicate-call":
                    return {"action": "append_missing", "purpose": "Register the other crop ID"}
                return {"action": "replace_wrong_root" if replace_api else "revise_root_inputs",
                        "node_ref": "operation_0", "problem": "Wrong API" if replace_api else "Wrong recipe ID",
                        "purpose": "Publish the required ingredient mapping"}
            assert self.reviews == 2
            return {"action": "complete"}

    compiler = HostTypedMemberCompiler({name: cls(name) for name in ("java.lang.Object", "java.lang.String")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java", prerequisites=registry_sources)
    frame = {"kind": "method", "prefix": "private static void produce() {\n", "suffix": "\n}",
             "host_single_source_record": "source[0]", "host_source_producer_owner": "Publisher",
             "host_verified_prerequisite_api": registry_sources}
    result = compiler.author(Router(), [], data_name="repair_choice", owner="Publisher", frame=frame,
                             purpose="Publish the required ingredient mapping", require_effect=True)
    expected = "CropRegistry.publish" if replace_api else "RecipeTypes.store"
    assert f'example.{expected}("{corrected}");' in result
    assert f'"{original}"' not in result


def test_assignment_target_is_checked_while_the_value_is_open():
    from minecraft_mod_ai.java_operation_ir import JavaOperationError, JavaOperations

    owner, method = "example.Host", "example.Host#run()"
    symbols = {owner: cls(owner), method: {"kind": "METHOD", "owner": owner, "name": "run",
                                          "return_type": "void", "static": True, "parameters": []}}
    target = {"node_id": "constant", "op": "literal", "typed_result": "int", "input_refs": [],
              "attributes": {"value": 12}}
    assignment = {"node_id": "winter", "op": "assign", "typed_result": "int",
                  "input_refs": ["constant", "pending_value"], "attributes": {"operator": "="}}
    with pytest.raises(JavaOperationError, match="CONSTRUCTION_ASSIGNMENT_TARGET") as caught:
        task = SimpleNamespace(owner_symbol=method, target_path="src/main/java/example/Host.java")
        JavaOperations(task, [assignment, target], symbols, partial=True)
    assert caught.value.node_id == "winter"


@pytest.mark.parametrize("operator", ["=", "+="])
def test_assignment_binds_writable_local_and_compatible_value(operator):
    from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema

    frame = {"kind": "method", "prefix": "public static int update(int amount, long wide) {\n", "suffix": "\n}"}

    class Router:
        saw_target = False
        saw_value = False

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            prompt = json.loads(messages[-1]["content"])
            if data_name == "construction_operation_next":
                slot = prompt["slot_context"]["node_id"]
                if slot == "operation_0":
                    return {"action": "declare", "node_id": slot, "purpose": "Declare the season result"}
                if slot == "seed":
                    return {"action": "parameter", "node_id": slot, "purpose": "Use the input amount"}
                if slot == "operation_2":
                    return {"action": "assign", "node_id": slot, "purpose": "Write the winter result"}
                if slot == "operation_5":
                    return {"action": "return", "node_id": slot, "purpose": "Return the updated result"}
                return {"action": "complete", "purpose": "The method returns its assigned value"}
            if data_name == "construction_operation_bind":
                if prompt["operation_goal"]["action"] == "declare":
                    return {"action": "write_type", "base_type": "int", "array_dimensions": 0}
                return {"action": "write"}
            if data_name == "construction_operation_declare":
                return {"node_id": "operation_0", "typed_result": "int", "input_refs": ["seed"],
                        "attributes": {"name": "result"}}
            if data_name == "construction_operation_parameter":
                return {"node_id": "seed", "typed_result": "int", "input_refs": [],
                        "attributes": {"name": "amount"}}
            if data_name == "construction_assignment_shape":
                assert_atomic_model_schema(parameters, surface=data_name)
                return {"target_type": "int", "operator": operator}
            if data_name == "construction_control_operand":
                choices = prompt["operand_choices"]
                if prompt["signature_inputs"][0]["role"] == "assignment_target":
                    self.saw_target = True
                    assert set(choices) == {"compose", "local:result"}
                    return {"value_ref": "local:result"}
                self.saw_value = True
                assert ("parameter:wide" in choices) is (operator == "+=")
                return {"value_ref": "parameter:amount"}
            assert data_name == "construction_operation_return"
            result = next(choice for choice in prompt["recent_nodes"] if choice["op"] == "local")
            return {"node_id": "operation_5", "typed_result": "void", "input_refs": [result["node_id"]],
                    "attributes": {}}

    compiler = HostTypedMemberCompiler({"java.lang.Object": cls("java.lang.Object")},
        outer_owner="example.Host", target_path="src/main/java/example/Host.java")
    router = Router()
    result = compiler.author(router, [], data_name="write_season", owner="Host", frame=frame,
                             purpose="Assign a checked result, then return it")
    assert router.saw_target and router.saw_value
    assert f"result {operator} amount;" in result and "return result;" in result
