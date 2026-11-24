"""General producer input binding, independent of any gameplay request."""
import hashlib
import pytest
from minecraft_mod_ai.producer_port_graph import unique_callback_arguments, exact_value_port
from minecraft_mod_ai.runtime_source_scheduler import _materialized_prerequisite_source_candidates
from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
from minecraft_mod_ai.source_platform_member_units import source_platform_units

def params(*types):
    return [{"type": typ, "name": "arg"+str(i)} for i, typ in enumerate(types)]

@pytest.mark.parametrize("declared,types,expected", [
    ([], [], []),
    (["long","java.lang.String"], ["java.lang.String","long"], [1,0]),
    (["example.Parent","int"], ["int","example.Child"], [1,0]),
    (["long","long"], ["long"], None),
    (["long"], ["long","long"], None),
    (["int"], ["long"], None),
    (["java.lang.Object"], ["example.Child"], None),
    (["example.Parent","example.Child"], ["example.Child"], None),
])
def test_operand_mapping(declared, types, expected):
    symbols={"example.Child":{"superclass":"example.Parent"}}
    assert unique_callback_arguments(declared, params(*types), symbols)==expected


def test_materialized_two_argument_reader():
    source="""package example;
public class Data {
 public static java.lang.String readCurrentValue(long version, java.lang.String key) {
   return key + version;
 }
}"""
    page=java_api_declarations(source,path="src/main/java/example/Data.java")
    page["authority"]="materialized_prerequisite_declarations"
    page["source_sha256"]=hashlib.sha256(source.encode()).hexdigest()
    plans=_materialized_prerequisite_source_candidates(
        "current value",[page],"java.lang.String",
        callback_params=params("java.lang.String","long"))
    assert len(plans)==1
    assert plans[0]["expression"]=="example.Data.readCurrentValue(arg1, arg0)"
    assert _materialized_prerequisite_source_candidates(
        "current value",[page],"java.lang.String",
        callback_params=params("java.lang.String","long","long"))==[]


def test_compound_record_cannot_discharge_separate_obligations():
    purpose="Read current value; publish event"
    record={"purpose":purpose,"source_requirement_id":"r",
            "source_output":{"kind":"value_definition","name":"current value",
            "java_type":"long","definition_sha256":hashlib.sha256(purpose.encode()).hexdigest()}}
    row={"record_ref":"resources_and_ui.registries[0]","record":record}
    units=source_platform_units([row],side="COMMON")
    assert len(units)==2
    assert all(exact_value_port(u,source_record=row,source_name="current value",
                               java_type="long") is None for u in units)
