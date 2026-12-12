"""Production-logs (34): real local Git ancestry checks before expensive Colab work."""
from __future__ import annotations

import inspect
import subprocess
from pathlib import Path

import pytest

from tools.colab_runtime_setup import (
    assert_checkout_contains_current_main,
    setup_colab_runtime,
)


def _git(*argv: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=cwd, check=True, text=True,
        encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def _history(tmp_path: Path):
    origin = tmp_path / "origin.git"
    _git("init", "--bare", "--initial-branch=main", str(origin))
    checkout = tmp_path / "checkout"
    _git("clone", str(origin), str(checkout))
    _git("config", "user.name", "mmm-test", cwd=checkout)
    _git("config", "user.email", "mmm@example.invalid", cwd=checkout)
    _git("checkout", "-b", "main", cwd=checkout)
    (checkout / "engine.py").write_text("version = 1\n", encoding="utf-8")
    _git("add", "engine.py", cwd=checkout)
    _git("commit", "-m", "base", cwd=checkout)
    _git("push", "-u", "origin", "main", cwd=checkout)
    _git("branch", "old-producer", cwd=checkout)
    old_sha = _git("rev-parse", "HEAD", cwd=checkout)
    (checkout / "engine.py").write_text("version = 2\n", encoding="utf-8")
    _git("commit", "-am", "fix source runtime model echo", cwd=checkout)
    _git("push", "origin", "main", cwd=checkout)
    main_sha = _git("rev-parse", "HEAD", cwd=checkout)
    return checkout, old_sha, main_sha


def test_old_selected_branch_fails_before_any_generation(tmp_path):
    checkout, old_sha, main_sha = _history(tmp_path)
    _git("checkout", "old-producer", cwd=checkout)
    assert _git("rev-parse", "HEAD", cwd=checkout) == old_sha
    with pytest.raises(RuntimeError, match="COLAB_SOURCE_BEHIND_MAIN") as exc:
        assert_checkout_contains_current_main(checkout, old_sha)
    assert old_sha[:12] in str(exc.value)
    assert main_sha[:12] in str(exc.value)
    # The guard never resets branches or deletes user code.
    assert _git("rev-parse", "HEAD", cwd=checkout) == old_sha


def test_updated_development_branch_is_permitted(tmp_path):
    checkout, old_sha, main_sha = _history(tmp_path)
    _git("checkout", "old-producer", cwd=checkout)
    _git("merge", "--ff-only", "main", cwd=checkout)
    assert assert_checkout_contains_current_main(checkout, main_sha) == main_sha
    (checkout / "feature.py").write_text("feature = True\n", encoding="utf-8")
    _git("add", "feature.py", cwd=checkout)
    _git("commit", "-m", "post-main branch implementation", cwd=checkout)
    descendant = _git("rev-parse", "HEAD", cwd=checkout)
    assert assert_checkout_contains_current_main(checkout, descendant) == main_sha


def test_main_head_itself_passes(tmp_path):
    checkout, old_sha, main_sha = _history(tmp_path)
    assert assert_checkout_contains_current_main(checkout, main_sha) == main_sha


def test_no_remote_main_never_silently_grants_authorization(tmp_path):
    checkout, old_sha, main_sha = _history(tmp_path)
    _git("remote", "remove", "origin", cwd=checkout)
    with pytest.raises(RuntimeError, match="COLAB_MAIN_FRESHNESS_UNVERIFIED"):
        assert_checkout_contains_current_main(checkout, main_sha)


def test_colab_setup_calls_freshness_gate_before_installing_dependencies():
    source = inspect.getsource(setup_colab_runtime)
    assert source.index("assert_checkout_contains_current_main(checkout, commit)") < (
        source.index("_install_project(local_profile=local_profile)")
    )



def _run_inputs(checkout, commit):
    import os
    from types import SimpleNamespace
    from tools.colab_runtime_setup import begin_colab_plan_run, seal_colab_plan_run

    state = {"setup_fingerprint": "test-install", "receipt": {
        "used_commit": commit, "process_id": os.getpid(),
        "setup_fingerprint": "test-install",
    }}
    config = {"run_mode": "Full", "minecraft_version": "26.2"}
    arguments = {"repo_dir": checkout, "used_commit": commit, "run_configuration": config}
    admission = begin_colab_plan_run(state, **arguments)
    plan = checkout.parent / "approved.json"
    plan.write_text('{"feature":"test"}', encoding="utf-8")
    proposal = SimpleNamespace(to_dict=lambda: {"feature": "test"})
    sealed = seal_colab_plan_run(admission, state, **arguments, plan_path=plan, proposal=proposal)
    return state, arguments, sealed, plan, proposal


def test_remote_push_between_plan_and_build_keeps_admitted_revision(tmp_path):
    from tools.colab_runtime_setup import assert_colab_plan_run, begin_colab_plan_run

    checkout, _, commit = _history(tmp_path)
    state, arguments, sealed, plan, proposal = _run_inputs(checkout, commit)
    # A different writer pushes to main while the planner is working.
    writer = tmp_path / "writer"
    _git("clone", str(tmp_path / "origin.git"), str(writer))
    _git("config", "user.name", "writer", cwd=writer)
    _git("config", "user.email", "writer@example.invalid", cwd=writer)
    (writer / "engine.py").write_text("version = 3\n", encoding="utf-8")
    _git("commit", "-am", "new main", cwd=writer)
    _git("push", "origin", "main", cwd=writer)
    assert _git("rev-parse", "HEAD", cwd=checkout) == commit
    assert_colab_plan_run(sealed, state, **arguments, plan_path=plan, proposal=proposal)
    # A new admission is still forbidden until the new source is installed.
    with pytest.raises(RuntimeError, match="COLAB_SOURCE_BEHIND_MAIN"):
        begin_colab_plan_run(state, **arguments)
    assert _git("rev-parse", "HEAD", cwd=checkout) == commit


def test_pinned_build_rejects_changed_plan_and_runtime(tmp_path):
    from types import SimpleNamespace
    from tools.colab_runtime_setup import assert_colab_plan_run

    checkout, old, commit = _history(tmp_path)
    state, arguments, sealed, plan, proposal = _run_inputs(checkout, commit)
    def check(**overrides):
        return assert_colab_plan_run(
            sealed, state, **{**arguments, "plan_path": plan, "proposal": proposal, **overrides})
    with pytest.raises(RuntimeError, match="PLAN_DRIFT"):
        check(proposal=SimpleNamespace(to_dict=lambda: {"feature": "different"}))
    with pytest.raises(RuntimeError, match="CONTEXT_DRIFT"):
        check(run_configuration={"run_mode": "Execute"})
    original = plan.read_bytes()
    plan.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="PLAN_DRIFT"):
        check()
    plan.write_bytes(original)
    (checkout / "engine.py").write_text("dirty", encoding="utf-8")
    with pytest.raises(RuntimeError, match="SETUP_DRIFT"):
        check()
    _git("checkout", "--", "engine.py", cwd=checkout)
    _git("checkout", "--detach", old, cwd=checkout)
    with pytest.raises(RuntimeError, match="SETUP_DRIFT"):
        check()
