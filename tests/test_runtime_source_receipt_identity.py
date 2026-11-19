"""A hash-valid DAG result must not become another task's source evidence."""
from copy import deepcopy
import pytest

from minecraft_mod_ai.runtime_source_scheduler import (
    SourceWorkExecutionBlocked,
    execute_source_work_dag,
)


def _graph():
    return {
        "schema_version": "mmm/runtime-source-work-v1",
        "source_name": "requested_runtime_source",
        "tasks": [{"id": "a", "kind": "occurrence_hook", "depends_on": []}],
    }


def _receipt():
    return execute_source_work_dag(
        _graph(), {"occurrence_hook": lambda task, previous: {"actual": 1}},
    )["receipts"]


@pytest.mark.parametrize("field,wrong", [
    ("task_id", "another_job"),
    ("kind", "runtime_producer"),
    ("status", "source_materialized"),
])
def test_replay_never_accepts_a_different_kind_or_task(field, wrong):
    prior = deepcopy(_receipt())
    prior["a"][field] = wrong
    def unavailable(*args):
        raise SourceWorkExecutionBlocked("a", "REPLAY_SOURCE_RECEIPT_INVALID")
    with pytest.raises(SourceWorkExecutionBlocked):
        execute_source_work_dag(
            _graph(), {"occurrence_hook": unavailable}, accepted=prior)


@pytest.mark.parametrize("field,wrong", [
    ("runtime_verified", True),
    ("result_sha256", "forged"),
])
def test_replay_invalid_proof_hash_or_runtime_assertion_blocks(field, wrong):
    prior = deepcopy(_receipt())
    prior["a"][field] = wrong
    def unavailable(*args):
        raise SourceWorkExecutionBlocked("a", "REPLAY_SOURCE_RECEIPT_INVALID")
    with pytest.raises(SourceWorkExecutionBlocked):
        execute_source_work_dag(
            _graph(), {"occurrence_hook": unavailable}, accepted=prior)


def test_valid_source_receipt_replays_without_an_executor():
    prior = _receipt()
    replay = execute_source_work_dag(_graph(), {}, accepted=prior)
    assert replay["receipts"] == prior


def test_empty_non_mapping_receipt_is_rejected_not_implicitly_reset():
    with pytest.raises(ValueError, match="SOURCE_WORK_ACCEPTED_RECEIPTS_INVALID"):
        execute_source_work_dag(_graph(), {}, accepted=[])
