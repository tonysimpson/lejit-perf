"""Schema types.

Declarations are layout-neutral, as in C: `U32`'s byte order, a pointer's size and how a struct's
fields are aligned come from a Layout. The Parser gives the target's layout; a struct can pin
some or all of it for itself and everything inside (a PNG is big-endian whatever reads it). A
struct laid out under two different layouts gets two layouts, computed once each.

Expressions in a schema (counts, offsets, sizes, `at`, `on`, `until`) are evaluated with `this`
meaning the struct that declares the field, except where noted.
"""

from .paths import Const, Expr, Path, SizeOf


class Layout:
    """How declarations become bytes: byte order, field alignment and pointer size.

    - endian: "little" or "big", for integers that don't say (U32 does not; U32be does);
    - align: the most a field is aligned to, as C's `#pragma pack(n)`: each packed field goes at
      a multiple of min(its natural alignment, align), and a struct's size is rounded up to its
      alignment. align=1 is packed, with no padding;
    - ptr: the size of Ptr and USize (4 or 8).

    Any of them can be None, meaning "inherit": a struct's `layout=` pins only what it gives,
    and the rest comes from where the struct is used (in the end, the Parser's layout)."""

    __slots__ = ("endian", "align", "ptr")

    def __init__(self, endian=None, *, align=None, ptr=None):
        if endian not in (None, "little", "big"):
            raise ValueError("endian is 'little' or 'big'")
        if align is not None and (align < 1 or align & (align - 1)):
            raise ValueError("align must be a power of two")
        if ptr not in (None, 4, 8):
            raise ValueError("ptr is 4 or 8")
        object.__setattr__(self, "endian", endian)
        object.__setattr__(self, "align", align)
        object.__setattr__(self, "ptr", ptr)

    def __setattr__(self, k, v):
        raise AttributeError("layouts are immutable")

    def over(self, base):
        """This layout, with anything it leaves as None taken from `base`."""
        return Layout(self.endian or base.endian, align=self.align or base.align, ptr=self.ptr or base.ptr)

    def _key(self):
        return (self.endian, self.align, self.ptr)

    def __eq__(self, o):
        return isinstance(o, Layout) and o._key() == self._key()

    def __hash__(self):
        return hash(self._key())

    def __repr__(self):
        parts = [repr(self.endian)] if self.endian else []
        parts += [f"{k}={v}" for k, v in (("align", self.align), ("ptr", self.ptr)) if v is not None]
        return f"Layout({', '.join(parts)})"


DEFAULT = Layout("little", align=1, ptr=8)  # the Parser's default: packed, 64-bit
LITTLE, BIG = Layout("little"), Layout("big")  # pin only the byte order
X86_64 = Layout("little", align=8, ptr=8)  # C on x86-64 and AArch64 Linux
AARCH64 = X86_64
I386 = Layout("little", align=4, ptr=4)  # C on 32-bit x86 Linux (U64 aligned to 4)


class Type:
    pass


class Int(Type):
    """An integer of 1, 2, 4 or 8 bytes, unsigned or (signed=True) two's complement. big=None
    takes the byte order from the layout; True or False fixes it.

    In expressions every integer is 64-bit and wraps; a signed one is sign-extended first, so
    -1 as an I32 is 2**64 - 1 there (comparisons are unsigned). As a column it comes out
    negative."""

    float = False

    def __init__(self, size, big=None, signed=False):
        if size not in (1, 2, 4, 8):
            raise ValueError("integer size must be 1, 2, 4 or 8")
        self.size, self.big, self.signed = size, None if size == 1 else big, bool(signed)

    def __repr__(self):
        return f"{'I' if self.signed else 'U'}{self.size * 8}{_order(self.big)}"


class Float(Int):
    """An IEEE 754 float of 4 or 8 bytes. It can be a column (a Python float), not part of an
    expression."""

    float = True

    def __init__(self, size, big=None):
        if size not in (4, 8):
            raise ValueError("float size must be 4 or 8")
        super().__init__(size, big)

    def __repr__(self):
        return f"F{self.size * 8}{_order(self.big)}"


def _order(big):
    return "" if big is None else "be" if big else "le"


U8, U16, U32, U64 = Int(1), Int(2), Int(4), Int(8)
U16be, U32be, U64be = Int(2, True), Int(4, True), Int(8, True)
U16le, U32le, U64le = Int(2, False), Int(4, False), Int(8, False)
I8, I16, I32, I64 = (Int(n, signed=True) for n in (1, 2, 4, 8))
I16be, I32be, I64be = (Int(n, True, signed=True) for n in (2, 4, 8))
I16le, I32le, I64le = (Int(n, False, signed=True) for n in (2, 4, 8))
F32, F64 = Float(4), Float(8)
F32be, F64be = Float(4, True), Float(8, True)
F32le, F64le = Float(4, False), Float(8, False)


class _USize(Type):
    """An unsigned integer the size of a pointer (C's size_t or uintptr_t; ELF's Addr and Off)."""

    def __repr__(self):
        return "USize"


USize = _USize()


class Ptr(Type):
    """An address in the target, of the layout's pointer size. Navigating through it
    dereferences it, like C's `->`."""

    def __init__(self, target):
        self.target = target

    def __repr__(self):
        return f"Ptr({self.target!r})"


class CString(Type):
    """A NUL-terminated string, read as at most maxlen - 1 bytes. Its size (for packing what
    follows it, or sizeof) is its length with the NUL, which must be in the first maxlen bytes."""

    def __init__(self, maxlen):
        if maxlen < 1:
            raise ValueError("maxlen must be at least 1")
        self.maxlen = maxlen

    def __repr__(self):
        return f"CString({self.maxlen})"


class Bytes(Type):
    """n raw bytes, returned as bytes. In an expression, a Bytes of 1, 2, 4 or 8 bytes is the
    little-endian integer with those bytes, so it compares equal to a bytes literal.

    n can be an expression in the declaring struct (Bytes(this.length)); such a field can be
    laid out and skipped, but not read yet."""

    def __init__(self, n):
        if isinstance(n, int) and n < 1:
            raise ValueError("Bytes needs at least one byte")
        if not isinstance(n, (int, Expr)):
            raise TypeError("Bytes takes an int or an expression")
        self.size = n

    def __repr__(self):
        return f"Bytes({self.size!r})"


class LEB128(Type):
    """A LEB128-encoded integer (at most 10 bytes): unsigned, or signed (sign-extended to 64
    bits). Its size is the encoded length, available to expressions through sizeof()."""

    def __init__(self, signed):
        self.signed = signed

    def __repr__(self):
        return "SLEB128" if self.signed else "ULEB128"


ULEB128, SLEB128 = LEB128(False), LEB128(True)


class Array(Type):
    """`count` elements of `elem`, which must have a fixed size under the layout. Usually reached
    through a Ref or Ptr; it can also be a field in its own right (a C array member)."""

    def __init__(self, elem, count):
        if isinstance(elem, (LEB128, CString, Switch)) or (isinstance(elem, Bytes) and not isinstance(elem.size, int)):
            raise TypeError("array elements need a fixed size; use Seq for variable-sized ones")
        self.elem, self.count = elem, count

    def __repr__(self):
        return f"Array({self.elem!r})"


class Seq(Type):
    """Elements one after another, each starting where the previous one ended, so elements can
    vary in size (a struct whose size is an expression, or a LEB128). Reached through a Ref or
    Ptr. The sequence ends at the first of:
      - `count` elements;
      - `end`: an element would start at or after this data offset (see Ref);
      - `until`: evaluated with `this` as each element; the element where it is true is the last.
        With inclusive=False it is a terminator instead: part of the data (counted in the
        sequence's size) but not an element, like the (0, 0) entry ending a DWARF attribute list.
      - `nesting=(opens, closes)`: the data is a flattened tree, and the Seq is one sibling list
        of it. An element where `opens` holds starts a subtree, which ends at the element where
        `closes` holds at its depth; the subtree's elements are consumed but are not elements
        of the Seq (count, index and Lookup see only depth 0, and until is checked only there).
        A DWARF DIE's children: Seq(DIE, until=this.code == 0, inclusive=False,
        nesting=(this.body.has_children, this.code == 0)).
    An element that does not move forward (size 0, or wrapping) fails with a read fault and ends
    the sequence. Indexing walks from the start, so seq[i] costs i steps. A Seq's size is where
    it ends, so it can be a packed field with more after it (walking it to find that)."""

    def __init__(self, elem, *, count=None, end=None, until=None, inclusive=True, nesting=None):
        if count is None and end is None and until is None:
            raise ValueError("Seq needs at least one of count, end or until")
        if (until is not None or nesting is not None) and not isinstance(elem, Struct):
            raise TypeError("until and nesting need struct elements (they are evaluated on each one)")
        if nesting is not None and (not isinstance(nesting, tuple) or len(nesting) != 2):
            raise TypeError("nesting is (opens, closes): two expressions on an element")
        self.elem, self.count, self.end, self.until = elem, count, end, until
        self.inclusive, self.nesting = inclusive, nesting

    def __repr__(self):
        return f"Seq({self.elem!r})"


class Each(Type):
    """A sequence paired element by element with another one, `pairs` (a path, in the declaring
    struct, to an Array or Seq): element k is an `elem` struct starting where element k - 1
    ended, and its `Pair()` field is element k of `pairs`. It has as many elements as `pairs`.

    For data whose layout is described by other data, as in DWARF, where a DIE's attribute
    values follow the (attribute, form) list of its abbreviation:

        Attr = Struct("Attr", spec=Pair(), value=Switch(this.spec.form, FORMS))
        DIE = Struct("DIE", ..., attrs=Each(this.abbrev.specs, Attr))

    Like a Seq it can be sliced, indexed, searched with Lookup and sized."""

    def __init__(self, pairs, elem):
        if not isinstance(pairs, Path):
            raise TypeError("Each's pairs is a path to an array or sequence, e.g. this.abbrev.specs")
        if not isinstance(elem, Struct):
            raise TypeError("Each's elements are structs with a Pair() field")
        self.pairs, self.elem = pairs, elem

    def __repr__(self):
        return f"Each({self.elem!r})"


class Pair(Type):
    """In an Each element: the element of the paired sequence that goes with it."""

    def __repr__(self):
        return "Pair()"


class Switch(Type):
    """One of several types at the same place, chosen by the value of `on`. `cases` maps
    integers (or bytes, as for Const) to types; `default` is used for any other value.

    A path names a field of one of the cases, such as `chunk.body.width`, and goes through the
    case that has that field. If `on` selects a different case, that path fails with E_CASE.

    Its size is that of the selected case (E_SIZE if no case and no default), so a Switch can be
    a packed field with more after it, e.g. one value per DWARF form. If the format has a length
    field, lay the Switch over a Bytes field of that length instead, so a value with no case
    still has a size:

        data=Bytes(this.length), body=(8, Switch(this.type, {b"IHDR": IHDR}))"""

    def __init__(self, on, cases, default=None):
        self.on, self.default = on, default
        self.cases = {Const(k).v: t for k, t in cases.items()}

    def __repr__(self):
        return f"Switch({self.on!r})"


class Ref(Type):
    """A virtual field: `target` lives at data offset `at`, evaluated in the declaring struct.
    Data offsets count from the start of the data: the buffer, or in live mode Parser's `base`
    (absolute addresses if there is none). Pointers (Ptr) are always absolute.

    `within`, a path to a struct, makes that struct the target's parent (its `this._`, or for a
    Seq or Array target, its elements') instead of the declaring struct: for a reference to an
    entry of an enclosing table, such as a DWARF DIE reference, whose target needs its unit
    around it, not the attribute that refers to it. The target's own count, end and until
    expressions are still evaluated in the declaring struct."""

    def __init__(self, target, at, within=None):
        if within is not None and not isinstance(within, Path):
            raise TypeError("within is a path to a struct, e.g. this._._")
        self.target, self.at, self.within = target, at, within

    def __repr__(self):
        return f"Ref({self.target!r})"


class Computed(Type):
    """A named value: a field that is an expression, not data (name=12 + this.n). It takes no
    space; reading it, or using this.name in another expression, evaluates the expression in the
    struct. Made by Struct when a field's spec is an expression."""

    def __init__(self, expr):
        self.expr = expr

    def __repr__(self):
        return f"Computed({self.expr!r})"


class Lookup(Type):
    """A virtual field: the first element of a sequence or array whose key equals a value.

        abbrev = Lookup(this._.abbrevs, key=this.code, value=this.abbrev_code)

    `seq` is a path (in the declaring struct) to an Array or Seq of structs; `key` is evaluated
    with `this` as each element; `value` in the declaring struct. Paths go on through the found
    element (die.abbrev.tag). No element with that key fails with E_KEY; elements before a match
    that can't be read (their key, until or size) fail the lookup with E_FAULT.

    Compiled code builds a table of keys below 4096 the first time a sequence is searched in a
    run and reuses it while the same sequence is searched again (all the DIEs of one CU), so
    lookups cost O(1); larger keys are searched for linearly."""

    def __init__(self, seq, *, key, value):
        if not isinstance(seq, Path):
            raise TypeError("Lookup's seq is a path to an array or sequence, e.g. this._.items")
        self.seq, self.key, self.value = seq, key, value

    def __repr__(self):
        return f"Lookup({self.seq!r})"


class Align:
    """Padding in a packed struct: the next field starts at a multiple of n bytes from the start
    of the struct. Use it as a field with any name (it is not kept as a field): _pad=Align(4)."""

    def __init__(self, n):
        if n < 1 or n & (n - 1):
            raise ValueError("Align takes a power of two")
        self.n = n


# ---- sizes and alignment under a layout -----------------------------------------------------------


def int_format(t, layout):
    """(size, big-endian?) of an integer type under a full layout."""
    if isinstance(t, (_USize, Ptr)):
        return layout.ptr, layout.endian == "big"
    big = t.big if t.big is not None else layout.endian == "big"
    return t.size, big and t.size > 1


def static_size(t, layout):
    """The size of t if it is the same for every instance, else None."""
    if isinstance(t, Int):
        return t.size
    if isinstance(t, (_USize, Ptr)):
        return layout.ptr
    if isinstance(t, Bytes):
        return t.size if isinstance(t.size, int) else None
    if isinstance(t, Struct):
        s = t.layout(layout).size
        return s if isinstance(s, int) else None
    if isinstance(t, Array) and isinstance(t.count, int):
        e = static_size(t.elem, layout)
        return None if e is None else t.count * e
    return None


def has_size(t, layout):
    """Whether t has a size at all (possibly only known at run time)."""
    if isinstance(t, (Int, _USize, Ptr, Bytes, LEB128, Array, CString, Seq, Each)):
        return True
    if isinstance(t, Switch):
        cases = list(t.cases.values()) + ([t.default] if t.default is not None else [])
        return all(has_size(c, layout) for c in cases)
    if isinstance(t, Struct):
        return t.layout(layout).size is not None
    return False


def alignment(t, layout):
    """Natural (C) alignment of a type under a full layout, before `align` caps it."""
    if isinstance(t, Int):
        return t.size
    if isinstance(t, (_USize, Ptr)):
        return layout.ptr
    if isinstance(t, Struct):
        return t.layout(layout).natural
    if isinstance(t, Array):
        return alignment(t.elem, layout)
    return 1


def _align_up(v, n):
    if n == 1:
        return v
    if isinstance(v, int):
        return (v + n - 1) & -n
    return (v + (n - 1)) & ~(n - 1)


class Resolved:
    """A struct laid out under a full layout: field name -> (offset or None, type), its size
    (int, expression or None), and its alignment."""

    def __init__(self, struct, layout):
        self.struct, self.layout = struct, layout
        self.fields, self.offsets = {}, {}
        pack, cursor, unsized, natural = layout.align, 0, None, 1
        if struct.base is not None:  # a base struct's fields come first, as in ctypes
            b = struct.base._at(layout)
            self.fields.update(b.fields)
            self.offsets.update(b.offsets)
            cursor, natural = b.size, b.natural
            if cursor is None:
                unsized = f"the base {struct.base.name}"
        for name, spec in struct._specs:
            if isinstance(spec, Align):
                if cursor is None:
                    raise TypeError(f"{struct.name}: Align after {unsized}, which has no size")
                cursor = _align_up(cursor, spec.n)
                continue
            if isinstance(spec, tuple):  # explicit offset, or Ref: an overlay
                self.fields[name] = spec
                self.offsets[name] = spec[0]
                continue
            if cursor is None:
                raise TypeError(
                    f"{struct.name}.{name} follows {unsized}, which has no size; give one of them an explicit offset"
                )
            a = min(alignment(spec, layout), pack)
            natural = max(natural, alignment(spec, layout))
            off = _align_up(cursor, a)
            self.fields[name] = (off, spec)
            self.offsets[name] = off
            size = static_size(spec, layout)
            if size is not None:
                cursor = off + size
            elif has_size(spec, layout):
                cursor = off + SizeOf(Path(("this", 0), (("field", name),)))
            else:
                cursor, unsized = None, f"{name} ({spec!r})"
        self.natural = natural  # alignment before the `align` cap
        self.alignment = min(natural, pack)
        packed = struct.base is not None or any(not isinstance(s, tuple) for _, s in struct._specs)
        if struct.size is not None:
            self.size = struct.size
        elif packed and cursor is not None:
            self.size = _align_up(cursor, self.alignment)
        else:
            self.size = None

    def __repr__(self):
        return f"<{self.struct.name} under {self.layout}: size {self.size!r}, offsets {self.offsets}>"


_CONFIG = ("_layout_", "_size_", "_fields_")


class _StructMeta(type):
    """Makes `class Name(Struct): ...` build a Struct object, so the two styles are the same thing:

        class Chunk(Struct):                   Chunk = Struct("Chunk", length=U32, ...,
            _layout_ = BIG                                    layout=BIG)
            length = U32
            ...

    Fields are the class attributes, in order (any spec the constructor takes). Settings are
    `_layout_` and `_size_` (or class keywords: class Chunk(Struct, layout=BIG)), and fields can
    also be listed ctypes-style as `_fields_ = [(name, spec), ...]`, before any attributes.
    Subclassing a struct puts its fields first and the new ones after its size, as ctypes does;
    its layout pin is inherited unless the subclass overrides it."""

    def __new__(mcs, name, bases, ns, **kw):
        if ns.get("__module__") == __name__ and name == "Struct":
            return super().__new__(mcs, name, bases, ns)
        unknown = set(kw) - {"layout", "size"}
        if unknown:
            raise TypeError(f"{name}: unknown class keyword(s) {sorted(unknown)}")
        given = [b for b in ns.get("__orig_bases__", bases) if isinstance(b, Struct)]
        if len(given) > 1:
            raise TypeError(f"{name}: a struct can have only one base struct")
        if [b for b in bases if b is not Struct]:
            raise TypeError(f"{name}: a struct's only base can be Struct or another struct")
        layout = kw.get("layout", ns.get("_layout_"))
        size = kw.get("size", ns.get("_size_"))
        st = Struct(name, size, layout=layout, _base=given[0] if given else None)
        for fname, spec in ns.get("_fields_", ()):
            st.add(fname, spec)
        for fname, spec in ns.items():
            if (fname.startswith("__") and fname.endswith("__")) or fname in _CONFIG:
                continue
            if callable(spec) and not isinstance(spec, (Type, Expr)):
                raise TypeError(f"{name}.{fname}: a struct class holds fields, not methods")
            st.add(fname, spec)
        st.__doc__ = ns.get("__doc__")
        return st


class Struct(Type, metaclass=_StructMeta):
    """A struct. Each field is one of:
      - name=Type: packed, starting where the previous packed field ended (aligned as the
        layout says), or at 0;
      - name=(offset, Type): at an explicit offset, which can be an expression in `this`;
      - name=Ref(Type, at): a computed field that lives elsewhere (offset None is the same);
      - name=Lookup(seq, key=, value=): the element of a sequence with a given key;
      - name=<expression>: a named value, e.g. desc_at=12 + align4(this.n_namesz). It is not
        data: reading it gives the number, and other expressions can use this.desc_at;
      - any name=Align(n): padding to a multiple of n.
    Fields at explicit offsets and Refs are overlays: they don't move where the next packed field
    goes. Mix them freely, e.g. a few known fields of a C struct by offset.

    `size` defaults to where the last packed field ends, rounded up to the struct's alignment
    (None if there are no packed fields). Give it when the struct is bigger, or as an expression
    in `this`. Offsets of packed fields after a variable-sized one (LEB128, Bytes(expr), a struct
    of varying size) become expressions.

    `layout=` pins a Layout (or part of one) for this struct and what's inside it; otherwise it
    takes the layout of wherever it is used. `.layout(L)` shows the result for a layout. A field
    called `layout` has to be added with .add(), or declared in the class style.

    The same struct can be written as a class (see _StructMeta):

        class Chunk(Struct):
            _layout_ = BIG
            length = U32
            type = Bytes(4)
    """

    def __init__(self, name, size=None, /, *, layout=None, _base=None, **fields):
        if layout is not None and not isinstance(layout, Layout):
            raise TypeError("layout= takes a Layout")
        if _base is not None and _base.pin is not None:
            layout = _base.pin if layout is None else layout.over(_base.pin)
        self.name, self.size, self.pin, self.base = name, size, layout, _base
        self._specs, self._resolved = [], {}
        self._names = set()
        for fname, spec in fields.items():
            self.add(fname, spec)

    def add(self, name, spec, type=None):
        """Add a field, as for the constructor: add(name, Type), add(name, (offset, Type)) or
        add(name, offset, Type). Returns self, so schemas can be built up in code (or made
        recursive, e.g. Node.add("next", Ptr(Node)))."""
        if type is not None:
            spec = (spec, type)
        if isinstance(spec, Expr):
            spec = (None, Computed(spec))
        elif isinstance(spec, int):
            raise TypeError(f"{self.name}.{name}: a bare number isn't a field; for a named constant use Const(n)")
        if isinstance(spec, (Ref, Lookup, Pair)):
            spec = (None, spec)
        if isinstance(spec, tuple):
            offset, t = spec
            if not (offset is None or isinstance(offset, (int, Expr))):
                raise TypeError("a field offset is an int, an expression or None")
            if not isinstance(t, Type):
                raise TypeError(f"{self.name}.{name}: not a type: {t!r}")
        elif not isinstance(spec, (Type, Align)):
            raise TypeError(f"{self.name}.{name}: give a type, (offset, type) or Ref(type, at)")
        self._specs.append((name, spec))
        if not isinstance(spec, Align):
            self._names.add(name)
        self._resolved.clear()
        return self

    def _all_specs(self):
        return (self.base._all_specs() if self.base is not None else []) + self._specs

    def __mro_entries__(self, bases):
        return (Struct,)  # `class B(A)` with A a struct: see _StructMeta

    def has_field(self, name):
        return name in self._names or (self.base is not None and self.base.has_field(name))

    def layout(self, context=DEFAULT):
        """This struct laid out where `context` is the layout around it -> Resolved."""
        eff = self.pin.over(context) if self.pin is not None else context
        if eff.endian is None or eff.align is None or eff.ptr is None:
            eff = eff.over(DEFAULT)
        return self._at(eff)

    def _at(self, eff):
        """Laid out under the full layout eff, ignoring the pin (already applied)."""
        r = self._resolved.get(eff)
        if r is None:
            r = self._resolved[eff] = Resolved(self, eff)
        return r

    def __repr__(self):
        return self.name
