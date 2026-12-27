"""
PBKDF2-HMAC-SHA256 in pure Python the way SJCL does it on the web: SHA-256 on arrays of 32-bit
words (with SJCL's tagged partial last word), HMAC from two keyed SHA-256 states copied for
each message, and PBKDF2's XOR of 2,048 chained HMACs. An iteration derives one 256-bit key
from a password and a hex salt and checks it.

Python port of JetStream 3's stanford-crypto-pbkdf2 (workloads/SeaMonster/sjlc.js and
stanford-crypto-pbkdf2.js), originally the Stanford Javascript Crypto Library by Emily Stark,
Mike Hamburg and Dan Boneh (BSD-2-Clause or GPL-2.0); licence in licenses/sjcl_pbkdf2.txt
"""
import math
import re

import pyperf

# ---- SJCL (sjlc.js, minified; names here are SJCL's unminified ones) ----
#
# A bitArray is a list of 32-bit words whose last word may be "partial": its bit count times
# 2**40 plus its bits, high-aligned. The JS keeps words as int32 or uint32 doubles as they
# come; only their low 32 bits ever matter, so here every word is a uint32 (plus the partial
# tag), and JS's |0 is & M32.

M32 = 0xffffffff


class bitArray:
    @staticmethod
    def concat(a1, a2):
        if len(a1) == 0 or len(a2) == 0:
            return a1 + a2
        last = a1[-1]
        shift = bitArray.getPartial(last)
        if shift == 32:
            return a1 + a2
        return bitArray._shiftRight(a2, shift, last & M32, a1[:-1])

    @staticmethod
    def bitLength(a):
        l = len(a)
        if l == 0:
            return 0
        x = a[l - 1]
        return (l - 1) * 32 + bitArray.getPartial(x)

    @staticmethod
    def clamp(a, len_):
        if len(a) * 32 < len_:
            return a
        a = a[0:-(-len_ // 32)]
        l = len(a)
        len_ = len_ & 31
        if l > 0 and len_:
            a[l - 1] = bitArray.partial(len_, a[l - 1] & (-0x80000000 >> (len_ - 1)) & M32, 1)
        return a

    @staticmethod
    def partial(len_, x, _end=0):
        if len_ == 32:
            return x
        return ((x if _end else x << (32 - len_)) & M32) + len_ * 0x10000000000

    @staticmethod
    def getPartial(x):
        # Math.round(x / 0x10000000000) || 32
        return ((x + 0x8000000000) >> 40) or 32

    @staticmethod
    def _shiftRight(a, shift, carry=0, out=None):
        if out is None:
            out = []
        while shift >= 32:
            out.append(carry)
            carry = 0
            shift -= 32
        if shift == 0:
            return out + a
        for w in a:
            w &= M32
            out.append((carry | (w >> shift)) & M32)
            carry = (w << (32 - shift)) & M32
        last2 = a[-1] if len(a) else 0
        shift2 = bitArray.getPartial(last2)
        out.append(bitArray.partial((shift + shift2) & 31,
                                    carry if shift + shift2 > 32 else out.pop(), 1))
        return out


class utf8String:
    @staticmethod
    def toBits(str_):
        str_ = str_.encode('utf-8')  # unescape(encodeURIComponent(str))
        out = []
        tmp = 0
        i = 0
        for i in range(len(str_)):
            tmp = ((tmp << 8) | str_[i]) & M32
            if (i & 3) == 3:
                out.append(tmp)
                tmp = 0
        i = len(str_)
        if i & 3:
            out.append(bitArray.partial(8 * (i & 3), tmp))
        return out


class hex:
    @staticmethod
    def fromBits(arr):
        out = ""
        for w in arr:
            out += ('%x' % ((w & M32) + 0xf00000000000))[4:]
        return out[0:bitArray.bitLength(arr) // 4]

    @staticmethod
    def toBits(str_):
        out = []
        str_ = re.sub(r'\s|0x', '', str_)
        len_ = len(str_)
        str_ = str_ + "00000000"
        for i in range(0, len(str_), 8):
            out.append(int(str_[i:i + 8], 16) & M32)  # parseInt(...) ^ 0
        return bitArray.clamp(out, len_ * 4)


class sha256:
    """SHA-256 on bitArrays; the round constants are worked out from the primes on first use"""
    blockSize = 512
    _init = []  # Y in the minified JS
    _key = []   # b

    def __init__(self, hash=None):
        if not self._key:
            self._precompute()
        if hash:
            self._h = hash._h[:]
            self._buffer = hash._buffer[:]
            self._length = hash._length
        else:
            self.reset()

    @staticmethod
    def hash(data):
        return sha256().update(data).finalize()

    def reset(self):
        self._h = self._init[:]
        self._buffer = []
        self._length = 0
        return self

    def update(self, data):
        if isinstance(data, str):
            data = utf8String.toBits(data)
        b = self._buffer = bitArray.concat(self._buffer, data)
        ol = self._length
        nl = self._length = ol + bitArray.bitLength(data)
        if nl > 0x1fffffffffffff:
            raise ValueError("Cannot hash more than 2^53 - 1 bits")
        # the JS's Uint32Array path
        c = [w & M32 for w in b]
        j = 0
        i = 512 + ol - ((512 + ol) & 0x1ff)
        while i <= nl:
            _block(self, c[16 * j:16 * (j + 1)])
            j += 1
            i += 512
        del b[0:16 * j]
        return self

    def finalize(self):
        b = self._buffer
        h = self._h
        # Round out and push the buffer
        b = bitArray.concat(b, [bitArray.partial(1, 1)])
        # Round out the buffer to a multiple of 16 words, less the 2 length words.
        i = len(b) + 2
        while i & 15:
            b.append(0)
            i += 1
        # append the length
        b.append(self._length // 0x100000000)
        b.append(self._length & M32)
        while len(b):
            _block(self, b[0:16])
            del b[0:16]
        self.reset()
        return h

    @classmethod
    def _precompute(cls):
        def frac(x):
            return int(0x100000000 * (x - math.floor(x))) & M32
        i = 0
        prime = 2
        while i < 64:
            isPrime = True
            factor = 2
            while factor * factor <= prime:
                if prime % factor == 0:
                    isPrime = False
                    break
                factor += 1
            if isPrime:
                if i < 8:
                    cls._init.append(frac(math.pow(prime, 1 / 2)))
                cls._key.append(frac(math.pow(prime, 1 / 3)))
                i += 1
            prime += 1


def _block(self, w):
    """one 512-bit block of words w into self's state (u in the minified JS)"""
    H = self._h
    k = self._key
    h0, h1, h2, h3, h4, h5, h6, h7 = H[0], H[1], H[2], H[3], H[4], H[5], H[6], H[7]
    for i in range(64):
        if i < 16:
            tmp = w[i]
        else:
            a = w[(i + 1) & 15] & M32
            b = w[(i + 14) & 15] & M32
            tmp = w[i & 15] = (((a >> 7) ^ (a >> 18) ^ (a >> 3) ^ (a << 25) ^ (a << 14)) +
                               ((b >> 17) ^ (b >> 19) ^ (b >> 10) ^ (b << 15) ^ (b << 13)) +
                               w[i & 15] + w[(i + 9) & 15]) & M32
        tmp = (tmp + h7 + ((h4 >> 6) ^ (h4 >> 11) ^ (h4 >> 25) ^ (h4 << 26) ^ (h4 << 21) ^
                           (h4 << 7)) + (h6 ^ (h4 & (h5 ^ h6))) + k[i])
        # shift register
        h7 = h6
        h6 = h5
        h5 = h4
        h4 = (h3 + tmp) & M32
        h3 = h2
        h2 = h1
        h1 = h0
        h0 = (tmp + ((h1 & h2) ^ (h3 & (h1 ^ h2))) +
              ((h1 >> 2) ^ (h1 >> 13) ^ (h1 >> 22) ^ (h1 << 30) ^ (h1 << 19) ^ (h1 << 10))) & M32
    H[0] = (H[0] + h0) & M32
    H[1] = (H[1] + h1) & M32
    H[2] = (H[2] + h2) & M32
    H[3] = (H[3] + h3) & M32
    H[4] = (H[4] + h4) & M32
    H[5] = (H[5] + h5) & M32
    H[6] = (H[6] + h6) & M32
    H[7] = (H[7] + h7) & M32


class hmac:
    """HMAC with SHA-256 by default"""

    def __init__(self, key, Hash=None):
        self._hash = Hash = Hash or sha256
        exKey = [[], []]
        bs = Hash.blockSize // 32
        self._baseHash = [Hash(), Hash()]
        if len(key) > bs:
            key = Hash.hash(key)
        for i in range(bs):
            ki = key[i] if i < len(key) else 0  # undefined ^ x is x
            exKey[0].append((ki ^ 0x36363636) & M32)
            exKey[1].append((ki ^ 0x5C5C5C5C) & M32)
        self._baseHash[0].update(exKey[0])
        self._baseHash[1].update(exKey[1])
        self._resultHash = Hash(self._baseHash[0])
        self._updated = False

    def encrypt(self, data):
        if self._updated:
            raise ValueError("encrypt on already updated hmac called!")
        self.update(data)
        return self.digest()

    mac = encrypt

    def reset(self):
        self._resultHash = self._hash(self._baseHash[0])
        self._updated = False

    def update(self, data):
        self._updated = True
        self._resultHash.update(data)

    def digest(self):
        w = self._resultHash.finalize()
        result = self._hash(self._baseHash[1]).update(w).finalize()
        self.reset()
        return result


def pbkdf2(password, salt, count=None, length=None, Prff=None):
    count = count or 10000
    if (length is not None and length < 0) or count < 0:
        raise ValueError("invalid params to pbkdf2")
    if isinstance(password, str):
        password = utf8String.toBits(password)
    if isinstance(salt, str):
        salt = utf8String.toBits(salt)
    Prff = Prff or hmac
    prf = Prff(password)
    out = []
    b = bitArray
    k = 1
    while 32 * len(out) < (length or 1):
        u = ui = prf.encrypt(b.concat(salt, [k]))
        for i in range(1, count):
            ui = prf.encrypt(ui)
            for j in range(len(ui)):
                u[j] ^= ui[j]
        out = out + u
        k += 1
    if length:
        out = b.clamp(out, length)
    return out


# ---- the benchmark (stanford-crypto-pbkdf2.js) ----

def run_one_iteration():
    password = "b4db33f"
    salt = "BA DB EE FB AD BE EF 00"
    count = 2048
    return hex.fromBits(pbkdf2(password, hex.toBits(salt), count))


def check(result):
    if result != "5436c4c0d73e425a521f4a5a13e0fffe5cd957a823f435385fa0a75068a26803":
        raise AssertionError("Bad output")


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ('SJCL\'s PBKDF2-HMAC-SHA256, 2,048 rounds '
                                      '(JetStream 3 stanford-crypto-pbkdf2)')
    runner.bench_time_func('sjcl_pbkdf2', bench)
