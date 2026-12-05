"""Production MiMo migration guard: removed Qwen3.5 runtime cannot re-enter."""
from __future__ import annotations

import json
from pathlib import Path

from minecraft_mod_ai.model_registry import ModelRegistry

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "minecraft_mod_ai" / "config" / "model_registry.yaml"
TEMPLATE = ROOT / "minecraft_mod_ai" / "templates" / "mimo_v2_6.jinja"
OLD_RUNTIME_FILES = (
    "qwen35_mtp_hotpath_contract.py",
    "qwen35_request_policy.py",
    "qwen35_runtime_efficiency_contract.py",
)


def test_explicit_mimo_roles_keep_the_mimo_checkpoint() -> None:
    registry = ModelRegistry()
    profile = registry.load_profile("MiMo-V2.6-9B_6GB")
    for role in ("planner", "researcher", "coder", "coder_safe", "visual_critic"):
        cfg = profile.roles[role]
        assert cfg.model_id == "bartowski/MiMo-V2.6-Distill-Qwen-9B-GGUF"
        assert cfg.extra["runtime_contract"] == "mimo"
        assert cfg.extra["chat_template_file"] == TEMPLATE.name
        assert cfg.extra["supports_mtp"] is False
        assert "native_mtp" not in cfg.extra
        assert "qwen_family" not in cfg.extra
        assert "qwen_tool_markup" not in cfg.extra
        assert "lora_adapters" not in cfg.extra

    assert registry.load_profile("Qwen3.8-27B_18GB").roles["planner"].extra["runtime_contract"] == "qwen"


def test_deleted_qwen35_runtime_is_not_importable_from_production() -> None:
    modules = ROOT / "minecraft_mod_ai"
    for name in OLD_RUNTIME_FILES:
        assert not (modules / name).exists()
    for path in (
        modules / "llama_tuning_pipeline.py",
        modules / "llama_server_runtime_tuning.py",
        modules / "config" / "model_registry.yaml",
        ROOT / "tools" / "colab_runtime_setup.py",
    ):
        source = path.read_text(encoding="utf-8")
        assert "MMM_QWEN35" not in source
        assert "Qwen3.5-9B-MTP-GGUF" not in source
        assert "Qwen3.5-9B-UD-Q4_K_XL.gguf" not in source


def test_colab_and_readme_do_not_offer_deleted_default() -> None:
    for name in (
        "M.M.M_Make_Mincraft_Mode_Colab.ipynb",
        "M.M.M_Runtime_Source_Producer_Test_Colab.ipynb",
    ):
        notebook = json.loads((ROOT / name).read_text(encoding="utf-8"))
        code = "\n".join("".join(cell.get("source", [])) for cell in notebook["cells"])
        assert 'MODEL_PROFILE = "Qwen4-35B-A3B-KLX-IQ1_S"' in code
        assert "Qwen3.5-9B_6GB" not in code
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "`Qwen4-35B-A3B-KLX-IQ1_S`" in readme
    assert "Qwen3.5-9B_6GB" not in readme


def test_mimo_jinja_shipped_and_not_qwen_parser_signature() -> None:
    source = TEMPLATE.read_text(encoding="utf-8")
    assert "<function=" not in source
    assert "<parameter=" not in source
    assert "'<func' ~ 'tion='" in source
    assert "<think>" in source
    package = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"templates/**/*.jinja"' in package


def test_live_capture_workflow_uses_model_native_tool_runner() -> None:
    workflow = (ROOT / ".github" / "workflows" / "model-live-integration.yml").read_text(encoding="utf-8")
    assert "tools.model_live_integration_capture" in workflow
    assert "qwen_live_integration_capture" not in workflow
    assert "--scenario" in workflow
    assert "--stop" not in workflow
    assert (ROOT / "tools" / "model_live_integration_capture.py").exists()
    assert not (ROOT / "tools" / "qwen_live_integration_capture.py").exists()
