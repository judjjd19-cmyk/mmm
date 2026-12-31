from types import SimpleNamespace
import json
from pathlib import Path
import pytest

from minecraft_mod_ai.model_registry import ModelRegistry
from minecraft_mod_ai.model_adapters.base import GenerationRequest
from minecraft_mod_ai.llama_server_hardware_policy import _server_payload
from minecraft_mod_ai.model_adapters.llama_cpp_adapter import _native_tool_generation_response
from minecraft_mod_ai import llama_server_autotune as auto
from tools import native_llama_bundle as bundle

NAGI="Muse-Glimmer-1.5-30B-Nagi-v2"
OMEGA="Muse-Glimmer-1.5-30B-Omega"
REF="96585a55b40f7262bffabb0093e13ed3de24f4e7"

def test_default_and_explicit_profiles():
    registry=ModelRegistry()
    for name in ("t4_local",NAGI,OMEGA):
        p=registry.load_profile(name)
        for role in ("planner","researcher","coder","coder_safe","visual_critic"):
            c=p.roles[role]
            assert c.extra["runtime_contract"]=="muse"
            assert c.extra["draft_revision"]=="916bf4e6737f6e99751310a7d4c569f21da516aa"
    assert registry.role("t4_local","planner").extra["gguf_filename"]==registry.role(NAGI,"planner").extra["gguf_filename"]
    assert registry.role("Qwen4-35B-A3B-KLX-IQ1_S","planner").extra["qwen_family"]=="qwen4"

def test_native_launch_dflash_not_baseline(monkeypatch):
    config=ModelRegistry().role(NAGI,"planner")
    monkeypatch.setattr(auto,"_server_version",lambda _: "version: 13741 (commit 96585a5)")
    from minecraft_mod_ai import muse_runtime_contract as muse
    monkeypatch.setattr(muse,"resolve_draft",lambda _: "/approved/draft.gguf")
    args=auto._base_args("llama-server","main.gguf",config,8910)
    args+=auto._launch_variant_args(config,auto.ServerVariant("baseline"))
    assert args.count("--spec-type")==1 and args[args.index("--spec-type")+1]=="draft-dflash"
    assert args[args.index("--model-draft")+1]=="/approved/draft.gguf"
    assert args[args.index("--spec-draft-n-max")+1]=="15"
    assert args[args.index("--gpu-layers")+1]=="auto"
    assert args[args.index("--spec-draft-ngl")+1]=="auto"
    assert "--cache-type-k" not in args and "--cache-type-v" not in args
    assert "--lazy-mode" not in args

def test_native_reasoning_never_qwen_markup():
    c=ModelRegistry().role(NAGI,"planner")
    req=GenerationRequest(messages=({"role":"user","content":"plan"},))
    p=_server_payload(SimpleNamespace(config=c),req)
    assert p["reasoning_effort"]=="xhigh"
    assert "enable_thinking" not in p.get("chat_template_kwargs",{})
    tool={"type":"function","function":{"name":"foo","parameters":{"type":"object","properties":{},"additionalProperties":False}}}
    req=GenerationRequest(messages=({"role":"user","content":"call"},),tools=(tool,),tool_choice="required")
    p=_server_payload(SimpleNamespace(config=c),req)
    assert p["reasoning_effort"]=="low"
    with pytest.raises(RuntimeError,match="NATIVE_TOOL_CALLS_REQUIRED"):
        _native_tool_generation_response({"content":"<tool_call><function=foo></function></tool_call>"},req,runtime_contract="muse")

def test_immutable_bundle_separate_namespaces():
    assert REF[:7] in bundle._asset_name("75",source_ref=REF)
    assert REF[:7] in bundle._archive_url("75",source_ref=REF)
    assert REF[:7] in str(bundle._cache_root(source_ref=REF))
    assert bundle.QWEN4_LLAMA_SOURCE_REF[:7] in bundle._asset_name("75")

def test_staged_start_emits_actual_dflash_argv(monkeypatch, tmp_path):
    from minecraft_mod_ai import llama_server_runtime_tuning as tuning
    from minecraft_mod_ai import llama_server_hardware_policy as hardware
    from minecraft_mod_ai.llama_tuning_pipeline import install_native_llama_tuning_pipeline
    from minecraft_mod_ai import muse_runtime_contract as muse
    install_native_llama_tuning_pipeline(autotune=auto, hardware_policy=hardware, runtime_tuning=tuning)
    config=ModelRegistry().role(NAGI,"coder")
    monkeypatch.setattr(auto,"_server_version",lambda _: "version: 13741 (96585a5)")
    monkeypatch.setattr(muse,"resolve_draft",lambda _: "/approved/draft.gguf")
    monkeypatch.setenv("MMM_KV_CACHE_QUANT","q8_0")
    monkeypatch.setenv("MMM_LLAMA_BATCH","2048")
    monkeypatch.setenv("MMM_LLAMA_PARALLEL","8")
    monkeypatch.setenv("MMM_LLAMA_AUTOTUNE_DEBUG","1")
    calls=[]
    monkeypatch.setattr(tuning.subprocess,"Popen",lambda args,**kw: calls.append(args) or SimpleNamespace(pid=1))
    auto._start_server("llama-server","main.gguf",config,auto.ServerVariant("baseline"),8910)
    args=calls[0]
    assert args.count("--spec-type")==1 and args[args.index("--spec-type")+1]=="draft-dflash"
    assert args[args.index("--parallel")+1]=="1"
    assert "--cache-type-k" not in args and "--cache-ram" not in args
    assert "--batch-size" not in args and "--ubatch-size" not in args
    assert args[args.index("--spec-draft-ngl")+1]=="auto"
    assert auto._native_fit_variant(config).spec_type=="draft-dflash"

def test_assets_are_verified(tmp_path):
    import hashlib
    from minecraft_mod_ai.muse_runtime_contract import verify_asset
    p=tmp_path/"x.gguf";p.write_bytes(b"test")
    assert verify_asset(str(p),hashlib.sha256(b"test").hexdigest())==str(p)
    with pytest.raises(RuntimeError,match="SHA256 mismatch"):
        verify_asset(str(p),"0"*64)
