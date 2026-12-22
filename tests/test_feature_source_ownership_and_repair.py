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
