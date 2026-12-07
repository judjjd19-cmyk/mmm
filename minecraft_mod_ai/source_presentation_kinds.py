"""Canonical source-owned presentation kinds, distinct from image assets."""
import re

SCREEN_KINDS = frozenset({"ui", "ui_contract", "screen_contract"})
HUD_KINDS = frozenset({"hud", "hud_overlay", "hud_overlay_element",
                       "ui_hud_overlay", "ui_hud_overlay_element", "hud_contract"})
PRESENTATION_KINDS = SCREEN_KINDS | HUD_KINDS


def normalized_kind(record):
    return re.sub(r"[^a-z0-9]+", "_", str(record.get("kind") or "").casefold()).strip("_")


def is_hud_record(record):
    return normalized_kind(record) in HUD_KINDS
