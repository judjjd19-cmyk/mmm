from __future__ import annotations

import minecraft_mod_ai.design_record_runtime as runtime


def test_relation_pages_cannot_author_duplicate_relation_type_siblings(monkeypatch) -> None:
    """A fixed entity pair must never author duplicate relation-type siblings."""

    monkeypatch.setattr(
        runtime,
        "deterministic_model_map",
        lambda _router, values, worker, **_kwargs: [worker(value) for value in values],
    )

    seen_relation_pages: list[tuple[str, ...]] = []
    audit_pages = []

    def fake_selector(
        _router,
        _template,
        _normalized,
        *,
        response_schema,
        selector_context,
        **_kwargs,
    ):
        properties = response_schema["properties"]
        if "edge_adjudication" in selector_context:
            audit_pages.append(selector_context["edge_adjudication"])
            return {row["candidate_id"]: "accepted:" + next(iter(row["evidence"]))
                    for row in selector_context["edge_adjudication"]}
        assert set(properties) == {"relations"}
        fields = tuple(selector_context["ordinary_edges"])
        seen_relation_pages.append(fields)
        # Even a repeated selected ID can produce at most one canonical edge.
        return {"relations": [{"edge": field} for field in (*fields[:2], fields[0])]}

    monkeypatch.setattr(runtime, "_relation_selector", fake_selector)

    records, _ = runtime._run_relations(
        object(),
        "design/content_relation",
        {
            "requirement": "Two UI panels explicitly depend on each other in different ways.",
            "requirements": [],
            "design_contexts": [],
            "entity_ids": ["alpha", "beta"],
            "entities": [
                {"entity_id": "alpha", "kind": "gui", "implementation_obligations": []},
                {"entity_id": "beta", "kind": "gui", "implementation_obligations": []},
            ],
        },
        None,
        None,
    )

    by_pair: dict[tuple[str, str], list[str]] = {}
    for record in records:
        pair = (record["source_id"], record["target_id"])
        by_pair.setdefault(pair, []).append(record["relation_type"])

    assert set(by_pair) == {("alpha", "beta"), ("beta", "alpha")}
    for relation_types in by_pair.values():
        assert len(relation_types) == 2
        assert len(relation_types) == len(set(relation_types))

    # Host-owned edge identities deduplicate repeated sparse selections;
    # there is no count request or a separate request per selected type.
    assert len(seen_relation_pages) == 2
    assert all(len(page) == len(set(page)) for page in seen_relation_pages)

    # A shared audit keeps the same independent source-pair evidence, with
    # no additional inference for each distinct proposal source.
    assert len(audit_pages) == 1
    assert len(audit_pages[0]) == 4
