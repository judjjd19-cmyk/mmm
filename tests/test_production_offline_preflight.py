"""The pre-inference gate must run real pytest, not accept a green mock receipt."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tools.production_offline_preflight import run_offline_production_preflight


def _fixture_repo(tmp_path, code="def test_real():\n    assert 1 + 1 == 2\n"):
    for folder in ("minecraft_mod_ai", "tools", "tests"):
        (tmp_path / folder).mkdir(exist_ok=True)
    # The real project's implicit -q used to combine with the launcher -q,
    # producing -qq, which suppresses the text-based passing-test summary.
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-q"\n', encoding="utf-8",
    )
    (tmp_path / "minecraft_mod_ai" / "engine.py").write_text(
        "def engine():\n    return 42\n", encoding="utf-8",
    )
    (tmp_path / "tests" / "test_real.py").write_text(code, encoding="utf-8")
    return tmp_path


def test_runs_real_pytest_and_passes_only_after_success(tmp_path, capsys):
    root = _fixture_repo(tmp_path)
    run_offline_production_preflight(
        root, test_paths=("tests/test_real.py",), timeout_seconds=30,
    )
    assert "status=PASS" in capsys.readouterr().out


def test_cannot_skip_a_missing_test_module(tmp_path):
    root = _fixture_repo(tmp_path)
    with pytest.raises(RuntimeError, match="TEST_FILES_MISSING"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_missing.py",),
        )


def test_module_syntax_error_blocks_before_any_model_call(tmp_path):
    root = _fixture_repo(tmp_path)
    (root / "minecraft_mod_ai" / "bad.py").write_text(
        "def broken(:\n", encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="SYNTAX_FAILED"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",),
        )


def test_failing_real_pytest_blocks_generation(tmp_path):
    root = _fixture_repo(tmp_path, "def test_real():\n    assert False\n")
    with pytest.raises(RuntimeError, match="OFFLINE_TESTS_FAILED"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",), timeout_seconds=30,
        )


def test_model_is_never_used_to_mark_tests_as_passed(tmp_path):
    root = _fixture_repo(tmp_path, "def test_real():\n    raise RuntimeError('crash')\n")
    with pytest.raises(RuntimeError, match="OFFLINE_TESTS_FAILED"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",), timeout_seconds=30,
        )


def test_hung_test_cannot_hold_colab_setup_indefinitely(tmp_path):
    root = _fixture_repo(tmp_path, "import time\ndef test_real():\n    time.sleep(10)\n")
    with pytest.raises(RuntimeError, match="TIMED_OUT"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",), timeout_seconds=1,
        )


def test_all_skipped_pytests_are_not_reported_as_verified(tmp_path):
    root = _fixture_repo(tmp_path, "import pytest\n@pytest.mark.skip(reason='no execution')\ndef test_real():\n    assert True\n")
    with pytest.raises(RuntimeError, match="OFFLINE_TESTS_NO_PASS"):
        run_offline_production_preflight(root, test_paths=("tests/test_real.py",), timeout_seconds=30)


def test_zero_exit_without_junit_does_not_certify(tmp_path, monkeypatch):
    root = _fixture_repo(tmp_path)
    monkeypatch.setattr(
        "tools.production_offline_preflight.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, ".", ""),
    )
    with pytest.raises(RuntimeError, match="JUNIT_MISSING"):
        run_offline_production_preflight(root, test_paths=("tests/test_real.py",))


def test_zero_exit_with_failing_junit_does_not_certify(tmp_path, monkeypatch):
    root = _fixture_repo(tmp_path)

    def fake_run(command, **kwargs):
        Path(command[command.index("--junitxml") + 1]).write_text(
            '<testsuites><testsuite tests="1" failures="1">'
            '<testcase name="bad"><failure message="failed"/></testcase>'
            '</testsuite></testsuites>', encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, ".", "")

    monkeypatch.setattr("tools.production_offline_preflight.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="JUNIT_INCONSISTENT"):
        run_offline_production_preflight(root, test_paths=("tests/test_real.py",))


def test_zero_exit_with_malformed_junit_does_not_certify(tmp_path, monkeypatch):
    root = _fixture_repo(tmp_path)

    def fake_run(command, **kwargs):
        Path(command[command.index("--junitxml") + 1]).write_text(
            "<testsuite>", encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, ".", "")

    monkeypatch.setattr("tools.production_offline_preflight.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="JUNIT_INVALID"):
        run_offline_production_preflight(root, test_paths=("tests/test_real.py",))



def test_preflight_failure_preserves_each_junit_error_not_only_last_trace(tmp_path):
    root = _fixture_repo(tmp_path, (
        "def test_first():\n    assert 0 == 1\n"
        "def test_second():\n    raise RuntimeError('other failure')\n"
    ))
    with pytest.raises(RuntimeError, match="PRODUCTION_OFFLINE_TESTS_FAILED") as failure:
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",), timeout_seconds=30,
        )
    report = str(failure.value)
    assert "FAILURE_CASES=2" in report
    assert "test_first" in report and "test_second" in report
    assert "AssertionError" in report and "RuntimeError" in report


def test_syntax_failure_reports_all_files_and_locations(tmp_path):
    root = _fixture_repo(tmp_path)
    (root / "minecraft_mod_ai" / "bad.py").write_text(
        "from .source_runtime_values import f        state['x'] = f()\n",
        encoding="utf-8",
    )
    (root / "tools" / "also_bad.py").write_text(
        "def broken(:\n", encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="PRODUCTION_OFFLINE_SYNTAX_FAILED") as failure:
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",),
        )
    message = str(failure.value)
    assert "minecraft_mod_ai/bad.py:1:" in message
    assert "tools/also_bad.py:1:" in message
    assert "from .source_runtime_values import f" in message


def test_syntax_preflight_does_not_depend_on_stale_pyc(tmp_path):
    from tools.production_offline_preflight import _validate_repository_python_syntax
    root = _fixture_repo(tmp_path)
    source = root / "minecraft_mod_ai" / "engine.py"
    import py_compile

    py_compile.compile(str(source), doraise=True)
    source.write_text("class Corrupt(\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="minecraft_mod_ai/engine.py:1:"):
        _validate_repository_python_syntax(root)


def test_subprocess_pytest_output_uses_utf8_even_on_windows_locale(tmp_path, monkeypatch):
    root = _fixture_repo(tmp_path)

    def fake_run(command, **kwargs):
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        Path(command[command.index("--junitxml") + 1]).write_text(
            '<testsuites><testsuite tests="1"><testcase name="actual"/></testsuite></testsuites>',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, "검증 완료", "")

    monkeypatch.setattr("tools.production_offline_preflight.subprocess.run", fake_run)
    run_offline_production_preflight(root, test_paths=("tests/test_real.py",))


def test_mandatory_preflight_covers_all_modules_across_batches(tmp_path, capsys):
    root = _fixture_repo(tmp_path)
    paths = []
    for index in range(25):
        item = root / "tests" / f"test_batch_{index:02d}.py"
        item.write_text(
            f"def test_case_{index:02d}():\n    assert True\n",
            encoding="utf-8",
        )
        paths.append(item.relative_to(root).as_posix())
    run_offline_production_preflight(
        root, test_paths=tuple(paths), timeout_seconds=30,
    )
    output = capsys.readouterr().out
    assert "batch_start=1/4 modules=8" in output
    assert "batch_pass=4/4" in output
    assert "test_modules=25 result=25 passed, 0 skipped" in output


def test_last_batch_failure_never_gets_green_receipt(tmp_path, capsys):
    root = _fixture_repo(tmp_path)
    paths = []
    for index in range(23):
        item = root / "tests" / f"test_batch_{index:02d}.py"
        valid = index != 22
        item.write_text(
            f"def test_case_{index:02d}():\n    assert {valid}\n",
            encoding="utf-8",
        )
        paths.append(item.relative_to(root).as_posix())
    with pytest.raises(RuntimeError, match="PRODUCTION_OFFLINE_TESTS_FAILED") as err:
        run_offline_production_preflight(
            root, test_paths=tuple(paths), timeout_seconds=30,
        )
    assert "batch=3/3" in str(err.value)
    assert "test_case_22" in str(err.value)
    assert "batch_pass=2/3" in capsys.readouterr().out


def test_offline_pytest_never_reuses_live_colab_decision_cache(tmp_path, monkeypatch):
    """Mandatory batches must not read/write production semantic decisions."""
    root = _fixture_repo(tmp_path)
    paths = ["tests/test_real.py"]
    for index in range(8):
        path = root / "tests" / f"test_cache_isolation_{index}.py"
        path.write_text(f"def test_case():\n    assert {index} >= 0\n", encoding="utf-8")
        paths.append(path.relative_to(root).as_posix())

    production_cache = tmp_path / "real-production-checkpoints"
    monkeypatch.setenv("MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT", str(production_cache))
    monkeypatch.setenv("MMM_COLAB_SETUP_RECEIPT", "pre-existing-runtime")
    observed = []

    def fake_run(command, **kwargs):
        isolated = Path(kwargs["env"]["MMM_CONSTRUCTION_BEHAVIOR_CACHE_ROOT"])
        assert isolated != production_cache
        assert isolated.is_absolute()
        observed.append(isolated)
        Path(command[command.index("--junitxml") + 1]).write_text(
            '<testsuites><testsuite tests="1"><testcase name="verified"/></testsuite></testsuites>',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, 0, ".", "")

    monkeypatch.setattr("tools.production_offline_preflight.subprocess.run", fake_run)
    run_offline_production_preflight(
        root, test_paths=tuple(paths), timeout_seconds=30,
    )
    assert len(observed) == 2
    assert observed[0] != observed[1]
    assert not production_cache.exists()
    # The temporary JUnit directory also owns and cleans the test caches.
    assert all(not cache.exists() for cache in observed)


def test_independent_batches_all_run_after_a_failure_without_certifying(tmp_path, capsys):
    root = _fixture_repo(tmp_path)
    paths = []
    for index in range(17):
        path = root / "tests" / f"test_independent_{index:02d}.py"
        path.write_text(f"def test_case_{index}():\n    assert {index not in (0, 16)}\n",
                        encoding="utf-8")
        paths.append(path.relative_to(root).as_posix())
    with pytest.raises(RuntimeError, match="PRODUCTION_OFFLINE_TESTS_FAILED") as failure:
        run_offline_production_preflight(
            root, test_paths=tuple(paths), timeout_seconds=30)
    report = str(failure.value)
    assert "batch=1/3" in report and "batch=3/3" in report
    assert "test_case_0" in report and "test_case_16" in report
    assert "failed_batches=2/3" in report
    output = capsys.readouterr().out
    assert "batch_pass=2/3" in output
    assert "status=PASS" not in output
