"""Byte identity of project inputs, separate from the text retrieval index."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_OUTPUT_ROOTS = frozenset({'.git', '.gradle', 'build', 'run', '.cache', 'node_modules',
                           '.minecraft_ai', '.mmm'})
_PLATFORM_LOCK = '.minecraft_ai/platform-lock.json'


def _raise_walk_error(error):
    # os.walk would otherwise skip this subtree and certify a partial manifest.
    raise OSError(error.errno, f"BUILD_INPUT_SCAN_FAILED: {error.strerror}",
                  error.filename) from error


def _regular_kind(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_reparse_tag', None) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', -1)):
        raise ValueError('BUILD_INPUT_NOT_REGULAR: ' + path.as_posix())
    if stat.S_ISDIR(info.st_mode):
        return 'directory'
    if stat.S_ISREG(info.st_mode):
        return 'file'
    raise ValueError('BUILD_INPUT_NOT_REGULAR: ' + path.as_posix())


def _input_paths(root):
    """Prune output trees before walking them; include the target authority separately."""
    files = []
    for current, directories, names in os.walk(root, topdown=True, followlinks=False,
                                               onerror=_raise_walk_error):
        directory = Path(current)
        if directory == root:
            directories[:] = [name for name in directories if name not in _OUTPUT_ROOTS]
            names = [name for name in names if name not in _OUTPUT_ROOTS]
        for name in directories:
            _regular_kind(directory / name)
        for name in names:
            path = directory / name
            if _regular_kind(path) != 'file':
                raise ValueError('BUILD_INPUT_NOT_REGULAR: ' + path.as_posix())
            files.append(path)
    # The provider receipt determines the loader, Java/Gradle version and
    # managed GameTest authority. Do not exclude it along with mutable logs.
    state = root / '.minecraft_ai'
    if state.exists() or state.is_symlink():
        _regular_kind(state)
        lock = root / _PLATFORM_LOCK
        if lock.exists() or lock.is_symlink():
            if _regular_kind(lock) != 'file':
                raise ValueError('BUILD_INPUT_NOT_REGULAR: ' + lock.as_posix())
            files.append(lock)
    return sorted(files, key=lambda path: path.relative_to(root).as_posix())


def _content_digest(path):
    before = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    after = path.stat()
    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    if identity(before) != identity(after):
        raise ValueError('BUILD_INPUT_CHANGED_DURING_HASH: ' + path.as_posix())
    return digest.digest()


def build_input_manifest_sha256(project_root):
    root = Path(project_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('BUILD_INPUT_ROOT_NOT_DIRECTORY: ' + str(root))
    digest = hashlib.sha256(b'mmm/build-inputs-v2\0')
    for path in _input_paths(root):
        digest.update(path.relative_to(root).as_posix().encode('utf-8'))
        digest.update(b'\0')
        digest.update(_content_digest(path))
    return 'sha256:' + digest.hexdigest()
