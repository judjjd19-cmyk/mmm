from __future__ import annotations

"""Download a pinned Gradle runtime directly from M.M.M's GitLab CI packages.

This is a runtime dependency cache, not a model or user-authored artifact.
The byte stream is accepted only when it matches the source-controlled SHA256.
"""

import hashlib
import os
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

_PACKAGE_BASE = (
    "https://gitlab.com/api/v4/projects/88654908/packages/generic/"
    "mmm-gradle-wrapper/gradle-runtime-cache-v1-immutable"
)
_MAX_BYTES = 260 * 1024 * 1024


def fetch_pinned_gradle_distribution(version: str, sha256: str, dest: Path) -> bool:
    if os.environ.get("MMM_GRADLE_PREBUILT", "1").lower() in {"0", "false", "off", "no"}:
        return False
    if not re.fullmatch(r"[A-Za-z0-9._-]+", version):
        raise ValueError("invalid Gradle version")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("invalid pinned Gradle SHA256")
    url = f"{_PACKAGE_BASE}/gradle-{version}-bin.zip"
    request = urllib.request.Request(
        url, headers={"User-Agent": "M.M.M-Colab-build-cache/1"},
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(request, timeout=60) as response, dest.open("wb") as output:
            received = 0
            digest = hashlib.sha256()
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                received += len(block)
                if received > _MAX_BYTES:
                    raise RuntimeError("GitLab prebuilt Gradle file exceeds size limit")
                digest.update(block)
                output.write(block)
        if digest.hexdigest() != sha256:
            raise RuntimeError("GitLab Gradle cache SHA256 mismatch")
        return True
    except urllib.error.HTTPError as exc:
        dest.unlink(missing_ok=True)
        if exc.code in {401, 403, 404}:
            return False
        raise
    except urllib.error.URLError:
        dest.unlink(missing_ok=True)
        return False
    except Exception:
        dest.unlink(missing_ok=True)
        raise
