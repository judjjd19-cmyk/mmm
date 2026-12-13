"""Install the generic native transaction GameTest in an isolated Fabric 26.2 scaffold.

The target must be a disposable project with mod ID mmm_instance_probe and
package dev.mmm.instanceprobe, generated with official Fabric tooling.
This never modifies production projects or requires a model response.
"""
from pathlib import Path
import argparse
import json
import shutil

from minecraft_mod_ai.host_block_entity_shell import basic_block_entity_candidate_contract
from minecraft_mod_ai.production_state_compiler import render_production_state_java

PACKAGE = "dev.mmm.instanceprobe"
MOD_ID = "mmm_instance_probe"


def install(root):
    root = Path(root).resolve()
    metadata_path = root / "src/main/resources/fabric.mod.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if metadata.get("id") != MOD_ID:
        raise ValueError("An isolated mmm_instance_probe scaffold is required")
    if metadata.get("depends", {}).get("minecraft") != "26.2":
        raise ValueError("The probe requires the actual Minecraft 26.2 target")
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/native_transaction_gametest"
    package_path = root / "src/main/java/dev/mmm/instanceprobe"
    package_path.mkdir(parents=True, exist_ok=True)
    for file in fixture.rglob("*.java"):
        destination = root / file.relative_to(fixture)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, destination)
    section = {"specification": {"variables": [
        {"name": "progress", "owner": "block", "type": "int", "unit": "unitless", "default": "0", "domain": "nonnegative"},
        {"name": "enabled", "owner": "block", "type": "boolean", "unit": "unitless", "default": "false", "domain": "boolean"},
        {"name": "credit", "owner": "player", "type": "int", "unit": "unitless", "default": "0", "domain": "nonnegative"},
    ]}, "placed_instance_fields": ["progress", "enabled"], "native_inventory_transactions": True}
    (package_path / "AuthoredStateModel.java").write_text(
        render_production_state_java(section, package_name=PACKAGE), encoding="utf-8")
    mold = basic_block_entity_candidate_contract(
        package_name=PACKAGE, class_name="ProbeRegistry", mod_id=MOD_ID,
        subject="probe_entity", minecraft_version="26.2", bound_block_subject="device",
        bound_registry_owner=PACKAGE + ".ProbeBlocks")
    (package_path / "ProbeRegistry.java").write_text(mold["render_mold"], encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scaffold", type=Path)
    install(parser.parse_args().scaffold)
