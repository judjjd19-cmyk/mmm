from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools import colab_runtime_setup as setup


def _isolated_install(monkeypatch, tmp_path: Path) -> Path:
    receipt = tmp_path / "project-install-receipt.json"
    monkeypatch.setattr(setup, "_project_install_receipt_path", lambda: receipt)
    monkeypatch.setattr(setup, "_project_install_fingerprint", lambda _target: "fingerprint")
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/timeout" if name == "timeout" else None)
    return receipt


def test_project_install_deadline_is_a_whole_process_timeout(monkeypatch, tmp_path):
    receipt = _isolated_install(monkeypatch, tmp_path)
    commands = []

    def fail_with_deadline(command, *, cwd=None):
        del cwd
        commands.append(list(command))
        raise subprocess.CalledProcessError(124, command)

    monkeypatch.setattr(setup, "_run_logged", fail_with_deadline)
    with pytest.raises(RuntimeError, match="COLAB_PIP_INSTALL_DEADLINE_EXCEEDED"):
        setup._install_project(local_profile=True)

    assert len(commands) == 1
    command = commands[0]
    assert command[:4] == [
        "/usr/bin/timeout", "--signal=TERM", "--kill-after=10s",
        f"{setup._PROJECT_PIP_INSTALL_DEADLINE_SECONDS}s",
    ]
    assert command[4:7] == [setup.sys.executable, "-m", "pip"]
    assert command[command.index("--timeout") + 1] == "25"
    assert command[command.index("--retries") + 1] == "2"
    assert "--constraint" in command
    runtime_constraints = Path(command[command.index("--constraint") + 1])
    assert runtime_constraints.name == "colab_pip_constraints.txt"
    assert runtime_constraints.is_file()
    assert "-e" in command
    assert setup.LOCAL_PROJECT_INSTALL_TARGET == command[-1]
    assert not receipt.exists()


def test_project_install_resolver_conflict_fails_without_full_install_retry(
    monkeypatch, tmp_path
):
    receipt = _isolated_install(monkeypatch, tmp_path)
    calls = []

    def fail_with_conflict(command, *, cwd=None):
        del cwd
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(setup, "_run_logged", fail_with_conflict)
    with pytest.raises(RuntimeError, match="COLAB_PIP_INSTALL_FAILED"):
        setup._install_project(local_profile=True)
    assert len(calls) == 1
    assert not receipt.exists()


def test_project_install_fails_closed_if_deadline_unavailable(monkeypatch, tmp_path):
    receipt = _isolated_install(monkeypatch, tmp_path)
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        setup, "_run_logged",
        lambda command, **kwargs: pytest.fail("unbounded pip must never start"),
    )
    with pytest.raises(RuntimeError, match="COLAB_PIP_DEADLINE_UNAVAILABLE"):
        setup._install_project(local_profile=True)
    assert not receipt.exists()


def test_colab_core_stack_constraints_do_not_require_retired_image_backend():
    constraints = (
        Path(setup.__file__).with_name("colab_pip_constraints.txt")
        .read_text(encoding="utf-8")
    )
    values = {
        line.split("==", 1)[0]: line.split("==", 1)[1]
        for line in constraints.splitlines()
        if line and not line.startswith("#") and "==" in line
    }
    for package in (
        "accelerate",
        "bitsandbytes", "gradio", "gradio-client",
        "huggingface-hub", "sentence-transformers", "transformers",
    ):
        assert package in values
    assert "numpy" not in values
    assert "numba" not in values
    assert "llvmlite" not in values
    assert setup._PROJECT_PIP_INSTALL_DEADLINE_SECONDS == 240
    assert ",image" not in setup.LOCAL_PROJECT_INSTALL_TARGET
    assert ",image" not in setup.REMOTE_PROJECT_INSTALL_TARGET
    source = Path(setup.__file__).read_text(encoding="utf-8")
    assert "def _core_stack_preflight" in source
    assert 'from diffusers import Flux2KleinPipeline' not in source
    assert 'version("rembg")' not in source


def test_python313_core_stack_smoke_preflight(monkeypatch):
    class Completed:
        returncode = 0
        stdout = "M.M.M core production imports=OK\n"

    invoked = []
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **kw: (
        invoked.append((a, kw)) or Completed()
    ))
    healthy, detail = setup._core_stack_preflight()
    assert healthy and "core production imports=OK" in detail
    assert invoked[0][1]["timeout"] == 45
    assert "rembg" not in invoked[0][0][0][-1]
    assert "diffusers" not in invoked[0][0][0][-1]


def test_colab_preserves_numpy_24_wheel_and_selects_supported_numba(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "_installed_version", lambda dist: "2.4.6" if dist == "numpy" else None)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert setup._native_numpy_constraints() == (
        "numpy==2.4.6", "numba==0.68.1", "llvmlite==0.50.0"
    )
    constraints = setup._runtime_pip_constraints()
    content = constraints.read_text(encoding="utf-8")
    assert content.count("numpy==") == 1
    assert content.count("numba==") == 1
    assert content.count("llvmlite==") == 1
    assert "numpy==2.1.3" not in content
    assert "numpy==2.4.6" in content


def test_colab_preserves_numpy_21_on_original_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "_installed_version", lambda dist: "2.1.3" if dist == "numpy" else None)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert setup._native_numpy_constraints() == (
        "numpy==2.1.3", "numba==0.61.2", "llvmlite==0.44.0"
    )


def test_incompatible_numpy_fails_before_install(monkeypatch):
    monkeypatch.setattr(setup, "_installed_version", lambda dist: "2.6.0" if dist == "numpy" else None)
    with pytest.raises(RuntimeError, match="COLAB_UNSUPPORTED_NUMPY_BASELINE"):
        setup._native_numpy_constraints()


def test_live_numpy_mismatch_skips_pip_and_requires_one_restart(monkeypatch, tmp_path):
    from types import SimpleNamespace
    _isolated_install(monkeypatch, tmp_path)
    monkeypatch.setitem(setup.sys.modules, "numpy", SimpleNamespace(__version__="2.4.6"))
    monkeypatch.setattr(
        setup, "_installed_version",
        lambda dist: {"numpy": "2.1.3", "mmm-make-mincraft-mode": "0.8.0"}.get(dist),
    )
    monkeypatch.setattr(
        setup, "_run_logged", lambda *args, **kwargs: pytest.fail("pip must not start"),
    )
    with pytest.raises(RuntimeError, match="COLAB_NATIVE_EXTENSION_MISMATCH"):
        setup._install_project(local_profile=True)


def test_successful_install_records_receipt_even_if_restart_needed(monkeypatch, tmp_path):
    from types import SimpleNamespace
    receipt = _isolated_install(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setitem(setup.sys.modules, "numpy", SimpleNamespace(__version__="2.4.6"))
    monkeypatch.setitem(setup.sys.modules, "numba", SimpleNamespace(__version__="0.64.0"))
    distributions = {
        "numpy": "2.4.6", "numba": "0.64.0", "llvmlite": "0.46.0",
        "mmm-make-mincraft-mode": "0.8.0",
    }
    original_version = setup._installed_version
    monkeypatch.setattr(
        setup, "_installed_version",
        lambda dist: distributions.get(dist) or original_version(dist),
    )
    monkeypatch.setattr(setup, "_core_stack_preflight", lambda: (True, "OK"))
    calls = []

    def install(command, **kwargs):
        calls.append(command)
        distributions["numba"] = "0.68.1"
        distributions["llvmlite"] = "0.50.0"

    monkeypatch.setattr(setup, "_run_logged", install)
    with pytest.raises(RuntimeError, match="Colab binary dependency changes"):
        setup._install_project(local_profile=True)
    assert len(calls) == 1
    assert receipt.is_file()
    assert "fingerprint" in receipt.read_text(encoding="utf-8")

    # Simulate the one necessary kernel restart: the loaded ABI now matches.
    monkeypatch.setitem(setup.sys.modules, "numba", SimpleNamespace(__version__="0.68.1"))
    setup._install_project(local_profile=True)
    assert len(calls) == 1  # valid receipt eliminates redundant pip install


def test_colab_dependency_matrix_accepts_pillow_13_and_compatible_gradio():
    import tomllib

    from packaging.requirements import Requirement
    from packaging.version import Version

    root = Path(setup.__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]
    for group in ("local-model", "dev"):
        pillow = next(
            Requirement(value) for value in extras[group]
            if Requirement(value).name.lower() == "pillow"
        )
        assert Version("13.0.0") in pillow.specifier
        assert Version("12.3.0") in pillow.specifier
        assert Version("14.0.0") not in pillow.specifier
    gradio = Requirement(extras["ui"][0])
    assert Version("6.33.0") in gradio.specifier
    assert Version("6.29.0") not in gradio.specifier
    pins = {
        line.split("==", 1)[0]: line.split("==", 1)[1]
        for line in (root / "tools" / "colab_pip_constraints.txt").read_text().splitlines()
        if line and not line.startswith("#") and "==" in line
    }
    assert pins["gradio"] == "6.33.0"
    assert pins["gradio-client"] == "2.7.2"


def test_colab_preserves_loaded_pillow_13_without_restart(monkeypatch, tmp_path):
    from types import SimpleNamespace

    receipt = _isolated_install(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setitem(setup.sys.modules, "PIL", SimpleNamespace(__version__="13.0.0"))
    distributions = {"Pillow": "13.0.0", "numpy": "2.4.6"}
    # Isolate metadata from the test runner's other imported native packages.
    original_version = setup._installed_version
    monkeypatch.setattr(
        setup, "_installed_version",
        lambda dist: distributions.get(dist) or original_version(dist),
    )
    monkeypatch.setitem(setup.sys.modules, "numpy", SimpleNamespace(__version__="2.4.6"))
    monkeypatch.setattr(setup, "_core_stack_preflight", lambda: (True, "OK"))
    calls = []

    def install(command, **kwargs):
        calls.append(command)
        distributions["mmm-make-mincraft-mode"] = "0.8.0"

    monkeypatch.setattr(setup, "_run_logged", install)
    setup._install_project(local_profile=True)
    assert len(calls) == 1
    assert receipt.is_file()
    assert distributions["Pillow"] == "13.0.0"
    setup._install_project(local_profile=True)
    assert len(calls) == 1


def test_core_preflight_probes_pillow_native_png(monkeypatch):
    class Completed:
        returncode = 0
        stdout = "M.M.M core production imports=OK"

    def run(command, **kwargs):
        code = command[-1]
        assert "from PIL import Image" in code
        assert "Image.new('RGBA'" in code
        assert "image.load()" in code
        assert "image.getpixel" in code
        compile(code, "<core-preflight>", "exec")
        return Completed()

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup._core_stack_preflight()[0]
