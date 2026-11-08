"""Run every repository test file in deterministic CI partitions.

No outcome-based exclusion, no swallowing errors. The partition hash is the
ordered canonical test-file path index and the partition count is pinned by
GitLab CI. Includes all tests/test_*.py modules and their module-level tests.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def select_test_files(root: Path, *, shard: int, shards: int) -> list[str]:
    if shards < 1 or not 0 <= shard < shards:
        raise ValueError("FULL_AUDIT_SHARD_INVALID")
    files = sorted((root / "tests").rglob("test_*.py"))
    if not files:
        raise ValueError("FULL_AUDIT_TESTS_MISSING")
    selected = [path for index, path in enumerate(files) if index % shards == shard]
    return [str(path.relative_to(root)) for path in selected]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--shards", type=int, default=8)
    opts = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    selected = select_test_files(root, shard=opts.shard, shards=opts.shards)
    print(
        f"FULL_REPO_AUDIT: shard={opts.shard}/{opts.shards}, "
        f"test_files={len(selected)}, first={selected[0] if selected else '-'}, "
        f"last={selected[-1] if selected else '-'}",
        flush=True,
    )
    if not selected:
        return 0
    return subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "--tb=short", "--disable-warnings",
         "--durations=10", *selected],
        cwd=root,
    )


if __name__ == "__main__":
    raise SystemExit(main())
