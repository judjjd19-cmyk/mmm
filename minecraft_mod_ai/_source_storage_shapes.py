"""Pure leaf storage-shape helpers for typed source producer ABIs."""
from __future__ import annotations

import re

STORAGE = {
    "list": ("java.util.List", "java.util.ArrayList", 1),
    "set": ("java.util.Set", "java.util.LinkedHashSet", 1),
    "map": ("java.util.Map", "java.util.LinkedHashMap", 2),
}
NESTED = {"map_list": "list", "map_set": "set", "map_map": "map"}
_WRAPPER = {"list": "unmodifiableList", "set": "unmodifiableSet", "map": "unmodifiableMap"}


def storage_arity(mode: str) -> int:
    if mode == "scalar":
        return 1
    if mode in NESTED:
        return 1 + STORAGE[NESTED[mode]][2]
    if mode in STORAGE:
        return STORAGE[mode][2]
    raise ValueError("SOURCE_STORAGE_KIND_INVALID")


def storage_shape_descriptions(*, include_scalar: bool = False) -> dict[str, str]:
    shapes = {key: value[0] for key, value in STORAGE.items()}
    for key, inner in NESTED.items():
        if inner == "map":
            shapes[key] = "java.util.Map<K,java.util.Map<F,V>>"
        else:
            shapes[key] = "java.util.Map<K," + STORAGE[inner][0] + "<V>>"
    if include_scalar:
        shapes["scalar"] = "one immutable value"
    return shapes


def rendered_storage_java_type(mode: str, selected: list[str]) -> tuple[str, str]:
    if mode in NESTED:
        inner = NESTED[mode]
        inner_type = STORAGE[inner][0] + "<" + ", ".join(selected[1:]) + ">"
        return "java.util.Map<" + selected[0] + ", " + inner_type + ">", "java.util.LinkedHashMap"
    interface, implementation, _ = STORAGE[mode]
    return interface + "<" + ", ".join(selected) + ">", implementation


def nested_reader_expression(plan: dict) -> str:
    inner = NESTED[plan["kind"]]
    implementation = STORAGE[inner][1]
    wrapper = _WRAPPER[inner]
    return (
        "java.util.Collections.unmodifiableMap(" + plan["field"]
        + ".entrySet().stream().collect(java.util.stream.Collectors.toMap("
        + "entry -> entry.getKey(), entry -> java.util.Collections."
        + wrapper + "(new " + implementation + "<>(entry.getValue())), "
        + "(left, right) -> left, java.util.LinkedHashMap::new)))"
    )


def nested_write_method(kind: str) -> tuple[str, int]:
    return ("put", 2) if NESTED[kind] == "map" else ("add", 1)


def nested_population_statement(plan: dict, values: list[str]) -> str:
    implementation = STORAGE[NESTED[plan["kind"]]][1]
    method, _ = nested_write_method(plan["kind"])
    return (
        plan["field"] + ".computeIfAbsent(" + values[0]
        + ", key -> new " + implementation + "<>())." + method
        + "(" + ", ".join(values[1:]) + ");"
    )


def nested_entry_identity(kind: str, rows: list[dict]):
    if kind == "map_map":
        return (rows[0]["ref"], rows[1]["ref"])
    if kind in NESTED:
        return tuple(row["ref"] for row in rows)
    return rows[0]["ref"]


def nested_allowed_indices(kind: str, pos: int, page: list, candidates: list[list], selected: list[int], used: set) -> list[int]:
    if kind not in NESTED:
        return [i for i in range(len(page)) if pos != 0 or i not in used]
    if kind == "map_map" and pos == 2:
        return list(range(len(page)))
    if pos == 0:
        return [i for i in range(len(page)) if any((i, j) not in used for j in range(len(candidates[1])))]
    return [i for i in range(len(page)) if (selected[0], i) not in used]


def parse_materialized_storage_type(normalized: str, value_types: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    map_map = re.fullmatch(
        r"java\.util\.Map<([^<>,]+),java\.util\.Map<([^<>,]+),([^<>,]+)>>", normalized,
    )
    if map_map is not None:
        return "map_map", (map_map[1], map_map[2], map_map[3])
    nested = re.fullmatch(
        r"java\.util\.Map<([^<>,]+),java\.util\.(List|Set)<([^<>,]+)>>", normalized,
    )
    if nested is not None:
        return "map_" + nested[2].lower(), (nested[1], nested[3])
    flat = re.fullmatch(r"(java\.util\.(?:List|Set|Map))<([^<>]+)>", normalized)
    if flat is not None:
        mode = {value[0]: key for key, value in STORAGE.items()}[flat[1]]
        return mode, tuple(flat[2].split(","))
    if normalized in value_types:
        return "scalar", (normalized,)
    return None
