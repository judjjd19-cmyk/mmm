"""Execute and reject source-data producer/consumer chains independent of prompts."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess

import pytest

from minecraft_mod_ai.java_region_parser import _parse
from minecraft_mod_ai.source_platform_data_compiler import (
    materialize_source_data, source_data_support_members,
)
from minecraft_mod_ai.source_platform_data_consumer import (
    render_source_data_reads, select_source_data_consumer, source_data_input,
    source_data_local, verify_source_data_consumed,
)
from minecraft_mod_ai.source_platform_member_units import (
    source_platform_units, verify_source_platform_source,
)

REF = "resources_and_ui.data_resources[0]"
OWNER = "request_example_1"
BEHAVIOR = "example.apply_values"
RECORD = {"kind": "completely_arbitrary_source_type",
          "purpose": "Apply the approved numeric setting at runtime",
          "production_owner": "independent_schema_owner",
          "source_requirement_id": OWNER}


def _unit():
    return source_platform_units([
        {"record_ref": REF, "record": RECORD},
    ], side="COMMON")[0]


class DataRouter:
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        return {"json_value": json.dumps({"amount": 3, "enabled": True})}


def _source():
    plan = materialize_source_data(
        DataRouter(), _unit(), original_requirement="Apply a feature-supplied setting")
    local = source_data_local(REF)
    reads, names = render_source_data_reads([plan])
    assert names == [local]
    suffix = hashlib.sha256(BEHAVIOR.encode()).hexdigest()[:20]
    helpers = source_data_support_members()
    source = f"""public class Demo {{
    private static int observed = 0;
    {helpers[0]}
    {helpers[1]}
    {plan["member_source"]}
    public void onInitialize() {{
        this.{_unit()["name"]}();
    }}
    private void handleBehavior{suffix}() {{
        {reads[0]}
        if (this.matchesBehavior{suffix}({local})) {{
            this.applyBehavior{suffix}({local});
        }}
    }}
    private boolean matchesBehavior{suffix}(java.util.Map {local}) {{
        return java.lang.Boolean.TRUE.equals({local}.get("enabled"));
    }}
    private boolean applyBehavior{suffix}(java.util.Map {local}) {{
        Demo.observed += ((java.lang.Long) {local}.get("amount")).intValue();
        return true;
    }}
    public static void main(String[] args) {{
        Demo demo = new Demo();
        demo.onInitialize();
        demo.handleBehavior{suffix}();
        if (observed != 3) throw new IllegalStateException("effect not applied");
    }}
}}"""
    spec = {"side": "COMMON", "bindings": {
        "class_name": "Demo", "request_feature_entrypoint": True,
        "source_platform_records_json": json.dumps([
            {"record_ref": REF, "record": RECORD},
        ]),
        "construction_behaviors_json": json.dumps([
            {"behavior_id": BEHAVIOR, "requirement_id": OWNER,
             "intent": "Apply a runtime setting to a real effect"},
        ]),
    }}
    return source, spec, plan


def test_source_consumers_are_bound_by_verified_requirement_not_kind_words():
    unit = _unit()
    behaviors = [
        {"behavior_id": "correct", "requirement_id": OWNER, "intent": "act"},
        {"behavior_id": "unrelated", "requirement_id": "another", "intent": "act"},
    ]
    assert select_source_data_consumer(
        None, unit, behaviors, {"correct": {}},
        requirement="Apply given data") == "correct"
    with pytest.raises(ValueError, match="SOURCE_DATA_EXECUTABLE_CONSUMER_REQUIRED"):
        select_source_data_consumer(
            None, unit, behaviors, {"unrelated": {}},
            requirement="Apply given data")


def test_source_data_input_preserves_compiler_types_and_original_identity():
    source, spec, plan = _source()
    data = source_data_input(plan)
    assert data["name"] == source_data_local(REF)
    assert data["type"] == "java.util.Map"
    assert data["key_types"]["amount"] == "long"
    assert data["key_types"]["enabled"] == "boolean"
    assert data["producer_value_ref"] == REF
    _, root = _parse(source)
    assert not root.has_error
    assert verify_source_data_consumed(source, spec, REF) == BEHAVIOR
    receipt = verify_source_platform_source(source, spec)
    assert receipt["records"][0]["consumer_id"] == BEHAVIOR


def test_source_data_disconnected_getter_or_effect_fails_even_when_writer_exists():
    source, spec, plan = _source()
    bad_getter = source.replace(
        'this.mmmSourceRecordData("' + REF + '")',
        'java.util.Map.of("amount", 3L, "enabled", true)',
    )
    with pytest.raises(ValueError, match="SOURCE_DATA_CONSUMER_NOT_CONNECTED"):
        verify_source_platform_source(bad_getter, spec)
    local = source_data_local(REF)
    bad_effect = source.replace(
        'Demo.observed += ((java.lang.Long) ' + local + '.get("amount")).intValue();',
        'java.lang.System.out.println("unrelated");',
    ).replace(
        'return java.lang.Boolean.TRUE.equals(' + local + '.get("enabled"));',
        'return true;',
    )
    with pytest.raises(ValueError, match="SOURCE_DATA_CONSUMER_NOT_CONNECTED"):
        verify_source_platform_source(bad_effect, spec)
    unowned = json.loads(json.dumps(spec))
    unowned["bindings"]["construction_behaviors_json"] = json.dumps([
        {"behavior_id": BEHAVIOR, "requirement_id": "different"},
    ])
    with pytest.raises(ValueError, match="SOURCE_DATA_CONSUMER_NOT_CONNECTED"):
        verify_source_platform_source(source, unowned)


@pytest.mark.skipif(not shutil.which("javac") or not shutil.which("java"),
                    reason="JDK required to compile and execute generated typed Java")
def test_compiled_source_data_actually_changes_runtime_state(tmp_path):
    source, spec, _ = _source()
    (tmp_path / "Demo.java").write_text(source, encoding="utf-8")
    subprocess.run(["javac", "Demo.java"], cwd=tmp_path, check=True,
                   text=True, capture_output=True, timeout=60)
    subprocess.run(["java", "Demo"], cwd=tmp_path, check=True,
                   text=True, capture_output=True, timeout=60)
    assert verify_source_platform_source(source, spec)["records"][0][
        "consumer_id"] == BEHAVIOR
