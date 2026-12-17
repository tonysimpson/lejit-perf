"""brvm bytecode: an assembler with labels, and a disassembler. The ops and their operand kinds
come from byterunner/vm/brvm_ops.h, the one definition of the instruction set."""

import os
import re
import struct

_HERE = os.path.dirname(__file__)
MAGIC, VERSION = 0x4D565242, 1
FL_BIG, FL_SIGNED, FL_K = 0x10, 0x20, 0x80


def _ops():
    with open(os.path.join(_HERE, "vm", "brvm_ops.h")) as f:
        text = f.read()
    rows = re.findall(r"X\((\w+), (\w+), (\w+), (\w+), (\w+), (\w+)\)", text)
    return {name: (i, kinds) for i, (name, *kinds) in enumerate(rows)}


OPS = _ops()  # name -> (number, (x, a, b, c, flags))
NAMES = {n: name for name, (n, _) in OPS.items()}
_INSN = struct.Struct("<BBHIII")


class Label:
    __slots__ = ("name", "pos")

    def __init__(self, name):
        self.name, self.pos = name, None

    def __repr__(self):
        return f"<{self.name}@{self.pos}>"


class Asm:
    """Instructions in segments (main code, then out-of-line stubs), with labels."""

    def __init__(self):
        self.segments = [[]]
        self.cur = self.segments[0]
        self.last_place = None  # where the last label went: (segment, index)
        self.origin = None  # what emit() notes each instruction came from (for explain)
        self.notes = {}  # id(instruction) -> src
        self.origins = []  # after link: each final instruction's origin

    def segment(self):
        s = []
        self.segments.append(s)
        return s

    def label(self, name="L"):
        return Label(name)

    def place(self, lab):
        assert lab.pos is None, f"label {lab.name} placed twice"
        lab.pos = self.last_place = (id(self.cur), len(self.cur))

    def emit(self, op, x=0, a=0, b=0, c=0, fl=0):
        ins = [OPS[op][0], fl, x, a, b, c]
        self.notes[id(ins)] = self.origin
        self.cur.append(ins)

    def __len__(self):
        return sum(len(s) for s in self.segments)

    def link(self, nregs, scratch):
        start, n = {}, 0
        for s in self.segments:
            start[id(s)] = n
            n += len(s)
        code, src = [], {}
        for s in self.segments:
            for ins in s:
                op, fl, x, a, b, c = ins
                if isinstance(c, Label):
                    assert c.pos is not None, f"label {c.name} never placed"
                    seg, i = c.pos
                    c = start[seg] + i
                code.append([op, fl, x, a, b, c])
                src[id(code[-1])] = self.notes.get(id(ins))
        code = tidy(code)  # (keeps the instructions it keeps, so their notes follow them)
        self.origins = [src.get(id(ins)) for ins in code]
        out = [struct.pack("<IHHII", MAGIC, VERSION, 0, nregs, scratch)]
        for op, fl, x, a, b, c in code:
            out.append(_INSN.pack(op, fl, x, a & 0xFFFFFFFF, b & 0xFFFFFFFF, c & 0xFFFFFFFF))
        return b"".join(out)


_JA, _HALT, _SWITCH, _CASE = (OPS[k][0] for k in ("JA", "HALT", "SWITCH", "CASE"))
_JUMPS = {n for n, kinds in OPS.values() if kinds[3] == "T"}  # c is a target


def _successors(code, pc):
    op, _, _, _, b, c = code[pc]
    if op in (_HALT, _CASE):
        return ()
    if op == _JA:
        return (c,)
    if op == _SWITCH:
        return (c, *(code[pc + i][5] for i in range(1, b + 1)))
    return (pc + 1, c) if op in _JUMPS else (pc + 1,)


# ops whose only effect is writing x: they can go if nothing reads it
_PURE = {
    OPS[k][0] for k in ("MOV", "MOVK", "ADD", "SUB", "MUL", "DIV", "AND", "OR", "XOR", "LSH", "RSH", "ARSH", "CTX")
}
_PURE |= {OPS["SET" + k][0] for k in ("EQ", "NE", "LT", "LE", "GT", "GE")}
_KINDS = {n: kinds for n, kinds in OPS.values()}


def _reads(ins):
    """The registers ins reads. x counts as read for any op that isn't pure (a store's source,
    STRCPY's limit): only pure ops are ever dropped, so erring this way is safe."""
    op, fl, x, a, b, _ = ins
    kinds = _KINDS[op]
    out = [] if op in _PURE or kinds[0] != "R" else [x]
    if kinds[1] == "R":
        out.append(a)
    if kinds[2] == "R" or (kinds[2] == "RK" and not fl & FL_K):
        out.append(b)
    return out


def tidy(code):
    """Until nothing changes: jumps to jumps go straight to the end of the chain; jumps to the
    next instruction, code nothing reaches, and pure ops whose result nothing reads, go.
    Targets are instruction numbers."""
    while True:
        n = len(code)
        code = _tidy(code)
        if len(code) == n:
            return code


def _tidy(code):
    # a register is needed if something other than a pure op writing a register nobody needs
    # reads it: grow the set from the impure readers until it settles
    writes = {}
    for ins in code:
        if ins[0] in _PURE:
            writes.setdefault(ins[2], []).append(ins)
    needed, todo = set(), [r for ins in code if ins[0] not in _PURE for r in _reads(ins)]
    while todo:
        r = todo.pop()
        if r not in needed:
            needed.add(r)
            todo.extend(q for ins in writes.get(r, ()) for q in _reads(ins))

    def final(t):
        seen = set()
        while code[t][0] == _JA and t not in seen:
            seen.add(t)
            t = code[t][5]
        return t

    for ins in code:
        if ins[0] in _JUMPS:
            ins[5] = final(ins[5])
    live, todo = set(), [0]
    while todo:
        pc = todo.pop()
        if pc in live:
            continue
        live.add(pc)
        todo.extend(_successors(code, pc))
        if code[pc][0] == _SWITCH:
            live.update(range(pc + 1, pc + 1 + code[pc][4]))  # its table
    keep = [
        pc in live
        and not (code[pc][0] == _JA and code[pc][5] == pc + 1)
        and not (code[pc][0] in _PURE and code[pc][2] not in needed)
        for pc in range(len(code))
    ]
    new, n = [], 0  # each instruction's new number: a dropped one's is its successor's
    for k in keep:
        new.append(n)
        n += k
    new.append(n)
    out = []
    for pc, ins in enumerate(code):
        if keep[pc]:
            if ins[0] in _JUMPS:
                ins[5] = new[ins[5]]
            out.append(ins)
    return out


def imm32(v):
    """v as a sign-extended 32-bit immediate, or None if it doesn't fit."""
    v &= 2**64 - 1
    if v < 2**31:
        return v
    if v >= 2**64 - 2**31:
        return v - 2**64
    return None


def disasm(code):
    magic, version, _, nregs, scratch = struct.unpack_from("<IHHII", code)
    lines = [f"; brvm v{version}, {nregs} registers, {scratch} bytes of scratch"]
    for pc in range((len(code) - 16) // 16):
        op, fl, x, a, b, c = _INSN.unpack_from(code, 16 + 16 * pc)
        name = NAMES.get(op, f"op{op}")
        kinds = OPS[name][1] if name in OPS else ("K",) * 5
        parts = []
        for kind, v, field in zip(kinds[:4], (x, a, b, c), "xabc", strict=True):
            if kind == "N":
                continue
            if kind == "R" or (kind == "RK" and not fl & FL_K):
                parts.append(f"r{v}")
            elif kind == "T":
                parts.append(f"@{v}")
            elif kind in ("S", "W"):
                parts.append(f"ctx[{v}]")
            else:
                parts.append(str(v - 2**32 if field == "b" and v >= 2**31 else v))
        suffix = ""
        if kinds[4] in ("W", "WB"):
            suffix = f".{fl & 0xF}" + ("be" if fl & FL_BIG else "")
        elif fl & FL_SIGNED:
            suffix = ".s"
        if name == "HALT" and b >> 8 and b < 2**31:  # code | site << 8 (see vmgen.fail)
            parts = [f"{b & 0xFF} (site {b >> 8})"]
        lines.append(f"{pc:5}: {name.lower()}{suffix} {', '.join(parts)}")
    return "\n".join(lines)
