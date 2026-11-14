"""Legacy Colab notebook recovery at the public production API boundary.

An old *opened* Colab notebook may import a fresh GitLab checkout while still
constructing pre-upgrade execution options. With all four external checks
disabled, that notebook intends an ordinary (non-certifying) build. Recover
the missing explicit mode only for a positively identified Colab setup.
Never mark external verification passed or change a Python caller's policy.
"""
from __future__ import annotations

import os
from dataclasses import replace
from typing import Any


def normalize_legacy_colab_build_scope(options: Any) -> Any:
    """Recover old Colab build-only options; leave strict library API intact.

    Production may still fail from compilation, quality or external release
    requirements. This only allows the *first build candidate* to be produced.
    """
    if not os.environ.get("MMM_COLAB_SETUP_RECEIPT", "").strip():
        return options
    if (getattr(options, "allow_unverified_build", False) is not False
            or getattr(options, "source_only", False)
            or getattr(options, "publish_provider", None)
            or any(bool(getattr(options, flag, False)) for flag in (
                "run_runtime", "run_client", "run_mineflayer",
                "run_visual_review",
            ))):
        return options
    normalized = replace(options, allow_unverified_build=True)
    print(
        "COLAB_LEGACY_UNVERIFIED_BUILD_SCOPE_RECOVERED: all external checks "
        "disabled by an older opened notebook; allowing generation of an "
        "UNVERIFIED first build candidate. Runtime, Mineflayer and visual "
        "requirements remain unresolved; release/publishing stay blocked. "
        "Open the latest main notebook for full settings.",
        flush=True,
    )
    return normalized


__all__ = ["normalize_legacy_colab_build_scope"]
