"""The actual pre-install Colab source loader must not import the project package."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_notebook_setup_starts_and_stops_standalone_monitor_before_package_install(tmp_path):
    root = Path(__file__).resolve().parents[1]
    # Isolate this from pytest's already-imported package and editable-install
    # search hooks. Execute the notebook's loader and the real setup entrypoint;
    # stop at the installation boundary without calling pip, CUDA or models.
    script = r"""
import importlib.abc
import importlib.util
import os
from pathlib import Path
import sys
import threading

checkout = Path(sys.argv[1])
snapshot = Path(sys.argv[2])
os.environ["MMM_RUNTIME_MEMORY_SNAPSHOT"] = str(snapshot)
os.environ.pop("MMM_COLAB_SETUP_RECEIPT", None)

class NoProjectBeforeInstall(importlib.abc.MetaPathFinder):
    stdlib_only = False

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "minecraft_mod_ai" or fullname.startswith("minecraft_mod_ai."):
            raise AssertionError("unexpected project import before install: " + fullname)
        if self.stdlib_only and fullname.split(".", 1)[0] not in sys.stdlib_module_names:
            raise AssertionError("unexpected non-stdlib bootstrap dependency: " + fullname)

gate = NoProjectBeforeInstall()
sys.meta_path.insert(0, gate)
setup_script = checkout / "tools" / "colab_runtime_setup.py"
spec = importlib.util.spec_from_file_location("_mmm_colab_runtime_setup", setup_script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
gate.stdlib_only = True
module._validate_checkout = lambda **kwargs: None
module.assert_checkout_contains_current_main = lambda *args: "test-commit"

class InstallBoundary(Exception):
    pass

def install_project(*, local_profile):
    assert local_profile
    assert any(t.name == "mmm_colab_memory_watchdog" and t.is_alive()
               for t in threading.enumerate())
    assert not any(n == "minecraft_mod_ai" or n.startswith("minecraft_mod_ai.")
                   for n in sys.modules)
    raise InstallBoundary()

module._install_project = install_project
try:
    module.setup_colab_runtime(repo_dir=checkout, used_commit="test-commit",
                              model_profile="muse", save_to_google_drive=False)
except InstallBoundary:
    pass
else:
    raise AssertionError("did not reach the real dependency-install boundary")
assert not any(t.name == "mmm_colab_memory_watchdog" and t.is_alive()
               for t in threading.enumerate())
print("standalone notebook memory monitor lifecycle passed")
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(root), str(tmp_path / "memory.json")],
        cwd=tmp_path, text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "standalone notebook memory monitor lifecycle passed" in result.stdout
