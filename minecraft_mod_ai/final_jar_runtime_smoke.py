"""Real, disposable packaged-JAR server smoke evidence.

This runs the actual built binary with the approved Fabric Loader and API,
not a Gradle dev source set. Startup and a real server command response do
not prove user-facing gameplay, Mineflayer transitions or client UI. The
existing acceptance gates remain authoritative for those observations.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit


def _sha256(path):
    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _version(value):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+\-]{0,127}", value):
        raise ValueError("FINAL_JAR_RUNTIME_VERSION_INVALID")
    return value


def _get(url, *, maximum):
    import httpx
    if urlsplit(url).hostname not in {"meta.fabricmc.net", "maven.fabricmc.net"}:
        raise ValueError("FINAL_JAR_RUNTIME_SOURCE_INVALID")
    # Exact official origin; do not follow arbitrary external redirects.
    with httpx.Client(timeout=httpx.Timeout(90, connect=20), follow_redirects=False) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            result = bytearray()
            for chunk in response.iter_bytes():
                result.extend(chunk)
                if len(result) > maximum:
                    raise ValueError("FINAL_JAR_RUNTIME_DOWNLOAD_TOO_LARGE")
    return bytes(result)


def _jar_metadata(path):
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise ValueError("FINAL_JAR_RUNTIME_ARCHIVE_CORRUPT")
        return json.loads(archive.read("fabric.mod.json"))


def _write_new(path, data):
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError("FINAL_JAR_RUNTIME_DEPENDENCY_CONFLICT")
    else:
        with path.open("xb") as output:
            output.write(data)


def install_locked_fabric_api(platform, mods_dir):
    """Fetch the exact independently packaged dependency and verify its identity."""
    version = _version(platform.fabric_api)
    encoded = quote(version, safe="")
    name = "fabric-api-" + version + ".jar"
    url = ("https://maven.fabricmc.net/net/fabricmc/fabric-api/fabric-api/"
           + encoded + "/fabric-api-" + encoded + ".jar")
    expected = _get(url + ".sha1", maximum=4096).decode("ascii").strip().split()[0]
    if not re.fullmatch(r"[0-9a-fA-F]{40}", expected):
        raise ValueError("FINAL_JAR_RUNTIME_API_CHECKSUM_INVALID")
    path = Path(mods_dir) / name
    data = _get(url, maximum=64 * 1024 * 1024)
    if hashlib.sha1(data).hexdigest() != expected.lower():
        raise ValueError("FINAL_JAR_RUNTIME_API_CHECKSUM_MISMATCH")
    _write_new(path, data)
    metadata = _jar_metadata(path)
    if metadata.get("id") != "fabric-api" or metadata.get("version") != version:
        raise ValueError("FINAL_JAR_RUNTIME_API_IDENTITY_MISMATCH")
    return {"path": str(path), "version": version, "sha256": _sha256(path),
            "maven_sha1": expected.lower(), "source": url}


def provision_locked_launcher(platform, destination):
    if str(platform.loader).lower() != "fabric":
        raise ValueError("FINAL_JAR_RUNTIME_UNSUPPORTED_LOADER")
    game = _version(platform.minecraft_version)
    loader = _version(platform.fabric_loader)
    installers = json.loads(_get("https://meta.fabricmc.net/v2/versions/installer",
                                maximum=1024 * 1024))
    selected = next((row for row in installers if row.get("stable") is True), None)
    if selected is None:
        raise ValueError("FINAL_JAR_RUNTIME_STABLE_INSTALLER_UNAVAILABLE")
    installer = _version(selected["version"])
    url = ("https://meta.fabricmc.net/v2/versions/loader/"
           + quote(game, safe="") + "/" + quote(loader, safe="") + "/"
           + quote(installer, safe="") + "/server/jar")
    destination = Path(destination)
    _write_new(destination, _get(url, maximum=32 * 1024 * 1024))
    with zipfile.ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise ValueError("FINAL_JAR_RUNTIME_LAUNCHER_CORRUPT")
        properties = dict(line.split("=", 1) for line in
                          archive.read("install.properties").decode("utf-8").splitlines()
                          if "=" in line and not line.lstrip().startswith("#"))
        if properties.get("game-version") != game or properties.get("fabric-loader-version") != loader:
            raise ValueError("FINAL_JAR_RUNTIME_LAUNCHER_TARGET_MISMATCH")
    return {"path": str(destination), "minecraft": game, "loader": loader,
            "installer": installer, "sha256": _sha256(destination), "source": url}


def verify_final_jar_server(*, jar_path, expected_sha256, platform, mod_id,
                            run_root, profile_path, eula_accepted):
    from .runtime_manager import MinecraftRuntimeManager
    receipt = {"schema_version": "mmm/final-jar-server-smoke-v1",
               "status": "FAIL", "artifact_sha256": expected_sha256,
               "minecraft_version": str(platform.minecraft_version),
               "mod_id": mod_id, "gameplay_verified": False,
               "client_verified": False, "runtime_scope": "server_start_and_command_response"}
    manager = None
    try:
        if eula_accepted is not True:
            raise ValueError("FINAL_JAR_RUNTIME_EULA_REQUIRED")
        jar = Path(jar_path)
        if _sha256(jar) != expected_sha256 or _jar_metadata(jar).get("id") != mod_id:
            raise ValueError("FINAL_JAR_RUNTIME_ARTIFACT_IDENTITY_MISMATCH")
        with tempfile.TemporaryDirectory(prefix="final-jar-smoke-", dir=run_root) as work:
            launcher = provision_locked_launcher(platform, Path(work) / "launcher.jar")
            receipt["launcher"] = launcher
            manager = MinecraftRuntimeManager(work, config_path=profile_path)
            prepared = manager.prepare_instance(
                "packaged-jar-check", mod_jar=jar, server_launcher=launcher["path"],
                eula_accepted=True, expected_mod_sha256=expected_sha256,
            )
            receipt["installed_mod_sha256"] = prepared["installed_mod_sha256"]
            instance = Path(prepared["instance_root"])
            receipt["fabric_api"] = install_locked_fabric_api(platform, instance / "mods")
            # Never expose a temporary offline-mode server to the network.
            properties = instance / "server.properties"
            with properties.open("a", encoding="utf-8") as handle:
                handle.write("server-ip=127.0.0.1\nserver-port=0\n")
            try:
                started = manager.start_server(timeout_seconds=360)
                receipt["startup"] = started
                if started.get("server_running") is not True:
                    raise ValueError("FINAL_JAR_RUNTIME_SERVER_NOT_RUNNING")
                before = started.get("server_log_lines", 0)
                sent = manager.send_server_command("list")
                if sent.get("status") != "sent":
                    raise ValueError("FINAL_JAR_RUNTIME_COMMAND_NOT_SENT")
                deadline = time.monotonic() + 20
                response = None
                while time.monotonic() < deadline:
                    status = manager.status()
                    if not status.get("server_running"):
                        raise ValueError("FINAL_JAR_RUNTIME_SERVER_EXITED")
                    if status["server_log_lines"] > before:
                        logs = manager.tail_logs(120)["server"]
                        response = next((line for line in reversed(logs)
                            if re.search(r"There are \d+ of a max of \d+ players online", line)), None)
                        if response:
                            break
                    time.sleep(0.25)
                if not response:
                    raise ValueError("FINAL_JAR_RUNTIME_COMMAND_RESPONSE_MISSING")
                if (_sha256(jar) != expected_sha256
                        or _sha256(prepared["mod_jar"]) != expected_sha256):
                    raise ValueError("FINAL_JAR_RUNTIME_ARTIFACT_DRIFT")
                receipt["command"] = {"input": "list", "observed_response": response}
                receipt["status"] = "PASS"
            finally:
                receipt["server_log"] = manager.tail_logs(1000)["server"]
                receipt["cleanup"] = manager.cleanup()
                manager = None
    except Exception as exc:
        receipt["status"] = "FAIL"
        receipt["error_type"] = type(exc).__name__
        receipt["error"] = str(exc)
        if manager is not None:
            receipt["server_log"] = manager.tail_logs(1000)["server"]
            try:
                receipt["cleanup"] = manager.cleanup()
            except Exception as cleanup_error:
                receipt["cleanup_error"] = str(cleanup_error)
    return receipt
