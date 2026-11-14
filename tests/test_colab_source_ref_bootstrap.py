"""Static regression: Colab must execute the selected current source ref."""
import ast
import json
from pathlib import Path

_NOTEBOOK = Path(__file__).resolve().parents[1] / "M.M.M_Make_Mincraft_Mode_Colab.ipynb"


def _cell_source(marker):
    data = json.loads(_NOTEBOOK.read_text(encoding="utf-8"))
    matches = [
        "".join(row.get("source") or ())
        for row in data["cells"]
        if marker in "".join(row.get("source") or ())
    ]
    assert len(matches) == 1
    return matches[0]


def test_colab_source_checkout_uses_a_user_selected_ref_and_verifies_head():
    configuration = _cell_source('RUN_MODE = "Full"')
    bootstrap = _cell_source('REPO_DIR = Path("/content/mmm-gitlab")')
    ast.parse(configuration)
    ast.parse(bootstrap)
    assert 'REPO_REF = ' in configuration
    assert '"fetch", "--no-tags", "origin", REPO_REF' in bootstrap
    assert '"rev-parse", "FETCH_HEAD"' in bootstrap
    assert '"checkout", "--detach", EXPECTED_COMMIT' in bootstrap
    assert "COLAB_SOURCE_REF_DRIFT" in bootstrap
    assert "USED_COMMIT != EXPECTED_COMMIT" in bootstrap


def test_colab_bootstrap_never_reverts_to_main_implicitly():
    bootstrap = _cell_source('REPO_DIR = Path("/content/mmm-gitlab")')
    assert '"clone", "--branch", REPO_REF' in bootstrap
    assert '"clone", "--branch", "main"' not in bootstrap
    assert '"checkout", "main"' not in bootstrap
    assert '"merge", "--ff-only", "origin/main"' not in bootstrap


def test_colab_default_executes_merged_main_not_a_frozen_repair_branch():
    configuration = _cell_source('RUN_MODE = "Full"')
    assert 'REPO_REF = "main"' in configuration
