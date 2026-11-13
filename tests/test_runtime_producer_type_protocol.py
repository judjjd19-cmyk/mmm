"""Value producer type selection must not inherit event callback void."""
import json

import pytest

from minecraft_mod_ai.first_pass_java_source import _one_structured_action

from minecraft_mod_ai.runtime_producer_type_protocol import (
    observer_body_source_messages, observer_type_request,
)

EVENT = {"event_id": "fabric#tick",
         "parameters": ["net.minecraft.server.level.ServerLevel"],
         "return_type": "void"}
UNIT = {"name": "observeA", "host_observer_name": "world_ledger",
        "verified_event_callback": EVENT}
BEHAVIOR = {"behavior_id": "b1", "intent": "Track world ledger",
            "runtime_state_reads": ["world_ledger"]}


def _messages():
    payload = {
        "assigned_behaviors": [BEHAVIOR],
        "owned_runtime_records": [
            {"record_ref": "inputs.ledger", "record": {
                "name": "world_ledger", "type": "object", "unit": "per-level ledger"}},
            {"record_ref": "irrelevant.0", "record": {
                "name": "other_topic", "notes": "X" * 100_000}},
        ],
        "materialized_prerequisite_api": [{
            "path": "src/main/java/example/VerifiedLedger.java",
            "types": [{"owner": "example.VerifiedLedger",
                       "members": ["public static example.VerifiedLedger read();"]}],
        }],
        "inspected_target_api": {"irrelevant_blob": "Y" * 100_000},
    }
    return [{"role": "user", "content": json.dumps(payload)}]


def test_value_type_is_bounded_and_nonvoid():
    messages, schema = observer_type_request(
        unit=UNIT, behavior=BEHAVIOR, source_work={}, original_messages=_messages(),
    )
    choices = schema["properties"]["value_type"]["enum"]
    assert "void" not in choices and "java.lang.Void" not in choices
    assert "example.VerifiedLedger" in choices
    assert "java.util.Map<String, Long>" in choices
    assert "inputs.ledger" in messages[1]["content"]
    assert "X" * 1000 not in messages[1]["content"]
    assert "irrelevant_blob" not in messages[1]["content"]
    assert len(messages[1]["content"]) < 10000


def test_observer_body_handoff_preserves_source_api_not_unrelated_worksheet():
    messages = observer_body_source_messages(
        unit=UNIT, behavior=BEHAVIOR, source_work={},
        original_messages=_messages(),
    )
    assert "example.VerifiedLedger" in messages[1]["content"]
    assert "public static example.VerifiedLedger read();" in messages[1]["content"]
    assert "irrelevant_blob" not in messages[1]["content"]
    assert "other_topic" not in messages[1]["content"]
    assert len(messages[1]["content"]) < 10000


def test_native_value_type_validator_rejects_void_even_if_model_emits_it():
    messages, schema = observer_type_request(
        unit=UNIT, behavior=BEHAVIOR, source_work={}, original_messages=_messages(),
    )

    class InvalidTypeRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {"value_type": "void"}

    with pytest.raises(Exception):
        _one_structured_action(
            InvalidTypeRouter(), messages, name="test_runtime_value_type",
            schema=schema, page_structure=False,
        )


def test_native_value_type_validator_accepts_map_value():
    messages, schema = observer_type_request(
        unit=UNIT, behavior=BEHAVIOR, source_work={}, original_messages=_messages(),
    )

    class ValidTypeRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {"value_type": "java.util.Map<String, Long>"}

    result = _one_structured_action(
        ValidTypeRouter(), messages, name="test_runtime_value_type",
        schema=schema, page_structure=False,
    )
    assert result["value_type"] == "java.util.Map<String, Long>"
