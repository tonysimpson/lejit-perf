"""Lower paths over a schema to IR.

Evaluation order here defines the semantics (which check fails first); reference.py follows the
same order, and the tests hold the two together.
"""

import contextlib

from . import abi, ir
from .paths import ROOT, BinOp, Const, DataSize, OffsetOf, Param, Path, SizeOf
from .schema import (
    DEFAULT,
    LEB128,
    Array,
    Bytes,
    Computed,
    CString,
    Each,
    Int,
    Lookup,
    Pair,
    Ptr,
    Ref,
    Seq,
    Struct,
    Switch,
    _USize,
    int_format,
    static_size,
)

MASK = 2**64 - 1


class EndsAtStruct(TypeError):
    """A path ends at a struct, which a query can't read as one value. Calling the path reads
    its fields instead: `fields` maps each name to None (a value) or, for a struct packed inside
    it, a dict like this one."""

    def __init__(self, name, fields):
        super().__init__(f"a path must end in an integer, pointer, string or bytes, not {name}")
        self.fields = fields


def value_fields(resolved):
    """The fields of a struct (laid out) that calling it reads: integers, floats, pointers (their
    address), LEB128s, strings, Bytes of a fixed size, computed values, and structs packed or
    overlaid in it, recursively. Not Refs, Lookups, arrays, sequences or Switches: they're
    elsewhere, or have many values or none."""
    out = {}
    for name, (_, ft) in resolved.fields.items():
        if isinstance(ft, Struct):
            sub = value_fields(ft.layout(resolved.layout))
            if sub:
                out[name] = sub
        elif isinstance(ft, (Int, _USize, LEB128, CString, Ptr, Computed)) or (
            isinstance(ft, Bytes) and isinstance(ft.size, int)
        ):
            out[name] = None
    return out


class Addr:
    """base (VReg or None) + constant displacement."""

    __slots__ = ("base", "disp")

    def __init__(self, base, disp=0):
        self.base, self.disp = base, disp

    def __add__(self, k):
        return Addr(self.base, (self.disp + k) & MASK)


class SCtx:
    """A struct instance in scope for `this` expressions, with its layout (schema.Resolved)."""

    def __init__(self, stype, addr, parent, resolved, pair=None):
        self.stype, self.addr, self.parent, self.resolved = stype, addr, parent, resolved
        self.pair = pair  # in an Each element: the Loc of its paired element

    def up(self, n):
        c = self
        for _ in range(n):
            c = c.parent
            if c is None:
                raise ValueError("this._ goes above the root")
        return c


def _self_contained(t):
    """Whether t reads the same wherever it's declared: no expressions evaluated against its
    declaring struct (a struct's are against itself)."""
    if isinstance(t, (Struct, CString, Int, _USize, LEB128)):
        return True
    if isinstance(t, Bytes):
        return isinstance(t.size, int)
    if isinstance(t, Array):
        return isinstance(t.count, int) and _self_contained(t.elem)
    if isinstance(t, Ptr):
        return _self_contained(t.target)
    return False


class Loc:
    """`type` at `addr`; `decl` is the struct whose expressions (count, at) apply to it; `layout`
    is the full layout `type` is read under (for a struct, its own effective layout)."""

    def __init__(self, type, addr, sctx, decl, layout):
        self.type, self.addr, self.sctx, self.decl, self.layout = type, addr, sctx, decl, layout
        self.consumed = False


def split_paths(paths):
    """-> (levels, columns). levels: the step lists between [:]s of the deepest column, each
    ending at its [:]. columns: (depth, suffix) per path, where depth is the number of [:]s in
    the path and suffix is what follows the last one. Every path's part up to its last [:] must be
    the start of the deepest one's."""
    split = []
    for p in paths:
        st = p._steps
        ks = [i for i, s in enumerate(st) if s[0] == "slice"]
        k = ks[-1] + 1 if ks else 0
        split.append((st[:k], st[k:], len(ks)))
    deepest = max((pr for pr, _, _ in split), key=len)
    if any(deepest[: len(pr)] != pr for pr, _, _ in split):
        raise ValueError("all columns must share the same path up to their last [:]")
    levels, cur = [], []
    for s in deepest:
        cur.append(s)
        if s[0] == "slice":
            levels.append(tuple(cur))
            cur = []
    return levels, [(d, suf) for _, suf, d in split]


class Lowerer:
    def __init__(self, schema, based=False, layout=DEFAULT):
        self.schema, self.based, self.layout = schema, based, layout
        self.cur = []
        self.active = [self.cur]  # the current block and the blocks it sits inside
        self.memo = {}  # (id(expr), id(sctx)) -> (operand, block, expr, sctx)
        self.uses_size = False
        self.origin = ()  # the query's path steps so far: each instruction's .origin, for errors

    @contextlib.contextmanager
    def block(self, body):
        """Emit into `body`, a block nested in the current one."""
        outer = self.cur
        self.cur = body
        self.active.append(body)
        try:
            yield body
        finally:
            self.active.pop()
            self.cur = outer

    def emit(self, ins):
        if not hasattr(ins, "origin"):
            ins.origin = self.origin
        self.cur.append(ins)
        return getattr(ins, "dst", None)

    # -- arithmetic with constant folding ------------------------------------------------------
    def bin(self, op, a, b):
        if isinstance(a, int) and isinstance(b, int):
            return fold(op, a, b)
        if op in ("add", "or", "xor", "lsh", "rsh", "sub") and b == 0:
            return a
        if op == "add" and a == 0:
            return b
        if op in ("mul", "div") and b == 1:
            return a
        if op == "mul" and a == 1:
            return b
        return self.emit(ir.Bin(ir.VReg(), op, a, b))

    def addr_val(self, addr):
        if addr.base is None:
            return addr.disp
        return self.bin("add", addr.base, addr.disp)

    def small(self, addr):
        """Fold a displacement too big for a 32-bit immediate into the base (same wrapping sum)."""
        if addr.base is not None and not (addr.disp < 2**31 or addr.disp >= 2**64 - 2**31):
            return Addr(self.bin("add", addr.base, addr.disp))
        return addr

    def load(self, addr, width, hint=""):
        addr = self.small(addr)
        return self.emit(ir.Load(ir.VReg(hint), width, addr.base, addr.disp))

    # -- expressions ---------------------------------------------------------------------------
    def eval(self, e, sctx):
        """Expression -> operand. Results are reused while their block is active: packed layouts
        build offsets as chains of earlier offsets plus sizes, which would otherwise be
        re-evaluated exponentially often. Reuse is sound because an earlier value in an active
        block always ran first, and memory doesn't change during a run."""
        if isinstance(e, int):  # a plain int in a schema
            return e & MASK
        if isinstance(e, Const):
            return e.v
        key = (id(e), id(sctx))
        hit = self.memo.get(key)
        if hit is not None and any(hit[1] is b for b in self.active):
            return hit[0]
        v = self._eval(e, sctx)
        self.memo[key] = (v, self.cur, e, sctx)
        return v

    def _eval(self, e, sctx):
        if isinstance(e, Param):
            return self.emit(ir.Param(ir.VReg(f"p{e.i}"), e.i))
        if isinstance(e, BinOp):
            a = self.eval(e.a, sctx)
            b = self.eval(e.b, sctx)
            return self.bin(e.op, a, b)
        if isinstance(e, Path):
            start = self.anchor(e, sctx)
            # this._._.x from different structs can reach the same one: reuse by where it starts
            # (only if the steps don't evaluate index expressions, which use sctx itself)
            shared = start.sctx is not sctx and all(s[0] != "index" or isinstance(s[1], Const) for s in e._steps)
            key = ("path", id(e), id(start.sctx))
            if shared:
                hit = self.memo.get(key)
                if hit is not None and any(hit[1] is b for b in self.active):
                    return hit[0]
            val = self.terminal(self.walk(start, e._steps, sctx))
            if val[0] == "bytes" and val[2] in (1, 2, 4, 8):
                v = self.load(val[1], val[2])
            elif val[0] != "int":
                raise TypeError(f"expression {e!r} must give an integer, not a {val[0]}")
            else:
                v = val[1]
            if shared:
                self.memo[key] = (v, self.cur, e, start.sctx)
            return v
        if isinstance(e, DataSize):
            self.uses_size = True
            return self.emit(ir.Ctx(ir.VReg("size"), abi.CTX_LEN))
        if isinstance(e, OffsetOf):
            return self.walk(self.anchor(e.path, sctx), e.path._steps + (("offset",),), sctx).type.v
        if isinstance(e, SizeOf):
            return self.size_of(self.walk(self.anchor(e.path, sctx), e.path._steps, sctx))
        raise TypeError(f"not an expression: {e!r}")

    def anchor(self, path, sctx):
        if path._anchor == ROOT:
            return self.root_loc
        if sctx is None:
            raise ValueError(f"{path!r}: `this` has no struct here")
        return struct_loc(sctx.up(path._anchor[1]))

    def size_of(self, loc):
        """The size of loc's type, as an operand."""
        t = loc.type
        if isinstance(t, (Int, Ptr, _USize)):
            return int_format(t, loc.layout)[0] if not isinstance(t, Int) else t.size
        if isinstance(t, Bytes):
            return t.size if isinstance(t.size, int) else self.eval(t.size, loc.decl)
        if isinstance(t, Struct):
            size = loc.sctx.resolved.size
            if size is None:
                raise TypeError(f"{t.name} has no size; give one to use it here")
            return size if isinstance(size, int) else self.eval(size, loc.sctx)
        if isinstance(t, LEB128):
            a = self.small(loc.addr)
            return self.emit(ir.LebSize(ir.VReg("lebsz"), a.base, a.disp))
        if isinstance(t, CString):
            a = self.small(loc.addr)
            return self.emit(ir.StrSize(ir.VReg("strsz"), t.maxlen, a.base, a.disp))
        if isinstance(t, Array):
            return self.bin("mul", self.eval(t.count, loc.decl), self.elem_size(t, loc.layout))
        if isinstance(t, Switch):
            return self.switch_size(loc)
        if isinstance(t, (Seq, Each)):
            return self.seq_size(loc)
        raise TypeError(f"the size of {t!r} is not known")

    def switch_size(self, loc):
        """The size of the case `on` selects (a Select), or E_SIZE if none does."""
        t = loc.type
        tag = self.eval(t.on, loc.decl)

        def case(ct):
            blk = []
            with self.block(blk):
                v = self.size_of(self.enter(ct, loc.addr, loc.sctx, loc.decl, loc.layout))
            return blk, v

        if isinstance(tag, int):  # known now: just that case
            ct = t.cases.get(tag, t.default)
            if ct is None:
                self.emit(ir.Check(0, 0, abi.E_SIZE))
                return 0
            return self.size_of(self.enter(ct, loc.addr, loc.sctx, loc.decl, loc.layout))
        cases = [(k, *case(ct)) for k, ct in _grouped(t)]
        default = case(t.default) if t.default is not None else None
        return self.emit(ir.Select(ir.VReg("swsz"), tag, cases, default, abi.E_SIZE))

    def elem_size(self, t, layout):
        size = static_size(t.elem, layout)
        if size is None:
            raise TypeError(f"array elements need a fixed size: {t.elem!r}")
        return size

    # -- navigation ----------------------------------------------------------------------------
    def offset(self, e, sctx):
        """A data offset -> an address (adding the base for a file image in live memory)."""
        v = self.eval(e, sctx)
        if self.based:
            v = self.bin("add", v, self.emit(ir.Ctx(ir.VReg("base"), abi.CTX_BASE)))
        return v

    def enter(self, t, addr, sctx, decl, layout, pair=None):
        """Loc for type t at addr, used where `layout` is the layout around it."""
        while isinstance(t, (Ref, Lookup)):
            if isinstance(t, Lookup):
                return self.lookup(t, decl)
            at = self.offset(t.at, decl)
            if t.within is not None:
                w = self.walk(self.anchor(t.within, decl), t.within._steps, decl)
                if not isinstance(w.type, Struct):
                    raise TypeError(f"Ref within= must name a struct, not {w.type!r}")
                sctx = w.sctx  # the parent; the Ref target's own expressions stay in decl
            t, addr = t.target, (Addr(None, at) if isinstance(at, int) else Addr(at))
        if isinstance(t, Struct):
            r = t.layout(layout)
            sctx = SCtx(t, addr, sctx, r, pair)
            layout = r.layout
        return Loc(t, addr, sctx, decl, layout)

    def lookup(self, t, decl):
        """Loc of the element a Lookup finds (one Find per lookup and struct instance, while
        its block is active)."""
        mk = ("lookup", id(t), id(decl))
        hit = self.memo.get(mk)
        if hit is not None and any(hit[1] is b for b in self.active):
            return hit[0]
        sl = self.walk(self.anchor(t.seq, decl), t.seq._steps, decl)
        sl = self.resolve(sl, ("index", 0))
        if not isinstance(sl.type, (Array, Seq, Each)):
            raise TypeError(f"Lookup needs an array or sequence, not {sl.type!r}")
        it = self.iterate(sl)
        if not isinstance(it.elem.type, Struct):
            raise TypeError(f"Lookup needs struct elements, not {it.elem.type!r}")
        value = self.eval(t.value, decl)
        keyb, until, size = [], [], []
        first, second = (until, keyb) if it.until_first else (keyb, until)
        stop = key = None
        with self.block(first):
            if it.until_first:
                stop = self.it_until(it)
            else:
                key = self.eval(t.key, it.elem.sctx)
            with self.block(second):
                if it.until_first:
                    key = self.eval(t.key, it.elem.sctx)
                else:
                    stop = self.it_until(it)
                with self.block(size):
                    nxt, carry = self.it_size(it)
        dst, pdst = ir.VReg("found"), ir.VReg("foundp")
        self.emit(
            ir.Find(
                dst,
                it.base,
                it.end,
                it.count,
                value,
                it.cur,
                keyb,
                key,
                until,
                stop,
                size,
                nxt,
                carry=carry,
                exclusive=it.exclusive,
                result=it.result,
                pdst=pdst,
                table=it.vc is None,
                skip=it.skip,
            )
        )
        loc = self.found(it, dst, pdst)
        self.memo[mk] = (loc, self.cur, t, decl)
        return loc

    def load_int(self, addr, t, layout, hint=""):
        size, big = int_format(t, layout)
        a = self.small(addr)
        return self.emit(ir.Load(ir.VReg(hint), size, a.base, a.disp, big=big)), size

    def deref(self, loc):
        v, _ = self.load_int(loc.addr, loc.type, loc.layout, "ptr")
        return self.enter(loc.type.target, Addr(v), loc.sctx, loc.sctx, loc.layout)

    def resolve(self, loc, step):
        """Go through pointers and Switches until loc is something `step` can apply to."""
        while True:
            if isinstance(loc.type, Ptr):
                loc = self.deref(loc)
            elif isinstance(loc.type, Switch):
                loc = self.select(loc, step)
                if loc.consumed:  # several cases have the field: select took the step
                    return loc
            else:
                return loc

    def select(self, loc, step):
        """The Switch case that has the field `step` names, checking that `on` selects it."""
        t = loc.type
        if step[0] != "field":
            raise TypeError(f"{t!r}: name a field of one of its cases")
        name = step[1]
        cases = list(t.cases.items()) + ([(None, t.default)] if t.default is not None else [])
        found = [(k, ct) for k, ct in cases if isinstance(ct, Struct) and ct.has_field(name)]
        if not found:
            raise AttributeError(f"no case of {t!r} has a field {name!r}")
        if len({id(ct) for _, ct in found}) > 1:
            return self.select_many(loc, name, found)
        ct = found[0][1]  # one case type, perhaps under several keys
        tag = self.eval(t.on, loc.decl)
        if ct is t.default:  # selected unless a key of another type matches
            tests = [self.bin("ne", tag, k) for k, c in t.cases.items() if c is not ct]
        else:
            keys = [k for k, c in t.cases.items() if c is ct]
            v = self.bin("eq", tag, keys[0])
            for k in keys[1:]:
                v = self.bin("or", v, self.bin("eq", tag, k))
            tests = [v]
        for v in tests:
            if not (isinstance(v, int) and v):
                self.emit(ir.Check(0, v, abi.E_CASE))
        return self.enter(ct, loc.addr, loc.sctx, loc.decl, loc.layout)

    def select_many(self, loc, name, found):
        """Field `name` of whichever case `on` selects, when several cases have it (E_CASE if the
        selected one doesn't). If every case's field is an integer (Int, LEB128, Computed: of any
        width), the result is its value; otherwise the fields (through Refs) must be one type,
        and the result is that type at the selected case's address for it. A struct reached this
        way has the parent it has in every case (one set by Ref within=), or else the Switch's
        struct."""
        t = loc.type
        kinds = []
        for _, ct in found:
            ft = ct.layout(loc.layout).fields[name][1]
            while isinstance(ft, Ref):
                ft = ft.target
            kinds.append(ft)
        ints = all(isinstance(ft, (Int, _USize, LEB128, Computed)) and not getattr(ft, "float", False) for ft in kinds)
        if not ints and any(ft is not kinds[0] for ft in kinds):
            raise TypeError(
                f"cases of {t!r} have a field {name!r} of different types ({', '.join(map(repr, kinds))}); "
                "they must all be integers, or one type"
            )
        tag = self.eval(t.on, loc.decl)
        if not ints and not isinstance(tag, int) and not _self_contained(kinds[0]):
            # its expressions (a count, an end, ...) would need each case's struct as `this`
            raise TypeError(
                f"cases of {t!r} share a field {name!r} of type {kinds[0]!r}, whose expressions depend on "
                "the case; give it a different name in each case, or wrap it in a struct"
            )
        cts = {id(ct) for _, ct in found}
        signed = False
        parents = []  # the struct reached: its parent in each case
        reached = []  # the field reached, in each case

        def case(ct):
            nonlocal signed
            blk = []
            with self.block(blk):
                if ct is None or id(ct) not in cts:
                    self.emit(ir.Check(0, 0, abi.E_CASE))
                    return blk, 0
                cl = self.enter(ct, loc.addr, loc.sctx, loc.decl, loc.layout)
                fl = self.walk(cl, [("field", name)], cl.sctx)
                reached.append(fl)
                if ints:
                    _, v, _, sg = self.terminal(fl)
                    signed |= sg
                else:
                    v = self.addr_val(fl.addr)
                    if isinstance(fl.type, Struct):
                        parents.append(fl.sctx.parent)
            return blk, v

        if isinstance(tag, int):
            blk, v = case(t.cases.get(tag, t.default))
            self.cur.extend(blk)
            if not ints and reached:  # the one case's field, as it is
                reached[0].consumed = True
                return reached[0]
        else:
            cases = [(k, *case(ct)) for k, ct in _grouped(t)]
            v = self.emit(ir.Select(ir.VReg("sel"), tag, cases, case(t.default)))
        if ints:
            out = Loc(_Value(v, signed), None, loc.sctx, loc.decl, loc.layout)
        else:
            # a struct keeps its parent if every case gives it the same one (as Ref within= does)
            parent = parents[0] if parents and all(p is parents[0] for p in parents) else loc.sctx
            addr = Addr(v) if not isinstance(v, int) else Addr(None, v)
            out = self.enter(kinds[0], addr, parent, loc.decl, loc.layout)
        out.consumed = True
        return out

    def field_addr(self, loc, off):
        if off is None:
            return loc.addr
        if isinstance(off, int):
            return loc.addr + off
        v = self.eval(off, loc.sctx)
        if isinstance(v, int):
            return loc.addr + v
        return Addr(self.bin("add", v, self.addr_val(loc.addr)))

    def seq_bounds(self, t, loc):
        count = self.eval(t.count, loc.decl) if t.count is not None else None
        end = self.offset(t.end, loc.decl) if t.end is not None else None
        return count, end

    # ---- stepping through sequences --------------------------------------------------------------

    def iterate(self, loc):
        """How to step through the Seq, Array or Each at loc (see _It)."""
        t = loc.type
        if isinstance(t, Each):
            pl = self.walk(self.anchor(t.pairs, loc.decl), t.pairs._steps, loc.decl)
            pl = self.resolve(pl, ("index", 0))
            if not isinstance(pl.type, (Seq, Array)):
                raise TypeError(f"Each pairs with an array or sequence, not {pl.type!r}")
        else:
            pl = loc
        prim = pl.type
        if isinstance(prim, Seq):
            count, end = self.seq_bounds(prim, pl)
        else:
            count, end = self.eval(prim.count, pl.decl), None
        it = _It()
        it.prim, it.base, it.end, it.count = prim, self.addr_val(pl.addr), end, count
        it.exclusive = isinstance(prim, Seq) and not prim.inclusive
        it.cur = ir.VReg("elem")
        it.pl = pl
        it.pelem = self.enter(prim.elem, Addr(it.cur), pl.sctx, pl.decl, pl.layout)
        it.depth = ir.VReg("depth") if isinstance(prim, Seq) and prim.nesting is not None else None
        it.skip = None
        it.until_first = it.exclusive or it.depth is not None
        if isinstance(t, Each):
            if it.depth is not None:
                raise TypeError("Each can't pair with a nested Seq")
            it.vc = ir.VReg("cur")
            it.vinit = self.addr_val(loc.addr)
            it.loc = loc
            it.elem = self.enter(t.elem, Addr(it.vc), loc.sctx, loc.decl, loc.layout, pair=it.pelem)
            it.result = it.vc
        else:
            it.vc = None
            it.elem, it.result = it.pelem, it.cur
        return it

    def it_until(self, it):
        """The stop operand for the current element (lower inside an until block), or None.
        Sets it.skip for a nested Seq."""
        stop = None
        if isinstance(it.prim, Seq) and it.prim.until is not None:
            stop = self.eval(it.prim.until, it.pelem.sctx)
        if it.depth is not None:
            it.skip = self.bin("ne", it.depth, 0)
            if stop is not None:
                stop = self.bin("and", self.bin("ne", stop, 0), self.bin("eq", it.depth, 0))
        return stop

    def it_size(self, it):
        """-> (next, carry list) for the current element (lower inside a size block)."""
        step = self.size_of(it.pelem) if isinstance(it.prim, Seq) else self.elem_size(it.prim, it.pl.layout)
        nxt = self.bin("add", it.cur, step)
        if it.depth is not None:
            opens, closes = (self.bin("ne", self.eval(e, it.pelem.sctx), 0) for e in it.prim.nesting)
            return nxt, [(it.depth, 0, self.bin("sub", self.bin("add", it.depth, opens), closes))]
        if it.vc is None:
            return nxt, []
        return nxt, [(it.vc, it.vinit, self.bin("add", it.vc, self.size_of(it.elem)))]

    def found(self, it, dst, pdst):
        """Loc of the element a SeqWalk or Find found (dst = its result, pdst = its elem)."""
        pl = it.pl
        if it.vc is None:
            return self.enter(pl.type.elem, Addr(dst), pl.sctx, pl.decl, pl.layout)
        pelem = self.enter(pl.type.elem, Addr(pdst), pl.sctx, pl.decl, pl.layout)
        loc = it.loc
        return self.enter(loc.type.elem, Addr(dst), loc.sctx, loc.decl, loc.layout, pair=pelem)

    def seq_walk(self, it, index, where=None, ndst=None):
        """A SeqWalk (index mode, or to_end with index None) -> (dst, pdst). With `where`, the
        index (or with ndst, the count) counts only the elements it keeps."""
        until, size, keep, keepv = [], [], None, None
        with self.block(until):
            stop = self.it_until(it)
            with self.block(size):
                nxt, carry = self.it_size(it)
                if where is not None:
                    keep = []
                    with self.block(keep):
                        keepv = self.where_cond(where, it.elem)
        dst, pdst = ir.VReg("elem"), ir.VReg("pelem")
        self.emit(
            ir.SeqWalk(
                dst,
                it.base,
                it.end,
                index,
                it.cur,
                until,
                stop,
                size,
                nxt,
                count=it.count,
                carry=carry,
                exclusive=it.exclusive,
                result=it.result,
                pdst=pdst,
                skip=it.skip,
                keep=keep,
                keepv=keepv,
                ndst=ndst,
            )
        )
        return dst, pdst

    def length(self, loc, where=None):
        """The number of elements of the Array, Seq or Each at loc (with where, of those it
        keeps): an Array's count, or a Seq's when nothing else bounds it, without walking;
        otherwise a walk to the end, counting."""
        t = loc.type
        if where is None and isinstance(t, Array):
            return self.eval(t.count, loc.decl)
        if where is None and isinstance(t, Seq) and t.end is None and t.until is None and t.nesting is None:
            return self.eval(t.count, loc.decl)
        n = ir.VReg("n")
        self.seq_walk(self.iterate(loc), None, where, ndst=n)
        return n

    def seq_size(self, loc):
        """The size of a Seq or Each: walk to its end."""
        it = self.iterate(loc)
        dst, _ = self.seq_walk(it, None)
        start = it.base if it.vc is None else it.vinit
        return self.bin("sub", dst, start)

    def walk(self, loc, steps, expr_ctx, on_slice=None, prefix=None):
        """prefix: for a step of the query itself, the query's steps before `steps` (the
        instructions for each step are tagged with the steps up to it)."""
        where = None  # a pending br.where: the next step indexes or slices what it keeps
        for n, s in enumerate(steps):
            if prefix is not None:
                self.origin = prefix + tuple(steps[: n + 1])
            if where is not None and s[0] not in ("index", "rindex", "slice", "len"):
                raise TypeError("br.where(...) must be followed by [i] or [:]")
            if s[0] == "where":
                if not isinstance(loc.type, (Array, Seq, Each)):
                    raise TypeError(f"br.where on {loc.type!r}, which is not an array or sequence")
                where = s[1].cond
                continue
            if s[0] == "cursor":  # br.cursor: the struct and everything around it, rebuilt
                if n != 0:
                    raise TypeError("a cursor starts a path")
                loc = self.rebuild(s[1], s[2])
                continue
            if s[0] == "offset":  # br.offsetof(node): the data offset of what the path names
                v = self.addr_val(loc.addr)
                if self.based:
                    v = self.bin("sub", v, self.emit(ir.Ctx(ir.VReg("base"), abi.CTX_BASE)))
                loc = Loc(_Value(v, False), None, loc.sctx, loc.decl, loc.layout)
                continue
            if s[0] in ("len", "rindex"):  # br.count(node), or node[-k]: both count the elements
                loc = self.resolve(loc, ("index", 0))
                if not isinstance(loc.type, (Array, Seq, Each)):
                    what = "br.count of" if s[0] == "len" else "indexing"
                    raise TypeError(f"{what} {loc.type!r}, which is not an array or sequence")
                n = self.length(loc, where)
                if s[0] == "len":
                    loc = Loc(_Value(n, False), None, loc.sctx, loc.decl, loc.layout)
                else:  # n - k: past the start, it wraps round, failing the index check (E_INDEX)
                    loc = self.index_at(loc, self.bin("sub", n, self.eval(s[1], expr_ctx)), where)
                where = None
                continue
            loc = self.resolve(loc, s)
            if loc.consumed:
                loc.consumed = False
                continue
            t = loc.type
            if s[0] == "field":
                if not isinstance(t, Struct):
                    raise TypeError(f".{s[1]} on {t!r}, which is not a struct")
                if not t.has_field(s[1]):
                    raise AttributeError(f"{t.name} has no field {s[1]!r}")
                off, ft = loc.sctx.resolved.fields[s[1]]
                if isinstance(ft, Pair):
                    if loc.sctx.pair is None:
                        raise TypeError(f"{t.name}.{s[1]}: a Pair() field is only set in an Each's elements")
                    loc = loc.sctx.pair
                    continue
                loc = self.enter(ft, self.field_addr(loc, off), loc.sctx, loc.sctx, loc.layout)
            elif s[0] == "index":
                loc = self.index_at(loc, self.eval(s[1], expr_ctx), where)
                where = None
            else:
                if on_slice is None:
                    raise TypeError("[:] is not allowed here")
                if not isinstance(t, (Array, Seq, Each)):
                    raise TypeError(f"[:] on {t!r}, which is not an array or sequence")
                return on_slice(loc, steps[n + 1 :], where, s)
        if where is not None:
            raise TypeError("br.where(...) must be followed by [i] or [:]")
        return loc

    def index_at(self, loc, i, where=None):
        """Loc of element i (an operand) of the array or sequence at loc (with where, of the
        elements it keeps); E_INDEX if there is none."""
        t = loc.type
        if isinstance(t, (Seq, Each)) or where is not None:
            return self.seq_index(loc, i, where)
        if not isinstance(t, Array):
            raise TypeError(f"indexing {t!r}, which is not an array")
        esize = self.elem_size(t, loc.layout)
        count = self.eval(t.count, loc.decl)
        self.emit(ir.Check(i, count, abi.E_INDEX))
        if isinstance(i, int):
            addr = loc.addr + i * esize
        else:
            off = self.bin("mul", i, esize)
            addr = Addr(self.bin("add", off, self.addr_val(loc.addr)))
        return self.enter(t.elem, addr, loc.sctx, loc.decl, loc.layout)

    def seq_index(self, loc, i, where=None):
        it = self.iterate(loc)
        if it.count is not None:
            self.emit(ir.Check(i, it.count, abi.E_INDEX))
        if where is None and i == 0 and it.end is None and not it.exclusive and it.depth is None:
            return self.found(it, it.base if it.vc is None else it.vinit, it.base)
        return self.found(it, *self.seq_walk(it, i, where))

    def where_cond(self, cond, elem):
        """The value of a br.where condition for an element (a struct: `this` is the element)."""
        if not isinstance(elem.type, Struct):
            raise TypeError(f"br.where needs elements that are structs, not {elem.type!r}")
        return self.eval(cond, elem.sctx)

    def terminal(self, loc):
        """-> ("int", operand, width, signed) | ("float", bits, width) | ("cstr", Addr, maxlen)
        | ("bytes", Addr, n)."""
        t = loc.type
        if isinstance(t, Ptr) and isinstance(t.target, (Int, _USize, CString, Ptr, Bytes, LEB128)):
            return self.terminal(self.deref(loc))
        if isinstance(t, (Int, _USize, Ptr)):
            v, size = self.load_int(loc.addr, t, loc.layout)
            if isinstance(t, Int) and t.float:
                return ("float", v, size)
            signed = isinstance(t, Int) and t.signed
            if signed and size < 8:  # sign-extend to 64 bits
                m = 1 << (8 * size - 1)
                v = self.bin("sub", self.bin("xor", v, m), m)
            return ("int", v, size, signed)
        if isinstance(t, Computed):
            return ("int", self.eval(t.expr, loc.decl), 8, False)
        if isinstance(t, _Value):
            return ("int", t.v, 8, t.signed)
        if isinstance(t, LEB128):
            a = self.small(loc.addr)
            self.emit(ir.LebSize(ir.VReg("lebsz"), a.base, a.disp))
            return ("int", self.emit(ir.LebValue(ir.VReg("leb"), a.base, a.disp, t.signed)), 8, t.signed)
        if isinstance(t, CString):
            return ("cstr", loc.addr, t.maxlen)
        if isinstance(t, Bytes):
            if not isinstance(t.size, int):
                raise TypeError("Bytes with a computed length can be laid out and skipped, not read yet")
            return ("bytes", loc.addr, t.size)
        if isinstance(t, Switch):
            raise TypeError(f"a path cannot end at {t!r}; name a field of one of its cases")
        if isinstance(t, Struct):
            raise EndsAtStruct(t.name, value_fields(loc.sctx.resolved))
        raise TypeError(f"a path must end in an integer, pointer, string or bytes, not {t!r}")

    # -- queries -------------------------------------------------------------------------------
    def query(self, paths):
        levels, self.cols = split_paths(paths)
        self.depth = len(levels)
        self.levels = levels
        self.index_offs = tuple(8 + 8 * j for j in range(self.depth - 1))
        self.columns, self.off, self.seq = [], 8 + 8 * max(self.depth - 1, 0), self.depth > 1
        root_addr = Addr(self.emit(ir.Param(ir.VReg("root"), 0)))
        self.root_loc = self.enter(self.schema, root_addr, None, None, self.layout)
        if levels:
            self._level(0, [self.root_loc])
        else:
            self._columns([self.root_loc])
        q = ir.Query(self.cur, self.columns, self.off, not levels, self.depth, self.index_offs)
        q.seq, q.uses_size = self.seq, self.uses_size
        q.cursor_shape = getattr(self, "cursor_shape", None)
        return q

    def _level(self, j, elems):
        """Walk level j's steps from the current element and loop over its [:]."""
        start = elems[-1]
        self.walk(
            start,
            self.levels[j],
            start.sctx,
            on_slice=lambda loc, rest, where, s: self._loop(loc, j, elems, where, s),
            prefix=self._prefix(j),
        )

    def _prefix(self, j):
        return tuple(s for level in self.levels[:j] for s in level)

    def range_bounds(self, loc, step, where, expr_ctx):
        """A slice step's (lo, hi) operands: ("slice",) is (0, None); ("slice", lo, hi) has each
        bound None or (sign, Expr), "-" counting from the end (the elements are counted first,
        and a bound before the start is 0), as Python's."""
        if len(step) == 1:
            return 0, None
        n = None

        def bound(b, default):
            nonlocal n
            if b is None:
                return default
            sign, e = b
            v = self.eval(e, expr_ctx)
            if sign == "+":
                return v
            if n is None:
                n = self.length(loc, where)
            return self.bin("mul", self.bin("sub", n, v), self.bin("ge", n, v))  # max(n - v, 0)

        return bound(step[1], 0), bound(step[2], None)

    def _inside(self, j, elems, elem, where=None):
        if where is not None:  # first, so a condition that can't be read fails the element
            self.emit(ir.Filter(self.where_cond(where, elem)))
        if j == self.depth - 1:
            self._columns(elems + [elem])
        else:
            self._level(j + 1, elems + [elem])

    def scopes(self, loc):
        """-> (Shape, address operands): what a cursor at loc needs, so that rebuild() gives
        back the same struct with the same structs around it (parents, an Each element's pair,
        the declaring struct). The root is the parser's own, and needs no address."""
        if isinstance(loc.type, Ptr):
            loc = self.deref(loc)
        if not isinstance(loc.type, Struct):
            raise TypeError(f"br.cursor needs a path to a struct (or a pointer to one), not {loc.type!r}")
        entries, index, slots, vals = [], {}, {}, []
        root = self.root_loc.sctx

        def slot(addr):
            key = (id(addr.base) if addr.base is not None else None, addr.disp)
            if key not in slots:
                slots[key] = len(vals)
                vals.append(self.addr_val(addr))
            return slots[key]

        def add(obj, entry):
            index[id(obj)] = len(entries)
            entries.append(entry)
            return index[id(obj)]

        def scope(sc):
            if sc is None:
                return None
            if sc is root:
                return -1
            if id(sc) in index:
                return index[id(sc)]
            parent, pair = scope(sc.parent), (place(sc.pair) if sc.pair is not None else None)
            return add(sc, ("scope", sc.stype, sc.resolved.layout, slot(sc.addr), parent, pair))

        def place(lc):
            if id(lc) in index:
                return index[id(lc)]
            sc, decl = scope(lc.sctx), scope(lc.decl)
            return add(lc, ("loc", lc.type, lc.layout, slot(lc.addr), sc, decl))

        place(loc)
        return Shape(tuple(entries), len(vals)), vals

    def rebuild(self, shape, addrs):
        """The Loc a cursor names (see scopes), from its address parameters. Built once per
        cursor in a query, so that its columns share what they read."""
        key = ("cursor", shape, tuple(a if isinstance(a, int) else id(a) for a in addrs))
        hit = self.memo.get(key)
        if hit is not None and any(hit[1] is b for b in self.active):
            return hit[0]
        if len(addrs) != shape.naddrs:
            raise ValueError("a cursor's addresses don't match its shape")
        vals = [a if isinstance(a, int) else self.eval(a, None) for a in addrs]

        def addr(i):
            v = vals[i]
            return Addr(None, v) if isinstance(v, int) else Addr(v)

        objs = []
        for e in shape.entries:
            get = lambda i: None if i is None else self.root_loc.sctx if i == -1 else objs[i]  # noqa: E731
            if e[0] == "scope":
                _, t, layout, a, parent, pair = e
                objs.append(SCtx(t, addr(a), get(parent), t._at(layout), get(pair)))
            else:
                _, t, layout, a, sc, decl = e
                objs.append(Loc(t, addr(a), get(sc), get(decl), layout))
        self.memo[key] = (objs[-1], self.cur, addrs)  # addrs: keeps the ids in key alive
        return objs[-1]

    def _columns(self, elems):
        """One row's columns; each starts from the element of its own level (elems[depth])."""
        for n, (d, suf) in enumerate(self.cols):
            if suf and suf[-1][0] == "scopes":  # making cursors: the addresses they need
                if len(self.cols) != 1:
                    raise TypeError("br.cursor takes one path")
                start = elems[d]
                self.origin = self._prefix(d)
                self.cursor_shape, vals = self.scopes(self.walk(start, suf[:-1], start.sctx, prefix=self.origin))
                for v in vals:
                    self.emit(ir.StoreInt(self.off, 8, v))
                    self.columns.append((f"c{len(self.columns)}", "<u8", self.off))
                    self.off += 8
                return
            start = elems[d]
            self.origin = self._prefix(d)
            val = self.terminal(self.walk(start, suf, start.sctx, prefix=self.origin))
            if val[0] == "int":
                _, v, width, signed = val
                self.emit(ir.StoreInt(self.off, width, v))
                self.columns.append((f"c{n}", f"<{'i' if signed else 'u'}{width}", self.off))
                size = width
            elif val[0] == "float":
                _, v, width = val
                self.emit(ir.StoreInt(self.off, width, v))
                self.columns.append((f"c{n}", f"<f{width}", self.off))
                size = width
            elif val[0] == "bytes":
                _, addr, nbytes = val
                addr = self.small(addr)
                self.emit(ir.StoreBytes(self.off, nbytes, addr.base, addr.disp))
                self.columns.append((f"c{n}", f"V{nbytes}", self.off))
                size = nbytes
            else:
                _, addr, maxlen = val
                addr = self.small(addr)
                self.emit(ir.StoreCStr(self.off, maxlen, addr.base, addr.disp))
                self.columns.append((f"c{n}", f"S{maxlen}", self.off))
                size = maxlen
            self.off += (size + 7) // 8 * 8

    def _loop(self, loc, j, elems, where=None, step=("slice",)):
        t = loc.type
        rows = j == self.depth - 1
        lo, hi = self.range_bounds(loc, step, where, elems[-1].sctx)
        ranged = lo != 0 or hi is not None
        if isinstance(t, (Seq, Each)):
            return self._seqloop(loc, j, elems, rows, where, lo, hi)
        esize = self.elem_size(t, loc.layout)
        count = self.eval(t.count, loc.decl)
        base = self.addr_val(loc.addr)
        filtered = where is not None or ranged
        loop = ir.Loop(count, base, esize, ir.VReg("elem"), rows=rows, level=j, filtered=filtered, lo=lo, hi=hi)
        if filtered:
            self.seq = True  # the row count isn't known up front
        self.emit(loop)
        with self.block(loop.body):
            self._inside(j, elems, self.enter(t.elem, Addr(loop.elem), loc.sctx, loc.decl, loc.layout), where)

    def _seqloop(self, loc, j, elems, rows, where=None, lo=0, hi=None):
        self.seq = True
        it = self.iterate(loc)
        filtered = where is not None or lo != 0 or hi is not None
        loop = ir.SeqLoop(
            it.base, it.end, it.count, it.cur, rows=rows, level=j, exclusive=it.exclusive, filtered=filtered
        )
        loop.lo, loop.hi = lo, hi
        self.emit(loop)
        # the row is lowered inside the until and size blocks, so it reuses their values (they
        # always run first)
        with self.block(loop.until):
            loop.stop = self.it_until(it)
            loop.skip = it.skip
            with self.block(loop.size):
                loop.next, loop.carry = self.it_size(it)
                with self.block(loop.body):
                    self._inside(j, elems, it.elem, where)


class _Value:
    """An integer already computed (a field several Switch cases have)."""

    def __init__(self, v, signed):
        self.v, self.signed = v, signed

    def __repr__(self):
        return "value"


class _It:
    """Stepping through a sequence: the primary cursor `cur` walks `prim` (a Seq or Array at
    `pl`) from `base`, ending at `end`/`count`/until; `pelem` is its element. For an Each, `vc`
    is the cursor through the Each's own elements (from `vinit`), `elem` its element (with pelem
    as its pair) and `result` = vc; otherwise elem = pelem and result = cur."""


CMP = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "lt": lambda a, b: a < b,
    "le": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "ge": lambda a, b: a >= b,
}


def _grouped(t):
    """A Switch's cases as (key or tuple of keys, type): keys with the same type share one
    block, compiled once. In the order of each type's first key, as Select tests them."""
    groups = {}
    for k, ct in t.cases.items():
        groups.setdefault(id(ct), (ct, []))[1].append(k)
    return [(ks[0] if len(ks) == 1 else tuple(ks), ct) for ct, ks in groups.values()]


def struct_loc(sctx):
    return Loc(sctx.stype, sctx.addr, sctx, sctx.parent, sctx.resolved.layout)


def fold(op, a, b):
    if op == "add":
        r = a + b
    elif op == "sub":
        r = a - b
    elif op == "mul":
        r = a * b
    elif op == "div":
        r = a // b if b else 0
    elif op == "and":
        r = a & b
    elif op == "or":
        r = a | b
    elif op == "xor":
        r = a ^ b
    elif op == "lsh":
        r = a << (b & 63)
    elif op == "rsh":
        r = a >> (b & 63)
    elif op in CMP:
        r = int(CMP[op](a, b))
    else:
        raise ValueError(op)
    return r & MASK


class Shape:
    """Where a cursor's struct sits: entries ("scope", struct, layout, address, parent, pair)
    for the structs around it and ("loc", type, layout, address, struct, declaring struct)
    for places, the last being the cursor's own. Fields are entry indices, -1 for the root,
    or None; addresses index the cursor's naddrs address parameters. Equal shapes compile
    to the same program."""

    __slots__ = ("entries", "naddrs", "_hash")

    def __init__(self, entries, naddrs):
        self.entries, self.naddrs = entries, naddrs
        self._hash = hash((tuple((e[0], id(e[1]), e[2], *e[3:]) for e in entries), naddrs))

    def __eq__(self, o):
        return (
            isinstance(o, Shape)
            and o.naddrs == self.naddrs
            and len(o.entries) == len(self.entries)
            and all(
                a[1] is b[1] and a[0] == b[0] and a[2:] == b[2:] for a, b in zip(o.entries, self.entries, strict=True)
            )
        )

    def __hash__(self):
        return self._hash

    @property
    def type(self):
        return self.entries[-1][1]

    def __repr__(self):
        return f"<{self.type.name} at {self.naddrs} addresses>"


def lower(schema, paths, based=False, layout=DEFAULT):
    return Lowerer(schema, based, layout).query(paths)
