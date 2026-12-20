"""Regression for the 2026-12-08 Colab planner continuation failure."""
from dataclasses import replace

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns


SOURCE = "Grow different crops each season and cook harvested crops."
FEATURE = {
    "requirement_id": "seasonal-growth",
    "statement": "Implement seasonal crop growth and planting.",
    "source_span": {"text": SOURCE},
}


def request_for(section="state_model", concern="updates"):
    counts = dict.fromkeys(DETAIL_RECORDS[section], 0)
    counts[concern] = 1
    request = design._PlannerSectionRequest(
        router=object(), prompt=SOURCE, section=section, completed={},
        media_paths=(), chunks=pack_section_concerns(section, record_counts=counts),
        slots=1, record_counts=counts, feature=FEATURE,
    )
    pages = [(i, p) for i, p in enumerate(request.chunks, 1) if p[0] == concern]
    return request, pages


def fake_transport(monkeypatch, count):
    calls = []
    monkeypatch.setattr(
        design, "_generate_concern_additional_record_total",
        lambda *_args, **_kwargs: count,
    )

    def generate(_router, _prompt, *, page, section_context, record_counts, **_kw):
        concern = page.concerns[0]
        context = section_context or {}
        gap = context.get("uncovered_source_action")
        calls.append((record_counts[concern], gap))
        token = "new" if gap else "first"
        return {concern: [
            {name: token + "_" + name for name in page.concerns.field_projection[concern]}
        ]}

    monkeypatch.setattr(design, "_generate_authored_chunk", generate)
    monkeypatch.setattr(design, "_generate_source_gap_targeted_page", generate)
    return calls


def test_scoped_feature_goes_directly_to_its_next_source_action(monkeypatch):
    calls = fake_transport(monkeypatch, 0)
    def forbidden(*args, **kwargs):
        raise AssertionError("A scoped feature must not ask for a count")
    monkeypatch.setattr(design, "_generate_concern_additional_record_total", forbidden)
    request, pages = request_for()
    reviews = []

    def review(*_args, **kwargs):
        assert kwargs["feature"] == FEATURE
        reviews.append(len(kwargs["accepted"]))
        return None

    monkeypatch.setattr(design, "_reconcile_duplicate_concern_continuation", review)
    rows, result = design._generate_concern_pages(request, "updates", pages)
    assert len(rows) == 1
    assert reviews == [1]
    assert all(count == 1 and gap is None for count, gap in calls)
    assert all(len(value["updates"]) == 1 for _, value in result)


def test_positive_gap_drives_exactly_one_typed_state_row_then_reaudit(monkeypatch):
    calls = fake_transport(monkeypatch, 100237684984584704)
    request, pages = request_for()
    gap = {"source_quote": "different crops each season",
           "missing_action": "Update eligible crops on season change"}
    reviews = []

    def review(*_args, **kwargs):
        reviews.append(len(kwargs["accepted"]))
        return gap if len(kwargs["accepted"]) == 1 else None

    monkeypatch.setattr(design, "_reconcile_duplicate_concern_continuation", review)
    rows, result = design._generate_concern_pages(request, "updates", pages)
    assert len(rows) == 2
    assert reviews == [1, 2]
    assert all(count == 1 for count, _ in calls)
    assert [value for _, value in calls if value] == [gap] * len(pages)
    assert all(len(value["updates"]) == 2 for _, value in result)


def test_unscoped_large_estimate_is_also_reviewed(monkeypatch):
    fake_transport(monkeypatch, 100237684984584704)
    request, pages = request_for()
    request = replace(request, feature=None)
    monkeypatch.setattr(design, "_reconcile_duplicate_concern_continuation",
                        lambda *_a, **_kw: None)
    rows, _ = design._generate_concern_pages(request, "updates", pages)
    assert len(rows) == 1


def test_reviewer_gets_feature_scope_without_replacing_original_source(monkeypatch):
    import json
    from minecraft_mod_ai import fixed_template_generation

    def classify(_router, _role, messages, **_kwargs):
        evidence = json.loads(messages[-1]["content"])
        assert evidence["original_user_source"] == SOURCE
        assert evidence["active_feature_scope"]["active_statement"] == FEATURE["statement"]
        assert "neighboring features" in messages[0]["content"]
        return {"gap_status": "missing_other_concern", "source_quote": "",
                "missing_action": ""}

    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", classify)
    assert design._reconcile_duplicate_concern_continuation(
        object(), SOURCE, section="state_model", concern="updates",
        accepted=[], rejected=[], remaining=100237684984584704,
        original_source_text=SOURCE, feature=FEATURE,
    ) is None


def test_state_transport_receives_gap_in_both_typed_paths(monkeypatch):
    from minecraft_mod_ai import planner_state_authoring

    seen = []
    def capture(_router, prompt, **kwargs):
        assert "Update eligible crops on season change" in prompt
        seen.append(kwargs)
        return {"updates": []}

    monkeypatch.setattr(planner_state_authoring, "author_state_field_page", capture)
    monkeypatch.setattr(planner_state_authoring, "author_state_semantic_page", capture)
    gap = {"source_quote": "different crops each season",
           "missing_action": "Update eligible crops on season change"}
    ctx = {"accepted_prior_records": {"updates": []},
           "uncovered_source_action": gap}
    for field in ("trigger", "mutation"):
        page = design._PlannerPageRequest(
            section="state_model", chunk_index=1, chunk_count=1,
            concerns=("updates",), completed={}, media_paths=(),
        )
        schema = {"properties": {"updates": {"minItems": 1, "maxItems": 1,
                    "items": {"required": [field]}}}}
        design._generate_authored_page_value(
            object(), SOURCE, (), page, schema, None, section_context=ctx,
        )
    assert len(seen) == 2
