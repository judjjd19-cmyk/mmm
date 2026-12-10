from __future__ import annotations

import inspect
import threading
import time
from pathlib import Path

from minecraft_mod_ai.extended_content_generator import generate_extended_content
from minecraft_mod_ai.project_write_lock import project_write_lock


def test_project_write_lock_is_scoped_per_project(tmp_path: Path) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    barrier = threading.Barrier(2)
    entered: list[str] = []
    guard = threading.Lock()

    def work(project_root: Path, label: str) -> None:
        with project_write_lock(project_root):
            with guard:
                entered.append(label)
            barrier.wait(timeout=2)

    threads = [
        threading.Thread(target=work, args=(left, "left")),
        threading.Thread(target=work, args=(right, "right")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert sorted(entered) == ["left", "right"]


def test_project_write_lock_serializes_same_project(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    guard = threading.Lock()
    active = 0
    max_active = 0

    def work() -> None:
        nonlocal active, max_active
        with project_write_lock(root):
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.05)
            with guard:
                active -= 1

    threads = [threading.Thread(target=work), threading.Thread(target=work)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert max_active == 1


def test_extended_content_uses_short_commit_fencing_not_function_wrapper() -> None:
    source = inspect.getsource(generate_extended_content)
    assert "_serialized_extended_content" not in source
    assert "with project_write_lock(info.root):" in source


def test_project_write_lock_is_reentrant(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    with project_write_lock(root):
        with project_write_lock(root):
            assert True


def test_concurrent_native_content_merges_both_modules_without_catalog_loss(
    tmp_path: Path, monkeypatch,
) -> None:
    """Force concurrent preparation, then assert serialized shared commits."""
    import json
    from types import SimpleNamespace

    from minecraft_mod_ai.complete_spec import ProductionModule

    import minecraft_mod_ai.extended_content_generator as generator
    import minecraft_mod_ai.platform_catalog as platforms

    root = tmp_path / "mod"
    root.mkdir()
    policy = SimpleNamespace(validate=lambda: None, java_shard_size=4)
    info = SimpleNamespace(root=root, mod_id="demo", package_name="org.demo")
    monkeypatch.setattr(generator, "inspect_fabric_project", lambda _: info)
    monkeypatch.setattr(platforms, "adapter_from_project",
                        lambda _: SimpleNamespace(minecraft_version="1.21"))
    monkeypatch.setattr(generator, "validate_extended_module_contract", lambda *a, **k: None)
    monkeypatch.setattr(generator, "deterministic_backend_capabilities", lambda _: frozenset())
    monkeypatch.setattr(generator, "missing_production_backend_capabilities", lambda *a, **k: ())
    monkeypatch.setattr(generator, "_item_resources", lambda *a, **k: {})
    monkeypatch.setattr(generator, "_shard_java", lambda *a, **k: "class Unit {}")
    monkeypatch.setattr(generator, "_root_java", lambda *a, **k: "class Root {}")
    monkeypatch.setattr(generator, "ensure_main_initializer_call", lambda *a, **k: {})

    def write_files(info, files, *, replace_existing):
        assert replace_existing
        for relative, contents in files.items():
            path = info.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents, encoding="utf-8")
        return {"status": "PASS"}
    monkeypatch.setattr(generator, "write_text_files", write_files)

    prepare_barrier = threading.Barrier(2)
    original_catalog_files = generator._extended_directory_catalog_files

    def concurrent_preparation(*args, **kwargs):
        result = original_catalog_files(*args, **kwargs)
        prepare_barrier.wait(timeout=5)
        return result

    monkeypatch.setattr(generator, "_extended_directory_catalog_files",
                        concurrent_preparation)
    results = []
    failures = []

    def run(module_id):
        try:
            module = ProductionModule(
                module_id=module_id,
                kind="item",
                config={"display_name": module_id.capitalize(),
                        "main_color": "#204060", "display_name_en": module_id.capitalize()},
                depends_on=(),
                required_gates=(),
            )
            results.append(generator.generate_extended_content(
                project_root=root, mod_id="demo", package_name="org.demo",
                modules=(module,), policy=policy,
            ))
        except BaseException as exc:
            failures.append(exc)

    threads = [
        threading.Thread(target=run, args=("alpha",)),
        threading.Thread(target=run, args=("beta",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert all(not thread.is_alive() for thread in threads)
    assert failures == []
    assert len(results) == 2
    assert sorted(row["catalog_module_count"] for row in results) == [1, 2]
    root_catalog = json.loads(
        (root / ".minecraft_ai/extended-modules.json").read_text(encoding="utf-8")
    )
    assert root_catalog["module_count"] == 2
    record_dir = root / ".minecraft_ai/extended-module-records"
    assert sorted(p.stem for p in record_dir.glob("*.json")) == ["alpha", "beta"]
    lang = json.loads(
        (root / "src/main/resources/assets/demo/lang/en_us.json").read_text(encoding="utf-8")
    )
    assert "item.demo.alpha" in lang
    assert "item.demo.beta" in lang
