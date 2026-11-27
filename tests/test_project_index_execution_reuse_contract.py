from __future__ import annotations

import pytest

from minecraft_mod_ai import project_index_execution_reuse_contract as contract


class _FakeIndex:
    constructions = 0

    def __init__(self, project_root, *, policy=None) -> None:
        type(self).constructions += 1
        self.project_root = str(project_root)
        self.policy = policy
        self.updated: list[tuple[str, ...]] = []

    def update_files(self, paths) -> None:
        self.updated.append(tuple(str(path) for path in paths))


def _known_receipt() -> dict[str, object]:
    return {
        "status": "TUNED",
        "receipts": [
            {
                "operations": [
                    {"operation": "replace", "path": "gradle.properties"},
                    {
                        "operation": "replace",
                        "path": "src/main/resources/fabric.mod.json",
                    },
                ]
            }
        ],
    }


def test_receipt_updates_cached_post_generation_index(tmp_path) -> None:
    _FakeIndex.constructions = 0
    policy = object()

    @contract.execution_scoped
    def run():
        contract.mark_post_generation()
        first = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        contract.update_from_receipt(tmp_path, _known_receipt())
        second = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        return first, second

    first, second = run()

    assert first is second
    assert _FakeIndex.constructions == 1
    assert first.updated == [
        (
            "gradle.properties",
            "src/main/resources/fabric.mod.json",
        )
    ]


def test_unknown_mutating_receipt_evicts_cached_index(tmp_path) -> None:
    _FakeIndex.constructions = 0
    policy = object()

    @contract.execution_scoped
    def run():
        contract.mark_post_generation()
        first = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        contract.update_from_receipt(tmp_path, {"status": "TUNED"})
        second = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        return first, second

    first, second = run()

    assert first is not second
    assert _FakeIndex.constructions == 2
    assert first.updated == []


def test_execution_cache_never_leaks_between_runs(tmp_path) -> None:
    _FakeIndex.constructions = 0
    policy = object()

    @contract.execution_scoped
    def run():
        contract.mark_post_generation()
        first = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        second = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        return first, second

    first_run = run()
    second_run = run()

    assert first_run[0] is first_run[1]
    assert second_run[0] is second_run[1]
    assert first_run[0] is not second_run[0]
    assert _FakeIndex.constructions == 2


def test_pre_generation_index_construction_is_not_cached(tmp_path) -> None:
    _FakeIndex.constructions = 0
    policy = object()

    @contract.execution_scoped
    def run():
        before_one = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        before_two = contract.project_index(_FakeIndex, tmp_path, policy=policy)
        return before_one, before_two

    before_one, before_two = run()

    assert before_one is not before_two
    assert _FakeIndex.constructions == 2


def test_unknown_status_evicts_but_explicit_unchanged_preserves(tmp_path):
    @contract.execution_scoped
    def run():
        contract.mark_post_generation()
        first = contract.project_index(_FakeIndex, tmp_path)
        contract.update_from_receipt(tmp_path, {"status": "UNCHANGED"})
        assert contract.project_index(_FakeIndex, tmp_path) is first
        contract.update_from_receipt(tmp_path, {})
        assert contract.project_index(_FakeIndex, tmp_path) is not first
    run()


def test_failed_update_evicts_all_root_policies_not_other_roots(tmp_path):
    class BrokenIndex(_FakeIndex):
        def update_files(self, paths):
            super().update_files(paths)
            raise OSError("index read failed")

    policies = [object(), object()]
    other_root = tmp_path / "other"

    @contract.execution_scoped
    def run():
        contract.mark_post_generation()
        first = contract.project_index(_FakeIndex, tmp_path, policy=policies[0])
        broken = contract.project_index(BrokenIndex, tmp_path, policy=policies[1])
        other = contract.project_index(_FakeIndex, other_root)
        with pytest.raises(OSError, match="index read failed"):
            contract.update_from_receipt(tmp_path, _known_receipt())
        assert first.updated and broken.updated
        assert contract.project_index(_FakeIndex, tmp_path, policy=policies[0]) is not first
        assert contract.project_index(BrokenIndex, tmp_path, policy=policies[1]) is not broken
        assert contract.project_index(_FakeIndex, other_root) is other
    run()
