"""Real derived source production without prompt-specific routing."""
import copy
import shutil
import subprocess

import pytest

from minecraft_mod_ai.runtime_source_scheduler import verify_runtime_source_execution_receipt
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.source_runtime_values import plan_runtime_value

class NeverInfer:
    def generate_structured_data(self, *args, **kwargs):
        raise AssertionError("explicit formula DAG must compile without model inference")

def row(i, expression, *, owner="r", rounding="none", clamping="none"):
    return {"record_ref":f"algorithm.formulae[{i}]", "record":{
        "source_requirement_id":owner, "expression":expression,
        "unit":"units", "rounding":rounding, "clamping":clamping}}

def fixture(records=None, output="result", required="long"):
    symbols={"sample.Sensor":{"kind":"CLASS","owner":"sample.Sensor","access":1}}
    for name in ["load","offset"]:
        symbols["sample.Sensor#get"+name.title()]={
            "kind":"METHOD","owner":"sample.Sensor","name":"get"+name.title(),
            "access":1,"return_type":"long","parameters":[]}
    return dict(router=NeverInfer(), behavior={
        "behavior_id":"b","requirement_id":"r","source_quote":"Calculate a live result.",
        "runtime_state_reads":[output],"runtime_state_writes":[]},
        source_name=output,callback_params=[{"type":"sample.Sensor","name":"sensor"}],
        symbols=symbols,source_records=records if records is not None else [
            row(0,"subtotal = load * 2"),row(1,"result = subtotal + offset")],
        strict_source=True,allow_source_authoring=True,required_java_type=required)

def test_new_calculation_is_real_live_java_producer(tmp_path):
    kwargs=fixture()
    plan=plan_runtime_value(**kwargs)
    assert plan["java_type"]=="long"
    assert plan["source_symbol_refs"]==["sample.Sensor#getLoad","sample.Sensor#getOffset"]
    assert "sensor.getLoad()" in plan["expression"]
    assert "sensor.getOffset()" in plan["expression"]
    assert set(plan["source_formula_receipt"]["definitions"])=={"result","subtotal"}
    verify_runtime_source_execution_receipt(plan,behavior_id="b",source_name="result")
    assert plan_runtime_value(**kwargs,prior_plan=plan)==plan
    if shutil.which("javac") and shutil.which("java"):
        path=tmp_path/"Probe.java"
        path.write_text("""public class Probe {
 static final class Sensor {
   long load=3L, offset=1L;
   long getLoad(){return load;} long getOffset(){return offset;}
 }
 static long result(Sensor sensor){return """+plan["expression"]+""";}
 public static void main(String[] args){
  Sensor s=new Sensor(); if(result(s)!=7L)throw new AssertionError();
  s.load=12L; s.offset=-2L; if(result(s)!=22L)throw new AssertionError();
 }
}""",encoding="utf-8")
        subprocess.run(["javac",str(path)],check=True,capture_output=True,text=True)
        subprocess.run(["java","-cp",str(tmp_path),"Probe"],check=True,capture_output=True,text=True)

@pytest.mark.parametrize("records,reason",[
    ([row(0,"result = other + 1"),row(1,"other = result")],"DEPENDENCY_CYCLE"),
    ([row(0,"result = load + missing")],"INPUT_NOT_MATERIALIZED"),
    ([row(0,"result = 2 + 3")],"WITHOUT_RUNTIME_DEPENDENCY"),
    ([row(0,"result = load + 1"),row(1,"result = load + 2")],"OUTPUT_AMBIGUOUS"),
    ([row(0,"result = load + 1",rounding="nearest")],"POLICY_UNIMPLEMENTED"),
    ([row(0,"result = load / 2")],"INTEGER_DIVISION_POLICY_REQUIRED"),
    ([row(0,"result = f(load)")],"OPERATION_UNSUPPORTED"),
    ([row(0,"result = load + 1"),row(1,"result = load + 2",owner="unrelated"),
       row(2,"unused = load"),row(3,"unused = offset")],None),
])
def test_dependency_contract(records,reason):
    if reason:
        with pytest.raises(RuntimeSourceWorkRequired,match=reason):
            plan_runtime_value(**fixture(records))
    else:
        assert "sensor.getLoad()" in plan_runtime_value(**fixture(records))["expression"]

def test_formula_replay_rejects_changed_definition_and_type():
    kwargs=fixture()
    plan=plan_runtime_value(**kwargs)
    changed=copy.deepcopy(plan)
    changed["source_formula_receipt"]["definitions"]["subtotal"]["record"]["expression"]="subtotal = load * 5"
    with pytest.raises(ValueError,match="SOURCE_FORMULA_RECEIPT_DRIFT"):
        verify_runtime_source_execution_receipt(changed,behavior_id="b",source_name="result")
    kwargs["source_records"]=[row(0,"subtotal = load * 5"),row(1,"result = subtotal + offset")]
    with pytest.raises(ValueError,match="PRODUCER_IDENTITY_DRIFT"):
        plan_runtime_value(**kwargs,prior_plan=plan)

def test_boolean_formula_uses_two_live_sources():
    plan=plan_runtime_value(**fixture([row(0,"result = load > offset")],required="boolean"))
    assert plan["java_type"]=="boolean"
    assert "sensor.getLoad()" in plan["expression"] and "sensor.getOffset()" in plan["expression"]
