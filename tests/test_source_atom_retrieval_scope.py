"""Host execution-side restrictions must not become API search goals."""
import pytest

from minecraft_mod_ai.construction_api_admission import api_goal_text, root_action_stems
from minecraft_mod_ai.construction_file_author import source_atom_api_catalogue, source_atom_retrieval_intent
from minecraft_mod_ai.source_platform_partitions import scoped_responsibility


@pytest.mark.parametrize("side", ["COMMON", "CLIENT"])
def test_exact_source_span_not_host_scope_drives_api_query(side):
    text = "Maintain a typed authoritative device inventory"
    atom = {"source_text": text, "responsibility": scoped_responsibility(
        text, "COMMON_CLIENT", side), "record": {"purpose": text}}
    if side == "COMMON":
        assert "rendering" in atom["responsibility"]
    assert api_goal_text(atom["responsibility"]) == text
    assert root_action_stems(atom["responsibility"]) == frozenset()
    assert source_atom_retrieval_intent(atom) == text
    assert root_action_stems(source_atom_retrieval_intent(atom)) == frozenset()


def test_affirmative_rendering_goal_is_not_removed_with_host_scope():
    text = "Render the authorized device inventory"
    responsibility = scoped_responsibility(text, "COMMON_CLIENT", "CLIENT")
    assert api_goal_text(responsibility) == text
    assert root_action_stems(responsibility) == {"rende"}


def test_structured_duty_preserves_fields_not_scope_boilerplate():
    atom = {"source_text": "", "responsibility": "Do not implement rendering",
            "record": {"state": "balance", "recipients": ["owner"], "trigger": "change",
                       "source_requirement_id": "req"}}
    import json
    assert json.loads(source_atom_retrieval_intent(atom)) == {
        "state": "balance", "recipients": ["owner"], "trigger": "change"}
    assert root_action_stems(source_atom_retrieval_intent(atom)) == frozenset()


def test_catalogue_queries_original_clause_with_explicit_target_side(monkeypatch):
    # Exercise the production retrieval call, not merely a string helper.
    from types import SimpleNamespace
    from minecraft_mod_ai import construction_file_author as author
    seen = []
    original = "Maintain an authoritative device inventory"
    atoms = [{"atomic_ref": "fixture#part0", "record_ref": "fixture",
              "source_text": original, "record": {"kind": "data", "purpose": original},
              "responsibility": scoped_responsibility(original, "COMMON_CLIENT", "COMMON")}]
    symbols = {"sample.Device": {"kind": "CLASS", "owner": "sample.Device", "name": "Device", "access": 1}}
    def retrieve(index, intent, pages, **kwargs):
        seen.append((index.target_path, intent))
        return {"target_api": []}
    monkeypatch.setattr("minecraft_mod_ai.construction_retrieval.ConstructionEvidenceIndex",
                        lambda *args, **kwargs: SimpleNamespace(
                            by_owner={}, target_path=kwargs["target_path"]))
    monkeypatch.setattr("minecraft_mod_ai.construction_direct_writer._evidence", retrieve)
    monkeypatch.setattr(author, "_project_file_evidence", lambda evidence, *args: evidence)
    source_atom_api_catalogue({"symbols": symbols, "source_pages": {}}, None, atoms,
        target_path="src/main/java/sample/Device.java", owner="sample.Device")
    assert seen == [("src/main/java/sample/Device.java", original)]
