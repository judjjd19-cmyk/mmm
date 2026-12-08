"""Focused compile repair changes exactly one located method, not a class graph."""
from minecraft_mod_ai import focused_method_compile_repair as focused

TARGET = "src/main/java/demo/Alien.java"
SOURCE = """package demo;
public class Alien {
    public void attack() {
        MissingAPI.call();
    }

    public int getHealth() {
        return 10;
    }
}
"""


def _context():
    import hashlib
    return {"filename": "Alien.java", "target_path": TARGET,
            "owner": "demo.Alien", "symbols": {}, "api_evidence": {},
            "original_requirement": "Apply original attack", "source_sha256": hashlib.sha256(SOURCE.encode()).hexdigest()}


def test_focused_repair_edits_only_one_method(tmp_path, monkeypatch):
    target = tmp_path / TARGET
    target.parent.mkdir(parents=True)
    target.write_bytes(SOURCE.encode("utf-8"))
    invoked = []

    def fake_compile(root, *, target_path, edit, max_repairs, initial_diagnostics):
        assert initial_diagnostics == ()
        updated = edit(SOURCE, ({"path": TARGET, "line": 4,
                                 "code": "cant.resolve", "message": "MissingAPI"},), 1)
        assert "MissingAPI" not in updated
        assert "getHealth()" in updated and "return 10;" in updated
        return {"status": "COMPILED", "source": updated}

    def typed(router, source, diagnostic, **context):
        assert "typed_source_members" not in context
        assert context["original_requirement"] == "Apply original attack"
        assert "Alien.java:4: error: MissingAPI" in diagnostic
        invoked.append(context)
        return source.replace("MissingAPI.call();", "System.out.println(1);")

    monkeypatch.setattr(focused, "compile_and_repair_feature", fake_compile)
    monkeypatch.setattr("minecraft_mod_ai.construction_host_member_repair.repair_compiler_member", typed)
    result = focused.repair_staged_java_with_model(object(), tmp_path,
        target_path=TARGET, typed_repair_context=_context())
    assert result["status"] == "COMPILED"
    assert len(invoked) == 1


def test_missing_or_stale_typed_context_never_invokes_raw_model(tmp_path, monkeypatch):
    target = tmp_path / TARGET
    target.parent.mkdir(parents=True)
    target.write_bytes(SOURCE.encode("utf-8"))
    def forbidden(*args, **kwargs):
        raise AssertionError("unscoped repair must not execute")
    monkeypatch.setattr(focused, "compile_and_repair_feature", forbidden)
    for context in (None, {**_context(), "source_sha256": "0" * 64}):
        result = focused.repair_staged_java_with_model(object(), tmp_path,
            target_path=TARGET, typed_repair_context=context)
        assert result["status"] == "TYPED_REPAIR_CONTEXT_REQUIRED"
    assert target.read_text() == SOURCE
