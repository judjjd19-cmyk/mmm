"""Durable first-pass model transcript for exact class and member decisions.

Only deterministic replay of the *same* prompt/schema/context is permitted.
Changing the task, target, source, or input invalidates the prior transcript.
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from uuid import uuid4

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from .construction_state import PROTOCOL_VERSION
from .model_concurrency import model_execution_publication

_LOCK = RLock()


@contextmanager
def _journal_file_guard(path: Path):
    """Cross-process short publication lock for this exact journal identity.

    Thread locks alone cannot protect two independent Colab kernels or
    Windows workers. Inference stays outside the lock; disk verification,
    compare-and-publish stay inside it.
    """
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\x00")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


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
        delegate = getattr(self.router, name)
        if name == "generate_source_member_candidate":
            return lambda role, messages, **kwargs: delegate(
                role, self._messages(messages), **kwargs)
        return delegate


class JournaledConstructionRouter:
    def __init__(self, router, project_root, spec, context):
        from .construction_implementation import construction_implementation_fingerprint
        self.typed_java_only = bool(context.get("typed_java_only"))
        observed = context.get("runtime_repair_feedback")
        self.router = (
            _ObservedFailureRouter(router, observed)
            if isinstance(observed, dict) else router
        )
        base_binding = _sha({
            "runtime_repair_feedback": observed,
            "typed_java_only": self.typed_java_only,
            "source_generation_recovery": context.get("source_generation_recovery"),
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
        directory = root / ".mmm" / "construction_inference"
        self._base_binding = base_binding
        self._decode_recovery_marker = directory / (base_binding + ".decode-recovery.json")
        with _journal_file_guard(self._decode_recovery_marker):
            self._decode_recovery_epoch = self._read_decode_recovery_epoch()
        # A failed decode can leave a valid but path-dependent transcript
        # prefix behind. The retry uses a separate, durable journal identity;
        # no accepted result is edited or silently replayed for a new input.
        self.binding = (base_binding if self._decode_recovery_epoch == 0
                        else _sha({"base": base_binding,
                                   "decode_recovery_epoch": self._decode_recovery_epoch}))
        self.path = directory / (self.binding + ".json")
        self.position = 0
        with _LOCK:
            with _journal_file_guard(self.path):
                self.rows = self._disk_rows()

    def _read_decode_recovery_epoch(self):
        marker = self._decode_recovery_marker
        if not marker.is_file():
            return 0
        data = json.loads(marker.read_text(encoding="utf-8"))
        if (not isinstance(data, dict)
                or data.get("base_binding") != self._base_binding
                or type(data.get("epoch")) is not int or data["epoch"] < 1):
            raise ValueError("CONSTRUCTION_DECODE_RECOVERY_MARKER_INVALID")
        return data["epoch"]

    def _record_decode_failure(self, exc):
        # Only a model transport's witnessed repetition loop can fork the
        # durable transcript. A changed source prompt without such evidence
        # is still CONSTRUCTION_INFERENCE_REPLAY_DRIFT, never auto-accepted.
        from .model_adapters.llama_cpp_adapter import _is_degenerate_decode_error
        if not _is_degenerate_decode_error(exc):
            return
        marker = self._decode_recovery_marker
        with _journal_file_guard(marker):
            current = self._read_decode_recovery_epoch()
            if current != self._decode_recovery_epoch:
                return
            data = {"base_binding": self._base_binding, "epoch": current + 1}
            tmp = marker.with_name("." + marker.name + "." + uuid4().hex + ".tmp")
            try:
                tmp.write_text(_json(data), encoding="utf-8")
                with model_execution_publication():
                    tmp.replace(marker)
            finally:
                tmp.unlink(missing_ok=True)

    def _disk_rows(self):
        if not self.path.exists():
            return []
        envelope = json.loads(self.path.read_text(encoding="utf-8"))
        if envelope.get("binding") != self.binding or not isinstance(envelope.get("rows"), list):
            raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_INVALID")
        rows = envelope["rows"]
        if envelope.get("digest") != _sha(rows):
            raise ValueError("CONSTRUCTION_INFERENCE_JOURNAL_CORRUPT")
        return rows

    def _refresh_rows(self):
        """Reuse another kernel's accepted prefix before starting new inference."""
        with _journal_file_guard(self.path):
            disk_rows = self._disk_rows()
            if disk_rows != self.rows:
                if disk_rows[:len(self.rows)] != self.rows:
                    raise ValueError("CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT")
                self.rows = disk_rows

    def __getattr__(self, name):
        if self.typed_java_only and name in {"generate_source_member_candidate", "generate_text"}:
            raise AttributeError("CONSTRUCTION_RAW_JAVA_ROUTE_RETIRED: " + name)
        return getattr(self.router, name)

    def generate_structured_data(self, role, messages, *, data_name, parameters, **kwargs):
        """Publish only validated structured data, not a model's raw guess.

        Previously any JSON response was durably checkpointed *before* its
        caller enforced the supplied schema. A malformed answer could poison
        every resumed attempt at the same source job. The journal must
        enforce the actual host contract on both first publication and replay.
        This applies to all structured construction work, not a feature prompt.
        """
        from .fixed_template_generation import _validate_native_arguments

        def validate(value):
            return _validate_native_arguments(value, parameters)

        return self.generate_validated_structured_data(
            role, messages, data_name=data_name, parameters=parameters,
            validate=validate, **kwargs)

    def generate_validated_structured_data(
        self, role, messages, *, data_name, parameters, validate, infer=None, **kwargs,
    ):
        """Publish one accepted answer, including when inference needs correction.

        An inference callback returns the raw and lowered values for a new
        answer. Replay checks and lowers the stored raw value without inference.
        """
        identity = _sha({"role": role, "messages": _canonical_messages(messages),
                         "data_name": data_name, "parameters": parameters,
                         "kwargs": kwargs})

        def checked(value):
            # An infer callback may intentionally author a *larger* logical
            # transaction from bounded page schemas. That callback owns
            # validating its aggregate. For ordinary single-call structured
            # work, however, the declared schema is always the publication
            # contract, even if the caller's custom lowerer omits that check.
            if infer is None:
                from .fixed_template_generation import _validate_native_arguments
                value = _validate_native_arguments(value, parameters)
            return validate(value)

        with _LOCK:
            self._refresh_rows()
            index = self.position
            if index < len(self.rows):
                row = self.rows[index]
                if row.get("input_sha256") != identity:
                    raise ValueError("CONSTRUCTION_INFERENCE_REPLAY_DRIFT: " + str(index))
                accepted = checked(json.loads(row["response_json"]))
                self.position += 1
                return accepted
            if index != len(self.rows):
                raise ValueError("CONSTRUCTION_INFERENCE_GAP")
        # Do not hold the journal lock while running the model.
        try:
            if infer is None:
                result = self.router.generate_structured_data(
                    role, messages, data_name=data_name, parameters=parameters, **kwargs)
                accepted = checked(result)
            else:
                result, accepted = infer(self.router)
        except Exception as exc:
            self._record_decode_failure(exc)
            raise
        serialized = _json(result)
        with _LOCK:
            if len(self.rows) != index:
                raise ValueError("CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT")
            self._publish(identity, serialized)
        return accepted

    def _publish(self, identity, serialized):
        rows = [*self.rows, {"input_sha256": identity, "response_json": serialized}]
        envelope = {"binding": self.binding, "rows": rows, "digest": _sha(rows)}
        # Both inference entrypoints call this with _LOCK held. The filesystem
        # guard is also required: each Python process has a different _LOCK,
        # and another JournaledConstructionRouter may have a stale snapshot.
        with _journal_file_guard(self.path):
            disk_rows = self._disk_rows()
            if disk_rows != self.rows:
                raise ValueError(
                    "CONSTRUCTION_INFERENCE_CONCURRENT_CONFLICT: "
                    "another process published a new inference position"
                )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name("." + self.path.name + "." + uuid4().hex + ".tmp")
            try:
                tmp.write_text(_json(envelope), encoding="utf-8")
                with model_execution_publication():
                    tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
        self.rows = rows
        self.position += 1

    def generate_java_source(self, role, messages, *, data_name, source_frame, **kwargs):
        """Replay a previously validated declaration without consuming another LLM call.

        A source frame, prompt, or project change changes the identity and cannot
        silently reuse a different member. Failed decoding/validation is never saved.
        """
        if self.typed_java_only:
            raise ValueError("CONSTRUCTION_RAW_JAVA_ROUTE_RETIRED")
        identity = _sha({"role": role, "messages": _canonical_messages(messages),
                         "data_name": data_name, "source_frame": source_frame,
                         "kwargs": kwargs})
        with _LOCK:
            self._refresh_rows()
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
        try:
            source = self.router.generate_java_source(role, messages,
                data_name=data_name, source_frame=source_frame, **kwargs)
        except Exception as exc:
            self._record_decode_failure(exc)
            raise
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
