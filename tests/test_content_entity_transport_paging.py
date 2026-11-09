"""Large content obligations retain every source record across transport pages."""

import pytest

from minecraft_mod_ai.content_design_graph import (
    SlotFillError,
    _author_content_entity_records,
    _content_entity_context_bytes,
)


def _source_context(count=12):
    return {
        "requirement_id": "resource_obligation",
        "requirement": "Each explicit source record must be considered.",
        "coverage_ref": "resources_and_ui.content_definitions",
        "minimum_entity_count": 1,
        "existing_entities": [],
        "source_records": [
            {"source_id": f"source_{i}", "description": "named owner " + ("x" * 6500)}
            for i in range(count)
        ],
    }


def test_source_records_are_partitioned_without_loss_or_reordering(monkeypatch):
    from minecraft_mod_ai import content_design_graph as graph

    monkeypatch.setattr(graph, "_CONTENT_ENTITY_TRANSPORT_PAGE_BYTES", 10_000)
    original = _source_context(9)
    pages = []

    def generate(identifier, context):
        assert identifier == "design/content_entity"
        pages.append(context)
        assert context["minimum_entity_count"] == 0
        return [
            {"entity_id": row["source_id"], "kind": "item", "role": row["description"]}
            for row in context["source_records"]
        ]

    result = _author_content_entity_records(generate, original)
    assert len(pages) > 1
    assert [row["source_id"] for page in pages for row in page["source_records"]] == [
        row["source_id"] for row in original["source_records"]
    ]
    assert len(result) == len(original["source_records"])
    assert original["minimum_entity_count"] == 1
    assert original["source_records"][0]["description"].endswith("x" * 6500)


def test_same_content_owner_across_pages_is_deduplicated(monkeypatch):
    from minecraft_mod_ai import content_design_graph as graph

    monkeypatch.setattr(graph, "_CONTENT_ENTITY_TRANSPORT_PAGE_BYTES", 10_000)
    pages = []

    def generate(_identifier, context):
        pages.append(context)
        return [{"entity_id": "same_id", "kind": "item", "role": "shared"}]

    result = _author_content_entity_records(generate, _source_context(3))
    assert len(pages) > 1
    assert result == [{"entity_id": "same_id", "kind": "item", "role": "shared"}]


def test_nonshardable_context_is_rejected_without_truncating(monkeypatch):
    from minecraft_mod_ai import content_design_graph as graph

    monkeypatch.setattr(graph, "_CONTENT_ENTITY_TRANSPORT_PAGE_BYTES", 100)
    with pytest.raises(SlotFillError, match="CONTEXT_UNSHARDABLE"):
        _author_content_entity_records(
            lambda *_: pytest.fail("must not issue an unbounded request"),
            {"requirement": "unbounded" * 1000},
        )


def test_no_paging_when_context_is_small():
    ctx = {"requirement": "one concrete block", "source_records": [{"id": "b"}]}
    calls = []
    expected = [{"entity_id": "b", "kind": "block", "role": "concrete"}]

    def generate(identifier, value):
        calls.append((identifier, value))
        return expected

    assert _content_entity_context_bytes(ctx) < 32 * 1024
    assert _author_content_entity_records(generate, ctx) == expected
    assert calls == [("design/content_entity", ctx)]
