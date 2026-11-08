"""Audit every tracked structured source file, including build-time data.

The audit is content-type driven rather than selecting known-good directories.
It never rewrites, filters or silently repairs invalid source.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import nbformat
import yaml


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True
    ).stdout.decode("utf-8", errors="strict").split("\0")
    counts: Counter[str] = Counter()
    failures: list[str] = []
    checked_js: list[Path] = []
    for name in filter(None, tracked):
        path = root / name
        if not path.is_file() or path.is_symlink():
            continue
        ext = path.suffix.lower()
        if ext not in {".py", ".json", ".yaml", ".yml", ".ipynb", ".js", ".mjs", ".cjs"}:
            continue
        counts[ext] += 1
        try:
            text = path.read_text(encoding="utf-8", errors="strict")
            if ext == ".py":
                ast.parse(text, filename=name)
            elif ext == ".json":
                json.loads(text)
            elif ext in {".yaml", ".yml"}:
                yaml.safe_load(text)
            elif ext == ".ipynb":
                notebook = nbformat.reads(text, as_version=4)
                nbformat.validate(notebook)
            else:
                checked_js.append(path)
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
    for path in checked_js:
        try:
            result = subprocess.run(
                ["node", "--check", str(path)], cwd=root, capture_output=True,
                text=True, timeout=25, check=False,
            )
            if result.returncode:
                failures.append(
                    f"{path.relative_to(root)}: node syntax: {result.stderr[-1000:]}"
                )
        except Exception as exc:
            failures.append(f"{path.relative_to(root)}: {type(exc).__name__}: {exc}")
    print("FULL_SOURCE_FORMAT_AUDIT: " + json.dumps(
        {"tracked": len(tracked) - 1, "checked_by_suffix": dict(sorted(counts.items())),
         "errors": len(failures)}, ensure_ascii=False, sort_keys=True,
    ), flush=True)
    if failures:
        print("\n".join(failures[:100]), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
