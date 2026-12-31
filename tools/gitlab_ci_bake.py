from __future__ import annotations

"""Manual GitLab CI publisher for pinned M.M.M build dependencies."""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GITLAB_ID = "88654908"


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def pinned_assignments(path: Path, names: set[str]) -> dict[str, object]:
    module = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, object] = {}
    for node in module.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in names:
                    out[target.id] = ast.literal_eval(node.value)
    if set(out) != names:
        raise RuntimeError("missing pinned constants: " + str(names - set(out)))
    return out


def endpoint(package: str, version: str, filename: str) -> str:
    if not all(re.fullmatch(r"[A-Za-z0-9_.-]+", p) for p in (package, version, filename)):
        raise ValueError("invalid package component")
    api = os.environ.get("CI_API_V4_URL", "https://gitlab.com/api/v4")
    return f"{api}/projects/{GITLAB_ID}/packages/generic/{package}/{version}/{filename}"


def token() -> str:
    value = os.environ.get("CI_JOB_TOKEN", "")
    if not value or os.environ.get("CI_PROJECT_ID") != GITLAB_ID:
        raise RuntimeError("requires current project's CI_JOB_TOKEN")
    return value


def published_digest(package: str, version: str, filename: str) -> str | None:
    req = urllib.request.Request(
        endpoint(package, version, filename + ".sha256"),
        headers={"JOB-TOKEN": token()},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            chunks = response.read(256).decode("ascii").strip().split()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if len(chunks) != 1 or not re.fullmatch(r"[0-9a-f]{64}", chunks[0]):
        raise RuntimeError("corrupt published receipt: " + filename)
    return chunks[0]


def publish(package: str, version: str, file: Path) -> None:
    expected = digest(file)
    existing = published_digest(package, version, file.name)
    if existing == expected:
        print("already baked:", file.name, flush=True)
        return
    if existing:
        raise RuntimeError("immutable package collision: " + file.name)
    token_value = token()
    def upload(source: Path) -> None:
        subprocess.run(
            ["curl", "--fail", "--show-error", "--silent", "--retry", "2",
             "--header", "JOB-TOKEN: " + token_value, "--upload-file", str(source),
             endpoint(package, version, source.name)], check=True,
        )
    upload(file)
    with tempfile.TemporaryDirectory() as temporary:
        sidecar = Path(temporary) / (file.name + ".sha256")
        sidecar.write_text(expected + "\n", encoding="ascii")
        upload(sidecar)
    if published_digest(package, version, file.name) != expected:
        raise RuntimeError("published receipt verification failed")
    print("published:", file.name, flush=True)


def download(url: str, target: Path, sha: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise RuntimeError("untrusted pinned digest")
    temp = target.with_name(target.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "M.M.M-CI-build/1"})
    with urllib.request.urlopen(request, timeout=120) as response, temp.open("wb") as out:
        shutil.copyfileobj(response, out, 1024 * 1024)
    if digest(temp) != sha:
        temp.unlink(missing_ok=True)
        raise RuntimeError("official dependency SHA mismatch: " + url)
    os.replace(temp, target)


def bake_gradle() -> None:
    pins = pinned_assignments(
        ROOT / "minecraft_mod_ai/verified_scaffold_registry.py",
        {"GRADLE_DISTRIBUTION_SHA256S", "GRADLE_WRAPPER_SHA256S",
         "GRADLE_SOURCE_TAGS", "GRADLE_CACHE_RELEASE_TAG"},
    )
    version = pins["GRADLE_CACHE_RELEASE_TAG"]
    with tempfile.TemporaryDirectory(prefix="mmm-gradle-") as workspace:
        root = Path(workspace)
        specs = []
        for gradle_version, sha in pins["GRADLE_DISTRIBUTION_SHA256S"].items():
            name = f"gradle-{gradle_version}-bin.zip"
            specs.append((name, sha, "https://services.gradle.org/distributions/" + name))
        for gradle_version, sha in pins["GRADLE_WRAPPER_SHA256S"].items():
            name = f"gradle-{gradle_version}-wrapper.jar"
            source_tag = pins["GRADLE_SOURCE_TAGS"][gradle_version]
            specs.append((name, sha, f"https://raw.githubusercontent.com/gradle/gradle/{source_tag}/gradle/wrapper/gradle-wrapper.jar"))
        for name, sha, url in specs:
            known = published_digest("mmm-gradle-wrapper", version, name)
            if known == sha:
                print("already verified in registry:", name, flush=True)
                continue
            if known is not None:
                raise RuntimeError("pinned binary changed: " + name)
            file = root / name
            download(url, file, sha)
            publish("mmm-gradle-wrapper", version, file)


def native_source_ref() -> str:
    from native_llama_bundle import QWEN4_LLAMA_SOURCE_REF
    runtime = os.environ.get("MMM_NATIVE_RUNTIME", "qwen")
    if runtime == "qwen":
        return QWEN4_LLAMA_SOURCE_REF
    if runtime == "muse":
        # Script is invoked directly from tools/ in bare CI.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from minecraft_mod_ai.muse_runtime_contract import MUSE_LLAMA_SOURCE_REF
        return MUSE_LLAMA_SOURCE_REF
    raise RuntimeError("unsupported native runtime profile")


def bake_native(source: Path, arch: str) -> None:
    if arch not in {"75", "80", "89"}:
        raise RuntimeError("unsupported Colab CUDA architecture")
    from native_llama_bundle import (
        BUNDLE_SCHEMA_VERSION, QWEN4_LLAMA_SOURCE_REF, MAX_ARCHIVE_BYTES,
        bundle_name_prefix, bundle_release_tag, _safe_extract, _validate_bundle,
    )

    pinned = native_source_ref()
    current = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True,
    ).strip()
    if current != pinned:
        raise RuntimeError("native source checkout differs from pinned commit")
    folder = source / "build" / "bin"
    regular = {}
    aliases = {}
    for file in sorted(folder.iterdir()):
        if file.name != "llama-server" and ".so" not in file.name:
            continue
        if not file.is_file():
            continue
        if file.is_symlink():
            resolved = file.resolve()
            if not resolved.is_relative_to(folder.resolve()):
                raise RuntimeError("native dependency alias escapes bin")
            aliases["bin/" + file.name] = "bin/" + resolved.name
        else:
            regular["bin/" + file.name] = file
    if "bin/llama-server" not in regular or not any(
        name.startswith("bin/libggml-cuda.so") for name in regular
    ):
        raise RuntimeError("CUDA backend/server missing")
    if any(name.startswith("bin/libcuda.so") for name in (*regular, *aliases)):
        raise RuntimeError("CUDA driver stubs must never enter runtime bundle")
    if any(name not in regular for name in aliases.values()):
        raise RuntimeError("unresolved shared library alias")
    manifest = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "llama_source_ref": pinned,
        "cuda_arch": arch,
        "platform": "linux-x86_64",
        "cuda_graphs": True,
        "cuda_cub_3dot2": True,
        "cuda_fa": True,
        "lto": True,
        "files": {key: digest(value) for key, value in regular.items()},
        "aliases": aliases,
    }
    filename = f"{bundle_name_prefix(pinned)}-sm{arch}-linux-x86_64.tar.gz"
    with tempfile.TemporaryDirectory(prefix="mmm-native-bake-") as workspace:
        archive = Path(workspace) / filename
        manifest_path = Path(workspace) / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(manifest_path, arcname="manifest.json")
            for name, file in regular.items():
                tar.add(file, arcname=name)
        if archive.stat().st_size > MAX_ARCHIVE_BYTES:
            raise RuntimeError("native bundle exceeds Colab transfer limit")
        with tempfile.TemporaryDirectory(prefix="mmm-native-verify-") as verify:
            _safe_extract(archive, Path(verify))
            _validate_bundle(Path(verify), cuda_arch=arch, source_ref=pinned)
        publish("mmm-native-llama", bundle_release_tag(pinned), archive)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "gradle":
        bake_gradle()
    elif len(sys.argv) == 2 and sys.argv[1] == "native-source-ref":
        print(native_source_ref())
    elif len(sys.argv) == 4 and sys.argv[1] == "native":
        bake_native(Path(sys.argv[2]).resolve(), sys.argv[3])
    else:
        raise SystemExit("usage: gitlab_ci_bake.py gradle | native-source-ref | native SOURCE_DIR 75|80|89")
