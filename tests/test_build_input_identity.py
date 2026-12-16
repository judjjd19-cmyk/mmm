"""Build receipts certify the provider contract and source bytes, not output logs."""
import os

import pytest

from minecraft_mod_ai.build_input_identity import build_input_manifest_sha256


def test_unreadable_source_stops_receipt_and_reports_original_path(tmp_path, monkeypatch):
    denied = tmp_path / 'src'
    denied.mkdir()
    scan = os.scandir

    def restrict(path):
        if os.fspath(path) == str(denied):
            raise PermissionError(13, 'Permission denied', str(denied))
        return scan(path)

    monkeypatch.setattr(os, 'scandir', restrict)
    with pytest.raises(PermissionError, match='BUILD_INPUT_SCAN_FAILED') as caught:
        build_input_manifest_sha256(tmp_path)
    assert caught.value.filename == str(denied)
    assert caught.value.errno == 13
    assert isinstance(caught.value.__cause__, PermissionError)


def test_provider_contract_change_invalidates_receipt(tmp_path):
    state = tmp_path / '.minecraft_ai'
    state.mkdir()
    lock = state / 'platform-lock.json'
    lock.write_bytes(b'{"java":25,"loader":"fabric"}')
    (tmp_path / 'build.gradle').write_bytes(b'plugins {}')
    before = build_input_manifest_sha256(tmp_path)
    lock.write_bytes(b'{"java":21,"loader":"fabric"}')
    after = build_input_manifest_sha256(tmp_path)
    assert before != after
    lock.unlink()
    assert build_input_manifest_sha256(tmp_path) not in {before, after}


def test_ignored_output_trees_are_pruned_before_traversal(tmp_path, monkeypatch):
    (tmp_path / 'build.gradle').write_bytes(b'plugins {}')
    for directory in ('build', '.gradle', '.minecraft_ai', '.mmm'):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / 'output.log').write_bytes(b'original')
    before = build_input_manifest_sha256(tmp_path)
    original = os.scandir
    def scan(path):
        if os.fspath(path) == str(tmp_path / 'build'):
            raise AssertionError('must prune build output before scanning')
        return original(path)
    monkeypatch.setattr(os, 'scandir', scan)
    for directory in ('build', '.gradle', '.minecraft_ai', '.mmm'):
        (tmp_path / directory / 'output.log').write_bytes(b'changed')
    assert build_input_manifest_sha256(tmp_path) == before


def test_symlink_provider_contract_cannot_receive_receipt(tmp_path):
    state = tmp_path / '.minecraft_ai'
    state.mkdir()
    target = tmp_path / 'contract.json'
    target.write_bytes(b'{}')
    try:
        (state / 'platform-lock.json').symlink_to(target)
    except OSError:
        pytest.skip('symlink creation unavailable')
    with pytest.raises(ValueError, match='BUILD_INPUT_NOT_REGULAR'):
        build_input_manifest_sha256(tmp_path)
