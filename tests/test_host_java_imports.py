"""Host-owned import resolution must never guess uninspected Fabric APIs."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.host_java_imports import host_add_verified_imports


def inventory(*names):
    return {name: {"kind": "CLASS", "owner": name, "name": name.split(".")[-1],
                   "access": 1, "side": "COMMON"} for name in names}


def test_imports_exact_inspected_class_from_java_ast():
    code = ("package example;\npublic class Demo {\n"
            "  EntityType<?> type;\n}\n")
    result = host_add_verified_imports(
        code, symbols=inventory("net.minecraft.world.entity.EntityType"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import net.minecraft.world.entity.EntityType;" in result
    assert "EntityType<?> type;" in result


def test_ambiguous_simple_name_is_rejected_not_guessed():
    code = "package example;\npublic class Demo { Registry registry; }\n"
    symbols = inventory("net.minecraft.core.Registry", "java.rmi.registry.Registry")
    with pytest.raises(ValueError, match="JAVA_HOST_IMPORT_AMBIGUOUS: Registry"):
        host_add_verified_imports(
            code, symbols=symbols, owner="example.Demo",
            target_path="src/main/java/example/Demo.java")


def test_private_or_client_only_class_is_not_imported_in_common():
    code = "package example;\npublic class Demo { GameRenderer engine; }\n"
    symbols = inventory("net.minecraft.client.renderer.GameRenderer")
    result = host_add_verified_imports(
        code, symbols=symbols, owner="example.Demo",
        target_path="src/main/java/example/Demo.java")
    assert "import net.minecraft.client" not in result


def test_same_package_and_java_lang_do_not_require_import():
    code = "package example;\npublic class Demo { User user; String text; }\n"
    result = host_add_verified_imports(
        code, symbols=inventory("example.User"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import " not in result


def test_model_imports_are_rejected():
    code = ("package example;\nimport java.util.List;\n"
            "public class Demo { List<String> names; }\n")
    with pytest.raises(ValueError, match="JAVA_HOST_IMPORTS_MUST_BE_HOST_OWNED"):
        host_add_verified_imports(
            code, symbols={}, owner="example.Demo",
            target_path="src/main/java/example/Demo.java")


def test_standard_collection_import_from_jdk():
    code = "package example;\npublic class Demo { List<String> names; }\n"
    result = host_add_verified_imports(
        code, symbols={}, owner="example.Demo",
        target_path="src/main/java/example/Demo.java")
    assert "import java.util.List;" in result


def test_static_registry_reference_requires_verified_import():
    code = ("package example;\npublic class Demo {\n"
            " void init() { Registry.register(null, null, null); }\n}\n")
    result = host_add_verified_imports(
        code, symbols=inventory("net.minecraft.core.Registry"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import net.minecraft.core.Registry;" in result


def test_nested_type_reference_does_not_import_unrelated_builder():
    code = ("package example;\npublic class Demo {\n"
            "  EntityType.Builder<?> builder;\n}\n")
    result = host_add_verified_imports(
        code, symbols=inventory("net.minecraft.world.entity.EntityType",
            "java.example.Builder", "net.minecraft.world.entity.EntityType.Builder"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import net.minecraft.world.entity.EntityType;" in result
    assert "import java.example.Builder;" not in result


def test_child_package_is_not_same_package_and_needs_import():
    code = "package example;\npublic class Demo { Widget field; }\n"
    result = host_add_verified_imports(
        code, symbols=inventory("example.generated.Widget"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import example.generated.Widget;" in result


def test_sibling_package_is_not_same_package_and_needs_import():
    code = "package example.generated;\npublic class Demo { Widget field; }\n"
    result = host_add_verified_imports(
        code, symbols=inventory("example.Widget"),
        owner="example.generated.Demo",
        target_path="src/main/java/example/generated/Demo.java")
    assert "import example.Widget;" in result


def test_static_method_reference_is_resolved_via_verified_owner():
    code = ("package example;\npublic class Demo {\n"
            "  java.util.function.Supplier<Object> factory = Widget::create;\n}\n")
    result = host_add_verified_imports(
        code, symbols=inventory("example.generated.Widget"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import example.generated.Widget;" in result


def test_same_package_reference_does_not_import_owner():
    code = ("package example.generated;\npublic class Demo {\n"
            "  java.util.function.Supplier<Object> factory = Widget::create;\n}\n")
    result = host_add_verified_imports(
        code, symbols=inventory("example.generated.Widget"),
        owner="example.generated.Demo",
        target_path="src/main/java/example/generated/Demo.java")
    assert "import example.generated.Widget;" not in result


def test_host_imported_subpackage_and_static_method_reference_compile(tmp_path):
    import shutil
    import subprocess

    javac = shutil.which("javac")
    if javac is None:
        pytest.skip("JDK compiler unavailable")
    original = ("package example;\npublic class Demo {\n"
                "  java.util.function.Supplier<Object> factory = Registry::register;\n}\n")
    source = host_add_verified_imports(
        original, symbols=inventory("example.generated.Registry"),
        owner="example.Demo", target_path="src/main/java/example/Demo.java",
    )
    assert "import example.generated.Registry;" in source
    files = {
        "example/Demo.java": source,
        "example/generated/Registry.java": (
            "package example.generated; "
            "public class Registry { public static Object register() { return new Object(); } }"
        ),
    }
    java_paths = []
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        java_paths.append(str(path))
    classes = tmp_path / "classes"
    classes.mkdir()
    result = subprocess.run(
        [javac, "-proc:none", "-d", str(classes), *java_paths],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr


def _collision_method(symbols, owner, name, parameters, *, static=True):
    key = owner + "#" + name + "(" + ",".join(parameters) + ")"
    symbols[key] = {"kind": "METHOD", "owner": owner, "name": name,
                    "access": 9 if static else 1, "static": static,
                    "parameters": list(parameters), "return_type": "void",
                    "side": "COMMON"}


@pytest.mark.parametrize("first,second", [
    ("a.Dispatch", "z.Dispatch"), ("z.Dispatch", "a.Dispatch"),
])
def test_collision_uses_accessible_static_member_and_arity_not_package_rank(first, second):
    symbols = inventory(first, second)
    _collision_method(symbols, first, "publish", ["int", "int"])
    _collision_method(symbols, second, "publish", ["int"])
    code = "package example; class Demo { void run() { Dispatch.publish(1, 2); } }"
    result = host_add_verified_imports(code, symbols=symbols, owner="example.Demo",
                                       target_path="src/main/java/example/Demo.java")
    assert "import " + first + ";" in result
    assert "import " + second + ";" not in result
    _collision_method(symbols, second, "publish", ["int", "int"])
    with pytest.raises(ValueError, match="JAVA_HOST_IMPORT_AMBIGUOUS"):
        host_add_verified_imports(code, symbols=symbols, owner="example.Demo",
                                  target_path="src/main/java/example/Demo.java")


def test_collision_intersects_member_evidence_and_rejects_instance_only_member():
    symbols = inventory("a.Dispatch", "b.Dispatch", "c.Dispatch")
    _collision_method(symbols, "a.Dispatch", "send", ["int"])
    _collision_method(symbols, "b.Dispatch", "send", ["int"])
    _collision_method(symbols, "c.Dispatch", "send", ["int"], static=False)
    for owner in ("b.Dispatch", "c.Dispatch"):
        symbols[owner + "#FLAG"] = {"kind": "FIELD", "owner": owner, "name": "FLAG",
                                    "return_type": "int", "access": 9, "static": True,
                                    "side": "COMMON"}
    code = "package example; class Demo { void run() { Dispatch.send(Dispatch.FLAG); } }"
    result = host_add_verified_imports(code, symbols=symbols, owner="example.Demo",
                                       target_path="src/main/java/example/Demo.java")
    assert "import b.Dispatch;" in result


def test_uppercase_value_is_not_static_owner_evidence():
    symbols = inventory("a.Dispatch", "b.Dispatch")
    code = ("package example; class Demo { "
            "void run(example.Value Dispatch) { Dispatch.send(1); } }")
    result = host_add_verified_imports(code, symbols=symbols, owner="example.Demo",
                                       target_path="src/main/java/example/Demo.java")
    assert "import " not in result


@pytest.mark.parametrize(("static", "target"), [
    (True, "java.lang.Runnable"),
    (False, "java.util.function.Consumer<Dispatch>"),
])
def test_method_reference_collision_uses_accessible_member(tmp_path, static, target):
    import shutil
    import subprocess

    symbols = inventory("first.Dispatch", "second.Dispatch")
    _collision_method(symbols, "second.Dispatch", "publish", [], static=static)
    source = "package example; class Demo { " + target + " job = Dispatch::publish; }"
    resolved = host_add_verified_imports(
        source, symbols=symbols, owner="example.Demo", target_path="src/main/java/example/Demo.java")
    assert "import second.Dispatch;" in resolved
    _collision_method(symbols, "first.Dispatch", "publish", [], static=not static)
    with pytest.raises(ValueError, match="JAVA_HOST_IMPORT_AMBIGUOUS"):
        host_add_verified_imports(source, symbols=symbols, owner="example.Demo",
                                  target_path="src/main/java/example/Demo.java")
    javac = shutil.which("javac")
    if not javac:
        pytest.skip("JDK not installed")
    member = "public " + ("static " if static else "") + "void publish() {}"
    files = {"first/Dispatch.java": "package first; public class Dispatch {}",
             "second/Dispatch.java": "package second; public class Dispatch {" + member + "}",
             "example/Demo.java": resolved}
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run([javac, "-proc:none", *files], cwd=tmp_path, check=True,
                   capture_output=True, timeout=60)


def test_qualified_reference_does_not_turn_method_name_into_an_import():
    symbols = inventory("wrong.Publish", "other.Publish")
    source = "package example; class Demo { Runnable r = external.Bus::Publish; }"
    assert host_add_verified_imports(source, symbols=symbols, owner="example.Demo",
                                     target_path="src/main/java/example/Demo.java") == source
