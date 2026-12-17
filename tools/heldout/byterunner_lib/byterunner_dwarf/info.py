"""A schema for .debug_info (with its abbreviations and strings), and C types as schemas.

    import byterunner as br
    import byterunner_dwarf as dwarf

    data = open("libfoo.so", "rb").read()
    info = br.Parser(dwarf.schema(dwarf.sections(data)), data).root
    dies = info.units[:].dies[:]
    br.rows(dies.body.tag, dies.body.name.value.s)  # every DIE's tag and name

A unit's DIEs are a flat sequence in file order (children follow their parent; a DIE with code 0
ends a sibling list and has no body). A DIE's `body` has its abbreviation's `tag` and
`has_children`, its attributes as `attrs` (an Each over the abbreviation's specs: `attrs[i].spec.attr`,
`.spec.form` and `.value`) and the attributes in ATTRS by name (`name`, `type`, `byte_size`, ...).
A reference's value has `die`, the DIE it refers to: `body.type.value.die.body.name.value.s`.
A DIE's `children` are its child DIEs (each with its own `children`): a struct's members.
An attribute value has `value` for integer forms (constants, references, section offsets,
string offsets, addresses) and `s` for strings (inline, .debug_str or .debug_line_str).
DWARF 5's indexed forms (clang's usual ones) resolve through the unit's str_offsets_base and
addr_base: for strx `value` is the .debug_str offset and `s` the string, for addrx `value` is
the address, and `index` is the index in both.

Covers 32-bit DWARF 2 to 5, compile and partial units. Not yet: 64-bit DWARF, type and split
units, and DW_FORM_indirect.
"""

# Only byterunner's public API.
import hashlib
import os
import struct as _struct
import tempfile

import byterunner as br
from byterunner import (
    SLEB128,
    U8,
    U16,
    U32,
    U64,
    ULEB128,
    Array,
    Bytes,
    Const,
    CString,
    Each,
    Float,
    Int,
    Lookup,
    Pair,
    Ptr,
    Ref,
    Seq,
    Struct,
    Switch,
    USize,
    offsetof,
    root,
    sizeof,
    this,
)

from .version import __version__

DW_AT_name = 0x03

# attributes a DIE body has as fields (each a Lookup, so it costs nothing unless used)
ATTRS = {
    "sibling": 0x01,
    "name": 0x03,
    "byte_size": 0x0B,
    "upper_bound": 0x2F,
    "count": 0x37,
    "data_member_location": 0x38,
    "declaration": 0x3C,
    "encoding": 0x3E,
    "type": 0x49,
    "bit_size": 0x0D,
    "bit_offset": 0x0C,  # DWARF 2 and 3 (and GCC's DWARF 4): from the storage unit's top bit
    "data_bit_offset": 0x6B,
    "low_pc": 0x11,
    "high_pc": 0x12,
    "str_offsets_base": 0x72,  # DWARF 5: where a unit's strx entries start
    "addr_base": 0x73,  # and its addrx entries
}
NAME_MAX = 4096

TAGS = {
    "array_type": 0x01,
    "enumeration_type": 0x04,
    "member": 0x0D,
    "pointer_type": 0x0F,
    "compile_unit": 0x11,
    "structure_type": 0x13,
    "subroutine_type": 0x15,
    "typedef": 0x16,
    "union_type": 0x17,
    "inlined_subroutine": 0x1D,
    "subrange_type": 0x21,
    "base_type": 0x24,
    "const_type": 0x26,
    "enumerator": 0x28,
    "subprogram": 0x2E,
    "variable": 0x34,
    "volatile_type": 0x35,
    "formal_parameter": 0x05,
    "lexical_block": 0x0B,
}


def sections(data):
    """{name: (offset, size)} of an ELF64 file's sections, read with byterunner."""
    Shdr = Struct(
        "Shdr",
        64,
        sh_name=(0, U32),
        sh_offset=(24, U64),
        sh_size=(32, U64),
        name=Ref(CString(64), at=root.sections[root.e_shstrndx].sh_offset + this.sh_name),
    )
    Elf = Struct(
        "Elf64",
        64,
        e_shoff=(0x28, U64),
        e_shnum=(0x3C, U16),
        e_shstrndx=(0x3E, U16),
        sections=Ref(Array(Shdr, count=this.e_shnum), at=this.e_shoff),
    )
    s = br.Parser(Elf, data).root.sections[:]
    return {n.decode(): (o, z) for n, o, z in zip(s.name(), s.sh_offset(), s.sh_size(), strict=True)}


def schema(secs):
    """The DWARF schema for a file whose sections are `secs` ({name: (offset, size)}, as from
    `sections`). The root has `units`, the units of .debug_info, and `type_units`: DWARF 4's
    type units, from .debug_types (or, without that section, `units` again)."""
    info, info_size = secs[".debug_info"]
    abbrev = secs[".debug_abbrev"][0]
    strs = secs.get(".debug_str", (0, 0))[0]
    line_strs = secs.get(".debug_line_str", (0, 0))[0]
    str_offsets = secs.get(".debug_str_offsets", (0, 0))[0]
    addrs = secs.get(".debug_addr", (0, 0))[0]

    Spec = Struct(
        "AttrSpec",
        attr=ULEB128,
        form=ULEB128,
        const=Switch(this.form, {0x21: Struct("ImplicitConst", value=SLEB128)}, default=Struct("NoConst", 0)),
    )
    Abbrev = Struct(
        "Abbrev",
        code=ULEB128,
        tag=ULEB128,
        children=U8,
        specs=Seq(Spec, until=(this.attr == 0) & (this.form == 0), inclusive=False),
    )

    Name = CString(NAME_MAX)

    def v(name, t):
        return Struct(name, value=t)

    def block(name, t):
        return Struct(name, n=t, data=Bytes(this.n))

    u8, u16, u32, u64 = v("Form1", U8), v("Form2", U16), v("Form4", U32), v("Form8", U64)
    unit = this._._._._  # from a form's struct: Attr, Body, DIE, Unit

    # offsets (in other sections, or of the unit's own length) are 4 bytes in 32-bit DWARF and 8
    # in 64-bit DWARF; `on` is the unit's is64, from wherever each of these is used
    def offset_sized(is64):
        return Switch(is64, {0: u32, 1: u64})

    def strp(name, section):
        return Struct(name, o=offset_sized(unit.is64), value=this.o.value, s=Ref(Name, at=section + this.value))

    sec_offset = Struct("SecOffset", o=offset_sized(unit.is64), value=this.o.value)
    # references within the unit: `die` (added below, as DIE is defined in terms of them)
    refs = [v(f"Ref{n}", t) for n, t in (("1", U8), ("2", U16), ("4", U32), ("8", U64), ("ULEB", ULEB128))]
    ref1, ref2, ref4, ref8, ref_udata = refs
    # a type unit's signature: `unit` is the type unit, `type_die` its type's DIE (added below);
    # not `die`, as that DIE's parent is another unit, and a Switch's cases must agree on it
    ref_sig8 = Struct("RefSig8", value=U64)
    u24 = Struct("Form3", lo=U8, hi=U16, value=this.lo + (this.hi << 8))
    uleb = v("FormULEB", ULEB128)

    # DWARF 5's indexed forms: one struct each for strx* and addrx*, so a query compiles the
    # unit's bases once, not once per index width
    # the index: ULEB128 for strx and addrx, then 1, 2, 3 and 4 bytes for strx1-4 and addrx1-4
    widths = (u8, u16, u24, u32) * 2
    ix = Switch(this._.spec.form, dict(zip(range(0x25, 0x2D), widths, strict=True)), default=uleb)
    Strx = Struct("Strx", ix=ix, index=this.ix.value)  # an index into .debug_str_offsets
    entry_at = str_offsets + unit.str_base + (4 + 4 * unit.is64) * this.index
    Strx.add("entry", Ref(offset_sized(unit.is64), at=entry_at))
    Strx.add("value", this.entry.value)
    Strx.add("s", Ref(Name, at=strs + this.value))
    Addrx = Struct("Addrx", ix=ix, index=this.ix.value)  # an index into .debug_addr
    entry = Switch(unit.hdr.address_size, {8: u64, 4: u32, 2: u16})
    Addrx.add("entry", Ref(entry, at=addrs + unit.addr_base + unit.hdr.address_size * this.index))
    Addrx.add("value", this.entry.value)

    # in rough order of how common they are: a Select tests the cases in order
    forms = {
        0x0B: u8,  # data1
        0x13: ref4,  # ref4
        0x0E: strp("Strp", strs),  # strp
        0x19: Struct("FlagPresent", 0, value=this._.spec.form - 0x18),  # flag_present: 1
        0x05: u16,  # data2
        0x21: Struct("Implicit", 0, value=this._.spec.const.value),  # implicit_const
        0x801: u64,  # addr, address_size 8 (see the key below)
        0x17: sec_offset,  # sec_offset
        0x08: Struct("String", s=Name),  # string
        0x18: block("Exprloc", ULEB128),  # exprloc
        0x07: u64,  # data8
        0x06: u32,  # data4
        0x1F: strp("LineStrp", line_strs),  # line_strp
        0x0D: v("FormSLEB", SLEB128),  # sdata
        0x0F: uleb,  # udata
        0x0C: u8,  # flag
        0x11: ref1,  # ref1
        0x12: ref2,  # ref2
        0x14: ref8,  # ref8
        0x15: ref_udata,  # ref_udata
        0x10: sec_offset,  # ref_addr (DWARF 3 on; DWARF 2's are address-sized)
        0x20: ref_sig8,  # ref_sig8
        0x0A: block("Block1", U8),
        0x03: block("Block2", U16),
        0x04: block("Block4", U32),
        0x09: block("Block", ULEB128),
        0x1E: Struct("Data16", data=Bytes(16)),
        0x401: u32,  # addr, address_size 4
        0x201: u16,  # addr, address_size 2
        **dict.fromkeys((0x1A, 0x25, 0x26, 0x27, 0x28), Strx),  # strx, strx1-4: one case (see Switch)
        **dict.fromkeys((0x1B, 0x29, 0x2A, 0x2B, 0x2C), Addrx),  # addrx, addrx1-4
        0x22: uleb,  # loclistx
        0x23: uleb,  # rnglistx
        0x1C: u32,  # ref_sup4
        0x24: u64,  # ref_sup8
        0x1D: sec_offset,  # strp_sup
        0x1F20: sec_offset,  # GNU_ref_alt
        0x1F21: sec_offset,  # GNU_strp_alt
        0x1F01: uleb,  # GNU_addr_index
        0x1F02: uleb,  # GNU_str_index
    }
    # Attr -> Body -> DIE -> Unit
    address_size = this._._._.hdr.address_size
    form = this.spec.form
    Attr = Struct(
        "Attr",
        spec=Pair(),
        value=Switch(form | ((form == 1) * (address_size << 8)), forms),
        # the value as DW_FORM_sec_offset, whatever the form: for the unit's bases, which are
        # always sec_offset, and are read for strx and addrx, so can't go through `value`
        so=(0, offset_sized(this._._._.is64)),
        sec_offset=this.so.value,
    )
    Body = Struct(
        "DIEBody",
        abbrev=Lookup(this._._.abbrevs, key=this.code, value=this._.code),
        attrs=Each(this.abbrev.specs, Attr),
        tag=this.abbrev.tag,
        has_children=this.abbrev.children,
        **{k: Lookup(this.attrs, key=this.spec.attr, value=a) for k, a in ATTRS.items()},
    )
    Null = Struct("NullDIE", 0, has_children=this._.code, tag=this._.code)  # both 0
    types, types_size = secs.get(".debug_types", (0, 0))
    at = offsetof(this)
    in_types = (at >= types) & (at < types + types_size) if types_size else 0
    DIE = Struct(
        "DIE",
        code=ULEB128,
        body=Switch(this.code, {0: Null}, default=Body),
        # in its unit's section (.debug_info, or .debug_types), as references and pyelftools give
        # it; from where it is, as a DIE reached by a reference has no unit as its parent
        offset=offsetof(this) - info - in_types * (types - info),
    )

    # unit headers: after the length and version; the type units' signature and type offset
    # (0 for other units, so a Lookup by signature can read every unit's)
    def no_type(name, size=None, **fields):
        return Struct(name, size, **fields, type_signature=Const(0), type_offset=Const(0))

    hdr_offset = offset_sized(this._.is64)  # from a header: its unit's
    Header = no_type("UnitHeader", ao=hdr_offset, abbrev_offset=this.ao.value, address_size=U8)
    TypeHeader4 = Struct(  # .debug_types (DWARF 4)
        "TypeUnitHeader",
        ao=hdr_offset,
        abbrev_offset=this.ao.value,
        address_size=U8,
        type_signature=U64,
        to=hdr_offset,
        type_offset=this.to.value,
    )
    type5 = Struct("TypeUnit5", type_signature=U64, to=offset_sized(this._._.is64), type_offset=this.to.value)
    dwo5 = no_type("SplitUnit5", dwo_id=U64)  # skeleton and split compile units
    Header5 = Struct(
        "UnitHeader5",
        unit_type=U8,
        address_size=U8,
        ao=hdr_offset,
        abbrev_offset=this.ao.value,
        ext=Switch(this.unit_type, {2: type5, 6: type5, 4: dwo5, 5: dwo5}, default=no_type("CompileUnit5", 0)),
        type_signature=this.ext.type_signature,
        type_offset=this.ext.type_offset,
    )
    Length32 = Struct("Length32", 0, value=this._.unit_length)
    Length64 = Struct("Length64", 0, value=Ref(U64, at=offsetof(this) + 4))

    def unit_struct(name, section, header):
        return Struct(
            name,
            this.hsize + this.length,
            unit_length=(0, U32),
            is64=this.unit_length == 0xFFFFFFFF,  # 64-bit DWARF: the length follows, as a U64
            hsize=4 + 8 * this.is64,  # the size of the length
            len=(0, Switch(this.is64, {0: Length32, 1: Length64})),
            length=this.len.value,
            version=(this.hsize, U16),
            hdr=(this.hsize + 2, Switch(this.version, {5: Header5}, default=header)),
            abbrevs=Ref(Seq(Abbrev, until=this.code == 0, inclusive=False), at=abbrev + this.hdr.abbrev_offset),
            dies=(this.hsize + 2 + sizeof(this.hdr), Seq(DIE, end=offsetof(this) + this.hsize + this.length)),
            offset=offsetof(this) - section,  # in its section
            signature=this.hdr.type_signature,  # type units: the signature references use
            type_offset=this.hdr.type_offset,  # and the offset of the type's DIE in the unit
            # DWARF 5: the unit DIE's bases for strx and addrx forms (without them, those fail)
            str_base=this.dies[0].body.str_offsets_base.sec_offset,
            addr_base=this.dies[0].body.addr_base.sec_offset,
        )

    Unit = unit_struct("Unit", info, Header)
    units = Ref(Seq(Unit, end=info + info_size), at=info)
    if types_size:  # DWARF 4's type units have a section of their own
        type_units = Ref(Seq(unit_struct("TypeUnit", types, TypeHeader4), end=types + types_size), at=types)
    else:  # DWARF 5's are in .debug_info, with the others
        type_units = units
    # a DIE's children: the sibling list after it, if its abbreviation says it has one
    DIE.add(
        "children",
        Ref(
            Seq(
                DIE,
                count=this.body.has_children * 2**32,
                until=this.code == 0,
                inclusive=False,
                nesting=(this.body.has_children, this.code == 0),
            ),
            at=offsetof(this) + sizeof(this.code) + sizeof(this.body),
            within=this._,
        ),
    )
    for r in refs:
        r.add("die", Ref(DIE, at=offsetof(unit) + this.value, within=unit))
    ref_sig8.add("unit", Lookup(root.type_units, key=this.signature, value=this.value))
    ref_sig8.add("type_die", Ref(DIE, at=offsetof(this.unit) + this.unit.type_offset, within=this.unit))
    return Struct("DebugInfo", 0, units=units, type_units=type_units)


# ---- the Types cache ----------------------------------------------------------------------------

_CACHE_VERSION = f"3:{__version__}"  # what the cached columns mean: change it when they change


def build_id(data, secs=None):
    """The file's GNU build-id (from .note.gnu.build-id) as hex, or None."""
    secs = sections(data) if secs is None else secs
    if ".note.gnu.build-id" not in secs:
        return None
    off, size = secs[".note.gnu.build-id"]
    note = data[off : off + size]
    if len(note) < 12:
        return None
    namesz, descsz, _ = _struct.unpack_from("<III", note)
    desc = 12 + (namesz + 3) // 4 * 4
    return bytes(note[desc : desc + descsz]).hex() or None


def _cache_path(data, secs, cache):
    """Where the Types cache for this file goes. The build-id names the build, and the section
    layout tells an unstripped file from its separate debug file (same build-id, other
    offsets). Without a build-id, the file's contents are hashed."""
    h = hashlib.blake2b(digest_size=16)
    bid = build_id(data, secs)
    h.update(bid.encode() if bid else hashlib.blake2b(data).digest())
    h.update(repr((len(data), sorted(secs.items()), _CACHE_VERSION)).encode())
    if cache is True:
        root = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
        cache = os.path.join(root, "byterunner-dwarf")
    return os.path.join(os.fspath(cache), f"types-{h.hexdigest()}.npz")


# ---- DWARF types as schemas ---------------------------------------------------------------------

_T = {
    "array": 0x01,
    "enum": 0x04,
    "member": 0x0D,
    "pointer": 0x0F,
    "struct": 0x13,
    "subroutine": 0x15,
    "typedef": 0x16,
    "union": 0x17,
    "subrange": 0x21,
    "base": 0x24,
    "const": 0x26,
    "volatile": 0x35,
    "restrict": 0x37,
    "atomic": 0x47,
}
_QUALIFIERS = {_T["typedef"], _T["const"], _T["volatile"], _T["restrict"], _T["atomic"]}
_ATE_FLOAT, _ATE_SIGNED = 0x04, {0x05, 0x06}  # DW_ATE_float; DW_ATE_signed, DW_ATE_signed_char
_NAMED = {_T["struct"], _T["union"], _T["typedef"], _T["enum"], _T["base"]}


class Types:
    """The types in a file's DWARF, as byterunner schemas:

        types = dwarf.Types(data)
        PyObject = types.struct("PyObject")  # a typedef or struct/union tag name
        br.Parser(PyObject, pid=pid, at=addr).root.ob_type.tp_name(str)

    Conversions:
    - typedefs and qualifiers resolve to what they qualify;
    - base types become Int (signed or not, by DW_AT_encoding) or Float, and an enum its
      underlying type; other sizes (long double) become Bytes;
    - `char *` becomes Ptr(CString(STRING_MAX)), `void *` and function pointers USize, other
      pointers Ptr, and arrays Array;
    - structs and unions become a Struct with each member at its offset, anonymous members
      flattened in as in C. A bitfield becomes a named value, `(raw >> shift) & mask` over a
      hidden `<name>__bits` field: unsigned, and for little-endian targets.

    What can't be converted (a flexible array member, which has no length; a bitfield with no
    bit offset, or wider than 64 bits) is left out and recorded in `skipped`:
    {struct name: [(member, reason)]}. `overrides` replaces or adds members, for what the C
    types can't say, such as an array's length:
    {"PyListObject": {"ob_item": Ptr(Array(Ptr(...), count=this.ob_size))}}.

    Per-DIE columns are read once, when first needed (about 150 ms each for libpython); each
    struct's members are one small query. With `cache=True` (or a directory), the columns and
    the name index are all read on first use of a file and saved, in `$XDG_CACHE_HOME/byterunner-dwarf`
    (or that directory), keyed by the file's build-id and section layout; later uses load them.
    So libpython's first `struct()` goes from 1.8 s to about 0.1 s."""

    STRING_MAX = 256
    COLUMNS = (
        "name",
        "type",
        "declaration",
        "byte_size",
        "encoding",
        "data_member_location",
        "upper_bound",
        "count",
        "bit_size",
        "bit_offset",
        "data_bit_offset",
    )  # every per-DIE column the conversion uses

    def __init__(self, data, secs=None, overrides=None, cache=False):
        import numpy as np

        self._np, self._rows = np, br.rows
        self.data = data
        secs = secs or sections(data)
        self.info = secs[".debug_info"][0]
        self.root = br.Parser(schema(secs), data).root
        # the units: .debug_info's, and DWARF 4's type units (in .debug_types), in file order
        sets = [(self.info, self.root.units)]
        if ".debug_types" in secs:
            sets.append((secs[".debug_types"][0], self.root.type_units))
        self._sets = [u for _, u in sorted(sets, key=lambda s: s[0])]
        self.overrides = overrides or {}
        self._cols, self._schemas, self._names = {}, {}, None
        self._sparse = {}  # columns loaded from the cache, as (rows, values), until first used
        self.skipped = {}
        path = _cache_path(data, secs, cache) if cache else None
        if path is None or not self._load(path):
            self.offset, self.tag, self.unit = self._query(lambda d: [offsetof(d), d.body.tag], units=True)
            if path is not None:
                self._save(path)
        self.unit_start = np.searchsorted(self.unit, np.arange(int(self.unit.max()) + 1))
        # each unit (numbered across the sets) as (its set, its index there)
        n = [len(u[:].offset(errors="ignore")) for u in self._sets]
        self._unit_of = [(si, u) for si, k in enumerate(n) for u in range(k)]

    def _query(self, columns, units=False):
        """columns(dies) for the DIEs of every unit, in file order: each column's values (with
        failed rows' as 0) and whether each row succeeded; with units, the values of the two
        columns and each DIE's unit, numbered across the sets."""
        np = self._np
        parts, base = [], 0
        for u in self._sets:
            r = self._rows(*columns(u[:].dies[:]), as_=np.ndarray, errors="ignore")
            parts.append((r, base))
            base += int(r["i0"].max()) + 1 if len(r) else 0
        if units:
            return tuple(np.concatenate([r[c] for r, _ in parts]) for c in ("c0", "c1")) + (
                np.concatenate([r["i0"].astype(np.int64) + b for r, b in parts]),
            )
        return np.concatenate([r["c0"] for r, _ in parts]), np.concatenate([r["status"] == 0 for r, _ in parts])

    # -- the cache
    def _load(self, path):
        np = self._np
        try:
            with np.load(path, allow_pickle=False) as z:
                if str(z["version"]) != _CACHE_VERSION:
                    return False
                n = len(z["offset"])
                sparse = {c: (z[f"i_{c}"], z[f"v_{c}"], str(z[f"d_{c}"])) for c in self.COLUMNS}
                rows = z["name_rows"].tolist()
                names = bytes(z["names"]).decode().split("\0") if rows else []
                found = dict(zip(names, rows, strict=True))
                offset, tag, unit = (z[k].astype(str(z[f"d_{k}"])) for k in ("offset", "tag", "unit"))
        except (OSError, KeyError, ValueError):  # missing, partial or from another version
            return False
        self.offset, self.tag, self.unit = offset, tag, unit
        self._sparse, self._n, self._names = sparse, n, found
        return True

    def _save(self, path):
        np = self._np

        def narrow(a):  # the smallest integer type that holds a's values
            if not a.size:
                return a
            return a.astype(np.result_type(np.min_scalar_type(int(a.min())), np.min_scalar_type(int(a.max()))))

        for c in self.COLUMNS:
            self._col(c)
        self._name_index()
        arrays = dict(
            version=np.array(_CACHE_VERSION),
            offset=narrow(self.offset),
            tag=narrow(self.tag),
            unit=narrow(self.unit),
            names=np.frombuffer("\0".join(self._names).encode(), np.uint8),
            name_rows=np.array(list(self._names.values()), np.int64),
        )
        for c in self.COLUMNS:  # each column as its present rows and their values
            v, ok = self._cols[c]
            rows = np.flatnonzero(ok)
            arrays[f"i_{c}"], arrays[f"v_{c}"] = narrow(rows), narrow(v[rows])
            arrays[f"d_{c}"] = np.array(v.dtype.str)
        for k in ("offset", "tag", "unit"):
            arrays[f"d_{k}"] = np.array(getattr(self, k).dtype.str)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                np.savez(f, **arrays)
            os.replace(tmp, path)  # whole, or not at all
        except OSError:
            pass  # a cache that can't be written just isn't used

    # -- per-DIE columns
    def _col(self, name):
        """(values, present) for one attribute of every DIE."""
        if name not in self._cols and name in self._sparse:  # from the cache
            np = self._np
            rows, vals, dtype = self._sparse.pop(name)
            v, ok = np.zeros(self._n, dtype), np.zeros(self._n, bool)
            v[rows], ok[rows] = vals, True
            self._cols[name] = (v, ok)
        if name == "type" and name not in self._cols:
            # a reference within the unit, or (DW_FORM_ref_sig8) to a type unit's type
            v, ok = self._query(lambda d: [offsetof(d.body.type.value.die)])
            if any(self.root.type_units[:].signature(errors="ignore")):  # skipped without type units
                sig, sig_ok = self._query(lambda d: [offsetof(d.body.type.value.type_die)])
                v, ok = self._np.where(ok, v, sig), ok | sig_ok
            self._cols[name] = (v, ok)
        if name not in self._cols:
            path = {"name": lambda b: offsetof(b.name.value.s)}.get(name, lambda b: getattr(b, name).value.value)
            self._cols[name] = self._query(lambda d: [path(d.body)])
        return self._cols[name]

    def _get(self, name, k):
        v, ok = self._col(name)
        return int(v[k]) if ok[k] else None

    def name(self, k):
        off = self._get("name", k)
        if off is None:
            return None
        return self.data[off : self.data.index(b"\0", off)].decode()

    def _row(self, offset):
        """The DIE row at a file offset."""
        k = int(self._np.searchsorted(self.offset, offset))
        if k >= len(self.offset) or self.offset[k] != offset:
            raise KeyError(f"no DIE at file offset {offset:#x}")
        return k

    def children(self, k):
        u = int(self.unit[k])
        si, i = self._unit_of[u]
        offs = offsetof(self._sets[si][i].dies[k - int(self.unit_start[u])].children[:])()
        return [self._row(o) for o in offs]

    def find(self, name):
        """Row of the type called `name`: a struct, union or enum definition (not a
        declaration), a typedef or a base type; definitions first."""
        self._name_index()
        try:
            return self._names[name]
        except KeyError:
            raise KeyError(f"no type {name!r} in the DWARF") from None

    def _name_index(self):
        if self._names is None:
            np = self._np
            _, has_name = self._col("name")
            _, is_decl = self._col("declaration")
            want = np.flatnonzero(np.isin(self.tag, list(_NAMED)) & has_name)
            names = {}
            for k in want.tolist():
                n = self.name(k)
                prev = names.get(n)
                # prefer a definition over a declaration, and the first of each
                if prev is None or (is_decl[prev] and not is_decl[k]):
                    names[n] = k
            self._names = names

    # -- conversion
    def struct(self, name):
        """The schema for the type called `name` (see `find`)."""
        return self.schema(self.find(name))

    def schema(self, k):
        """The schema for the type DIE at row k (None for void)."""
        if k in self._schemas:
            return self._schemas[k]
        tag = int(self.tag[k])
        t = self._type_target(k)
        if tag in _QUALIFIERS:
            if (
                tag == _T["typedef"]
                and t is not None
                and t not in self._schemas
                and int(self.tag[t]) in (_T["struct"], _T["union"])
                and self.name(t) is None
            ):
                s = self._struct(t, int(self.tag[t]) == _T["union"], self.name(k))  # typedef struct {...} T
            else:
                s = self.schema(t) if t is not None else None
        elif tag == _T["enum"] and t is not None:
            s = self.schema(t)  # the underlying integer type, for its signedness
        elif tag in (_T["base"], _T["enum"]):
            s = self._int(self._get("byte_size", k), self._get("encoding", k))
        elif tag == _T["pointer"]:
            s = self._pointer(t)
        elif tag in (_T["struct"], _T["union"]):
            s = self._struct(k, tag == _T["union"])
        elif tag == _T["array"]:
            s = self._array(k, t)
        else:
            raise TypeError(f"DIE at file offset {int(self.offset[k]):#x}: no schema for tag {tag:#x}")
        self._schemas[k] = s
        return s

    def _type_target(self, k):
        off = self._get("type", k)
        return self._row(off) if off is not None else None

    @staticmethod
    def _int(size, encoding):
        if encoding == _ATE_FLOAT and size in (4, 8):
            return Float(size)
        if size in (1, 2, 4, 8) and encoding != _ATE_FLOAT:
            return Int(size, signed=encoding in _ATE_SIGNED)
        return Bytes(size or 0)  # long double, complex, _Float128 ...

    def _strip(self, k):
        """Row k through typedefs and qualifiers (None for void)."""
        while k is not None and int(self.tag[k]) in _QUALIFIERS:
            k = self._type_target(k)
        return k

    def _pointer(self, t):
        u = self._strip(t)
        if u is None or int(self.tag[u]) == _T["subroutine"]:
            return USize
        if int(self.tag[u]) == _T["base"] and self._get("byte_size", u) == 1 and "char" in (self.name(u) or ""):
            return Ptr(CString(self.STRING_MAX))
        return Ptr(self.schema(t))  # through the typedefs: one may name an anonymous struct

    def _array(self, k, t):
        elem = self.schema(t)
        dims = []
        for c in self.children(k):
            if int(self.tag[c]) != _T["subrange"]:
                continue
            n = self._get("count", c)
            if n is None:
                ub = self._get("upper_bound", c)
                n = None if ub is None or ub >= 2**63 else ub + 1
            dims.append(n)
        if not dims or None in dims:
            return None  # flexible: no length
        for n in reversed(dims):
            elem = Array(elem, count=n)
        return elem

    def _struct(self, k, union, hint=None):
        if self._get("declaration", k) is not None:  # opaque here: use the definition
            name = self.name(k)
            d = self.find(name) if name else k
            if d != k and self._get("declaration", d) is None:
                return self.schema(d)
        name = self.name(k) or hint or f"anon_{int(self.offset[k]) - self.info:x}"
        s = Struct(name, self._get("byte_size", k) or 0)
        self._schemas[k] = s  # before the members, which can point back at it
        over = self.overrides.get(name, {})

        def skip(member, why):
            self.skipped.setdefault(name, []).append((member, why))

        for c in self.children(k):
            if int(self.tag[c]) != _T["member"]:
                continue
            off = 0 if union else (self._get("data_member_location", c) or 0)
            mname = self.name(c)
            if mname in over:
                s.add(mname, (off, over[mname]))
                continue
            if self._get("bit_size", c) is not None:
                bits, bo = self._get("bit_size", c), self._get("data_bit_offset", c)
                old, unit = self._get("bit_offset", c), self._get("byte_size", c)
                if bo is None and old is not None and unit is not None:  # little-endian
                    bo = 8 * (off + unit) - old - bits
                why = self._bitfield(s, mname, bits, bo)
                if why:
                    skip(mname, why)
                continue
            mt = self.schema(self._type_target(c))
            if mt is None:
                t = self._strip(self._type_target(c))
                if t is not None and int(self.tag[t]) == _T["array"]:
                    skip(mname, "a flexible array member: give its length with overrides=")
                continue
            if mname is None and isinstance(mt, Struct):  # anonymous struct/union: flatten
                for fname, (foff, ft) in mt.layout().fields.items():
                    if not s.has_field(fname) and isinstance(foff, int):
                        s.add(fname, (off + foff, ft))
                continue
            if mname is not None:
                s.add(mname, (off, mt))
        for mname, mt in over.items():
            if not s.has_field(mname):
                s.add(mname, mt)
        return s

    @staticmethod
    def _bitfield(s, mname, bits, bit_offset):
        """Add bitfield mname to s as a named value; -> why not, or None."""
        if bit_offset is None:
            return "a bitfield with no bit offset"
        start, shift = divmod(bit_offset, 8)
        size = next((n for n in (1, 2, 4, 8) if 8 * n >= shift + bits), None)
        if size is None:
            return "a bitfield wider than 64 bits"
        raw = f"{mname}__bits"
        s.add(raw, (start, Int(size, big=False)))
        s.add(mname, (getattr(this, raw) >> shift) & ((1 << bits) - 1))
        return None
