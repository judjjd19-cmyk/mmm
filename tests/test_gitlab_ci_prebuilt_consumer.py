from __future__ import annotations

import hashlib
import io
import urllib.error
from pathlib import Path

import pytest

from minecraft_mod_ai import gradle_registry_cache as cache


def test_fetch_uses_gitlab_package_registry_and_sha256(monkeypatch, tmp_path):
    body = b"reproducible official gradle distribution"
    sha = hashlib.sha256(body).hexdigest()
    seen = []

    class Response(io.BytesIO):
        pass

    def fake_open(request, timeout):
        seen.append((request.full_url, timeout))
        return Response(body)

    monkeypatch.setattr(cache.urllib.request, "urlopen", fake_open)
    target = tmp_path / "gradle.zip"
    assert cache.fetch_pinned_gradle_distribution("8.10.2", sha, target)
    assert target.read_bytes() == body
    assert "/packages/generic/mmm-gradle-wrapper/" in seen[0][0]


def test_missing_gitlab_package_allows_official_verified_fallback(monkeypatch, tmp_path):
    def missing(*args, **kwargs):
        raise urllib.error.HTTPError("x", 404, "Not found", {}, None)

    monkeypatch.setattr(cache.urllib.request, "urlopen", missing)
    assert cache.fetch_pinned_gradle_distribution(
        "8.10.2", hashlib.sha256(b"x").hexdigest(), tmp_path / "dist.zip"
    ) is False


def test_corrupt_gitlab_package_is_rejected_not_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"bad"))
    dest = tmp_path / "dist.zip"
    with pytest.raises(RuntimeError, match="SHA256 mismatch"):
        cache.fetch_pinned_gradle_distribution(
            "8.10.2", hashlib.sha256(b"good").hexdigest(), dest
        )
    assert not dest.exists()


def test_notebook_defaults_to_ci_cache_without_cuda_compilation():
    import json
    notebook = json.loads((Path(__file__).parents[1] / "M.M.M_Make_Mincraft_Mode_Colab.ipynb").read_text(encoding="utf-8"))
    config = next(c for c in notebook["cells"] if c.get("id") == "configuration")
    text = "".join(config["source"])
    assert "ALLOW_FIRST_NATIVE_BUILD" not in text
    assert "PERSIST_BUILD_CACHE" not in text
    assert "CACHE_DRIVE_DIR" not in text
    setup = next(c for c in notebook["cells"] if c.get("id") == "setup")
    setup_text = "".join(setup["source"])
    assert 'os.environ["MMM_LLAMA_ALLOW_SOURCE_BUILD"] = "0"' in setup_text
    assert "restore_gradle_archives" not in setup_text
