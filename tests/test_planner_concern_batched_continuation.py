"""Host batches independent continuation counts without giving up full row scope."""
import json


from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns


def _request(*, model, section="persistence", feature=None):
    counts = {name: 0 for name in DETAIL_RECORDS[section]}
    for name in list(counts)[:4]:
        counts[name] = 1
    return design._PlannerSectionRequest(
        router=model, prompt="Independent authored feature summary",
        section=section, completed={}, media_paths=(),
        chunks=pack_section_concerns(section, record_counts=counts),
        slots=1, record_counts=counts, feature=feature,
    )


def test_batched_count_reduces_independent_model_calls_and_retains_source_authority(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    calls = []
    def author(router, role, messages, *, response_schema, **kwargs):
        context = json.loads(messages[-1]["content"])
        calls.append((context, response_schema))
        return {name: str(i + 1) for i, name in
                enumerate(response_schema["required"])}
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", author)
    feature = {"requirement_id": "r1",
               "source_span": {"text": "여러 개의 독립 기능을 구현해줘."}}
    request = _request(model=object(), feature=feature)
    monkeypatch.setattr(design, "_reconcile_duplicate_concern_continuation",
                        lambda *_args, **_kwargs: {
                            "source_quote": feature["source_span"]["text"],
                            "missing_action": "distinct feature operation",
                        })
    active = list(request.record_counts)[:4]
    initial = {
        name: ([{"source_requirement_id": "r1", "task": name}], [])
        for name in active
    }
    result = design._batched_concern_additional_record_totals(
        request, initial, active)
    assert len(calls) == 2  # Three concerns in the first batch, one in the next.
    assert result == {active[0]: 1, active[1]: 2, active[2]: 3, active[3]: 1}
    assert all(ctx["original_source"] == feature["source_span"]["text"]
               for ctx, schema in calls)
    assert sum(len(ctx["concerns"]) for ctx, _schema in calls) == 4
    assert all(ctx["concerns"][0]["first_page_records"] for ctx, _schema in calls)



def test_coverage_and_count_are_decided_in_one_call(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    calls = []
    def author(_router, _role, messages, *, response_schema, **kwargs):
        assert "gap_status" not in response_schema["properties"]
        assert "Evaluate source coverage in this same call" in messages[0]["content"]
        calls.append(("count", messages[-1]["content"]))
        return {name: "0" for name in response_schema["required"]}

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", author)
    feature = {
        "requirement_id": "seasonal-mechanics",
        "source_span": {"text": "Seasonally unlock farmable crops."},
    }
    request = _request(model=object(), section="algorithm", feature=feature)
    name = "formulae"
    initial = {
        name: ([{
            "expression": "unlocked = crop.season == active_season",
            "unit": "crops", "rounding": "none", "clamping": "none",
        }], []),
    }
    result = design._batched_concern_additional_record_totals(
        request, initial, [name])
    assert result[name] == 0
    assert [kind for kind, _ in calls] == ["count"]


def test_proven_extra_rows_remain_available_without_prompt_specific_limits(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    def author(_router, _role, messages, *, response_schema, **kwargs):
        if "gap_status" in response_schema["properties"]:
            return {
                "gap_status": "missing_current_concern",
                "source_quote": "plant crops and harvest crops",
                "missing_action": "Independently handle harvest crop state.",
            }
        return {name: "2" for name in response_schema["required"]}

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", author)
    feature = {
        "requirement_id": "two-source-actions",
        "source_span": {"text": "plant crops and harvest crops"},
    }
    request = _request(model=object(), section="algorithm", feature=feature)
    name = "steps"
    result = design._batched_concern_additional_record_totals(
        request, {name: ([{"step": "plant crops"}], [])}, [name])
    assert result[name] == 2


def test_regular_section_uses_first_pass_exactly_once_and_no_extra_authoring_when_zero(monkeypatch):
    calls = []
    section = "persistence"
    request = _request(model=object(), section=section)
    indexed, pages, order = design._index_concern_pages(request.chunks)

    def generate(request, concern, page_specs, *, initial_only=False,
                 initial_override=None, additional_total_override=None, **kwargs):
        if initial_only:
            calls.append((concern, "initial"))
            return ([{"value": concern}], [(i, {concern: [{"value": concern}]})
                                           for i, _ in page_specs])
        assert initial_override is not None
        assert additional_total_override == 0
        calls.append((concern, "continuation"))
        return initial_override

    def totals(request, initial, order):
        assert all(name in initial for name in order)
        return {name: 0 for name in order}

    monkeypatch.setattr(design, "_generate_concern_pages", generate)
    monkeypatch.setattr(design, "_batched_concern_additional_record_totals", totals)
    output = design._regular_section_page_results(
        request, indexed, pages, order, allow_parallel=False)
    assert len(output) == len(indexed)
    assert all(calls.count((name, "initial")) == 1 for name in order)
    assert all(calls.count((name, "continuation")) == 1 for name in order)


def test_short_source_preserves_large_counts_without_extra_model_review(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    calls = []
    def author(_router, _role, messages, *, response_schema, **kwargs):
        calls.append(response_schema)
        assert all("maxLength" not in field for field in response_schema["properties"].values())
        return {"steps": "15", "branches": "60"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    request = _request(model=object(), section="algorithm",
                       feature={"requirement_id": "r", "source_span": {"text": "Build complex crops."}})
    initial = {name: ([{"value": name}], []) for name in ("steps", "branches")}
    assert design._batched_concern_additional_record_totals(
        request, initial, ["steps", "branches"]) == {"steps": 15, "branches": 60}
    assert len(calls) == 1


def test_scoped_batch_only_selects_concerns_that_need_a_source_action():
    class Router:
        def generate_text(self, role, messages, *, response_schema, **kwargs):
            assert response_schema["properties"] == {
                "steps": {"type": "boolean"}, "branches": {"type": "boolean"}}
            return json.dumps({"steps": True, "branches": False})

    feature = {"statement": "Implement the action", "source_span": {"text": "Perform the action"}}
    request = _request(model=Router(), section="algorithm", feature=feature)
    initial = {name: ([{"value": name}], []) for name in ("steps", "branches")}
    select = design._batched_concern_additional_record_totals
    assert select(request, initial, ["steps", "branches"]) == {"steps": None, "branches": 0}
    assert select(request, initial, ["steps"]) == {"steps": None}
