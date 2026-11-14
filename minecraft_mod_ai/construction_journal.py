"""Durable first-pass model transcript for exact class and member decisions.

Only deterministic replay of the *same* prompt/schema/context is permitted.
Changing the task, target, source, or input invalidates the prior transcript.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .construction_state import PROTOCOL_VERSION
from .model_concurrency import (
    model_execution_publication,
    raise_if_model_execution_cancelled,
)

_LOCK = RLock()
# Serialize inference for the same durable binding only. Unrelated class/member
# journals retain their existing model parallelism.
_BINDING_LOCKS: dict[str, RLock] = {}


@contextmanager
def _exclusive_disk_journal(path: Path):
    """Cross-process lock around read -> model inference -> atomic publication.

    In-memory locks and disk CAS are insufficient across processes: two
    processes may read the same previous row then both successfully replace
    the journal. The lock is per exact journal, never global to all tasks.
    """
    try:
        import fcntl
    except ImportError as exc:
        raise RuntimeError("CONSTRUCTION_INFERENCE_OS_LOCK_REQUIRED") from exc
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600,
    )
    acquired = False
    try:
        deadline = time.monotonic() + 600.0
        while not acquired:
            raise_if_model_execution_cancelled()
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("CONSTRUCTION_INFERENCE_OS_LOCK_TIMEOUT")
                time.sleep(0.05)
            else:
                acquired = True
        yield
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _sha(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _canonical_messages(messages):
    """JSON metadata key order is not a change to the model's task.

    Durable responses are key-sorted. Re-embedding one in a later JSON prompt
    must hash identically after reload; Java/text strings inside it stay exact.
    """
    result = []
    for message in messages:
        row = dict(message)
        content = row.get("content")
        if isinstance(content, str):
            try:
                value = json.loads(content)
            except ValueError:
                pass
            else:
                if isinstance(value, (dict, list)):
                    row["content"] = _json(value)
        result.append(row)
    return result


class _ObservedFailureRouter:
    """Model-call adapter adding *actual* gameplay observations to correction prompts.

    Every source/member API delegates to the original router; this is not an
    off-policy synthetic fallback. Per-inference receipts remain independent.
    """
    def __init__(self, router, observation):
        self.router = router
        self._observation = observation

    def _messages(self, messages):
        return [*messages, {
            "role": "system",
            "content": (
                "The previous Minecraft implementation did not produce this "
                "observed gameplay outcome. Preserve the approved requirement; "
                "use the real precondition/result evidence below to correct only "
                "the current owned source. Do not claim verification."
            ),
        }, {
            "role": "user",
            "content": _json({"runtime_gameplay_observation": self._observation}),
        }]

    def generate_structured_data(self, role, messages, **kwargs):
        return self.router.generate_structured_data(
            role, self._messages(messages), **kwargs
        )

    def generate_java_source(self, role, messages, **kwargs):
        return self.router.generate_java_source(
            role, self._messages(messages), **kwargs
        )

    def __getattr__(self, name):
        return getattr(self.router, name)


class JournaledConstructionRouter:
    def __init__(self, router, project_root, spec, context):
        from .construction_implementation import construction_implementation_fingerprint
        observed = context.get("runtime_repair_feedback")
        self.router = (
            _ObservedFailureRouter(router, observed)
            if isinstance(observed, dict) else router
        )
        self.binding = _sha({
            "runtime_repair_feedback": observed,
            "schema": "mmm/construction-inference-v1",
            "construction_protocol": PROTOCOL_VERSION,
            "implementation": construction_implementation_fingerprint(),
            "authoring_contract": context.get('authoring_contract', {}),
            "spec": spec,
            "target": context["target"],
            "prerequisites": context["prerequisite_hashes"],
            "source_symbols": sorted(
                (key, row.get("source_hash"))
                for key, row in context.get("project_symbols", {}).items()
            ),
        })
        root = Path(project_root).resolve()
        self.path = root / ".mmm" / "construction_inference" / (self.binding + ".json")
        self.position = 0
        with _LOCK:
            self._binding_lock = _BINDING_LOCKS.setdefault(str(self.path), RLock())
        self.rows = []
        self._refresh()

    def _refresh(self):
        """Synchronize the local cursor with disk under this binding's lock.

        Another generator instance may have committed a row while this one was
        constructed. It must replay that row, not infer and overwrite it.
        """
        with _LOCK:
            if self.path.exists():
                envelope = json.loads(self.path.read_text(encoding="utf-8"))
                if (envelope.get("binding") != self.binding
                        or not isinstance(envelope.get("rows"), list)):
                    raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_INVALID")
                rows = envelope["rows"]
                if envelope.get("digest") != _sha(rows):
                    raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_CORRUPT")
                self.rows = rows
            else:
                self.rows = []
            if self.position > len(self.rows):
                raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_REWOUND")

    def __getattr__(self, name):
        return getattr(self.router, name)

    def generate_structured_data(self, role, messages, *, data_name, parameters, **kwargs):
        # The journal is a durable acceptance boundary even if its backend is
        # replaced by a mock, another adapter, or a future model implementation.
        # Never persist unchecked JSON merely because it has a response object.
        from .fixed_template_generation import _validate_native_arguments
        return self.generate_validated_structured_data(
            role, messages, data_name=data_name, parameters=parameters,
            validate=lambda value: dict(_validate_native_arguments(value, parameters)),
            **kwargs)

    def generate_validated_structured_data(
        self, role, messages, *, data_name, parameters, validate, infer=None, **kwargs,
    ):
        with self._binding_lock, _exclusive_disk_journal(self.path):
            self._refresh()
            return self._generate_validated_structured_data(
                role, messages, data_name=data_name, parameters=parameters,
                validate=validate, infer=infer, **kwargs,
            )

    def _generate_validated_structured_data(
        self, role, messages, *, data_name, parameters, validate, infer=None, **kwargs,
    ):
        """Publish one accepted answer, including when inference needs correction.

        An inference callback returns the raw and lowered values for a new
        answer. Replay checks and lowers the stored raw value without inference.
        """
        identity = _sha({"role": role, "messages": _canonical_messages(messages),
                         "data_name": data_name, "parameters": parameters,
                         "kwargs": kwargs})
        with _LOCK:
            index = self.position
            if index < len(self.rows):
                row = self.rows[index]
                if row.get("input_sha256") != identity:
                    raise ValueError("CONSTRUCTION_INFERENCE_REPLAY_DRIFT: " + str(index))
                accepted = validate(json.loads(row["response_json"]))
                self.position += 1
                return accepted
            if index != len(self.rows):
                raise ValueError("CONSTRUCTION_INFERENCE_GAP")
        # Do not hold the journal lock while running the model.
        if infer is None:
            result = self.router.generate_structured_data(
                role, messages, data_name=data_name, parameters=parameters, **kwargs)
            accepted = validate(result)
        else:
            result, accepted = infer(self.router)
        serialized = _json(result)
        with _LOCK:
            if len(self.rows) != index:
                raise ValueError("CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT")
            self._publish(identity, serialized)
        return accepted

    def _publish(self, identity, serialized):
        rows = [*self.rows, {"input_sha256": identity, "response_json": serialized}]
        envelope = {"binding": self.binding, "rows": rows, "digest": _sha(rows)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name("." + self.path.name + "." + uuid4().hex + ".tmp")
        try:
            tmp.write_text(_json(envelope), encoding="utf-8")
            with model_execution_publication():
                with _LOCK:
                    # A second process may have written since our last disk
                    # read. Never replace another committed inference record.
                    if self.path.exists():
                        current = json.loads(self.path.read_text(encoding="utf-8"))
                        if (current.get("binding") != self.binding
                                or current.get("digest") != _sha(current.get("rows"))
                                or current.get("rows") != self.rows):
                            raise ValueError("CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT")
                    elif self.rows:
                        raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_REWOUND")
                    tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self.rows = rows
        self.position += 1

    def generate_java_source(self, role, messages, *, data_name, source_frame, **kwargs):
        with self._binding_lock, _exclusive_disk_journal(self.path):
            self._refresh()
            return self._generate_java_source(
                role, messages, data_name=data_name,
                source_frame=source_frame, **kwargs,
            )

    def _generate_java_source(self, role, messages, *, data_name, source_frame, **kwargs):
        """Replay a previously validated declaration without consuming another LLM call.

        A source frame, prompt, or project change changes the identity and cannot
        silently reuse a different member. Failed decoding/validation is never saved.
        """
        identity = _sha({"role": role, "messages": _canonical_messages(messages),
                         "data_name": data_name, "source_frame": source_frame,
                         "kwargs": kwargs})
        with _LOCK:
            index = self.position
            if index < len(self.rows):
                row = self.rows[index]
                if row.get("input_sha256") != identity:
                    raise ValueError("CONSTRUCTION_INFERENCE_REPLAY_DRIFT: " + str(index))
                source = json.loads(row["response_json"])
                if not isinstance(source, str):
                    raise ValueError("CONSTRUCTION_INFERENCE_SOURCE_CORRUPT")
                from .construction_source_repair import validate_generated_java_source
                validated = validate_generated_java_source(source, source_frame,
                    source_frame["prefix"], source_frame["suffix"])
                self.position += 1
                return validated
            if index != len(self.rows):
                raise ValueError("CONSTRUCTION_INFERENCE_GAP")
        source = self.router.generate_java_source(role, messages,
            data_name=data_name, source_frame=source_frame, **kwargs)
        if not isinstance(source, str):
            raise ValueError("CONSTRUCTION_INFERENCE_SOURCE_REQUIRED")
        from .construction_source_repair import validate_generated_java_source
        validate_generated_java_source(source, source_frame,
            source_frame["prefix"], source_frame["suffix"])
        with _LOCK:
            if len(self.rows) != index:
                raise ValueError("CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT")
            self._publish(identity, _json(source))
        return source
