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


def test_a_partial_skip_is_never_converted_to_green_preflight(tmp_path):
    root = _fixture_repo(
        tmp_path,
        "import pytest\n"
        "def test_real():\n    assert True\n"
        "@pytest.mark.skip(reason='unexecuted contract')\n"
        "def test_never_ran():\n    assert False\n",
    )
    with pytest.raises(RuntimeError, match="TESTS_INCOMPLETE"):
        run_offline_production_preflight(
            root, test_paths=("tests/test_real.py",), timeout_seconds=30,
        )
