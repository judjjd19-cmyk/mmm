"""Partial incremental Java checkpoints preserve accepted AST and lexical scope."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from minecraft_mod_ai.incremental_java_scope import scope_at


def method(name, *, complete=False, body=()):
    return {"id": name, "name": name, "owner": "Feature", "kind": "method",
            "metadata": {"return_type": "void", "parameters": []},
            "implementation_status": "complete" if complete else "pending",
            "body": list(body)}


def _author_function(name):
    source = (Path(__file__).parents[1] /
              "minecraft_mod_ai/incremental_java_author.py").read_text()
    module = ast.parse(source)
    cls = next(c for c in module.body if isinstance(c, ast.ClassDef)
               and c.name == "IncrementalJavaBuilder")
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)


def test_partial_program_checkpoint_contains_only_host_accepted_operations(tmp_path):
    data = {"schema": "mmm/incremental-java-v1", "members": [
        method("m1", body=[{"id": "n1", "op": "local",
              "name": "mmmValue1", "type": "int", "value": "4"}])]}
    dest = tmp_path / "partial.json"
    builder = SimpleNamespace(program=data, _incremental_state={}, context={
        "incremental_partial_checkpoint_path": str(dest),
        "incremental_partial_checkpoint_identity": "feature-hash"})
    fake = ModuleType("minecraft_mod_ai.construction_direct_writer")
    def save(path, identity, members):
        assert identity == "feature-hash"
        path.write_text(json.dumps({"identity": identity, "members": members}))
    fake._save_checkpoint = save
    namespace = {"json": json, "__name__": "minecraft_mod_ai.incremental_java_author",
                 "__package__": "minecraft_mod_ai"}
    exec(compile(ast.Module(body=[_author_function("_persist_partial_program")],
                            type_ignores=[]), "partial", "exec"), namespace)
    with patch.dict("sys.modules", {"minecraft_mod_ai.construction_direct_writer": fake}):
        namespace["_persist_partial_program"](builder)
    assert builder._incremental_state["partial_program"] is data
    payload = json.loads(dest.read_text())
    assert json.loads(payload["members"]["program_json"]) == data


def test_resume_recreates_local_variable_scope_from_accepted_ast():
    current = method("m1", body=[{"id": "n1", "op": "local",
              "name": "mmmValue1", "type": "int", "value": "4"},
              {"id": "n2", "op": "call", "receiver": "this", "method": "value",
               "result_type": "int", "name": "mmmValue2"}])
    scope = scope_at(current)
    assert [variable["name"] for variable in scope["locals"]] == ["mmmValue1", "mmmValue2"]


def test_resume_ignores_completed_methods_and_does_not_schedule_fields():
    source = (Path(__file__).parents[1] /
              "minecraft_mod_ai/incremental_java_author.py").read_text()
    module = ast.parse(source)
    cls = next(c for c in module.body if isinstance(c, ast.ClassDef)
               and c.name == "IncrementalJavaBuilder")
    constructor = next(m for m in cls.body if isinstance(m, ast.FunctionDef)
                       and m.name == "__init__")
    expr = next(x.value for x in ast.walk(constructor)
                if isinstance(x, ast.Assign) and any(
                   isinstance(t, ast.Attribute) and t.attr == "pending"
                   for t in x.targets))
    from collections import deque
    members = [method("m1", complete=True), method("m2"),
               {**method("f1"), "kind": "field"}]
    instance = SimpleNamespace(program={"members": members})
    pending = eval(compile(ast.Expression(expr), "pending", "eval"),
                   {"deque": deque}, {"self": instance})
    assert [entry["id"] for entry in pending] == ["m2"]


def test_drive_checkpoint_mirror_failure_preserves_local_progress(tmp_path):
    import json
    import ast
    from types import ModuleType, SimpleNamespace
    from unittest.mock import patch
    data = {"schema": "mmm/incremental-java-v1", "members": [method("m1")]}
    primary = tmp_path / "local.json"
    mirror = tmp_path / "drive" / "mirror.json"
    b = SimpleNamespace(program=data, _incremental_state={}, context={
        "incremental_partial_checkpoint_path": str(primary),
        "incremental_partial_checkpoint_mirror_path": str(mirror),
        "incremental_partial_checkpoint_identity": "stable",
    })
    fake = ModuleType("minecraft_mod_ai.construction_direct_writer")
    seen = []
    def save(path, identity, members):
        seen.append(str(path))
        if path == mirror:
            raise OSError("Drive disconnected")
        path.write_text(json.dumps({"identity": identity, "members": members}))
    fake._save_checkpoint = save
    scope = {"json": json, "__name__": "minecraft_mod_ai.incremental_java_author",
             "__package__": "minecraft_mod_ai"}
    exec(compile(ast.Module(body=[_author_function("_persist_partial_program")],
                            type_ignores=[]), "checkpoint", "exec"), scope)
    with patch.dict("sys.modules", {"minecraft_mod_ai.construction_direct_writer": fake}):
        scope["_persist_partial_program"](b)
    assert seen == [str(primary), str(mirror)]
    assert json.loads(primary.read_text())["members"]["program_json"] == json.dumps(
        data, ensure_ascii=False, separators=(",", ":")
    )
