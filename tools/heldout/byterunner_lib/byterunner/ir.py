"""A small IR between paths and brvm code.

Values are virtual registers (VReg), each defined once, except flags (see below). Operands are a
VReg or a plain int. Control flow is structured: a Query body is a list of instructions, and a Loop
holds its own body. That keeps the passes simple: liveness, hoisting and error policy are all
explicit here rather than buried in the code generator.

Error policy. A fallible instruction (Load, Check, StoreCStr) that fails:
  - at the top level: fails the whole query with its code;
  - inside a Loop body: sets that row's status to its code and skips to the next row.
Hoisting moves loop-invariant loads out of the loop but must not change which rows fail, or with
which code. So a hoisted fallible instruction records failure in a flag instead (set once, first
failure wins), and a CheckFlag left at its original position in the body fails each row with the
flag's code. Columns of a failed row are unspecified.

Sequences (SeqLoop, SeqWalk) have blocks of their own that run once per element: `until` (gives
`stop`) and `size` (gives `next`, the address of the next element), and for a SeqLoop the row
`body`, which runs after them and can reuse their values. Their failures follow the rules in each
class's docstring. CSE runs across the blocks in that order; hoisting only moves body code.
"""

from dataclasses import dataclass, field
from typing import Optional, Union


class VReg:
    __slots__ = ("id", "hint")
    _n = 0

    def __init__(self, hint=""):
        VReg._n += 1
        self.id, self.hint = VReg._n, hint

    def __repr__(self):
        return f"%{self.id}{'.' + self.hint if self.hint else ''}"


Operand = Union[VReg, int]


@dataclass(eq=False)
class Param:
    dst: VReg
    index: int
    pure = True
    fallible = False

    def uses(self):
        return []


@dataclass(eq=False)
class Ctx:
    """dst = a context block slot (abi.CTX_*), such as the data length or base."""

    dst: VReg
    slot: int
    pure = True
    fallible = False

    def uses(self):
        return []


@dataclass(eq=False)
class Bin:
    dst: VReg
    op: str  # add sub mul div and or xor lsh rsh; eq ne lt le gt ge (unsigned, 1/0)
    a: Operand
    b: Operand
    pure = True
    fallible = False

    def uses(self):
        return [x for x in (self.a, self.b) if isinstance(x, VReg)]


@dataclass(eq=False)
class Load:
    """dst = zero-extended `width`-byte read at base + disp (base None = absolute), little-endian
    unless big."""

    dst: VReg
    width: int
    base: Optional[VReg]
    disp: int
    flag: Optional[VReg] = None
    big: bool = False
    pure = True
    fallible = True

    def uses(self):
        return [x for x in (self.base, self.flag) if x is not None]


@dataclass(eq=False)
class Check:
    """Fail with `code` unless a < b (unsigned)."""

    a: Operand
    b: Operand
    code: int
    flag: Optional[VReg] = None
    dst = None
    pure = True
    fallible = True

    def uses(self):
        return [x for x in (self.a, self.b, self.flag) if isinstance(x, VReg)]


@dataclass(eq=False)
class InitFlag:
    dst: VReg
    pure = False
    fallible = False

    def uses(self):
        return []


@dataclass(eq=False)
class CheckFlag:
    flag: VReg
    dst = None
    pure = False
    fallible = True

    def uses(self):
        return [self.flag]


@dataclass(eq=False)
class StoreInt:
    off: int
    width: int
    src: Operand
    dst = None
    pure = False
    fallible = False

    def uses(self):
        return [self.src] if isinstance(self.src, VReg) else []


@dataclass(eq=False)
class StoreCStr:
    off: int
    maxlen: int
    base: Optional[VReg]
    disp: int
    dst = None
    pure = False
    fallible = True

    def uses(self):
        return [self.base] if self.base is not None else []


@dataclass(eq=False)
class StoreBytes:
    """Copy n bytes at base + disp into the row at off; fails if any is unreadable."""

    off: int
    n: int
    base: Optional[VReg]
    disp: int
    dst = None
    pure = False
    fallible = True

    def uses(self):
        return [self.base] if self.base is not None else []


@dataclass(eq=False)
class LebSize:
    """dst = length of the LEB128 at base + disp; fails if it is unreadable or over LEB_MAX."""

    dst: VReg
    base: Optional[VReg]
    disp: int
    flag: Optional[VReg] = None
    pure = True
    fallible = True

    def uses(self):
        return [x for x in (self.base, self.flag) if x is not None]


@dataclass(eq=False)
class LebValue:
    """dst = value of the LEB128 at base + disp (0 if malformed). Lowering always puts a LebSize
    for the same address first, which does the failing."""

    dst: VReg
    base: Optional[VReg]
    disp: int
    signed: bool
    pure = True
    fallible = False

    def uses(self):
        return [self.base] if self.base is not None else []


RANGES = """A Loop or SeqLoop's range, [lo:hi] (a query's xs[2:5]), counts positions: the
elements its Filter keeps, or all of them without one; an element that fails counts too. Before
each element, a position at or past hi ends the loop (so nothing past the range is read). An
element kept at a position before lo is dropped as a Filter drops one: no row, and no index in
an outer loop's rows. A failure before that point (in until or size, or the where condition)
still fails the element's row, wherever it is."""


@dataclass(eq=False)
class Filter:
    """In a loop's body (br.where): if cond is 0, drop this element: no row (and in an outer
    loop, no rows or marker for it), and it doesn't count towards the loop's indices. Failures
    before it fail the element as usual. Never moved: hoisting resets its flag chain here, so a
    failure after it can't fail an element it drops."""

    cond: Operand
    dst = None
    pure = False
    fallible = False

    def uses(self):
        return [self.cond] if isinstance(self.cond, VReg) else []


@dataclass(eq=False)
class Loop:
    """For each of `count` elements at base, base + stride, ...: bind elem and run body.

    With rows=True (the innermost loop of a query) each element makes one row. In a query with
    one loop, the query fails with E_CAPACITY up front if the output has fewer than `count` rows;
    in a nested query each row checks the capacity as a sequence does.

    With rows=False (an outer loop of a nested query) the body holds the next loop in. A failure
    in the body writes one failed row for the element (status = the code, level byte = level + 1,
    and the indices of this loop and those around it) and moves on to the next element. An
    element whose body made no rows gets such a row with status E_EMPTY."""

    count: Operand
    base: Operand
    stride: int
    elem: VReg
    body: list = field(default_factory=list)
    rows: bool = True
    level: int = 0
    filtered: bool = False  # its body has a Filter, or it has a range (lo, hi)
    lo: Operand = 0  # a range ([lo:hi]): see RANGES
    hi: Optional[Operand] = None
    dst = None
    pure = False
    fallible = True

    def uses(self):
        return [x for x in (self.count, self.base, self.lo, self.hi) if isinstance(x, VReg)]

    def blocks(self):
        return [self.body]


class _Seq:
    """What the sequence instructions share. `elem` steps from `base` to `next` (computed in
    `size`); the sequence ends at `end` (elem >= end), after `count` elements, or where `until`
    gives stop != 0. With `exclusive`, the element where it stops is a terminator: consumed, but
    not an element (no row, can't be indexed or found). `carry` holds (vreg, init, next) cursors
    stepped alongside elem (next computed in `size`), for sequences paired with another; next <=
    elem is a fault only for elem itself. `result` is what an element's address is: elem, or a
    carry vreg. `skip` (computed in `until`, which then runs first) marks an element inside a
    nested subtree: it is stepped over (until's stop is ignored) and doesn't count."""

    def uses(self):
        vals = [getattr(self, f, None) for f in ("base", "end", "count", "index", "value", "lo", "hi")]
        vals += [init for _, init, _ in self.carry]
        return [x for x in vals if isinstance(x, VReg)]

    def tail_uses(self):
        names = ("stop", "skip", "next", "key", "keepv")
        vals = [getattr(self, f, None) for f in names] + [n for _, _, n in self.carry]
        return [x for x in vals if isinstance(x, VReg)]

    def own(self):
        return [self.elem] + [v for v, _, _ in self.carry]


@dataclass(eq=False)
class SeqLoop(_Seq):
    """One row per element of a sequence. Before each element: stop at the end or count, and
    fail the query with E_CAPACITY if the output is full (rows=True only). Then:
      1. `until` gives `stop`; an exclusive stop ends the sequence here, with no row.
      2. `size` gives `next` (and carries' nexts). A failure in until or size fails the row with
         its code and ends the sequence; so does next <= elem (E_FAULT) unless it stopped.
      3. `body` makes the row (failures fail the row, as in a Loop). It can use values from
         until and size, which always ran first.
      4. stop != 0 ends the sequence after this row."""

    base: Operand
    end: Optional[Operand]
    count: Optional[Operand]
    elem: VReg
    body: list = field(default_factory=list)
    until: list = field(default_factory=list)
    stop: Optional[Operand] = None
    size: list = field(default_factory=list)
    next: Operand = None
    rows: bool = True  # rows=False: an outer loop, with failures handled as for Loop
    level: int = 0
    carry: list = field(default_factory=list)
    exclusive: bool = False
    skip: Optional[Operand] = None
    filtered: bool = False  # its body has a Filter, or it has a range (lo, hi)
    lo: Operand = 0  # a range ([lo:hi]): see RANGES
    hi: Optional[Operand] = None
    dst = None
    pure = False
    fallible = True

    def blocks(self):
        return [self.until, self.size, self.body]  # in the order they run


@dataclass(eq=False)
class SeqWalk(_Seq):
    """Walk a sequence (failures fail the path in the current context).

    Index mode: dst = result for element `index`, or E_INDEX if the sequence ends first. At each
    element k: end or count reached -> E_INDEX; an exclusive stop -> E_INDEX; k == index ->
    found; an inclusive stop -> E_INDEX; size (next <= elem: E_FAULT); move on.
    With a `keep` block (br.where), only elements whose `keepv` is nonzero count towards
    `index`, and each element runs until, size (next <= elem: E_FAULT unless it stops), then
    keep, before the index is compared; a failure in any of them fails the path.

    to_end mode (index None): dst = the value `result` has after the last element (its end:
    the sequence's size is dst - base). At each element: end or count reached -> done; until;
    an exclusive stop -> done: result = next (the terminator is part of the sequence) when it is
    elem, else result as it is (a carry has no element for the terminator); size; an inclusive
    stop -> done after it; next <= elem: E_FAULT; move on.
    With `ndst`, to_end mode also counts the elements: ndst = how many there were (not the
    terminator, nor those inside a nested subtree), or with a `keep` block (run after size, for
    the elements counted) how many it kept. A terminator isn't sized then, so dst isn't the end:
    a counting walk is for its count."""

    dst: VReg
    base: Operand
    end: Optional[Operand]
    index: Optional[Operand]
    elem: VReg
    until: list = field(default_factory=list)
    stop: Optional[Operand] = None
    size: list = field(default_factory=list)
    next: Operand = None
    count: Optional[Operand] = None
    carry: list = field(default_factory=list)
    exclusive: bool = False
    result: Optional[VReg] = None
    pdst: Optional[VReg] = None  # also: elem at the found element (for Each, the pair)
    skip: Optional[Operand] = None
    keep: Optional[list] = None
    keepv: Optional[Operand] = None
    ndst: Optional[VReg] = None  # to_end mode: the number of elements (kept, with keep)
    pure = False
    fallible = True

    def blocks(self):
        return [self.until, self.size] + ([self.keep] if self.keep is not None else [])


@dataclass(eq=False)
class StrSize:
    """dst = length of the NUL-terminated string at base + disp, NUL included; fails if there is
    no NUL in the first maxlen bytes or they can't be read."""

    dst: VReg
    maxlen: int
    base: Optional[VReg]
    disp: int
    flag: Optional[VReg] = None
    pure = True
    fallible = True

    def uses(self):
        return [x for x in (self.base, self.flag) if x is not None]


@dataclass(eq=False)
class Select:
    """dst = the value of the case whose key equals `on`: its block runs, then dst = its value.
    No match: the default's block and value, or fail with `code` if there is none. Failures in
    a block are failures in the surrounding context."""

    dst: VReg
    on: Operand
    cases: list  # (key, block, value); key may be a tuple of keys that share the block
    default: Optional[tuple] = None  # (block, value)
    code: int = 3  # abi.E_CASE, or E_SIZE for a Switch's size
    pure = False
    fallible = True

    def uses(self):
        return [self.on] if isinstance(self.on, VReg) else []

    def tail_uses(self):
        vals = [v for _, _, v in self.cases] + ([self.default[1]] if self.default else [])
        return [v for v in vals if isinstance(v, VReg)]

    def blocks(self):
        return [b for _, b, _ in self.cases] + ([self.default[0]] if self.default else [])


@dataclass(eq=False)
class Find(_Seq):
    """dst = result for the first element whose key equals `value`. At each element: end or
    count reached -> not found; an exclusive stop -> not found; `keyb` gives `key`; a match ->
    found; an inclusive stop -> not found after it; size (next <= elem is a fault); move on. Not
    found: E_KEY. A failure in the blocks before a match: E_FAULT. Codegen keeps a table per
    Find (its site) so that repeated searches of one sequence cost one load."""

    dst: VReg
    base: Operand
    end: Optional[Operand]
    count: Optional[Operand]
    value: Operand
    elem: VReg
    keyb: list
    key: Operand
    until: list
    stop: Optional[Operand]
    size: list
    next: Operand
    carry: list = field(default_factory=list)
    exclusive: bool = False
    result: Optional[VReg] = None
    pdst: Optional[VReg] = None  # also: elem at the found element (for Each, the pair)
    table: bool = True  # False: always search (the sequence is new each time, as an Each's is)
    skip: Optional[Operand] = None
    pure = False
    fallible = True

    @property
    def until_first(self):
        return self.exclusive or self.skip is not None

    def blocks(self):
        return [self.until, self.keyb, self.size] if self.until_first else [self.keyb, self.until, self.size]


LOOPS = (Loop, SeqLoop, SeqWalk, Find)
BLOCKED = LOOPS + (Select,)  # instructions with blocks of their own


@dataclass(eq=False)
class Query:
    body: list
    columns: list  # (name, numpy format, offset)
    rowsize: int
    scalar: bool
    depth: int = 0  # number of nested loops ([:]s)
    index_offs: tuple = ()  # row offsets of the u32 index of each outer loop (depth > 1)

    @property
    def nested(self):
        return self.depth > 1


# ---- operand renaming --------------------------------------------------------------------------

_OPERANDS = {
    Bin: ("a", "b"),
    Load: ("base", "flag"),
    Check: ("a", "b", "flag"),
    CheckFlag: ("flag",),
    StoreInt: ("src",),
    StoreCStr: ("base",),
    Loop: ("count", "base", "lo", "hi"),
    StoreBytes: ("base",),
    LebSize: ("base", "flag"),
    StrSize: ("base", "flag"),
    Select: ("on",),
    LebValue: ("base",),
    SeqLoop: ("base", "end", "count", "stop", "skip", "next", "lo", "hi"),
    SeqWalk: ("base", "end", "index", "count", "stop", "skip", "next", "keepv"),
    Filter: ("cond",),
    Find: ("base", "end", "count", "value", "key", "stop", "skip", "next"),
}


def _rename(ins, m):
    for f in _OPERANDS.get(type(ins), ()):
        v = getattr(ins, f)
        if isinstance(v, VReg) and v in m:
            setattr(ins, f, m[v])


# ---- passes ------------------------------------------------------------------------------------

_COMMUTATIVE = {"add", "mul", "and", "or", "xor"}


def _key(ins):
    if isinstance(ins, Param):
        return ("param", ins.index)
    if isinstance(ins, Ctx):
        return ("ctx", ins.slot)
    if isinstance(ins, Bin):
        a, b = ins.a, ins.b
        if ins.op in _COMMUTATIVE and _order(b) < _order(a):
            a, b = b, a
        return ("bin", ins.op, a, b)
    if isinstance(ins, Load) and ins.flag is None:
        return ("load", ins.width, ins.base, ins.disp, ins.big)
    if isinstance(ins, LebSize) and ins.flag is None:
        return ("lebsize", ins.base, ins.disp)
    if isinstance(ins, StrSize) and ins.flag is None:
        return ("strsize", ins.maxlen, ins.base, ins.disp)
    if isinstance(ins, LebValue):
        return ("lebval", ins.base, ins.disp, ins.signed)
    if isinstance(ins, Check) and ins.flag is None:
        return ("check", ins.a, ins.b, ins.code)
    return None


def _order(x):
    return (1, x.id) if isinstance(x, VReg) else (0, x)


def _seq_blocks(ins):
    """Names of a sequence instruction's blocks, in the order they run."""
    if isinstance(ins, SeqLoop):
        return ("until", "size", "body")
    if isinstance(ins, Find):
        return ("until", "keyb", "size") if ins.until_first else ("keyb", "until", "size")
    if isinstance(ins, SeqWalk) and ins.keep is not None:
        return ("until", "size", "keep")
    return ("until", "size")


def cse(body, table=None, rename=None):
    """Value numbering over the tree. Memory is treated as constant during a run, so equal loads
    are equal. A duplicate of an earlier fallible instruction can go: if the first failed, the
    second was never reached.

    Paths count too: in case k of a Select on x, x == k; after Check(0 < (x != c)), x != c. What
    an earlier Select on x computed in the case those facts pick is then available, so a second
    Select on x (or a Find inside it) reuses the first's work. A Select left with empty blocks,
    or a Find, that repeats an earlier one is dropped for it."""
    table = {} if table is None else table
    rename = {} if rename is None else rename
    out = []
    for ins in body:
        if isinstance(ins, _Seq):
            # values defined in the blocks (stop, next, key, carries' nexts) are renamed after
            # them; each block sees what the ones that run before it computed
            _rename(ins, rename)
            ins.carry = [(v, rename.get(i, i) if isinstance(i, VReg) else i, n) for v, i, n in ins.carry]
            t = dict(table)
            for name in _seq_blocks(ins):
                setattr(ins, name, cse(getattr(ins, name), t, rename))
            _rename(ins, rename)
            ins.carry = [(v, i, rename.get(n, n) if isinstance(n, VReg) else n) for v, i, n in ins.carry]
            if isinstance(ins, Find) and not ins.carry:
                k = ("find", _shape(ins))
                if k in table:
                    first = table[k]
                    for f in ("dst", "result", "pdst"):
                        if getattr(ins, f) is not None:
                            rename[getattr(ins, f)] = getattr(first, f)
                    continue
                table[k] = ins
            out.append(ins)
            continue
        _rename(ins, rename)
        if isinstance(ins, Loop):
            ins.body = cse(ins.body, dict(table), rename)
            out.append(ins)
            continue
        if isinstance(ins, Select):
            if _cse_select(ins, table, rename):
                out.append(ins)
            continue
        k = _key(ins)
        if k is not None and k in table:
            if ins.dst is not None:
                rename[ins.dst] = table[k]
            continue
        if k is not None:
            table[k] = ins.dst
        if isinstance(ins, Bin):
            table[("def", ins.dst)] = (ins.op, ins.a, ins.b)
        elif isinstance(ins, Check) and ins.flag is None and ins.a == 0 and isinstance(ins.b, VReg):
            d = table.get(("def", ins.b))  # passing it means b != 0
            if d and d[0] == "ne" and isinstance(d[1], VReg) and isinstance(d[2], int):
                _learn(table, d[1], ne={d[2]})
            else:
                _learn(table, ins.b, ne={0})
        out.append(ins)
    return out


def _cse_select(ins, table, rename):
    """CSE a Select's cases, each starting from what dominates the Select plus what the path to
    it implies. False if it repeats an earlier Select and can go."""
    on = ins.on
    keyed, cases = {}, []
    for k, b, v in ins.cases:
        ks = k if isinstance(k, tuple) else (k,)
        t = dict(table)
        if isinstance(on, VReg):
            _learn(t, on, eq=ks)
        b = cse(b, t, rename)
        cases.append((k, b, rename.get(v, v) if isinstance(v, VReg) else v))
        for key in ks:
            keyed[key] = t
    ins.cases = cases
    default = None
    if ins.default:
        t = dict(table)
        if isinstance(on, VReg):
            _learn(t, on, ne=set(keyed))
        b, v = ins.default
        ins.default = (cse(b, t, rename), rename.get(v, v) if isinstance(v, VReg) else v)
        default = t
    if not isinstance(on, VReg):
        return True
    table[("sel", on)] = table.get(("sel", on), ()) + ((keyed, default),)
    k = ("select", on, tuple((c, v) for c, _, v in ins.cases), ins.default[1] if ins.default else None)
    if k in table and not any(ins.blocks()):
        rename[ins.dst] = table[k]
        return False
    table.setdefault(k, ins.dst)
    return True


def _learn(t, x, eq=None, ne=None):
    """Add to t what an earlier Select on x computed on the path where x is one of eq (all the
    same case), or none of ne."""
    if ne is not None:
        ne = t[("ne", x)] = t.get(("ne", x), frozenset()) | frozenset(ne)
    for keyed, default in t.get(("sel", x), ()):
        if eq is not None:
            picks = {id(keyed[k]) if k in keyed else id(default) for k in eq}
            src = (keyed[eq[0]] if eq[0] in keyed else default) if len(picks) == 1 else None
        else:
            src = default if set(keyed) <= ne else None
        if src is not None:
            for k, v in src.items():
                if k not in t:
                    t[k] = v
                elif k[0] == "sel" and t[k] is not v:  # both paths' Selects on k[1]
                    t[k] = t[k] + tuple(r for r in v if all(r is not q for q in t[k]))
                elif k[0] == "ne":
                    t[k] = t[k] | v


def _shape(ins):
    """ins as nested tuples, with the values it defines numbered in order: equal shapes compute
    equal results from the same operands."""
    local = {v: None for v in _all_defs(ins)}
    n = [0]

    def walk(x):
        if isinstance(x, VReg):
            if x not in local:
                return x
            if local[x] is None:
                local[x] = n[0]
                n[0] += 1
            return ("v", local[x])
        if isinstance(x, (list, tuple)):
            return tuple(walk(y) for y in x)
        if hasattr(x, "__dataclass_fields__"):
            return (type(x).__name__,) + tuple(walk(getattr(x, f)) for f in x.__dataclass_fields__)
        return x

    return walk(ins)


def _defs(ins):
    """The values an instruction defines for the code after it."""
    return [v for v in (ins.dst, getattr(ins, "pdst", None), getattr(ins, "ndst", None)) if v is not None]


def _block_names(ins):
    if isinstance(ins, Loop):
        return ("body",)
    if isinstance(ins, Select):
        return None  # cases: see _select_blocks
    return _seq_blocks(ins)


def _all_blocks(ins):
    return ins.blocks() if isinstance(ins, BLOCKED) else []


def _all_defs(ins):
    """Values ins defines, including inside its blocks."""
    out = list(_defs(ins))
    if isinstance(ins, LOOPS):
        out += ins.own() if isinstance(ins, _Seq) else [ins.elem]
    for blk in _all_blocks(ins):
        for b in blk:
            out += _all_defs(b)
    return out


def _select_ok(sel):
    """A Select whose cases are straight-line pure code (and Selects): hoistable as a unit."""
    for blk in sel.blocks():
        for b in blk:
            if isinstance(b, Select):
                if not _select_ok(b):
                    return False
            elif not b.pure or getattr(b, "flag", None) is not None:
                return False
    return True


def _select_uses(sel):
    defined, used = set(), []
    for blk in sel.blocks():
        for b in blk:
            used += _select_uses(b) if isinstance(b, Select) else b.uses()
            defined.update(_all_defs(b))
    used += sel.uses() + sel.tail_uses()
    return [u for u in used if u not in defined]


def _select_fallible(sel):
    if sel.default is None:
        return True
    return any(_select_fallible(b) if isinstance(b, Select) else b.fallible for blk in sel.blocks() for b in blk)


def _set_flag(ins, flag):
    ins.flag = flag
    if isinstance(ins, Select):
        for blk in ins.blocks():
            for b in blk:
                if isinstance(b, Select):
                    _set_flag(b, flag)
                elif b.fallible:
                    b.flag = flag


def hoist(body):
    """Move loop-invariant instructions out of every loop's blocks (Loop bodies; a sequence's
    until, size and body; a Find's key block), keeping error semantics: a fallible instruction
    moved out records its failure in a flag, checked where it was. Pure Selects move as a unit.
    Inner loops go first, so an invariant can move out of several at once."""
    out = []
    for ins in body:
        if isinstance(ins, Select):
            for _, blk, _ in ins.cases:
                blk[:] = hoist(blk)
            if ins.default:
                ins.default[0][:] = hoist(ins.default[0])
        elif isinstance(ins, LOOPS):
            for name in _block_names(ins):
                setattr(ins, name, hoist(getattr(ins, name)))
        if not isinstance(ins, LOOPS):
            out.append(ins)
            continue
        inside = set(ins.own() if isinstance(ins, _Seq) else [ins.elem])
        for blk in ins.blocks():
            for b in blk:
                inside.update(_all_defs(b))
        pre = []
        for name in _block_names(ins):
            setattr(ins, name, _extract(getattr(ins, name), inside, pre))
        out.extend(pre)
        out.append(ins)
    return out


def _extract(blk, inside, pre):
    """Move what in blk doesn't depend on `inside` to `pre`; -> what stays. (Not out of Select
    cases: running those speculatively cost more stack than it saved time on DWARF.)

    A pure instruction that can't fail moves out of as many loops as it is invariant in (inner
    loops go first). One that can fail moves out of one loop: it is given a flag, set up by an
    InitFlag in `pre` and checked by a CheckFlag where it was, and an instruction with a flag
    never moves again (it uses the flag, which the loop around defines), nor does an InitFlag
    (it stays with the instructions that set its flag, so a flag is reset each time round)."""
    kept, flag = [], None  # flag: shared by hoisted instructions while nothing kept can fail first
    for b in blk:
        if isinstance(b, InitFlag) or getattr(b, "flag", None) is not None:
            movable = False
        elif isinstance(b, Select):
            movable = _select_ok(b) and not any(u in inside for u in _select_uses(b))
            fallible = _select_fallible(b)
        else:
            movable = b.pure and not isinstance(b, LOOPS) and not any(u in inside for u in b.uses())
            fallible = b.fallible
        if movable:
            for d in _defs(b):
                inside.discard(d)
            if fallible:
                if flag is None:
                    flag = VReg("flag")
                    pre.append(InitFlag(flag))
                    kept.append(CheckFlag(flag))
                    kept[-1].origin = getattr(b, "origin", ())  # (for error messages: where it was)
                _set_flag(b, flag)
            pre.append(b)
            continue
        if b.fallible or isinstance(b, Filter):
            flag = None
        kept.append(b)
    return kept


def dce(body):
    """Drop pure, infallible instructions whose results are never used."""
    while True:
        used = set()
        _collect_uses(body, used)
        removed = [False]
        body = _dce(body, used, removed)
        if not removed[0]:
            return body


def _collect_uses(body, used):
    for ins in body:
        used.update(ins.uses())
        if isinstance(ins, BLOCKED):
            if hasattr(ins, "tail_uses"):
                used.update(ins.tail_uses())
            for b in ins.blocks():
                _collect_uses(b, used)


def _dce(body, used, removed):
    out = []
    for ins in body:
        if isinstance(ins, LOOPS):
            for name in ("body", "until", "size", "keyb", "keep"):
                if getattr(ins, name, None) is not None:
                    setattr(ins, name, _dce(getattr(ins, name), used, removed))
        elif isinstance(ins, Select):
            ins.cases = [(k, _dce(b, used, removed), v) for k, b, v in ins.cases]
            if ins.default:
                ins.default = (_dce(ins.default[0], used, removed), ins.default[1])
        elif ins.pure and not ins.fallible and ins.dst is not None and ins.dst not in used:
            removed[0] = True
            continue
        out.append(ins)
    return out


def optimise(q):
    q.body = cse(q.body)
    q.body = hoist(q.body)
    q.body = dce(q.body)
    return q


def dump(body, indent=""):
    lines = []
    for ins in body:
        if isinstance(ins, Loop):
            lines.append(f"{indent}loop {ins.elem!r} in {ins.count!r} x {ins.stride} from {ins.base!r}:")
            lines.append(dump(ins.body, indent + "    "))
        elif isinstance(ins, Select):
            lines.append(f"{indent}{ins.dst!r} = select {ins.on!r}:")
            for k, b, v in ins.cases:
                lines.append(f"{indent}  case {k!r} -> {v!r}:")
                lines.append(dump(b, indent + "    "))
            if ins.default:
                lines.append(f"{indent}  default -> {ins.default[1]!r}:")
                lines.append(dump(ins.default[0], indent + "    "))
        elif isinstance(ins, Find):
            lines.append(
                f"{indent}{ins.dst!r} = find {ins.value!r} from {ins.base!r} end {ins.end!r} count {ins.count!r}:"
            )
            lines.append(f"{indent}  key -> {ins.key!r}:")
            lines.append(dump(ins.keyb, indent + "    "))
            lines.append(f"{indent}  until -> {ins.stop!r}:")
            lines.append(dump(ins.until, indent + "    "))
            lines.append(f"{indent}  size -> next {ins.next!r}:")
            lines.append(dump(ins.size, indent + "    "))
        elif isinstance(ins, (SeqLoop, SeqWalk)):
            if isinstance(ins, SeqLoop):
                lines.append(f"{indent}seqloop {ins.elem!r} from {ins.base!r} end {ins.end!r} count {ins.count!r}:")
            else:
                n = f", {ins.ndst!r} = count" if ins.ndst is not None else ""
                lines.append(
                    f"{indent}{ins.dst!r}{n} = seqwalk {ins.elem!r} from {ins.base!r} "
                    f"end {ins.end!r} to index {ins.index!r}:"
                )
            lines.append(f"{indent}  until -> {ins.stop!r}:")
            lines.append(dump(ins.until, indent + "    "))
            lines.append(f"{indent}  size -> next {ins.next!r}:")
            lines.append(dump(ins.size, indent + "    "))
            if isinstance(ins, SeqWalk) and ins.keep is not None:
                lines.append(f"{indent}  keep -> {ins.keepv!r}:")
                lines.append(dump(ins.keep, indent + "    "))
            if isinstance(ins, SeqLoop):
                lines.append(f"{indent}  row:")
                lines.append(dump(ins.body, indent + "    "))
        else:
            lines.append(indent + repr(ins))
    return "\n".join(lines)
