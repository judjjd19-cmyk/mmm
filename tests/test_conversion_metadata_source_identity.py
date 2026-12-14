"""Source-owned logical identities are not alternate material ports."""
import pytest

from minecraft_mod_ai.runtime_data_record_views import extend_conversion_table


def test_logical_record_id_and_material_reference_preserve_fixed_ports():
    table = {"row_01": {"ingredients": ["mod:ore", "mod:flux"], "result": "mod:alloy"}}
    record = {"purpose": "Registry with resolved_recipe_id, catalyst_identifier and cycle_tag.",
              "runtime_conversion_details": {"row_01": "resolved_recipe_id='alloy_grade_a'"}}
    fields = {"resolved_recipe_id": "alloy_grade_a", "catalyst_identifier": "flux",
              "cycle_tag": "heated", "duration": 20}
    result = extend_conversion_table(table, {"row_01": fields}, record=record)
    assert result["row_01"] == {**fields, **table["row_01"]}
    assert extend_conversion_table(table, result, record=record) == result
    for bad in ({"resolved_recipe_id": "other"}, {"catalyst_identifier": "wrong"},
                {"output_item_id": "mod:wrong"}, {"input_item_ids": ["mod:ore"]},
                {"undeclared_identifier": "mod:ore"}, {"result": "mod:wrong"}):
        with pytest.raises(ValueError, match="DESIGN_CONVERSION"):
            extend_conversion_table(table, {"row_01": {**fields, **bad}}, record=record)


def test_logical_ids_cannot_borrow_other_row_literals_or_namespace():
    table = {"a": {"ingredients": ["x:ore", "y:ore"], "result": "mod:alloy"}}
    record = {"purpose": "Registry with record_identifier and source_identifier.",
              "runtime_conversion_details": {"a": "record_identifier='alpha'",
                                             "b": "record_identifier='beta'"}}
    for fields in ({"record_identifier": "beta"}, {"source_identifier": "ore"},
                   {"source_identifier": "z:ore"}):
        with pytest.raises(ValueError, match="DESIGN_CONVERSION"):
            extend_conversion_table(table, {"a": fields}, record=record)


def test_source_authorized_tag_is_predicate_not_item_port():
    table = {"row": {"ingredients": ["test:material"], "result": "test:product"}}
    record = {"purpose": "A guarded material transfer",
              "runtime_conversion_details": {"row": "The input must be tagged 'test:allowed_materials'."}}
    extra = {"required_item_tag": "test:allowed_materials", "duration": 20}
    assert extend_conversion_table(table, {"row": extra}, record=record)["row"] == {
        **extra, **table["row"]}
    for field, value in (("required_item_tag", "test:unrelated"),
                         ("required_item_id", "test:allowed_materials"),
                         ("output_item_id", "test:allowed_materials"),
                         ("required_item_tag", ["test:allowed_materials", "other:tag"])):
        with pytest.raises(ValueError, match="DESIGN_CONVERSION"):
            extend_conversion_table(table, {"row": {field: value}}, record=record)
