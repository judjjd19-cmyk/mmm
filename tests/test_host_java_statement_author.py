"""Structural regression: Fabric callback authoring no longer accepts whole Java methods.

Replays the real 2026-10-21 correction error: a single implementation field
contained several private methods and their registrations instead of the
interior of the host-owned handler.
"""
from __future__ import annotations

import json

import pytest

from minecraft_mod_ai.host_java_statement_author import parse_one_java_statement
from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
from minecraft_mod_ai.java_region_parser import JavaRegionParseError

_FRAME = {
    "kind": "method",
    "prefix": "private int callback(java.lang.Object entity) {\n",
    "suffix": "\n}",
}


class ScopedBodyRouter:
    def __init__(self, bodies):
        self.bodies = iter(bodies)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert role == "coder"
        from minecraft_mod_ai.token_budgeted_text import is_token_budgeted_text
        assert set(parameters["properties"]) == {"implementation"}
        assert is_token_budgeted_text(parameters["properties"]["implementation"])
        assert parameters["additionalProperties"] is False
        self.calls.append((data_name, messages))
        return {"implementation": next(self.bodies)}


def _messages():
    return [
        {"role": "user", "content": json.dumps({
            "inspected_target_api": {
                "target_api": [{"owner": "example.VerifiedApi", "kind": "METHOD",
                                "name": "apply"}],
                "class_members": [],
            },
        })},
        {"role": "user", "content": json.dumps({
            "response_source_frame": _FRAME,
            "assigned_behavior": {
                "behavior_id": "b1", "intent": "Handle a verified event",
                "effects": "Make a concrete effect"},
            "current_unit_purpose": "Perform the event effect",
            "declared_member_api": [{"signature": "private int callback(java.lang.Object entity)"}],
        })},
    ]


def test_effect_proof_rejects_unreachable_or_impossible_mutations():
    from minecraft_mod_ai.host_java_statement_author import _executable_effect

    assert not _executable_effect("if (false) { world.applyData(); }")
    assert not _executable_effect("return; world.applyData();")
    assert not _executable_effect("if (true) { return; } world.applyData();")
    assert not _executable_effect(
        "if (flag) { return; } else { return; } world.applyData();")
    assert not _executable_effect("while (false) { world.applyData(); }")
    assert _executable_effect("if (flag) { world.applyData(); }")
    assert _executable_effect("world.applyData(); return;")
    assert not _executable_effect(
        'java.util.Map detached = new java.util.HashMap(); '
        'detached.put("x", 1L);')
    assert _executable_effect(
        'java.util.Map detached = new java.util.HashMap(); '
        'detached.put("x", 1L); world.applyData(detached);')





def test_parser_admits_one_statement_and_rejects_sibling_java_declarations():
    assert parse_one_java_statement("return 1;") == "return 1;"
    assert parse_one_java_statement("if (true) { System.out.println(1); }") == (
        "if (true) { System.out.println(1); }")
    with pytest.raises(ValueError):
        parse_one_java_statement("return 1;\nreturn 2;")
    with pytest.raises(ValueError):
        parse_one_java_statement(
            "private int handler() { return 1; }\n"
            "private void registerBehavior() { }"
        )
    with pytest.raises(ValueError):
        parse_one_java_statement("import java.util.List;")


def test_host_assembles_schema_constrained_statements_under_fixed_signature():
    body = "example.VerifiedApi.apply(entity);\nreturn 1;"
    router = ScopedBodyRouter([body])
    source = author_scoped_source_body(
        router, _messages(), data_name="handle_event", frame=_FRAME, require_effect=True)
    assert source == _FRAME["prefix"] + body + _FRAME["suffix"]
    assert len(router.calls) == 1
    assert router.calls[0][0] == "handle_event_body"
    payload = next(json.loads(row["content"]) for row in router.calls[0][1] if row["role"] == "user")
    assert payload["assigned_behavior"]["behavior_id"] == "b1"
    assert payload["immutable_signature"]["prefix"] == _FRAME["prefix"]


def test_production_whole_method_output_can_never_escape_host_frame():
    invalid = ("private int callback(java.lang.Object entity) {\n"
               "return 1;\n}\nprivate void registerBehavior() { System.out.println(1); }")
    body = "example.VerifiedApi.apply(entity);\nreturn 1;"
    router = ScopedBodyRouter([invalid, body])
    source = author_scoped_source_body(
        router, _messages(), data_name="bad_handler", frame=_FRAME, require_effect=True)
    assert "registerBehavior" not in source
    assert source.count("callback(") == 1
    assert len(router.calls) == 2
    assert "diagnostic" in json.loads(router.calls[1][1][-1]["content"])


def test_undecodable_twice_fails_without_adding_method_declarations():
    invalid = "private void registerBehavior() { }"
    router = ScopedBodyRouter([invalid, invalid])
    with pytest.raises(JavaRegionParseError):
        author_scoped_source_body(
            router, _messages(), data_name="two_rejections",
            frame=_FRAME, require_effect=True,
        )


def test_return_only_handler_is_not_a_fake_completed_feature():
    router = ScopedBodyRouter(["return 0;", "return 0;"])
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(
            router, _messages(), data_name="no_effect",
            frame=_FRAME, require_effect=True,
        )


@pytest.mark.parametrize("non_effect", [
    'System.out.println("registered");',
    "entity.hashCode();",
    "new Object();",
    "if (false) { example.VerifiedApi.apply(entity); }",
    "Runnable deferred = () -> example.VerifiedApi.apply(entity);",
])
def test_passive_java_cannot_satisfy_a_required_platform_effect(non_effect):
    router = ScopedBodyRouter([non_effect, non_effect])
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(router, _messages(), data_name="platform_effect",
                                        frame=_FRAME, require_effect=True)


def test_missing_typed_state_accessor_is_rejected_before_next_statement():
    frame = {**_FRAME, "host_state_access": [{
        "owner": "example.AuthoredStateModel",
        "methods": [{"name": "readState_credits",
                     "signature": "public static int readState_credits();"}],
    }]}
    invalid = "example.AuthoredStateModel.readState_missing();"
    router = ScopedBodyRouter([invalid, invalid])
    with pytest.raises(ValueError, match="JAVA_HOST_STATE_ACCESS_UNKNOWN"):
        author_scoped_source_body(
            router, _messages(), data_name="unknown_state",
            frame=frame, require_effect=True,
        )


def test_behavior_state_provenance_rejects_compiler_valid_wrong_state_mutation():
    # Production spacecraft handler changed credits instead of spacecraft
    # section state. This was syntactically valid and could compile.
    frame = {
        **_FRAME,
        "host_state_access": [{
            "owner": "proof.AuthoredStateModel",
            "methods": [
                {"name": "writeState_player_credits",
                 "signature": "public static void writeState_player_credits(String value);"},
                {"name": "writeState_spacecraft_sections",
                 "signature": "public static void writeState_spacecraft_sections(String value);"},
            ],
        }],
        "host_behavior_contract": {
            "behavior_id": "spacecraft_placement",
            "state_reads": ["selected_section", "spacecraft_sections"],
            "state_writes": ["spacecraft_sections", "build_area_contents"],
        },
    }
    router = ScopedBodyRouter([
        'proof.AuthoredStateModel.writeState_player_credits("section");',
        'proof.AuthoredStateModel.writeState_player_credits("section");',
    ])
    with pytest.raises(ValueError, match="JAVA_BEHAVIOR_STATE_PROVENANCE_MISMATCH"):
        author_scoped_source_body(
            router, _messages(), data_name="wrong_state_replay",
            frame=frame, require_effect=True,
        )


def test_behavior_state_provenance_accepts_matching_owner():
    frame = {
        **_FRAME,
        "host_state_access": [{
            "owner": "proof.AuthoredStateModel",
            "methods": [
                {"name": "writeState_spacecraft_sections",
                 "signature": "public static void writeState_spacecraft_sections(String value);"},
            ],
        }],
        "host_behavior_contract": {
            "behavior_id": "spacecraft_placement",
            "state_reads": ["spacecraft_sections"],
            "state_writes": ["spacecraft_sections"],
        },
    }
    router = ScopedBodyRouter([
        'proof.AuthoredStateModel.writeState_spacecraft_sections("section");\nreturn 1;',
    ])
    result = author_scoped_source_body(
        router, _messages(), data_name="verified_state",
        frame=frame, require_effect=True,
    )
    assert "writeState_spacecraft_sections" in result


def test_production_replay_32_identical_pass_returns_is_stopped_at_second_call():
    """2026-10-21 log: 32 independent model outputs were the same PASS return.

    The host must reject an effect-free early return and must never persist
    32 valid-but-useless statements in an effects handler.
    """
    frame = {
        "kind": "method",
        "prefix": "private net.minecraft.world.InteractionResult handleBehavior("
                  "net.minecraft.world.entity.player.Player player) {\n",
        "suffix": "\n}",
        "host_behavior_contract": {
            "behavior_id": "any_behavior",
            "intent": "Perform a concrete world mutation",
            "effects": "Perform its assigned effect",
        },
    }
    router = ScopedBodyRouter([
        "return net.minecraft.world.InteractionResult.PASS;",
        "return net.minecraft.world.InteractionResult.PASS;",
        "return net.minecraft.world.InteractionResult.PASS;",
        "return net.minecraft.world.InteractionResult.PASS;",
    ])
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(
            router, _messages(), data_name="production_pass_loop",
            frame=frame, require_effect=True,
        )
    assert len(router.calls) == 2


def test_host_finishes_predicate_on_single_top_level_return():
    router = ScopedBodyRouter(["return 1;"])
    actual = author_scoped_source_body(
        router, _messages(), data_name="predicate_once",
        frame=_FRAME, require_effect=False,
    )
    assert actual.endswith("return 1;" + _FRAME["suffix"])
    assert len(router.calls) == 1


def test_conditional_guard_return_does_not_terminate_effect_authoring():
    body = "if (entity == null) { return 0; }\nexample.VerifiedApi.apply(entity);\nreturn 1;"
    router = ScopedBodyRouter([body])
    result = author_scoped_source_body(router, _messages(), data_name="early_guard",
                                       frame=_FRAME, require_effect=True)
    assert result == _FRAME["prefix"] + body + _FRAME["suffix"]
    assert len(router.calls) == 1


def test_host_defers_early_result_until_verified_action_exists():
    router = ScopedBodyRouter(["return 1;", "example.VerifiedApi.apply(entity);\nreturn 1;"])
    actual = author_scoped_source_body(router, _messages(), data_name="defer_until_action",
                                       frame=_FRAME, require_effect=True)
    assert actual == (_FRAME["prefix"] + "example.VerifiedApi.apply(entity);\nreturn 1;" + _FRAME["suffix"])
    assert len(router.calls) == 2
    task = json.loads(router.calls[1][1][-1]["content"])
    assert "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED" in task["diagnostic"]
    assert task["previous_implementation"] == {"implementation": "return 1;"}


def test_deferred_terminal_never_qualifies_as_gameplay_effect():
    router = ScopedBodyRouter(["return 1;", "return 1;"])
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(
            router, _messages(), data_name="deferred_no_mutation",
            frame=_FRAME, require_effect=True,
        )


def test_deferred_result_uses_explicit_later_return_if_effect_authored():
    router = ScopedBodyRouter(["return 0;", "example.VerifiedApi.apply(entity);\nreturn 1;"])
    actual = author_scoped_source_body(router, _messages(), data_name="deferred_override",
                                       frame=_FRAME, require_effect=True)
    assert actual.count("return ") == 1
    assert "return 1;" in actual and "return 0;" not in actual


def test_one_source_record_repeated_effect_finishes_host_owned_unit():
    """Completion is derived from one assigned link, not a model sentinel."""
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord1() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.registries[0]",
    }
    effect = "example.VerifiedApi.register();"
    router = ScopedBodyRouter([effect, effect])
    result = author_scoped_source_body(
        router, _messages(), data_name="source_record_once",
        frame=frame, require_effect=True,
    )
    assert result == frame["prefix"] + effect + frame["suffix"]
    assert len(router.calls) == 1


def test_source_record_duplicate_without_external_effect_still_fails():
    frame = {
        **_FRAME,
        "host_single_source_record": "resources_and_ui.registries[0]",
    }
    router = ScopedBodyRouter(["entity.hashCode();"] * 3)
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(
            router, _messages(), data_name="unimplemented_record",
            frame=frame, require_effect=True,
        )


def test_general_handler_duplicate_is_not_accepted_as_completed():
    # Duplicating an effect after an unconditional return is not progress.
    # Whole-body admission must refuse it, even if its calls are real APIs.
    body = "return 0; example.VerifiedApi.register(); example.VerifiedApi.register();"
    router = ScopedBodyRouter([body, body])
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(router, _messages(), data_name="unproven_handler",
                                 frame=_FRAME, require_effect=True)
    assert len(router.calls) == 2


def test_java_statement_progress_is_ast_based_not_whitespace_based():
    from minecraft_mod_ai.host_java_statement_author import _statement_token_identity
    a = "example.VerifiedApi.register(1);"
    b = "example.VerifiedApi.register ( 1 ) ; // same operation"
    assert _statement_token_identity(a) == _statement_token_identity(b)
    assert _statement_token_identity(a) != _statement_token_identity(
        "example.VerifiedApi.register(2);")


def test_source_record_duplicate_with_spacing_completes_without_reprompt_loop():
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord1() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[0]",
    }
    router = ScopedBodyRouter([
        "example.VerifiedApi.register(1);",
        "example.VerifiedApi.register ( 1 ) ;",
    ])
    result = author_scoped_source_body(
        router, _messages(), data_name="normalized_record",
        frame=frame, require_effect=True,
    )
    assert result.count("register") == 1
    assert len(router.calls) == 1


def test_materialized_prerequisite_missing_method_is_rejected_before_javac():
    """Production log 21: AuthoredProgram.args() was never a real method."""
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord1() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[4]",
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "example.AuthoredProgram",
                "members": [
                    "public static Object invoke(String function, java.util.Map<String, Object> args);",
                    "public static void initialize();",
                ],
            }],
        }],
    }
    for invalid in (
        'example.AuthoredProgram.invoke("season_start", example.AuthoredProgram.args());',
        'AuthoredProgram.invoke("season_start", AuthoredProgram.args());',
    ):
        router = ScopedBodyRouter([invalid, invalid])
        with pytest.raises(ValueError, match="HOST_PREREQUISITE_METHOD_UNVERIFIED"):
            author_scoped_source_body(
                router, _messages(), data_name="verified_owner_missing_method",
                frame=frame, require_effect=True,
            )
        assert len(router.calls) == 2


def test_materialized_prerequisite_real_member_can_be_authored():
    frame = {
        "kind": "method",
        "prefix": "private void callback() {\n",
        "suffix": "\n}",
        "host_verified_prerequisite_api": [{
            "types": [{"owner": "example.AuthoredProgram",
                       "members": ["public static void initialize();"]}],
        }],
    }
    statement = "example.AuthoredProgram.initialize();"
    router = ScopedBodyRouter([statement + "\nreturn;"])
    result = author_scoped_source_body(
        router, _messages(), data_name="verified_owner_existing_member",
        frame=frame, require_effect=True,
    )
    assert result == frame["prefix"] + statement + "\nreturn;" + frame["suffix"]


@pytest.mark.parametrize("not_a_source_connection", [
    "example.AuthoredProgram.initialize();",
    'example.AuthoredProgram.invoke("season_tick", java.util.Map.of());',
    'example.AuthoredStateModel.applyUpdate("season_tick", java.util.Map.of());',
    "java.lang.System.out.println(\"pretend registered\");",
])
def test_source_owned_record_rejects_generic_dispatch_instead_of_registration(
        not_a_source_connection):
    """An otherwise compilable call cannot discharge independent source ownership."""
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord1() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.registries[3]",
    }
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    assert not _executable_effect(not_a_source_connection, source_connection=True)
    router = ScopedBodyRouter([not_a_source_connection] * 3)
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
        author_scoped_source_body(router, _messages(),
                                        data_name="no_fake_source_receipt",
                                        frame=frame, require_effect=True)


def test_source_owned_registry_accepts_a_reachable_external_registration():
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    assert _executable_effect(
        'Registry.register("mod:example", new Object());',
        source_connection=True,
    )
    assert not _executable_effect(
        'java.util.Map detached = new java.util.HashMap();'
        'detached.put("key", "value");', source_connection=True)



def test_source_connection_cannot_use_unverified_internal_helper_or_detached_alias():
    from minecraft_mod_ai.host_java_statement_author import _executable_effect
    assert not _executable_effect("this.registerNothing();", source_connection=True)
    assert not _executable_effect("registerNothing();", source_connection=True)
    assert not _executable_effect(
        'java.util.Map data = new java.util.HashMap();'
        'java.util.Map alias = data; alias.put("key", "value");',
        source_connection=True,
    )
    assert not _executable_effect(
        'java.util.Map data = new java.util.HashMap();'
        'java.util.Map alias; alias = data; alias.put("key", "value");',
        source_connection=True,
    )



def test_journal_never_publishes_invalid_java_statement_before_semantic_check(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    spec = {"language": "java", "target_path": "src/main/java/example/Callback.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    invalid = ScopedBodyRouter([
        "private void invented() { }",
        "private void invented() { }",
    ])
    with pytest.raises(JavaRegionParseError):
        author_scoped_source_body(
            JournaledConstructionRouter(invalid, tmp_path, spec, context),
            _messages(), data_name="atomic_journal_statement", frame=_FRAME,
            require_effect=True,
        )

    valid = ScopedBodyRouter(["example.VerifiedApi.apply(entity);\nreturn 1;"])
    accepted = author_scoped_source_body(
        JournaledConstructionRouter(valid, tmp_path, spec, context),
        _messages(), data_name="atomic_journal_statement", frame=_FRAME,
        require_effect=True,
    )
    assert "example.VerifiedApi.apply(entity);" in accepted
    assert len(valid.calls) == 1

    replay = ScopedBodyRouter([])
    assert author_scoped_source_body(
        JournaledConstructionRouter(replay, tmp_path, spec, context),
        _messages(), data_name="atomic_journal_statement", frame=_FRAME,
        require_effect=True,
    ) == accepted
    assert replay.calls == []



@pytest.mark.parametrize("broken", [
    "if (",
    "world.applyData(",
    "int value = ;",
    "return @@@;",
])
def test_tree_sitter_recovered_error_is_not_a_valid_single_statement(broken):
    with pytest.raises(ValueError, match="syntax error|missing syntax"):
        parse_one_java_statement(broken)


def test_production_35_unregistered_self_dispatch_is_rejected_before_journal_acceptance():
    """Exact failure: a generated private source helper was used as a dispatch key."""
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecorda471f1de09978b144fb0() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[2]",
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "example.AuthoredProgram",
                "members": [
                    "public static Object invoke(String function, java.util.Map<String, Object> args);",
                ],
            }],
        }],
    }
    from minecraft_mod_ai.host_java_statement_author import (
        _reject_unverified_source_self_dispatch,
    )
    old = ('AuthoredProgram.invoke("linkSourceRecorda471f1de09978b144fb0",'
           ' new java.util.HashMap<>());')
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_SELF_DISPATCH_UNVERIFIED"):
        _reject_unverified_source_self_dispatch(old, frame)
    bad = ScopedBodyRouter([old, old])
    with pytest.raises(ValueError, match="SOURCE_PLATFORM_SELF_DISPATCH_UNVERIFIED"):
        author_scoped_source_body(bad, _messages(),
            data_name="source_record_repeated", frame=frame, require_effect=True)
    assert len(bad.calls) == 2


def test_source_record_recovers_to_real_registered_call_without_accepting_self_dispatch():
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecorda471f1de09978b144fb0() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[2]",
    }
    bad = ('AuthoredProgram.invoke("linkSourceRecorda471f1de09978b144fb0",'
           ' new java.util.HashMap<>());')
    accepted = 'Registry.register("mod:seed", new Object());'
    router = ScopedBodyRouter([bad, accepted, ""])
    result = author_scoped_source_body(
        router, _messages(), data_name="real_record", frame=frame,
        require_effect=True,
    )
    assert result == frame["prefix"] + accepted + frame["suffix"]
    assert len(router.calls) == 2
    assert "SELF_DISPATCH_UNVERIFIED" in router.calls[1][1][-1]["content"]


def test_typed_plan_dispatch_key_must_be_in_actual_materialized_switch():
    from minecraft_mod_ai.host_java_statement_author import (
        _validate_verified_prerequisite_calls,
    )
    evidence = [{
        "types": [{
            "owner": "example.AuthoredProgram",
            "members": [
                "public static Object invoke(String function, java.util.Map<String, Object> args);",
            ],
            "verified_dispatch_ids": ["season_start", "cook_recipe"],
        }],
    }]
    with pytest.raises(ValueError, match="HOST_TYPED_PLAN_ACTION_UNREGISTERED"):
        _validate_verified_prerequisite_calls(
            'void body() { AuthoredProgram.invoke("invented_action", java.util.Map.of()); }',
            evidence, source_connection=True,
        )
    _validate_verified_prerequisite_calls(
        'void body() { AuthoredProgram.invoke("season_start", java.util.Map.of()); }',
        evidence, source_connection=True,
    )
    with pytest.raises(ValueError, match="HOST_TYPED_PLAN_ACTION_ID_UNVERIFIED"):
        _validate_verified_prerequisite_calls(
            'void body(String unknown) { AuthoredProgram.invoke(unknown, java.util.Map.of()); }',
            evidence, source_connection=True,
        )


def test_unregistered_action_is_repaired_to_an_actual_external_source_registration():
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecorda471f1de09978b144fb0() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[2]",
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "example.AuthoredProgram",
                "members": [
                    "public static Object invoke(String function, java.util.Map<String, Object> args);",
                ],
                "verified_dispatch_ids": ["season_start"],
            }],
        }],
    }
    invalid = 'AuthoredProgram.invoke("invented_action", java.util.Map.of());'
    good = 'Registry.register("mod:seed", new Object());'
    router = ScopedBodyRouter([invalid, good, ""])
    result = author_scoped_source_body(
        router, _messages(), data_name="replan_to_real_source",
        frame=frame, require_effect=True,
    )
    assert result == frame["prefix"] + good + frame["suffix"]
    assert "HOST_TYPED_PLAN_ACTION_UNREGISTERED" in router.calls[1][1][-1]["content"]


def test_unregistered_typed_dispatch_is_never_journaled_as_source_progress(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter
    frame = {
        "kind": "method",
        "prefix": "private void linkSourceRecord77() {\n",
        "suffix": "\n}",
        "host_single_source_record": "resources_and_ui.assets[4]",
        "host_verified_prerequisite_api": [{
            "types": [{
                "owner": "example.AuthoredProgram",
                "members": [
                    "public static Object invoke(String function, java.util.Map<String,Object> args);",
                ],
                "verified_dispatch_ids": ["real_registered_action"],
            }],
        }],
    }
    spec = {"language": "java", "target_path": "src/main/java/example/Link.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    bogus = 'AuthoredProgram.invoke("unknown_action", java.util.Map.of());'
    bad_model = ScopedBodyRouter([bogus, bogus])
    with pytest.raises(ValueError, match="HOST_TYPED_PLAN_ACTION_UNREGISTERED"):
        author_scoped_source_body(
            JournaledConstructionRouter(bad_model, tmp_path, spec, context),
            _messages(), data_name="typed_source_journal", frame=frame,
            require_effect=True,
        )
    valid_model = ScopedBodyRouter([
        'Registry.register("mod:sample", new Object());',
        "",
    ])
    result = author_scoped_source_body(
        JournaledConstructionRouter(valid_model, tmp_path, spec, context),
        _messages(), data_name="typed_source_journal", frame=frame,
        require_effect=True,
    )
    assert result.count("Registry.register") == 1
    assert "unknown_action" not in result
    assert len(valid_model.calls) == 1


def test_retired_statement_transport_never_authorizes_raw_java():
    from minecraft_mod_ai.host_java_statement_author import author_java_callback_statements
    router = ScopedBodyRouter(["example.VerifiedApi.apply(entity); return 1;"])
    with pytest.raises(ValueError, match="CONSTRUCTION_TYPED_MEMBER_CONTEXT_REQUIRED"):
        author_java_callback_statements(router, _messages(), data_name="old_transport", frame=_FRAME)
    assert router.calls == []
