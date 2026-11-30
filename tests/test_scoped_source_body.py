import json

from minecraft_mod_ai.host_java_member_escalation import author_scoped_source_body


def test_scoped_body_implements_real_member_without_operation_graph():
    frame = {"kind": "method", "prefix": "private static void connect() {\n",
             "suffix": "\n}", "host_single_source_record": "resources[0]"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            assert list(parameters["properties"]) == ["implementation"]
            return {"implementation": "example.External.publish(7);"}

    assert author_scoped_source_body(
        Router(), [], data_name="connect", frame=frame
    ) == frame["prefix"] + "example.External.publish(7);" + frame["suffix"]
    assert calls == ["connect_body"]


def test_scoped_body_corrects_invalid_body_without_repeating_graph():
    frame = {"kind": "method", "prefix": "private static void connect() {\n",
             "suffix": "\n}", "host_single_source_record": "resources[0]"}
    calls = []

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            calls.append(data_name)
            if len(calls) == 1:
                return {"implementation": "java.lang.System.nanoTime();"}
            assert "JAVA_MEMBER_RECOVERY_EFFECT_REQUIRED" in json.loads(messages[-1]["content"])["diagnostic"]
            return {"implementation": "example.External.publish(7);"}

    source = author_scoped_source_body(Router(), [], data_name="connect", frame=frame)
    assert "publish(7)" in source
    assert calls == ["connect_body", "connect_body_correction"]
