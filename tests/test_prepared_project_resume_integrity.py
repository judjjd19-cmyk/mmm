from __future__ import annotations

import inspect
import json
from types import SimpleNamespace

import pytest

import minecraft_mod_ai.complete_orchestrator as orchestrator
from minecraft_mod_ai import platform_live_execution_contract as live
from minecraft_mod_ai import prepared_project_resume_integrity as resume_integrity
from minecraft_mod_ai.fabric_official_template_provider import FABRIC_OFFICIAL_TEMPLATE_SCHEMA
from minecraft_mod_ai.platform_catalog import adapter_for_lock_values
from minecraft_mod_ai.scalable_generator import ScalableFabricProjectGenerator
from minecraft_mod_ai.spec import ModSpec


def _spec(platform) -> ModSpec:
    return ModSpec(
        mod_id="resume_fixture",
        mod_name="Resume Fixture",
        package_name="dev.mmm.resumefixture",
        version="1.0.0",
        summary="resume integrity fixture",
        contents=(),
        platform=platform,
    )


def test_resume_rejects_stale_base_workspace(
    tmp_path, synthetic_platform_lock, monkeypatch
) -> None:
    spec = _spec(synthetic_platform_lock)
    root = tmp_path / "project"
    ScalableFabricProjectGenerator().generate(spec, root)

    assert resume_integrity.prepared_project_matches_spec(root, spec)
    assert orchestrator.CompleteProductionOrchestrator._project_matches_spec(root, spec)
    assert (
        inspect.getmodule(
            orchestrator.CompleteProductionOrchestrator._project_matches_spec
        )
        is orchestrator
    )
    assert (
        inspect.getmodule(
            orchestrator.CompleteProductionOrchestrator._valid_project_root
        )
        is orchestrator
    )

    metadata = root / ".minecraft_ai"
    metadata.mkdir(parents=True, exist_ok=True)
    (metadata / "base-proposal.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(
        resume_integrity.Proposal,
        "from_dict",
        classmethod(lambda cls, payload: SimpleNamespace(spec=spec)),
    )
    assert orchestrator.CompleteProductionOrchestrator._valid_project_root(root)

    pack = root / "src/main/resources/pack.mcmeta"
    pack.unlink()
    assert not resume_integrity.prepared_project_matches_spec(root, spec)
    assert not orchestrator.CompleteProductionOrchestrator._valid_project_root(root)


def test_resume_rejects_platform_lock_drift(tmp_path, synthetic_platform_lock) -> None:
    spec = _spec(synthetic_platform_lock)
    root = tmp_path / "project"
    ScalableFabricProjectGenerator().generate(spec, root)

    fabric_path = root / "src/main/resources/fabric.mod.json"
    fabric = json.loads(fabric_path.read_text(encoding="utf-8"))
    fabric["depends"]["minecraft"] = "stale-version"
    fabric_path.write_text(json.dumps(fabric, indent=2) + "\n", encoding="utf-8")

    assert not resume_integrity.prepared_project_matches_spec(root, spec)


def test_official_scaffold_resumes_after_generation_without_rebootstrapping(
    tmp_path, synthetic_platform_lock, monkeypatch,
):
    spec = _spec(synthetic_platform_lock)
    adapter = adapter_for_lock_values(spec.platform)
    root = tmp_path / 'base/workspaces' / spec.mod_id
    ScalableFabricProjectGenerator().generate(spec, root)
    (root / 'src/main/resources/pack.mcmeta').unlink()
    (root / 'gradle.properties').write_text(
        f'minecraft_version={adapter.minecraft_version}\n'
        f'loader_version={adapter.fabric_loader}\n'
        f'loom_version={adapter.fabric_loom}\n'
        f'fabric_api_version={adapter.fabric_api}\n',
        encoding='utf-8',
    )
    (root / 'build.gradle').write_text(f'options.release = {adapter.java_version}\n', encoding='utf-8')
    wrapper = root / 'gradle/wrapper/gradle-wrapper.properties'
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(
        f'distributionUrl={adapter.gradle_distribution_url}\n'
        f'distributionSha256Sum={adapter.gradle_sha256}\n',
        encoding='utf-8',
    )
    (root / '.minecraft_ai/fabric-template-receipt.json').write_text(
        json.dumps({'schema_version': FABRIC_OFFICIAL_TEMPLATE_SCHEMA}),
        encoding='utf-8',
    )
    base = SimpleNamespace(spec=spec, approve=lambda _digest: None,
                           calculate_hash=lambda: 'approved', to_dict=lambda: {})
    owner = orchestrator.CompleteProductionOrchestrator(workspace_root=tmp_path)
    owner._write_base_proposal(root, base)
    monkeypatch.setattr(
        resume_integrity.Proposal, 'from_dict',
        classmethod(lambda _cls, _payload: SimpleNamespace(spec=spec)),
    )
    monkeypatch.setattr(live, 'bootstrap_fabric_project', lambda **_: pytest.fail('rebootstrapped'))
    generated = root / 'src/main/resources/assets' / spec.mod_id / 'lang/en_us.json'
    generated.write_text('{"test.item": "Preserved"}', encoding='utf-8')

    assert owner._valid_project_root(root)
    assert live.prepare_official_fabric_project(
        owner, SimpleNamespace(base_proposal=base), run_root=tmp_path,
        adapter=adapter, error_type=RuntimeError,
    ) == root
    assert json.loads(generated.read_text(encoding='utf-8')) == {'test.item': 'Preserved'}

    wrapper.write_text(
        wrapper.read_text(encoding='utf-8').replace(adapter.gradle_sha256, 'f' * 64),
        encoding='utf-8',
    )
    assert not owner._valid_project_root(root)
