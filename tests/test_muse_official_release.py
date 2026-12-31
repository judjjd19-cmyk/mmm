import hashlib
import io
import tarfile
import pytest
from tools import muse_official_release as official

def _tar(p, entries):
    with tarfile.open(p,"w:gz") as t:
        for name,data in entries:
            info=tarfile.TarInfo(name)
            if isinstance(data,bytes):
                info.size=len(data)
                info.mode=0o755
                t.addfile(info,io.BytesIO(data))
            else:
                info.type=tarfile.SYMTYPE
                info.linkname=data
                t.addfile(info)

def test_official_extraction_is_restricted_and_checks_aliases(tmp_path):
    a=tmp_path/"bin.tar.gz"
    d=tmp_path/"bin"
    d.mkdir()
    _tar(a,[("llama-b13741/llama-server",b"server"),("llama-b13741/libggml-cuda.so.0",b"cuda"),
            ("llama-b13741/libggml-cuda.so","libggml-cuda.so.0"),("llama-b13741/llama-cli",b"not needed")])
    official._extract_selected(a,d,"llama-b13741",runtime=False)
    assert (d/"llama-server").read_bytes()==b"server"
    assert (d/"libggml-cuda.so").read_bytes()==b"cuda"
    assert not (d/"llama-cli").exists()

def test_official_archive_never_extracts_outside_root(tmp_path):
    a=tmp_path/"bad.tar.gz"
    d=tmp_path/"bin"
    d.mkdir()
    _tar(a,[("llama-b13741/libggml-cuda.so","../../outside")])
    with pytest.raises(RuntimeError,match="unsafe"):
        official._extract_selected(a,d,"llama-b13741",runtime=False)
    assert not (tmp_path/"outside").exists()

def test_official_archive_exact_bytes_and_digest(tmp_path):
    p=tmp_path/"a"
    p.write_bytes(b"abc")
    official._verify_archive(p,3,hashlib.sha256(b"abc").hexdigest())
    with pytest.raises(RuntimeError,match="SHA256"):
        official._verify_archive(p,3,"0"*64)
    with pytest.raises(RuntimeError,match="size"):
        official._verify_archive(p,4,hashlib.sha256(b"abc").hexdigest())
