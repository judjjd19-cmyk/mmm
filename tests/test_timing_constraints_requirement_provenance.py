"""Cross-stage timing provenance regression from planning-logs (29)."""

from __future__ import annotations

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planning_detail_slots import record_field_schema
from minecraft_mod_ai.planning_timing_provenance import (
    invented_numeric_timing_fields,
    original_request_has_timing,
    original_request_only,
)
from minecraft_mod_ai.worksheet_atomic_chunker import (
    WorksheetConcernChunk,
    worksheet_chunk_schema,
)


ORIGINAL = (
    "우주모드 인데 자원파밍 돈모으기 거래 등으로 우주선을 부위마다 "
    "만들어서 무기 선원 우주선 성능을 업그레이드 할 수 있게 해줘"
)
FOCUSED = (
    "Original request (context; do not author neighboring features):\n"
    + ORIGINAL + "\n\nACTIVE REQUEST FEATURE:\n"
    + '{"requirement_id":"spacecraft","statement":"Build spacecraft"}'
    + "\n\nCanonical prerequisite design:\n"
    + '{"ordering_and_timing":[{"cooldown":"craft: 120s; upgrade: 180s"}]}'
)


def _page():
    return WorksheetConcernChunk(
        ("ordering_and_timing",), {"ordering_and_timing": ("cooldown",)}
    )


def _request():
    return design._PlannerPageRequest(
        "behavior_contract", 1, 1, _page(), {}, (),
    )


def test_origin_excludes_already_invented_prerequisite_timing():
    assert original_request_only(FOCUSED) == ORIGINAL
    assert not original_request_has_timing(FOCUSED)
    assert original_request_has_timing(ORIGINAL + " 공격 간격 2초")
    assert original_request_has_timing(ORIGINAL + " 쿨다운 설정")


def test_timing_field_schema_has_explicit_absence():
    field = record_field_schema(
        "behavior_contract", "ordering_and_timing", "cooldown",
    )
    assert field["type"] == ["string", "null"]
    assert "null" in worksheet_chunk_schema(
        "behavior_contract", _page(), record_counts={"ordering_and_timing": 1},
    )["properties"]["ordering_and_timing"]["items"]["properties"]["cooldown"]["type"]


def test_unrequested_cooldown_is_null_without_asking_model():
    class ForbiddenModel:
        def generate_text(self, *args, **kwargs):
            raise AssertionError("No authorized cooldown model call")

    result = design._generate_authored_chunk(
        ForbiddenModel(), FOCUSED,
        page=_request(), record_counts={"ordering_and_timing": 1},
    )
    assert result == {"ordering_and_timing": [{"cooldown": None}]}


def test_unsupported_timing_durations_are_detected_before_merge():
    emitted = {"ordering_and_timing": [{
        "frequency": "every 1.5s", "cooldown": "craft_section: 120s; upgrade: 180s",
    }]}
    problems = invented_numeric_timing_fields(
        FOCUSED, section="behavior_contract",
        concern="ordering_and_timing", value=emitted,
    )
    assert len(problems) == 2
    assert all("UNREQUESTED_NUMERIC_TIMING" in p for p in problems)


def test_other_schema_fields_and_sections_are_not_rewritten():
    emitted = {"ordering_and_timing": [{"cooldown": "120s"}]}
    assert invented_numeric_timing_fields(
        ORIGINAL, section="algorithm", concern="ordering_and_timing", value=emitted,
    ) == ()
    assert invented_numeric_timing_fields(
        ORIGINAL, section="behavior_contract", concern="inputs", value=emitted,
    ) == ()


@pytest.mark.parametrize("duration", ["2초", "120s", "4 min", "1.5 seconds"])
def test_explicit_numeric_timing_can_be_authored(duration, monkeypatch):
    prompt = ORIGINAL + " 공격 쿨다운 " + duration
    calls = []

    def fake_value(router, role, messages, **kwargs):
        calls.append(kwargs["response_schema"])
        return {"ordering_and_timing": [{"cooldown": duration}]}

    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value",
        fake_value,
    )
    result = design._generate_authored_chunk(
        object(), prompt, page=_request(),
        record_counts={"ordering_and_timing": 1},
    )
    assert len(calls) == 1
    assert result["ordering_and_timing"][0]["cooldown"] == duration


def test_lexical_timing_diagnostic_does_not_reject_schema_valid_ui_action(monkeypatch, capsys):
    concern = "interactions"
    page = WorksheetConcernChunk((concern,), {concern: ("server_action",)})
    request = design._PlannerPageRequest(
        "resources_and_ui", 1, 1, page, {}, (),
    )
    calls = []
    def fake_value(*args, **kwargs):
        calls.append(kwargs["response_schema"])
        return {concern: [{"server_action": "Read the configured 10 seconds interval."}]}
    monkeypatch.setattr(
        "minecraft_mod_ai.fixed_template_generation.generate_fixed_template_value", fake_value)
    result = design._generate_authored_chunk(
        object(), ORIGINAL, page=request, record_counts={concern: 1})
    assert result[concern][0]["server_action"] == "Read the configured 10 seconds interval."
    assert len(calls) == 1
    assert "MMM_TIMING_REVIEW_ADVISORY" in capsys.readouterr().out
