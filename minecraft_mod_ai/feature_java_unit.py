"""Build a Fabric feature from executable fragments and repair javac-owned ranges."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .host_java_imports import resolve_imports
from .java_member_diagnostics import _target_errors, _host_declared_neighbor_signatures
from .java_region_parser import _parse
from .token_budgeted_text import token_budgeted_text


INSTRUCTION = (
    "Implement the assigned gameplay focus within the original request. Reuse registered "
    "project content and real target APIs. Keep world and inventory changes on the server. "
    "Use the simplest working flow. Omit unrelated features, placeholders, external processes "
    "and networking. The host supplies package, imports, public class and Fabric lifecycle. "
    "Use simple names for visible types, fully qualified names to resolve ambiguity. "
    "Never emit imports, package, outer class or its constructor. "
)
CREATE = (
    "Write executable statements inside the supplied lifecycle method in initializer_body, "
    "without its outer braces. Start with registration or a call to your helper. "
    "Put additional class declarations (fields, methods and nested types) in members, "
    "or use the empty string when none are needed."
)
CORRECT = (
    "Correct only repair_regions. Each response key replaces the matching Java fragment "
    "exactly. Return method interiors without outer braces for body regions and entire "
    "declarations for declaration regions. Preserve all required behavior. Other code "
    "is retained by the host. Use compiler_feedback and verified target_signatures."
)


def feature_schema(regions):
    fields = {key: token_budgeted_text() for key in regions}
    if not fields:
        fields = {"initializer_body": token_budgeted_text(),
                  "members": token_budgeted_text({"type": "string"})}
    return {"type": "object", "properties": fields,
            "required": list(fields), "additionalProperties": False}


def initial_unit(task, answer):
    method = "onInitializeClient" if task["initializer"] == "ClientModInitializer" else "onInitialize"
    return (f"package {task['package']};\n\n"
            f"public final class {task['class']} implements net.fabricmc.api.{task['initializer']} {{\n"
            f"    @Override public void {method}() {{\n{answer['initializer_body']}\n    }}\n"
            f"{answer['members']}\n}}\n")


@dataclass(frozen=True)
class Region:
    start: int
    end: int
    kind: str
    signature: str = ""

    def describe(self, raw):
        return {"kind": self.kind, "signature": self.signature, "first_line": raw.count(b"\n", 0, self.start) + 1,
                "code": raw[self.start:self.end].decode()}


def _region(node, raw):
    body = node.child_by_field_name("body")
    if node.type == "method_declaration" and body is not None:
        return Region(body.start_byte + 1, body.end_byte - 1, "body",
                      raw[node.start_byte:body.start_byte].decode().strip())
    return Region(node.start_byte, node.end_byte, "declaration")


def repair_regions(source, diagnostic, filename):
    """Map target-file errors to disjoint outer members using javac lines and UTF-8 offsets."""
    errors = list(_target_errors(diagnostic, filename))
    if not errors:
        return {}, diagnostic
    raw, root = _parse(source)
    outer = next(n for n in root.named_children if n.type == "class_declaration")
    members = outer.child_by_field_name("body").named_children
    regions, feedback = {}, []
    for line, block in errors:
        node = next((n for n in members if n.start_point.row < line <= n.end_point.row + 1), None)
        if node is None:
            return {}, diagnostic
        span = _region(node, raw)
        if line < raw.count(b"\n", 0, span.start) + 1:
            return {}, diagnostic
        key = f"region_{node.start_point.row + 1}"
        regions[key] = span
        feedback.append(key + " " + block.split(filename + ":", 1)[-1])
    return regions, "\n".join(feedback)


def replace_regions(unit, compiled, regions, answer):
    # The host only inserted imports before the outer class. Translate the
    # parser's byte offsets back to the original unit, retaining no stale imports.
    raw = unit.encode()
    shift = len(compiled.encode()) - len(raw)
    for key in sorted(regions, key=lambda k: regions[k].start, reverse=True):
        span = regions[key]
        raw = raw[:span.start - shift] + answer[key].encode() + raw[span.end - shift:]
    return raw.decode()


def feature_scope(index, project, events):
    scope = defaultdict(set)
    for row in project:
        owner = row.partition(" :: ")[0]
        scope[owner.rsplit(".", 1)[-1]].add(owner)
    for event in events:
        for owner in (event["event_owner"], *event["parameters"], event["return_type"]):
            if index._accessible(owner):
                scope[owner.rsplit(".", 1)[-1]].add(owner)
    return scope


def author_unit(router, task, project, content, callbacks, index, verify, evidence, guard):
    from .direct_feature_source import feature_callbacks, feature_messages

    events = feature_callbacks(callbacks)
    scope = feature_scope(index, project, callbacks)
    regions, repair = {}, None
    unit = source = ""
    for attempt in range(3):
        schema = feature_schema(regions)
        payload = dict(task)
        if regions:
            raw = source.encode()
            payload["repair_regions"] = {key: span.describe(raw) for key, span in regions.items()}
        instruction = INSTRUCTION + (CORRECT if regions else CREATE)
        messages = feature_messages(router, instruction, payload, schema,
                                    project, content, events, repair, guard=guard)
        answer = router.generate_structured_data(
            "coder", messages, data_name="direct_feature_source", parameters=schema)
        proposed = (replace_regions(unit, source, regions, answer)
                    if regions else initial_unit(task, answer))
        try:
            compiled = resolve_imports(proposed, index, scope=scope)
        except ValueError as exc:
            if attempt == 2:
                raise
            # Invalid edits cannot replace the last parseable unit.
            repair = (proposed, str(exc), ())
            continue
        unit, source = proposed, compiled
        try:
            verify(source)
            return source
        except (RuntimeError, ValueError) as exc:
            if attempt == 2:
                raise
            diagnostic = str(exc)
            regions, feedback = repair_regions(source, diagnostic, task["class"] + ".java")
            candidate = (_host_declared_neighbor_signatures(source, selected_name="")
                         if regions else source)
            repair = (candidate, feedback, evidence(source, diagnostic))
