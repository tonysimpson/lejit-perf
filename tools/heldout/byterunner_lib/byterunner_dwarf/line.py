"""Line tables (.debug_line): the opcodes decoded with byterunner, the state machine run in numpy.

    import byterunner_dwarf as dwarf

    lines = dwarf.lines(data)
    lines.address, lines.line, lines.file  # numpy arrays, one entry per row of every table
    lines.lookup(0x1234)  # ("/src/foo.c", 42), or None

The schema gives each opcode a kind (K_*) and two operands, `a` (an address or an address
advance) and `b` (a line advance, a file or a column). The state machine then comes down to
running sums and forward fills: the address is the last set_address plus the advances since,
the line is 1 plus the line advances since the sequence began, and so on.

Covers DWARF 2 to 5 (32-bit), with maximum_operations_per_instruction 1 (not VLIW).
"""

import functools

import numpy as np

import byterunner as br
from byterunner import (
    I8,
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
    Lookup,
    Pair,
    Ref,
    Seq,
    Struct,
    Switch,
    offsetof,
    sizeof,
    this,
)

from .info import NAME_MAX, sections

# what an opcode does to the state machine
K_NONE = 0  # nothing the table records (basic_block, prologue_end, isa, discriminator, ...)
K_ROW = 1  # advance by (a, b), then append a row: copy and the special opcodes
K_END = 2  # append a row that ends the sequence, then reset
K_ADDR = 3  # set the address to a
K_ADV = 4  # advance the address by a and the line by b
K_FILE = 5  # set the file to b
K_COL = 6  # set the column to b
K_STMT = 7  # negate is_stmt

DW_LNCT_path = 1
DW_LNCT_directory_index = 2


def _op_schema():
    h = this._._  # the unit, from an opcode's case
    min_inst = h.min_inst

    def case(name, k, a=None, b=None, **fields):
        a = Const(0) if a is None else a
        b = Const(0) if b is None else b
        if fields:
            return Struct(name, **fields, k=Const(k), a=a, b=b)
        return Struct(name, 0, k=Const(k), a=a, b=b)

    adj = this._.op - h.opcode_base
    lr = h.line_range
    special = case(
        "Special",
        K_ROW,
        a=(adj // lr) * min_inst,
        b=h.line_base + (adj - (adj // lr) * lr),
    )
    addr = Switch(
        this.len,
        {9: Struct("Addr8", v=U64), 5: Struct("Addr4", v=U32), 3: Struct("Addr2", v=U16)},
        default=Struct("AddrNone", 0, v=Const(0)),
    )
    ext = Struct(
        "Extended",
        sizeof(this.len) + this.len,
        len=ULEB128,
        sub=U8,
        addr=(sizeof(this.len) + 1, addr),  # set_address's operand, sized by the length
        k=(this.sub == 1) * K_END + (this.sub == 2) * K_ADDR,
        a=(this.sub == 2) * this.addr.v,
        b=Const(0),
    )
    cases = {
        0: ext,
        1: case("Copy", K_ROW),
        2: case("AdvancePc", K_ADV, a=this.n * min_inst, n=ULEB128),
        3: case("AdvanceLine", K_ADV, b=this.n, n=SLEB128),
        4: case("SetFile", K_FILE, b=this.n, n=ULEB128),
        5: case("SetColumn", K_COL, b=this.n, n=ULEB128),
        6: case("NegateStmt", K_STMT),
        7: case("SetBasicBlock", K_NONE),
        8: case("ConstAddPc", K_ADV, a=((255 - h.opcode_base) // lr) * min_inst),
        9: case("FixedAdvancePc", K_ADV, a=this.n, n=U16),
        10: case("SetPrologueEnd", K_NONE),
        11: case("SetEpilogueBegin", K_NONE),
        12: case("SetIsa", K_NONE, n=ULEB128),
        0x100: special,
    }
    # a standard opcode this reader doesn't know: the header says how many ULEB128 operands
    unknown = case("UnknownOp", K_NONE, n=Seq(ULEB128, count=h.lens[this._.op - 1]))
    op = this.op
    base = this._.opcode_base
    return Struct("LineOp", op=U8, body=Switch(op + (op >= base) * (0x100 - op), cases, default=unknown))


def _forms(strs, line_strs):
    Name = CString(NAME_MAX)

    def v(name, t):
        return Struct(name, value=t)

    unit = this._._._._  # from a form's struct: LineAttr, the entry, LineTables5, LineUnit
    offset = Switch(unit.is64, {0: v("LOffset4", U32), 1: v("LOffset8", U64)})

    def strp(name, section):  # an offset: 4 bytes, or 8 in 64-bit DWARF
        return Struct(name, o=offset, value=this.o.value, s=Ref(Name, at=section + this.value))

    return {
        0x08: Struct("LString", s=Name),  # string
        0x1F: strp("LLineStrp", line_strs),  # line_strp
        0x0E: strp("LStrp", strs),  # strp
        0x0F: v("LUdata", ULEB128),  # udata
        0x0B: v("LData1", U8),
        0x05: v("LData2", U16),
        0x06: v("LData4", U32),
        0x07: v("LData8", U64),
        0x1E: Struct("LData16", data=Bytes(16)),  # an MD5
        0x09: Struct("LBlock", n=ULEB128, data=Bytes(this.n)),
    }


def schema(secs):
    """The schema for .debug_line, for a file whose sections are `secs` (as from `sections`). The
    root has `units`, each with its header's fields (`version`, `min_inst`, `line_base`, ...),
    `tables` (the directories and files: `dirs` and `files` before DWARF 5, `dirs5` and
    `files5` in it) and `ops`, its opcodes (each with `op`, and `body.k`, `.a` and `.b`)."""
    return _schema(*secs[".debug_line"], secs.get(".debug_str", (0, 0))[0], secs.get(".debug_line_str", (0, 0))[0])


@functools.lru_cache(maxsize=16)  # so that its programs are compiled once per file layout
def _schema(line, line_size, strs, line_strs):
    forms = _forms(strs, line_strs)

    # DWARF 2 to 4: lists of directories and of files, each ended by an empty path
    Dir4 = Struct("LineDir", path=CString(NAME_MAX))
    File4 = Struct("LineFile", path=CString(NAME_MAX), dir=ULEB128, mtime=ULEB128, length=ULEB128)
    empty = sizeof(this.path) == 1  # just the NUL
    Tables4 = Struct(
        "LineTables4",
        dirs=Seq(Dir4, until=empty, inclusive=False),
        files=Seq(File4, until=empty, inclusive=False),
    )
    # DWARF 5: directories and files described by (content type, form) pairs
    Fmt = Struct("LineFormat", attr=ULEB128, form=ULEB128)
    Attr = Struct("LineAttr", spec=Pair(), value=Switch(this.spec.form, forms))

    def entry(name, fmts):
        return Struct(
            name,
            attrs=Each(fmts, Attr),
            path=Lookup(this.attrs, key=this.spec.attr, value=DW_LNCT_path),
            dir=Lookup(this.attrs, key=this.spec.attr, value=DW_LNCT_directory_index),
        )

    Tables5 = Struct(
        "LineTables5",
        dir_fmt_count=U8,
        dir_fmts=Seq(Fmt, count=this.dir_fmt_count),
        dir_count=ULEB128,
        dirs5=Seq(entry("LineDir5", this._.dir_fmts), count=this.dir_count),
        file_fmt_count=U8,
        file_fmts=Seq(Fmt, count=this.file_fmt_count),
        file_count=ULEB128,
        files5=Seq(entry("LineFile5", this._.file_fmts), count=this.file_count),
    )
    none = Struct("LineNone", 0)
    # 64-bit DWARF: a unit_length of 0xffffffff, then the length as a U64; offsets are 8 bytes
    length64 = Struct("LineLength64", length=U64)
    length32 = Struct("LineLength32", 0, length=this._.unit_length)
    header_length = Switch(this.is64, {0: Struct("LineHL4", value=U32), 1: Struct("LineHL8", value=U64)})
    Unit = Struct(
        "LineUnit",
        4 + sizeof(this.ext) + this.length,
        unit_length=U32,
        is64=this.unit_length == 0xFFFFFFFF,
        ext=Switch(this.is64, {1: length64}, default=length32),
        length=this.ext.length,
        version=U16,
        v5=Switch(this.version, {5: Struct("LineAddressSize", address_size=U8, seg_size=U8)}, default=none),
        hl=header_length,
        header_length=this.hl.value,
        min_inst=U8,
        v4=Switch(this.version >= 4, {1: Struct("LineMaxOps", max_ops=U8)}, default=none),
        default_is_stmt=U8,
        line_base=I8,
        line_range=U8,
        opcode_base=U8,
        lens=Array(U8, count=this.opcode_base - 1),  # the standard opcodes' operand counts
        tables=Switch(this.version, {5: Tables5}, default=Tables4),
        prog=offsetof(this) + 6 + sizeof(this.ext) + sizeof(this.v5) + sizeof(this.hl) + this.header_length,
        ops=Ref(Seq(_op_schema(), end=offsetof(this) + 4 + sizeof(this.ext) + this.length), at=this.prog, within=this),
        offset=offsetof(this) - line,  # in .debug_line, as DW_AT_stmt_list gives it
    )
    return Struct("DebugLine", 0, units=Ref(Seq(Unit, end=line + line_size), at=line))


class Lines:
    """Every row of every line table in a file, as numpy arrays (one entry per row):
    `address`, `file` (the table's file number, as DWARF has it), `line`, `column`, `is_stmt`,
    `end_sequence` and `unit` (an index into `units`). `units` has each table's offset in
    .debug_line and `files[unit]` its files, by file number (None where a number has none)."""

    def __init__(self, data, secs=None):
        secs = sections(data) if secs is None else secs
        if ".debug_line" not in secs:  # no line tables: no rows
            secs = {".debug_line": (0, 0)}
        root = br.Parser(schema(secs), data).root
        units = root.units[:]
        self.units = np.asarray(units.offset(np.ndarray), dtype=np.uint64)
        default_is_stmt = units.default_is_stmt(np.ndarray).astype(bool)
        self.files = self._files(units)

        ops = units.ops[:]
        r = br.rows(ops.body.k, ops.body.a, ops.body.b, names=["k", "a", "b"], as_=np.ndarray, errors="ignore")
        failed = np.unique(r["i0"][r["status"] != 0])
        self.failed = self.units[failed]  # tables that couldn't be read (by offset), and so left out
        unit, k, a, b = r["i0"], r["k"], r["a"], r["b"]
        if len(failed) or (r["level"] != 0).any():
            keep = (r["level"] == 0) & ~np.isin(unit, failed)
            unit, k, a, b = unit[keep], k[keep], a[keep], b[keep]
        self._run(unit, k, a, b, default_is_stmt)
        self._index = None

    @staticmethod
    def _files(units):
        """Each unit's files, by file number: a path, joined to its directory unless absolute."""
        t = units.tables
        q = dict(errors="ignore")  # a unit of the other kind gives None
        f5 = t.files5[:]
        d5 = t.dirs5[:]
        tables5 = zip(d5.path.value.s(str, **q), f5.path.value.s(str, **q), f5.dir.value.value(**q), strict=True)
        # before DWARF 5, numbers start at 1, and directory 0 is the unit's (in its DIE)
        tables4 = zip(t.dirs[:].path(str, **q), t.files[:].path(str, **q), t.files[:].dir(**q), strict=True)
        out = []
        for (dirs5, paths5, dirnos5), (dirs4, paths4, dirnos4) in zip(tables5, tables4, strict=True):
            if paths5 is not None:
                dirs, paths, dirnos, first = dirs5 or [], paths5, dirnos5, 0
            elif paths4 is not None:
                dirs, paths, dirnos, first = [None] + (dirs4 or []), paths4, dirnos4, 1
            else:
                out.append([])
                continue
            files = [None] * first
            for p, d in zip(paths, dirnos or [None] * len(paths), strict=True):
                if p is None or p.startswith("/") or d is None or not (0 <= d < len(dirs)) or dirs[d] is None:
                    files.append(p)
                else:
                    files.append(f"{dirs[d]}/{p}")
            out.append(files)
        return out

    def _run(self, unit, k, a, b, default_is_stmt):
        n = len(k)
        idx = np.arange(n, dtype=np.int32)
        start = np.ones(n, bool)  # the first opcode of a sequence
        start[1:] = (unit[1:] != unit[:-1]) | (k[:-1] == K_END)
        rows = np.flatnonzero((k == K_ROW) | (k == K_END))

        def last(anchor):
            # at each row, the index of the last anchor at or before it
            return np.maximum.accumulate(np.where(anchor, idx, 0))[rows]

        since_start = last(start)
        moves = (k == K_ROW) | (k == K_ADV)

        # the address: the last set_address (or 0 at a sequence's start) plus the advances since
        da = np.where(moves, a, 0).astype(np.uint64)
        A = np.cumsum(da, dtype=np.uint64)
        set_addr = k == K_ADDR
        base = np.where(set_addr, a - A, np.uint64(0) - (A - da))
        self.address = base[last(set_addr | start)] + A[rows]

        # the line: 1 plus the advances since the sequence's start
        dl = np.where(moves, b.view(np.int64), 0)
        L = np.cumsum(dl)
        self.line = ((1 - (L - dl))[since_start] + L[rows]).astype(np.uint32)

        set_file, set_col = k == K_FILE, k == K_COL
        self.file = np.where(set_file, b, 1)[last(set_file | start)].astype(np.uint32)
        self.column = np.where(set_col, b, 0)[last(set_col | start)].astype(np.uint32)

        neg = (k == K_STMT).astype(np.int32)
        S = np.cumsum(neg, dtype=np.int32)
        flips = S[rows] - (S - neg)[since_start]
        self.unit = unit[rows].astype(np.uint32)
        self.is_stmt = default_is_stmt[self.unit] ^ (flips & 1).astype(bool)
        self.end_sequence = k[rows] == K_END

    def __len__(self):
        return len(self.address)

    def lookup(self, address):
        """(path, line) for the row covering `address`, as addr2line finds it, or None."""
        if self._index is None:
            # a row covers up to the next row of its sequence, so one followed by a row at the same
            # address covers nothing; then by address, and where one sequence ends and another
            # starts, the start wins
            empty = np.zeros(len(self), bool)
            empty[:-1] = ~self.end_sequence[:-1] & (self.address[1:] == self.address[:-1])
            rows = np.flatnonzero(~empty)
            order = rows[np.lexsort((~self.end_sequence[rows], self.address[rows]))]
            self._index = order, self.address[order]
        order, addrs = self._index
        j = np.searchsorted(addrs, np.uint64(address), side="right") - 1
        if j < 0:
            return None
        i = order[j]
        if self.end_sequence[i]:
            return None
        files = self.files[self.unit[i]]
        f = int(self.file[i])
        return (files[f] if f < len(files) else None), int(self.line[i])


def lines(data, secs=None):
    """The line tables of an ELF file's DWARF, as a `Lines`."""
    return Lines(data, secs)
