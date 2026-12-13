"""Relation pages follow the real model context, not an unrelated fixed byte cap."""
from types import SimpleNamespace

from minecraft_mod_ai.content_relation_adjudication import _relation_page_requires_split


def _router(context, input_cap=0):
    config = SimpleNamespace(adapter="test", max_context=context, max_input_tokens=input_cap)
    return SimpleNamespace(profile="test", registry=SimpleNamespace(role=lambda *_: config))


def test_relation_page_packs_shared_evidence_without_changing_pair_choices():
    candidates = [{"source_id": "a", "target_id": str(i)} for i in range(12)]
    payload = {"evidence_catalog": {"w0": {"text": "shared source evidence " * 1100}},
               "edge_adjudication": candidates}
    properties = {"c" + str(i): {"type": "string", "enum": ["not_required", "accepted:e0"]}
                  for i in range(len(candidates))}
    schema = {"type": "object", "properties": properties,
              "required": list(properties), "additionalProperties": False}
    assert _relation_page_requires_split(_router(8192), candidates, payload, schema)
    assert not _relation_page_requires_split(_router(32768), candidates, payload, schema)
    assert _relation_page_requires_split(_router(32768, 4096), candidates, payload, schema)
    assert _relation_page_requires_split(object(), candidates, payload, schema)
    assert not _relation_page_requires_split(_router(1024), candidates[:1], payload, schema)
    assert payload["edge_adjudication"] == candidates
    assert schema["required"] == list(properties)
