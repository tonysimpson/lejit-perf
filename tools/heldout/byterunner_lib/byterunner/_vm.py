"""brvm in pure Python, in place of byterunner's C extension (_vm.c and vm/brvm.c): written for
lejit-perf's held-out benchmarks, so a query's compiled code runs as Python. It runs programs
over a buffer (file mode) as brvm_exec does, with the same results, errors and step budget;
it doesn't verify a program (byterunner's code generator makes only good ones) and has no live
mode (Target).

A program's instructions are decoded once into lists, with the immediate forms of the ops that
take a register or an immediate b given their own numbers, as brvm_load gives them their own
handlers. The interpreter is one loop over an if/elif chain, the commonest ops first.
"""

import struct

from . import abi
from .vmasm import FL_BIG, FL_K, FL_SIGNED, MAGIC, OPS, VERSION

MASK = (1 << 64) - 1
FL_WIDTH = 0x0F
IMM = 64  # added to an op's number for its immediate form
LEB_MAX = abi.LEB_MAX
PAGE = 4096  # as brvm.h's BRVM_PAGE
DEBUG = False  # not a debug build of brvm (byterunner's tests ask)

_INSN = struct.Struct("<BBHIII")
_n = {name: num for name, (num, _) in OPS.items()}
_BOTH = ["MOV", "ADD", "SUB", "MUL", "DIV", "AND", "OR", "XOR", "LSH", "RSH", "ARSH", "SETEQ",
         "SETNE", "SETLT", "SETLE", "SETGT", "SETGE", "JEQ", "JNE", "JLT", "JLE", "JGT", "JGE",
         "JSET"]
_JUMPS = {"JA", "JEQ", "JNE", "JLT", "JLE", "JGT", "JGE", "JSET", "LD", "STRCPY", "MEMCPY",
          "STRSIZE", "LEBSIZE", "LEB"}  # c is a target (where it isn't, c is a constant)

(HALT, JA, MOV, MOVK, ADD, SUB, MUL, DIV, AND, OR, XOR, LSH, RSH, ARSH, SETEQ, SETNE, SETLT,
 SETLE, SETGT, SETGE, JEQ, JNE, JLT, JLE, JGT, JGE, JSET, CTX, CTXW, LD, LDO, STO, STOK, LDS,
 STS, STSK, STRCPY, MEMCPY, STRSIZE, LEBSIZE, LEBVAL, LEB, SWITCH, CASE) = [
    _n[k] for k in ("HALT JA MOV MOVK ADD SUB MUL DIV AND OR XOR LSH RSH ARSH SETEQ SETNE SETLT "
                    "SETLE SETGT SETGE JEQ JNE JLT JLE JGT JGE JSET CTX CTXW LD LDO STO STOK LDS "
                    "STS STSK STRCPY MEMCPY STRSIZE LEBSIZE LEBVAL LEB SWITCH CASE").split()]
(MOVI, ADDI, SUBI, MULI, DIVI, ANDI, ORI, XORI, LSHI, RSHI, ARSHI, SETEQI, SETNEI, SETLTI, SETLEI,
 SETGTI, SETGEI, JEQI, JNEI, JLTI, JLEI, JGTI, JGEI, JSETI) = [_n[k] + IMM for k in _BOTH]
_BOTH_NUMS = {_n[k] for k in _BOTH}

E_BUDGET = abi.E_BUDGET


class Internal(Exception):
    """the program broke a rule (brvm's BRVM_E_INTERNAL)"""


def sext(v):
    """a 32-bit operand sign-extended to 64 bits"""
    return (v - (1 << 32) if v & 0x80000000 else v) & MASK


def leb(data, addr, end, sign):
    """(length, value) of the LEB128 at data[addr:end] (at most LEB_MAX bytes); length 0 if it
    doesn't end in time. Bits past 64 are dropped."""
    v = shift = 0
    stop = min(end, addr + LEB_MAX)
    i = addr
    while i < stop:
        b = data[i]
        if shift < 64:
            v |= (b & 0x7F) << shift
        shift += 7
        i += 1
        if not b & 0x80:
            if sign and shift < 64 and b & 0x40:
                v |= MASK << shift
            return i - addr, v & MASK
    return 0, 0


def _loop_heads(ops, b, c, n):
    """the instructions a back edge reaches, as brvm_load's mark_loops finds them"""
    def successors(pc):
        op = ops[pc] % IMM
        if op == HALT:
            return []
        if op == JA:
            return [c[pc]]
        if op == SWITCH:
            return [c[pc]] + [c[pc + i] for i in range(1, b[pc] + 1)]
        name = _names[op]
        return [pc + 1, c[pc]] if name in _JUMPS else [pc + 1]
    state = [0] * n  # 0 unseen, 1 on the path, 2 done
    heads = set()
    stack = [(0, iter(successors(0)))]
    state[0] = 1
    while stack:
        pc, it = stack[-1]
        s = next(it, None)
        if s is None:
            state[pc] = 2
            stack.pop()
        elif state[s] == 1:
            heads.add(s)
        elif state[s] == 0:
            state[s] = 1
            stack.append((s, iter(successors(s))))
    return heads


_names = {num: name for name, num in _n.items()}


class Target:
    def __init__(self, *args, **kw):
        raise NotImplementedError("the pure-Python brvm has no live mode")


class Program:
    def __init__(self, code):
        code = bytes(code)
        if len(code) < 16 or len(code) % 16:
            raise ValueError("brvm load failed: bad length %d" % len(code))
        magic, version, self.nregs, self.scratch_size = struct.unpack_from("<IIII", code)
        if magic != MAGIC or version & 0xFFFF != VERSION:
            raise ValueError("brvm load failed: not brvm bytecode of version %d" % VERSION)
        n = len(code) // 16 - 1
        ops, fl, x, a, b, c = [], [], [], [], [], []
        for i in range(n):
            o, f, xx, aa, bb, cc = _INSN.unpack_from(code, 16 + 16 * i)
            if o in _BOTH_NUMS and f & FL_K:
                o += IMM
            ops.append(o)
            fl.append(f)
            x.append(xx)
            a.append(aa)
            b.append(bb)
            c.append(cc)
        self.ops, self.fl, self.x, self.a, self.b, self.c = ops, fl, x, a, b, c
        self.bk = [sext(v) for v in b]  # b as an immediate (or a memory offset)
        self.ck = [sext(v) for v in c]  # c as an immediate (STOK, STSK)
        self.width = [f & FL_WIDTH for f in fl]
        self.head = [False] * n
        for pc in _loop_heads(ops, b, c, n):
            self.head[pc] = True
        self.scratch = bytearray(self.scratch_size or 8)

    def run(self, params, data, target, out, rowsize, base=0, length=0, steps=MASK):
        """(error, nrows, site, addr), as _vm.Program.run"""
        if target is not None:
            raise TypeError("the pure-Python brvm has no live mode")
        if len(params) > abi.CTX_NPARAMS:
            raise ValueError("too many parameters")
        if rowsize <= 0:
            raise ValueError("rowsize must be positive")
        prm = [p & MASK for p in params] + [0] * (abi.CTX_NPARAMS - len(params))
        if data is None:
            data = b""
        elif not isinstance(data, bytes):
            data = bytes(data)
        out = memoryview(out).cast("B")
        try:
            err, nrows, addr = self._exec(prm, data, out, len(out) // rowsize, base, steps)
        except Internal as e:
            raise RuntimeError("brvm: the program broke a rule at instruction %d (a bug)" % e.args[0])
        finally:
            out.release()
        return err & 0xFF, nrows, err >> 8, addr

    def _exec(self, prm, data, out, cap, base, steps):
        ops, x, a, b, c, bk, ck, width, fl, head = (
            self.ops, self.x, self.a, self.b, self.c, self.bk, self.ck, self.width, self.fl, self.head)
        scratch = self.scratch
        dlen, osize, ssize = len(data), len(out), self.scratch_size
        R = [0] * max(self.nregs, 1)
        nrows = error = addr = 0
        pc = 0
        while True:
            if head[pc]:
                if steps == 0:
                    return E_BUDGET, nrows, addr
                steps -= 1
            op = ops[pc]
            if op == LD:
                w = width[pc]
                p = (R[a[pc]] + bk[pc]) & MASK
                if p > dlen or dlen - p < w:
                    pc = c[pc]
                    continue
                R[x[pc]] = int.from_bytes(data[p:p + w], "big" if fl[pc] & FL_BIG else "little")
            elif op == JEQI:
                if R[a[pc]] == bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JNEI:
                if R[a[pc]] != bk[pc]:
                    pc = c[pc]
                    continue
            elif op == ADDI:
                R[x[pc]] = (R[a[pc]] + bk[pc]) & MASK
            elif op == ADD:
                R[x[pc]] = (R[a[pc]] + R[b[pc]]) & MASK
            elif op == MOV:
                R[x[pc]] = R[b[pc]]
            elif op == MOVI:
                R[x[pc]] = bk[pc]
            elif op == STO:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > osize or osize - o < w:
                    raise Internal(pc)
                out[o:o + w] = (R[x[pc]] & ((1 << 8 * w) - 1)).to_bytes(w, "little")
            elif op == JA:
                pc = c[pc]
                continue
            elif op == LEB:
                p = (R[a[pc]] + bk[pc]) & MASK
                if p < dlen and not data[p] & 0x80:
                    v = data[p]
                    if fl[pc] & FL_SIGNED and v & 0x40:
                        v |= MASK ^ 0x7F
                    n = 1
                else:
                    n, v = leb(data, p, dlen, fl[pc] & FL_SIGNED) if p < dlen else (0, 0)
                    if not n:
                        pc = c[pc]
                        continue
                R[x[pc]] = n
                R[x[pc] + 1] = v
            elif op == JEQ:
                if R[a[pc]] == R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == JNE:
                if R[a[pc]] != R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == JGEI:
                if R[a[pc]] >= bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JGE:
                if R[a[pc]] >= R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == JLTI:
                if R[a[pc]] < bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JLT:
                if R[a[pc]] < R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == JGTI:
                if R[a[pc]] > bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JGT:
                if R[a[pc]] > R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == JLEI:
                if R[a[pc]] <= bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JLE:
                if R[a[pc]] <= R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == SWITCH:
                k = R[a[pc]]
                t = pc + 1
                lo, hi = 0, b[pc]
                target = c[pc]
                while lo < hi:
                    mid = (lo + hi) // 2
                    key = a[t + mid] | b[t + mid] << 32
                    if key == k:
                        target = c[t + mid]
                        break
                    if key < k:
                        lo = mid + 1
                    else:
                        hi = mid
                pc = target
                continue
            elif op == LDS:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > ssize or ssize - o < w:
                    raise Internal(pc)
                R[x[pc]] = int.from_bytes(scratch[o:o + w], "little")
            elif op == STS:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > ssize or ssize - o < w:
                    raise Internal(pc)
                scratch[o:o + w] = (R[x[pc]] & ((1 << 8 * w) - 1)).to_bytes(w, "little")
            elif op == STOK:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > osize or osize - o < w:
                    raise Internal(pc)
                out[o:o + w] = (ck[pc] & ((1 << 8 * w) - 1)).to_bytes(w, "little")
            elif op == LDO:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > osize or osize - o < w:
                    raise Internal(pc)
                R[x[pc]] = int.from_bytes(out[o:o + w], "little")
            elif op == LEBSIZE:
                p = (R[a[pc]] + bk[pc]) & MASK
                if p < dlen and not data[p] & 0x80:
                    n = 1
                else:
                    n = leb(data, p, dlen, False)[0] if p < dlen else 0
                if not n:
                    pc = c[pc]
                    continue
                R[x[pc]] = n
            elif op == LEBVAL:
                p = (R[a[pc]] + bk[pc]) & MASK
                if p < dlen and not data[p] & 0x80:
                    v = data[p]
                    if fl[pc] & FL_SIGNED and v & 0x40:
                        v |= MASK ^ 0x7F
                else:
                    v = leb(data, p, dlen, fl[pc] & FL_SIGNED)[1] if p < dlen else 0
                R[x[pc]] = v
            elif op == SUBI:
                R[x[pc]] = (R[a[pc]] - bk[pc]) & MASK
            elif op == SUB:
                R[x[pc]] = (R[a[pc]] - R[b[pc]]) & MASK
            elif op == MULI:
                R[x[pc]] = (R[a[pc]] * bk[pc]) & MASK
            elif op == MUL:
                R[x[pc]] = (R[a[pc]] * R[b[pc]]) & MASK
            elif op == ANDI:
                R[x[pc]] = R[a[pc]] & bk[pc]
            elif op == AND:
                R[x[pc]] = R[a[pc]] & R[b[pc]]
            elif op == JSETI:
                if R[a[pc]] & bk[pc]:
                    pc = c[pc]
                    continue
            elif op == JSET:
                if R[a[pc]] & R[b[pc]]:
                    pc = c[pc]
                    continue
            elif op == LSHI:
                R[x[pc]] = (R[a[pc]] << (bk[pc] & 63)) & MASK
            elif op == LSH:
                R[x[pc]] = (R[a[pc]] << (R[b[pc]] & 63)) & MASK
            elif op == RSHI:
                R[x[pc]] = R[a[pc]] >> (bk[pc] & 63)
            elif op == RSH:
                R[x[pc]] = R[a[pc]] >> (R[b[pc]] & 63)
            elif op == ORI:
                R[x[pc]] = R[a[pc]] | bk[pc]
            elif op == OR:
                R[x[pc]] = R[a[pc]] | R[b[pc]]
            elif op == MOVK:
                R[x[pc]] = a[pc] | b[pc] << 32
            elif op == CTX:
                s = a[pc]
                if s >= abi.CTX_PARAMS:
                    v = prm[s - abi.CTX_PARAMS]
                elif s == abi.CTX_LEN:
                    v = dlen
                elif s == abi.CTX_CAP:
                    v = cap
                elif s == abi.CTX_NROWS:
                    v = nrows
                elif s == abi.CTX_ERROR:
                    v = error
                elif s == abi.CTX_BASE:
                    v = base
                else:
                    v = 0
                R[x[pc]] = v
            elif op == CTXW:
                s = a[pc]
                if s == abi.CTX_NROWS:
                    nrows = R[b[pc]]
                elif s == abi.CTX_ERROR:
                    error = R[b[pc]]
                else:
                    addr = R[b[pc]]
            elif op == STRSIZE:
                p = R[a[pc]]
                n = 0
                if p < dlen:
                    end = p + min(dlen - p, bk[pc])
                    z = data.find(b"\0", p, end)
                    if z >= 0:
                        n = z - p + 1
                if not n:
                    pc = c[pc]
                    continue
                R[x[pc]] = n
            elif op == STRCPY:
                n, d, p = R[x[pc]], R[b[pc]], R[a[pc]]
                if n == 0 or d > osize or osize - d < n:
                    raise Internal(pc)
                if p > dlen:
                    pc = c[pc]
                    continue
                s = data[p:p + min(dlen - p, n - 1)]
                z = s.find(b"\0")
                if z >= 0:
                    s = s[:z]
                out[d:d + len(s) + 1] = s + b"\0"
            elif op == MEMCPY:
                n, d, p = R[x[pc]], R[b[pc]], R[a[pc]]
                if d > osize or osize - d < n:
                    raise Internal(pc)
                if p > dlen or dlen - p < n:
                    pc = c[pc]
                    continue
                out[d:d + n] = data[p:p + n]
            elif op == HALT:
                if b[pc]:
                    error = bk[pc]
                return error, nrows, addr
            elif op == DIVI:
                R[x[pc]] = R[a[pc]] // bk[pc] if bk[pc] else 0
            elif op == DIV:
                R[x[pc]] = R[a[pc]] // R[b[pc]] if R[b[pc]] else 0
            elif op == XORI:
                R[x[pc]] = R[a[pc]] ^ bk[pc]
            elif op == XOR:
                R[x[pc]] = R[a[pc]] ^ R[b[pc]]
            elif op == ARSHI or op == ARSH:
                v = R[a[pc]]
                if v & (1 << 63):
                    v -= 1 << 64
                R[x[pc]] = (v >> ((bk[pc] if op == ARSHI else R[b[pc]]) & 63)) & MASK
            elif op >= IMM and op - IMM in (SETEQ, SETNE, SETLT, SETLE, SETGT, SETGE):
                R[x[pc]] = int(_compare(op - IMM, R[a[pc]], bk[pc]))
            elif op in (SETEQ, SETNE, SETLT, SETLE, SETGT, SETGE):
                R[x[pc]] = int(_compare(op, R[a[pc]], R[b[pc]]))
            elif op == STSK:
                w = width[pc]
                o = (R[a[pc]] + bk[pc]) & MASK
                if o > ssize or ssize - o < w:
                    raise Internal(pc)
                scratch[o:o + w] = (ck[pc] & ((1 << 8 * w) - 1)).to_bytes(w, "little")
            else:  # CASE: never run
                raise Internal(pc)
            pc += 1


def _compare(op, u, v):
    if op == SETEQ:
        return u == v
    if op == SETNE:
        return u != v
    if op == SETLT:
        return u < v
    if op == SETLE:
        return u <= v
    if op == SETGT:
        return u > v
    return u >= v
