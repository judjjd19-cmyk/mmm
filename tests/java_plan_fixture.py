"""Shared strict fake for both Java plan transport modes.

Only actual plan-page contracts are recognized. Unrecognized calls fall
through to the caller; missing fixture fields and schema drift fail loudly.
"""
import re


def plan_page_response(data_name, parameters, *, units, imports=(),
                       superclass="", interfaces=""):
    if data_name == "submit_java_construction_plan":
        fields = parameters["properties"]
        assert parameters["additionalProperties"] is False
        assert set(parameters["required"]) == set(fields)
        unit_fields = fields["units"]["items"]["properties"]
        values = {"imports": list(imports), "superclass": superclass,
                  "interfaces": interfaces,
                  "units": [{key: unit[key] for key in unit_fields} for unit in units]}
        return {key: values[key] for key in fields}
    prefix = "submit_java_construction_plan_"
    if not data_name.startswith(prefix):
        return None
    page = data_name[len(prefix):]
    fields = list(parameters["properties"])
    assert parameters["additionalProperties"] is False
    assert set(parameters["required"]) == set(fields)
    header = {"superclass": superclass, "interfaces": interfaces}
    if page == "imports_count":
        assert fields == ["count"]
        return {"count": len(imports)}
    if page in {"units_count", "count"}:
        assert fields == ["count"]
        return {"count": len(units)}
    match = re.fullmatch(r"imports_(\d+)", page)
    if match:
        assert fields == ["value"]
        return {"value": imports[int(match[1]) - 1]}
    match = re.fullmatch(
        r"(?:units_)?(\d+)_value_(?:scalar_)?([a-z_]+)", page)
    if match:
        unit = units[int(match[1]) - 1]
        assert match[2] == "_".join(fields)
        assert fields and set(fields) <= {"kind", "name", "purpose"}
        return {field: unit[field] for field in fields}
    if page in header or page.startswith("scalar_"):
        assert page.removeprefix("scalar_") == "_".join(fields)
        assert fields and set(fields) <= set(header)
        return {field: header[field] for field in fields}
    raise AssertionError("Unexpected Java plan page: " + data_name)
