from types import SimpleNamespace

from minecraft_mod_ai.source_behavior_presentation import (
    CLIENT, COMMON, KEY, _semantic_identity, needs_behavior_side_authoring,
    presentation_behavior_ids, presentation_records, snapshot_routes,
)


def _plan():
    prompt = "Build a machine and show its live pressure."
    req = {"requirement_id": "r1", "statement": prompt,
           "source_span": {"start": 0, "end": len(prompt), "text": prompt}}
    view = {"behavior_id": "read", "requirement_id": "r1", "intent": "Show live pressure",
            "trigger": "Client draws machine overlay", "effects": "Display pressure",
            "source_quote": prompt, "state_reads": ["pressure"], "state_writes": []}
    write = {**view, "behavior_id": "write", "effects": "Change pressure",
             "state_writes": ["pressure"]}
    scope = {"requirements": [req], "behavior_requirements": [view, write]}
    scope[KEY] = {row["behavior_id"]: {"source_sha256": _semantic_identity(row), "side": CLIENT}
                  for row in (view, write)}
    return SimpleNamespace(request_scope=scope, requested_prompt=prompt)


def test_client_route_preserves_source_and_never_moves_writes():
    plan = _plan()
    assert presentation_behavior_ids(plan.request_scope) == {"read"}
    assert not needs_behavior_side_authoring({"request_scope": plan.request_scope})
    items = presentation_records(plan)
    assert len(items) == 1
    assert items[0]["record"]["source_behavior"] == plan.request_scope["behavior_requirements"][0]
    plan.request_scope["behavior_requirements"][0]["effects"] = "Different duty"
    assert not presentation_behavior_ids(plan.request_scope)
    assert needs_behavior_side_authoring({"request_scope": plan.request_scope})


def test_snapshot_routes_use_actual_catalogue_and_never_invent_state(monkeypatch):
    from minecraft_mod_ai import source_cross_side_reads
    monkeypatch.setattr(source_cross_side_reads, "_catalogue",
        lambda sections, **kw: {"pressure": {"owner": "world", "type": "double"}})
    items = presentation_records(_plan())
    route, = snapshot_routes({}, items).values()
    assert route["fields"] == {"pressure": {"type": "double", "scope": "world"}}
    assert route["recipients"][0]["presentation_ref"] == items[0]["record_ref"]
    assert set(route["recipients"][0]["getters"]) == {"pressure"}
    monkeypatch.setattr(source_cross_side_reads, "_catalogue", lambda *a, **kw: {})
    assert snapshot_routes({}, items) == {}


def test_existing_native_or_ui_owner_is_not_reclassified():
    plan = _plan()
    plan.request_scope["behavior_requirements"][0]["event_binding"] = "native"
    assert not presentation_behavior_ids(plan.request_scope)
