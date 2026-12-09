"""Source-independent block entity and resume contract regressions."""
import json
import sqlite3
import zipfile
from contextlib import closing
from types import SimpleNamespace
import pytest

from minecraft_mod_ai.block_entity_owner_binding import resolve_block_entity_owners, lower_bound_block_factory
from minecraft_mod_ai.implementation_fact import FactType
from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract
from minecraft_mod_ai.production_result_recovery import restore_production_result


def _fact(kind, subject, object=None, value=None):
    return SimpleNamespace(fact_type=kind, subject=subject, object=object, value=value)


def test_bound_type_reuses_existing_block_and_item_registry():
    facts = [_fact(FactType.BLOCK_EXISTS, "energy_terminal"),
             _fact(FactType.BLOCK_EXISTS, "unrelated_panel"),
             _fact(FactType.BLOCK_ENTITY_EXISTS, "charge_storage"),
             _fact(FactType.CONTENT_RELATION, "charge_storage", "energy_terminal", {"relation": "requires"})]
    assert resolve_block_entity_owners(facts) == {"charge_storage": "energy_terminal"}
    source = basic_block_entity_candidate_contract(package_name="proof.generated", class_name="ChargeRegistry",
        mod_id="proof", subject="charge_storage", minecraft_version="26.2",
        bound_block_subject="energy_terminal")["render_mold"]
    assert "createBoundBlock(BlockBehaviour.Properties properties)" in source
    assert "BLOCK = Registry.register" not in source
    assert "FabricBlockEntityTypeBuilder.create(GeneratedBlockEntity::new, BLOCK)" in source
    assert '"proof", "charge_storage"' in source
    fragment = "new Block(BlockBehaviour.Properties.of().setId(ModBlockIds.ENERGY_TERMINAL_KEY)); new BlockItem(ENERGY_TERMINAL, properties);"
    bound = lower_bound_block_factory(fragment, "ENERGY_TERMINAL", "proof.generated.ChargeRegistry.createBoundBlock")
    assert bound == "proof.generated.ChargeRegistry.createBoundBlock(BlockBehaviour.Properties.of().setId(ModBlockIds.ENERGY_TERMINAL_KEY)); new BlockItem(ENERGY_TERMINAL, properties);"
    with pytest.raises(ValueError, match="BLOCK_ENTITY_ATTACHMENT_AMBIGUOUS"):
        resolve_block_entity_owners(facts + [_fact(FactType.CONTENT_RELATION, "charge_storage", "unrelated_panel", {"relation": "requires"})])


def test_zip_restore_preserves_exact_ledger_and_compiled_plan(monkeypatch, tmp_path):
    from minecraft_mod_ai.complete_spec import CompleteProposal
    root = tmp_path / "work"
    root.mkdir()
    project = "base/workspaces/example"
    destination = root / "run"
    proposal_hash = "sha256:" + "a" * 64
    graph_hash = "sha256:" + "b" * 64
    monkeypatch.setattr(CompleteProposal, "from_dict", staticmethod(
        lambda _: SimpleNamespace(calculate_hash=lambda: proposal_hash)))
    ledger = tmp_path / "ledger"
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("CREATE TABLE metadata(key TEXT, value TEXT)")
        db.executemany("INSERT INTO metadata VALUES (?,?)", [
            ("proposal_hash", proposal_hash), ("graph_hash", graph_hash)])
        db.execute("CREATE TABLE tasks(id TEXT, state TEXT)")
        db.executemany("INSERT INTO tasks VALUES (?,?)", [("accepted", "succeeded"), ("broken", "failed")])
    zip_path = tmp_path / "result.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("plan/execution-proposal.json", '{"schema_version":"fixture"}')
        z.writestr("diagnostics/partial-result.json", json.dumps({
            "project_root": str(destination / project), "complete_proposal_hash": proposal_hash,
            "work_graph_hash": graph_hash}))
        z.writestr("recovery/index.json", json.dumps({"schema": "mmm/recovery-workspaces-v1",
            "workspaces": [{"project": project, "files": 2}], "release_ready": False}))
        z.write(ledger, "recovery/.minecraft_ai/work-ledger.sqlite3")
        z.writestr("recovery/" + project + "/.minecraft_ai/work-graph.json", json.dumps({
            "graph_hash": graph_hash, "proposal_hash": proposal_hash}))
        z.writestr("recovery/" + project + "/src/main/java/Existing.java", "class Existing {}")
    saved = restore_production_result(zip_path, workspace_root=root, run_name="run", output_root=tmp_path / "output")
    assert saved.read_text() == '{"schema_version":"fixture"}'
    assert (destination / project / "src/main/java/Existing.java").read_text() == "class Existing {}"
    assert (destination / ".minecraft_ai/work-ledger.sqlite3").read_bytes() == ledger.read_bytes()
    with pytest.raises(ValueError, match="RECOVERY_DESTINATION_EXISTS"):
        restore_production_result(zip_path, workspace_root=root, run_name="run", output_root=tmp_path / "output")


def test_recovery_metadata_closes_connection_on_success_and_failure(tmp_path):
    from minecraft_mod_ai.production_result_recovery import _metadata

    ledger = tmp_path / "ledger.sqlite3"
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("CREATE TABLE metadata(key TEXT, value TEXT)")
        db.execute("INSERT INTO metadata VALUES ('graph_hash', 'example')")
    assert _metadata(ledger) == {"graph_hash": "example"}
    relocated = ledger.with_name("renamed.sqlite3")
    ledger.rename(relocated)
    with closing(sqlite3.connect(relocated)) as db, db:
        db.execute("DROP TABLE metadata")
    with pytest.raises(sqlite3.OperationalError):
        _metadata(relocated)
    relocated.unlink()
    assert not relocated.exists()
