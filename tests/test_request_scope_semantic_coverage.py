"""Independent semantic coverage of full-quote, previously omitted actions."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai import request_scope as coverage
from minecraft_mod_ai import request_scope_coverage as contract
from minecraft_mod_ai.request_structured_design import recover_plan_request_scope


PROMPT = "계절마다 다른 작물을 재배하고 요리하는 모드를 만들어줘."


def scope_fixture():
    return {"schema_version": "mmm/request-scope-v1", "requested_prompt": PROMPT,
            "requirements": [
                {"requirement_id": "request_366b2dd2cc90a01e",
                 "statement": "Plant and grow season-specific crops in farming plots, where each crop only thrives during its matching season.",
                 "search_query": "seasonal crop growth", "implementation_role": "gameplay",
                 "source_span": {"text": PROMPT, "start": 0, "end": len(PROMPT)},
                 "rag_references": []},
                {"requirement_id": "request_47f46a3ff873fcb6",
                 "statement": "Harvest matured seasonal crops from farming plots once they reach full growth, collecting the produce into inventory.",
                 "search_query": "crop harvest", "implementation_role": "gameplay",
                 "source_span": {"text": PROMPT, "start": 0, "end": len(PROMPT)},
                 "rag_references": []}]}


def candidate():
    return {"status": "feature", "statement": "Cook harvested seasonal crops into meals.",
            "search_query": "cooking seasonal crops", "source_quote": "요리하는",
            "implementation_role": "gameplay"}


COMPLETE = {"status": "complete", "statement": "", "source_quote": "",
            "search_query": "", "implementation_role": "gameplay"}


class Router:
    def __init__(self, *, reject=False):
        self.calls = []
        self.reject = reject

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        import json
        self.calls.append(data_name)
        payload = json.loads(messages[1]["content"])
        assert payload["original_source_page"] == PROMPT
        if data_name == "request_scope_semantic_coverage":
            if (any(r["statement"] == candidate()["statement"] for r in payload["approved_features"])
                    or payload["rejected_candidates"]):
                return COMPLETE
            return candidate()
        assert data_name == "request_scope_missing_feature_verification"
        return {"decision": "already_covered_or_unsupported" if self.reject else "missing_required"}


def test_full_quote_and_produce_noun_do_not_establish_cooking_coverage(monkeypatch):
    monkeypatch.setattr(coverage, "_template_rag", lambda: None)
    original = scope_fixture()
    router = Router()
    reviewed = coverage.review_request_scope(router, PROMPT, original)
    assert len(original["requirements"]) == 2
    assert reviewed["requirements"][:2] == original["requirements"]
    recovered = reviewed["requirements"][2]
    assert recovered["statement"] == candidate()["statement"]
    span = recovered["source_span"]
    assert PROMPT[span["start"]:span["end"]] == "요리하는"
    assert router.calls == ["request_scope_semantic_coverage",
                            "request_scope_missing_feature_verification",
                            "request_scope_semantic_coverage"]
    assert not contract.needs_request_scope_review(reviewed, PROMPT)
    assert coverage.review_request_scope(router, PROMPT, reviewed) is reviewed
    changed = deepcopy(reviewed)
    changed["requirements"].pop()
    assert contract.needs_request_scope_review(changed, PROMPT)


def test_rejected_new_mechanic_is_not_published(monkeypatch):
    monkeypatch.setattr(coverage, "_template_rag", lambda: None)
    original = scope_fixture()
    reviewed = coverage.review_request_scope(Router(reject=True), PROMPT, original)
    assert reviewed["requirements"] == original["requirements"]


def test_saved_plan_recovery_authors_only_missing_feature_and_invalidates_derived_graph(monkeypatch):
    monkeypatch.setattr(coverage, "_template_rag", lambda: None)
    original = scope_fixture()
    original["behavior_requirements"] = [{"behavior_id": "raw", "requirement_id": original["requirements"][0]["requirement_id"],
        "source_status": "source_preserved_unresolved", "source_quote": " 요리하는 모드를 만들어줘.",
        "intent": "요리하는 모드를 만들어줘.", "effects": "요리하는 모드를 만들어줘."}]
    saved_sections = {"old_approved_worksheet": {"preserve": True}}
    saved = AuthoredPlan(PROMPT, "Old approved design", request_scope=original,
                         structured_sections=saved_sections, content_design={"old_derived": True},
                         typed_plan_ir={"old_derived": True})
    received = []

    def author(router, prompt, scope, *, initial_sections, **kwargs):
        assert initial_sections == saved_sections
        assert prompt == PROMPT
        received.extend(scope["requirements"])
        return {**initial_sections, "added": {"cooking": True}}

    monkeypatch.setattr("minecraft_mod_ai.request_structured_design.author_request_structured_sections", author)
    monkeypatch.setattr("minecraft_mod_ai.authored_structured_design.render_structured_sections", lambda sections: str(sections))
    repaired = recover_plan_request_scope(Router(), saved)
    assert len(received) == 1
    assert received[0]["statement"] == candidate()["statement"]
    assert repaired.structured_sections["old_approved_worksheet"] == saved_sections["old_approved_worksheet"]
    assert repaired.structured_sections["added"]["cooking"]
    assert repaired.content_design == repaired.typed_plan_ir == {}
    assert "behavior_requirements" not in repaired.request_scope
    assert saved.content_design == {"old_derived": True}
    assert len(saved.request_scope["requirements"]) == 2


def test_source_anchor_cannot_be_fabricated(monkeypatch):
    monkeypatch.setattr(coverage, "_template_rag", lambda: None)
    class Wrong(Router):
        def generate_structured_data(self, *args, **kwargs):
            return {**candidate(), "source_quote": "not in the original request"}
    with pytest.raises(ValueError, match="COVERAGE_NO_PROGRESS"):
        coverage.review_request_scope(Wrong(), PROMPT, scope_fixture())

def test_late_unresolved_source_feedback_cannot_be_replayed_as_new_work():
    scope = scope_fixture()
    scope["behavior_requirements"] = [
        {"behavior_id": "old", "requirement_id": "a", "source_quote": " 요리하는 ",
         "source_status": "source_preserved_unresolved"},
        {"behavior_id": "new", "requirement_id": "b", "source_quote": "요리하는",
         "source_status": "source_preserved_unresolved"},
    ]
    assert contract.unresolved_feedback_key(scope) == ("요리하는",)

def test_behavior_checkpoint_contract_changes_with_approved_activation():
    from minecraft_mod_ai.construction_planner import bind_worksheet_occurrence_contracts, WORKSHEET_OCCURRENCES
    scope = scope_fixture()
    scope["behavior_requirements"] = [{"behavior_id": "wrong-auto"}]
    owner = scope["requirements"][1]["requirement_id"]
    record = {"source_requirement_id": owner, "trigger": "Player right-clicks the mature block",
              "server_action": {"intent": "Remove crop and deliver harvested item", "inputs": []}}
    plan = AuthoredPlan(PROMPT, "Approved worksheet", request_scope=scope,
                        structured_sections={"resources_and_ui": {"specification": {"interactions": [record]}}})
    bound = bind_worksheet_occurrence_contracts(plan)
    assert "behavior_requirements" not in bound.request_scope
    occurrence, = bound.request_scope[WORKSHEET_OCCURRENCES][owner]
    assert occurrence["stage"] == "action"
    assert occurrence["action_id"].startswith("action_")
    assert occurrence["concern"] == "resources_and_ui.interactions"
    assert occurrence["record"] == {
        "trigger": record["trigger"], "server_action": record["server_action"]["intent"]}
    assert bind_worksheet_occurrence_contracts(plan).request_scope == bound.request_scope
    assert bind_worksheet_occurrence_contracts(bound) is bound
    assert plan.request_scope["behavior_requirements"] == [{"behavior_id": "wrong-auto"}]


def test_shared_canonical_digest_preserves_previous_receipt_bytes():
    import hashlib
    import json
    from minecraft_mod_ai.json_stream import canonical_json_hex_digest
    original = {"source": PROMPT, "float": -0.0, "items": [1, True, None, "a\nb\\c"]}
    expected = hashlib.sha256(json.dumps(original, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    assert canonical_json_hex_digest(original) == expected
