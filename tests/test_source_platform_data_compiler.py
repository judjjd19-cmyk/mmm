"""Source-platform ownership: materialized values versus native source work.

Static values are consumed from explicit source evidence. A weak model never
gets to turn a worksheet description into a new, purportedly real data table.
"""
import hashlib
import json

import pytest

from minecraft_mod_ai.java_region_parser import _parse
from minecraft_mod_ai.source_platform_data_compiler import (
    _SOURCE_DATA_PAGE_SCHEMA, _source_data_from_nodes,
    _collect_source_data_pages, source_data_candidate,
    select_source_producer, materialize_source_data,
    source_data_support_members,
)


class NoModel:
    def generate_structured_data(self, *args, **kwargs):
        raise AssertionError("source classification and lowering are host-owned")


def _unit(value=None, *, with_value=True, concern="data_resources", digest=None,
          origin="materialized_resource", owner="request-001"):
    row = {
        "kind": "content", "purpose": "Provide the source-backed contract",
        "owner": "source_author", "source_requirement_id": owner,
    }
    if with_value:
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":"))
        row.update(source_value=value, source_value_origin=origin,
                   source_value_sha256=digest or hashlib.sha256(
                       payload.encode("utf-8")).hexdigest())
    return {
        "kind": "method", "name": "linkSourceRecordExample",
        "source_platform_record_ref": f"resources_and_ui.{concern}[0]",
        "source_platform_record": row,
    }


def test_description_without_payload_remains_source_production_work():
    unit = _unit(with_value=False)
    assert not source_data_candidate(unit)
    assert select_source_producer(
        NoModel(), unit, original_requirement="Any request") == "native_or_live"
    with pytest.raises(ValueError, match="PRODUCER_WORK_NOT_MATERIALIZED"):
        materialize_source_data(
            NoModel(), unit, original_requirement="Any request")


def test_registry_and_asset_jobs_cannot_be_hidden_in_java_configuration():
    for concern in ("registries", "assets", "displayed_state"):
        unit = _unit({"value": 1}, concern=concern)
        assert not source_data_candidate(unit)
        assert select_source_producer(
            NoModel(), unit, original_requirement="Any request") == "native_or_live"


@pytest.mark.parametrize("value,java_type", [
    ({"items": ["alpha", "beta"]}, "java.util.Map"),
    (["alpha", "beta"], "java.util.List"),
    ("author-chosen-name", "java.lang.String"),
    (67, "long"), (True, "boolean"), (1.25, "double"),
])
def test_host_compiles_any_authenticated_json_domain_without_inference(value, java_type):
    unit = _unit(value)
    assert source_data_candidate(unit)
    assert select_source_producer(
        NoModel(), unit, original_requirement="Arbitrary user request") == "immutable_data"
    output = materialize_source_data(
        NoModel(), unit, original_requirement="Arbitrary user request")
    assert output["java_type"] == java_type
    assert output["data_source_sha256"] == unit["source_platform_record"][
        "source_value_sha256"]
    assert output["provenance"] == "materialized_source_value_unverified"
    assert output["runtime_verified"] is False
    source = (
        "class SourceOwner {\n"
        + "\n".join(source_data_support_members()) + "\n"
        + output["member_source"] + "}\n"
    )
    assert not _parse(source)[1].has_error


def test_generic_nested_data_keeps_all_values_and_source_digest():
    data = {
        "ids": ["a", "b", "c", "d"],
        "times": {"a": 0, "b": 17, "c": 38, "d": 59},
        "relations": {
            "a": ["x", "y"], "b": ["z"], "c": ["w"], "d": ["v"],
        },
    }
    output = materialize_source_data(
        NoModel(), _unit(data), original_requirement="Make new content")
    assert "java.util.Map.ofEntries(" in output["member_source"]
    for name in ("17L", "59L", '"x"', '"y"', '"v"'):
        assert name in output["member_source"]


@pytest.mark.parametrize("bad", [
    {}, [], None, {"x": None}, {"x": [None]}, {"x": float("nan")},
])
def test_empty_or_unsupported_evidence_never_becomes_a_java_data_producer(bad):
    if isinstance(bad, dict) and "x" in bad and (
            bad["x"] != bad["x"] if not isinstance(bad["x"], list) else False):
        return
    try:
        unit = _unit(bad)
    except ValueError:
        return
    with pytest.raises(ValueError):
        materialize_source_data(NoModel(), unit, original_requirement="Any")


def test_source_digest_mismatch_and_missing_origin_fail_closed():
    unit = _unit({"ok": True}, digest="0" * 64)
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        source_data_candidate(unit)
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        select_source_producer(NoModel(), unit, original_requirement="Any")
    with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
        materialize_source_data(NoModel(), unit, original_requirement="Any")
    with pytest.raises(ValueError, match="ORIGIN_REQUIRED"):
        source_data_candidate(_unit({"ok": True}, origin="model_guessed"))


def test_model_value_nodes_are_not_a_shortcut_to_materialization():
    """A parser helper still validates input but cannot authorize a source owner."""
    untrusted = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/one", "kind": "string", "text": "alpha"},
    ]}
    assert _source_data_from_nodes(untrusted) == {"one": "alpha"}
    assert not source_data_candidate(_unit(with_value=False))


@pytest.mark.parametrize("wire", [
    {"root_kind": "map", "root_text": "should be empty", "nodes": [
        {"path": "/one", "kind": "string", "text": "alpha"}]},
    {"root_kind": "list", "root_text": "", "nodes": [
        {"path": "/1", "kind": "string", "text": "alpha"}]},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/one", "kind": "string", "text": "alpha"},
        {"path": "/one", "kind": "string", "text": "beta"}]},
    {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/one/two", "kind": "string", "text": "alpha"}]},
    {"root_kind": "integer", "root_text": "not-a-number", "nodes": []},
])
def test_typed_transport_decoder_still_rejects_invalid_unowned_tree(wire):
    with pytest.raises(ValueError):
        _source_data_from_nodes(wire)


def test_typed_transport_parser_handles_unordered_paths_and_escaping():
    wire = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/a~1b/0", "kind": "string", "text": "hello"},
        {"path": "/a~1b", "kind": "list", "text": ""},
        {"path": "/tilde~0key", "kind": "integer", "text": "42"},
    ]}
    assert _source_data_from_nodes(wire) == {
        "a/b": ["hello"], "tilde~key": 42,
    }


def test_transport_page_schema_remains_bounded_for_diagnostic_decode():
    from minecraft_mod_ai.model_output_atomicity_contract import (
        assert_atomic_model_schema, effective_model_transport_schema,
        structured_output_token_ceiling,
    )
    assert_atomic_model_schema(_SOURCE_DATA_PAGE_SCHEMA, surface="source-data page")
    bound = structured_output_token_ceiling(
        effective_model_transport_schema(_SOURCE_DATA_PAGE_SCHEMA),
        absolute_ceiling=None)
    assert 0 < bound <= 4_096


def test_typed_page_collector_rejects_root_drift_and_duplicate_nodes():
    for second in (
        {"root_kind": "list", "root_text": "", "nodes": [
            {"path": "/other", "kind": "string", "text": "beta"}],
         "has_more": False},
        {"root_kind": "map", "root_text": "", "nodes": [
            {"path": "/one", "kind": "string", "text": "beta"}],
         "has_more": False},
    ):
        class Pages:
            def generate_structured_data(self, role, messages, *, data_name, parameters):
                page = int(data_name.rsplit("_page_", 1)[1])
                return (
                    {"root_kind": "map", "root_text": "",
                     "nodes": [{"path": "/one", "kind": "string", "text": "alpha"}],
                     "has_more": True}
                    if page == 0 else second
                )
        with pytest.raises(ValueError):
            _collect_source_data_pages(Pages(), [], "diagnostic")


def test_model_is_not_queried_on_source_selection_or_existing_data():
    for unit in (_unit({"a": [1, 2]}), _unit(with_value=False)):
        select_source_producer(NoModel(), unit,
                               original_requirement="Source-neutral request")
    assert source_data_candidate(_unit({"a": [1, 2]}))



def test_fixed_scalar_decoder_rejects_child_nodes_before_model_completion():
    """The model cannot provide nested nodes for an already-selected scalar ABI."""
    from minecraft_mod_ai.fixed_template_generation import _validate_native_arguments
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    class CheckedScalar:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert parameters["properties"]["root_kind"] == {
                "type": "string", "const": "string",
            }
            assert parameters["properties"]["nodes"]["maxItems"] == 0
            assert parameters["properties"]["has_more"] == {
                "type": "boolean", "const": False,
            }
            with pytest.raises(StructuredOutputValidationError):
                _validate_native_arguments({
                    "root_kind": "string",
                    "root_text": "some value",
                    "nodes": [{"path": "/invented", "kind": "map", "text": ""}],
                    "has_more": False,
                }, parameters)
            return {
                "root_kind": "string", "root_text": "typed literal",
                "nodes": [], "has_more": False,
            }

    assert _collect_source_data_pages(
        CheckedScalar(), [], "scalar_source", fixed_root_kind="string",
    ) == {
        "root_kind": "string", "root_text": "typed literal",
        "nodes": [],
    }


def test_logged_duplicate_page_is_repaired_without_restarting_accepted_data():
    """Regression: the production model echoed all first-page paths on page 1."""
    class EchoThenContinue:
        def __init__(self):
            self.requests = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.requests.append((data_name, json.loads(messages[-1]["content"])))
            first = {"root_kind": "map", "root_text": "", "nodes": [
                {"path": "/seasons", "kind": "list", "text": ""},
                {"path": "/seasons/0", "kind": "map", "text": ""},
                {"path": "/seasons/0/name", "kind": "string", "text": "spring"},
            ], "has_more": True}
            if data_name.endswith("_page_0"):
                return first
            if data_name == "new_data_page_1":
                return {**first, "has_more": False}
            if data_name.endswith("_repair_1_page_1"):
                return {"root_kind": "map", "root_text": "", "nodes": [
                    {"path": "/seasons/0/crops", "kind": "list", "text": ""},
                    {"path": "/seasons/0/crops/0", "kind": "string", "text": "wheat"},
                    {"path": "/seasons/1", "kind": "map", "text": ""},
                ], "has_more": True}
            if data_name.endswith("_page_2"):
                return {"root_kind": "map", "root_text": "", "nodes": [
                    {"path": "/seasons/1/name", "kind": "string", "text": "summer"},
                    {"path": "/seasons/1/crops", "kind": "list", "text": ""},
                    {"path": "/seasons/1/crops/0", "kind": "string", "text": "melon"},
                ], "has_more": False}
            raise AssertionError(data_name)

    model = EchoThenContinue()
    result = _collect_source_data_pages(model, [], "new_data")
    assert _source_data_from_nodes(result) == {"seasons": [
        {"name": "spring", "crops": ["wheat"]},
        {"name": "summer", "crops": ["melon"]},
    ]}
    assert [name for name, _ in model.requests] == [
        "new_data_page_0", "new_data_page_1",
        "new_data_repair_1_page_1", "new_data_page_2",
    ]
    assert model.requests[2][1]["rejected_page"]["error"] == (
        "SOURCE_DATA_PAGE_NO_NEW_PATH")
    assert model.requests[2][1]["append_only"] is True
    assert model.requests[2][1]["accepted_nodes_count"] == 3


def test_page_collector_fails_closed_when_repair_never_progresses():
    class Stuck:
        calls = 0
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls += 1
            return {
                "root_kind": "map", "root_text": "",
                "nodes": [{"path": "/value", "kind": "string", "text": "first"}],
                "has_more": True,
            }
    model = Stuck()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        _collect_source_data_pages(model, [], "stuck")
    assert model.calls == 4


def test_page_collector_rejects_conflicting_rewrite_and_accepts_fresh_repair():
    class Conflict:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.endswith("_page_0"):
                return {"root_kind": "map", "root_text": "",
                        "nodes": [{"path": "/value", "kind": "string", "text": "original"}],
                        "has_more": True}
            if data_name == "immutable_page_1":
                return {"root_kind": "map", "root_text": "",
                        "nodes": [{"path": "/value", "kind": "string", "text": "forged"}],
                        "has_more": False}
            assert messages[-1]["content"].find("SOURCE_DATA_PAGE_CONFLICTING_PATH") > -1
            return {"root_kind": "map", "root_text": "",
                    "nodes": [{"path": "/other", "kind": "integer", "text": "7"}],
                    "has_more": False}
    result = _collect_source_data_pages(Conflict(), [], "immutable")
    assert _source_data_from_nodes(result) == {"value": "original", "other": 7}


def test_colab_trace_relative_pointers_recover_without_erasing_accepted_pages():
    """Production logs (34): 9B omitted leading slash in all three responses."""
    first = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "season_registry", "kind": "map", "text": ""},
        {"path": "season_registry/seasons", "kind": "list", "text": ""},
        {"path": "season_registry/seasons/0", "kind": "map", "text": ""},
    ], "has_more": True}
    replayed = {**first, "has_more": False}
    repaired = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "season_registry/seasons/0/crops",
         "kind": "list", "text": ""},
        {"path": "season_registry/seasons/0/crops/0",
         "kind": "string", "text": "spring_broccoli"},
        {"path": "season_registry/seasons/0/crops/1",
         "kind": "string", "text": "spring_carrot"},
    ], "has_more": False}

    class Trace:
        def __init__(self):
            self.requests = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            context = json.loads(messages[-1]["content"])
            self.requests.append((data_name, context))
            if data_name == "trace_page_0":
                return first
            if data_name == "trace_page_1":
                return replayed
            if data_name == "trace_repair_1_page_1":
                return repaired
            raise AssertionError("Unexpected regeneration: " + data_name)

    model = Trace()
    result = _collect_source_data_pages(model, [], "trace")
    assert [name for name, _ in model.requests] == [
        "trace_page_0", "trace_page_1", "trace_repair_1_page_1",
    ]
    assert model.requests[1][1]["accepted_node_paths"] == [
        "/season_registry", "/season_registry/seasons",
        "/season_registry/seasons/0",
    ]
    assert model.requests[2][1]["rejected_page"]["error"] == (
        "SOURCE_DATA_PAGE_NO_NEW_PATH")
    assert all(row["path"].startswith("/") for row in result["nodes"])
    assert _source_data_from_nodes(result) == {
        "season_registry": {
            "seasons": [{"crops": ["spring_broccoli", "spring_carrot"]}]
        }
    }


@pytest.mark.parametrize("bad", [
    "registry//item", "registry/bad~2key", "registry/",
    "/", "registry/" + "a/" * 11 + "leaf", "a" * 48,
])
def test_ambiguous_or_invalid_relative_pointer_never_enters_accepted_graph(bad):
    class Invalid:
        count = 0
        def generate_structured_data(self, *args, **kwargs):
            self.count += 1
            return {
                "root_kind": "map", "root_text": "", "has_more": False,
                "nodes": [{"path": bad, "kind": "string", "text": "data"}],
            }
    model = Invalid()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        _collect_source_data_pages(model, [], "invalid")
    assert model.count == 3
    with pytest.raises(ValueError, match="SOURCE_DATA_POINTER"):
        _source_data_from_nodes({
            "root_kind": "map", "root_text": "",
            "nodes": [{"path": "registry", "kind": "string", "text": "data"}],
        })


def test_relative_absolute_pointer_aliases_cannot_double_own_one_value():
    class Alias:
        calls = 0
        def generate_structured_data(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "root_kind": "map", "root_text": "", "has_more": True,
                    "nodes": [{"path": "/record", "kind": "string", "text": "a"}],
                }
            return {
                "root_kind": "map", "root_text": "", "has_more": False,
                "nodes": [{"path": "record", "kind": "string", "text": "b"}],
            }
    model = Alias()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_CONFLICTING_PATH"):
        _collect_source_data_pages(model, [], "alias")
    assert model.calls == 4


def test_valid_relative_escaped_tokens_preserve_exact_rfc6901_key_semantics():
    class Escaped:
        def generate_structured_data(self, *args, **kwargs):
            return {
                "root_kind": "map", "root_text": "", "has_more": False,
                "nodes": [
                    {"path": "a~1b", "kind": "list", "text": ""},
                    {"path": "a~1b/0", "kind": "string", "text": "ok"},
                ],
            }
    result = _collect_source_data_pages(Escaped(), [], "escaping")
    assert _source_data_from_nodes(result) == {"a/b": ["ok"]}
    assert [item["path"] for item in result["nodes"]] == ["/a~1b", "/a~1b/0"]


def test_relative_pointer_data_materializes_into_host_compiled_java():
    from minecraft_mod_ai.source_runtime_values import (
        _materialize_paged_runtime_configuration,
    )

    class DataPages:
        def generate_structured_data(self, *args, **kwargs):
            return {
                "root_kind": "map", "root_text": "", "has_more": False,
                "nodes": [
                    {"path": "registry", "kind": "map", "text": ""},
                    {"path": "registry/items", "kind": "list", "text": ""},
                    {"path": "registry/items/0", "kind": "string", "text": "A"},
                ],
            }

    plan = _materialize_paged_runtime_configuration(
        DataPages(), {"source_requirement_id": "generic-request"},
        request_id="generic-request", source_name="item_registry",
        required_java_type=None,
    )
    assert plan["java_type"] == "java.util.Map"
    assert '"A"' in plan["expression"]
    java = ("class SourceData { java.util.Map get() { return "
            + plan["expression"] + "; } }")
    assert not _parse(java)[1].has_error


@pytest.mark.parametrize("invalid", [
    {"path": "/saved/child", "kind": "string", "text": "impossible"},
    {"path": "/numbers/nonindex", "kind": "integer", "text": "3"},
    {"path": "/new", "kind": "integer", "text": "not a number"},
    {"path": "/missing/child", "kind": "string", "text": "missing parent"},
])
def test_bad_tree_delta_is_repaired_before_immutable_paths_are_committed(invalid):
    class Pages:
        calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            def page(nodes, more):
                return {"root_kind": "map", "root_text": "", "nodes": nodes,
                        "has_more": more}
            if data_name == "delta_page_0":
                return page([
                    {"path": "/saved", "kind": "string", "text": "original"},
                    {"path": "/numbers", "kind": "list", "text": ""},
                    {"path": "/numbers/0", "kind": "integer", "text": "1"},
                ], True)
            if data_name == "delta_page_1":
                return page([invalid], False)
            assert data_name == "delta_repair_1_page_1"
            context = json.loads(messages[-1]["content"])
            assert invalid["path"] not in context["accepted_node_paths"]
            return page([{"path": "/new", "kind": "integer", "text": "2"}], False)
    model = Pages()
    result = _collect_source_data_pages(model, [], "delta")
    assert _source_data_from_nodes(result) == {"saved": "original", "numbers": [1], "new": 2}
    assert model.calls == ["delta_page_0", "delta_page_1", "delta_repair_1_page_1"]


def test_future_parent_and_array_gap_are_allowed_only_until_tree_completion():
    from minecraft_mod_ai.source_platform_data_compiler import _validate_source_data_delta
    partial = {"root_kind": "map", "root_text": "", "nodes": [
        {"path": "/values/1", "kind": "integer", "text": "2"},
    ]}
    _validate_source_data_delta(partial)
    with pytest.raises(ValueError, match="MISSING_PARENT"):
        _source_data_from_nodes(partial)
    partial["nodes"].extend([
        {"path": "/values", "kind": "list", "text": ""},
        {"path": "/values/0", "kind": "integer", "text": "1"},
    ])
    _validate_source_data_delta(partial)
    assert _source_data_from_nodes(partial) == {"values": [1, 2]}


def test_transaction_retry_budget_is_shared_with_continuation_repair():
    from minecraft_mod_ai.source_platform_data_compiler import (
        _validated_source_data_inference,
    )

    class Pages:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            first = {"path": "/value", "kind": "integer", "text": "1"}
            if data_name.endswith("_page_0"):
                return {"root_kind": "map", "root_text": "",
                        "nodes": [first], "has_more": True}
            # A repeated path cannot advance the accepted tree.
            return {"root_kind": "map", "root_text": "",
                    "nodes": [first], "has_more": False}

    router = Pages()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        _validated_source_data_inference(
            router, [], "bounded", _source_data_from_nodes)
    assert router.calls == [
        "bounded_attempt_0_page_0",
        "bounded_attempt_0_page_1",
        "bounded_attempt_0_repair_1_page_1",
    ]


def test_transaction_budget_allows_valid_continuation_after_repair():
    from minecraft_mod_ai.source_platform_data_compiler import (
        _validated_source_data_inference,
    )

    class Pages:
        def __init__(self):
            self.calls = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            first = {"path": "/value", "kind": "integer", "text": "1"}
            if data_name.endswith("_page_0"):
                return {"root_kind": "map", "root_text": "",
                        "nodes": [first], "has_more": True}
            if data_name == "bounded_attempt_0_page_1":
                return {"root_kind": "map", "root_text": "",
                        "nodes": [first], "has_more": False}
            if data_name == "bounded_attempt_0_repair_1_page_1":
                return {"root_kind": "map", "root_text": "",
                        "nodes": [{"path": "/next", "kind": "integer",
                                   "text": "2"}], "has_more": True}
            assert data_name == "bounded_attempt_0_page_2"
            return {"root_kind": "map", "root_text": "",
                    "nodes": [{"path": "/last", "kind": "integer",
                               "text": "3"}], "has_more": False}

    router = Pages()
    _, data = _validated_source_data_inference(
        router, [], "bounded", _source_data_from_nodes)
    assert data == {"value": 1, "next": 2, "last": 3}
    assert len(router.calls) == 4


def test_native_schema_failure_repairs_only_unaccepted_continuation():
    class Pages:
        def __init__(self):
            self.names = []
        def generate_structured_data(self, *args, **kwargs):
            self.names.append(kwargs["data_name"])
            if len(self.names) == 1:
                return {"root_kind": "map", "root_text": "", "has_more": True,
                        "nodes": [{"path": "/first", "kind": "string", "text": "saved"}]}
            if len(self.names) == 2:
                return {"root_kind": "not_a_type", "root_text": "", "has_more": False, "nodes": []}
            context = json.loads(args[1][-1]["content"])
            assert context["accepted_node_paths"] == ["/first"]
            assert context["rejected_page"]["error"] == "SOURCE_DATA_PAGE_SCHEMA_INVALID"
            return {"root_kind": "map", "root_text": "", "has_more": False,
                    "nodes": [{"path": "/second", "kind": "string", "text": "new"}]}
    model = Pages()
    result = _collect_source_data_pages(model, [], "native", transaction_retry_budget=[1])
    assert _source_data_from_nodes(result) == {"first": "saved", "second": "new"}
    assert model.names == ["native_page_0", "native_page_1", "native_repair_1_page_1"]
