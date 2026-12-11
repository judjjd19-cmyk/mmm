"""Fixed map addresses are assembled by the host in all gameplay domains."""
import json

from minecraft_mod_ai.source_conversion_metadata import author_conversion_metadata
from minecraft_mod_ai.source_platform_data_compiler import _source_data_from_nodes
from minecraft_mod_ai.runtime_data_record_views import extend_conversion_table


def test_independent_row_metadata_cannot_change_existing_conversion_ports():
    table = {
        "route/~a": {"ingredients": ["mod:cell", "mod:cell"], "result": "mod:charge"},
        "route/b": {"ingredients": ["mod:metal"], "result": "mod:plate"},
    }
    calls = []
    def collect(router, messages, name, **kwargs):
        request = json.loads(messages[-1]["content"])
        calls.append(request["current_fixed_row_id"])
        assert request["immutable_row"] == table[calls[-1]]
        assert "runtime_conversion_table" not in request["original_data_contract"]
        assert kwargs == {"fixed_root_kind": "map"}
        return {"root_kind": "map", "root_text": "", "nodes": [
            {"path": "/duration", "kind": "integer", "text": str(len(calls) * 20)},
            # Even an accidental re-authorship is replaced by the host.
            {"path": "/ingredients", "kind": "list", "text": ""},
            {"path": "/ingredients/0", "kind": "string", "text": "wrong:port"},
            {"path": "/result", "kind": "string", "text": "wrong:item"},
        ]}
    candidate = author_conversion_metadata(None, table=table, record={
        "kind": "machine", "purpose": "Timed conversions",
        "runtime_conversion_table": table, "runtime_conversion_details": {
            "route/~a": "20 ticks", "route/b": "40 ticks"},
    }, source_quote="Create a machine", identity="test", collect_pages=collect,
        decode_nodes=_source_data_from_nodes)
    metadata = _source_data_from_nodes(candidate)
    assert metadata == {"route/~a": {"duration": 20}, "route/b": {"duration": 40}}
    result = extend_conversion_table(table, metadata)
    assert calls == list(table)
    for index, (key, fixed) in enumerate(table.items(), 1):
        assert result[key] == {**fixed, "duration": index * 20}
