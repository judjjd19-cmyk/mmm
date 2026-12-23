"""Build a Fabric feature from executable fragments and repair javac-owned ranges."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import chain

from .host_java_imports import resolve_imports
from .java_member_diagnostics import CompilerProgress, _target_errors, _host_declared_neighbor_signatures
from .java_region_parser import _parse
from .token_budgeted_text import token_budgeted_text


INSTRUCTION = (
    "Implement the assigned gameplay focus within the original request. Reuse registered "
    "project content and real target APIs. Keep world and inventory changes on the server. "
    "Overlapping requirements describe one implementation. Share state, timing and "
    "event handlers across the whole request. The host already initializes dependencies. "
    "Connect every gameplay_actions trigger to its effects. Reuse one authoritative state from creation "
    "through updates and consumption. Use shared_state readState_ getters for decisions and writeState_ "
    "only for writable fields. Never independently derive a managed field. For scoped fields pass a map "
    "with the exact context_key and stable string identity (dimension ID for world, dimension ID plus "
    "':' plus packed position for block, UUID for player). Keep domain values exact. "
    "The host supplies each action's call method. Invoke it, do not declare it or repeat its effects. "
    "Call void methods as statements. Use static nested types for shared helpers. "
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
    "exactly. Return only the selected statements for statement regions, method interiors "
    "without outer braces for body regions and entire declarations for declaration regions. "
    "For statement regions, parameters and locals listed in signature are already declared "
    "above; reuse them and never re-declare them. Preserve required behavior and visible "
    "local names. Other code is retained by the host. Use compiler_feedback and verified "
    "target_signatures."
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

    def encode(self, text):
        if self.kind == "body":
            text = "\n" + text + "\n"
        return text.encode()

    def diagnostics(self, raw, issues):
        first = raw.count(b"\n", 0, self.start) + 1
        last = raw.count(b"\n", 0, self.end) + 1
        return [block for line, block in issues if first <= line <= last]

    def describe(self, raw):
        return {"kind": self.kind, "signature": self.signature, "first_line": raw.count(b"\n", 0, self.start) + 1,
                "code": raw[self.start:self.end].decode()}


def _contains(node, line):
    return node.start_point.row < line <= node.end_point.row + 1


def _references(node, identifiers):
    if node.type == "identifier":
        return node.text in identifiers
    return any(_references(child, identifiers) for child in node.named_children)


def _statement_groups(body, lines):
    """Keep dependent local uses, without matching comments or substrings."""
    selected = []
    pending = set()
    for node in body.named_children:
        marked = any(_contains(node, n) for n in lines)
        if not marked and not (pending and _references(node, pending)):
            if selected:
                yield selected
                selected = []
            continue
        selected.append(node)
        if node.type == "local_variable_declaration":
            pending.update(child.child_by_field_name("name").text for child in node.named_children
                           if child.type == "variable_declarator")
    if selected:
        yield selected


def _callback_scope(body, line):
    """Select the innermost callback whose block contains the diagnostic."""
    scope = body
    node = body
    while node is not None:
        if (node.type == "block" and node.parent.type == "lambda_expression"
                and node.start_point.row < line - 1 < node.end_point.row):
            scope = node
        node = next((n for n in node.named_children if _contains(n, line)), None)
    return scope


def _visible_locals(scope, start):
    """Describe local declarations preceding an edit in its enclosing blocks."""
    names = []
    while scope is not None and scope.type != "method_declaration":
        if scope.type == "block":
            for child in scope.named_children:
                if child.start_byte >= start:
                    break
                if child.type == "local_variable_declaration":
                    kind = child.child_by_field_name("type").text.decode()
                    names.extend(kind + " " + n.child_by_field_name("name").text.decode()
                                 for n in child.named_children if n.type == "variable_declarator")
        start, scope = scope.start_byte, scope.parent
    return " / locals: " + ", ".join(names) if names else ""


def _statement_regions(body, lines, raw, signature):
    scopes = defaultdict(list)
    for line in lines:
        scopes[_callback_scope(body, line)].append(line)
    spans = []
    for scope, issues in scopes.items():
        header = signature
        if scope != body:
            start = raw.rfind(b"\n", 0, scope.parent.start_byte) + 1
            header += " / " + raw[start:scope.start_byte].decode().strip()
        for group in _statement_groups(scope, issues):
            start = group[0].start_byte
            spans.append(Region(start, group[-1].end_byte, "statements", header + _visible_locals(scope, start)))
    # A failed enclosing invocation already owns its nested callback edits.
    result = []
    for span in sorted(spans, key=lambda r: (r.start, -r.end)):
        if not result or result[-1].end <= span.start:
            result.append(span)
    return result


_LOCAL_SCOPE_ERRORS = (
    "is already defined in",
    "might not have been initialized",
    "cannot assign a value to final variable",
)


def _has_local_scope_error(issues):
    return any(marker in block for _, block in issues for marker in _LOCAL_SCOPE_ERRORS)


def _nested_members(body, issues):
    members = [item for child in body.named_children
               for item in (child.named_children if child.type == "enum_body_declarations" else [child])
               if item.type.endswith("_declaration")]
    grouped = defaultdict(list)
    for line, block in issues:
        matches = [child for child in members if _contains(child, line)]
        if len(matches) != 1:
            return {}
        grouped[matches[0]].append((line, block))
    return grouped


def _member_regions(node, raw, issues):
    """Descend a nested type only when every error maps to a concrete member."""
    if node.type in {"class_declaration", "record_declaration", "enum_declaration", "interface_declaration"}:
        grouped = _nested_members(node.child_by_field_name("body"), issues)
        if grouped:
            return [part for member, sub in grouped.items() for part in _member_regions(member, raw, sub)]
    return _leaf_regions(node, raw, issues)


def _leaf_regions(node, raw, issues):
    body = node.child_by_field_name("body")
    if node.type != "method_declaration" or body is None:
        return [Region(node.start_byte, node.end_byte, "declaration")]
    lines = [line for line, _ in issues]
    signature = raw[node.start_byte:body.start_byte].decode().strip()
    if not _has_local_scope_error(issues):
        spans = _statement_regions(body, lines, raw, signature)
        if all(any(raw.count(b"\n", 0, part.start) < line <= raw.count(b"\n", 0, part.end) + 1
                   for part in spans) for line in lines):
            return spans
    if any(line <= body.start_point.row + 1 for line in lines):
        return [Region(node.start_byte, node.end_byte, "declaration")]
    return [Region(body.start_byte + 1, body.end_byte - 1, "body", signature)]


def _group_errors(members, errors, filename):
    grouped = defaultdict(list)
    for line, block in errors:
        node = next((n for n in members if _contains(n, line)), None)
        if node is None:
            return {}
        grouped[node].append((line, block.split(filename + ":", 1)[-1]))
    return grouped


def repair_regions(source, diagnostic, filename):
    """Use target-file lines for selection and UTF-8 byte ranges for replacement."""
    errors = list(_target_errors(diagnostic, filename))
    if not errors:
        return {}, diagnostic
    raw, root = _parse(source)
    outer = next(n for n in root.named_children if n.type == "class_declaration")
    members = outer.child_by_field_name("body").named_children
    grouped = _group_errors(members, errors, filename)
    if not grouped:
        return {}, diagnostic
    regions, feedback = {}, []
    for node, issues in grouped.items():
        for span in _member_regions(node, raw, issues):
            key = f"region_{len(regions) + 1}"
            regions[key] = span
            feedback.extend(key + " " + block for block in span.diagnostics(raw, issues))
    return regions, "\n".join(feedback)


def replace_regions(unit, compiled, regions, answer):
    # The host only inserted imports before the outer class. Translate the
    # parser's byte offsets back to the original unit, retaining no stale imports.
    raw = unit.encode()
    shift = len(compiled.encode()) - len(raw)
    for key in sorted(regions, key=lambda k: regions[k].start, reverse=True):
        span = regions[key]
        replacement = span.encode(answer[key])
        raw = raw[:span.start - shift] + replacement + raw[span.end - shift:]
    return raw.decode()


def _project_types(index, owners):
    """Use the resolved public signatures of the actual materialized dependencies."""
    from .java_operation_ir import parameter_types

    for owner in owners:
        for key in index.members.get(owner, ()):
            row = index.symbols[key]
            if (row.get("provenance") == "materialized_source" and row.get("static")
                    and row.get("access", 0) & 1):
                yield row["return_type"]
                yield from parameter_types(row)


def _event_types(events):
    for event in events:
        yield event["event_owner"]
        yield from event["parameters"]
        yield event["return_type"]


def feature_scope(index, project, events):
    scope = defaultdict(set)
    owners = {row.partition(" :: ")[0] for row in project}
    for owner in owners:
        scope[owner.rsplit(".", 1)[-1]].add(owner)
    for name in chain(_project_types(index, owners), _event_types(events)):
        owner = name.split("[", 1)[0]
        if index._accessible(owner):
            scope[owner.rsplit(".", 1)[-1]].add(owner)
    return scope


def _propose(router, task, inputs, guard, unit, source, regions, repair):
    from .direct_feature_source import feature_messages

    project, content, events = inputs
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
    if regions:
        return replace_regions(unit, source, regions, answer)
    return initial_unit(task, answer)


def author_unit(router, task, project, content, callbacks, index, verify, evidence, guard):
    from .direct_feature_source import feature_callbacks

    events = feature_callbacks(callbacks, index=index)
    scope = feature_scope(index, project, callbacks)
    regions, repair = {}, None
    unit = source = ""
    syntax_repaired = False
    progress = CompilerProgress()
    filename = task["class"] + ".java"
    while True:
        proposed = _propose(router, task, (project, content, events), guard,
                            unit, source, regions, repair)
        try:
            unresolved = {}
            compiled = resolve_imports(proposed, index, scope=scope, unresolved=unresolved)
        except ValueError as exc:
            if syntax_repaired:
                raise
            syntax_repaired = True
            # Invalid edits cannot replace the last parseable unit.
            repair = (proposed, str(exc), ())
            continue
        unit, source = proposed, compiled
        try:
            verify(source)
            return source
        except (RuntimeError, ValueError) as exc:
            diagnostic = str(exc)
            if not progress.advance(diagnostic, filename):
                raise
            regions, feedback = repair_regions(source, diagnostic, filename)
            if unresolved:
                feedback = "Qualify ambiguous types at their uses: " + str(unresolved) + "\n" + feedback
            candidate = (_host_declared_neighbor_signatures(source, selected_name="")
                         if regions else source)
            repair = (candidate, feedback, evidence(source, diagnostic))
