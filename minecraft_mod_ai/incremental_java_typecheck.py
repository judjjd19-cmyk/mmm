"""Host type checking for incremental operands and operation slots.

The model chooses data and inspected member IDs, never type conversions.
This module admits only Java assignment/invocation conversions and derives
operator results independently of the requested slot's expected type.
"""
from __future__ import annotations

from .java_operation_ir import PRIMITIVES, BOXING, WIDENING
from .incremental_java_context import _erase, _parts, _formals, _substitute
from .typed_generic_flow import parse_type

_UNBOX = {v: k for k, v in BOXING.items()}
_NUMERIC = {"byte", "short", "char", "int", "long", "float", "double"}
_INTEGRAL = _NUMERIC - {"float", "double"}
_LANG = {"Object", "String", "Boolean", "Byte", "Short", "Character", "Integer",
         "Long", "Float", "Double", "Number", "Throwable", "Exception",
         "RuntimeException", "Iterable", "Class", "Void"}


def identity(builder, value):
    from .incremental_java_values_catalog import _type_identity
    value = str(value)
    if value == "<null>":
        return value
    value = _erase(value).replace("...", "[]")
    if value.endswith("[]"):
        return identity(builder, value[:-2]) + "[]"
    if value in PRIMITIVES or value in {"<null>", ""}:
        return value
    if value in _LANG:
        return "java.lang." + value
    return _type_identity(builder, value)


def primitive(builder, value):
    value = identity(builder, value)
    return _UNBOX.get(value, value)


def subtype(builder, actual, expected):
    a, b = identity(builder, actual), identity(builder, expected)
    if a == b:
        return True
    if a in PRIMITIVES or b in PRIMITIVES:
        return False
    if b == "java.lang.Object":
        return True
    if a.endswith("[]"):
        if b in {"java.lang.Cloneable", "java.io.Serializable"}:
            return True
        if b.endswith("[]"):
            return subtype(builder, a[:-2], b[:-2])
        return False
    if b.endswith("[]"):
        return False
    from .incremental_java_values_catalog import _is_subtype
    return _is_subtype(builder, actual, expected)


def _parameter_arguments(value):
    value = str(value).strip()
    if "<" not in value or not value.endswith(">"):
        return []
    return _parts(value.split("<", 1)[1][:-1])


def _generic_args(builder, actual, expected):
    expected_args = _parameter_arguments(expected)
    if not expected_args:
        return True
    actual_args = _parameter_arguments(actual)
    a, b = identity(builder, actual), identity(builder, expected)
    if a != b:
        bindings = builder.api._owner_bindings(actual).get(b)
        # Class identity is the canonical owner, not necessarily the index key.
        row = builder.api.symbols.get(builder.api.evidence.classes.get(b), {})
        variables = [str(v).split()[0] for v in _formals(row.get("type_parameters"))]
        if not bindings or not variables or any(name not in bindings for name in variables):
            return False
        actual_args = [bindings[name] for name in variables]
    if len(actual_args) != len(expected_args):
        return False
    for supplied, required in zip(actual_args, expected_args, strict=True):
        if required == "?":
            continue
        if required.startswith("? extends "):
            bound = supplied.removeprefix("? extends ")
            if supplied.startswith("? super ") or not subtype(builder, bound, required[10:]):
                return False
        elif required.startswith("? super "):
            bound = supplied.removeprefix("? super ")
            if supplied.startswith("? extends ") or not subtype(builder, required[8:], bound):
                return False
        elif identity(builder, supplied) != identity(builder, required) or not (
                _generic_args(builder, supplied, required) and _generic_args(builder, required, supplied)):
            return False
    return True


def assignable(builder, actual, expected, *, null=False):
    if not expected:
        return actual != "void"
    a, b = identity(builder, actual), identity(builder, expected)
    if null or a == "<null>":
        return b not in PRIMITIVES
    if "void" in {a, b}:
        return False
    if a == b:
        return _generic_args(builder, actual, expected)
    if a in PRIMITIVES:
        if b in PRIMITIVES:
            return b in WIDENING.get(a, ())
        return subtype(builder, BOXING.get(a, a), b) and not _parameter_arguments(expected)
    if b in PRIMITIVES:
        unboxed = _UNBOX.get(a)
        return unboxed == b or b in WIDENING.get(unboxed, ())
    return subtype(builder, actual, expected) and _generic_args(builder, actual, expected)


def require_assignable(builder, actual, expected, *, slot="", null=False):
    if not assignable(builder, actual, expected, null=null):
        raise ValueError("JAVA_TYPED_VALUE_MISMATCH: " + slot + ": " + str(actual) + " -> " + str(expected))


def validate_value(builder, value, expected, *, slot, allow_update=False, writable=False):
    if writable:
        if not value.writable or identity(builder, value.java_type) == "void":
            raise ValueError("JAVA_TYPED_VALUE_NOT_WRITABLE: " + slot)
        return
    if allow_update:
        # A statement-expression may have void return; its internal operand
        # and call contracts have already been checked independently.
        return
    require_assignable(builder, value.java_type, expected, slot=slot, null=value.source == "null")


def numeric(builder, left, right=None):
    a = primitive(builder, left)
    b = primitive(builder, right) if right is not None else a
    if a not in _NUMERIC or b not in _NUMERIC:
        raise ValueError("JAVA_TYPED_NUMERIC_OPERANDS_REQUIRED")
    return next(t for t in ("double", "float", "long", "int") if t in {a, b} or t == "int")


def binary_type(builder, op, left, right):
    a, b = primitive(builder, left.java_type), primitive(builder, right.java_type)
    if op == "+" and "java.lang.String" in {identity(builder, left.java_type), identity(builder, right.java_type)}:
        return "java.lang.String"
    if op in {"&&", "||"}:
        if a != "boolean" or b != "boolean":
            raise ValueError("JAVA_TYPED_BOOLEAN_OPERANDS_REQUIRED")
        return "boolean"
    if op in {"==", "!="}:
        if (a in _NUMERIC and b in _NUMERIC) or a == b == "boolean":
            return "boolean"
        if (left.source == "null" and identity(builder, right.java_type) not in PRIMITIVES
                or right.source == "null" and identity(builder, left.java_type) not in PRIMITIVES
                or identity(builder, left.java_type) not in PRIMITIVES
                and identity(builder, right.java_type) not in PRIMITIVES
                and (subtype(builder, left.java_type, right.java_type) or subtype(builder, right.java_type, left.java_type))):
            return "boolean"
        raise ValueError("JAVA_TYPED_COMPARISON_OPERANDS_INCOMPATIBLE")
    if op in {"&", "|", "^"} and a == b == "boolean":
        return "boolean"
    if op in {"&", "|", "^", "<<", ">>", ">>>"}:
        if a not in _INTEGRAL or b not in _INTEGRAL:
            raise ValueError("JAVA_TYPED_INTEGRAL_OPERANDS_REQUIRED")
        if op in {"<<", ">>", ">>>"}:
            return "long" if a == "long" else "int"
    result = numeric(builder, left.java_type, right.java_type)
    return "boolean" if op in {"<", "<=", ">", ">="} else result


def unary_type(builder, op, value):
    a = primitive(builder, value.java_type)
    if op == "!":
        if a != "boolean":
            raise ValueError("JAVA_TYPED_BOOLEAN_OPERAND_REQUIRED")
        return "boolean"
    if op == "~" and a not in _INTEGRAL:
        raise ValueError("JAVA_TYPED_INTEGRAL_OPERAND_REQUIRED")
    return numeric(builder, value.java_type)


def castable(builder, actual, expected, *, null=False):
    if null:
        return identity(builder, expected) not in PRIMITIVES
    a, b = identity(builder, actual), identity(builder, expected)
    if "void" in {a, b}:
        return False
    if a in PRIMITIVES or b in PRIMITIVES:
        x, y = primitive(builder, a), primitive(builder, b)
        return (x in _NUMERIC and y in _NUMERIC) or x == y or (
            a not in PRIMITIVES and b in BOXING and subtype(builder, BOXING[b], a))
    if subtype(builder, a, b) or subtype(builder, b, a):
        return True
    if a.endswith("[]") or b.endswith("[]"):
        return False
    ar, br = builder.api.symbols.get(a, {}), builder.api.symbols.get(b, {})
    return bool((ar.get("access", 0) & 0x200 and not br.get("access", 0) & 0x10)
                or (br.get("access", 0) & 0x200 and not ar.get("access", 0) & 0x10))


def iterable_element(builder, value):
    if value.endswith("[]"):
        return value[:-2]
    if not subtype(builder, value, "java.lang.Iterable"):
        raise ValueError("JAVA_TYPED_ITERABLE_REQUIRED: " + value)
    bindings = builder.api._owner_bindings(value).get("java.lang.Iterable", {})
    if len(bindings) != 1:
        return "java.lang.Object"
    element = next(iter(bindings.values()))
    if element.startswith("? extends "):
        return element[10:]
    return "java.lang.Object" if element.startswith("?") else element


def formal_bounds(contract):
    result = {}
    for formal in _formals(contract.get("type_parameters")):
        name, _, bound = str(formal).partition(" extends ")
        result[name] = bound.split(" & ", 1)[0] if bound else "java.lang.Object"
    return result


def bound_parameter(contract, type_):
    # A method's unbound T is not equivalent to List<Object>. Admit
    # List<? extends Bound> until concrete argument inference binds T.
    bounds = formal_bounds(contract)
    parsed = parse_type(type_)
    if not bounds or parsed is None:
        return _substitute(type_, bounds)
    def render(node, nested=False):
        name, args = node
        if name in bounds and not args:
            return ("? extends " if nested else "") + bounds[name]
        if name in {"?extends", "?super"}:
            return ("? extends " if name == "?extends" else "? super ") + render(args[0])
        if args:
            return name + "<" + ", ".join(render(a, True) for a in args) + ">"
        return _substitute(name, bounds)
    return render(parsed)


def method_result(builder, contract, argument_types):
    result = contract.get("generic_return_type", contract.get("return_type", "void"))
    bounds = formal_bounds(contract)
    if not bounds:
        return result
    # Resolve exact method type variables from actual operands, not from the
    # requested return type. Conflicting inferences conservatively use bounds.
    variables = {}
    def bind(formal, actual):
        if formal is None or actual is None:
            return
        fn, fa = formal
        an, aa = actual
        if fn in bounds and not fa:
            if an in PRIMITIVES:
                an = BOXING.get(an, an)
            value = an + ("<" + ", ".join(format_type(x) for x in aa) + ">" if aa else "")
            if assignable(builder, value, bounds[fn]):
                if fn not in variables:
                    variables[fn] = value
                elif variables[fn] != value:
                    variables[fn] = bounds[fn]
        elif identity(builder, fn) == identity(builder, an) and len(fa) == len(aa):
            for f, a in zip(fa, aa, strict=True):
                bind(f, a)
    def format_type(item):
        name, args = item
        return name + ("<" + ", ".join(format_type(x) for x in args) + ">" if args else "")
    formals = contract.get("generic_parameters") or contract.get("parameters") or ()
    for formal, actual in zip(formals, argument_types):
        formal = formal.get("type") if isinstance(formal, dict) else formal
        bind(parse_type(formal), parse_type(actual))
    return _substitute(result, {**bounds, **variables})


def validate_method_reference(builder, expected, receiver, contract, *, constructor=False, array=False):
    """Use the inspected target SAM and exact selected callable ABI."""
    sam = builder.api.sam(expected)
    if not sam:
        raise ValueError("JAVA_TYPED_REFERENCE_SAM_REQUIRED: " + expected)
    actual = [p["type"] if isinstance(p, dict) else p for p in sam["parameters"]]
    if array:
        formal, result = ["int"], receiver.java_type
    else:
        formal = [p["type"] if isinstance(p, dict) else p
                  for p in contract.get("generic_parameters", contract.get("parameters", ()))]
        formal = [bound_parameter(contract, t) for t in formal]
        if not constructor and receiver.unbound and not (contract.get("static") or int(contract.get("access", 0)) & 8):
            formal.insert(0, receiver.java_type)
        result = receiver.java_type if constructor else method_result(builder, contract, actual)
    if len(actual) != len(formal):
        raise ValueError("JAVA_TYPED_REFERENCE_ARITY_MISMATCH")
    for a, b in zip(actual, formal, strict=True):
        require_assignable(builder, a, b, slot="method_reference_parameter")
    if sam["return_type"] != "void":
        require_assignable(builder, result, sam["return_type"], slot="method_reference_result")
    # Checked exception compatibility is finally verified by javac.
