"""Locate compiler-rejected Java members and their declared neighbor APIs."""
from __future__ import annotations

import re
from collections import Counter

from .java_region_parser import _parse


def _failing_member(source: str, diagnostic: str, *, filename: str):
    first = next(_target_errors(diagnostic, filename), None)
    if first:
        line = first[0]
    else:
        # Older non-javac checks use a bare line number. Never apply a
        # companion file's diagnostic to the same line in the target.
        fallback = (re.search(rf"(?<![\w$]){re.escape(filename)}:(\d+):", diagnostic)
                    or re.search(r"\bline\s+(\d+)\b", diagnostic))
        if not fallback or _JAVAC_HEADER.search(diagnostic):
            raise ValueError("JAVA_HOST_REPAIR_NO_SOURCE_LINE")
        line = int(fallback[1])
    raw, root = _parse(source)
    candidates = []

    def visit(node):
        if node.type in {"method_declaration", "constructor_declaration"}:
            body = node.child_by_field_name("body")
            if body is not None and node.start_point.row < line <= node.end_point.row + 1:
                candidates.append((node, body))
        for child in node.named_children:
            visit(child)

    visit(root)
    if not candidates:
        raise ValueError("JAVA_HOST_REPAIR_NOT_A_MEMBER_DIAGNOSTIC")
    node, body = min(candidates, key=lambda pair: (
        pair[0].end_byte - pair[0].start_byte))
    kind = ("constructor" if node.type == "constructor_declaration" else "method")
    prefix = raw[node.start_byte:body.start_byte + 1].decode("utf-8") + "\n"
    original = raw[node.start_byte:node.end_byte].decode("utf-8")
    frame = {"kind": kind, "prefix": prefix, "suffix": "\n}"}
    return raw, node, original, frame


_JAVAC_HEADER = re.compile(
    r"(?m)^(?:JAVA_PROJECT_ANALYSIS_FAILED: )?(?P<path>[^\n]+?\.java):"
    r"(?P<line>\d+):\s*error:"
)


def _target_errors(diagnostic, filename):
    headers = list(_JAVAC_HEADER.finditer(diagnostic))
    for i, match in enumerate(headers):
        path = match["path"].replace("\\", "/")
        if path != filename and not path.endswith("/" + filename):
            continue
        end = headers[i + 1].start() if i + 1 < len(headers) else len(diagnostic)
        yield int(match["line"]), diagnostic[match.start():end].strip()


def _first_compiler_error(diagnostic: str, *, filename: str) -> str:
    return next((text for _, text in _target_errors(diagnostic, filename)), diagnostic)


def member_compiler_errors(diagnostic, filename, node):
    """Keep each javac block whose line belongs to this declaration."""
    return "\n".join(text for line, text in _target_errors(diagnostic, filename)
                     if node.start_point.row < line <= node.end_point.row + 1) or diagnostic


class MemberRepairBudget:
    """A fixed allowance for each declaration present before the first repair."""

    def __init__(self, limit):
        self.limit = limit
        self.remaining = None

    def take(self, source, diagnostic, filename):
        first = next(_target_errors(diagnostic, filename), None)
        # Non-javac verifier errors keep the shared file allowance.
        selected = None
        members = []
        if self.limit and (first or self.remaining is None):
            _, root = _parse(source)
            pending = [root]
            while pending:
                node = pending.pop()
                if node.type in {"method_declaration", "constructor_declaration", "field_declaration"}:
                    members.append(node)
                else:
                    pending.extend(reversed(node.named_children))
            # A body-only repair may change line offsets and imports. The
            # enclosing fixed declarations keep their source order.
            selected = next((i for i, node in enumerate(members)
                             if first and node.start_point.row < first[0] <= node.end_point.row + 1), None)
        if self.remaining is None:
            self.remaining = dict.fromkeys([None, *range(len(members))], self.limit)
        if self.remaining.get(selected, 0) == 0:
            return False
        self.remaining[selected] -= 1
        return True


_TYPE_DECLARATIONS = {
    "class_declaration",
    "interface_declaration",
    "enum_declaration",
    "record_declaration",
}


def _host_declared_neighbor_signatures(source: str, *, selected_name: str) -> list[str]:
    """Expose the actual generated owner ABI to a *single-member* compiler fix.

    Do not ask the 9B model to invent argument producers or neighboring method
    arities. These are parsed declarations from the candidate and are only
    candidates, NOT evidence that javac accepted the member bodies.
    """
    raw, root = _parse(source)
    declarations = []

    def visit(node, enclosing: tuple[str, ...] = ()):
        prefix = ".".join(enclosing[1:])
        if node.type in {"method_declaration", "constructor_declaration", "record_declaration"}:
            body = node.child_by_field_name("body")
            if body is not None:
                header = raw[node.start_byte:body.start_byte].decode("utf-8").strip()
                if header != selected_name:
                    declarations.append(f"{prefix}: {header}" if prefix else header)
        elif node.type == "field_declaration":
            header = raw[node.start_byte:node.end_byte].decode("utf-8").strip()
            declarations.append(f"{prefix}: {header}" if prefix else header)
        if node.type not in {"method_declaration", "constructor_declaration"}:
            next_enclosing = enclosing
            if node.type in _TYPE_DECLARATIONS:
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    next_enclosing = (
                        *enclosing,
                        raw[name_node.start_byte:name_node.end_byte].decode("utf-8"),
                    )
            for child in node.named_children:
                visit(child, next_enclosing)

    visit(root)
    return declarations


def _diagnostic_key(block):
    """Ignore temporary paths, source coordinates, code excerpts and carets."""
    header, *details = block.splitlines()
    facts = ("symbol:", "location:", "required:", "found:", "reason:")
    return (header.partition("error:")[2].strip(),
            *(line.strip() for line in details if line.strip().startswith(facts)))


_SYNTAX_ERROR_MARKERS = (
    "expected",
    "not a statement",
    "illegal start of",
    "reached end of file while parsing",
    "unclosed ",
    "orphaned ",
    "'else' without 'if'",
    "'catch' without 'try'",
    "invalid method declaration",
)


def _is_syntax_only(current: Counter) -> bool:
    return bool(current) and all(
        len(key) == 1 and any(marker in key[0] for marker in _SYNTAX_ERROR_MARKERS)
        for key in current
    )


class CompilerProgress:
    """A finite frontier of original issues, including duplicate occurrences.

    Resolving an original fault can expose several new ones. Between retirements
    the error count must decrease. New diagnostics cannot refill the frontier.
    Parse-only errors mask semantic diagnostics in javac, so they do not wipe
    the semantic frontier or overwrite its error count.
    """

    def __init__(self):
        self.remaining = None
        self.previous = 0
        self.seen = set()
        self.syntax_masked = False
        self.syntax_previous = 0

    def advance(self, diagnostic, filename):
        current = Counter(_diagnostic_key(block) for _, block in _target_errors(diagnostic, filename))
        state = frozenset(current.items())
        if state in self.seen:
            return False
        if not current:
            self.seen.add(state)
            return self.remaining is None
        if _is_syntax_only(current):
            if self.syntax_masked and current.total() >= self.syntax_previous:
                return False
            self.syntax_masked = True
            self.syntax_previous = current.total()
            self.seen.add(state)
            return True
        self.syntax_masked = False
        if self.remaining is None:
            self.remaining = current
        else:
            outstanding = self.remaining & current
            if outstanding == self.remaining and current.total() >= self.previous:
                return False
            self.remaining = outstanding
        self.seen.add(state)
        self.previous = current.total()
        return True
