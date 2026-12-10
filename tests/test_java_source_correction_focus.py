"""Production (19): a syntax reject must not replay an unchanged 50K prompt."""
from __future__ import annotations

import json

import pytest

import subprocess

from minecraft_mod_ai.construction_source_repair import focused_java_correction_messages
from minecraft_mod_ai.model_adapters.base import AdapterConfig
from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body
from minecraft_mod_ai import llama_exact_context
from minecraft_mod_ai.model_adapters import llama_cpp_adapter
from test_first_pass_java_data_transport import DataRouter

FRAME = {
    "kind": "method", "prefix": "private boolean check(Object value) {\n",
    "suffix": "\n}",
}


def test_focused_retry_preserves_current_contract_not_unrelated_owner_catalog():
    huge = "UNRELATED_OWNER_MEMBER_" * 2600
    source_context = {"role": "user", "content": json.dumps({
        "assigned_behaviors": [{"behavior_id": "a", "intent": "Real gameplay"}],
        "inspected_target_api": {
            "target_api": [{"owner": "example.RealApi", "name": "run"}],
            "class_members": [{"members": [{"description": huge}]}],
        },
        "materialized_prerequisite_api": [{"types": [{"owner": "example.Model",
            "members": ["public static boolean readState_ready();"]}]}],
    })}
    task = {"role": "user", "content": json.dumps({
        "response_source_frame": FRAME,
        "current_unit_purpose": "Verify gameplay event",
        "assigned_behavior": {"behavior_id": "a", "intent": "Real gameplay"},
        "declared_member_api": [{"signature": "private boolean check(Object value)"}],
        "host_signature": "private boolean check(Object value)",
    })}
    messages = [source_context, task]
    focused = focused_java_correction_messages(
        messages, frame=FRAME,
        response=json.dumps({"implementation": "return value instanceof Sample.create();"}),
        diagnostic="missing syntax at 3:48",
    )
    payload = json.loads(focused[-1]["content"])
    assert len(focused[-1]["content"]) < 6000
    assert huge not in focused[-1]["content"]
    assert payload["assigned_behavior"]["intent"] == "Real gameplay"
    assert payload["api_evidence"]["selected_target_api"][0]["name"] == "run"
    assert payload["api_evidence"]["materialized_prerequisite_api"]
    assert payload["previous_implementation"] == "return value instanceof Sample.create();"
    assert payload["immutable_source_frame"] == FRAME


def _scoped_router(monkeypatch, completion):
    adapter = llama_cpp_adapter.LlamaCppAdapter(AdapterConfig(
        role="coder", adapter="llama_cpp", model_id="MiMo", max_new_tokens=8192,
        max_context=32768, extra={"runtime_contract": "mimo", "dynamic_output_budget": True},
    ))
    monkeypatch.setattr(adapter, "_server_url", lambda _request: "http://local/v1")
    monkeypatch.setattr(llama_exact_context, "capacity_safe_payload",
                        lambda _url, payload, **_kwargs: dict(payload))
    monkeypatch.setattr(llama_cpp_adapter, "_completion_message", completion)
    return DataRouter(adapter)


def _last_user(request):
    return json.loads(next(row["content"] for row in reversed(request["messages"])
                           if row["role"] == "user"))


def test_scoped_router_repairs_compile_failure_without_replaying_large_unrelated_inventory(monkeypatch, tmp_path):
    calls = []

    def completion(_url, payload):
        calls.append(payload)
        body = ('return value instanceof java.lang.String.valueOf("x");'
                if len(calls) == 1 else "return value instanceof java.lang.String;")
        return {"content": json.dumps({"implementation": body})}

    long_info = "UNRELATED_MODEL_INVENTORY_" * 2200
    msgs = [
        {"role": "user", "content": json.dumps({
            "inspected_target_api": {"target_api": [], "class_members": [long_info]},
            "assigned_behaviors": [{"behavior_id": "test", "intent": "predicate"}],
        })},
        {"role": "user", "content": json.dumps({
            "response_source_frame": FRAME,
            "current_unit_purpose": "Match a type using a valid Java expression",
            "assigned_behavior": {"behavior_id": "test", "intent": "predicate"},
            "host_signature": "private boolean check(Object value)",
        })},
    ]
    def validate_compiles(member):
        file = tmp_path / "Probe.java"
        file.write_text("class Probe {\n" + member + "\n}", encoding="utf-8")
        result = subprocess.run(["javac", str(file)], capture_output=True, text=True,
                                check=False, timeout=20)
        if result.returncode != 0:
            raise ValueError("REJECTED_BY_JAVAC: " + result.stderr)

    result = author_scoped_source_body(
        _scoped_router(monkeypatch, completion), msgs,
        data_name="test_compile_recovery", frame=FRAME, require_effect=False,
        source_validator=validate_compiles,
    )
    assert result == FRAME["prefix"] + "return value instanceof java.lang.String;" + FRAME["suffix"]
    assert len(calls) == 2
    assert all("UNRELATED_MODEL_INVENTORY" not in str(call["messages"]) for call in calls)
    assert len(str(calls[1]["messages"])) < len(long_info) / 3
    correction = _last_user(calls[1])
    assert correction["immutable_signature"] == FRAME["prefix"]
    assert "valueOf" in correction["previous_implementation"]["implementation"]
    assert "REJECTED_BY_JAVAC" in correction["diagnostic"]


def test_surplus_body_brace_does_not_hide_the_actual_state_abi_failure():
    from minecraft_mod_ai.construction_source_repair import assemble_java_implementation

    frame = {**FRAME, "host_state_access": [{
        "owner": "example.AuthoredStateModel",
        "methods": [{"name": "readState_balance", "signature": "public static int readState_balance();"}],
    }]}
    response = json.dumps({"implementation":
        'return AuthoredStateModel.getState("missing") != null;\n}'})
    with pytest.raises(ValueError, match="JAVA_HOST_RAW_STATE_ACCESS") as caught:
        assemble_java_implementation(response, frame)
    assert caught.value.failed_response == response
    assert caught.value.failed_source == (
        FRAME["prefix"] + 'return AuthoredStateModel.getState("missing") != null;' + FRAME["suffix"]
    )


def test_focused_retry_keeps_verified_receiver_and_callback_result_contracts():
    receiver = {"verified_class": "example.Player", "members": [{
        "owner": "example.Player", "name": "getUUID", "parameters": [],
        "return_type": "java.util.UUID", "kind": "METHOD",
    }]}
    callback = {"verified_class": "example.Result", "members": [{
        "owner": "example.Result", "name": "PASS", "kind": "FIELD",
        "return_type": "example.Result", "static": True,
    }]}
    messages = [{"role": "user", "content": json.dumps({
        "inspected_target_api": {"target_api": [{
            "owner": "example.Player", "name": "Player", "kind": "CLASS",
        }], "class_members": [receiver]},
    })}, {"role": "user", "content": json.dumps({
        "response_source_frame": FRAME, "callback_input_api": [callback],
    })}]
    focused = focused_java_correction_messages(messages, frame=FRAME,
        response='{"implementation":"return bad;"}', diagnostic="cannot find symbol")
    payload = json.loads(focused[-1]["content"])
    assert payload["callback_input_api"] == [callback]
    assert payload["api_evidence"]["class_members"][0]["members"] == receiver["members"]


def test_scoped_correction_receives_state_error_and_preserves_wrapper(monkeypatch):
    calls = []
    frame = {**FRAME, "host_state_access": [{
        "owner": "example.AuthoredStateModel", "methods": [{"name": "readState_balance"}],
    }]}
    rejected = 'return AuthoredStateModel.getState("balance") != null;'
    corrected = "return AuthoredStateModel.readState_balance() > 0;"

    def completion(_url, request):
        calls.append(request)
        if len(calls) == 1:
            body = rejected
        else:
            payload = _last_user(request)
            assert "JAVA_HOST_RAW_STATE_ACCESS" in payload["diagnostic"]
            assert payload["immutable_signature"] == frame["prefix"]
            assert payload["previous_implementation"] == {"implementation": rejected}
            assert "readState_balance" in str(request["messages"])
            body = corrected
        return {"content": json.dumps({"implementation": body})}

    source = author_scoped_source_body(
        _scoped_router(monkeypatch, completion), [], data_name="state_failure",
        frame=frame, require_effect=False,
    )
    assert source == frame["prefix"] + corrected + frame["suffix"]
    assert len(calls) == 2
