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
    assert router.calls[-1][0] == "member_complete_member_recovery"
    assert "implementation" in router.calls[-1][1]["properties"]


@pytest.mark.parametrize("bad", [
    "java.lang.System.nanoTime();",
    "if (false) { example.Registry.register(registry, \"example:value\", thing); }",
    "return;",
])
def test_generic_escalation_never_accepts_effect_free_body(bad):
    router = StallingRouter(["java.lang.System.nanoTime();"] * 3, bad)
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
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
    with pytest.raises(ValueError, match="JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED"):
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
        "journal_member_complete_member_recovery",
    ]
    replay = StallingRouter([], "")
    assert author_java_callback_statements(
        JournaledConstructionRouter(replay, tmp_path, spec, context),
        [], data_name="journal_member", frame=frame, require_effect=True,
    ) == source
    assert replay.calls == []
