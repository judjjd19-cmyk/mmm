"""General Java source-member recovery, independent of request wording."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.host_java_member_escalation import (
    validate_inspected_native_calls,
)
from minecraft_mod_ai.host_java_statement_author import author_java_callback_statements


class StallingRouter:
    def __init__(self, partial, replacement):
        self.partial = iter(partial)
        self.replacement = replacement
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, parameters))
        if "statement" in parameters["properties"]:
            return {"statement": next(self.partial)}
        assert "implementation" in parameters["properties"]
        return {"implementation": self.replacement}

    def generate_java_source(self, *args, **kwargs):
        # Indicates that complete-source authoring is supported. Recovery
        # still uses structured + pre-journal validation, never this method.
        raise AssertionError("unvalidated member generation is forbidden")


def _frame(record_ref):
    return {
        "kind": "method",
        "prefix": "private void linkSource() {\n",
        "suffix": "\n}",
        "host_single_source_record": record_ref,
        "host_inspected_source_api": [
            {
                "kind": "METHOD", "owner": "example.Registry",
                "name": "register",
                "parameters": ["example.Registry", "java.lang.String", "java.lang.Object"],
                "static": True,
            },
        ],
    }


@pytest.mark.parametrize("record_ref", [
    "resources_and_ui.registries[0]",
    "resources_and_ui.assets[4]",
    "authority_and_network.synchronization[2]",
])
def test_generic_escalation_replaces_stalled_partial_statements(record_ref):
    body = 'example.Registry.register(registry, "example:value", thing);'
    router = StallingRouter(
        ["java.lang.System.nanoTime();"] * 3, body)
    source = author_java_callback_statements(
        router, [], data_name="member", frame=_frame(record_ref),
        require_effect=True)
    assert source == _frame(record_ref)["prefix"] + body + _frame(record_ref)["suffix"]
    assert len(router.calls) == 4
    assert router.calls[-1][0] == "member_complete_member_recovery_0"
    assert "implementation" in router.calls[-1][1]["properties"]


@pytest.mark.parametrize("bad", [
    "java.lang.System.nanoTime();",
    "if (false) { example.Registry.register(registry, \"example:value\", thing); }",
    "return;",
])
def test_generic_escalation_never_accepts_effect_free_body(bad):
    router = StallingRouter(["java.lang.System.nanoTime();"] * 3, bad)
    with pytest.raises(ValueError, match="SOURCE_MEMBER_RECOVERY_NO_PROGRESS"):
        author_java_callback_statements(
            router, [], data_name="member", frame=_frame("any.record[7]"),
            require_effect=True)


def test_inspected_native_arity_blocks_structural_false_positive():
    evidence = _frame("any.record[7]")["host_inspected_source_api"]
    with pytest.raises(ValueError, match="SOURCE_NATIVE_API_ARITY_MISMATCH"):
        validate_inspected_native_calls(
            'void source() { example.Registry.register("example:value", new Object()); }',
            evidence)
    validate_inspected_native_calls(
        'void source() { example.Registry.register(registry, "example:value", item); }',
        evidence)


def test_unrelated_method_name_is_not_treated_as_inspected_native_call():
    evidence = _frame("any.record[7]")["host_inspected_source_api"]
    validate_inspected_native_calls(
        'void source() { other.register("not a Registry overload"); }', evidence)


def test_recovery_is_replayed_only_after_prejournal_validation(tmp_path):
    from minecraft_mod_ai.construction_journal import JournaledConstructionRouter

    frame = _frame("resources_and_ui.registries[11]")
    spec = {"language": "java", "target_path": "src/main/java/example/Link.java"}
    context = {"target": {"minecraft": "26.2"}, "prerequisite_hashes": {}}
    bad = StallingRouter(
        ["java.lang.System.nanoTime();"] * 3, "java.lang.System.nanoTime();")
    with pytest.raises(ValueError, match="SOURCE_MEMBER_RECOVERY_NO_PROGRESS"):
        author_java_callback_statements(
            JournaledConstructionRouter(bad, tmp_path, spec, context),
            [], data_name="journal_member", frame=frame, require_effect=True)

    # Only admitted statement rows replay. The previously rejected complete
    # member is not promoted to a success record.
    good = StallingRouter(
        ["java.lang.System.nanoTime();"] * 3,
        'example.Registry.register(registry, "example:item", item);')
    source = author_java_callback_statements(
        JournaledConstructionRouter(good, tmp_path, spec, context),
        [], data_name="journal_member", frame=frame, require_effect=True)
    assert "example.Registry.register" in source
    assert [name for name, _ in good.calls] == [
        "journal_member_statement_0_try_0",
        "journal_member_statement_1_try_0",
        "journal_member_statement_1_try_1",
        "journal_member_complete_member_recovery_0",
    ]
    replay = StallingRouter([], "")
    assert author_java_callback_statements(
        JournaledConstructionRouter(replay, tmp_path, spec, context),
        [], data_name="journal_member", frame=frame, require_effect=True,
    ) == source
    assert replay.calls == []


def test_recovery_uses_bounded_member_context_even_for_host_authoring_false():
    import json
    from minecraft_mod_ai.host_java_member_escalation import (
        recover_complete_source_member,
    )

    class CaptureRouter:
        def __init__(self):
            self.messages = None

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.messages = list(messages)
            return {
                "implementation": 'example.Registry.register(registry, "demo:entry", entry);',
            }

    frame = _frame("resources_and_ui.registries[12]")
    frame["host_source_record_payload"] = {
        "kind": "registry", "purpose": "Register a typed item catalog",
        "source_requirement_id": "requirement-b",
    }
    large_unrelated_context = "unrelated prior members " * 6000
    messages = [
        {"role": "system", "content": "Whole-project authoring context"},
        {"role": "user", "content": json.dumps({
            "host_java_authoring": False,
            "response_source_frame": frame,
            "source_platform_record_ref": frame["host_single_source_record"],
            "source_platform_record": frame["host_source_record_payload"],
            "current_unit_purpose": "Register a typed item catalog",
            "declared_member_api": [],
            "inspected_target_api": {
                "target_api": frame["host_inspected_source_api"],
                "class_members": [], "typed_input_producers": [],
            },
            "materialized_prerequisite_api": [],
            "previous_complete_members": [large_unrelated_context],
        })},
    ]
    router = CaptureRouter()
    source = recover_complete_source_member(
        router, messages, data_name="any_record", frame=frame,
        require_effect=True,
        accepted_statements=["AuthoredProgram.initialize();"],
        diagnostic="JAVA_CALLBACK_NO_SEMANTIC_PROGRESS",
    )
    assert "example.Registry.register" in source
    transmitted = json.dumps(router.messages)
    assert frame["host_single_source_record"] in transmitted
    assert "SOURCE_NATIVE_API_ARITY_MISMATCH" not in transmitted
    assert "unrelated prior members" not in transmitted
    assert "AuthoredProgram.initialize" not in transmitted
    assert len(transmitted) < len(large_unrelated_context) // 2
    assert router.messages[0]["role"] == "system"


def test_complete_member_semantic_correction_commits_only_final_effect():
    from minecraft_mod_ai.host_java_member_escalation import recover_complete_source_member

    class CorrectionRouter:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, list(messages)))
            if len(self.calls) == 1:
                return {"implementation": "AuthoredProgram.initialize();"}
            return {
                "implementation": 'example.Registry.register(registry, "demo:entry", value);',
            }

    frame = _frame("resources_and_ui.registries[18]")
    frame["host_source_record_payload"] = {
        "kind": "registry", "purpose": "Register a verified owned value",
    }
    router = CorrectionRouter()
    result = recover_complete_source_member(
        router, [], data_name="source_member", frame=frame,
        require_effect=True, accepted_statements=[],
        diagnostic="JAVA_CALLBACK_NO_SEMANTIC_PROGRESS",
    )
    assert "example.Registry.register" in result
    assert len(router.calls) == 2
    correction = router.calls[1][1][-1]["content"]
    assert "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED" in correction
    assert "AuthoredProgram.initialize" in correction


def test_complete_member_repeated_invalid_body_aborts_without_success():
    from minecraft_mod_ai.host_java_member_escalation import recover_complete_source_member

    class RepetitionRouter:
        calls = 0

        def generate_structured_data(self, *args, **kwargs):
            self.calls += 1
            return {"implementation": "AuthoredProgram.initialize();"}

    router = RepetitionRouter()
    with pytest.raises(ValueError, match="SOURCE_MEMBER_RECOVERY_NO_PROGRESS"):
        recover_complete_source_member(
            router, [], data_name="some_member",
            frame=_frame("resources_and_ui.registries[19]"),
            require_effect=True, accepted_statements=[],
            diagnostic="no semantic progress")
    assert router.calls == 2
