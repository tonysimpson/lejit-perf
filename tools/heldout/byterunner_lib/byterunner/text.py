"""Paths as text: br.path(root, "sections[1:4].name"), for command lines and config files.

The text is a Python expression, parsed with the ast module (never evaluated) and allowed only
what a path can say:

    units[0].dies[-1].name           fields, indices (from the end if negative)
    units[:].dies[2:5].tag           [:] and ranges
    count(units[0].dies)             br.count
    offsetof(units[3])               br.offsetof
    where(sections, sh_type == 3)[:].name
                                     br.where: in the condition, names are the element's fields
                                     (this), and `root.x` the root's

A condition takes integers and bytes (b"IEND"), comparisons, + - * // & | ^ << >> ~, and `and`,
`or` and `not` (as & and | on comparisons, and == 0)."""

import ast
import operator

from . import paths

_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}
_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


class PathSyntaxError(ValueError):
    """Text that isn't a path: the message says what, and where (a column, from 1)."""


def path(start, text):
    """The path `text` names, from `start` (a parser's root, or any path to a struct)."""
    if not isinstance(text, str):
        raise TypeError("a path's text is a str")
    try:
        tree = ast.parse(text.strip(), mode="eval").body
    except SyntaxError as e:
        raise PathSyntaxError(f"not a path: {e.msg} at column {e.offset}") from None
    return _Reader(text, start).node(tree)


class _Reader:
    def __init__(self, text, start):
        self.text, self.start = text, start

    def fail(self, n, what):
        return PathSyntaxError(f"{what} at column {n.col_offset + 1}: {ast.get_source_segment(self.text, n)!r}")

    # ---- query paths -------------------------------------------------------------------------
    def node(self, n):
        if isinstance(n, ast.Name):
            return getattr(self.start, n.id)
        if isinstance(n, ast.Attribute):
            return getattr(self.node(n.value), n.attr)
        if isinstance(n, ast.Subscript):
            return self.node(n.value)[self.key(n.slice)]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            f, args = n.func.id, n.args
            if f in ("count", "offsetof") and len(args) == 1:
                inner = self.node(args[0])
                return paths.count(inner) if f == "count" else paths.offsetof(inner)
            if f == "where" and len(args) == 2:
                from .api import where

                return where(self.node(args[0]), self.cond(args[1]))
            raise self.fail(n, "count(path), offsetof(path) and where(path, condition) are the calls")
        raise self.fail(n, "not part of a path")

    def key(self, n):
        if isinstance(n, ast.Slice):
            if n.step is not None:
                raise self.fail(n, "a slice of a path takes no step")
            lo, hi = (None if b is None else self.int(b) for b in (n.lower, n.upper))
            return slice(lo, hi)
        return self.int(n)

    def int(self, n):
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -self.int(n.operand)
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        raise self.fail(n, "an index is an integer")

    # ---- where conditions --------------------------------------------------------------------
    def cond(self, n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, bytes):
            return paths.Const(n.value)  # an expression, so its operators work either side
        if isinstance(n, ast.Name):
            return paths.root if n.id == "root" else getattr(paths.this, n.id)
        if isinstance(n, ast.Attribute):
            return getattr(self.cond(n.value), n.attr)
        if isinstance(n, ast.Subscript):
            return self.cond(n.value)[self.int(n.slice)]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return paths.Const(0) - self.cond(n.operand)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Invert):
            return ~self.cond(n.operand)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return self.cond(n.operand) == 0
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](self.cond(n.left), self.cond(n.right))
        if isinstance(n, ast.BoolOp):
            vals = [self.cond(v) != 0 for v in n.values]
            out = vals[0]
            for v in vals[1:]:
                out = (out & v) if isinstance(n.op, ast.And) else (out | v)
            return out
        if isinstance(n, ast.Compare):
            out, left = None, self.cond(n.left)
            for op, right in zip(n.ops, n.comparators, strict=True):
                if type(op) not in _CMP:
                    raise self.fail(n, "comparisons are == != < <= > >=")
                r = self.cond(right)
                c = _CMP[type(op)](left, r)
                out = c if out is None else out & c
                left = r
            return out
        raise self.fail(n, "not part of a condition")
