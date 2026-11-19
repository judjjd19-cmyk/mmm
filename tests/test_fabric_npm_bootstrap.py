import json
import sys
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import fabric_official_template_provider as provider


def test_cached_official_cli_runs_with_compatible_node_without_reinstall(monkeypatch, tmp_path):
    node = tmp_path / "node"
    cache = tmp_path / "cache"
    package = cache / "fabric-cli" / "node_modules" / "@fabricmc" / "cli"
    package.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"version": "0.1.482"}))
    (package / "bundled.mjs").write_text("console.log('cached official CLI')")
    monkeypatch.setattr(provider, "_ensure_node", lambda _cache: node)
    monkeypatch.setattr(provider, "_runtime_version", lambda _: "v22.23.3")

    command, receipt = provider._ensure_fabric_cli(cache)

    assert command == [str(node), str(package / "bundled.mjs")]
    assert receipt["package"] == "@fabricmc/cli"
    assert receipt["version"] == "0.1.482"
    assert int(receipt["node"].lstrip("v").split(".")[0]) >= 22


def test_npm_cli_failure_reports_before_scaffold_processing(monkeypatch, tmp_path):
    script = tmp_path / "cli.py"
    script.write_text("import sys; print('official CLI unavailable', file=sys.stderr); sys.exit(3)")
    monkeypatch.setattr(provider, "_ensure_fabric_cli", lambda _cache: (
        [sys.executable, str(script)], {"package": "@fabricmc/cli", "version": "0.1.482", "node": "v22"},
    ))
    with pytest.raises(provider.FabricTemplateProviderError, match="official CLI unavailable"):
        provider.bootstrap_fabric_project(
            project_root=tmp_path / "project",
            spec=SimpleNamespace(mod_id="demo", mod_name="Demo", package_name="demo"),
            adapter=SimpleNamespace(minecraft_version="26.2"),
            cache_root=tmp_path / "cache",
        )
    assert not (tmp_path / "project").exists()


def test_cli_timeout_has_provider_error_and_no_unbounded_process(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setattr(provider, "_ensure_fabric_cli", lambda _cache: (
        ["node", "fabric.mjs"], {},
    ))

    def timed_out(command, **kwargs):
        assert kwargs["timeout"] == 240
        assert kwargs["stdin"] is subprocess.DEVNULL
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(provider.subprocess, "run", timed_out)
    with pytest.raises(provider.FabricTemplateProviderError, match="timed out"):
        provider.bootstrap_fabric_project(
            project_root=tmp_path / "project",
            spec=SimpleNamespace(mod_id="demo", mod_name="Demo", package_name="demo"),
            adapter=SimpleNamespace(minecraft_version="26.2"), cache_root=tmp_path / "cache",
        )



def test_windows_shim_is_not_parsed_by_node_when_real_npm_cli_exists(monkeypatch, tmp_path):
    import subprocess
    node_dir = tmp_path / "node-dir"
    node_dir.mkdir()
    node = node_dir / "node.exe"
    node.write_text("fake executable")
    # Reproduce Windows PATH with extensionless npm POSIX shell wrapper.
    (node_dir / "npm").write_text("#!/bin/sh\nexec node script.js\n")
    js = node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js"
    js.parent.mkdir(parents=True)
    js.write_text("console.log('real npm bootstrap')")
    cache = tmp_path / "cache"
    calls = []

    def capture(command, **kwargs):
        calls.append(list(command))
        prefix = cache / "fabric-cli" / "node_modules" / "@fabricmc" / "cli"
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / "package.json").write_text(
            json.dumps({"version": provider._FABRIC_CLI_VERSION}))
        (prefix / "bundled.mjs").write_text("console.log('fabric')")
        return SimpleNamespace(returncode=0, stdout="installed")

    monkeypatch.setattr(provider, "_ensure_node", lambda _: node)
    monkeypatch.setattr(provider, "_runtime_version", lambda _: "v22.23.3")
    monkeypatch.setattr(provider.subprocess, "run", capture)
    command, _receipt = provider._ensure_fabric_cli(cache)
    assert calls and calls[0][:2] == [str(node), str(js)]
    assert "install" in calls[0]
    assert "npm" not in calls[0][:2]  # never 'node npm' shell script
    assert command[1].endswith("bundled.mjs")


def test_npm_bootstrap_prefers_real_js_cli_across_different_path_entries(monkeypatch, tmp_path):
    node_dir = tmp_path / "shim"
    node_dir.mkdir()
    node = node_dir / "node.exe"
    node.write_text("fake node")
    (node_dir / "npm").write_text("#!/bin/sh\nexit 1\n")
    install = tmp_path / "installed-node"
    js = install / "node_modules" / "npm" / "bin" / "npm-cli.js"
    js.parent.mkdir(parents=True)
    js.write_text("console.log('installed')")
    monkeypatch.setenv("PATH", str(node_dir) + provider.os.pathsep + str(install))
    assert provider._official_npm_command(node) == [str(node), str(js)]
