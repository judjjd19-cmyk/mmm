"""Feature ownership and javac repair must not depend on the prompt's vocabulary."""
import json
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.authored_feature_implementation import _feature_groups, _feature_request
from minecraft_mod_ai.construction_file_api_evidence import FileAPIEvidence
from minecraft_mod_ai.feature_java_unit import author_unit, repair_regions, replace_regions


def test_shared_clause_has_one_owner_without_merging_repeated_text_at_a_different_offset():
    prompt = "Toggle lights. Toggle lights."

    def feature(start, end):
        return {"implementation_role": "gameplay",
                "source_span": {"start": start, "end": end, "text": prompt[start:end]}}

    records = {"switch": feature(0, 14), "lamp": feature(0, 14),
               "recovery": feature(0, 13), "other": feature(15, 29), "legacy": {}}
    graph = {key: () for key in records}
    graph["lamp"] = ("legacy",)
    graph["other"] = ("recovery",)
    grouped, owners, dependencies = _feature_groups(graph, prompt, records)
    assert grouped["switch"] == ("switch", "lamp", "recovery")
    assert owners["other"] == "other" and owners["legacy"] == "legacy"
    assert dependencies == {"switch": ("legacy",), "other": ("switch",), "legacy": ()}
    plan = SimpleNamespace(requested_prompt=prompt)
    assert _feature_request(plan, grouped["switch"], records) == "Toggle lights."


def test_edits_keep_adjacent_callbacks_and_bind_references_by_identifier():
    source = """package demo;
public final class Lights {
  public void activate() {
    boolean ok = start();
    if (!ok) return;
    String hook = "한글";
    Signals.ON.register(target -> {
      if (target.missing()) return;
      target.light();
    });
    Signals.OFF.register(target -> target.dim());
  }
}
"""
    regions, feedback = repair_regions(source, "Lights.java:4: error: assignment\n"
                                      "Lights.java:8: error: bad method", "Lights.java")
    first, second = [part.describe(source.encode()) for part in regions.values()]
    assert first["code"] == "boolean ok = start();\n    if (!ok) return;"
    assert second["code"] == "if (target.missing()) return;"
    assert "Signals.ON" in second["signature"] and "region_2 8:" in feedback
    result = replace_regions(source, source, regions,
                             {"region_1": "start();", "region_2": "if (!target.ready()) return;"})
    assert result == source.replace(first["code"], "start();").replace("target.missing()", "!target.ready()")


def test_diagnostic_resolves_inferred_receiver_only_when_unambiguous():
    def index(*types):
        symbols = {name: {"kind": "CLASS", "owner": name, "access": 1} for name in types}
        return FileAPIEvidence(symbols, target_path="src/main/java/demo/Lights.java", owner="demo.Lights")

    code = "class Lights { void run() { listen(x -> x.missing()); } }"
    diagnostic = "cannot find symbol\n symbol: method missing()\n location: variable x of type Channel"
    assert index("demo.Channel").source_owners(code, diagnostic) == ["demo.Channel"]
    assert not index("one.Channel", "two.Channel").source_owners(code, diagnostic)


@pytest.mark.parametrize("improves", [True, False])
def test_compiler_progress_is_independent_of_an_initial_parse_error(improves):
    calls = []
    task = {"class": "Lights", "package": "demo", "initializer": "ModInitializer"}

    def generate(role, messages, *, data_name, parameters):
        calls.append(json.loads(messages[1]["content"]))
        if len(calls) == 1:
            return {"initializer_body": "broken(", "members": ""}
        if len(calls) == 2:
            return {"initializer_body": "one();\ntwo();", "members": ""}
        if len(calls) == 3:
            return {"region_1": "ready();\ntwo();" if improves else "one();\ntwo();"}
        assert len(calls) == 4
        assert calls[-1]["repair_regions"]["region_1"]["code"] == "two();"
        return {"region_1": "activate();"}

    def verify(source):
        problems = [f"Lights.java:{i}: error: bad call" for i, line in enumerate(source.splitlines(), 1)
                    if line.strip() in {"one();", "two();"}]
        if problems:
            raise ValueError("\n".join(problems))

    index = FileAPIEvidence({}, target_path="src/main/java/demo/Lights.java", owner="demo.Lights")

    def run():
        return author_unit(SimpleNamespace(generate_structured_data=generate), task, [], [], [],
                           index, verify, lambda *_: [], 2048)

    if improves:
        assert "ready();\nactivate();" in run()
    else:
        with pytest.raises(ValueError, match="bad call"):
            run()
        assert len(calls) == 3


def test_archived_owners_are_rebuilt_once_without_counting_client_units():
    from minecraft_mod_ai.production_result_recovery import _has_stale_owners

    prompt = "Open doors."
    rows = [{"requirement_id": rid, "implementation_role": "gameplay",
             "source_span": {"start": 0, "end": end, "text": prompt[:end]}}
            for rid, end in (("key", 10), ("lock", 11))]
    authored = {"requested_prompt": prompt, "request_scope": {"requirements": rows}}
    units = [{"job_id": rid, "path": f"src/main/java/{rid}.java", "requirement_ids": [rid]}
             for rid in ("key", "lock")]
    units.append({"job_id": "view", "path": "src/client/java/View.java", "requirement_ids": ["key"]})
    design = {"_authored_execution_manifest": {"request_feature_units": units}}
    assert _has_stale_owners(design, authored, ())
    units[0]["requirement_ids"].extend(units.pop(1)["requirement_ids"])
    assert not _has_stale_owners(design, authored, ())


def test_project_signature_resolves_visible_types_but_conflicts_stay_explicit():
    from minecraft_mod_ai.feature_java_unit import feature_scope
    from minecraft_mod_ai.host_java_imports import resolve_imports

    types = ("engine.Widget", "codec.Widget", "alpha.Token", "beta.Token", "app.Assets")
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1} for name in types}
    symbols["asset"] = {"owner": "app.Assets", "kind": "FIELD", "return_type": "engine.Widget",
                        "provenance": "materialized_source", "static": True, "access": 9}
    symbols["hidden"] = dict(symbols["asset"], return_type="codec.Widget", access=10)
    index = FileAPIEvidence(symbols, target_path="src/main/java/demo/Lights.java", owner="demo.Lights")
    scope = feature_scope(index, ["app.Assets :: static Widget LIGHT"], ())
    unresolved = {}
    source = "package demo; class Lights { Widget lamp; Token token; }"
    compiled = resolve_imports(source, index, scope=scope, unresolved=unresolved)
    assert "import engine.Widget;" in compiled and "codec" not in compiled
    assert unresolved == {"Token": ["alpha.Token", "beta.Token"]}
    assert ".Token;" not in compiled


def test_compiler_tracks_resolved_faults_across_growth_and_rejects_cycles():
    from minecraft_mod_ai.java_member_diagnostics import CompilerProgress

    def missing(name, line=8):
        return f"Lights.java:{line}: error: cannot find symbol\n symbol: method {name}()"

    progress = CompilerProgress()
    assert progress.advance(missing("activate"), "Lights.java")
    assert progress.advance(missing("power") + "\n" + missing("dim"), "Lights.java")
    assert progress.advance(missing("dim"), "Lights.java")
    assert not progress.advance(missing("activate", 28), "Lights.java")
    assert not progress.advance(missing("other"), "Lights.java")
    assert not progress.advance(missing("dim", 6), "Lights.java")


def test_nested_listener_retains_record_components_and_visible_local_context():
    from minecraft_mod_ai.java_member_diagnostics import _host_declared_neighbor_signatures

    source = """class Lights {
    record Lamp(int watts) {}
    static class Listeners {
        static void install() {
            Hook.listen(signal -> {
                Lamp lamp = signal.selected();
                signal.set(lamp.power());
            });
        }
        static void untouched() {}
    }
}"""
    regions, _ = repair_regions(source, "Lights.java:7: error: cannot find symbol", "Lights.java")
    selected, = regions.values()
    assert selected.describe(source.encode())["code"] == "signal.set(lamp.power());"
    assert "Lamp lamp" in selected.signature
    assert "record Lamp(int watts)" in _host_declared_neighbor_signatures(source, selected_name="")
    assert "Listeners: static void install()" in _host_declared_neighbor_signatures(source, selected_name="")
    repaired = replace_regions(source, source, regions, {"region_1": "signal.set(lamp.watts());"})
    assert repaired == source.replace("lamp.power()", "lamp.watts()")


def test_host_declared_neighbor_signatures_qualifies_nested_type_members():
    from minecraft_mod_ai.java_member_diagnostics import _host_declared_neighbor_signatures

    source = """class FeatureCallback {
    public void onInitialize() {}
    static final class SeasonalCropRegistry {
        static final String SPRING = "spring";
        static final class Crop {
            Crop(String season) {}
        }
        static void install(Object server) {}
    }
}"""
    sigs = _host_declared_neighbor_signatures(source, selected_name="")
    assert "public void onInitialize()" in sigs
    assert "SeasonalCropRegistry: static void install(Object server)" in sigs
    assert 'SeasonalCropRegistry: static final String SPRING = "spring";' in sigs
    assert "SeasonalCropRegistry.Crop: Crop(String season)" in sigs
    assert "static void install(Object server)" not in sigs


def test_compiler_progress_preserves_frontier_across_syntax_only_error():
    from minecraft_mod_ai.java_member_diagnostics import CompilerProgress

    def missing(name, line=8):
        return f"Kitchen.java:{line}: error: cannot find symbol\n symbol: method {name}()"

    progress = CompilerProgress()
    assert progress.advance(missing("a", 10) + "\n" + missing("b", 20), "Kitchen.java")
    # Parse-only error masks semantic diagnostics; must not wipe semantic frontier.
    assert progress.advance("Kitchen.java:195: error: not a statement", "Kitchen.java")
    # Consecutive non-shrinking syntax error still stops.
    assert not progress.advance("Kitchen.java:196: error: ';' expected", "Kitchen.java")
    # Once syntax error is resolved, newly revealed semantic errors can proceed if an original fault was retired.
    revealed = "\n".join([missing("b", 20), missing("c", 30), missing("d", 40)])
    assert progress.advance(revealed, "Kitchen.java")
    assert progress.advance(missing("c", 30) + "\n" + missing("d", 40), "Kitchen.java")


def test_callback_result_constants_are_inspected_and_assignable():
    from minecraft_mod_ai.direct_feature_source import feature_callbacks

    types = ("demo.Result", "demo.Accepted", "demo.Other")
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1} for name in types}
    symbols["demo.Accepted"]["superclass"] = "demo.Result"
    for name, kind in [("OK", "demo.Accepted"), ("UNRELATED", "demo.Other")]:
        symbols[name] = {"kind": "FIELD", "name": name, "owner": "demo.Result",
                         "return_type": kind, "access": 25, "static": True}
    index = FileAPIEvidence(symbols, target_path="src/main/java/demo/Lights.java", owner="demo.Lights")
    callback = dict(event_owner="demo.Trigger", event_field="USE", parameters=[], return_type="demo.Result")
    entry, = feature_callbacks([callback], index=index)
    assert "constants: OK" in entry and "UNRELATED" not in entry


def test_atomic_exchange_is_available_only_with_the_rendered_host_api():
    from minecraft_mod_ai.construction_context import java_source_units
    from minecraft_mod_ai.construction_file_author import _inventory_api, _read_materialized_context
    from minecraft_mod_ai.native_inventory_transaction import bind_inventory_runtime

    def context(enabled):
        path = "src/main/java/demo/AuthoredStateModel.java"
        source = "package demo; public class AuthoredStateModel {\n" + bind_inventory_runtime("", enabled) + "\n}"
        pages = {path: java_source_units(source, path=path)}
        return _inventory_api(_read_materialized_context({"source_pages": pages}, target_path="Lights.java"))

    assert not context(False)
    assert "exchangeInventory" in context(True)["inventory_exchange"]
    assert "runInventoryCallback" in context(True)["inventory_staging"]


def test_feature_calls_follow_grounded_actions_across_compiler_edits(monkeypatch, tmp_path):
    from minecraft_mod_ai import construction_file_author as author
    from minecraft_mod_ai.construction_context import java_source_units
    from minecraft_mod_ai.host_typed_state_access import render_typed_state_accessors
    from minecraft_mod_ai.native_inventory_plan import BINDING, _receipt
    from minecraft_mod_ai.native_inventory_transaction import MEMBERS

    variables = [
        dict(name="mode", type="string", owner="server", default="ON", domain="ON | OFF"),
        dict(name="charge", type="int", owner="block", default="0", domain="int >= 0"),
    ]
    accessors = render_typed_state_accessors(variables, lifecycle_fields=("mode",))
    state = "package demo; public class AuthoredStateModel {\n" + accessors + MEMBERS + "\n}"
    rows = [
        dict(behavior_id="start", requirement_id="power", trigger="use", effects="Insert a cell",
             state_reads=["mode"], state_writes=["charge"], runtime_state_writes=["player.inventory"]),
        dict(behavior_id="progress", requirement_id="power", trigger="tick", effects="Drain charge",
             state_reads=["mode", "charge"], state_writes=["charge"]),
        dict(behavior_id="return", requirement_id="power", trigger="release", effects="Return the empty cell",
             state_reads=["charge"], runtime_state_writes=["player.inventory"]),
    ]
    plans = {"start": _receipt(rows[0], ["consume_held"]),
             "return": _receipt(rows[2], ["grant_inventory"], delivery="overflow_drop")}
    bindings = {"request_feature_entrypoint": True, BINDING: json.dumps(plans),
                "construction_behaviors_json": json.dumps(rows), "placed_state_model_owner": "demo.AuthoredStateModel",
                "shared_state_contract_json": json.dumps({"specification": {"variables": variables}})}
    spec = {"target_path": "src/main/java/demo/generated/Power.java", "bindings": bindings,
            "requirement": "Use rechargeable power cells."}
    context = {"target": {}, "project_root": tmp_path, "symbols": {},
               "source_pages": {"AuthoredStateModel.java": java_source_units(state)}}
    attempts = []

    def verify(source, *_args, **_kwargs):
        attempts.append(source)
        if len(attempts) == 1:
            line = next(i for i, row in enumerate(source.splitlines(), 1) if "Bad.call" in row)
            raise ValueError(f"Power.java:{line}: error: cannot find symbol")

    def generate(_role, messages, **_kwargs):
        task = json.loads(messages[1]["content"])
        start, progress, release = task["gameplay_actions"]
        assert progress["effects"] == "Drain charge"
        assert "InteractionHand" in start["call"] and "outputs" not in start["call"]
        assert "outputs" in release["call"] and "inputs" not in release["call"]
        assert "exchangeInventory" not in str(task)
        assert "writeState_mode" not in str(task)
        assert "writeState_charge" in str(task["project_dependencies"])
        assert task["shared_state"]["fields"][1]["context_key"] == "block"
        if attempts:
            assert list(task["repair_regions"]) == ["region_1"]
            return {"region_1": "Hooks.install();"}
        return {"initializer_body": "Bad.call();", "members": ""}

    monkeypatch.setattr(author, "_verify_full_source", verify)
    result = author.compose_direct_feature_source(
        SimpleNamespace(generate_structured_data=generate), spec, context, package="demo.generated",
        name="Power", original_requests=["Use cells to power a machine."])
    assert result == attempts[-1] == attempts[0].replace("Bad.call()", "Hooks.install()")
    assert result.count("stageHeldConsume(") == result.count("stageInventoryGrantOrDrop(") == 1
    assert "stageInventoryConsume(" not in result
    assert result.count("commitInventoryStage()\n            && finish.getAsBoolean()") == 2


def test_transfer_shapes_reuse_implementation_and_require_materialized_abi():
    from minecraft_mod_ai.native_inventory_plan import BINDING, _receipt, direct_transfer_methods
    from minecraft_mod_ai.native_inventory_transaction import HOST_METHODS

    owner = "demo.AuthoredStateModel"
    rows = [dict(behavior_id=name, requirement_id="trade", effects=name) for name in ("sell", "buy")]
    plans = {r["behavior_id"]: _receipt(r, ["consume_inventory", "grant_inventory"],
                                      delivery="inventory_only") for r in rows}
    bindings = {BINDING: json.dumps(plans), "placed_state_model_owner": owner}
    calls, (body,) = direct_transfer_methods(bindings, rows, owner, HOST_METHODS)
    assert calls["sell"]["call"] == calls["buy"]["call"]
    assert body.index("stageInventoryConsume") < body.index("stageInventoryGrant(") < body.index("commitInventoryStage")
    assert direct_transfer_methods(bindings, rows, owner, HOST_METHODS - {"stageInventoryGrant"}) == ({}, ())
    rows[0]["effects"] = "Inspect the offer"
    assert "sell" not in direct_transfer_methods(bindings, rows, owner, HOST_METHODS)[0]


def test_method_signature_error_on_opening_brace_line_selects_declaration():
    source = (
        "package demo;\n"
        "public final class Crops {\n"
        "    static String dishFor(String season, bad.pkg.RandomSource random) {\n"
        "        return season;\n"
        "    }\n"
        "}\n"
    )
    regions, feedback = repair_regions(
        source,
        "Crops.java:3: error: package bad.pkg does not exist\n"
        "    static String dishFor(String season, bad.pkg.RandomSource random) {\n",
        "Crops.java",
    )
    (span,) = regions.values()
    assert span.kind == "declaration"
    assert "bad.pkg.RandomSource" in span.describe(source.encode())["code"]
    assert "region_1 3:" in feedback


def test_duplicate_local_variable_error_escalates_method_to_body_region():
    source = (
        "package demo;\n"
        "public final class Crops {\n"
        "    static void tick() {\n"
        "        String current = \"spring\";\n"
        "        String current = \"summer\";\n"
        "        System.out.println(current);\n"
        "    }\n"
        "}\n"
    )
    regions, _ = repair_regions(
        source,
        "Crops.java:5: error: variable current is already defined in method tick()\n"
        "        String current = \"summer\";\n",
        "Crops.java",
    )
    (span,) = regions.values()
    assert span.kind == "body"
    body_code = span.describe(source.encode())["code"]
    assert '"spring"' in body_code and '"summer"' in body_code


def test_trim_javac_output_preserves_leading_root_cause_errors_and_summary():
    from minecraft_mod_ai.construction_project_compile import _trim_javac_output

    first = "Crops.java:15: error: cannot infer type arguments for EnumMap<>\n    line15();\n"
    middle = "".join(f"Crops.java:{i}: error: cascade {i}\n    call{i}();\n" for i in range(20, 420))
    summary = "401 errors"
    trimmed = _trim_javac_output(first + middle + summary, limit=500)
    assert trimmed.startswith("Crops.java:15: error:")
    assert trimmed.endswith(summary)
    assert len(trimmed) <= 500


def test_feature_payload_prioritizes_compiler_feedback_over_large_callbacks():
    from minecraft_mod_ai.direct_feature_source import _feature_payload

    diagnostic = "\n".join(f"region_{i} {i * 10}: error: bad call {i}" for i in range(1, 13))
    callbacks = [f"net.fabricmc.fabric.api.event.Callback{i}.EVENT.register: (ServerLevel) -> void" for i in range(80)]
    payload = _feature_payload(
        {"requested_gameplay": "Grow seasonal crops."},
        project=[],
        content=[],
        events=callbacks,
        repair=(None, diagnostic, ()),
        actions=[],
        room=2400,
        guard=256,
    )
    assert len(payload["compiler_feedback"]) == 12
    assert payload["compiler_feedback"][-1].startswith("region_12 ")
    assert payload.get("fabric_callbacks")


@pytest.mark.parametrize("improves", [True, False])
def test_stalled_edits_restore_the_unit_and_expose_connected_scopes(improves):
    task = {"class": "Lights", "package": "demo", "initializer": "ModInitializer"}
    attempts = []
    requests = []
    callbacks = [dict(event_owner=f"demo.Unused{i}", event_field="HOOK",
                      parameters=["demo.Item"], return_type="void") for i in range(300)]
    callbacks.append(dict(event_owner="demo.Signals", event_field="ON",
                          parameters=["demo.Color"], return_type="void"))

    def generate(role, messages, **kwargs):
        request = json.loads(messages[1]["content"])
        requests.append(request)
        if len(requests) == 1:
            return {"initializer_body": '''Signals.ON.register(tint -> {
    String label = "기본";
    String id = missing.get(label);
    emit(id);
    emit(label);
});''',
                    "members": "static void emit(String id) {\n    render(id, 0);\n}"}
        parts = request["repair_regions"]
        assert request["fabric_callbacks"][0] == "demo.Signals.ON.register: (demo.Color) -> void"
        if len(requests) == 2:
            return {key: span["code"].replace("0", "tint").replace("emit(id);", "bad();")
                    for key, span in parts.items()}
        assert len(requests) == 3
        assert "bad()" not in str(parts)
        assert [part["code"] for part in parts.values()] == [
            "missing.get(label)", "(id)", "(label)", "(String id)", "0"]
        assert "tint ->" in parts["region_2"]["signature"]
        assert "color" not in parts["region_5"]["signature"]
        return dict(zip(parts, ["label" if improves else "missing.get(label)", "(id, tint)",
                                "(label, tint)", "(String id, demo.Color color)", "color" if improves else "0"]))

    def verify(source):
        attempts.append(source)
        errors = []
        for line, text in enumerate(source.splitlines(), 1):
            if "missing.get" in text or "bad();" in text:
                errors.append(f"Lights.java:{line}: error: cannot find symbol\n  symbol:   variable missing")
            if "render(id, 0)" in text or "render(id, tint)" in text:
                errors.append(f"Lights.java:{line}: error: method render in class Lights "
                              "cannot be applied to given types;\n  required: String,Color\n"
                              "  found: String,int\n  reason: argument mismatch; int cannot be converted to Color")
        if errors:
            raise ValueError("\n".join(errors))

    def run():
        index = FileAPIEvidence({}, target_path="src/main/java/demo/Lights.java", owner="demo.Lights")
        return author_unit(SimpleNamespace(generate_structured_data=generate), task, [], [], callbacks,
                           index, verify, lambda *_: [], 2048)

    if improves:
        result = run()
        assert "bad();" in attempts[1] and "bad();" not in result
        assert "emit(id, tint);" in result and "emit(label, tint);" in result
        assert "render(id, color);" in result
    else:
        with pytest.raises(ValueError, match="argument mismatch"):
            run()
    assert len(attempts) == 3


@pytest.mark.parametrize("other", ["static void emit() {}", "Runnable task = Lights::emit;",
                                    "void run() { other.emit(2); }", "class Inner { void emit() {} }"])
def test_ambiguous_bindings_keep_declarations_and_callers_immutable(other):
    from minecraft_mod_ai.feature_java_unit import _binding_regions

    source = ("class Lights {\n  void run() { emit(1); }\n  static void emit(int id) {\n"
              "    render(id);\n  }\n  " + other + "\n}")
    regions, _ = _binding_regions(
        source, "Lights.java:4: error: method render in class Lights cannot be applied to given types;\n"
        "  required: Color\n  found: int\n  reason: argument mismatch; int cannot be converted to Color",
        "Lights.java")
    assert [part.describe(source.encode())["code"] for part in regions.values()] == ["id"]
