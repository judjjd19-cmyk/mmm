from __future__ import annotations

import hashlib
import io
import shutil
import tarfile
import urllib.error
from pathlib import Path

import pytest

from minecraft_mod_ai import java_lsp, jdtls_bootstrap


def test_java_lsp_resolver_lazy_provisions_missing_major(monkeypatch, tmp_path: Path) -> None:
    java21 = tmp_path / "java21"
    java21.mkdir()
    java25 = tmp_path / "java25"
    java25.mkdir()

    monkeypatch.setattr(java_lsp, "_candidate_java_homes", lambda required: [java21])
    monkeypatch.setattr(java_lsp, "_java_major_versions", lambda homes: [21])
    calls: list[int | None] = []

    def provision(required_major: int | None = None) -> Path:
        calls.append(required_major)
        return java25

    monkeypatch.setattr(jdtls_bootstrap, "ensure_project_jdk", provision)

    assert java_lsp._resolve_project_java_home(25) == java25.resolve()
    assert calls == [25]


def test_ensure_project_jdk_sets_shared_project_home(monkeypatch, tmp_path: Path) -> None:
    java25 = tmp_path / "java25"
    (java25 / "bin").mkdir(parents=True)
    java = java25 / "bin" / "java"
    java.write_text("", encoding="utf-8")

    monkeypatch.setattr(jdtls_bootstrap, "_find_matching_jdk", lambda major: None)
    monkeypatch.setattr(jdtls_bootstrap, "_install_project_jdk", lambda major: java25)
    monkeypatch.setattr(jdtls_bootstrap, "_java_major", lambda executable: 25)
    monkeypatch.delenv("MMM_PROJECT_JAVA_HOME", raising=False)

    resolved = jdtls_bootstrap.ensure_project_jdk(25)

    assert resolved == java25.resolve()
    assert jdtls_bootstrap.os.environ["MMM_PROJECT_JAVA_HOME"] == str(java25.resolve())


def test_project_jdk_download_uses_metadata_asset_directly(monkeypatch) -> None:
    checksum = "a" * 64
    metadata = [
        {
            "binary": {
                "package": {
                    "link": "https://example.invalid/direct-release-asset.tar.gz",
                    "checksum": checksum,
                }
            }
        }
    ]
    monkeypatch.setattr(jdtls_bootstrap.sys, "platform", "linux")
    monkeypatch.setattr(jdtls_bootstrap, "_adoptium_architecture", lambda: "x64")
    monkeypatch.setattr(
        jdtls_bootstrap,
        "_read_json",
        lambda url, max_bytes: metadata,
    )

    url, observed_checksum = jdtls_bootstrap._project_jdk_package(25)

    assert url == "https://example.invalid/direct-release-asset.tar.gz"
    assert observed_checksum == checksum
    assert jdtls_bootstrap._project_jdk_binary_endpoint(25) == (
        "https://api.adoptium.net/v3/binary/latest/25/ga/linux/x64/"
        "jdk/hotspot/normal/eclipse"
    )


def _fake_project_jdk_archive(path: Path) -> str:
    with tarfile.open(path, mode="w:gz") as archive:
        for name in ("jdk-25/bin/java", "jdk-25/bin/javac"):
            content = b"#!/bin/sh\\nexit 0\\n"
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_project_jdk_installer_falls_back_after_direct_source_504(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "jdk.tar.gz"
    digest = _fake_project_jdk_archive(source)
    monkeypatch.setattr(jdtls_bootstrap.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(jdtls_bootstrap, "_find_matching_jdk", lambda _: None)
    monkeypatch.setattr(jdtls_bootstrap, "_project_jdk_package", lambda _: ("https://release.test/jdk.tar.gz", digest))
    monkeypatch.setattr(jdtls_bootstrap, "_project_jdk_binary_endpoint", lambda _: "https://api.test/jdk")
    monkeypatch.setattr(jdtls_bootstrap, "_java_major", lambda _: 25)
    calls: list[str] = []

    def download(url: str, destination: Path, *, max_bytes: int) -> None:
        calls.append(url)
        if url.startswith("https://release.test/"):
            raise urllib.error.HTTPError(url, 504, "Gateway Time-out", {}, None)
        shutil.copyfile(source, destination)

    monkeypatch.setattr(jdtls_bootstrap, "_download", download)
    home = jdtls_bootstrap._install_project_jdk(25)
    assert home == (tmp_path / ".jdks" / "mmm-temurin-25").resolve()
    assert (home / "bin" / "java").is_file()
    assert (home / "bin" / "javac").is_file()
    assert calls == ["https://release.test/jdk.tar.gz", "https://api.test/jdk"]


def test_project_jdk_installer_rejects_wrong_checksum_without_fallback(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "jdk.tar.gz"
    _fake_project_jdk_archive(source)
    monkeypatch.setattr(jdtls_bootstrap.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(jdtls_bootstrap, "_find_matching_jdk", lambda _: None)
    monkeypatch.setattr(jdtls_bootstrap, "_project_jdk_package", lambda _: ("https://release.test/jdk.tar.gz", "0" * 64))
    monkeypatch.setattr(jdtls_bootstrap, "_project_jdk_binary_endpoint", lambda _: "https://api.test/jdk")
    calls: list[str] = []

    def download(url: str, destination: Path, *, max_bytes: int) -> None:
        calls.append(url)
        shutil.copyfile(source, destination)

    monkeypatch.setattr(jdtls_bootstrap, "_download", download)
    with pytest.raises(jdtls_bootstrap.JDTLSBootstrapError, match="checksum mismatch"):
        jdtls_bootstrap._install_project_jdk(25)
    assert calls == ["https://release.test/jdk.tar.gz"]
    assert not (tmp_path / ".jdks" / "mmm-temurin-25").exists()


def test_download_retries_transient_gateway_error_and_clears_partial(monkeypatch, tmp_path: Path) -> None:
    destination = tmp_path / "archive.tar.gz"
    calls = 0

    def urlopen(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            destination.write_bytes(b"truncated")
            raise urllib.error.HTTPError(request.full_url, 504, "Gateway Time-out", {}, None)
        return io.BytesIO(b"verified-content")

    monkeypatch.setattr(jdtls_bootstrap.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(jdtls_bootstrap.time, "sleep", lambda _: None)
    jdtls_bootstrap._download("https://example.test/archive", destination, max_bytes=1000)
    assert calls == 2
    assert destination.read_bytes() == b"verified-content"


def test_jdk_metadata_retries_transient_504(monkeypatch) -> None:
    calls = 0
    def urlopen(request, timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.HTTPError(request.full_url, 504, "Gateway Time-out", {}, None)
        return io.BytesIO(b'{"ok":true}')
    monkeypatch.setattr(jdtls_bootstrap.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(jdtls_bootstrap.time, "sleep", lambda _: None)
    assert jdtls_bootstrap._read_json("https://api.test/metadata", max_bytes=1024) == {"ok": True}
    assert calls == 2
