"""Recover exact, completed, side-effect-free planner responses from a result ZIP.

A trace records model output, not semantic approval. Recovered data MUST pass
the current ordinary planner validation and checkpoint publication paths.
Never recover tools, Java source, media, partial output, or a failed run's
terminal response. Only an explicitly supplied archive for the exact approved
plan activates this scope; a new request falls through to live inference.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid
import zipfile

from jsonschema import Draft202012Validator, ValidationError

_PLAN_MEMBERS = (
    "plan/proposal.json", "plan/production-input.json",
    "plan/prepared-proposal.json", "plan/execution-proposal.json",
)
_RUNTIME_FIELDS = frozenset({
    "max_tokens", "cache_prompt", "stream", "stream_options",
    "return_progress", "sse_ping_interval",
})
_MAX_MEMBER = 64 * 1024 * 1024
_MAX_TOTAL = 512 * 1024 * 1024
_MAX_JOURNALS = 4096
_ACTIVE: ContextVar[object | None] = ContextVar(
    "mmm_recovered_planner_completions", default=None)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ARCHIVE_REPLAY_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _loads(raw):
    return json.loads(raw, object_pairs_hook=_unique_pairs)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _key(model_id, payload):
    if (not isinstance(model_id, str) or not model_id
            or not isinstance(payload, Mapping)
            or payload.get("tools") or payload.get("grammar")
            or payload.get("reasoning_budget_tokens")
            or not isinstance(payload.get("json_schema"), Mapping)
            or not payload["json_schema"]):
        return None
    messages = payload.get("messages")
    if not isinstance(messages, (list, tuple)) or not messages:
        return None
    canonical_messages = []
    for message in messages:
        if (not isinstance(message, Mapping)
                or message.get("role") not in {"system", "user", "assistant"}
                or not isinstance(message.get("content"), str)
                or message.get("tool_calls")):
            return None
        copied = dict(message)
        # JSON context objects may be serialized in a different field order
        # after reading a saved plan. Values, arrays and all prose stay exact.
        try:
            content = _loads(copied["content"])
        except (ValueError, TypeError):
            pass
        else:
            if isinstance(content, (dict, list)):
                copied["content"] = _canonical(content)
        canonical_messages.append(copied)
    semantic = {key: value for key, value in payload.items()
                if key not in _RUNTIME_FIELDS}
    semantic["messages"] = canonical_messages
    if not semantic.get("tools"):
        semantic.pop("tools", None)
    return hashlib.sha256(_canonical([model_id, semantic]).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _Recorded:
    request_id: str
    response: dict
    prompt_tokens: int
    completion_tokens: int


def _read_record(archive, member):
    # Stream the journal; never extract an arbitrary ZIP member to disk.
    with archive.open(member) as handle:
        first = handle.readline()
        last = first
        for line in handle:
            if line.strip():
                last = line
    request, terminal = _loads(first), _loads(last)
    if (not isinstance(request, dict) or not isinstance(terminal, dict)
            or request.get("event") != "request"
            or terminal.get("event") != "response_finished"
            or terminal.get("status") != "complete"
            or terminal.get("partial") is not False
            or terminal.get("error") is not None
            or request.get("recording_error") or terminal.get("recording_error")
            or request.get("request_id") != terminal.get("request_id")):
        return None
    context = request.get("context", {})
    if context.get("role") != "planner":
        return None
    payload = request.get("payload")
    key = _key(context.get("model_id"), payload)
    if key is None:
        return None
    response = terminal.get("response", {})
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        return None
    choice = choices[0]
    message = choice.get("message", {})
    if (choice.get("finish_reason") != "stop" or choice.get("tool_call_deltas")
            or not isinstance(message.get("content"), str)
            or not message["content"].strip() or message.get("tool_calls")
            or message.get("reasoning_content") or message.get("reasoning")):
        return None
    usage = response.get("usage", {})
    if not isinstance(usage, dict):
        return None
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    maximum = payload.get("max_tokens")
    if (type(prompt) is not int or prompt <= 0 or type(completion) is not int
            or completion <= 0 or type(maximum) is not int or completion > maximum):
        return None
    # The current complete schema and host semantic validators run again
    # when the response is consumed. Reject malformed JSON even at import.
    Draft202012Validator(payload["json_schema"]).validate(_loads(message["content"]))
    return key, _Recorded(request["request_id"], response, prompt, completion)


def _plan_matches(archive, proposal, members):
    if not callable(getattr(proposal, "to_dict", None)):
        return False
    approved = proposal.to_dict()
    if not isinstance(approved, dict):
        return False
    authored = approved.get("game_design", {}).get("authored_plan", approved)
    if not isinstance(authored, dict) or authored.get("media_paths"):
        # The archived filenames do not prove current image/audio bytes.
        return False
    for name in _PLAN_MEMBERS:
        member = members.get(name)
        if member is not None and member.file_size <= _MAX_MEMBER:
            if _loads(archive.read(member)) == approved:
                return True
    return False


class _Recovery:
    def __init__(self, archive_path, proposal):
        path = Path(archive_path)
        self.rows = {}
        self.used = set()
        self.lock = threading.RLock()
        if not path.is_file() or path.stat().st_size > _MAX_TOTAL:
            raise ValueError("ARCHIVE_REPLAY_SIZE_INVALID")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        self.archive_sha256 = digest.hexdigest()
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            members = {member.filename: member for member in infos}
            if len(members) != len(infos):
                raise ValueError("ARCHIVE_REPLAY_DUPLICATE_MEMBER")
            run = members.get("run.json")
            if run is None or run.file_size > 65536:
                raise ValueError("ARCHIVE_REPLAY_RUN_IDENTITY_MISSING")
            identity = _loads(archive.read(run))
            if identity.get("stage") != "production" or not _plan_matches(archive, proposal, members):
                raise ValueError("ARCHIVE_REPLAY_APPROVED_PLAN_MISMATCH")
            journals = [
                member for member in infos
                if member.filename.startswith("traces/model_completions/")
                and member.filename.endswith(".jsonl")
                and not member.is_dir()
            ]
            if (len(journals) > _MAX_JOURNALS
                    or sum(m.file_size for m in journals) > _MAX_TOTAL
                    or any(m.file_size > _MAX_MEMBER for m in journals)):
                raise ValueError("ARCHIVE_REPLAY_JOURNAL_SIZE_INVALID")
            # A model can complete a valid JSON object immediately before a
            # downstream semantic failure. Do not pin that terminal response
            # to future attempts, including all journals tied at its timestamp.
            newest = max((m.date_time for m in journals), default=None)
            ambiguous = set()
            quarantined = 0
            for member in journals:
                if identity.get("status") == "FAILED" and member.date_time == newest:
                    quarantined += 1
                    continue
                try:
                    item = _read_record(archive, member)
                except (ValueError, TypeError, KeyError, AttributeError,
                        UnicodeError, ValidationError, zipfile.BadZipFile):
                    continue
                if item is None:
                    continue
                key, record = item
                if key in self.rows:
                    ambiguous.add(key)
                self.rows[key] = record
            for key in ambiguous:
                self.rows.pop(key, None)
        print("PRODUCTION_ARCHIVE_REPLAY:", "candidates=", len(self.rows),
              "terminal_quarantined=", quarantined, "ambiguous=", len(ambiguous),
              "archive_sha256=", self.archive_sha256, flush=True)

    def take(self, adapter, request, payload):
        from .model_context_budget import effective_context_tokens
        from .generation_output_budget import request_output_token_floor

        key = _key(adapter.config.model_id, payload)
        with self.lock:
            record = self.rows.get(key)
            if record is None or key in self.used:
                return None
            capacity = min(int(payload.get("max_tokens") or 0),
                           effective_context_tokens(adapter.config) - record.prompt_tokens)
            if capacity < max(record.completion_tokens, request_output_token_floor(request)):
                return None
            # A failed semantic consumer may request the identical decision
            # again. Do not deliver the same archived sample twice in a run.
            self.used.add(key)
            return record


@contextmanager
def recovered_planner_completions(archive_path, approved_proposal):
    recovery = None
    if archive_path is not None:
        try:
            recovery = _Recovery(archive_path, approved_proposal)
        except (OSError, ValueError, TypeError, KeyError, AttributeError,
                UnicodeError, RuntimeError, zipfile.BadZipFile) as exc:
            print("PRODUCTION_ARCHIVE_REPLAY_SKIPPED:", type(exc).__name__, flush=True)
    token = _ACTIVE.set(recovery)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def recovered_plain_turn(adapter, request):
    """Return an archived planner response, or None for ordinary live inference."""
    recovery = _ACTIVE.get()
    if (recovery is None or getattr(adapter.config, "role", None) != "planner"
            or request.tools or request.media_paths or request.response_format != "json"
            or not isinstance(request.response_schema, Mapping)):
        return None
    from .llama_server_hardware_policy import _server_payload
    from .model_adapters.llama_cpp_adapter import _plain_generation_response
    from .model_completion_trace import CompletionTrace, completion_trace_context
    from .model_concurrency import raise_if_model_execution_cancelled

    raise_if_model_execution_cancelled()
    payload = _server_payload(adapter, request)
    record = recovery.take(adapter, request, payload)
    if record is None:
        return None
    message = record.response["choices"][0]["message"]
    result = _plain_generation_response(message)
    # Preserve the provenance in the ordinary failure ZIP; a future recovery
    # can reuse this exact response again without claiming fresh inference.
    trace_payload = dict(payload)
    trace_payload["max_tokens"] = max(
        record.completion_tokens, int(payload.get("max_tokens") or 0))
    with completion_trace_context(
        role="planner", model_id=adapter.config.model_id,
        action=request.metadata.get("mmm_data_page") or request.task or "completion",
        source="archived_planner_completion", archive_sha256=recovery.archive_sha256,
        archived_request_id=record.request_id,
    ):
        trace = CompletionTrace("archive-" + uuid.uuid4().hex, trace_payload,
                                started_at=time.monotonic())
        try:
            trace.observe_body(_canonical(record.response), status_code=200)
        finally:
            trace.finish(saw_done=True)
    print("PRODUCTION_ARCHIVE_RESPONSE_REUSED:", record.request_id, flush=True)
    return result
