from __future__ import annotations

from minecraft_mod_ai import generation_target_compile as target_compile
from minecraft_mod_ai.runner import CommandResult, GradleRunner, _PreparedBuild


TARGET = "src/main/java/demo/Test.java"


def test_gradle_cache_for_checkpoint_uses_production_cache_before_it_exists(tmp_path, monkeypatch) -> None:
    run_root = tmp_path / "complete-colab-run"
    project = (
        run_root
        / ".minecraft_ai"
        / ".mmm-custom-checkpoints"
        / "checkpoint-id"
        / "project"
    )
    project.mkdir(parents=True)

    expected = tmp_path / "production-gradle"
    monkeypatch.setenv("MMM_GRADLE_CACHE_DIR", str(expected))
    assert not expected.exists()
    assert target_compile._gradle_cache_for(project) == expected


def test_gradle_cache_for_unmanaged_project_uses_same_production_authority(tmp_path, monkeypatch) -> None:
    project = tmp_path / "workspace" / "project"
    project.mkdir(parents=True)
    existing = tmp_path / "workspace" / ".cache" / "gradle"
    existing.mkdir(parents=True)

    expected = tmp_path / "production-gradle"
    monkeypatch.setenv("MMM_GRADLE_CACHE_DIR", str(expected))
    assert target_compile._gradle_cache_for(project) == expected


class _Build:
    def __init__(self, report):
        self.report = report

    def to_dict(self):
        return dict(self.report)


class _Runner:
    def __init__(self, report):
        self.report = report

    def compile_java(self, project_root, *, client=False):
        return _Build(self.report)


def _install_runner(monkeypatch, report):
    monkeypatch.setattr(
        target_compile,
        "GradleRunner",
        lambda _cache: _Runner(report),
    )


def test_generation_target_compile_passes_only_real_build_pass(tmp_path, monkeypatch) -> None:
    _install_runner(
        monkeypatch,
        {
            "status": "PASS",
            "commands": [{"name": "build", "exit_code": 0, "timed_out": False}],
        },
    )
    monkeypatch.setattr(
        target_compile,
        "compiler_log_diagnostics",
        lambda _build, *, project_root: [],
    )

    receipt = target_compile.run_generation_target_compile(
        tmp_path,
        target_path=TARGET,
    )

    assert receipt["status"] == "PASS"
    assert receipt["reason"] == "target compiler passed"


def test_generation_target_compile_checks_client_source_with_client_task(
    tmp_path, monkeypatch,
) -> None:
    target = "src/client/java/demo/ClientFeature.java"
    source = tmp_path / target
    source.parent.mkdir(parents=True)
    source.write_text("class ClientFeature { MissingApi value; }\n", encoding="utf-8")
    logs = tmp_path / ".minecraft_ai" / "logs"
    logs.mkdir(parents=True)
    prepared = _PreparedBuild(
        project_root=tmp_path, gradle_version="9.5.1", gradle_sha256="a" * 64,
        gradle=tmp_path / "gradle", logs=logs, environment={},
    )
    monkeypatch.setattr(GradleRunner, "_prepare_build_context", lambda *_: prepared)

    def run(_runner, *, name, executable, arguments, cwd, env, log_path):
        client_compiled = "compileClientJava" in arguments
        log_path.write_text(
            f"{source}:1: error: cannot find symbol\n" if client_compiled else "",
            encoding="utf-8",
        )
        return CommandResult(
            name=name, command=(str(executable), *arguments),
            exit_code=int(client_compiled), duration_seconds=0.01,
            log_path=str(log_path),
        )

    monkeypatch.setattr(GradleRunner, "_run", run)
    monkeypatch.setenv("MMM_GRADLE_CACHE_DIR", str(tmp_path / "cache"))

    receipt = target_compile.run_generation_target_compile(tmp_path, target_path=target)

    assert receipt["status"] == "FAIL"
    assert [item["path"] for item in receipt["diagnostics"]] == [target]


def test_generation_target_compile_fails_on_owned_javac_diagnostic(
    tmp_path,
    monkeypatch,
) -> None:
    _install_runner(
        monkeypatch,
        {
            "status": "FAIL",
            "commands": [{"name": "build", "exit_code": 1, "timed_out": False}],
        },
    )
    monkeypatch.setattr(
        target_compile,
        "compiler_log_diagnostics",
        lambda _build, *, project_root: [
            {"path": TARGET, "message": "cannot find symbol"}
        ],
    )

    receipt = target_compile.run_generation_target_compile(
        tmp_path,
        target_path=TARGET,
    )

    assert receipt["status"] == "FAIL"
    assert len(receipt["diagnostics"]) == 1


def test_generation_target_compile_defers_unowned_build_failure(
    tmp_path,
    monkeypatch,
) -> None:
    _install_runner(
        monkeypatch,
        {
            "status": "FAIL",
            "commands": [{"name": "build", "exit_code": 1, "timed_out": False}],
        },
    )
    monkeypatch.setattr(
        target_compile,
        "compiler_log_diagnostics",
        lambda _build, *, project_root: [
            {
                "path": "src/main/java/demo/Other.java",
                "message": "cannot find symbol",
            }
        ],
    )

    receipt = target_compile.run_generation_target_compile(
        tmp_path,
        target_path=TARGET,
    )

    assert receipt["status"] == "DEFERRED"
    assert receipt["diagnostics"] == []


def test_generation_target_compile_reports_infrastructure_unavailable(
    tmp_path,
    monkeypatch,
) -> None:
    class _BrokenRunner:
        def compile_java(self, project_root, *, client=False):
            raise OSError("compiler unavailable")

    monkeypatch.setattr(
        target_compile,
        "GradleRunner",
        lambda _cache: _BrokenRunner(),
    )
    monkeypatch.setattr(
        target_compile,
        "compiler_log_diagnostics",
        lambda _build, *, project_root: [],
    )

    receipt = target_compile.run_generation_target_compile(
        tmp_path,
        target_path=TARGET,
    )

    assert receipt["status"] == "UNAVAILABLE"
    assert "compiler unavailable" in receipt["reason"]


def test_generation_target_compile_rejects_non_java_target(tmp_path) -> None:
    try:
        target_compile.run_generation_target_compile(
            tmp_path,
            target_path="src/main/resources/value.json",
        )
    except ValueError as exc:
        assert "Java target" in str(exc)
    else:
        raise AssertionError("non-Java target_compile request must fail")
