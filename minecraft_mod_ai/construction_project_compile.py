"""Target-JDK compilation of one generated Java unit and its real source closure.

This stage is validation, not a source publisher: no project files are modified.
It cannot certify gameplay; production Gradle and GameTest remain authoritative.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

from .java_source_closure import (
    _discover_closure as _discover_closure,
    _java_roots,
    _relative_java_path,
)



class JavaRepairContextCapacity(ValueError):
    """The full mandatory compiler evidence cannot fit the active author."""


class JavaCompilationFailure(ValueError):
    """Exact compiler evidence for the owner of a rejected, unpublished unit.

    The bounded display message remains compatible with existing diagnostics;
    the author receives the original output and exact compiled bytes separately.
    """
    def __init__(self, diagnostic, *, target_path, source, companions):
        self.diagnostic = diagnostic
        self.target_path = target_path
        self.source = source
        self.dependency_signatures = ()
        self.dependencies = tuple(
            {"path": path, "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest()}
            for path, code in sorted(companions.items())
        )
        super().__init__("JAVA_PROJECT_ANALYSIS_FAILED: " + _trim_javac_output(diagnostic))

    def author_context(self):
        return {
            "target_path": self.target_path,
            "compiled_source": self.source,
            "compiled_source_sha256": hashlib.sha256(self.source.encode("utf-8")).hexdigest(),
            "diagnostic": self.diagnostic,
            "dependencies": list(self.dependencies),
            "dependency_signatures": list(self.dependency_signatures),
        }


def verify_java_source_with_dependencies(source: str, *, context: dict,
                                         target_path: str, filename: str,
                                         source_context=()):
    paths = context.get('java_classpath')
    if not paths:
        raise ValueError('CONSTRUCTION_COMPILE_CLASSPATH_REQUIRED')
    target = context['target']
    java_version = str(target['java_version'])
    root = Path(context['project_root']).resolve()
    relative_target = _relative_java_path(target_path)
    if relative_target.name != filename:
        raise ValueError('CONSTRUCTION_COMPILE_TARGET_IDENTITY_MISMATCH')
    from .java_source_snapshot import materialized_java_sources, direct_source_dependencies
    source_options = direct_source_dependencies(context)
    companions = materialized_java_sources(source, project_root=root,
        target_path=target_path, source_context=source_context, **source_options)
    from .java_lsp import _resolve_project_java_home
    jdk = Path(_resolve_project_java_home(int(java_version), require_compiler=True))
    compiler = jdk / 'bin' / ('javac.exe' if os.name == 'nt' else 'javac')
    if not compiler.is_file():
        raise ValueError('CONSTRUCTION_COMPILE_JAVAC_UNAVAILABLE: ' + java_version)
    with tempfile.TemporaryDirectory(prefix='mmm-full-source-') as scratch:
        temp = Path(scratch)
        root_src = temp / 'sources'
        generated = root_src / relative_target
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_text(source, encoding='utf-8')
        inputs = [generated]
        for name, contents in companions.items():
            relative = _relative_java_path(name)
            staged = root_src / relative
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_text(contents, encoding='utf-8')
            inputs.append(staged)
        output_dir = temp / 'compiled'
        output_dir.mkdir()
        cp = os.pathsep.join(str(Path(item).resolve()) for item in paths)
        source_paths = os.pathsep.join(str(root_src / tree) for tree in _java_roots(relative_target))
        cmd = [str(compiler), '-proc:none', '-encoding', 'UTF-8', '-Xdiags:verbose',
               '--release', java_version, '-classpath', cp, '-sourcepath', source_paths,
               '-d', str(output_dir), *map(str, inputs)]
        result = subprocess.run(cmd, cwd=temp, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=120)
        if result.returncode:
            raise JavaCompilationFailure(result.stderr or result.stdout,
                target_path=target_path, source=source, companions=companions)
    return companions


def _trim_javac_output(text: str, limit: int = 14000) -> str:
    """Keep leading root-cause compiler errors rather than tail-slicing them off."""
    if len(text) <= limit:
        return text
    first_error = text.find(': error:')
    start = text.rfind('\n', 0, first_error) + 1 if first_error != -1 else 0
    body = text[start:]
    if len(body) <= limit:
        return body
    lines = text.splitlines()
    summary = lines[-1] if lines and lines[-1].strip().endswith((' error', ' errors')) else ''
    reserve = len(summary) + 1 if summary else 0
    head = body[:max(0, limit - reserve)]
    cut = head.rfind('\n')
    if cut > 0:
        head = head[:cut]
    return f'{head}\n{summary}' if summary and not head.endswith(summary) else head
