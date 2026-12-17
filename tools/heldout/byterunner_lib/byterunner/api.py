"""Public API: Parser, calling a path, rows, explain.

Integer indices in a query become parameters, so `sections[3]` and `sections[7]` share one
compiled program (prepared-statement style). Programs are cached per schema, mode and path shape.
"""

import collections
import enum
import struct
import threading

import numpy as np

from . import abi, ir, vmgen
from .lower import EndsAtStruct, lower
from .paths import ROOT, Const, Expr, Param, Path, Where
from .schema import DEFAULT, Layout

_NOT_GIVEN = object()


class Limits:
    """What one query may use, after SQLite's sqlite3_limit: defaults well above any real query,
    which can be raised up to hard caps or lowered (Limits.STRICT, for untrusted input).

    - max_steps: loop steps (see Parser), or None for no limit. Default 10**9, far more than any
      real query takes (all of libpython's DWARF is a few million) and about 5 s of the cheapest
      loop: what stops a cyclic list or a corrupt count of 2**40.
    - max_rows: rows of output. Default 10**7; at most 2**32 - 1 (rows hold u32 indices).
    - max_bytes: the output buffer, rows times their size. Default 4 GiB; at most 2**48."""

    __slots__ = ("max_steps", "max_rows", "max_bytes")
    CAPS = {"max_steps": None, "max_rows": 2**32 - 1, "max_bytes": 2**48}  # None: no cap

    def __init__(self, max_steps=10**9, max_rows=10**7, max_bytes=2**32):
        for name, v in (("max_steps", max_steps), ("max_rows", max_rows), ("max_bytes", max_bytes)):
            cap = self.CAPS[name]
            if v is None and name == "max_steps":
                pass
            elif type(v) is not int or v < (0 if name == "max_steps" else 1):
                what = (
                    "a number of steps (0 or more), or None for no limit" if name == "max_steps" else "a positive int"
                )
                raise ValueError(f"{name} is {what}, not {v!r}")
            elif cap is not None and v > cap:
                raise ValueError(f"{name} is at most {cap:,}")
            object.__setattr__(self, name, v)

    def __setattr__(self, name, v):
        raise AttributeError("Limits are fixed: make new ones with replace()")

    def replace(self, **kw):
        return Limits(**{**{k: getattr(self, k) for k in self.__slots__}, **kw})

    def __eq__(self, other):
        return isinstance(other, Limits) and all(getattr(self, k) == getattr(other, k) for k in self.__slots__)

    def __hash__(self):
        return hash(tuple(getattr(self, k) for k in self.__slots__))

    def __repr__(self):
        return "Limits(" + ", ".join(f"{k}={getattr(self, k)!r}" for k in self.__slots__) + ")"


Limits.DEFAULT = Limits()
# for untrusted input: about 50 ms of work at most, and 64 MiB of output
Limits.STRICT = Limits(max_steps=10**7, max_rows=10**6, max_bytes=2**26)
DEFAULT_MAX_ROWS = Limits.DEFAULT.max_rows
DEFAULT_MAX_STEPS = Limits.DEFAULT.max_steps


class Error(enum.IntEnum):
    """Why a query or a row failed: QueryError.code, and the `status` column of numpy rows
    (0 is success)."""

    FAULT = abi.E_FAULT  #: a read outside the data, or of unreadable target memory
    CAPACITY = abi.E_CAPACITY  #: more rows than max_rows
    CASE = abi.E_CASE  #: a path went through a Switch case that its `on` didn't select
    INDEX = abi.E_INDEX  #: an index past the end of an array or sequence
    KEY = abi.E_KEY  #: a Lookup found no element with that key
    BUDGET = abi.E_BUDGET  #: the query took more than Parser's max_steps steps
    SIZE = abi.E_SIZE  #: a Switch with no default matched no case, so its size was unknown


def _code(c):
    try:
        return Error(c)
    except ValueError:
        return c


class QueryError(Exception):
    """The whole query failed (for example the root, or an array's count, could not be read).
    `code` is an Error."""

    def __init__(self, code, msg=None, path=None, address=None):
        super().__init__(msg or abi.ERROR_NAMES.get(code, f"error {code}"))
        self.code = _code(code)
        self.path = path  #: the step of the query that failed, as text (None if not known)
        self.address = address  #: for a read fault: where the read was (a data offset, or an address)


class StaleCursor(Exception):
    """A cursor from before the target's last clear(): the memory it was found through may have
    changed. Make it again from a full path."""


class RowError(QueryError):
    """Calling a path with [:] found rows that failed; rows() reports them in its status column
    instead. `index` is the first failed row, `count` how many failed, and `path` names the
    first failed element (with one [:]) or the query (with nested ones)."""

    def __init__(self, code, index, count, path=None):
        msg = abi.ERROR_NAMES.get(code, f"error {code}")
        if count > 1:
            msg += f" ({count} rows failed; this is the first)"
        super().__init__(code, f"{path}: {msg}" if path else msg, path)
        self.index, self.count = index, count


def _row_error(out, bad, nodes, depth):
    """RowError for the failed rows `bad`, naming the first one's element. With one [:], a row's
    index is its element's (among the matches, after a where): units[3].name. With nested ones a
    row has its outer elements' indices but not its own: units[3].dies[:].name; or, for a failed
    outer element, units[3]. With several columns, just the element, as a row's status isn't a
    column's: units[3]."""
    r = int(bad[0])
    steps = list(nodes[0]._steps)
    slices = [k for k, s in enumerate(steps) if s[0] == "slice"]
    if depth == 1:
        idx, cut = [r], slices[0] if len(nodes) > 1 else None
    else:
        lv = int(out["level"][r])
        n = depth - 1 if lv == 0 else lv
        idx = [int(out[f"i{j}"][r]) for j in range(n)]
        cut = slices[n - 1] if lv else slices[-1] if len(nodes) > 1 else None
    named = []  # each slice with a row index becomes [i], or for a range [lo:hi][i]
    for k, s in enumerate(steps):
        if cut is not None and k > cut:
            break
        j = slices.index(k) if k in slices else len(idx)
        if j < len(idx):
            named += [("index", idx[j])] if len(s) == 1 else [s, ("index", idx[j])]
        else:
            named.append(s)
    return RowError(int(out["status"][r]), r, len(bad), _render(named, ()))


def Target(pid=None, *, read=None, segments=None, cache_slots=4096, readahead=16):
    """Another address space, for live mode (`Parser(schema, target=...)`), from one of:
    - `pid`: a process, read with process_vm_readv through a page cache. A walk that misses
      page after page reads up to `readahead` pages at once.
    - `read`: a function `read(address, n)` giving n bytes or None (a fault), through the same
      cache; or, for C callers, a PyCapsule named "byterunner.read" holding
      `int read(void *ctx, uint64_t addr, void *dst, uint64_t n)` (0 for success), with the
      capsule's context as ctx. An exception from a Python reader is raised by the query.
    - `segments`: `[(address, buffer), ...]`, memory in this process (an emulator's RAM, a
      mapped core dump), read in place with no cache; buffers that change are seen at once. A
      read must lie within one segment.

    Several parsers can share one Target, and its cache. `clear()` drops the cache (after the
    target has run); `stats()` gives (hits, misses, faults) since the last call; `read(addr, n)`
    gives bytes, or None."""
    from . import _vm

    return _vm.Target(pid, cache_slots, read=read, segments=segments, readahead=readahead)


class Parser:
    """Binary data described by `schema`: either a buffer (file mode) or another address space
    (live mode: `pid=` for a process, or `target=` for any `Target`).

    `at` is where the root struct starts: an offset into the buffer (default 0), or in live mode
    an address. `layout` is the target's Layout (byte order, alignment, pointer size) for
    whatever the schema doesn't pin; the default is packed, little-endian, 64-bit.

    For a file image in live memory (an ELF mapped in the process, a PNG in a bytes object), give
    `base`, the address where it starts: data offsets in the schema then count from it, and `at`
    is an offset into the image, as in file mode (default 0). `size` is the image's length, for
    schemas that use data_size.

    `max_steps` bounds the work in each query: a step is one element of a loop (an array or
    sequence element, including those an index or Lookup walks past). A query that would take
    more fails with Error.BUDGET. Reads are always bounds-checked, and sequence elements must
    move forward, so a buffer bounds a walk by its size; in live memory nothing else does, so a
    cycle runs until max_steps. `limits` is a Limits (default Limits.DEFAULT; Limits.STRICT for
    untrusted input); `max_steps` and `max_rows`, if given, override it."""

    def __init__(
        self,
        schema,
        data=None,
        *,
        pid=None,
        target=None,
        at=None,
        base=None,
        size=None,
        layout=None,
        cache_slots=4096,
        limits=None,
        max_rows=_NOT_GIVEN,
        max_steps=_NOT_GIVEN,
    ):
        from . import _vm

        if (data is not None) + (pid is not None) + (target is not None) != 1:
            raise ValueError("give exactly one of data, pid or target")
        if target is not None and not isinstance(target, _vm.Target):
            raise TypeError("target= takes a byterunner.Target")
        if layout is not None and not isinstance(layout, Layout):
            raise TypeError("layout= takes a Layout, such as byterunner.X86_64")
        if limits is None:
            limits = Limits.DEFAULT
        elif not isinstance(limits, Limits):
            raise TypeError("limits= takes a byterunner.Limits, such as Limits.STRICT")
        over = {k: v for k, v in (("max_rows", max_rows), ("max_steps", max_steps)) if v is not _NOT_GIVEN}
        self.limits = limits = limits.replace(**over) if over else limits
        self.schema = schema
        self.max_rows, self.max_steps, self.max_bytes = limits.max_rows, limits.max_steps, limits.max_bytes
        self.layout = DEFAULT if layout is None else layout.over(DEFAULT)
        if data is not None:
            if base is not None or size is not None:
                raise ValueError("base and size are for live mode; a buffer's are its own")
            self.mode, self.data, self.target = "file", data, None
            self.base, self.size = None, len(memoryview(data).cast("B"))
            self.at = 0 if at is None else at
        else:
            if target is None:
                target = _vm.Target(pid, cache_slots)
            self.mode, self.data, self.target = "live", None, target
            self.base, self.size = base, size
            if base is None and at is None:
                raise ValueError("live mode needs at= (the root's address) or base=")
            self.at = at if base is None else (base + (at or 0)) % 2**64
        self._hint = {}
        self._local = threading.local()  # .bufs: id(Compiled) -> this thread's output buffer
        steps = 2**64 - 1 if self.max_steps is None else self.max_steps
        self._ctx = (self.base or 0, self.size or 0, steps)

    @property
    def root(self):
        return Node(self, ())

    def invalidate(self):
        """Forget cached target memory (call after the target has run)."""
        if self.target is not None:
            self.target.clear()

    def cache_stats(self):
        """(hits, misses, faults) of the live page cache since the last call."""
        return self.target.stats() if self.target is not None else (0, 0, 0)


class Node:
    """A path bound to a parser. Building one reads nothing; calling it evaluates it. Steps are
    kept raw (ints, not expressions) so that building paths in a loop stays cheap."""

    __slots__ = ("_parser", "_steps")

    def __call__(self, as_=None, *, errors="raise", encoding="utf-8"):
        """Evaluate the path.

        Without [:]: the value, an int or bytes. With one [:]: a list, one element per row. With
        nested [:]s, nested lists (`cus[:].dies[:].tag` gives a list per CU). A path to a struct
        gives a dict of its fields, read in one query: its numbers, strings, fixed-size bytes,
        pointers (as addresses) and computed values, and structs inside it as dicts; not Refs,
        Lookups, arrays, sequences or Switches (`units[0]()`, or `units[:]()` for a list of them).
        `errors="raise"` (the default) raises RowError if any row failed; `errors="ignore"` puts
        None in place of failed rows (and of a failed outer element's whole list).

        `as_` changes the result type:
        - `str` decodes strings, giving a str or a list of str. `encoding` must be
          ASCII-compatible, as the strings are NUL-terminated; undecodable bytes are kept as
          surrogates.
        - `numpy.ndarray` (with [:] only) gives a numpy array instead of a list: ints keep their
          field width, strings are fixed-width bytes, and failed rows are zero."""
        as_ = _check_as(as_, errors)
        try:
            parser, c, params = compiled(self)
        except EndsAtStruct as e:
            return _struct_call(self, e.fields, as_, errors, encoding)
        if as_ is str and not _is_str(c.columns[0]):
            raise TypeError("str only applies to string fields")
        if c.scalar:
            if as_ is np.ndarray:
                raise TypeError("numpy.ndarray needs a path with [:]")
            sbuf = c.sbuf()
            err, _, site, addr = c.program.run(params, parser.data, parser.target, sbuf, c.rowsize, *parser._ctx)
            if err:
                raise _error(parser, c, params, err, site, addr)
            v = c.decode(sbuf)
            return v.decode(encoding, "surrogateescape") if as_ is str else v
        out = _run(parser, c, params)
        if c.depth > 1:
            if as_ is np.ndarray:
                raise TypeError("numpy.ndarray needs a path with one [:]; use rows() for nested ones")
            return _nested(out, c, as_, encoding, errors, (self,))
        bad = _bad_rows(out, errors, (self,), 1)
        if as_ is np.ndarray:
            col = out["c0"].copy()
            if len(bad):
                col[out["status"] != 0] = np.zeros((), col.dtype)
            return col
        return _column(out, c.columns[0], as_, encoding, bad)

    def __init__(self, parser, steps):
        self._parser = parser
        self._steps = steps

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Node(self._parser, self._steps + (("field", name),))

    def __getitem__(self, k):
        if type(k) is int:  # (from the end, [-k], counts the elements first: a walk, for a Seq)
            return Node(self._parser, self._steps + ((("rindex", -k) if k < 0 else ("index", k)),))
        if isinstance(k, slice):  # [a:b], as Python's (negative bounds count the elements first)
            if k.step is not None and k.step != 1:
                raise ValueError("a slice of a path takes no step")
            if any(b is not None and type(b) is not int for b in (k.start, k.stop)):
                raise TypeError("slice bounds are ints")
            lo = None if k.start == 0 else k.start
            step = _SLICE if lo is None and k.stop is None else ("slice", lo, k.stop)
            return Node(self._parser, self._steps + (step,))
        raise TypeError("index with an int or a slice")

    def _count(self):
        if self._steps and self._steps[-1] in (_OFFSET, _LEN):
            raise TypeError("br.count of a number")
        return Node(self._parser, self._steps + (_LEN,))

    def __len__(self):
        """The number of elements, evaluated now: br.count(path)()."""
        return self._count()()

    def __bool__(self):  # a path is a path, not a container: `if path` mustn't run a query
        return True

    def _offsetof(self):
        if self._steps and self._steps[-1] == _OFFSET:
            raise TypeError("offsetof of an offset")
        return Node(self._parser, self._steps + (_OFFSET,))

    @property
    def _path(self):
        # (a cursor step's generation is checked by _shape, and isn't part of the path)
        return Path(
            ROOT,
            tuple(
                (s[0], Const(s[1])) if s[0] in ("index", "rindex") else s[:3] if s[0] == "cursor" else s
                for s in self._steps
            ),
        )

    def __repr__(self):
        return f"<byterunner path {self._path!r}>"


def where(seq, cond):
    """The elements of the array or sequence `seq` for which `cond` is nonzero, to index or
    slice: `br.where(elf.root.sections, this.sh_type == 2)[:].name()`.

    `cond` is an expression over an element (`this` is the element, a struct). Indices count
    only the elements kept: `where(...)[0]` is the first match, and a nested query's outer
    indices (i0, ...) are those of the matches. An element whose condition can't be read fails
    its row, as a column that can't be read does, and still takes an index; with [i], it fails
    the path. In live memory, the columns of elements that aren't kept are never read."""
    if not isinstance(seq, Node):
        raise TypeError(f"br.where takes a path, not {seq!r}")
    if seq._steps and seq._steps[-1][0] in ("slice", "where", "offset"):
        raise TypeError("br.where takes the sequence itself, before its [:] or [i]")
    if isinstance(cond, bool) or not isinstance(cond, (Expr, int)):
        raise TypeError("br.where needs an expression over the element, such as this.kind == 3")
    if isinstance(cond, int):
        cond = Const(cond)
    return Node(seq._parser, seq._steps + (("where", Where(cond)),))


_SCOPES = ("scopes",)


def cursor(node):
    """The struct `node` names (or points to), as a place to start paths from: `die =
    br.cursor(units[3].dies[5000])`, then `die.body.name.value.s()` reads from there without
    walking the 5000 DIEs before it. The path is evaluated now (failures raise here); one
    struct, so [i], not [:] (see `cursors`).

    It keeps what the struct means in place: `root`, its `this._` parents (or a Ref's
    `within`), an Each element's pair and its layout are the same as through the full path.
    Cursors of the same kind share compiled programs, so making many is cheap. In live memory,
    a cursor belongs to the target's generation: after `target.clear()` (call it whenever the
    target has run), using it raises StaleCursor."""
    _check_cursor_path(node)
    p = node._parser
    sc = Node(p, node._steps + (_SCOPES,))
    parser, c, params = compiled(sc)
    if not c.scalar:
        raise TypeError("br.cursor is one struct: index the path; for many, use br.cursors")
    out = _run(parser, c, params)
    return _cursor_node(p, c, out[0])


def cursors(node, errors="raise"):
    """A cursor (see `cursor`) for each element of a path with one [:], in one pass:
    `br.cursors(unit.dies[:])`. An element that can't be reached raises RowError, or with
    errors="ignore" gives None."""
    if errors not in ("raise", "ignore"):
        raise ValueError("errors must be 'raise' or 'ignore'")
    _check_cursor_path(node)
    p = node._parser
    parser, c, params = compiled(Node(p, node._steps + (_SCOPES,)))
    if c.scalar or c.depth != 1:
        raise TypeError("br.cursors needs a path with exactly one [:]")
    out = _run(parser, c, params)
    st = out["status"]
    bad = np.flatnonzero(st != 0)
    if errors == "raise" and len(bad):
        raise _row_error(out, bad, (node,), 1)
    return [_cursor_node(p, c, r) if r["status"] == 0 else None for r in out]


def _check_cursor_path(node):
    if not isinstance(node, Node):
        raise TypeError(f"br.cursor takes a path, not {node!r}")
    if node._steps and node._steps[-1][0] in ("where", "offset"):
        raise TypeError("br.cursor needs a path to a struct (or a pointer to one)")


def _cursor_node(parser, c, row):
    addrs = tuple(int(row[name]) for name, _, _ in c.columns)
    t = parser.target
    return Node(parser, (("cursor", c.cursor_shape, addrs, t.generation if t is not None else 0),))


_SLICE = ("slice",)
_LEN = ("len",)
_NO_ROWS = np.empty(0, np.intp)
_OFFSET = ("offset",)


# ---- compilation ------------------------------------------------------------------------------


class Compiled:
    def __init__(self, schema, mode, paths, based, layout):
        from . import _vm

        q = lower(schema, paths, based, layout)
        self.uses_size = q.uses_size
        q = ir.optimise(q)
        g = vmgen.generate(q, mode)
        self.code, self.stats, self.where = g.code, g.stats(), g.where
        self.body, self.origins = q.body, g.asm.origins  # the optimised IR, for explain and ir_text
        self._finish(q, _vm.Program(self.code))

    def _finish(self, q, program):
        self.program = program
        self.columns, self.rowsize, self.scalar, self.seq = q.columns, q.rowsize, q.scalar, q.seq
        self.strings = any(_is_str(col) for col in q.columns)
        self.depth = q.depth
        self.cursor_shape = q.cursor_shape
        extra = [("level", "u1", 1)] if q.nested else []
        extra += [(f"i{j}", "<u4", off) for j, off in enumerate(q.index_offs)]
        self.extra = ["status"] + [e[0] for e in extra]
        names = self.extra + [c[0] for c in q.columns]
        self.dtype = np.dtype(
            {
                "names": names,
                "formats": ["u1"] + [e[1] for e in extra] + [c[1] for c in q.columns],
                "offsets": [0] + [e[2] for e in extra] + [c[2] for c in q.columns],
                "itemsize": q.rowsize,
            }
        )
        if q.scalar:  # a reusable output row per thread, and a decoder for the single column
            self._local = threading.local()
            _, fmt, off = q.columns[0]
            if fmt.startswith("S"):
                end = off + int(fmt[1:])
                self.decode = lambda b: bytes(b[off:end]).split(b"\0", 1)[0]
            elif fmt.startswith("V"):
                end = off + int(fmt[1:])
                self.decode = lambda b: bytes(b[off:end])
            elif fmt[1] == "f":
                unpack = struct.Struct(fmt.replace("f8", "d").replace("f4", "f")).unpack_from
                self.decode = lambda b: unpack(b, off)[0]
            else:
                end, signed = off + int(fmt[2:]), fmt[1] == "i"
                self.decode = lambda b: int.from_bytes(b[off:end], "little", signed=signed)

    def sbuf(self):
        """This thread's output row for a scalar query."""
        b = getattr(self._local, "row", None)
        if b is None:
            b = self._local.row = bytearray(self.rowsize)
        return b


_cache = {}


def _parametrise(paths):
    """Replace integer indices with Params 1.. -> (shape key, paths, values). Indices in the part
    shared by the columns (up to each one's last [:]) share parameters, so prefixes stay equal."""
    values, out, key, shared = [], [], [], {}

    def new(v):
        values.append(v)
        return Param(len(values))

    for p in paths:
        steps, shape = [], []
        k = max((i for i, s in enumerate(p._steps) if s[0] == "slice"), default=len(p._steps))
        for j, s in enumerate(p._steps):
            if s[0] == "cursor":  # its addresses are parameters, as indices are
                sk = (j, s)
                if j >= k or sk not in shared:
                    prms = tuple(new(a) for a in s[2])
                    if j < k:
                        shared[sk] = prms
                prms = shared.get(sk, prms) if j < k else prms
                steps.append(("cursor", s[1], prms))
                shape.append(("cursor", s[1], tuple(x.i for x in prms)))
            elif s[0] == "slice" and len(s) == 3:  # a range: its bounds are parameters too
                if (j, s) not in shared:
                    shared[(j, s)] = tuple(None if b is None else ("-" if b < 0 else "+", new(abs(b))) for b in s[1:])
                bs = shared[(j, s)]
                steps.append(("slice",) + bs)
                shape.append(("slice",) + tuple(None if b is None else (b[0], b[1].i) for b in bs))
            elif s[0] in ("index", "rindex"):
                v = s[1].v
                if j < k:
                    if (j, s[0], v) not in shared:
                        shared[(j, s[0], v)] = new(v)
                    prm = shared[(j, s[0], v)]
                else:
                    prm = new(v)
                steps.append((s[0], prm))
                shape.append((s[0], prm.i))
            else:
                steps.append(s)
                shape.append(s)
        out.append(Path(p._anchor, steps))
        key.append(tuple(shape))
    if len(values) >= abi.CTX_NPARAMS:
        raise ValueError("too many indices and cursor addresses in one query")
    return tuple(key), out, values


def _shape(nodes):
    """Cache key and parameter values for nodes, numbered exactly as _parametrise does."""
    parser = nodes[0]._parser
    values, key, shared = [parser.at], [], {}
    gen = parser.target.generation if parser.target is not None else 0
    for n in nodes:
        if n._parser is not parser:
            raise ValueError("all paths in one query must come from the same parser")
        steps = n._steps
        if steps and steps[0][0] == "cursor" and steps[0][3] != gen:
            raise StaleCursor(
                f"this cursor is from generation {steps[0][3]} of the target, which clear() has since "
                f"moved to {gen}: memory may have changed. Make it again from a full path."
            )
        # indices before the last [:] are shared between columns; one path has nothing to share
        # with, and its numbering is the same either way (this runs on every call: keep it lean)
        k = max((i for i, s in enumerate(steps) if s[0] == "slice"), default=len(steps)) if len(nodes) > 1 else -1
        sh = []
        for j, s in enumerate(steps):
            kind = s[0]
            if kind == "field":
                sh.append(s)
            elif kind == "index" or kind == "rindex":
                v = s[1]
                if j < k:
                    i = shared.get((j, kind, v))
                    if i is None:
                        values.append(v)
                        i = shared[(j, kind, v)] = len(values) - 1
                else:
                    values.append(v)
                    i = len(values) - 1
                sh.append((kind, i))
            elif kind == "cursor":
                ids = shared.get((j, s)) if j < k else None
                if ids is None:
                    ids = []
                    for a in s[2]:
                        values.append(a)
                        ids.append(len(values) - 1)
                    ids = tuple(ids)
                    if j < k:
                        shared[(j, s)] = ids
                sh.append(("cursor", s[1], ids))
            elif kind == "slice" and len(s) == 3:
                ids = shared.get((j, s))
                if ids is None:
                    ids = []
                    for b in s[1:]:
                        if b is not None:
                            values.append(abs(b))
                        ids.append(None if b is None else ("-" if b < 0 else "+", len(values) - 1))
                    ids = shared[(j, s)] = tuple(ids)
                sh.append(("slice",) + ids)
            else:
                sh.append(s)
        key.append(tuple(sh))
    key = (parser.schema, parser.mode, parser.base is not None, parser.layout, tuple(key))
    return parser, key, values


def compiled(*nodes):
    if not nodes:
        raise TypeError("need at least one path")
    for n in nodes:
        if not isinstance(n, Node):
            raise TypeError(f"not a path: {n!r}")
    parser, key, params = _shape(nodes)
    c = _cache.get(key)
    if c is None:
        if len(params) > abi.CTX_NPARAMS:
            raise ValueError("too many indices and cursor addresses in one query")
        shape, ppaths, values = _parametrise([n._path for n in nodes])
        assert key[-1] == shape and [parser.at] + values == params
        try:
            c = Compiled(parser.schema, parser.mode, ppaths, parser.base is not None, parser.layout)
        except EndsAtStruct as e:  # remembered, so calling a struct path again doesn't lower it
            c = _AtStruct(str(e), e.fields)
        _cache[key] = c
    if isinstance(c, _AtStruct):
        e = EndsAtStruct("", c.fields)
        e.args = (c.msg,)
        raise e
    if c.uses_size and parser.size is None:
        raise ValueError("this query uses data_size: give Parser a size")
    return parser, c, params


class _AtStruct:
    """compiled()'s cache entry for a path that ends at a struct."""

    def __init__(self, msg, fields):
        self.msg, self.fields = msg, fields


def _struct_call(node, fields, as_, errors, encoding):
    """A path to a struct, called: a dict of its fields, read in one query (or with [:], a list
    of dicts, nested as for any path)."""
    if as_ is np.ndarray:
        raise TypeError("numpy.ndarray needs a path to a value; br.rows(..., as_=numpy.ndarray) reads several")
    leaves = list(_leaves(fields, ()))
    if not leaves:
        raise TypeError("this struct has no fields that calling it reads (see lower.value_fields)")
    nodes = [Node(node._parser, node._steps + tuple(("field", n) for n in p)) for p in leaves]
    parser, c, params = compiled(*nodes)
    if c.depth > 1:
        vals = _nested(_run(parser, c, params), c, as_, encoding, errors, nodes)
    else:
        vals = rows(*nodes, as_=as_, errors=errors, encoding=encoding)
        if c.scalar:
            vals = vals[0]

    def build(v):
        if v is None:
            return None
        if isinstance(v, list):
            return [build(x) for x in v]
        d = {}
        for p, x in zip(leaves, v, strict=True):
            cur = d
            for n in p[:-1]:
                cur = cur.setdefault(n, {})
            cur[p[-1]] = x
        return d

    return build(vals)


def _leaves(fields, prefix):
    for name, sub in fields.items():
        if sub is None:
            yield prefix + (name,)
        else:
            yield from _leaves(sub, prefix + (name,))


def _error(parser, c, params, err, site=0, addr=0):
    if err == abi.E_BUDGET:
        return QueryError(
            err,
            f"query stopped after {parser.max_steps:,} steps (the max_steps limit): the data may be "
            "corrupt or cyclic. If the query really needs more, pass a larger max_steps to Parser, "
            "or max_steps=None for no limit.",
        )
    steps, has_addr = c.where[site] if site < len(c.where) else (None, False)
    path = None if steps is None else _render(steps, params)
    msg = abi.ERROR_NAMES.get(err, f"error {err}")
    address = None
    if has_addr:
        address = addr
        msg += f" at {'address' if parser.mode == 'live' and not parser.base else 'offset'} {addr:#x}"
    if path is not None:
        msg = f"{path}: {msg}"
    return QueryError(err, msg, path, address)


def _slice_text(s, params=()):
    """[:], or a range's [lo:hi]: bounds as ints (a Node's) or (sign, Param or Const)."""
    if len(s) == 1:
        return "[:]"

    def b(x):
        if x is None:
            return ""
        if isinstance(x, int):
            return str(x)
        sign, v = x
        v = params[v.i] if isinstance(v, Param) else getattr(v, "v", v)
        return f"-{v}" if sign == "-" else str(v)

    return f"[{b(s[1])}:{b(s[2])}]"


def _render(steps, params):
    """Path steps (lower.py's) as text, with the query's parameters filled in: units[3].dies[17].name"""
    out = ""
    for s in steps:
        if s[0] == "field":
            out += f".{s[1]}"
        elif s[0] in ("index", "rindex"):
            i = s[1]
            v = params[i.i] if isinstance(i, Param) else getattr(i, "v", i)
            out += f"[-{v}]" if s[0] == "rindex" else f"[{v}]"
        elif s[0] == "slice":
            out += _slice_text(s, params)
        elif s[0] == "where":
            out += "[where]"
        elif s[0] == "cursor":
            out += "cursor"
        elif s[0] == "offset":
            out = f"offsetof({out.lstrip('.') or 'root'})"
        elif s[0] == "len":
            out = f"count({out.lstrip('.') or 'root'})"
    out = out.lstrip(".")
    return out or "root"


def _run(parser, c, params):
    """-> rows (a view of a buffer the next run may reuse). Columns of failed rows are undefined."""
    most = min(parser.max_rows, parser.max_bytes // c.rowsize)  # rows the limits allow
    cap = 1 if c.scalar else max(1, min(parser._hint.get(id(c), 256), most))
    while True:
        # String columns rely on zeroed rows (numpy keeps bytes after the NUL); np.zeros maps
        # zero pages lazily, so a fresh buffer costs only what is written. Otherwise reuse one.
        # Each thread has its own (results are copied out before its next run).
        bufs = getattr(parser._local, "bufs", None)
        if bufs is None:
            bufs = parser._local.bufs = {}
        buf = None if c.strings else bufs.get(id(c))
        if buf is None or len(buf) < cap * c.rowsize:
            buf = np.zeros(cap * c.rowsize, dtype=np.uint8)
            if not c.strings:
                bufs[id(c)] = buf
        err, n, site, addr = c.program.run(params, parser.data, parser.target, buf, c.rowsize, *parser._ctx)
        if err == abi.E_CAPACITY and not c.scalar:
            # n is the rows needed: exact for an array, just "more" for a sequence
            if n > most and cap >= most:
                more = "more than " if c.seq else ""
                if most == parser.max_rows:
                    why = f"max_rows is {parser.max_rows:,}"
                else:
                    why = f"{c.rowsize} bytes each, and max_bytes is {parser.max_bytes:,}"
                raise QueryError(err, f"query would produce {more}{n:,} rows ({why})")
            cap = min(max(n, 2 * cap if c.seq else 1), most)
            continue
        if err:
            raise _error(parser, c, params, err, site, addr)
        parser._hint[id(c)] = max(n, 1)
        return buf.view(c.dtype)[:n]


def rows(*nodes, as_=None, names=None, errors="raise", encoding="utf-8"):
    """Evaluate several paths in a single pass, one row per element of the innermost [:].

    The paths must agree up to their last [:]: `cus[:].dies[:].tag` and `cus[:].offset` go
    together (each DIE's row repeats its CU's offset), as do paths with no [:] at all.

    Returns a list of tuples, or of namedtuples if `names` are given. `as_`, `errors` and
    `encoding` work as for calling a path: `str` decodes the string columns, and with
    `errors="ignore"` a failed row is None. With nested [:]s, an outer element that fails (a CU
    whose DIEs can't be found) gives one failed row. `as_=numpy.ndarray` gives a numpy
    structured array instead, with a `status` field (0 = ok, else the row's error code) and one
    field per path, named c0, c1, ... or by `names`. Nested queries also have `level` (0 for
    innermost rows, j + 1 for a failed element of outer loop j) and `i0`, `i1`, ...: the index
    in each outer loop."""
    as_ = _check_as(as_, errors)
    if names is not None and len(names) != len(nodes):
        raise ValueError("one name per column")
    parser, c, params = compiled(*nodes)
    out = _run(parser, c, params)
    copied = False
    if c.depth > 1:
        keep = out["status"] != abi.E_EMPTY
        if not keep.all():
            out, copied = out[keep], True
    bad = _bad_rows(out, errors, nodes, c.depth)
    if as_ is np.ndarray:
        if not copied:
            out = out.copy()
        _zero(out, c, bad)
        if names is not None:
            # a new dtype: setting .names would rename the one shared with the program's buffers
            dt = out.dtype
            fields = [dt.fields[f] for f in dt.names]
            out = out.view(
                np.dtype(
                    {
                        "names": c.extra + list(names),
                        "formats": [f[0] for f in fields],
                        "offsets": [f[1] for f in fields],
                        "itemsize": dt.itemsize,
                    }
                )
            )
        return out
    cols = _columns(out, c, as_, encoding)
    make = tuple if names is None else collections.namedtuple("Row", names)._make
    res = [make(r) for r in zip(*cols, strict=True)]
    for i in bad.tolist():
        res[i] = None
    return res


def _check_as(as_, errors):
    if errors not in ("raise", "ignore"):
        raise ValueError("errors must be 'raise' or 'ignore'")
    if as_ is list:
        return None
    if as_ is not None and as_ is not str and as_ is not np.ndarray:
        raise TypeError("as_ must be list, str or numpy.ndarray")
    return as_


def _is_str(col):
    return col[1].startswith("S")


def _nested(out, c, as_, encoding, errors, nodes):
    """Nested lists for a nested query, rebuilt from rows' levels and indices: of values for one
    column, of tuples for several (as_=str decoding just their string columns)."""
    status, level = out["status"], out["level"]
    bad = np.flatnonzero((status != 0) & (status != abi.E_EMPTY))
    if len(bad) and errors == "raise":
        raise _row_error(out, bad, nodes, c.depth)
    if len(c.columns) == 1:
        vals = _column(out, c.columns[0], as_, encoding, _NO_ROWS)
    else:
        vals = list(zip(*_columns(out, c, as_, encoding), strict=True))
    idx = [out[f"i{j}"].tolist() for j in range(c.depth - 1)]
    top = []
    keys, lists = [], []  # the open element at each outer level: its index and its list
    for r, (st, lv) in enumerate(zip(status.tolist(), level.tolist(), strict=True)):
        n = c.depth - 1 if lv == 0 else lv  # how many outer indices the row carries
        for j in range(n):
            i = idx[j][r]
            if j < len(keys) and keys[j] == i:
                continue
            del keys[j:], lists[j:]  # a new element at level j
            new = []
            (lists[j - 1] if j else top).append(new)
            keys.append(i)
            lists.append(new)
        if lv == 0:
            lists[-1].append(vals[r] if st == 0 else None)
        elif st != abi.E_EMPTY:  # a failed outer element: None for its list
            (lists[n - 2] if n > 1 else top)[-1] = None
            del keys[n - 1 :], lists[n - 1 :]
    return top


def _zero(out, c, bad):
    """Zero the columns of failed rows (their contents are undefined)."""
    if len(bad):
        failed = out["status"] != 0
        for name, _, _ in c.columns:
            out[name][failed] = np.zeros((), out.dtype[name])


def _bad_rows(out, errors, nodes, depth):
    """Indices of failed rows; raises RowError for them unless errors="ignore"."""
    status = out["status"]
    bad = np.flatnonzero(status)
    if len(bad) and errors == "raise":
        raise _row_error(out, bad, nodes, depth)
    return bad


def _columns(out, c, as_, encoding):
    """Every column as a list; as_=str decodes just the string ones."""
    return [_column(out, col, str if as_ is str and _is_str(col) else None, encoding, _NO_ROWS) for col in c.columns]


def _column(out, col, as_, encoding, bad):
    """One column as a list (str decoded if as_ is str), with None for the rows in `bad`."""
    v = out[col[0]]
    if as_ is str:
        # strings are NUL-terminated, so joining on NUL and decoding once is safe (and faster)
        res = b"\0".join(v.tolist()).decode(encoding, "surrogateescape").split("\0")
    else:
        res = v.tolist()
    for i in bad.tolist():
        res[i] = None
    return res


class Explain(list):
    """explain()'s rows (tuples), which print as a table. Unstable: for reading, not parsing."""

    def __init__(self, header, rows):
        super().__init__(rows)
        self.header = header

    def __str__(self):
        cells = [[str(v) for v in self.header]] + [["" if v is None else str(v) for v in r] for r in self]
        widths = [max(len(r[i]) for r in cells) for i in range(len(self.header) - 1)]
        return "\n".join(
            "  ".join(v.ljust(w) for v, w in zip(r, widths, strict=False)) + "  " + r[-1] for r in cells
        ).replace("  \n", "\n")


def explain(*nodes, view="plan"):
    """How a query runs (unstable output, after SQLite's EXPLAIN QUERY PLAN and EXPLAIN):
    - view="plan": rows of (depth, what, path, detail): the loops, walks, lookups, filters and
      columns, nested as they run;
    - view="code": rows of (pc, depth, instruction, path): the brvm code, its loops indented,
      with the step of the query each instruction is for.
    The rows print as a table. (For work on the compiler, see ir_text.)"""
    from . import vmasm

    _, c, params = compiled(*nodes)
    if view == "plan":
        rows = []
        _plan(c.body, 0, params, rows, c)
        return Explain(("depth", "what", "path", "detail"), rows)
    if view == "code":
        lines = vmasm.disasm(c.code).splitlines()[1:]
        n = len(lines)
        depth = [0] * n
        for pc in range(n):  # a backward jump from pc to t: t..pc is a loop
            op, t = c.code[16 + 16 * pc], int.from_bytes(c.code[16 + 16 * pc + 12 : 16 + 16 * pc + 16], "little")
            if vmasm.NAMES.get(op, "").startswith("J") and t <= pc:
                for k in range(t, pc + 1):
                    depth[k] += 1
        rows = []
        for pc, line in enumerate(lines):
            ins = line.split(":", 1)[1].strip()
            src = c.origins[pc] if pc < len(c.origins) else None
            rows.append((pc, depth[pc], "  " * depth[pc] + ins, None if src is None else _render(src, params)))
        return Explain(("pc", "depth", "instruction", "path"), rows)
    raise ValueError("view is 'plan' or 'code'")


def ir_text(*nodes):
    """For work on the compiler, and not a stable API: the optimised IR the query's program was
    generated from, as text."""
    _, c, _ = compiled(*nodes)
    return ir.dump(c.body)


def _plan(body, depth, params, rows, c):
    def at(ins):
        steps = getattr(ins, "origin", None)
        return None if steps is None else _render(steps, params)

    for ins in body:
        if isinstance(ins, ir.Loop):
            what = "loop" + (" (rows)" if ins.rows else "")
            rng = f" ({_range(ins)})" if ins.lo != 0 or ins.hi is not None else ""
            detail = f"array of {_operand(ins.count)} elements, {ins.stride} bytes each{rng}"
            rows.append((depth, what, at(ins), detail))
            _plan(ins.body, depth + 1, params, rows, c)
        elif isinstance(ins, ir.SeqLoop):
            what = "loop" + (" (rows)" if ins.rows else "")
            rows.append((depth, what, at(ins), "sequence" + _bounds(ins)))
            for b in ins.blocks():
                _plan(b, depth + 1, params, rows, c)
        elif isinstance(ins, ir.SeqWalk):
            kept = " kept" if ins.keep is not None else ""
            how = (
                f"counting the elements{kept}"
                if ins.ndst is not None
                else "to its end"
                if ins.index is None
                else f"to element {ins.index}"
                if isinstance(ins.index, int)
                else "to the element indexed"
            )
            rows.append((depth, "walk", at(ins), f"sequence{_bounds(ins)}, {how}"))
            for b in ins.blocks():
                _plan(b, depth + 1, params, rows, c)
        elif isinstance(ins, ir.Find):
            how = "a table kept across searches" if ins.table else "searched each time"
            rows.append((depth, "lookup", at(ins), f"first element whose key matches ({how})"))
            for b in ins.blocks():
                _plan(b, depth + 1, params, rows, c)
        elif isinstance(ins, ir.Select):
            n = len(ins.cases) + (ins.default is not None)
            rows.append((depth, "switch", at(ins), f"{n} case(s)" + ("" if ins.default else ", no default")))
            for b in ins.blocks():
                _plan(b, depth + 1, params, rows, c)
        elif isinstance(ins, ir.Filter):
            rows.append((depth, "filter", at(ins), "br.where: drop elements whose condition is 0"))
        elif isinstance(ins, (ir.StoreInt, ir.StoreCStr, ir.StoreBytes)):
            col = next((name for name, _, off in c.columns if off == ins.off), None)
            if col is not None:
                kind = {ir.StoreInt: "number", ir.StoreCStr: "string", ir.StoreBytes: "bytes"}[type(ins)]
                rows.append((depth, "column", at(ins), f"{col}: {kind}"))


def _operand(v):
    return v if isinstance(v, int) else "n"


def _bounds(s):
    parts = []
    if s.count is not None:
        parts.append(f"count {_operand(s.count)}")
    if s.end is not None:
        parts.append("bounded by an end")
    if getattr(s, "stop", None) is not None:
        parts.append("until a condition")
    if getattr(s, "lo", 0) != 0 or getattr(s, "hi", None) is not None:
        parts.append(_range(s))
    return f" ({', '.join(parts)})" if parts else ""


def _range(lp):
    """A loop's range: its bounds are parameters (or counted), so just that it has one."""
    return "a range" + (", stopping at its end" if lp.hi is not None else "")
