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
    materialize_source_data,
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
    with pytest.raises(ValueError, match="PRODUCER_WORK_NOT_MATERIALIZED"):
        materialize_source_data(
            NoModel(), unit, original_requirement="Any request")


def test_registry_and_asset_jobs_cannot_be_hidden_in_java_configuration():
    for concern in ("registries", "assets", "displayed_state"):
        unit = _unit({"value": 1}, concern=concern)
        assert not source_data_candidate(unit)


@pytest.mark.parametrize("value,java_type", [
    ({"items": ["alpha", "beta"]}, "java.util.Map"),
    (["alpha", "beta"], "java.util.List"),
    ("author-chosen-name", "java.lang.String"),
    (67, "long"), (True, "boolean"), (1.25, "double"),
])
def test_host_compiles_any_authenticated_json_domain_without_inference(value, java_type):
    unit = _unit(value)
    assert source_data_candidate(unit)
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


def _page(kind, nodes, more=False, text=""):
    return {"root_kind": kind, "root_text": text, "nodes": nodes, "has_more": more}


def _node(key, kind, text=""):
    return {"key": key, "kind": kind, "text": text}


def test_host_visits_nested_containers_even_after_parent_closes():
    class Pages:
        def __init__(self):
            self.locations = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            context = json.loads(messages[-1]["content"])
            location = tuple(context["container_keys"])
            self.locations.append(location)
            assert all("path" not in branch["properties"] for branch in parameters["properties"]["nodes"]["items"]["anyOf"])
            if location == ():
                if not context["accepted_map_keys"]:
                    return _page("map", [_node("a/b~c", "list")], True)
                return _page("map", [_node("other", "map")])
            if location == ("a/b~c",):
                assert all(branch["properties"]["key"]["const"] == "" for branch in parameters["properties"]["nodes"]["items"]["anyOf"])
                return _page("list", [_node("", "map"), _node("", "string", "second")])
            if location == ("other",):
                return _page("map", [_node("literal/0", "integer", "7")])
            assert location == ("a/b~c", "0")
            return _page("map", [_node("label", "string", "first")])
    model = Pages()
    wire = _collect_source_data_pages(model, [], "nested", fixed_root_kind="map")
    assert _source_data_from_nodes(wire) == {
        "a/b~c": [{"label": "first"}, "second"],
        "other": {"literal/0": 7},
    }
    assert model.locations == [(), (), ("a/b~c",), ("other",), ("a/b~c", "0")]
    assert "/a~1b~0c/0/label" in [row["path"] for row in wire["nodes"]]


def test_array_continuation_indices_are_host_allocated_and_allow_repeated_values():
    class Pages:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            context = json.loads(messages[-1]["content"])
            count = context["accepted_sibling_count"]
            return _page("list", [_node("", "string", "same")], more=count == 0)
    wire = _collect_source_data_pages(Pages(), [], "array", fixed_root_kind="list")
    assert _source_data_from_nodes(wire) == ["same", "same"]
    assert [node["path"] for node in wire["nodes"]] == ["/0", "/1"]


def test_duplicate_map_key_repairs_only_current_page():
    class Pages:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            if data_name == "data_page_0":
                return _page("map", [_node("saved", "string", "original")], True)
            if data_name == "data_page_1":
                return _page("map", [_node("saved", "string", "changed")])
            assert data_name == "data_repair_1_page_1"
            context = json.loads(messages[-1]["content"])
            # The wire permits idempotent duplicates; the host rejects
            # conflicting accepted-key values before publication.
            assert context["rejected_page"]["error"] == "SOURCE_DATA_PAGE_CONFLICTING_KEY"
            assert context["recent_siblings"] == [_node("saved", "string", "original")]
            assert context["accepted_map_keys"] == ["saved"]
            return _page("map", [_node("new", "integer", "7")])
    model = Pages()
    assert _source_data_from_nodes(_collect_source_data_pages(model, [], "data")) == {
        "saved": "original", "new": 7}
    assert model.calls == ["data_page_0", "data_page_1", "data_repair_1_page_1"]


def test_echo_cannot_consume_unbounded_retries():
    from minecraft_mod_ai.source_platform_data_compiler import _validated_source_data_inference
    class Pages:
        calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            return _page("map", [_node("saved", "integer", "1")], True)
    model = Pages()
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        _validated_source_data_inference(model, [], "bounded", _source_data_from_nodes)
    assert len(model.calls) == 3


@pytest.mark.parametrize("bad", [
    _page("map", [_node("", "integer", "1")]),
    _page("map", [_node("x", "integer", "bad")]),
    _page("map", [_node("x", "map", "not a container")]),
    _page("list", [_node("0", "integer", "1")]),
    _page("map", [{"path": "/invented", "kind": "integer", "text": "1"}]),
])
def test_invalid_child_values_never_publish_partial_tree(bad):
    class Pages:
        def generate_structured_data(self, *args, **kwargs):
            return bad
    with pytest.raises(ValueError, match="SOURCE_DATA_PAGE_NO_SEMANTIC_PROGRESS"):
        _collect_source_data_pages(Pages(), [], "invalid")


def test_fixed_scalar_has_no_children():
    class Scalar:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert parameters["properties"]["root_kind"]["const"] == "string"
            assert parameters["properties"]["nodes"]["maxItems"] == 0
            return _page("string", [], text="typed literal")
    assert _source_data_from_nodes(_collect_source_data_pages(
        Scalar(), [], "scalar", fixed_root_kind="string")) == "typed literal"


def test_host_key_encoding_supports_nested_keys_longer_than_old_pointer_budget():
    key = "x/" * 24
    class Pages:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            location = json.loads(messages[-1]["content"])["container_keys"]
            return _page("map", [_node(key, "map") if not location else _node(key, "string", "ok")])
    wire = _collect_source_data_pages(Pages(), [], "long", fixed_root_kind="map")
    assert _source_data_from_nodes(wire) == {key: {key: "ok"}}
    assert len(wire["nodes"][-1]["path"]) > 48


def test_nested_direct_children_compile_into_real_java():
    from minecraft_mod_ai.source_runtime_values import _materialize_paged_runtime_configuration
    class Pages:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            path = json.loads(messages[-1]["content"])["container_keys"]
            if not path:
                return _page("map", [_node("registry", "list")])
            return _page("list", [_node("", "string", "A")])
    plan = _materialize_paged_runtime_configuration(
        Pages(), {"source_requirement_id": "generic-request"},
        request_id="generic-request", source_name="item_registry",
        required_java_type=None)
    assert plan["java_type"] == "java.util.Map"
    assert '"A"' in plan["expression"]
    assert not _parse("class Data { java.util.Map get() { return " +
                      plan["expression"] + "; } }")[1].has_error


def test_nested_empty_collections_are_valid_authored_data():
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            return next(self.pages)
    router = Router()
    router.pages = iter([
        _page("map", [_node("enabled", "boolean", "true")], True),
        _page("map", [_node("empty_list", "list")], True),
        _page("map", [_node("empty_map", "map")]),
        _page("list", []), _page("map", []),
    ])
    from minecraft_mod_ai.source_platform_data_compiler import _collect_source_data_pages
    from minecraft_mod_ai.source_runtime_values import _java_literal
    value = _source_data_from_nodes(_collect_source_data_pages(router, [], "nested"))
    assert value == {"enabled": True, "empty_list": [], "empty_map": {}}
    assert "java.util.List.of()" in _java_literal(value)
    assert "java.util.Map.ofEntries()" in _java_literal(value)


@pytest.mark.parametrize("repeat_terminal", [False, True])
def test_map_continuations_preserve_host_owned_keys_and_bounded_transport(repeat_terminal):
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_model_transport_schema, effective_structured_output_token_ceiling)
    from jsonschema import Draft202012Validator

    class Pages:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            context = json.loads(messages[-1]["content"])
            seen = context["accepted_map_keys"]
            wire = effective_model_transport_schema(parameters)
            assert effective_structured_output_token_ceiling(parameters) <= 4096
            assert parameters["properties"]["nodes"]["minItems"] == 0
            names = ["one", "two", "three"]
            if len(seen) < len(names):
                page = _page("map", [_node(names[len(seen)], "integer", str(len(seen)+1))], True)
            else:
                # No grammar proportional to the number of accepted keys.
                # A terminal repeat may close without inserting or changing
                # anything. Changed duplicates are tested separately.
                page = _page("map", [_node("one", "integer", "1")] if repeat_terminal else [])
            assert Draft202012Validator(wire).is_valid(page)
            return page

    wire = _collect_source_data_pages(Pages(), [], "root", fixed_root_kind="map")
    assert _source_data_from_nodes(wire) == {"one":1,"two":2,"three":3}
    assert [node["path"] for node in wire["nodes"]] == ["/one", "/two", "/three"]


def test_container_children_have_no_independent_nonempty_text_choice_in_decoder():
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.source_platform_data_compiler import _child_page_schema
    from minecraft_mod_ai.model_output_atomicity_contract import (
        effective_model_transport_schema, effective_structured_output_token_ceiling)
    for kind in (None, "map", "list"):
        schema = effective_model_transport_schema(_child_page_schema(kind, 0))
        validator = Draft202012Validator(schema)
        root_kind = kind or "map"
        key = "" if root_kind == "list" else "nested"
        assert validator.is_valid(_page(root_kind, [_node(key, "map")]))
        assert not validator.is_valid(_page(root_kind, [_node(key, "map", "inline object")]))
        assert not validator.is_valid(_page(root_kind, [_node(key, "boolean", "not a bool")]))
        assert validator.is_valid(_page(root_kind, [_node(key, "integer", "12")]))
        assert effective_structured_output_token_ceiling(schema) <= 4096


class _ScriptedData:
    def __init__(self, make):
        self.make = make
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append(data_name)
        assert len(self.calls) < 40, "unbounded page generation"
        return self.make(len(self.calls))


@pytest.mark.parametrize("pattern,reason,count", [
    ("identical", "repeated_open_page", 4),
    ("changing", "request_budget", 32),
    ("nested", "container_depth", 13),
    ("wide", "request_budget", 1),
])
def test_runaway_data_cannot_restart_as_a_tree_repair(pattern, reason, count):
    from minecraft_mod_ai.source_platform_data_compiler import _validated_source_data_inference
    from minecraft_mod_ai.source_data_progress import SourceDataStopped

    def generate(n):
        if pattern == "identical":
            return _page("list", [_node("", "integer", "1")], True)
        if pattern == "nested":
            return _page("map", [_node("level" + str(n), "map")])
        if pattern == "wide":
            return _page("list", [_node("", "map") for _ in range(32)])
        return _page("map", [_node(str(n), "integer", str(n))], True)

    model = _ScriptedData(generate)
    with pytest.raises(SourceDataStopped, match=reason + " data=one_tree calls=" + str(count)):
        _validated_source_data_inference(model, [], "one_tree", lambda _: pytest.fail("partial tree"))
    assert len(model.calls) == count


def test_page_time_budget_prevents_next_call_even_with_fresh_keys(monkeypatch):
    from minecraft_mod_ai import source_data_progress as progress
    now = [0.0]
    monkeypatch.setattr(progress, "monotonic", lambda: now[0])

    def generate(n):
        now[0] += 150
        return _page("map", [_node(str(n), "integer", str(n))], True)

    model = _ScriptedData(generate)
    with pytest.raises(progress.SourceDataStopped, match="elapsed_budget"):
        _collect_source_data_pages(model, [], "slow", fixed_root_kind="map")
    assert len(model.calls) == 2


def test_tree_repair_and_invalid_pages_share_admission_budget(monkeypatch):
    from minecraft_mod_ai.source_platform_data_compiler import _validated_source_data_inference
    from minecraft_mod_ai.source_data_progress import SourceDataStopped, SourceDataProgress
    monkeypatch.setattr(SourceDataProgress, "max_calls", 2)
    model = _ScriptedData(lambda n: _page("map", [_node(str(n), "integer", str(n))], n == 2))

    def reject(_):
        raise ValueError("typed tree invalid")

    with pytest.raises(SourceDataStopped, match="request_budget"):
        _validated_source_data_inference(model, [], "tree", reject)
    assert model.calls == ["tree_attempt_0_page_0", "tree_attempt_1_page_0"]


def test_failed_sibling_stops_new_pages_across_worker_contexts_only():
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from minecraft_mod_ai.source_data_progress import GenerationPageScope, SourceDataStopped

    scope = GenerationPageScope()
    scope.note_failure({"job_id": "recoverable-source"})

    def generate(n):
        scope.note_failure(None)
        return _page("list", [_node("", "integer", "1")], n == 1)

    model = _ScriptedData(generate)

    def collect():
        return _collect_source_data_pages(model, [], "tree", fixed_root_kind="list")

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = scope.run(lambda: pool.submit(copy_context().run, collect))
        with pytest.raises(SourceDataStopped, match="terminal_generation_failure"):
            future.result(timeout=10)
        with pytest.raises(SourceDataStopped, match="terminal_generation_failure"):
            scope.run(collect)
        assert len(model.calls) == 1
        assert _source_data_from_nodes(pool.submit(collect).result(timeout=10)) == [1]
        assert _source_data_from_nodes(GenerationPageScope().run(collect)) == [1]


def test_finite_tree_may_close_at_last_call_with_equal_values():
    model = _ScriptedData(lambda n: _page("list", [_node("", "integer", "1")], n < 4))
    wire = _collect_source_data_pages(model, [], "finite", fixed_root_kind="list")
    assert _source_data_from_nodes(wire) == [1] * 4
