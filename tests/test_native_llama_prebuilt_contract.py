from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.llama_server_version_contract import QWEN4_LLAMA_SOURCE_REF

ROOT = Path(__file__).resolve().parents[1]


def _load_bundle_helper():
    path = ROOT / "tools" / "native_llama_bundle.py"
    spec = importlib.util.spec_from_file_location("mmm_native_llama_bundle_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_colab_setup():
    path = ROOT / "tools" / "colab_runtime_setup.py"
    spec = importlib.util.spec_from_file_location("mmm_colab_runtime_setup_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_runtime_requires_gitlab_ci_native_package_without_drive_or_build() -> None:
    source = (ROOT / "tools" / "colab_runtime_setup.py").read_text(encoding="utf-8")
    install = source[source.index("def _ensure_native_server("):
                     source.index("def _native_numpy_constraints(")]
    assert "_ensure_prebuilt_native_server(cuda_arch=cuda_arch)" in install
    assert "GITLAB_CI_NATIVE_PACKAGE_UNPUBLISHED" in install
    assert "restore_native_archive" not in install
    assert "save_native_archive" not in install
    assert "_prepare_native_source" not in install
    assert "cmake" not in install
    assert "_find_verified_native_server" not in install


def test_gitlab_ci_native_builder_preserves_full_cuda_runtime_flags() -> None:
    script = (ROOT / "tools" / "gitlab_ci_bake_cuda.sh").read_text(encoding="utf-8")
    for flag in ("-DBUILD_SHARED_LIBS=ON", "-DGGML_CUDA=ON",
                 "-DGGML_CUDA_GRAPHS=ON", "-DGGML_CUDA_CCCL_VERSION=v3.2.0",
                 "-DGGML_CUDA_FA=ON", "-DGGML_LTO=ON"):
        assert flag in script
    assert 'cmake --build /tmp/mmm-llama-source/build' in script


def test_colab_project_install_reuses_satisfied_packages_and_prefers_wheels() -> None:
    source = (ROOT / "tools" / "colab_runtime_setup.py").read_text(encoding="utf-8")
    install = source[source.index("def _install_project") : source.index("def _configure_output")]
    assert '"--prefer-binary"' in install
    assert '"--upgrade"' not in install


def test_native_version_probe_is_memoized_for_unchanged_binary(monkeypatch, tmp_path: Path) -> None:
    setup = _load_colab_setup()
    root = tmp_path / "bundle" / "bin"
    root.mkdir(parents=True)
    binary = root / "llama-server"
    backend = root / "libggml-cuda.so.0"
    binary.write_bytes(b"server")
    backend.write_bytes(b"cuda")
    binary.chmod(0o755)

    calls = []

    def fake_run(command, **kwargs):
        calls.append(tuple(command))
        return SimpleNamespace(returncode=0, stdout="version: 1.1.1 (build 1, commit 1579b0254)")

    monkeypatch.setattr(setup.subprocess, "run", fake_run)
    first = setup._verify_native_server(binary)
    second = setup._verify_native_server(binary)
    assert first[0] is True
    assert second == first
    assert calls == [(str(binary), "--version")]

    backend.write_bytes(b"cuda-changed")
    third = setup._verify_native_server(binary)
    assert third[0] is True
    assert len(calls) == 2


def test_runtime_package_never_rebuilds_native_llama() -> None:
    runtime_root = ROOT / "minecraft_mod_ai"
    forbidden = (
        'shutil.which("cmake")',
        '["cmake", "--build"',
        '"cmake",\n            "--build"',
        "MMM_LLAMA_CUDA_GRAPHS_BUILD",
    )
    offenders: list[str] = []
    for path in runtime_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if any(token in source for token in forbidden):
            offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == []
    assert not (runtime_root / "llama_server_max_performance.py").exists()


def test_gitlab_pipeline_publishes_immutable_sm_packages() -> None:
    yml = (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    script = (ROOT / "tools" / "gitlab_ci_bake_cuda.sh").read_text(encoding="utf-8")
    publisher = (ROOT / "tools" / "gitlab_ci_bake.py").read_text(encoding="utf-8")
    for arch in ("75", "80", "89"):
        assert f"bake_native_llama_cuda_sm{arch}:" in yml
        assert f'MMM_CUDA_ARCH: "{arch}"' in yml
    assert ".native_cuda_bundle_template:" in yml
    assert "when: manual" in yml
    assert "MMM_CUDA_ARCH" in yml
    assert "nvidia/cuda:12.4.1-devel-ubuntu22.04" in yml
    assert 'case "$MMM_CUDA_ARCH" in 75|80|89)' in script
    assert "stub_dir=/usr/local/cuda/lib64/stubs" in script
    assert 'ln -sf libcuda.so "$stub_dir/libcuda.so.1"' in script
    assert "-Wl,-rpath-link,/usr/local/cuda/lib64/stubs" in script
    assert "readelf -d" in script
    assert "GITLAB_ID = \"88654908\"" in publisher
    assert "CI_JOB_TOKEN" in publisher
    assert 'publish("mmm-native-llama", bundle_release_tag(pinned), archive)' in publisher
    assert "CUDA driver stubs must never enter runtime bundle" in publisher


def test_bundle_loader_requires_graph_enabled_immutable_manifest(tmp_path: Path) -> None:
    helper = _load_bundle_helper()
    assert helper.BUNDLE_SCHEMA_VERSION == "mmm/native-llama-cuda-bundle-v4-immutable"
    assert helper.BUNDLE_RELEASE_TAG == "native-llama-1579b02-cuda12.4-max-v4-immutable"
    assert helper.QWEN4_LLAMA_SOURCE_REF == QWEN4_LLAMA_SOURCE_REF
    assert _load_colab_setup().LLAMA_SERVER_SOURCE_REF == QWEN4_LLAMA_SOURCE_REF

    root = tmp_path / "bundle"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": helper.BUNDLE_SCHEMA_VERSION,
                "llama_source_ref": "source-ref",
                "cuda_arch": "75",
                "platform": "linux-x86_64",
                "cuda_graphs": False,
                "cuda_cub_3dot2": True,
                "cuda_fa": True,
                "lto": True,
                "files": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="requires cuda_graphs=true"):
        helper._validate_bundle(root, cuda_arch="75", source_ref="source-ref")


def test_bundle_loader_materializes_only_verified_bin_aliases(tmp_path: Path) -> None:
    helper = _load_bundle_helper()
    root = tmp_path / "bundle"
    bindir = root / "bin"
    bindir.mkdir(parents=True)
    server = bindir / "llama-server"
    cuda_real = bindir / "libggml-cuda.so.0.19.0"
    server.write_bytes(b"server")
    cuda_real.write_bytes(b"cuda-real")
    files = {
        "bin/llama-server": hashlib.sha256(server.read_bytes()).hexdigest(),
        "bin/libggml-cuda.so.0.19.0": hashlib.sha256(cuda_real.read_bytes()).hexdigest(),
    }
    manifest = {
        "schema_version": helper.BUNDLE_SCHEMA_VERSION,
        "llama_source_ref": "source-ref",
        "cuda_arch": "75",
        "platform": "linux-x86_64",
        "cuda_graphs": True,
        "cuda_cub_3dot2": True,
        "cuda_fa": True,
        "lto": True,
        "files": files,
        "aliases": {
            "bin/libggml-cuda.so": "bin/libggml-cuda.so.0.19.0",
            "bin/libggml-cuda.so.0": "bin/libggml-cuda.so.0.19.0",
        },
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    binary = helper._validate_bundle(root, cuda_arch="75", source_ref="source-ref")
    assert binary == server.resolve()
    for name in ("libggml-cuda.so", "libggml-cuda.so.0"):
        alias = bindir / name
        assert alias.is_symlink() or alias.is_file()
        assert alias.read_bytes() == cuda_real.read_bytes()

    malicious = dict(manifest)
    malicious["aliases"] = {"../escape": "bin/libggml-cuda.so.0.19.0"}
    (root / "manifest.json").write_text(json.dumps(malicious), encoding="utf-8")
    with pytest.raises(RuntimeError, match="alias path is unsafe"):
        helper._validate_bundle(root, cuda_arch="75", source_ref="source-ref")


def test_bundle_loader_rejects_archive_path_traversal(tmp_path: Path) -> None:
    helper = _load_bundle_helper()
    archive = tmp_path / "unsafe.tar.gz"
    payload = b"escape"

    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("../escape")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))

    with pytest.raises(RuntimeError, match="unsafe prebuilt archive path"):
        helper._safe_extract(archive, tmp_path / "out")

    assert not (tmp_path.parent / "escape").exists()


@pytest.mark.parametrize(
    ("reported", "accepted"),
    [
        ("version: 1.1.1 (build 1, commit 1579b02)", True),
        ("version: 1.1.1-dev (build 12977, commit 1579b0254)", True),
        (f"version: 1.1.1 (build 1, commit {QWEN4_LLAMA_SOURCE_REF})", True),
        ("version: 1.1.1 (build 1, commit 1579b0)", False),
        ("version: 1.1.1 (build 1, commit 1579b03)", False),
        ("version: 0.6.0-dev (build 1, commit d812350)", False),
        ("version: 11429 (test)", False),
        ("llama-server b11102", False),
        ("version: 1.1.1 (build 1)", False),
        ("version: unknown", False),
    ],
)
def test_colab_version_probe_requires_the_pinned_qwen4_commit(
    monkeypatch, tmp_path: Path, reported: str, accepted: bool,
) -> None:
    setup = _load_colab_setup()
    root = tmp_path / "bin"
    root.mkdir()
    binary = root / "llama-server"
    backend = root / "libggml-cuda.so.0"
    binary.write_bytes(b"llama")
    backend.write_bytes(b"cuda")
    binary.chmod(0o755)
    monkeypatch.setattr(
        setup.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=reported),
    )
    ok, detail = setup._verify_native_server(binary)
    assert ok is accepted, detail
    if accepted:
        assert "pinned-commit:1579b02" in detail


def test_linkage_recovers_only_pinned_cuda12_sonames(monkeypatch, tmp_path):
    helper = _load_bundle_helper()
    monkeypatch.setattr(helper.platform, "system", lambda: "Linux")
    monkeypatch.setattr(helper.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "torch-cu130"))
    monkeypatch.setenv("MMM_LLAMA_PREBUILT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(helper.shutil, "which", lambda name: "/usr/bin/" + name)
    installs = []

    def run(command, **kwargs):
        if command[0] == "/usr/bin/ldd":
            search = kwargs["env"]["LD_LIBRARY_PATH"].split(helper.os.pathsep)
            missing = [
                soname
                for soname in ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12")
                if not any((Path(directory) / soname).is_file() for directory in search)
            ]
            return SimpleNamespace(
                returncode=0, stdout="\n".join(s + " => not found" for s in missing)
            )
        target = Path(command[command.index("--target") + 1])
        requirements = Path(command[command.index("-r") + 1]).read_text()
        assert "--no-deps" in command and "--require-hashes" in command
        if "nvidia-cuda-runtime-cu12==12.4.127" in requirements:
            relative = "nvidia/cuda_runtime/lib"
            files = ("libcudart.so.12",)
        else:
            assert "nvidia-cublas-cu12==12.4.5.8" in requirements
            relative = "nvidia/cublas/lib"
            files = ("libcublas.so.12", "libcublasLt.so.12")
        (target / relative).mkdir(parents=True)
        for name in files:
            (target / relative / name).write_bytes(b"verified by ldd fixture")
        installs.append(requirements)
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(helper.subprocess, "run", run)
    helper._verify_linkage(tmp_path / "llama-server")
    helper._verify_linkage(tmp_path / "llama-server")
    assert len(installs) == 2
    assert all("--hash=sha256:" in req for req in installs)
    assert str(tmp_path / "torch-cu130") in helper.os.environ["LD_LIBRARY_PATH"]


@pytest.mark.parametrize("ldd_error", ["libcuda.so.1", "libunknown.so.5"])
def test_linkage_does_not_install_on_unhandled_soname(monkeypatch, tmp_path, ldd_error):
    helper = _load_bundle_helper()
    monkeypatch.setattr(helper.shutil, "which", lambda _name: "/usr/bin/ldd")

    def run(command, **kwargs):
        assert command[0] == "/usr/bin/ldd", "must not try pip for this failure"
        return SimpleNamespace(
            returncode=0, stdout=f"libcudart.so.12 => not found\n{ldd_error} => not found"
        )

    monkeypatch.setattr(helper.subprocess, "run", run)
    with pytest.raises(RuntimeError, match=ldd_error):
        helper._verify_linkage(tmp_path / "llama-server")


def test_verified_cached_bundle_host_linkage_error_is_not_a_cache_miss(monkeypatch, tmp_path):
    helper = _load_bundle_helper()
    binary = tmp_path / "bin" / "llama-server"
    monkeypatch.setenv("LD_LIBRARY_PATH", "original")
    monkeypatch.setattr(helper, "_validate_bundle", lambda *a, **kw: binary)

    def fail(_binary):
        raise helper.NativeLinkageError("host driver missing")

    monkeypatch.setattr(helper, "_verify_linkage", fail)
    with pytest.raises(helper.NativeLinkageError, match="host driver missing"):
        helper._cached_bundle(
            tmp_path, cuda_arch="75", source_ref="source",
            expected_archive_sha=None, verify=lambda _: pytest.fail("must fail closed"),
        )
