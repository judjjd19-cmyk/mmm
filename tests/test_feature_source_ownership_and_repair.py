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
    repaired = replace_regions(source, source, regions, {"region_1": "signal.set(lamp.watts());"})
    assert repaired == source.replace("lamp.power()", "lamp.watts()")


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
