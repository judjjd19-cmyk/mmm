"""The small coder supplies values; the host writes callback syntax."""
import json

import pytest

from minecraft_mod_ai.host_callback_body import author_callback_body, parse_expression
from minecraft_mod_ai.host_typed_callback import CallbackTypedBackend
from minecraft_mod_ai.host_typed_member_author import HostTypedMemberCompiler


class OperationRouter:
    def __init__(self, decisions):
        self.decisions = iter(decisions)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, parameters, messages))
        return next(self.decisions)


def frame(return_type="void"):
    return {"kind": "method", "prefix": f"private {return_type} apply(Target target) {{\n",
            "suffix": "\n}"}


def scoped_callback(router, messages, *, frame, **kwargs):
    compiler = HostTypedMemberCompiler(
        {}, outer_owner="example.CallbackFixture",
        target_path="src/main/java/example/CallbackFixture.java",
    )
    return author_callback_body(
        router, messages, frame=frame,
        typed_backend=CallbackTypedBackend(compiler, owner="CallbackFixture"),
        **kwargs,
    )


def _bodies(*sources):
    return OperationRouter([{"implementation": source} for source in sources])


def _expressions(*values):
    return OperationRouter([{"expression": value} for value in values])


def _last_payload(router, index=-1):
    return json.loads(router.calls[index][2][-1]["content"])


@pytest.mark.parametrize("bad", [
    "return true;", "true; target.mutate();", "true; } void rogue() {",
    "() -> { return true; }", "new Object() { void rogue() {} }",
    "switch (0) { default -> { target.mutate(); yield true; } }",
])
def test_expression_slot_cannot_contain_statements_or_hidden_members(bad):
    with pytest.raises(ValueError):
        parse_expression(bad)


def test_predicate_return_and_effect_statement_delimiters_are_host_owned():
    predicate = _expressions("target.active")
    assert "return target.active;" in scoped_callback(
        predicate, [], data_name="predicate", frame=frame("boolean"), predicate=True)
    router = _bodies('target.mutate(1, "a");')
    result = scoped_callback(router, [], data_name="effect", frame=frame())
    assert result.startswith(frame()["prefix"])
    assert result.endswith(frame()["suffix"])
    assert 'target.mutate(1, "a");' in result
    assert set(router.calls[0][1]["properties"]) == {"implementation"}
    assert router.calls[0][1]["additionalProperties"] is False


def test_model_owned_return_value_cannot_be_an_effect_operation():
    router = _bodies("target.mutate(); return true;", "target.mutate(); return true;")
    with pytest.raises(ValueError, match="CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED"):
        scoped_callback(router, [], data_name="replay", frame=frame())
    assert len(router.calls) == 2


def test_void_early_exit_is_valid_but_receipt_return_is_host_owned():
    router = _bodies("if (!target.active) { return; } target.mutate(); return;")
    result = scoped_callback(router, [], data_name="early_exit", frame=frame("boolean"),
                             effect_receipt=True)
    assert result.count("break __mmmTypedEffectExit;") == 2
    assert result.count("return __mmmTypedEffectApplied;") == 1
    assert result.index("target.mutate();") < result.index("__mmmTypedEffectApplied = true;")
    assert "return;" not in result
    assert len(router.calls) == 1


def test_bare_return_without_effect_cannot_complete_callback():
    router = _bodies("return;", "return;")
    with pytest.raises(ValueError, match="EFFECT_REQUIRED"):
        scoped_callback(router, [], data_name="empty_exit", frame=frame("boolean"),
                        effect_receipt=True)


def test_host_closes_control_flow_and_names_local_values():
    router = _bodies("int before = target.value; if (before > 0) { target.value += before; } "
                     "else { target.value = 1; }")
    result = scoped_callback(router, [], data_name="flow", frame=frame())
    assert "int before = target.value;" in result
    assert "if (before > 0) {" in result
    assert "target.value += before;" in result
    assert "} else {" in result
    assert result.count("{") == result.count("}")


def test_invalid_call_argument_is_corrected_with_rejected_payload_present():
    rejected = "target.mutate(1); return true;"
    router = _bodies(rejected, "target.mutate(1);")
    result = scoped_callback(router, [], data_name="correction", frame=frame())
    assert "target.mutate(1);" in result
    assert "return true;" not in result
    assert _last_payload(router)["previous_implementation"] == {"implementation": rejected}
    assert "CALLBACK_TYPED_EFFECT_RETURN_HOST_OWNED" in _last_payload(router)["diagnostic"]


def test_predicate_cannot_mutate_canonical_state():
    router = _expressions("State.writeState_value(1) == null", "State.writeState_value(2) == null")
    with pytest.raises(ValueError, match="PREDICATE_STATE_WRITE"):
        scoped_callback(router, [], data_name="predicate", frame=frame("boolean"), predicate=True)


def test_host_receipt_marks_only_executed_effects_and_is_not_model_writable(tmp_path):
    import shutil
    import subprocess
    router = _bodies("if (target.active) { target.value = 1; }")
    result = scoped_callback(router, [], data_name="receipt", frame=frame("boolean"), effect_receipt=True)
    assert "boolean __mmmTypedEffectApplied = false;" in result
    assert "target.value = 1;\n__mmmTypedEffectApplied = true;" in result
    assert "return __mmmTypedEffectApplied;" in result
    with pytest.raises(ValueError, match="HOST_OWNED"):
        parse_expression("__mmmTypedEffectApplied")
    javac, java = shutil.which("javac"), shutil.which("java")
    assert javac and java, "CI callback proof requires the target JDK"
    source = tmp_path / "CallbackFixture.java"
    source.write_text(
        "public class CallbackFixture { static class Target { boolean active; int value; } "
        + result + """
        public static void main(String[] args) {
            var fixture = new CallbackFixture();
            var target = new Target();
            if (fixture.apply(target) || target.value != 0) throw new AssertionError();
            target.active = true;
            if (!fixture.apply(target) || target.value != 1) throw new AssertionError();
        }}
        """, encoding="utf-8")
    build = subprocess.run([javac, str(source)], capture_output=True, text=True, timeout=40)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([java, "-cp", str(tmp_path), "CallbackFixture"],
                         capture_output=True, text=True, timeout=40)
    assert run.returncode == 0, run.stderr


def test_model_context_contains_semantic_operations_without_host_receipt_source():
    router = _bodies("target.value = 1;")
    messages = [{"role": "user", "content": json.dumps({
        "assigned_behavior": {"behavior_id": "b", "intent": "Set the target's value to one"},
    })}]
    source = scoped_callback(router, messages, data_name="receipt_boundary",
                             frame=frame("boolean"), effect_receipt=True)
    prompt = json.dumps(router.calls[0][2], ensure_ascii=False)
    assert "Set the target's value to one" in prompt
    assert "__mmmTypedEffectApplied" not in prompt
    assert "__mmmHostEffectApplied" not in prompt
    assert "boolean __mmmTypedEffectApplied = false;" in source
    assert "__mmmTypedEffectApplied = true;" in source


def test_only_assigning_a_local_value_cannot_complete_a_gameplay_effect():
    router = _bodies("int value = 0; value = 1;", "int value = 0; value = 2;")
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED|CALLBACK_TYPED_EFFECT_REQUIRED"):
        scoped_callback(router, [], data_name="local_only", frame=frame("boolean"),
                        effect_receipt=True)


def test_event_callback_registry_cannot_be_invoked_by_condition():
    # Captured from a failed Minecraft/Fabric compiler run: a listener's
    # predicate must not recursively call its own event dispatcher.
    bad = ("net.fabricmc.fabric.api.event.player.UseItemCallback.EVENT"
           ".interact(player, level, interactionHand)"
           " == net.minecraft.world.InteractionResult.ResultType.PASS")
    with pytest.raises(ValueError, match="CALLBACK_PREDICATE_EVENT_DISPATCH"):
        parse_expression(bad, predicate=True)


def test_event_registry_mistake_is_rejected_and_an_actual_condition_is_selected():
    bad = "example.UseItemCallback.EVENT.interact(player, level, hand) == PASS"
    router = _expressions(bad, "target.active")
    result = scoped_callback(router, [], data_name="event_condition", frame=frame("boolean"),
                             predicate=True)
    assert "return target.active;" in result
    assert "EVENT" not in result
    assert "CALLBACK_PREDICATE_EVENT_DISPATCH" in _last_payload(router)["last_error"]


def test_compiler_failed_predicate_cannot_be_reaccepted_unchanged():
    original = frame("boolean")["prefix"] + "return target.active;" + frame()["suffix"]
    router = _expressions("target.active", "target.ready")
    revised = scoped_callback(
        router, [], data_name="repair_predicate", frame=frame("boolean"),
        predicate=True, rejected_compiler_member=original,
        compiler_diagnostic="Demo.java:4: error: cannot find symbol target.active",
    )
    assert "target.ready" in revised
    assert revised != original
    assert "CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED" in _last_payload(router)["last_error"]
    assert "cannot find symbol" in json.dumps(router.calls[0][2])
    assert "target.active" in json.dumps(router.calls[0][2])


def test_compiler_failed_effect_cannot_be_reaccepted_unchanged():
    original = frame()["prefix"] + "target.mutate(1);" + frame()["suffix"]
    router = _bodies("target.mutate(1);", "target.mutate(1);")
    with pytest.raises(ValueError, match="CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED"):
        scoped_callback(router, [], data_name="repair_effect", frame=frame(),
                        rejected_compiler_member=original,
                        compiler_diagnostic="Demo.java:4: error: cannot find symbol mutate(int)")


def test_compiler_rejected_predicate_with_whitespace_changes_is_still_rejected():
    old = frame("boolean")["prefix"] + "return target.active;" + frame()["suffix"]
    router = _expressions("target . active", "target.ready")
    result = scoped_callback(router, [], data_name="repair_tokens", frame=frame("boolean"),
                             predicate=True, rejected_compiler_member=old,
                             compiler_diagnostic="Demo.java:1: error: cannot find symbol active")
    assert "target.ready" in result
    assert len(router.calls) == 2
    assert "CALLBACK_COMPILER_REJECTED_MEMBER_REPEATED" in _last_payload(router)["last_error"]


def _verified_messages():
    return [{"role": "user", "content": json.dumps({
        "verified_event_callback": {
            "parameters": ["example.Target", "example.Hand"],
        },
        "callback_input_api": [{
            "verified_class": "example.Target", "members": [
                {"kind": "METHOD", "name": "isReady", "static": False,
                 "return_type": "boolean", "parameters": []},
                {"kind": "METHOD", "name": "apply", "static": False,
                 "return_type": "void", "parameters": ["example.Hand"]},
                {"kind": "METHOD", "name": "madeUpCall", "static": True,
                 "return_type": "void", "parameters": []},
                {"kind": "METHOD", "name": "unsupported", "static": False,
                 "return_type": "void", "parameters": ["example.Missing"]},
            ],
        }],
    })}]


def _verified_frame(return_type="void"):
    return {"kind": "method",
            "prefix": ("private " + return_type
                       + " execute(example.Target target, example.Hand hand) {\n"),
            "suffix": "\n}"}


def test_verified_callback_method_choice_compiles_from_indexed_abi(tmp_path):
    import shutil
    import subprocess
    from minecraft_mod_ai.host_verified_callback_ops import verified_callback_choices
    options = verified_callback_choices(_verified_messages(), _verified_frame())
    assert {row["expression"] for row in options} == {"target.apply(hand)"}
    router = _bodies("target.apply(hand);")
    result = scoped_callback(router, _verified_messages(),
                             data_name="verified_effect", frame=_verified_frame())
    assert "target.apply(hand);" in result
    assert "madeUpCall" not in result
    javac = shutil.which("javac")
    assert javac, "CI callback proof requires the target JDK"
    target = tmp_path / "Target.java"
    target.write_text("package example; class Target { void apply(Hand hand) {} } class Hand {}",
                      encoding="utf-8")
    caller = tmp_path / "CallbackFixture.java"
    caller.write_text("package example; class CallbackFixture { " + result + " }", encoding="utf-8")
    compiled = subprocess.run([javac, "-d", str(tmp_path), str(target), str(caller)],
                              capture_output=True, text=True, timeout=40)
    assert compiled.returncode == 0, compiled.stderr
    caller.write_text("package example; class CallbackFixture { "
                      + result.replace("target.apply(hand)", "target.unsupported(hand)") + " }",
                      encoding="utf-8")
    rejected = subprocess.run([javac, "-d", str(tmp_path), str(target), str(caller)],
                              capture_output=True, text=True, timeout=40)
    assert rejected.returncode != 0
    assert "unsupported" in rejected.stderr


def test_verified_callback_predicate_choice_is_not_a_java_expression_field():
    router = OperationRouter([{"verified_call_id": "v0"}])
    result = author_callback_body(router, _verified_messages(),
                                  data_name="verified_pred", frame=_verified_frame("boolean"),
                                  predicate=True)
    assert "return target.isReady();" in result
    assert list(router.calls[0][1]["properties"]) == ["verified_call_id"]
    assert router.calls[0][1]["properties"]["verified_call_id"]["enum"] == ["v0"]


def test_verified_callback_candidate_requires_real_declared_input_types():
    from minecraft_mod_ai.host_verified_callback_ops import verified_callback_choices
    matches = verified_callback_choices(_verified_messages(), _verified_frame())
    assert {x["expression"] for x in matches} == {"target.apply(hand)"}
    wrong_frame = {"kind": "method",
                   "prefix": "private void apply(example.Other other) {\n",
                   "suffix": "\n}"}
    assert verified_callback_choices(_verified_messages(), wrong_frame) == []



def test_callback_api_retrieval_uses_full_index_not_alphabetical_first_page():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    catalog = FileAPIEvidence.__new__(FileAPIEvidence)
    catalog.classes = {"example.Target": "example.Target"}
    catalog.symbols = {"example.Target": {
        "kind": "CLASS", "name": "Target", "owner": "example.Target", "access": 1,
    }}
    catalog._accessible = lambda owner: True
    options = []
    for idx in range(80):
        options.append((str(idx), {
            "kind": "METHOD", "owner": "example.Target",
            "name": "arbitrary" + str(idx), "return_type": "void",
            "static": False, "parameters": [],
        }))
    options.append(("open", {
        "kind": "METHOD", "owner": "example.Target",
        "name": "openTradingMenu", "return_type": "void",
        "static": False, "parameters": [],
    }))
    options.append(("invalid", {
        "kind": "METHOD", "owner": "example.Target",
        "name": "openTradingMenuWithUnknownArgument",
        "return_type": "void", "static": False,
        "parameters": ["example.ItemStack"],
    }))
    catalog._member_options = lambda owner: options
    api = catalog.callback_member_records(
        ["example.Target"], intent="Player opens trading menu")
    assert len(api) == 1
    names = [row["name"] for row in api[0]["members"]]
    assert names == ["openTradingMenu"]
    assert api[0]["member_count"] == len(options)
    assert api[0]["members_truncated"] is True



def test_model_typed_local_declaration_is_lowered_to_host_owned_initializer():
    # Current scoped-member authoring accepts a typed local, but never an
    # undeclared class or a model-owned return receipt.
    router = _bodies("boolean mmmValue0 = false; target.active = mmmValue0;")
    result = scoped_callback(router, [], data_name="typed_initializer",
                             frame=frame("boolean"), effect_receipt=True)
    assert "boolean mmmValue0 = false;" in result
    assert "target.active = mmmValue0;" in result
    assert "__mmmTypedEffectApplied = true;" in result


@pytest.mark.parametrize("bad", [
    "boolean mmmValue0 = false; target.mutate();",
    "boolean mmmValue0 = false, injected = true;",
    "boolean wrongName = false;",
    "boolean mmmValue0;",
    "return false;",
])
def test_typed_initializer_cannot_smuggle_extra_statements_or_symbols(bad):
    from minecraft_mod_ai.host_callback_body import parse_initializer
    with pytest.raises(ValueError):
        parse_initializer(bad, host_local="mmmValue0")



def test_callback_abi_retains_baseline_getter_and_return_constant_without_prompt_overlap():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    api = FileAPIEvidence.__new__(FileAPIEvidence)
    api.classes = {"example.Player": "example.Player", "example.Result": "example.Result"}
    api.symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1,
                           "name": owner.split(".")[-1]} for owner in api.classes}
    api._accessible = lambda owner: True
    options = {
        "example.Player": [("uuid", {
            "kind": "METHOD", "owner": "example.Player",
            "name": "getUUID", "access": 1,
            "return_type": "java.util.UUID", "parameters": [],
        })],
        "example.Result": [("pass", {
            "kind": "FIELD", "owner": "example.Result",
            "name": "PASS", "return_type": "example.Result", "access": 25,
        })],
    }
    api._member_options = lambda owner: options[owner]
    # Neither method name is mentioned by the behavior specification. The
    # host must still retain typed callback inputs and return-type constants.
    records = api.callback_member_records(
        list(api.classes), intent="Assemble floating workshop", predicate=True)
    by_owner = {row["verified_class"]: row for row in records}
    assert set(by_owner) == set(api.classes)
    assert [row["name"] for row in by_owner["example.Player"]["members"]] == ["getUUID"]
    assert [row["name"] for row in by_owner["example.Result"]["members"]] == ["PASS"]



def test_callback_api_cap_does_not_starve_later_input_owner():
    from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
    a, b = "example.A", "example.B"
    api = FileAPIEvidence.__new__(FileAPIEvidence)
    api.classes = {a: a, b: b}
    api.symbols = {name: {"kind": "CLASS", "owner": name,
                          "access": 1, "name": name.rsplit(".", 1)[-1]}
                   for name in (a, b)}
    api._accessible = lambda _name: True
    options = {a: [
        (str(i), {"kind": "METHOD", "owner": a,
                  "name": "getItem" + str(i), "access": 1,
                  "return_type": "int", "parameters": []})
        for i in range(100)],
        b: [("unique", {"kind": "METHOD", "owner": b,
                        "name": "getWorldTime", "access": 1,
                        "return_type": "long", "parameters": []})],
    }
    api._member_options = lambda name: options[name]
    result = api.callback_member_records([a, b], intent="No matching operation",
                                         limit=2)
    assert len(result) == 2
    assert len(result[0]["members"]) == 1
    assert [x["name"] for x in result[1]["members"]] == ["getWorldTime"]


def test_repeated_model_authored_receipt_switches_to_a_real_effect_operation():
    bad = "boolean __mmmTypedEffectApplied = false; target.value = 4;"
    router = _bodies(bad, "target.value = 4;")
    source = scoped_callback(router, [], data_name="receipt_recovery",
                             frame=frame("boolean"), effect_receipt=True)
    assert source.count("boolean __mmmTypedEffectApplied = false;") == 1
    assert "target.value = 4;" in source
    assert "__mmmTypedEffectApplied = true;" in source
    assert "HOST_OWNED_RECEIPT" in _last_payload(router)["diagnostic"]
    with pytest.raises(ValueError):
        scoped_callback(_bodies(bad, bad), [], data_name="repeated_receipt",
                        frame=frame("boolean"), effect_receipt=True)


def test_inspected_callback_never_offers_unverified_receiver_method_pair():
    from minecraft_mod_ai.host_verified_callback_ops import verified_callback_choices
    message = [{"role": "user", "content": json.dumps({
        "verified_event_callback": {
            "event_owner": "net.fabricmc.fabric.api.event.player.FakeItemEvents",
            "parameters": ["example.Target"], "return_type": "void",
        },
        "callback_input_api": [{
            "verified_class": "example.Target",
            "members": [{"kind": "METHOD", "name": "getValue",
                         "static": False, "return_type": "int", "parameters": []}],
        }],
    })}]
    f = {"kind": "method", "prefix": "private void process(example.Target target) {\n",
         "suffix": "\n}"}
    assert not verified_callback_choices(message, f)
    router = _bodies("target.register();")
    with pytest.raises(ValueError, match="CALLBACK_TYPED_BACKEND_REQUIRED"):
        author_callback_body(router, message, data_name="runtime_effect", frame=f)
    assert not router.calls


def test_verified_fabric_event_registration_is_not_gameplay_effect():
    from minecraft_mod_ai.host_verified_callback_ops import verified_callback_choices

    evidence = [{"role": "user", "content": json.dumps({
        "verified_event_callback": {"parameters": [
            "net.fabricmc.fabric.api.event.Event"
        ]},
        "callback_input_api": [{
            "verified_class": "net.fabricmc.fabric.api.event.Event",
            "members": [{"kind": "METHOD", "name": "register",
                         "static": False, "return_type": "void",
                         "parameters": []}],
        }],
    })}]
    frame = {"kind": "method",
             "prefix": "private void run(net.fabricmc.fabric.api.event.Event evt) {\n",
             "suffix": "\n}"}
    assert verified_callback_choices(evidence, frame) == []


def test_missing_runtime_producer_requires_real_receiver_observation():
    from minecraft_mod_ai.host_callback_body import (
        validate_runtime_observation_predicate,
    )

    payload = {
        "source_owned_work": {"source_tasks": [{
            "kind": "runtime_producer", "name": "Available planets",
            "status": "pending",
        }]},
        "observed_source_name": "Available planets",
        "declaration_metadata": {
            "parameters": [{"name": "player", "type": "example.Player"}],
        },
    }
    scoped = [{"role": "user", "content": json.dumps(payload)}]
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_PRODUCER_NOT_IMPLEMENTED"):
        validate_runtime_observation_predicate(scoped, "player != null")
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_OBSERVATION_NOT_GROUNDED"):
        validate_runtime_observation_predicate(scoped, "true")
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_PRODUCER_SEMANTIC_UNVERIFIED"):
        validate_runtime_observation_predicate(scoped, "player.level() != null")
    validate_runtime_observation_predicate(scoped, "player.getAvailablePlanets() != null")


def test_feature_completion_requires_its_real_host_owned_state_write():
    from minecraft_mod_ai.host_callback_body import (
        _require_canonical_state_effects, _effect_operation,
    )

    frame = {
        "host_behavior_contract": {
            "behavior_id": "colonize", "state_writes": ["colonized"],
        },
        "host_state_access": [
            {"owner": "example.AuthoredStateModel",
             "methods": [{"name": "writeState_colonized"}]},
        ],
    }
    # Local computations are NOT side effects, even if the initializer calls
    # a real method. A status/log only or other state's write is not enough.
    assert not _effect_operation("declare", "var mmmValue0 = player.getLevel();")
    with pytest.raises(ValueError, match="CANONICAL_STATE_WRITES_MISSING"):
        _require_canonical_state_effects(
            "private void apply() { var mmmValue0 = player.getLevel(); }", frame,
        )
    with pytest.raises(ValueError, match="CANONICAL_STATE_WRITES_MISSING"):
        _require_canonical_state_effects(
            "private void apply() {"
            " example.AuthoredStateModel.writeState_credits(1); }", frame,
        )
    _require_canonical_state_effects(
        "private void apply() {"
        " example.AuthoredStateModel.writeState_colonized(true); }", frame,
    )


def test_unmaterialized_canonical_state_owner_cannot_be_claimed():
    from minecraft_mod_ai.host_callback_body import _require_canonical_state_effects

    frame = {"host_behavior_contract": {"state_writes": ["colonized"]},
             "host_state_access": []}
    with pytest.raises(ValueError, match="CALLBACK_STATE_OWNER_UNAVAILABLE"):
        _require_canonical_state_effects(
            "private void apply() { System.out.println(\"colonized\"); }",
            frame,
        )


def test_scoped_effect_receipt_requires_assigned_canonical_state_write():
    from minecraft_mod_ai.host_typed_callback import _render_effect_receipt

    actual = {
        **frame("boolean"),
        "host_behavior_contract": {"behavior_id": "assigned", "state_writes": ["count"]},
        "host_state_access": [
            {"owner": "example.State", "methods": [{"name": "writeState_count"}]},
        ],
    }
    # A syntactically valid, non-logging mutation of another object still
    # cannot discharge the required state write of this callback.
    unrelated = frame()["prefix"] + "target.mutate();" + frame()["suffix"]
    with pytest.raises(ValueError, match="CALLBACK_CANONICAL_STATE_WRITES_MISSING"):
        _render_effect_receipt(unrelated, actual, receipt=True)

    correct = frame()["prefix"] + "example.State.writeState_count(1);" + frame()["suffix"]
    result = _render_effect_receipt(correct, actual, receipt=True)
    assert "example.State.writeState_count(1);" in result
    assert "__mmmTypedEffectApplied = true;" in result


def test_scoped_receipt_does_not_count_detached_or_unreachable_changes():
    from minecraft_mod_ai.host_typed_callback import _render_effect_receipt

    f = frame("boolean")
    for body in (
        "if (false) { target.mutate(); }",
        "java.util.Map local = new java.util.HashMap(); local.put(1, 2);",
        "boolean __mmmTypedEffectApplied = true; target.mutate();",
    ):
        with pytest.raises(ValueError, match="CALLBACK_(TYPED_EFFECT_REQUIRED|EXPRESSION_HOST_OWNED_RECEIPT)"):
            _render_effect_receipt(f["prefix"] + body + f["suffix"], f, receipt=True)

    body = "java.util.Map local = new java.util.HashMap(); local.put(1, 2); if (target.ready) { target.mutate(); }"
    result = _render_effect_receipt(f["prefix"] + body + f["suffix"], f, receipt=True)
    assert result.count("__mmmTypedEffectApplied = true;") == 1
    assert "target.mutate();\n__mmmTypedEffectApplied = true;" in result


def test_required_canonical_write_must_be_reachable_and_declared():
    from minecraft_mod_ai.host_callback_body import _require_canonical_state_effects

    f = {**frame("boolean"), "host_behavior_contract": {"state_writes": ["count"]},
         "host_state_access": [{"owner": "example.State", "methods": [{"name": "writeState_count"}]}]}
    for body in (
        "if (false) { example.State.writeState_count(1); }",
        "return true; example.State.writeState_count(1);",
        "Runnable deferred = () -> example.State.writeState_count(1);",
    ):
        with pytest.raises(ValueError, match="CALLBACK_CANONICAL_STATE_WRITES_MISSING"):
            _require_canonical_state_effects(f["prefix"] + body + f["suffix"], f)


def test_scoped_callback_projection_retains_directive_and_compiler_error():
    from minecraft_mod_ai.construction_java_context import scoped_java_member_messages

    f = frame("boolean")
    messages = [{"role": "user", "content": json.dumps({
        "response_source_frame": f,
        "requirement": "Original callback requirement",
        "assigned_behavior": {"behavior_id": "b", "intent": "Check target"},
    })}, {"role": "user", "content": json.dumps({
        "host_scoped_body_directive": "Correct the original callback",
        "javac_diagnostic": "cannot find symbol: missing",
        "javac_rejected_member": "return target.missing;",
        "previous_implementation": "return target.missing;",
    })}, {"role": "user", "content": json.dumps({
        "host_scoped_body_directive": "Return exactly one Java return statement",
        "current_unit_purpose": "Check target readiness",
    })}]
    task = json.loads(scoped_java_member_messages(messages, f)[-1]["content"])
    assert task["requirement"] == "Original callback requirement"
    assert task["host_scoped_body_directive"] == "Return exactly one Java return statement"
    assert task["current_unit_purpose"] == "Check target readiness"
    assert task["javac_diagnostic"] == "cannot find symbol: missing"
    assert task["javac_rejected_member"] == "return target.missing;"
