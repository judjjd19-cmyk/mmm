"""Do not confuse a packaged artifact's boot with a gameplay PASS."""
import hashlib
import json
import zipfile
from types import SimpleNamespace
from pathlib import Path
import pytest

from minecraft_mod_ai import final_jar_runtime_smoke as smoke
from minecraft_mod_ai import runtime_manager


def _jar(path, mod_id, version="1.0"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("fabric.mod.json", json.dumps({"id": mod_id, "version": version}))


def test_real_runtime_smoke_fails_before_start_on_wrong_jar_hash(tmp_path):
    jar = tmp_path / "mod.jar"
    _jar(jar, "demo")
    result = smoke.verify_final_jar_server(
        jar_path=jar, expected_sha256="sha256:" + "0" * 64,
        platform=SimpleNamespace(minecraft_version="26.2"), mod_id="demo",
        run_root=tmp_path, profile_path="unused", eula_accepted=True)
    assert result["status"] == "FAIL"
    assert result["gameplay_verified"] is False
    assert "ARTIFACT_IDENTITY_MISMATCH" in result["error"]


def test_packaged_jar_smoke_requires_observed_server_response(tmp_path, monkeypatch):
    jar = tmp_path / "mod.jar"
    _jar(jar, "demo")
    sha = smoke._sha256(jar)
    class Runtime:
        def __init__(self, workspace, **kw):
            self.root = Path(workspace) / "test"
            self.logs = []
        def prepare_instance(self, name, *, mod_jar, expected_mod_sha256, **kw):
            assert expected_mod_sha256 == sha
            (self.root / "mods").mkdir(parents=True)
            target = self.root / "mods" / "mod.jar"
            target.write_bytes(Path(mod_jar).read_bytes())
            (self.root / "server.properties").write_text("")
            return {"instance_root": str(self.root), "mod_jar": str(target),
                    "installed_mod_sha256": sha}
        def start_server(self, **kw):
            self.logs.append("Done (1s)! For help, type help")
            return self.status()
        def status(self):
            return {"server_running": True, "server_log_lines": len(self.logs)}
        def send_server_command(self, command):
            assert command == "list"
            self.logs.append("There are 0 of a max of 4 players online:")
            return {"status": "sent"}
        def tail_logs(self, lines):
            return {"server": self.logs[-lines:]}
        def cleanup(self):
            return {"status": "cleaned"}
    monkeypatch.setattr(runtime_manager, "MinecraftRuntimeManager", Runtime)
    monkeypatch.setattr(smoke, "provision_locked_launcher", lambda platform, path: {"path": str(path)})
    monkeypatch.setattr(smoke, "install_locked_fabric_api", lambda *a: {"version": "locked"})
    result = smoke.verify_final_jar_server(
        jar_path=jar, expected_sha256=sha,
        platform=SimpleNamespace(minecraft_version="26.2"), mod_id="demo",
        run_root=tmp_path, profile_path="unused", eula_accepted=True)
    assert result["status"] == "PASS"
    assert result["gameplay_verified"] is False
    assert result["client_verified"] is False
    assert result["artifact_sha256"] == sha
    assert "players online" in result["command"]["observed_response"]


def test_launcher_requires_exact_installed_target(tmp_path, monkeypatch):
    import io
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("install.properties", "game-version=wrong\\nfabric-loader-version=0.19.5")
    def fetch(url, **kw):
        if url.endswith("/installer"):
            return b'[{"stable":true,"version":"1.1.2"}]'
        return out.getvalue()
    monkeypatch.setattr(smoke, "_get", fetch)
    with pytest.raises(ValueError, match="LAUNCHER_TARGET_MISMATCH"):
        smoke.provision_locked_launcher(
            SimpleNamespace(loader="fabric", minecraft_version="26.2", fabric_loader="0.19.5"),
            tmp_path / "launcher.jar")
