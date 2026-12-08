import json
from dataclasses import replace

import pytest

from minecraft_mod_ai import authored_structured_design as design
from minecraft_mod_ai.planner_checkpoint import PlannerCheckpoint
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
from minecraft_mod_ai.worksheet_atomic_chunker import pack_section_concerns


class _ScriptedPlanner:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.page_sizes = []

    def generate_text(self, role, messages, *, response_schema, output_token_ceiling, **kwargs):
        assert role == "planner"
        assert 0 < output_token_ceiling <= 4096
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        for concern, rows in reply.items():
            if isinstance(rows, list):
                schema = response_schema["properties"][concern]
                assert schema["minItems"] == schema["maxItems"] == len(rows)
                self.page_sizes.append(len(rows))
        return json.dumps(reply)


def _section_request(router, section, concern):
    counts = dict.fromkeys(DETAIL_RECORDS[section], 0)
    counts[concern] = 1
    return design._PlannerSectionRequest(
        router=router,
        prompt="Implement each of the four independent control actions.",
        section=section,
        completed={},
        media_paths=(),
        chunks=pack_section_concerns(section, record_counts=counts),
        slots=1,
        record_counts=counts,
    )


def test_wide_continuation_resumes_with_complete_distinct_records(tmp_path, monkeypatch):
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_ENABLED", "1")
    # Deliberately exercise the projected fallback, including interruption
    # between two fields of a row, rather than the complete-record fast path.
    monkeypatch.setattr("minecraft_mod_ai.worksheet_concern_batch_author.full_concern_transport_schema",
                        lambda *a, **k: None)
    cases = [
        {"given": "Panel is off", "when": "Start is pressed", "then": "Panel turns on",
         "measurement": "Status indicator lights"},
        {"given": "Panel is on", "when": "Pause is pressed", "then": "Panel holds output",
         "measurement": "Displayed value holds"},
        {"given": "Panel is paused", "when": "Resume is pressed", "then": "Output resumes",
         "measurement": "Displayed value updates"},
        {"given": "Panel is on", "when": "Stop is pressed", "then": "Panel turns off",
         "measurement": "Status indicator goes dark"},
    ]

    def behavior(index):
        return {"success_cases": [
            {field: cases[index][field] for field in ("given", "when", "then")},
        ]}

    def measurement(index):
        return {"success_cases": [{"measurement": cases[index]["measurement"]}]}

    interrupted = _ScriptedPlanner(
        behavior(0), measurement(0), {"success_cases": "3"},
        behavior(0), measurement(0),  # Reject a repeated complete record.
        behavior(1), measurement(1),
        behavior(2), InterruptedError("interrupted during field page"),
    )
    request = _section_request(interrupted, "verification", "success_cases")
    request = replace(
        request,
        checkpoint=PlannerCheckpoint(prompt=request.prompt),
        feature={"requirement_id": "control_actions"},
    )
    with pytest.raises(InterruptedError, match="during field page"):
        design._author_section(request, allow_parallel=False)

    resumed = _ScriptedPlanner(behavior(2), measurement(2), behavior(3), measurement(3))
    request = replace(
        request, router=resumed, checkpoint=PlannerCheckpoint(prompt=request.prompt),
    )
    result = design._author_section(request, allow_parallel=False)

    assert result["specification"]["success_cases"] == cases
    assert resumed.page_sizes == [1, 1, 1, 1]


def test_continuation_keeps_all_rows_in_largest_fitting_batches():
    rows = [
        {"hazard": "Start and stop race", "prevention": "Serialize power commands"},
        {"hazard": "Pause and resume race", "prevention": "Serialize mode commands"},
        {"hazard": "Two clients press pause", "prevention": "Make pause idempotent"},
        {"hazard": "Two clients press resume", "prevention": "Make resume idempotent"},
        {"hazard": "A client opens a stale panel", "prevention": "Read the current server snapshot"},
        {"hazard": "A client queues a stale command", "prevention": "Validate its state revision"},
    ]
    router = _ScriptedPlanner(
        {"concurrency_hazards": rows[:1]}, {"concurrency_hazards": "5"},
        {"concurrency_hazards": rows[1:3]}, {"concurrency_hazards": rows[3:5]},
        {"concurrency_hazards": rows[5:]},
    )
    request = _section_request(router, "failure_and_limits", "concurrency_hazards")
    result = design._author_section(request, allow_parallel=False)

    assert result["specification"]["concurrency_hazards"] == rows
    assert router.page_sizes == [1, 2, 2, 1]
