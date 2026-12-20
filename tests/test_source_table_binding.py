"""Compile and run the Java emitted for a split registry with mixed columns."""
import shutil
import subprocess

import pytest

from minecraft_mod_ai.source_consumer_inputs import (
    source_input_bindings,
    source_input_prelude,
)
from minecraft_mod_ai.source_producer_abi import verify_required_source_reads
from minecraft_mod_ai.source_table_binding import bind_table_fields, lower_table_body

TABLE = "java.util.Map<java.lang.String, java.util.Map<java.lang.String, java.lang.Integer>>"
SUFFIX = "a" * 20
READER = "readSourcePart" + SUFFIX
INPUT = {"java_type": TABLE, "owner": "Api", "name": READER, "field": "__mmmSourceSlot" + SUFFIX,
         "signature": f"public static {TABLE} {READER}()", "atomic_ref": "base"}
ATOMS = [{"atomic_ref": ref, "record": {"purpose": "Load identifiers, weights and display_name_key"}}
         for ref in ("rows", "merge")]
FIELD = {"type": TABLE, "name": "values", "static": True,
         "host_source_auxiliary": True, "purpose": "Static property cache"}


def test_ambiguous_or_incompatible_tables_are_not_assigned():
    parts = {"fields": [FIELD]}
    assert bind_table_fields(parts, ATOMS, {"merge": [INPUT, INPUT]}) is parts
    assert bind_table_fields(parts, ATOMS, {"merge": [{**INPUT, "java_type": "long"}]}) is parts
    many = {"fields": [FIELD, {**FIELD, "name": "other"}]}
    assert bind_table_fields(many, ATOMS, {"merge": [INPUT]}) is many


@pytest.mark.parametrize("copy", [
    f"""{TABLE} data = new java.util.LinkedHashMap<>();
if (__mmmSourceInput0 != null) {{ data.putAll(__mmmSourceInput0); }}
data.computeIfAbsent("x", k -> new java.util.LinkedHashMap<>());
values = data;""",
    f"""{TABLE} data = __mmmSourceInput0;
if (data == null) {{ data = new java.util.LinkedHashMap<>(); }}
values = data;""",
])
def test_merge_preserves_defaults_text_and_reader_values(tmp_path, copy):
    parts = bind_table_fields({"fields": [FIELD]}, ATOMS, {"merge": [INPUT]})
    frame = {"host_table_binding": parts["host_table_binding"], "host_source_producer_owner": "Cache",
             "host_single_source_record": "rows"}
    rows = lower_table_body(f"""{TABLE} store = new java.util.LinkedHashMap<>();
{TABLE} row = new java.util.LinkedHashMap<>();
row.put("count", 7);
row.put("label", "topic.name");
store.put("x", row);
Cache.values = store;""", frame)
    inputs = source_input_bindings([INPUT])
    frame.update(host_single_source_record="merge", host_required_source_readers=[INPUT],
                 host_source_input_bindings=inputs)
    prelude = source_input_prelude(inputs)
    with pytest.raises(ValueError, match="SOURCE_STORAGE_CONSUMER_UNCONNECTED"):
        verify_required_source_reads(prelude + copy, frame)
    body = prelude + lower_table_body(copy, frame)
    verify_required_source_reads(body, frame)
    if not shutil.which("javac"):
        pytest.skip("JDK required")
    source = tmp_path / "Cache.java"
    source.write_text(f"""class Api {{
 static {TABLE} {READER}() {{ return java.util.Map.of("x", java.util.Map.of("extra", 5)); }}
}}
class Cache {{
 static {TABLE} values = java.util.Map.of("x", java.util.Map.of("old", 1));
 static {parts["fields"][1]["type"]} values_text = new java.util.LinkedHashMap<>();
 static void rows() {{ {rows} }}
 static void merge() {{ {body} }}
 public static void main(String[] args) {{
  rows(); merge(); rows(); merge();
  if (!values.get("x").equals(java.util.Map.of("extra",5,"old",1,"count",7))
      || !"topic.name".equals(values_text.get("x").get("label"))) throw new AssertionError();
 }}
}}""", encoding="utf-8")
    subprocess.run(["javac", str(source)], check=True, timeout=60)
    subprocess.run(["java", "-cp", str(tmp_path), "Cache"], check=True, timeout=30)
