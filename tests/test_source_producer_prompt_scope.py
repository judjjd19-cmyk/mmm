"""Scope source producer evidence independently from behavior state and dispatch."""
from __future__ import annotations

import json

from minecraft_mod_ai.construction_java_context import (
    _source_producer_prerequisites,
    scoped_java_member_messages,
)
from minecraft_mod_ai.host_prerequisite_api import java_api_declarations


def _prerequisites():
    return [
        {"path": "generated/State.java", "source_sha256": "s1", "types": [
            {"owner": "example.State", "members": [
                "public static void initializeState(String key, Object value);",
                "public static void writeState_x(String value);",
            ]},
        ]},
        {"path": "generated/Dispatcher.java", "source_sha256": "s2", "types": [
            {"owner": "example.Dispatcher", "verified_dispatch_ids": ["action-1"],
             "members": ["public static Object invoke(String id, java.util.Map args);"]},
        ]},
        {"path": "generated/Content.java", "source_sha256": "s3", "types": [
            {"owner": "example.Content", "members": [
                "public static final Object ITEM_A;",
            ]},
        ]},
    ]


def _request(*, source=True, behavior=None):
    frame = {"kind": "method", "prefix": "private void linkSource() {\n", "suffix": "\n}"}
    if source:
        frame["host_single_source_record"] = "resources_and_ui.assets[8]"
    frame["host_state_access"] = [{"owner": "example.State", "methods": [
        {"name": "writeState_x", "signature": "public static void writeState_x(String value);"},
    ]}]
    content = {
        "host_java_authoring": bool(source),
        "host_signature": "private void linkSource()",
        "response_source_frame": frame,
        "source_platform_record_ref": frame.get("host_single_source_record"),
        "source_platform_record": {"kind": "registry", "purpose": "Independent source catalog"},
        "assigned_behavior": behavior,
        "declared_member_api": [{"signature": "private void linkSource()"}],
        "host_state_work_order_scope": {"declared_readable": ["x"], "declared_writable": ["x"]},
        "materialized_prerequisite_api": _prerequisites(),
        "inspected_target_api": {"target_api": [], "typed_input_producers": []},
        "api_evidence": {"materialized_prerequisite_api": _prerequisites()},
    }
    return frame, [
        {"role": "system", "content": "Full project inventory"},
        {"role": "user", "content": json.dumps(content)},
    ]


def test_standalone_source_keeps_real_content_without_runtime_state_or_dispatcher():
    frame, request = _request()
    result = scoped_java_member_messages(request, frame)
    scoped = json.loads(result[-1]["content"])
    assert scoped["host_state_access"] == []
    assert "host_state_work_order_scope" not in scoped
    assert [row["path"] for row in scoped["materialized_prerequisite_api"]] == [
        "generated/Content.java"
    ]
    assert scoped["source_platform_record_ref"] == "resources_and_ui.assets[8]"
    assert [row["path"] for row in scoped["api_evidence"]["materialized_prerequisite_api"]] == [
        "generated/Content.java"
    ]
    assert "verified_dispatch_ids" not in json.dumps(scoped)


def test_behavior_with_owner_retains_state_and_dispatch_apis():
    frame, request = _request(behavior={"behavior_id": "b", "state_writes": ["x"]})
    scoped = json.loads(scoped_java_member_messages(request, frame)[-1]["content"])
    assert len(scoped["host_state_access"]) == 1
    assert len(scoped["materialized_prerequisite_api"]) == 3


def test_non_source_member_keeps_unmodified_prerequisites():
    frame, request = _request(source=False)
    scoped = json.loads(scoped_java_member_messages(request, frame)[-1]["content"])
    assert len(scoped["host_state_access"]) == 1
    assert len(scoped["materialized_prerequisite_api"]) == 3


def test_mixed_source_types_keep_the_real_producer():
    records = [{"types": [
        {"owner": "example.State", "members": ["void writeState_x();"]},
        {"owner": "example.RealProducer", "members": ["void register();"]},
    ]}]
    assert _source_producer_prerequisites(records, {"example.State"}) == [
        {"types": [records[0]["types"][1]]}
    ]


def test_source_author_sees_materialized_values_and_usable_methods():
    page = java_api_declarations(
        "package example; public class Devices {"
        "public static final String ID = \"station\";"
        "public static void initialize() { /* class loading hook */ }"
        "public static void publish(String value) { System.out.println(value); }"
        "}", path="src/main/java/example/Devices.java")
    frame, request = _request()
    payload = json.loads(request[-1]["content"])
    payload["materialized_prerequisite_api"] = [page]
    request[-1]["content"] = json.dumps(payload)

    messages = scoped_java_member_messages(request, frame)
    members = json.loads(messages[-1]["content"])["materialized_prerequisite_api"][0]["types"][0]["members"]

    assert "public static void initialize();" in page["types"][0]["members"]
    assert members == ["public static final String ID;", "public static void publish(String value);"]


def test_empty_dispatch_id_list_is_still_a_marked_transport_owner():
    records = [{"types": [{"owner": "example.Transport", "verified_dispatch_ids": [],
                            "members": ["Object invoke(String name);"]}]}]
    assert _source_producer_prerequisites(records, set()) == []



def test_structured_sync_keeps_only_exact_read_accessors():
    frame, request = _request()
    ref = "authority_and_network.synchronization[0]"
    record = {"state": "x, y", "recipients": ["Panel"], "trigger": "updated"}
    frame["host_single_source_record"] = ref
    frame["host_source_record_payload"] = record
    frame["host_state_access"][0]["methods"].extend([
        {"name": "readState_x", "signature": "public static String readState_x();"},
        {"name": "readState_z", "signature": "public static String readState_z();"},
    ])
    request[-1]["content"] = json.dumps({
        **json.loads(request[-1]["content"]), "source_platform_record_ref": ref,
        "source_platform_record": record, "response_source_frame": frame})
    scoped = json.loads(scoped_java_member_messages(request, frame)[-1]["content"])
    assert [row["name"] for row in scoped["host_state_access"][0]["methods"]] == ["readState_x"]
    assert all(row["path"] != "generated/Dispatcher.java"
               for row in scoped["materialized_prerequisite_api"])
