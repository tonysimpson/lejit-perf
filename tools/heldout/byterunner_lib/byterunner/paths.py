"""Expressions and paths.

A path is an anchor plus steps. The same class serves schema expressions (`this.sh_size`,
`root.sections[this._.sh_link].sh_offset`) and the steps of a user query.
"""


class Expr:
    """An integer expression. Arithmetic wraps modulo 2**64. Comparisons are unsigned and give
    1 or 0; combine them with & and |, since `and`, `or` and `not` cannot be overloaded."""

    __hash__ = object.__hash__

    def _bin(self, op, other, swap=False):
        other = other if isinstance(other, Expr) else Const(other)
        return BinOp(op, other, self) if swap else BinOp(op, self, other)

    def __bool__(self):
        raise TypeError("an expression has no truth value until it is evaluated; use & and | to combine comparisons")

    def __add__(self, o):
        return self._bin("add", o)

    def __radd__(self, o):
        return self._bin("add", o, True)

    def __sub__(self, o):
        return self._bin("sub", o)

    def __rsub__(self, o):
        return self._bin("sub", o, True)

    def __mul__(self, o):
        return self._bin("mul", o)

    def __rmul__(self, o):
        return self._bin("mul", o, True)

    def __floordiv__(self, o):
        return self._bin("div", o)  # x // 0 == 0

    def __and__(self, o):
        return self._bin("and", o)

    def __or__(self, o):
        return self._bin("or", o)

    def __xor__(self, o):
        return self._bin("xor", o)

    def __lshift__(self, o):
        return self._bin("lsh", o)

    def __rshift__(self, o):
        return self._bin("rsh", o)

    def __invert__(self):
        return self._bin("xor", MASK)

    def __eq__(self, o):
        return self._bin("eq", o)

    def __ne__(self, o):
        return self._bin("ne", o)

    def __lt__(self, o):
        return self._bin("lt", o)

    def __le__(self, o):
        return self._bin("le", o)

    def __gt__(self, o):
        return self._bin("gt", o)

    def __ge__(self, o):
        return self._bin("ge", o)


MASK = 2**64 - 1


class Const(Expr):
    """An integer constant. Bytes (at most 8) become the little-endian integer with those bytes,
    so `this.type == b"IEND"` compares a Bytes(4) field with a literal."""

    def __init__(self, v):
        if isinstance(v, (bytes, bytearray)):
            if len(v) > 8:
                raise ValueError("a bytes constant can have at most 8 bytes")
            v = int.from_bytes(v, "little")
        self.v = int(v) & MASK

    def __eq__(self, o):  # structural equality (paths as cache keys); comparisons use BinOp
        if isinstance(o, Const):
            return o.v == self.v
        return NotImplemented if isinstance(o, Expr) else False

    def __ne__(self, o):
        r = self.__eq__(o)
        return r if r is NotImplemented else not r

    def __hash__(self):
        return hash(("const", self.v))

    def __repr__(self):
        return str(self.v)


class Param(Expr):
    def __init__(self, i):
        self.i = i

    def __eq__(self, o):
        if isinstance(o, Param):
            return o.i == self.i
        return NotImplemented if isinstance(o, Expr) else False

    def __ne__(self, o):
        r = self.__eq__(o)
        return r if r is NotImplemented else not r

    def __hash__(self):
        return hash(("param", self.i))

    def __repr__(self):
        return f"${self.i}"


class BinOp(Expr):
    def __init__(self, op, a, b):
        self.op, self.a, self.b = op, a, b

    def __repr__(self):
        return f"({self.a!r} {self.op} {self.b!r})"


class SizeOf(Expr):
    """The size in bytes of what `path` names (see `sizeof`)."""

    def __init__(self, path):
        if not isinstance(path, Path):
            raise TypeError("sizeof takes a path such as this.name")
        self.path = path

    def __repr__(self):
        return f"sizeof({self.path!r})"


def sizeof(path):
    """The size in bytes of a field, for use in schema expressions: fixed for most types, the
    encoded length for LEB128, and the evaluated `size` for a struct whose size is an expression."""
    return SizeOf(path)


class OffsetOf(Expr):
    """The data offset of what `path` names (see `offsetof`)."""

    def __init__(self, path):
        if not isinstance(path, Path):
            raise TypeError("offsetof takes a path such as this or this.items")
        self.path = path

    def __repr__(self):
        return f"offsetof({self.path!r})"


def offsetof(path):
    """The data offset of a field or struct (offsetof(this) is the struct's own), for use in
    schema expressions, e.g. Seq(..., end=offsetof(this) + 4 + this.unit_length).

    On a query path, a path whose value is that offset: `br.offsetof(dies[:].body.name.value.s)`
    gives each name's offset without copying it, and works in rows() like any path."""
    if not isinstance(path, Path) and hasattr(path, "_offsetof"):  # a query path (api.Node)
        return path._offsetof()
    return OffsetOf(path)


def count(path):
    """The number of elements of an array or sequence (or of those a br.where keeps), as a path
    whose value is that number: `br.count(unit.dies)()`, or a column, `br.rows(units[:].offset,
    br.count(units[:].dies))`. `len(path)` evaluates it. In schema expressions, e.g.
    `count(this.entries)`. An Array, or a Seq bounded only by its count, gives its count without
    reading; anything else is walked to its end (a failure there fails the count)."""
    if not isinstance(path, Path) and hasattr(path, "_count"):  # a query path (api.Node)
        return path._count()
    if not isinstance(path, Path):
        raise TypeError(f"count of {path!r}, which is not a path")
    return Path(path._anchor, path._steps + (("len",),))


class DataSize(Expr):
    """The size of the data: the buffer's length, or in live mode the `size` given to Parser.
    Like other data offsets, it is the offset of the end of the data, e.g. Seq(..., end=data_size)."""

    def __repr__(self):
        return "data_size"


data_size = DataSize()

ROOT = "root"


class Path(Expr):
    """anchor: ROOT or ("this", ups). steps: ("field", name) | ("index", Expr) | ("rindex", Expr)
    (counting from the end: [-k] is ("rindex", k)) | ("slice",) | ("slice", lo, hi) (a range,
    each bound None or (sign, Expr); ints in a query Node's steps) | ("len",) (br.count)."""

    def __init__(self, anchor, steps=()):
        object.__setattr__(self, "_anchor", anchor)
        object.__setattr__(self, "_steps", tuple(steps))

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name == "_" and isinstance(self._anchor, tuple) and not self._steps:
            return Path(("this", self._anchor[1] + 1))
        return Path(self._anchor, self._steps + (("field", name),))

    def __setattr__(self, name, value):
        raise AttributeError("paths are immutable")

    def __getitem__(self, k):
        if isinstance(k, slice):
            if k != slice(None):
                raise NotImplementedError("in a schema expression, only [:] (a query path takes ranges)")
            return Path(self._anchor, self._steps + (("slice",),))
        if type(k) is int and k < 0:
            return Path(self._anchor, self._steps + (("rindex", Const(-k)),))
        return Path(self._anchor, self._steps + (("index", k if isinstance(k, Expr) else Const(k)),))

    def __repr__(self):
        a = "root" if self._anchor == ROOT else "this" + "._" * self._anchor[1]
        out = [] if self._steps and self._steps[0][0] == "cursor" else [a]
        for s in self._steps:
            if s[0] == "where":
                out.append(f".where({s[1].cond!r})")
                continue
            if s[0] == "cursor":
                out.append(f"cursor({s[1]!r}, {', '.join(map(repr, s[2]))})")
                continue
            if s[0] in ("scopes", "offset", "len"):
                out.append(f".<{s[0]}>")
                continue
            if s[0] == "rindex":
                out.append(f"[-{s[1]!r}]")
                continue
            if s[0] == "slice" and len(s) == 3:
                out.append(f"[{_bound(s[1])}:{_bound(s[2])}]")
                continue
            out.append(f".{s[1]}" if s[0] == "field" else "[:]" if s[0] == "slice" else f"[{s[1]!r}]")
        return "".join(out)


def _bound(b):
    """A range bound as text: None, an int (a query Node's), or (sign, Expr)."""
    if b is None:
        return ""
    if isinstance(b, int):
        return repr(b)
    return f"-{b[1]!r}" if b[0] == "-" else repr(b[1])


this = Path(("this", 0))
root = Path(ROOT)


class Where:
    """A br.where condition, as a path step: equal (and hashed) by its structure, so that paths
    with the same condition share a program and a [:] prefix."""

    __slots__ = ("cond", "_key")

    def __init__(self, cond):
        object.__setattr__(self, "cond", cond)
        object.__setattr__(self, "_key", repr(cond))

    def __eq__(self, o):
        return isinstance(o, Where) and o._key == self._key

    def __hash__(self):
        return hash(("where", self._key))

    def __repr__(self):
        return f"where({self._key})"
