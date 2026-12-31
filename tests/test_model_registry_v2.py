from pathlib import Path

import pytest

from minecraft_mod_ai.config_paths import config_path
from minecraft_mod_ai.model_registry import ModelRegistry

T4_PRODUCTION_PROFILE = "Qwen4-35B-A3B-KLX-IQ1_S"
T4_TEXT_ROLES = {'planner', 'researcher', 'coder', 'coder_safe', 'visual_critic'}


def test_t4_registry_uses_one_foundation_model_and_dedicated_auxiliary_models() -> None:
    registry = ModelRegistry()
    profile = registry.load_profile(T4_PRODUCTION_PROFILE)
    for role in T4_TEXT_ROLES:
        config = profile.roles[role]
        assert config.model_id == "KarLexAI/Qwen4-35B-A3B-GGUF"
        assert config.max_context == 32768
        assert config.max_new_tokens == 8192
        assert config.extra["dynamic_output_budget"] is True
        assert config.extra["gguf_filename"] == f"{T4_PRODUCTION_PROFILE}.gguf"
        assert config.extra["supports_mtp"] is False
    assert profile.roles['embedding'].model_id == 'Qwen/Qwen3-Embedding-0.6B'
    assert profile.roles['reranker'].model_id == 'Qwen/Qwen3-Reranker-0.6B'
    assert profile.roles['image_generator'].exclusive_gpu is True


def test_t4_aliases_match_the_fixed_production_profile() -> None:
    registry = ModelRegistry()
    local = registry.load_profile('t4_local')
    quality = registry.load_profile('t4_quality')
    production = registry.load_profile(T4_PRODUCTION_PROFILE)
    assert local.roles == registry.load_profile('Muse-Glimmer-1.5-30B-Nagi-v2').roles
    assert quality.roles == registry.load_profile('Muse-Glimmer-1.5-30B-Omega').roles
    assert production.roles['planner'].extra['qwen_family'] == 'qwen4'


@pytest.mark.parametrize('profile_name', [T4_PRODUCTION_PROFILE])
def test_t4_quantized_qwen4_roles_force_fp16(profile_name: str) -> None:
    profile = ModelRegistry(config_path('model_registry.yaml')).load_profile(profile_name)
    for role in T4_TEXT_ROLES:
        assert profile.roles[role].torch_dtype == 'float16'
        assert profile.roles[role].extra["qwen_family"] == "qwen4"


def test_default_and_explicit_canonical_planner_budgets_stay_in_sync() -> None:
    canonical_path = config_path('model_registry.yaml')
    default = ModelRegistry().role('t4_local', 'planner')
    canonical = ModelRegistry(canonical_path).role('t4_local', 'planner')
    assert default == canonical
    assert canonical.max_context == 32768
    assert canonical.max_new_tokens == 8192
    assert canonical.extra['dynamic_output_budget'] is True

    default_quality = ModelRegistry().role('t4_quality', 'planner')
    canonical_quality = ModelRegistry(canonical_path).role('t4_quality', 'planner')
    assert default_quality == canonical_quality

    root = Path(__file__).resolve().parents[1]
    assert canonical_path == (root / 'minecraft_mod_ai' / 'config' / 'model_registry.yaml').resolve()
    assert not (root / 'config' / 'model_registry.yaml').exists()
