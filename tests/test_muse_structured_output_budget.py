"""Muse reasoning shares max_tokens with the final JSON, unlike nonthinking Qwen."""
from __future__ import annotations
import json
from dataclasses import replace
import pytest
from minecraft_mod_ai import llama_exact_context, llama_server_hardware_policy as hw
from minecraft_mod_ai.model_adapters import llama_cpp_adapter as llama
from minecraft_mod_ai.generation_output_budget import GenerationOutputBudgetError
from minecraft_mod_ai.model_adapters.base import GenerationRequest
from minecraft_mod_ai.model_registry import ModelRegistry
from minecraft_mod_ai.model_output_atomicity_contract import (
    effective_structured_output_token_ceiling, effective_structured_output_token_minimum,
)
from minecraft_mod_ai.llama_finish_reason_contract import (
    LlamaCompletionBoundaryError, CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, _length_error,
)

MUSE='Muse-Glimmer-1.5-30B-Nagi-v2'
OMEGA='Muse-Glimmer-1.5-30B-Omega'
QWEN='Qwen4-35B-A3B-KLX-IQ1_S'
BOOLS={'type':'object','properties':{k:{'type':'boolean'} for k in ('actors','entry_conditions','outputs')},'required':['actors','entry_conditions','outputs'],'additionalProperties':False}
LONG={'type':'object','properties':{'value':{'type':'string','maxLength':512}},'required':['value'],'additionalProperties':False}

def request(schema):
    return GenerationRequest(messages=({'role':'user','content':'Return the bounded data.'},),response_format='json',response_schema=schema,
        metadata={'role':'planner','mmm_force_non_thinking':True,'mmm_strict_structured_data':True,
                  'mmm_output_token_ceiling':effective_structured_output_token_ceiling(schema),
                  'mmm_output_token_floor':effective_structured_output_token_minimum(schema)})
def adapter(profile):
    return llama.LlamaCppAdapter(ModelRegistry().role(profile,'planner'))
def stub(monkeypatch, *, input_tokens=1075, context=32768):
    monkeypatch.setattr(llama_exact_context,'live_context_accounting',lambda *_:llama_exact_context.LiveContextAccounting(input_tokens,context))
    monkeypatch.setattr('minecraft_mod_ai.llama_stream_efficiency_contract._report_server_connection',lambda _:None)
    monkeypatch.delenv('MMM_GENERATION_MAX_TOKENS',raising=False)
    captured=[]
    def complete(_url,payload):
        captured.append(payload)
        if payload['max_tokens'] <= 150:
            # Reproduce the actual journal symptom without copying the model's private text.
            raise _length_error({'usage':{'prompt_tokens':1075,'completion_tokens':payload['max_tokens']},'choices':[{'message':{'reasoning_content':'still considering'}}]},payload)
        valid={'actors':True,'entry_conditions':False,'outputs':True} if 'actors' in payload['json_schema']['properties'] else {'value':'complete'}
        return {'content':json.dumps(valid),'reasoning_content':'separate reasoning'}
    monkeypatch.setattr(llama,'_completion_message',complete)
    return captured

@pytest.mark.parametrize('profile',[MUSE,OMEGA])
@pytest.mark.parametrize('schema',[BOOLS,LONG])
def test_muse_structured_schema_does_not_cap_total_reasoning_and_final(monkeypatch,profile,schema):
    calls=stub(monkeypatch)
    req=request(schema)
    plain=hw._server_payload(adapter(profile),req)
    assert plain['max_tokens']>req.metadata['mmm_output_token_ceiling']
    turn,payload,_=llama._completion_exchange(adapter(profile),'http://test/v1',req)
    assert len(calls)==1
    assert payload['max_tokens']==32768-1075
    assert payload['reasoning_effort']=='low' and 'chat_template_kwargs' not in payload
    assert payload['json_schema']==plain['json_schema'] and payload['response_format']=={'type':'json_object'}
    assert json.loads(turn.content) and turn.reasoning_content=='separate reasoning'

def test_trace_schema_formatted_ceiling_is_102():
    assert effective_structured_output_token_ceiling(BOOLS)==102

def test_qwen_keeps_original_finite_schema_cap(monkeypatch):
    stub(monkeypatch)
    monkeypatch.setattr(llama,'_completion_message',lambda *_:{'content':'{"actors":true,"entry_conditions":false,"outputs":true}'})
    req=request(BOOLS)
    _,payload,_=llama._completion_exchange(adapter(QWEN),'http://test/v1',req)
    assert payload['max_tokens']==102
    assert 'reasoning_budget_tokens' not in payload
    assert payload['chat_template_kwargs']['enable_thinking'] is False

def test_muse_respects_explicit_total_run_cap(monkeypatch):
    stub(monkeypatch)
    monkeypatch.setenv('MMM_GENERATION_MAX_TOKENS','4096')
    _,payload,_=llama._completion_exchange(adapter(MUSE),'http://test/v1',request(BOOLS))
    assert 150 < payload['max_tokens'] <= 4096

def test_muse_context_pressure_stops_before_inference(monkeypatch):
    calls=stub(monkeypatch,input_tokens=32760)
    with pytest.raises(LlamaCompletionBoundaryError) as failure:
        llama._completion_exchange(adapter(MUSE),'http://test/v1',request(BOOLS))
    assert failure.value.kind==CONTEXT_PRESSURE
    assert not calls

def test_muse_never_admits_length_truncated_payload(monkeypatch):
    stub(monkeypatch)
    def length(_url,payload):
        raise _length_error({'usage':{'prompt_tokens':1075,'completion_tokens':payload['max_tokens']},'choices':[{'message':{'content':'{\"actors\":true,','reasoning_content':'not complete'}}]},payload)
    monkeypatch.setattr(llama,'_completion_message',length)
    with pytest.raises(LlamaCompletionBoundaryError) as failure:
        llama._completion_exchange(adapter(MUSE),'http://test/v1',request(BOOLS))
    assert failure.value.kind==OUTPUT_EXHAUSTED


def test_muse_schema_proof_cannot_be_lowered(monkeypatch):
    calls=stub(monkeypatch)
    req=request(BOOLS)
    req=replace(req, metadata={**req.metadata,'mmm_output_token_ceiling':1})
    with pytest.raises(GenerationOutputBudgetError,match='PLANNER_DECODER_OUTPUT_CEILING_BELOW_SCHEMA'):
        llama._completion_exchange(adapter(MUSE),'http://test/v1',req)
    assert not calls


def test_muse_explicit_global_cap_cannot_silently_cut_a_complete_schema(monkeypatch):
    calls=stub(monkeypatch)
    monkeypatch.setenv('MMM_GENERATION_MAX_TOKENS','512')
    with pytest.raises(GenerationOutputBudgetError):
        llama._completion_exchange(adapter(MUSE),'http://test/v1',request(LONG))
    assert not calls
