"""IR -> brvm bytecode (see byterunner/vm/brvm_ops.h).

Each IR value has a register of its own: no allocation, no spills. Registers 0-4 are fixed:
Z (always 0, never written) and the temporaries T0-T3, used only within one instruction's code.

Regions are addressed by offset from 0: the output (rows), scratch (Lookup tables) and the data
(file mode) or target (live mode). The VM checks every access, so the loads here carry no bounds
checks of their own: a fallible op names where to go when it fails.
"""

from . import abi, ir
from .vmasm import FL_BIG, FL_K, FL_SIGNED, NAMES, Asm, imm32

Z, T0, T1, T2, T3 = range(5)
MASK = 2**64 - 1
ALU = {"add": "ADD", "sub": "SUB", "mul": "MUL", "div": "DIV", "and": "AND", "or": "OR", "xor": "XOR"}
ALU |= {"lsh": "LSH", "rsh": "RSH"}
COMMUTES = {"add", "mul", "and", "or", "xor"}
CMP = {"eq": "EQ", "ne": "NE", "lt": "LT", "le": "LE", "gt": "GT", "ge": "GE"}
SWAPPED = {"eq": "eq", "ne": "ne", "lt": "gt", "le": "ge", "gt": "lt", "ge": "le"}
NEGATED = {"EQ": "NE", "NE": "EQ", "LT": "GE", "GE": "LT", "LE": "GT", "GT": "LE"}


class VMGen:
    def __init__(self, q, mode):
        if mode not in ("file", "live"):
            raise ValueError("mode must be 'file' or 'live'")
        self.q, self.mode = q, mode
        self.asm = Asm()
        self.stubs = self.asm.segment()
        self.regs = {}
        self.nregs = 5
        self.bools = set()  # values known to be 0 or 1: comparisons' results
        self.fail_labels = {}
        self.pending_stubs = []
        self.ctx = [("top",)]
        self.cap_label = self.budget_label = None
        # whole-query failures each have their own stub, which halts with code | site << 8:
        # where[site] is (the failing instruction's path steps (lower.py's .origin) or None, whether
        # the stub writes the failed read's address to CTX_ADDR)
        self.where = [(None, False)]
        self.cur_ins = None

    # ---- registers and operands ----------------------------------------------------------------
    def r(self, v):
        """The register of VReg v."""
        n = self.regs.get(v)
        if n is None:
            n = self.regs[v] = self.nregs
            self.nregs += 1
            if n > 0xFFFF:
                raise ValueError("query needs more than 65,536 registers")
        return n

    def e(self, op, **kw):
        self.asm.emit(op, **kw)

    def const(self, t, v):
        """Register t = int v."""
        k = imm32(v)
        if k is not None:
            self.e("MOV", x=t, b=k, fl=FL_K)
        else:
            v &= MASK
            self.e("MOVK", x=t, a=v & 0xFFFFFFFF, b=v >> 32)

    def reg(self, v, scratch):
        """A register holding operand v (an int goes into `scratch`)."""
        if isinstance(v, int):
            self.const(scratch, v)
            return scratch
        return self.r(v)

    def rk(self, v, scratch):
        """Operand v for a b slot: (b, flags) -- an immediate if it fits, else a register."""
        if isinstance(v, int):
            k = imm32(v)
            if k is not None:
                return k, FL_K
        return self.reg(v, scratch), 0

    def _move(self, dst, src):
        """VReg dst = operand src."""
        b, fl = self.rk(src, T1)
        if not (fl == 0 and b == self.r(dst)):
            self.e("MOV", x=self.r(dst), b=b, fl=fl)

    def _inc(self, v, k=1):
        self.e("ADD", x=self.r(v), a=self.r(v), b=k, fl=FL_K)

    def jump_if(self, op, x, y, lab):
        """Jump to lab if `x op y` (unsigned)."""
        if isinstance(x, int) and isinstance(y, int):
            from .lower import fold

            if fold(op, x, y):
                self.e("JA", c=lab)
            return
        if isinstance(x, int):
            x, y, op = y, x, SWAPPED[op]
        if op in ("ne", "eq") and y == 0 and self._branch_on_set(x, op == "eq", lab):
            return
        b, fl = self.rk(y, T1)
        self.e("J" + CMP[op], a=self.r(x), b=b, c=lab, fl=fl)

    def _branch_on_set(self, v, negate, lab):
        """A jump on whether v, a comparison just computed, holds: the comparison's own jump
        instead (the SET goes too if nothing else reads it). -> whether it did."""
        cur = self.asm.cur
        if not cur or v not in self.regs or self.asm.last_place == (id(cur), len(cur)):
            return False  # nothing before, or something jumps in between
        op, fl, x, a, b, _ = cur[-1]
        name = NAMES[op]
        if not name.startswith("SET") or x != self.regs[v] or x in (a, b if not fl & FL_K else -1):
            return False
        cc = name[3:]
        self.e("J" + (NEGATED[cc] if negate else cc), a=a, b=b, c=lab, fl=fl)
        return True

    def _addr_disp(self, ins):
        """(register, displacement) for ins.base + ins.disp, the displacement an imm32."""
        if ins.base is not None and imm32(ins.disp) is not None:
            return self.r(ins.base), imm32(ins.disp)
        return self._addr(ins), 0

    def _addr(self, ins, t=T0):
        """A register holding ins.base + ins.disp."""
        if ins.base is None:
            self.const(t, ins.disp)
            return t
        if not ins.disp:
            return self.r(ins.base)
        b, fl = self.rk(ins.disp, T1)
        self.e("ADD", x=t, a=self.r(ins.base), b=b, fl=fl)
        return t

    # ---- failure -------------------------------------------------------------------------------
    def fail(self, code, ins=None):
        """Label to go to when `ins` fails with `code` in the current context."""
        a = self.asm
        if ins is not None and getattr(ins, "flag", None) is not None:
            lab, cont = a.label("flagfail"), a.label("cont")
            ins._cont = cont
            self.pending_stubs.append(("flag", lab, code, ins.flag, ins.dst, cont))
            return lab
        top = self.ctx[-1]
        if top[0] == "top":  # a stub of its own, saying where (and for a read, at what address)
            at = ins if ins is not None else self.cur_ins
            lab = a.label(f"fail{code}")
            site = len(self.where)
            read = at if code == abi.E_FAULT and hasattr(at, "base") and hasattr(at, "disp") else None
            self.where.append((getattr(at, "origin", None), read is not None))
            self.pending_stubs.append(("top", lab, code | (site << 8 if site < 1 << 23 else 0), read))
            return lab
        key = (id(top), code)
        if key not in self.fail_labels:
            lab = a.label(f"fail{code}")
            self.fail_labels[key] = lab
            kind = {"loop": "row", "adv": "adv", "outer": "outer", "outeradv": "outer", "goto": "goto"}[top[0]]
            self.pending_stubs.append((kind, lab, code, top))
        return self.fail_labels[key]

    def done_ins(self, ins):
        cont = getattr(ins, "_cont", None)
        if cont is not None:
            self.asm.place(cont)

    def _emit_stubs(self):
        a = self.asm
        a.cur = self.stubs
        row = self.r(self.q._row)
        for st in self.pending_stubs:
            a.place(st[1])
            kind = st[0]
            self.asm.origin = self.where[st[2] >> 8][0] if kind == "top" else None
            if kind == "top":
                if st[3] is not None:  # the read's address: its registers are as they were
                    self.e("CTXW", a=abi.CTX_ADDR, b=self._addr(st[3], T0))
                self.e("HALT", b=st[2])
            elif kind == "row":
                _, _, code, (_, loop, nxt) = st
                self.e("STOK", a=row, b=0, c=code, fl=1)
                self.e("JA", c=nxt)
            elif kind == "adv":  # until/size failed: fail the row unless it already has, end
                _, _, code, (_, loop, last) = st
                self.e("LDO", x=T1, a=row, b=0, fl=1)
                self.e("JNE", a=T1, b=0, c=last, fl=FL_K)
                self.e("STOK", a=row, b=0, c=code, fl=1)
                self.e("JA", c=last)
            elif kind == "goto":  # inside a Find: any failure goes to one place
                self.e("JA", c=st[3][2])
            elif kind == "outer":  # an outer element failed: one row for it, then go on
                _, _, code, (_, loop, target) = st
                self._marker_row(code, loop)
                self.e("JA", c=target)
            elif kind == "seqcap":  # the total isn't known: ask for more than the capacity
                self.e("CTX", x=T0, a=abi.CTX_CAP)
                self.e("ADD", x=T0, a=T0, b=1, fl=FL_K)
                self.e("CTXW", a=abi.CTX_NROWS, b=T0)
                self.e("HALT", b=abi.E_CAPACITY)
            else:  # flag: record the first failure, zero the result, carry on
                _, _, code, flag, dst, cont = st
                skip = a.label("flagset")
                self.e("JNE", a=self.r(flag), b=0, c=skip, fl=FL_K)
                self.e("MOV", x=self.r(flag), b=code, fl=FL_K)
                a.place(skip)
                if dst is not None:
                    self.e("MOV", x=self.r(dst), b=0, fl=FL_K)
                self.e("JA", c=cont)

    # ---- emission ------------------------------------------------------------------------------
    def generate(self):
        q = self.q
        self._prepare(q.body)
        self.sites = 0
        self._number_sites(q.body)
        q._row = ir.VReg("row")
        row = self.r(q._row)
        self.outer = []
        if q.scalar:
            self.e("MOV", x=T0, b=1, fl=FL_K)
            self.e("CTXW", a=abi.CTX_NROWS, b=T0)
            self.e("CTX", x=T0, a=abi.CTX_CAP)
            self.e("JEQ", a=T0, b=0, c=self.fail(abi.E_CAPACITY), fl=FL_K)
            self.e("MOV", x=row, b=0, fl=FL_K)
            self.e("STOK", a=row, b=0, c=0, fl=1)
        else:  # one output cursor (an offset into the output) for the whole query
            q._row_end = ir.VReg("row_end")
            self.e("MOV", x=row, b=0, fl=FL_K)
            self.e("CTX", x=T0, a=abi.CTX_CAP)
            self.e("MUL", x=self.r(q._row_end), a=T0, b=q.rowsize, fl=FL_K)
        for s in range(self.sites):  # Lookup tables are rebuilt in each run
            self.e("STSK", a=Z, b=s * abi.LOOKUP_SITE, c=0, fl=8)
        self.block(q.body)
        if not q.scalar:  # rows produced
            self.e("DIV", x=T0, a=row, b=q.rowsize, fl=FL_K)
            self.e("CTXW", a=abi.CTX_NROWS, b=T0)
        self.e("HALT")
        self._emit_stubs()
        self.code = self.asm.link(self.nregs, self.sites * abi.LOOKUP_SITE)
        return self.code

    def _prepare(self, body):
        """Each loop's own values: element count, matches, the row where an outer element began."""
        for ins in body:
            if isinstance(ins, ir.BLOCKED):
                ins._k, ins._start = ir.VReg("k"), ir.VReg("start")
                outer_filtered = isinstance(ins, (ir.Loop, ir.SeqLoop)) and ins.filtered and not ins.rows
                kept = isinstance(ins, ir.SeqWalk) and (ins.keep is not None or ins.ndst is not None)
                ins._m = ir.VReg("m") if outer_filtered or kept else None
                ranged = isinstance(ins, (ir.Loop, ir.SeqLoop)) and (ins.lo != 0 or ins.hi is not None)
                ins._r = ir.VReg("r") if ranged else None  # a range's position (ir.RANGES)
                ins._lo_done = False
                for b in ins.blocks():
                    self._prepare(b)

    def block(self, body):
        skip = False
        zero = {}  # in this straight-line block: dst -> x, for dst = (x == 0)
        for i, ins in enumerate(body):
            if skip:
                skip = False
                continue
            nxt = body[i + 1] if i + 1 < len(body) else None
            if isinstance(ins, ir.LebSize) and self._leb_pair(ins, nxt):
                skip = True
                continue
            if isinstance(ins, ir.Bin) and ins.op == "and" and ins.a in zero and ins.b in zero:
                # (x == 0) & (y == 0) is (x | y) == 0: the two comparisons may go (if unused)
                self.e("OR", x=T0, a=self.r(zero[ins.a]), b=self.r(zero[ins.b]))
                self.e("SETEQ", x=self.r(ins.dst), a=T0, b=0, fl=FL_K)
                self.bools.add(ins.dst)
                continue
            if isinstance(ins, ir.Bin) and ins.op == "eq" and isinstance(ins.a, ir.VReg) and ins.b == 0:
                zero[ins.dst] = ins.a
            outer, self.cur_ins = self.cur_ins, ins
            outer_origin, self.asm.origin = self.asm.origin, getattr(ins, "origin", None)
            getattr(self, "emit_" + type(ins).__name__)(ins)
            self.cur_ins, self.asm.origin = outer, outer_origin

    def _leb_pair(self, size, value):
        """A LebSize then a LebValue of the same LEB128 as one LEB, decoding it once: the two
        values get adjacent registers. -> whether it did."""
        if not (
            isinstance(value, ir.LebValue)
            and (value.base, value.disp) == (size.base, size.disp)
            and size.dst not in self.regs
            and value.dst not in self.regs
        ):
            return False
        lab = self.fail(abi.E_FAULT, size)
        addr, disp = self._addr_disp(size)
        x = self.r(size.dst)
        self.regs[value.dst] = self.nregs  # x + 1: r() just took x from the top
        self.nregs += 1
        if x + 1 > 0xFFFF:
            raise ValueError("query needs more than 65,536 registers")
        self.e("LEB", x=x, a=addr, b=disp, c=lab, fl=FL_SIGNED if value.signed else 0)
        self.done_ins(size)
        return True

    def emit_Param(self, ins):
        self.e("CTX", x=self.r(ins.dst), a=abi.CTX_PARAMS + ins.index)

    def emit_Ctx(self, ins):
        self.e("CTX", x=self.r(ins.dst), a=ins.slot)

    def emit_InitFlag(self, ins):
        self.e("MOV", x=self.r(ins.dst), b=0, fl=FL_K)

    def emit_Bin(self, ins):
        x, y, op = ins.a, ins.b, ins.op
        if isinstance(x, int) and isinstance(y, int):
            from .lower import fold

            self.const(self.r(ins.dst), fold(op, x, y))
            return
        if op in CMP:
            if isinstance(x, int):
                x, y, op = y, x, SWAPPED[op]
            b, fl = self.rk(y, T1)
            self.e("SET" + CMP[op], x=self.r(ins.dst), a=self.r(x), b=b, fl=fl)
            self.bools.add(ins.dst)
            return
        if isinstance(x, int) and op in COMMUTES:
            x, y = y, x  # the constant as the immediate
        a = self.reg(x, T0)
        b, fl = self.rk(y, T1)
        self.e(ALU[op], x=self.r(ins.dst), a=a, b=b, fl=fl)

    def emit_Check(self, ins):
        self.jump_if("ge", ins.a, ins.b, self.fail(ins.code, ins))
        self.done_ins(ins)

    def emit_CheckFlag(self, ins):
        """Fail here, in the current context, with the code a flag recorded (if any)."""
        ok = self.asm.label("flagok")
        f = self.r(ins.flag)
        self.e("JEQ", a=f, b=0, c=ok, fl=FL_K)
        for code in (abi.E_FAULT, abi.E_CASE, abi.E_INDEX, abi.E_SIZE):
            self.e("JEQ", a=f, b=code, c=self.fail(code), fl=FL_K)
        self.e("JA", c=self.fail(abi.E_KEY))
        self.asm.place(ok)

    def emit_Filter(self, ins):
        """Drop the element (where) unless cond: to the innermost loop's discard label."""
        lp = next(c[1] for c in reversed(self.ctx) if c[0] in ("loop", "outer"))
        self.jump_if("eq", ins.cond, 0, lp._discard)
        self._range_lo(lp)

    # ---- ranges (ir.RANGES) ----------------------------------------------------------------------
    def _range_start(self, ins, done):
        """At the head of a ranged loop: zero the position, then (per element) end at hi."""
        if ins._r is not None:
            ins._skipr = self.asm.label("beforerange")

    def _range_hi(self, ins, done):
        if ins._r is not None and ins.hi is not None:
            self.jump_if("ge", ins._r, ins.hi, done)

    def _range_lo(self, lp):
        """Drop a kept element before lo (after the Filter, or first thing in the body)."""
        if lp._r is not None and lp.lo != 0 and not lp._lo_done:
            lp._lo_done = True
            self.jump_if("lt", lp._r, lp.lo, lp._skipr)

    def _range_body(self, ins):
        if not any(isinstance(b, ir.Filter) for b in ins.body):
            self._range_lo(ins)

    def _range_tail(self, ins):
        """A dropped element before lo: it has a position, then goes as a Filter's would."""
        if ins._r is not None and ins.lo != 0:
            self.asm.place(ins._skipr)
            self._inc(ins._r)
            self.e("JA", c=ins._discard)

    def emit_Load(self, ins):
        lab = self.fail(abi.E_FAULT, ins)
        addr, disp = self._addr_disp(ins)
        fl = ins.width | (FL_BIG if ins.big else 0)
        self.e("LD", x=self.r(ins.dst), a=addr, b=disp, c=lab, fl=fl)
        self.done_ins(ins)

    def emit_StoreInt(self, ins):
        src = self.reg(ins.src, T0)
        self.e("STO", x=src, a=self.r(self.q._row), b=ins.off, fl=ins.width)

    def _row_off(self, t, off):
        self.e("ADD", x=t, a=self.r(self.q._row), b=off, fl=FL_K)
        return t

    def emit_StoreCStr(self, ins):
        lab = self.fail(abi.E_FAULT, ins)
        src = self._addr(ins, T0)
        self.const(T2, ins.maxlen)
        self.e("STRCPY", x=T2, a=src, b=self._row_off(T3, ins.off), c=lab)

    def emit_StoreBytes(self, ins):
        lab = self.fail(abi.E_FAULT, ins)
        src = self._addr(ins, T0)
        self.const(T2, ins.n)
        self.e("MEMCPY", x=T2, a=src, b=self._row_off(T3, ins.off), c=lab)

    def emit_StrSize(self, ins):
        lab = self.fail(abi.E_FAULT, ins)
        self.e("STRSIZE", x=self.r(ins.dst), a=self._addr(ins), b=ins.maxlen, c=lab)
        self.done_ins(ins)

    def emit_LebSize(self, ins):
        lab = self.fail(abi.E_FAULT, ins)
        addr, disp = self._addr_disp(ins)
        self.e("LEBSIZE", x=self.r(ins.dst), a=addr, b=disp, c=lab)
        self.done_ins(ins)

    def emit_LebValue(self, ins):
        addr, disp = self._addr_disp(ins)
        self.e("LEBVAL", x=self.r(ins.dst), a=addr, b=disp, fl=FL_SIGNED if ins.signed else 0)

    def _share(self, ins, blk, val):
        """A case's value, if its block defines it, takes the Select's register: only one case
        runs, and nothing outside the block can see the value, so the move goes."""
        if isinstance(val, ir.VReg) and val not in self.regs and any(val in ir._all_defs(b) for b in blk):
            self.regs[val] = self.r(ins.dst)

    def emit_Select(self, ins):
        keys = [k for key, _, _ in ins.cases for k in (key if isinstance(key, tuple) else (key,))]
        if len(keys) >= 3 and not isinstance(ins.on, int):
            self._switch(ins)
            return
        a = self.asm
        done = a.label("seldone")
        # what the value can still be, when it's a comparison's 0 or 1: the case that covers the
        # rest needs no test, and nothing can fall through to a missing default
        left = {0, 1} if ins.on in self.bools else None
        for key, blk, val in ins.cases:
            nxt = a.label("case")
            ks = set(key) if isinstance(key, tuple) else {key}
            if left is not None and left <= ks:
                left = set()
                self._share(ins, blk, val)
                self.block(blk)
                self._move(ins.dst, val)
                break
            if left is not None:
                left -= ks
            if isinstance(key, tuple):  # keys sharing a block
                body = a.label("keys")
                for k in key[:-1]:
                    self.jump_if("eq", ins.on, k, body)
                self.jump_if("ne", ins.on, key[-1], nxt)
                a.place(body)
            else:
                self.jump_if("ne", ins.on, key, nxt)
            self._share(ins, blk, val)
            self.block(blk)
            self._move(ins.dst, val)
            self.e("JA", c=done)
            a.place(nxt)
        else:
            if ins.default:
                self._share(ins, *ins.default)
                self.block(ins.default[0])
                self._move(ins.dst, ins.default[1])
            else:
                self.e("JA", c=self.fail(ins.code, ins))
        a.place(done)
        self.done_ins(ins)

    def _switch(self, ins):
        """A Select as one SWITCH: its table of (key, case) follows it, searched by the VM."""
        a = self.asm
        done, default = a.label("seldone"), a.label("default")
        labels = [a.label("case") for _ in ins.cases]
        table = {}
        for (key, _, _), lab in zip(ins.cases, labels, strict=True):
            for k in key if isinstance(key, tuple) else (key,):
                table.setdefault(k & MASK, lab)  # the first case with a key wins, as in a chain
        self.e("SWITCH", a=self.r(ins.on), b=len(table), c=default)
        for k in sorted(table):
            self.e("CASE", a=k & 0xFFFFFFFF, b=k >> 32, c=table[k])
        for (_, blk, val), lab in zip(ins.cases, labels, strict=True):
            a.place(lab)
            self._share(ins, blk, val)
            self.block(blk)
            self._move(ins.dst, val)
            self.e("JA", c=done)
        a.place(default)
        if ins.default:
            self._share(ins, *ins.default)
            self.block(ins.default[0])
            self._move(ins.dst, ins.default[1])
        else:
            self.e("JA", c=self.fail(ins.code, ins))
        a.place(done)
        self.done_ins(ins)

    # ---- sequences ---------------------------------------------------------------------------
    def _seq_init(self, ins):
        self._move(ins.elem, ins.base)
        if ins._k is not None:
            self._move(ins._k, 0)
        if ins._m is not None:
            self._move(ins._m, 0)
        for v, init, _ in ins.carry:
            self._move(v, init)

    def _seq_advance(self, ins, head):
        """Step to the next element and loop; a skipped element (in a subtree) isn't counted."""
        self._move(ins.elem, ins.next)
        for v, _, nxt in ins.carry:
            self._move(v, nxt)
        if ins.skip is not None:
            self.jump_if("ne", ins.skip, 0, head)
        self._inc(ins._k)
        self.e("JA", c=head)

    def _seq_bounds(self, ins, target):
        if ins.end is not None:
            self.jump_if("ge", ins.elem, ins.end, target)
        if ins.count is not None:
            self.jump_if("ge", ins._k, ins.count, target)

    def _result_next(self, ins):
        if ins.result is None or ins.result is ins.elem:
            return ins.next
        return next(n for v, _, n in ins.carry if v is ins.result)

    def _found(self, ins, result=None):
        self._move(ins.dst, ins.result if result is None else result)
        if ins.pdst is not None:
            self._move(ins.pdst, ins.elem)

    def emit_SeqWalk(self, ins):
        a = self.asm
        self._seq_init(ins)
        head, found = a.label("walk"), a.label("found")
        a.place(head)
        if ins.index is not None and ins.keep is not None:
            self._walk_kept(ins, head, found)
            return
        if ins.index is not None:
            missing = self.fail(abi.E_INDEX)
            first = ins.exclusive or ins.skip is not None
            skipped = a.label("skipped")
            self._seq_bounds(ins, missing)
            if first:
                self.block(ins.until)
                if ins.skip is not None:
                    self.jump_if("ne", ins.skip, 0, skipped)
                if ins.exclusive and ins.stop is not None:
                    self.jump_if("ne", ins.stop, 0, missing)
            self.jump_if("eq", ins._k, ins.index, found)
            if not first:
                self.block(ins.until)
            if not ins.exclusive and ins.stop is not None:
                self.jump_if("ne", ins.stop, 0, missing)
            self.block(ins.size)
            self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
            self._seq_advance(ins, head)
            if ins.skip is not None:  # an element inside a subtree: just step over it
                a.place(skipped)
                self.block(ins.size)
                self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
                self._seq_advance(ins, head)
            a.place(found)
            self._found(ins)
            return
        # to the end: dst = result after the last element
        ended, stopped, fin, xstop = a.label("ended"), a.label("stopped"), a.label("walked"), a.label("term")
        self._seq_bounds(ins, ended)
        self.block(ins.until)
        if ins.exclusive and ins.stop is not None:
            self.jump_if("ne", ins.stop, 0, xstop)
        self.block(ins.size)
        if ins.ndst is not None:  # count it, unless it's in a subtree (or the where drops it)
            uncounted = a.label("uncounted")
            if ins.skip is not None:
                self.jump_if("ne", ins.skip, 0, uncounted)
            if ins.keep is not None:
                self.block(ins.keep)
                self.jump_if("eq", ins.keepv, 0, uncounted)
            self._inc(ins._m)
            a.place(uncounted)
        if ins.stop is not None and not ins.exclusive:
            self.jump_if("ne", ins.stop, 0, stopped)
        self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
        self._seq_advance(ins, head)
        a.place(stopped)
        self._found(ins, self._result_next(ins))
        self.e("JA", c=fin)
        # a terminator: a Seq's size includes it; an Each (carrying its own cursor) has no
        # element for it, so it ends where it is
        a.place(xstop)
        if (ins.result is None or ins.result is ins.elem) and ins.ndst is None:
            self.block(ins.size)
            self._found(ins, ins.next)
        else:
            self._found(ins)
        self.e("JA", c=fin)
        a.place(ended)
        self._found(ins)
        a.place(fin)
        if ins.ndst is not None:
            self._move(ins.ndst, ins._m)

    def _walk_kept(self, ins, head, found):
        """Index mode over what a where keeps: until, size and keep for each element, then the
        match count (_m) is compared with the index."""
        a = self.asm
        missing = self.fail(abi.E_INDEX)
        skipped, dropped = a.label("skipped"), a.label("dropped")
        inclusive = ins.stop is not None and not ins.exclusive
        self._seq_bounds(ins, missing)
        self.block(ins.until)
        if ins.skip is not None:
            self.jump_if("ne", ins.skip, 0, skipped)
        if ins.exclusive and ins.stop is not None:
            self.jump_if("ne", ins.stop, 0, missing)
        self.block(ins.size)
        checked = a.label("sized")
        if inclusive:  # the last element: no step to check
            self.jump_if("ne", ins.stop, 0, checked)
        self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
        a.place(checked)
        self.block(ins.keep)
        self.jump_if("eq", ins.keepv, 0, dropped)
        self.jump_if("eq", ins._m, ins.index, found)
        self._inc(ins._m)
        a.place(dropped)
        if inclusive:
            self.jump_if("ne", ins.stop, 0, missing)
        self._seq_advance(ins, head)
        if ins.skip is not None:
            a.place(skipped)
            self.block(ins.size)
            self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
            self._seq_advance(ins, head)
        a.place(found)
        self._found(ins)

    # ---- loops and rows ------------------------------------------------------------------------
    def _cap(self):
        """Label: the output is full and the total isn't known; ask for more than the capacity."""
        if self.cap_label is None:
            self.cap_label = self.asm.label("seqcap")
            self.pending_stubs.append(("seqcap", self.cap_label))
        return self.cap_label

    def _new_row(self):
        """Start a row of the innermost loop: capacity, status and level 0, outer indices."""
        row = self.r(self.q._row)
        self.e("JGE", a=row, b=self.r(self.q._row_end), c=self._cap())
        self.e("STOK", a=row, b=0, c=0, fl=2 if self.q.nested else 1)
        for lp in self.outer:
            self.e("STO", x=self.r(_index(lp)), a=row, b=self.q.index_offs[lp.level], fl=4)

    def _marker_row(self, status, loop):
        """A row for an element of outer loop `loop`: status, level, indices; then advance."""
        row = self.r(self.q._row)
        self.e("JGE", a=row, b=self.r(self.q._row_end), c=self._cap())
        if isinstance(status, int):
            self.e("STOK", a=row, b=0, c=status, fl=1)
        else:
            self.e("STO", x=self.r(status), a=row, b=0, fl=1)
        self.e("STOK", a=row, b=1, c=loop.level + 1, fl=1)
        for lp in loop._chain:
            self.e("STO", x=self.r(_index(lp)), a=row, b=self.q.index_offs[lp.level], fl=4)
        self._advance_row()

    def _advance_row(self):
        row = self.r(self.q._row)
        self.e("ADD", x=row, a=row, b=self.q.rowsize, fl=FL_K)

    def _outer_body(self, ins, nxt):
        """The body of an outer loop: failures make a marker row and go to nxt; an element with
        no rows gets an E_EMPTY marker."""
        self._move(ins._start, self.q._row)
        self.outer.append(ins)
        ins._chain = list(self.outer)
        self.ctx.append(("outer", ins, nxt))
        self.block(ins.body)
        self.ctx.pop()
        self.outer.pop()
        self.jump_if("ne", self.q._row, ins._start, nxt)
        self._marker_row(abi.E_EMPTY, ins)

    def emit_SeqLoop(self, ins):
        a = self.asm
        self._seq_init(ins)
        head, adv, last, done = a.label("seq"), a.label("adv"), a.label("last"), a.label("seqdone")
        self._range_start(ins, done)
        if ins._r is not None:
            self._move(ins._r, 0)
        a.place(head)
        if ins.end is not None:
            self.jump_if("ge", ins.elem, ins.end, done)
        if ins.count is not None:
            self.jump_if("ge", ins._k, ins.count, done)
        self._range_hi(ins, done)
        if ins.rows:
            self._new_row()
        # until and size first (a failure fails the element and ends the sequence), then the body
        if ins.rows:
            self.ctx.append(("adv", ins, last))
        else:
            ins._chain = self.outer + [ins]
            self.ctx.append(("outeradv", ins, done))
        self.block(ins.until)
        if ins.exclusive and ins.stop is not None:  # a terminator: no row
            self.jump_if("ne", ins.stop, 0, done)
        self.block(ins.size)
        if ins.stop is not None and not ins.exclusive:
            body = a.label("seqbody")
            self.jump_if("ne", ins.stop, 0, body)
            self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
            a.place(body)
        else:
            self.jump_if("le", ins.next, ins.elem, self.fail(abi.E_FAULT))
        skipped = a.label("skipped")
        if ins.skip is not None:  # inside a subtree: no row, reuse this one
            self.jump_if("ne", ins.skip, 0, skipped)
        self.ctx.pop()
        ins._discard = a.label("discard")
        self._range_body(ins)
        if ins.rows:
            self.ctx.append(("loop", ins, adv))
            self.block(ins.body)
            self.ctx.pop()
        else:
            self._outer_body(ins, adv)
        a.place(adv)
        if ins._m is not None:  # an outer element kept (or failed): it takes an index
            self._inc(ins._m)
        if ins._r is not None:
            self._inc(ins._r)
        if not ins.rows:
            a.place(ins._discard)
        if ins.stop is not None and not ins.exclusive:
            self.jump_if("ne", ins.stop, 0, last)
        if ins.rows:
            self._advance_row()
        a.place(skipped)
        self._seq_advance(ins, head)
        if ins.rows and ins.filtered:  # a dropped row: reuse it; a stop still ends the sequence
            a.place(ins._discard)
            if ins.stop is not None and not ins.exclusive:
                self.jump_if("ne", ins.stop, 0, done)
            self.e("JA", c=skipped)
        self._range_tail(ins)
        a.place(last)
        if ins.rows:
            self._advance_row()
        a.place(done)

    def emit_Loop(self, ins):
        a = self.asm
        ins._discard = a.label("discard")
        row = self.r(self.q._row)
        if ins.rows and not self.q.nested and not ins.filtered:
            # the only loop: check the capacity up front, giving the exact row count
            rc = self.reg(ins.count, T0)
            self.e("CTXW", a=abi.CTX_NROWS, b=rc)  # rows needed, even if they won't fit
            self.e("CTX", x=T1, a=abi.CTX_CAP)
            self.e("JGT", a=rc, b=T1, c=self.fail(abi.E_CAPACITY))
            end = self.r(self.q._row_end)
            self.e("MUL", x=end, a=rc, b=self.q.rowsize, fl=FL_K)
            self.e("ADD", x=end, a=end, b=row)
            self._move(ins.elem, ins.base)
            head, nxt, done = a.label("head"), a.label("next"), a.label("done")
            a.place(head)
            self.e("JGE", a=row, b=end, c=done)
            self.e("STOK", a=row, b=0, c=0, fl=1)
            self.ctx.append(("loop", ins, nxt))
            self.block(ins.body)
            self.ctx.pop()
            a.place(nxt)
            self._inc(ins.elem, ins.stride)
            self._advance_row()
            self.e("JA", c=head)
            a.place(done)
            return
        self._move(ins.elem, ins.base)
        self._move(ins._k, 0)
        if ins._m is not None:
            self._move(ins._m, 0)
        head, nxt, done = a.label("head"), a.label("next"), a.label("done")
        self._range_start(ins, done)
        if ins._r is not None:
            self._move(ins._r, 0)
        a.place(head)
        self.jump_if("ge", ins._k, ins.count, done)
        self._range_hi(ins, done)
        if ins.rows:
            self._new_row()
            self._range_body(ins)
            self.ctx.append(("loop", ins, nxt))
            self.block(ins.body)
            self.ctx.pop()
            a.place(nxt)
            if ins._r is not None:
                self._inc(ins._r)
            self._advance_row()
        else:
            self._range_body(ins)
            self._outer_body(ins, nxt)
            a.place(nxt)
            if ins._m is not None:
                self._inc(ins._m)
            if ins._r is not None:
                self._inc(ins._r)
        a.place(ins._discard)  # a dropped element: no row, no index
        self._inc(ins.elem, ins.stride)
        self._inc(ins._k)
        self.e("JA", c=head)
        self._range_tail(ins)
        a.place(done)

    # ---- lookups -------------------------------------------------------------------------------
    def _number_sites(self, body):
        for ins in body:
            if isinstance(ins, ir.Find) and ins.table:
                ins._site = self.sites
                self.sites += 1
            if isinstance(ins, ir.BLOCKED):
                for b in ins.blocks():
                    self._number_sites(b)

    def _find_walk(self, ins, on_elem, at_end, on_fault, stop_target):
        """Walk the elements: at_end when they run out, on_elem() after each key, on_fault for a
        failure in the blocks; stop_target when until says an element was the last."""
        a = self.asm
        self._seq_init(ins)
        head, skipped = a.label("find"), a.label("skipped")
        a.place(head)
        self._seq_bounds(ins, at_end)
        self.ctx.append(("goto", ins, on_fault))
        if ins.until_first:
            self.block(ins.until)
            if ins.skip is not None:
                self.jump_if("ne", ins.skip, 0, skipped)
            if ins.exclusive and ins.stop is not None:
                self.jump_if("ne", ins.stop, 0, at_end)
        self.block(ins.keyb)
        on_elem()
        if not ins.until_first:
            self.block(ins.until)
        self.block(ins.size)
        if ins.stop is not None and not ins.exclusive:
            self.jump_if("ne", ins.stop, 0, stop_target)
        self.jump_if("le", ins.next, ins.elem, on_fault)
        self.ctx.pop()
        self._seq_advance(ins, head)
        if ins.skip is not None:
            a.place(skipped)
            self.ctx.append(("goto", ins, on_fault))
            self.block(ins.size)
            self.jump_if("le", ins.next, ins.elem, on_fault)
            self.ctx.pop()
            self._seq_advance(ins, head)

    def emit_Find(self, ins):
        a = self.asm
        fail_key, fail_fault = self.fail(abi.E_KEY), self.fail(abi.E_FAULT)
        if not ins.table:
            self._find_linear(ins, fail_key, fail_fault)
            return
        site = ins._site * abi.LOOKUP_SITE
        table = site + abi.LOOKUP_TABLE
        found, linear, lookup, rebuild = a.label("found"), a.label("linear"), a.label("lookup"), a.label("rebuild")
        self.jump_if("ge", ins.value, abi.LOOKUP_KEYS, linear)
        # is the table built for this sequence (base, end, count, carry)?
        carry0 = ins.carry[0][1] if ins.carry else None
        # parts fixed at this site (None, a constant) needn't be kept or checked: only this
        # site writes its slots, so they would always hold the same
        varying = [(extra, v) for extra, v in ((16, ins.end), (24, ins.count), (40, carry0)) if isinstance(v, ir.VReg)]
        self.e("LDS", x=T1, a=Z, b=site, fl=8)
        self.e("ADD", x=T0, a=self.reg(ins.base, T0), b=1, fl=FL_K)
        self.e("JNE", a=T1, b=T0, c=rebuild)
        for extra, v in varying:
            self.e("LDS", x=T1, a=Z, b=site + extra, fl=8)
            b, fl = (0, FL_K) if v is None else self.rk(v, T0)
            self.e("JNE", a=T1, b=b, c=rebuild, fl=fl)
        self.e("JA", c=lookup)
        # rebuild: clear the entries the last build wrote, record the identity, build
        a.place(rebuild)
        clr, cleared = a.label("clear"), a.label("cleared")
        self.e("LDS", x=T1, a=Z, b=site + 8, fl=8)
        self.e("STSK", a=Z, b=site + 8, c=0, fl=8)
        self.e("LSH", x=T1, a=T1, b=3, fl=FL_K)
        a.place(clr)
        self.e("JEQ", a=T1, b=0, c=cleared, fl=FL_K)
        self.e("SUB", x=T1, a=T1, b=8, fl=FL_K)
        self.e("LDS", x=T0, a=T1, b=site + abi.LOOKUP_WRITTEN, fl=8)
        self.e("STSK", a=T0, b=0, c=0, fl=8)
        self.e("JA", c=clr)
        a.place(cleared)
        self.e("ADD", x=T0, a=self.reg(ins.base, T0), b=1, fl=FL_K)
        self.e("STS", x=T0, a=Z, b=site, fl=8)
        for extra, v in varying:
            self.e("STS", x=self.r(v), a=Z, b=site + extra, fl=8)
        self.e("STSK", a=Z, b=site + 32, c=0, fl=8)
        bdone, bfault = a.label("built"), a.label("buildfault")

        def store():  # table[key] = (result + 1, elem), unless taken (first wins)
            skip = a.label("skip")
            self.jump_if("ge", ins.key, abi.LOOKUP_KEYS, skip)
            self.e("LSH", x=T0, a=self.reg(ins.key, T0), b=4, fl=FL_K)
            self.e("LDS", x=T1, a=T0, b=table, fl=8)
            self.e("JNE", a=T1, b=0, c=skip, fl=FL_K)
            self.e("ADD", x=T1, a=self.reg(ins.result, T1), b=1, fl=FL_K)
            self.e("STS", x=T1, a=T0, b=table, fl=8)
            self.e("STS", x=self.reg(ins.elem, T1), a=T0, b=table + 8, fl=8)
            self.e("LDS", x=T2, a=Z, b=site + 8, fl=8)  # written[n++] = the entry
            self.e("ADD", x=T3, a=T2, b=1, fl=FL_K)
            self.e("STS", x=T3, a=Z, b=site + 8, fl=8)
            self.e("LSH", x=T2, a=T2, b=3, fl=FL_K)
            self.e("ADD", x=T3, a=T0, b=table, fl=FL_K)
            self.e("STS", x=T3, a=T2, b=site + abi.LOOKUP_WRITTEN, fl=8)
            a.place(skip)

        self._find_walk(ins, store, bdone, bfault, bdone)
        a.place(bfault)
        self.e("STSK", a=Z, b=site + 32, c=1, fl=8)
        a.place(bdone)
        # look the value up
        a.place(lookup)
        miss = a.label("miss")
        self.e("LSH", x=T0, a=self.reg(ins.value, T0), b=4, fl=FL_K)
        self.e("LDS", x=T1, a=T0, b=table, fl=8)
        self.e("JEQ", a=T1, b=0, c=miss, fl=FL_K)
        self.e("SUB", x=self.r(ins.dst), a=T1, b=1, fl=FL_K)
        if ins.pdst is not None:
            self.e("LDS", x=self.r(ins.pdst), a=T0, b=table + 8, fl=8)
        self.e("JA", c=found)
        a.place(miss)
        self.e("LDS", x=T1, a=Z, b=site + 32, fl=8)
        self.e("JNE", a=T1, b=0, c=fail_fault, fl=FL_K)
        self.e("JA", c=fail_key)
        # keys too big for the table: search
        a.place(linear)
        self._find_linear(ins, fail_key, fail_fault)
        a.place(found)

    def _find_linear(self, ins, fail_key, fail_fault):
        match = self.asm.label("match")
        self._find_walk(ins, lambda: self.jump_if("eq", ins.key, ins.value, match), fail_key, fail_fault, fail_key)
        self.asm.place(match)
        self._found(ins)

    def stats(self):
        return dict(insns=len(self.asm), registers=self.nregs, sites=self.sites)


def _index(lp):
    """The register holding an outer loop's index for rows: its matches if filtered."""
    return lp._m if getattr(lp, "_m", None) is not None else lp._k


def generate(q, mode):
    g = VMGen(q, mode)
    g.generate()
    return g
