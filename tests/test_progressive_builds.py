"""Progressive build candidates must not replace the last valid JAR."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from minecraft_mod_ai import progressive_builds


def _fake_runner(*_args, **_kwargs):
    class Runner:
        def build(self, project_root, *, run_gametest):
            assert run_gametest is False
            candidate = project_root / "build" / "libs" / "test.jar"
            candidate.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(candidate, "w") as archive:
                archive.writestr("fabric.mod.json", json.dumps({"id": "testmod"}))
                archive.writestr("example/Main.class", b"\\xca\\xfe\\xba\\xbe")
            from minecraft_mod_ai.build_input_identity import (
                build_input_manifest_sha256,
            )
            return SimpleNamespace(to_dict=lambda: {
                "status": "PASS",
                "jar_path": str(candidate),
                "build_input_manifest_sha256": build_input_manifest_sha256(project_root),
                "jar_sha256": "sha256:" + hashlib.sha256(candidate.read_bytes()).hexdigest(),
            })
    return Runner()


def _failed_runner(*_args, **_kwargs):
    class Runner:
        def build(self, project_root, *, run_gametest):
            return SimpleNamespace(to_dict=lambda: {
                "status": "FAIL", "error": "synthetic compiler error", "jar_path": None,
            })
    return Runner()


class ProgressiveBuildTests(unittest.TestCase):
    def test_first_accepted_wave_is_built_and_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "a.java").write_text("initial", encoding="utf-8")
            (project / ".gradle").mkdir()
            (project / ".gradle" / "cache.bin").write_bytes(b"cache")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertTrue(manager.offer(("feature-a",)))
                self.assertFalse(manager.offer(("feature-a",)))
                (project / "a.java").write_text("next feature", encoding="utf-8")
                manager.close()
            jar = Path(manager.best_jar)
            self.assertTrue(jar.is_file())
            with zipfile.ZipFile(jar) as archive:
                self.assertEqual(json.loads(archive.read("fabric.mod.json"))["id"], "testmod")
            index = json.loads((root / "progressive-builds" / "index.json").read_text(encoding="utf-8"))
            receipt = index["candidates"][0]
            self.assertEqual(receipt["status"], "BUILD_ONLY")
            self.assertFalse(receipt["runtime_verified"])
            self.assertEqual(receipt["completed_generation_nodes"], ["feature-a"])
            self.assertEqual(receipt["jar_sha256"], hashlib.sha256(jar.read_bytes()).hexdigest())
            self.assertEqual(index["latest_verified_build_only_jar"], str(jar))
            self.assertFalse((root / "progressive-builds" / "snapshot-0001").exists())

    def test_worker_persists_index_before_coordinator_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "a.java").write_text("feature", encoding="utf-8")
            graph_hash = "sha256:" + "a" * 64
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    work_graph_hash=graph_hash,
                )
                self.assertTrue(manager.offer(("feature-a",)))
                result = manager._future.result(timeout=10)
                self.assertEqual(result["status"], "BUILD_ONLY")
                index_path = root / "progressive-builds" / "index.json"
                self.assertTrue(index_path.is_file())
                raw = json.loads(index_path.read_text(encoding="utf-8"))
                self.assertEqual(raw["latest_verified_build_only_jar"], result["jar_path"])
                self.assertEqual(len(raw["candidates"]), 1)
                self.assertEqual(raw["candidates"][0]["work_graph_hash"], graph_hash)
                # The coordinator has not called poll() yet: restore must
                # already find the JAR after an unexpected model-side stop.
                resumed = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    work_graph_hash=graph_hash,
                )
                self.assertEqual(resumed.best_jar, result["jar_path"])
                resumed.close()
                manager.close()
                changed = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    work_graph_hash="sha256:" + "b" * 64,
                )
                self.assertIsNone(changed.best_jar)
                changed.close(completed_nodes=("feature-a",))
                self.assertTrue(Path(changed.best_jar).name.startswith("candidate-0002-"))
                self.assertTrue(Path(result["jar_path"]).is_file())

    def test_fake_gradle_pass_without_input_identity_is_rejected(self):
        def invalid_runner(*args, **kwargs):
            real_fake = _fake_runner(*args, **kwargs)
            original_build = real_fake.build
            def build(project_root, *, run_gametest):
                result = original_build(project_root, run_gametest=run_gametest)
                report = result.to_dict()
                report.pop("build_input_manifest_sha256")
                return SimpleNamespace(to_dict=lambda: report)
            real_fake.build = build
            return real_fake

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "feature.java").write_text("test", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", invalid_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                manager.offer(("feature-a",))
                manager.close()
            self.assertIsNone(manager.best_jar)
            self.assertEqual(manager._receipts[0]["status"], "FAILED")
            self.assertIn(
                "PROGRESSIVE_BUILD_INPUT_IDENTITY_MISSING",
                manager._receipts[0]["error"],
            )

    def test_build_runner_jar_hash_disagreement_is_rejected(self):
        def wrong_hash_runner(*args, **kwargs):
            real_fake = _fake_runner(*args, **kwargs)
            original_build = real_fake.build
            def build(project_root, *, run_gametest):
                result = original_build(project_root, run_gametest=run_gametest)
                report = result.to_dict()
                report["jar_sha256"] = "sha256:" + "f" * 64
                return SimpleNamespace(to_dict=lambda: report)
            real_fake.build = build
            return real_fake

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "feature.java").write_text("test", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", wrong_hash_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                manager.offer(("feature-a",))
                manager.close()
            self.assertIsNone(manager.best_jar)
            self.assertEqual(manager._receipts[0]["status"], "FAILED")
            self.assertIn(
                "PROGRESSIVE_BUILD_JAR_IDENTITY_MISMATCH",
                manager._receipts[0]["error"],
            )

    def test_failed_build_does_not_become_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "a.java").write_text("initial", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _failed_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertTrue(manager.offer(("feature-a",)))
                manager.close()
            self.assertIsNone(manager.best_jar)
            status = json.loads((root / "progressive-builds" / "index.json").read_text(encoding="utf-8"))
            self.assertIsNone(status["latest_verified_build_only_jar"])
            self.assertEqual(status["candidates"][0]["status"], "FAILED")

    def test_resume_preserves_previous_good_jar_after_new_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "a.java").write_text("version1", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                first = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertTrue(first.offer(("feature-a",)))
                first.close()
            first_jar = first.best_jar
            self.assertTrue(Path(first_jar).is_file())
            with patch.object(progressive_builds, "GradleRunner", _failed_runner):
                resumed = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertEqual(resumed.best_jar, first_jar)
                self.assertFalse(resumed.offer(("feature-a",)))
                self.assertTrue(resumed.offer(("feature-a", "feature-b")))
                resumed.close()
            self.assertEqual(resumed.best_jar, first_jar)
            index = json.loads((root / "progressive-builds" / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(len(index["candidates"]), 2)
            self.assertEqual(index["latest_verified_build_only_jar"], first_jar)

    def test_single_feature_build_can_be_saved_to_persistent_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "OneFeature.java").write_text("one", encoding="utf-8")
            persist = root / "drive-output" / "runs" / "complete-colab-run" / "progressive-builds"
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=persist,
                )
                self.assertTrue(manager.offer(("one-feature",)))
                manager.close()
            self.assertEqual(len(manager._receipts), 1)
            receipt = manager._receipts[0]
            self.assertEqual(receipt["status"], "BUILD_ONLY")
            self.assertEqual(receipt["persistent_status"], "PASS")
            persistent_jar = Path(receipt["persistent_jar_path"])
            self.assertTrue(persistent_jar.is_file())
            self.assertEqual(progressive_builds._sha256(persistent_jar), receipt["jar_sha256"])
            latest = json.loads((persist / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["jar_path"], str(persistent_jar))
            self.assertEqual(latest["completed_generation_nodes"], ["one-feature"])
            self.assertFalse(latest["runtime_verified"])

    def test_final_close_offers_latest_successful_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "source.java").write_text("feature", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertTrue(manager.offer(("feature-a",)))
                manager.close(completed_nodes=("feature-a", "feature-b"))
            self.assertEqual(len(manager._receipts), 2)
            self.assertTrue(manager.best_jar)
            self.assertEqual(
                manager._receipts[-1]["completed_generation_nodes"],
                ["feature-a", "feature-b"],
            )

    def test_failed_later_feature_preserves_persistent_jar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "source.java").write_text("feature", encoding="utf-8")
            persist = root / "drive" / "progressive-builds"
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                first = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=persist,
                )
                self.assertTrue(first.offer(("first",)))
                first.close()
            valid_latest = json.loads((persist / "latest.json").read_text(encoding="utf-8"))
            with patch.object(progressive_builds, "GradleRunner", _failed_runner):
                next_manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=persist,
                )
                next_manager.close(completed_nodes=("first", "second"))
            restored_latest = json.loads((persist / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(restored_latest, valid_latest)
            self.assertTrue(Path(restored_latest["jar_path"]).is_file())
            self.assertEqual(len(next_manager._receipts), 2)
            self.assertEqual(next_manager._receipts[-1]["status"], "FAILED")

    def test_unavailable_persistent_output_does_not_discard_local_jar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "source.java").write_text("feature", encoding="utf-8")
            unavailable = root / "drive-disconnected"
            unavailable.write_text("not a directory", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=unavailable,
                )
                manager.close(completed_nodes=("first",))
            receipt = manager._receipts[0]
            self.assertEqual(receipt["status"], "BUILD_ONLY")
            self.assertEqual(receipt["persistent_status"], "FAILED")
            self.assertTrue(Path(receipt["jar_path"]).is_file())

    def test_before_future_poll_intermediate_receipt_is_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "source.java").write_text("feature", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                manager.offer(("feature-a",))
                result = manager._future.result(timeout=10)
                self.assertEqual(result["status"], "BUILD_ONLY")
                self.assertTrue(manager.ready_for_candidate)
                self.assertEqual(manager.last_offered, ("feature-a",))
                index = json.loads(
                    (root / "progressive-builds" / "index.json").read_text(encoding="utf-8")
                )
                self.assertEqual(index["latest_verified_build_only_jar"], result["jar_path"])
                manager.close()

    def test_research_only_is_not_mistaken_for_a_gameplay_feature(self):
        from minecraft_mod_ai.progressive_builds import _has_accepted_runtime_feature
        from types import SimpleNamespace

        research = SimpleNamespace(
            node_id="generate-content-00000000",
            payload={
                "kind": "module-shard",
                "members": [{
                    "module_id": "research-1",
                    "kind": "integration",
                    "config": {"integration_type": "mmm_research_shard"},
                }],
            },
        )
        gameplay = SimpleNamespace(
            node_id="generate-content-00000001",
            payload={
                "kind": "module-shard",
                "members": [{
                    "module_id": "item-1", "kind": "item", "config": {},
                }],
            },
        )
        self.assertFalse(_has_accepted_runtime_feature((research,), (research.node_id,)))
        sidecar = SimpleNamespace(
            node_id="generate-content-sidecar",
            payload={
                "kind": "module-shard",
                "members": [{
                    "module_id": "sidecar-1",
                    "kind": "integration",
                    "config": {"integration_type": "mmm_local_ai_sidecar"},
                }],
            },
        )
        self.assertFalse(_has_accepted_runtime_feature(
            (sidecar,), (sidecar.node_id,),
        ))
        self.assertFalse(_has_accepted_runtime_feature(
            (research, gameplay), (research.node_id,),
        ))
        self.assertTrue(_has_accepted_runtime_feature(
            (research, gameplay), (research.node_id, gameplay.node_id),
        ))
        self.assertFalse(_has_accepted_runtime_feature(
            (research, gameplay), ("absent-node",),
        ))

    def test_host_scaffold_is_not_first_feature_if_content_implementation_is_pending(self):
        from types import SimpleNamespace
        from minecraft_mod_ai.progressive_builds import _has_accepted_runtime_feature

        host = SimpleNamespace(
            node_id="generate-host-00000000",
            payload={
                "kind": "module-shard",
                "generation_stage": "host",
                "members": [{
                    "module_id": "host-ir", "kind": "typed_host",
                    "config": {"typed_plan_ir": {"schema_version": "mmm/typed-plan-ir-v1"}},
                }],
            },
        )
        item = SimpleNamespace(
            node_id="generate-content-00000001",
            payload={
                "kind": "module-shard",
                "generation_stage": "content",
                "members": [{
                    "module_id": "one-item", "kind": "item", "config": {},
                }],
            },
        )
        # A host command/IR scaffold is not proof that the feature source
        # has been authored while the approved content work still exists.
        self.assertFalse(_has_accepted_runtime_feature(
            (host, item), (host.node_id,),
        ))
        self.assertTrue(_has_accepted_runtime_feature(
            (host, item), (host.node_id, item.node_id),
        ))
        # A plan consisting only of executable typed-host work still has a
        # valid early build path; no general host ban is introduced.
        self.assertTrue(_has_accepted_runtime_feature(
            (host,), (host.node_id,),
        ))

    def test_persistent_paths_are_bound_to_approved_graph_hash(self):
        from minecraft_mod_ai.progressive_builds import progressive_persistent_directory
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            first = progressive_persistent_directory(
                output, "complete-colab-run", "sha256:" + "a" * 64,
            )
            second = progressive_persistent_directory(
                output, "complete-colab-run", "sha256:" + "b" * 64,
            )
            self.assertNotEqual(first, second)
            self.assertEqual(first.parent.name, "progressive-builds")
            self.assertEqual(first.name, "a" * 64)
            with self.assertRaises(ValueError):
                progressive_persistent_directory(output, "complete-colab-run", "bad")
            with self.assertRaises(ValueError):
                progressive_persistent_directory(output, "../escaped", "a" * 64)

    def test_snapshot_only_copies_required_platform_lock_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            internal = project / ".minecraft_ai"
            internal.mkdir()
            (internal / "platform-lock.json").write_text("{}", encoding="utf-8")
            (internal / "logs").mkdir()
            (internal / "logs" / "large.log").write_text("test", encoding="utf-8")
            (internal / "work-ledger.sqlite3").write_text("test", encoding="utf-8")
            (project / "gradle.properties").write_text("test", encoding="utf-8")
            inspected = []
            def checking_runner(*args, **kwargs):
                runner = _fake_runner(*args, **kwargs)
                original_build = runner.build

                def build(snapshot, *, run_gametest):
                    self.assertTrue(
                        (snapshot / ".minecraft_ai" / "platform-lock.json").exists()
                    )
                    self.assertFalse((snapshot / ".minecraft_ai" / "logs").exists())
                    self.assertFalse(
                        (snapshot / ".minecraft_ai" / "work-ledger.sqlite3").exists()
                    )
                    self.assertTrue((snapshot / "gradle.properties").exists())
                    inspected.append(True)
                    return original_build(snapshot, run_gametest=run_gametest)
                runner.build = build
                return runner

            with patch.object(progressive_builds, "GradleRunner", checking_runner):
                manager = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                manager.offer(("feature-1",))
                manager.close()
            self.assertEqual(inspected, [True])

    def test_resume_failed_prefix_retries_on_new_manager_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "feature.java").write_text("compiled later", encoding="utf-8")
            with patch.object(progressive_builds, "GradleRunner", _failed_runner):
                first = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertTrue(first.offer(("feature-a",)))
                first.close()
                self.assertFalse(first.best_jar)
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                resumed = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                )
                self.assertEqual(resumed.last_offered, ())
                self.assertTrue(resumed.offer(("feature-a",)))
                self.assertFalse(resumed.offer(("feature-a",)))
                resumed.close()
            self.assertEqual(len(resumed._receipts), 2)
            self.assertEqual(resumed._receipts[0]["status"], "FAILED")
            self.assertEqual(resumed._receipts[1]["status"], "BUILD_ONLY")
            self.assertTrue(Path(resumed.best_jar).is_file())

    def test_symlink_alias_of_accepted_jar_is_not_resumed(self):
        from minecraft_mod_ai.progressive_builds import _unaliased_file_within
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = root / "progressive-builds" / "jars"
            saved.mkdir(parents=True)
            actual = saved / "real.jar"
            actual.write_bytes(b"test")
            aliased = saved / "alias.jar"
            try:
                aliased.symlink_to(actual)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation unavailable")
            with self.assertRaisesRegex(ValueError, "PROGRESSIVE_FILE_SYMLINK"):
                _unaliased_file_within(aliased, saved)
            (root / "project").mkdir()
            index = root / "progressive-builds" / "index.json"
            index.write_text(json.dumps({
                "schema": "mmm/progressive-build-index-v1",
                "latest_verified_build_only_jar": str(aliased),
                "candidates": [{
                    "index": 1,
                    "status": "BUILD_ONLY",
                    "jar_path": str(aliased),
                    "jar_sha256": hashlib.sha256(actual.read_bytes()).hexdigest(),
                    "completed_generation_nodes": ["feature-a"],
                }],
            }), encoding="utf-8")
            manager = progressive_builds.ProgressiveBuildManager(
                project_root=root / "project", run_root=root, mod_id="testmod",
            )
            self.assertIsNone(manager.best_jar)
            self.assertEqual(manager.last_offered, ())
            manager.close()

    def test_lost_local_colab_runtime_restores_drive_jar_without_completing_nodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "OneFeature.java").write_text("source", encoding="utf-8")
            drive = root / "drive" / "runs" / "complete-colab-run"
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                initial = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=drive,
                )
                self.assertTrue(initial.offer(("feature-a",)))
                initial.close()
            original = initial.best_jar
            self.assertTrue(Path(original).is_file())
            shutil.rmtree(root / "progressive-builds")
            reopened = progressive_builds.ProgressiveBuildManager(
                project_root=project, run_root=root, mod_id="testmod",
                persistent_dir=drive,
            )
            restored = Path(reopened.best_jar)
            self.assertTrue(restored.is_file())
            self.assertEqual(restored.read_bytes(), Path(drive / "jars" /
                            Path(initial._receipts[0]["persistent_jar_path"]).name).read_bytes())
            self.assertEqual(reopened._receipts[0]["source"], "PERSISTENT_RECOVERY")
            self.assertFalse(reopened._receipts[0]["runtime_verified"])
            self.assertEqual(reopened.last_offered, ())
            reopened.close()

    def test_corrupted_drive_candidate_is_not_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "OneFeature.java").write_text("source", encoding="utf-8")
            drive = root / "drive" / "runs" / "complete-colab-run"
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                initial = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=drive,
                )
                initial.offer(("feature-a",))
                initial.close()
            latest = json.loads((drive / "latest.json").read_text(encoding="utf-8"))
            Path(latest["jar_path"]).write_bytes(b"corrupted")
            shutil.rmtree(root / "progressive-builds")
            reopened = progressive_builds.ProgressiveBuildManager(
                project_root=project, run_root=root, mod_id="testmod",
                persistent_dir=drive,
            )
            self.assertIsNone(reopened.best_jar)
            reopened.close()

    def test_rebuilding_smaller_prefix_does_not_replace_more_complete_drive_jar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "feature.java").write_text("feature", encoding="utf-8")
            drive = root / "drive" / "progressive-builds"
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                first = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=drive,
                )
                first.offer(("feature-a", "feature-b"))
                first.close()
            persisted_best = json.loads((drive / "latest.json").read_text(encoding="utf-8"))
            shutil.rmtree(root / "progressive-builds")
            with patch.object(progressive_builds, "GradleRunner", _fake_runner):
                resumed = progressive_builds.ProgressiveBuildManager(
                    project_root=project, run_root=root, mod_id="testmod",
                    persistent_dir=drive,
                )
                old_best = resumed.best_jar
                self.assertEqual(
                    resumed._receipts[-1]["source"], "PERSISTENT_RECOVERY",
                )
                resumed.offer(("feature-a",))
                resumed.close()
            self.assertEqual(resumed.best_jar, old_best)
            self.assertEqual(
                resumed._receipts[-1]["persistent_status"],
                "SKIPPED_REGRESSIVE_PREFIX",
            )
            self.assertEqual(
                json.loads((drive / "latest.json").read_text(encoding="utf-8")),
                persisted_best,
            )
            index = json.loads((root / "progressive-builds" / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["latest_verified_build_only_jar"], old_best)

    def test_local_resume_rejects_wrong_mod_identity_despite_matching_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            output = root / "progressive-builds"
            jar = output / "jars" / "candidate-0001.jar"
            jar.parent.mkdir(parents=True)
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr("fabric.mod.json", '{"id":"othermod"}')
            (output / "index.json").write_text(json.dumps({
                "schema": "mmm/progressive-build-index-v1",
                "latest_verified_build_only_jar": str(jar),
                "candidates": [{
                    "schema": "mmm/progressive-build-candidate-v1",
                    "status": "BUILD_ONLY",
                    "index": 1,
                    "jar_path": str(jar),
                    "jar_sha256": hashlib.sha256(jar.read_bytes()).hexdigest(),
                    "build_input_manifest_sha256": "sha256:" + "b" * 64,
                    "completed_generation_nodes": ["native-a"],
                    "runtime_verified": False,
                }],
            }), encoding="utf-8")
            manager = progressive_builds.ProgressiveBuildManager(
                project_root=project, run_root=root, mod_id="testmod",
            )
            self.assertIsNone(manager.best_jar)
            manager.close()

    def test_local_resume_requires_original_build_input_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            output = root / "progressive-builds"
            jar = output / "jars" / "candidate-0001.jar"
            jar.parent.mkdir(parents=True)
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr("fabric.mod.json", '{"id":"testmod"}')
            (output / "index.json").write_text(json.dumps({
                "schema": "mmm/progressive-build-index-v1",
                "latest_verified_build_only_jar": str(jar),
                "candidates": [{
                    "schema": "mmm/progressive-build-candidate-v1",
                    "status": "BUILD_ONLY",
                    "index": 1,
                    "jar_path": str(jar),
                    "jar_sha256": hashlib.sha256(jar.read_bytes()).hexdigest(),
                    "completed_generation_nodes": ["native-a"],
                    "runtime_verified": False,
                }],
            }), encoding="utf-8")
            manager = progressive_builds.ProgressiveBuildManager(
                project_root=project, run_root=root, mod_id="testmod",
            )
            self.assertIsNone(manager.best_jar)
            manager.close()

    def test_mode_respects_explicit_opt_in_and_colab_default(self):
        with patch.dict(os.environ, {"MMM_COLAB_SETUP_RECEIPT": "yes"}, clear=True):
            self.assertFalse(progressive_builds.progressive_builds_enabled())
        with patch.dict(os.environ, {"MMM_COLAB_SETUP_RECEIPT": "yes",
                                     "MMM_PROGRESSIVE_BUILDS": "1"}, clear=True):
            self.assertTrue(progressive_builds.progressive_builds_enabled())
        with patch.dict(os.environ, {"MMM_COLAB_SETUP_RECEIPT": "yes",
                                     "MMM_PROGRESSIVE_BUILDS": "off"}, clear=True):
            self.assertFalse(progressive_builds.progressive_builds_enabled())
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(progressive_builds.progressive_builds_enabled())


if __name__ == "__main__":
    unittest.main()


    def test_registered_items_do_not_count_as_gameplay_when_feature_implementation_pending(self):
        from types import SimpleNamespace
        from minecraft_mod_ai.progressive_builds import _has_accepted_runtime_feature

        def node(node_id, stage, kind, *, integration_type=None, dependencies=()):
            config = {"integration_type": integration_type} if integration_type else {}
            return SimpleNamespace(
                node_id=node_id,
                dependencies=dependencies,
                payload={
                    "kind": "module-shard", "generation_stage": stage,
                    "members": [{"module_id": node_id, "kind": kind, "config": config}],
                },
            )

        item = node("generated-item", "content", "item")
        host = node("generated-host", "host", "typed_host")
        gameplay = node(
            "generated-seasonal-feature", "content", "integration",
            integration_type="artifact_graph_owned",
            dependencies=("generated-item", "generated-host"),
        )
        graph = (item, host, gameplay)
        assert not _has_accepted_runtime_feature(graph, ("generated-item",))
        assert not _has_accepted_runtime_feature(graph, ("generated-item", "generated-host"))
        # Even a forged completed behavior cannot bypass its required inputs.
        assert not _has_accepted_runtime_feature(graph, ("generated-seasonal-feature",))
        assert _has_accepted_runtime_feature(
            graph, ("generated-item", "generated-host", "generated-seasonal-feature"),
        )
        # Item-only feature plans retain the previous build-only contract.
        assert _has_accepted_runtime_feature((item,), ("generated-item",))
        from minecraft_mod_ai.progressive_builds import _has_compilable_generation_prefix
        assert _has_compilable_generation_prefix(graph, ("generated-item",))
        assert not _has_compilable_generation_prefix(graph, ("generated-host",))
        assert not _has_compilable_generation_prefix(graph, ("generated-seasonal-feature",))
        # Preparation is not a generation-node ID. Its completed ledger gate
        # was checked before scheduling the actual content producer.
        prepared = node("prepared-item", "content", "item",
                        dependencies=("prepare-project",))
        assert _has_compilable_generation_prefix(
            (prepared, host, gameplay), ("prepared-item",),
        )
        research = node("research", "content", "integration",
                        integration_type=progressive_builds.RESEARCH_SHARD_INTEGRATION_TYPE)
        assert not _has_compilable_generation_prefix(
            (research, host, gameplay), ("research",),
        )


def test_progressive_error_survives_temporary_snapshot_removal(tmp_path, monkeypatch):
    def build(root, **kwargs):
        log = root / "gradle.log"
        log.write_text("* What went wrong:\nArtifact resolution failed.\n* Try:\n", encoding="utf-8")
        return SimpleNamespace(to_dict=lambda: {"status": "FAIL", "error": "Gradle build failed.",
            "commands": [{"name": "build", "exit_code": 1, "log_path": str(log)}]})

    monkeypatch.setattr(progressive_builds, "GradleRunner", lambda *a, **kw: SimpleNamespace(build=build))
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    result = progressive_builds._compile_candidate(snapshot, tmp_path, 1, ("first",), "example")
    assert not snapshot.exists()
    assert "Artifact resolution failed" in result["error"]
    assert result["status"] == "FAILED"
