"""
secp256k1 with big integers: noble-secp256k1's Weierstrass point arithmetic in Jacobian
coordinates, wNAF multiplication with 8-bit precomputed windows and the GLV endomorphism split,
field inversion by the extended Euclidean algorithm, square roots by an addition chain, and
RFC 6979 nonces from an HMAC-DRBG. An iteration rebuilds the base point's window table, then
makes public keys, ECDSA signatures (async and sync), verifies, recovers public keys, ECDH
shared secrets (plain and with a precomputed point), decodes compressed points, and makes and
verifies BIP-340 Schnorr signatures.

Python port of JetStream 3's bigint-noble-secp256k1 (workloads/bigint/noble-secp256k1-bundle.js
and noble-benchmark.js), originally noble-secp256k1 1.7 by Paul Miller (MIT), with JetStream's
web crypto stand-in (random bytes from its seeded Math.random); SHA-256 and HMAC-SHA256 are
hashlib's and hmac's, as the JS uses its bundled hashes. Licence in
licenses/noble_secp256k1.txt
"""
import hashlib
import hmac
import os
import weakref

import pyperf

M32 = 0xffffffff
INITIAL_SEED = 49734321


class DeterministicRandom:
    """JetStream's Math.random for deterministicRandom benchmarks (Robert Jenkins' 32 bit
    integer hash), reset to the same seed before each iteration"""

    def __init__(self):
        self.seed = INITIAL_SEED

    def reset(self):
        self.seed = INITIAL_SEED

    def random(self):
        # JS works in int32, but only the low 32 bits ever matter, so uint32 here
        seed = self.seed
        seed = (seed + 0x7ed55d16 + (seed << 12)) & M32
        seed = (seed ^ 0xc761c23c) ^ (seed >> 19)
        seed = ((seed + 0x165667b1) + (seed << 5)) & M32
        seed = ((seed + 0xd3a2646c) ^ (seed << 9)) & M32
        seed = ((seed + 0xfd7046c5) + (seed << 3)) & M32
        seed = (seed ^ 0xb55a4f09) ^ (seed >> 16)
        self.seed = seed
        return seed / 4294967296.0


rng = DeterministicRandom()


# ---- web-crypto-sham.js: JetStream's stand-in for the browser's crypto ----

def get_random_values(array):
    """crypto.getRandomValues: four bytes from each Math.random()"""
    r = 0
    for i in range(len(array)):
        if (i & 0x03) == 0:
            r = int(rng.random() * 0x100000000)
        array[i] = (r >> ((i & 0x03) << 3)) & 0xff
    return array


async def web_digest_sha256(data):
    """crypto.subtle.digest('SHA-256', data)"""
    return hashlib.sha256(bytes(data)).digest()


async def web_import_hmac_key(keyData):
    """crypto.subtle.importKey('raw', key, HMAC SHA-256): an HMAC primed with the key"""
    return hmac.new(bytes(keyData), digestmod=hashlib.sha256)


async def web_sign_hmac(key, message):
    """crypto.subtle.sign('HMAC', key, message)"""
    key.update(bytes(message))
    return key.digest()


# ---- noble-secp256k1 ----

_0n = 0
_1n = 1
_2n = 2
_3n = 3
_8n = 8


class CURVE:
    a = _0n
    b = 7
    P = 0xfffffffffffffffffffffffffffffffffffffffffffffffffffffffefffffc2f
    n = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141
    h = _1n
    Gx = 55066263022277343669578718895168534326250603453777594175500187360389116729240
    Gy = 32670510020758816978083085130507043184471273380659243275938904335757337482424
    beta = 0x7ae96a2b657c07106e64479eac3434e99cf0497512f58995c1396c28719501ee


def weistrass(x):
    a, b = CURVE.a, CURVE.b
    x2 = mod(x * x)
    x3 = mod(x2 * x)
    return mod(x3 + a * x + b)


USE_ENDOMORPHISM = CURVE.a == _0n


class ShaError(Exception):
    pass


class JacobianPoint:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    @staticmethod
    def fromAffine(p):
        if not isinstance(p, Point):
            raise TypeError('JacobianPoint#fromAffine: expected Point')
        return JacobianPoint(p.x, p.y, _1n)

    @staticmethod
    def toAffineBatch(points):
        toInv = invertBatch([p.z for p in points])
        return [p.toAffine(toInv[i]) for i, p in enumerate(points)]

    @staticmethod
    def normalizeZ(points):
        return [JacobianPoint.fromAffine(p) for p in JacobianPoint.toAffineBatch(points)]

    def equals(self, other):
        if not isinstance(other, JacobianPoint):
            raise TypeError('JacobianPoint expected')
        X1, Y1, Z1 = self.x, self.y, self.z
        X2, Y2, Z2 = other.x, other.y, other.z
        Z1Z1 = mod(Z1 * Z1)
        Z2Z2 = mod(Z2 * Z2)
        U1 = mod(X1 * Z2Z2)
        U2 = mod(X2 * Z1Z1)
        S1 = mod(mod(Y1 * Z2) * Z2Z2)
        S2 = mod(mod(Y2 * Z1) * Z1Z1)
        return U1 == U2 and S1 == S2

    def negate(self):
        return JacobianPoint(self.x, mod(-self.y), self.z)

    def double(self):
        X1, Y1, Z1 = self.x, self.y, self.z
        A = mod(X1 * X1)
        B = mod(Y1 * Y1)
        C = mod(B * B)
        x1b = X1 + B
        D = mod(_2n * (mod(x1b * x1b) - A - C))
        E = mod(_3n * A)
        F = mod(E * E)
        X3 = mod(F - _2n * D)
        Y3 = mod(E * (D - X3) - _8n * C)
        Z3 = mod(_2n * Y1 * Z1)
        return JacobianPoint(X3, Y3, Z3)

    def add(self, other):
        if not isinstance(other, JacobianPoint):
            raise TypeError('JacobianPoint expected')
        X1, Y1, Z1 = self.x, self.y, self.z
        X2, Y2, Z2 = other.x, other.y, other.z
        if X2 == _0n or Y2 == _0n:
            return self
        if X1 == _0n or Y1 == _0n:
            return other
        Z1Z1 = mod(Z1 * Z1)
        Z2Z2 = mod(Z2 * Z2)
        U1 = mod(X1 * Z2Z2)
        U2 = mod(X2 * Z1Z1)
        S1 = mod(mod(Y1 * Z2) * Z2Z2)
        S2 = mod(mod(Y2 * Z1) * Z1Z1)
        H = mod(U2 - U1)
        r = mod(S2 - S1)
        if H == _0n:
            if r == _0n:
                return self.double()
            else:
                return JacobianPoint.ZERO
        HH = mod(H * H)
        HHH = mod(H * HH)
        V = mod(U1 * HH)
        X3 = mod(r * r - HHH - _2n * V)
        Y3 = mod(r * (V - X3) - S1 * HHH)
        Z3 = mod(Z1 * Z2 * H)
        return JacobianPoint(X3, Y3, Z3)

    def subtract(self, other):
        return self.add(other.negate())

    def multiplyUnsafe(self, scalar):
        P0 = JacobianPoint.ZERO
        if scalar == _0n:
            return P0
        n = normalizeScalar(scalar)
        if n == _1n:
            return self
        if not USE_ENDOMORPHISM:
            p = P0
            d = self
            while n > _0n:
                if n & _1n:
                    p = p.add(d)
                d = d.double()
                n >>= _1n
            return p
        k1neg, k1, k2neg, k2 = splitScalarEndo(n)
        k1p = P0
        k2p = P0
        d = self
        while k1 > _0n or k2 > _0n:
            if k1 & _1n:
                k1p = k1p.add(d)
            if k2 & _1n:
                k2p = k2p.add(d)
            d = d.double()
            k1 >>= _1n
            k2 >>= _1n
        if k1neg:
            k1p = k1p.negate()
        if k2neg:
            k2p = k2p.negate()
        k2p = JacobianPoint(mod(k2p.x * CURVE.beta), k2p.y, k2p.z)
        return k1p.add(k2p)

    def precomputeWindow(self, W):
        windows = 128 // W + 1 if USE_ENDOMORPHISM else 256 // W + 1
        points = []
        p = self
        base = p
        for window in range(windows):
            base = p
            points.append(base)
            for i in range(1, 2 ** (W - 1)):
                base = base.add(p)
                points.append(base)
            p = base.double()
        return points

    def wNAF(self, n, affinePoint=None):
        """(p, f): the product, and the fake sum that keeps the work constant"""
        if not affinePoint and self.equals(JacobianPoint.BASE):
            affinePoint = Point.BASE
        W = (affinePoint and affinePoint._WINDOW_SIZE) or 1
        if 256 % W:
            raise ValueError('Point#wNAF: Invalid precomputation window, must be power of 2')
        precomputes = affinePoint and pointPrecomputes.get(affinePoint)
        if not precomputes:
            precomputes = self.precomputeWindow(W)
            if affinePoint and W != 1:
                precomputes = JacobianPoint.normalizeZ(precomputes)
                pointPrecomputes[affinePoint] = precomputes
        p = JacobianPoint.ZERO
        f = JacobianPoint.ZERO
        windows = 1 + (128 // W if USE_ENDOMORPHISM else 256 // W)
        windowSize = 2 ** (W - 1)
        mask = 2 ** W - 1
        maxNumber = 2 ** W
        shiftBy = W
        for window in range(windows):
            offset = window * windowSize
            wbits = n & mask
            n >>= shiftBy
            if wbits > windowSize:
                wbits -= maxNumber
                n += _1n
            if wbits == 0:
                pr = precomputes[offset]
                if window % 2:
                    pr = pr.negate()
                f = f.add(pr)
            else:
                cached = precomputes[offset + abs(wbits) - 1]
                if wbits < 0:
                    cached = cached.negate()
                p = p.add(cached)
        return p, f

    def multiply(self, scalar, affinePoint=None):
        n = normalizeScalar(scalar)
        if USE_ENDOMORPHISM:
            k1neg, k1, k2neg, k2 = splitScalarEndo(n)
            k1p, f1p = self.wNAF(k1, affinePoint)
            k2p, f2p = self.wNAF(k2, affinePoint)
            if k1neg:
                k1p = k1p.negate()
            if k2neg:
                k2p = k2p.negate()
            k2p = JacobianPoint(mod(k2p.x * CURVE.beta), k2p.y, k2p.z)
            point = k1p.add(k2p)
            fake = f1p.add(f2p)
        else:
            point, fake = self.wNAF(n, affinePoint)
        return JacobianPoint.normalizeZ([point, fake])[0]

    def toAffine(self, invZ=None):
        if invZ is None:
            invZ = invert(self.z)
        x, y, z = self.x, self.y, self.z
        iz1 = invZ
        iz2 = mod(iz1 * iz1)
        iz3 = mod(iz2 * iz1)
        ax = mod(x * iz2)
        ay = mod(y * iz3)
        zz = mod(z * iz1)
        if zz != _1n:
            raise ValueError('invZ was invalid')
        return Point(ax, ay)


JacobianPoint.BASE = JacobianPoint(CURVE.Gx, CURVE.Gy, _1n)
JacobianPoint.ZERO = JacobianPoint(_0n, _1n, _0n)
pointPrecomputes = weakref.WeakKeyDictionary()


class Point:
    _WINDOW_SIZE = None

    def __init__(self, x, y):
        self.x = x
        self.y = y

    def _setWindowSize(self, windowSize):
        self._WINDOW_SIZE = windowSize
        pointPrecomputes.pop(self, None)

    def hasEvenY(self):
        return self.y % _2n == _0n

    @staticmethod
    def fromCompressedHex(bytes_):
        isShort = len(bytes_) == 32
        x = bytesToNumber(bytes_ if isShort else bytes_[1:])
        if not isValidFieldElement(x):
            raise ValueError('Point is not on curve')
        y2 = weistrass(x)
        y = sqrtMod(y2)
        isYOdd = (y & _1n) == _1n
        if isShort:
            if isYOdd:
                y = mod(-y)
        else:
            isFirstByteOdd = (bytes_[0] & 1) == 1
            if isFirstByteOdd != isYOdd:
                y = mod(-y)
        point = Point(x, y)
        point.assertValidity()
        return point

    @staticmethod
    def fromUncompressedHex(bytes_):
        x = bytesToNumber(bytes_[1:33])
        y = bytesToNumber(bytes_[33:65])
        point = Point(x, y)
        point.assertValidity()
        return point

    @staticmethod
    def fromHex(hex):
        bytes_ = ensureBytes(hex)
        len_ = len(bytes_)
        header = bytes_[0]
        if len_ == 32 or (len_ == 33 and (header == 0x02 or header == 0x03)):
            return Point.fromCompressedHex(bytes_)
        if len_ == 65 and header == 0x04:
            return Point.fromUncompressedHex(bytes_)
        raise ValueError('Point.fromHex: received invalid point. Expected 32-33 compressed '
                         'bytes or 65 uncompressed bytes, not %d' % len_)

    @staticmethod
    def fromPrivateKey(privateKey):
        return Point.BASE.multiply(normalizePrivateKey(privateKey))

    @staticmethod
    def fromSignature(msgHash, signature, recovery):
        msgHash = ensureBytes(msgHash)
        h = truncateHash(msgHash)
        sig = normalizeSignature(signature)
        r, s = sig.r, sig.s
        if recovery != 0 and recovery != 1:
            raise ValueError('Cannot recover signature: invalid recovery bit')
        prefix = '03' if recovery & 1 else '02'
        R = Point.fromHex(prefix + numTo32bStr(r))
        n = CURVE.n
        rinv = invert(r, n)
        u1 = mod(-h * rinv, n)
        u2 = mod(s * rinv, n)
        Q = Point.BASE.multiplyAndAddUnsafe(R, u1, u2)
        if not Q:
            raise ValueError('Cannot recover signature: point at infinify')
        Q.assertValidity()
        return Q

    def toRawBytes(self, isCompressed=False):
        return hexToBytes(self.toHex(isCompressed))

    def toHex(self, isCompressed=False):
        x = numTo32bStr(self.x)
        if isCompressed:
            prefix = '02' if self.hasEvenY() else '03'
            return prefix + x
        else:
            return '04' + x + numTo32bStr(self.y)

    def toHexX(self):
        return self.toHex(True)[2:]

    def toRawX(self):
        return self.toRawBytes(True)[1:]

    def assertValidity(self):
        msg = 'Point is not on elliptic curve'
        x, y = self.x, self.y
        if not isValidFieldElement(x) or not isValidFieldElement(y):
            raise ValueError(msg)
        left = mod(y * y)
        right = weistrass(x)
        if mod(left - right) != _0n:
            raise ValueError(msg)

    def equals(self, other):
        return self.x == other.x and self.y == other.y

    def negate(self):
        return Point(self.x, mod(-self.y))

    def double(self):
        return JacobianPoint.fromAffine(self).double().toAffine()

    def add(self, other):
        return JacobianPoint.fromAffine(self).add(JacobianPoint.fromAffine(other)).toAffine()

    def subtract(self, other):
        return self.add(other.negate())

    def multiply(self, scalar):
        return JacobianPoint.fromAffine(self).multiply(scalar, self).toAffine()

    def multiplyAndAddUnsafe(self, Q, a, b):
        P = JacobianPoint.fromAffine(self)
        aP = (P.multiplyUnsafe(a) if a == _0n or a == _1n or self is not Point.BASE
              else P.multiply(a))
        bQ = JacobianPoint.fromAffine(Q).multiplyUnsafe(b)
        sum_ = aP.add(bQ)
        return None if sum_.equals(JacobianPoint.ZERO) else sum_.toAffine()


Point.BASE = Point(CURVE.Gx, CURVE.Gy)
Point.ZERO = Point(_0n, _0n)


def sliceDER(s):
    return '00' + s if int(s[0], 16) >= 8 else s


def parseDERInt(data):
    if len(data) < 2 or data[0] != 0x02:
        raise ValueError('Invalid signature integer tag: ' + bytesToHex(data))
    len_ = data[1]
    res = data[2:len_ + 2]
    if not len_ or len(res) != len_:
        raise ValueError('Invalid signature integer: wrong length')
    if res[0] == 0x00 and res[1] <= 0x7f:
        raise ValueError('Invalid signature integer: trailing length')
    return bytesToNumber(res), data[len_ + 2:]


def parseDERSignature(data):
    if len(data) < 2 or data[0] != 0x30:
        raise ValueError('Invalid signature tag: ' + bytesToHex(data))
    if data[1] != len(data) - 2:
        raise ValueError('Invalid signature: incorrect length')
    r, sBytes = parseDERInt(data[2:])
    s, rBytesLeft = parseDERInt(sBytes)
    if len(rBytesLeft):
        raise ValueError('Invalid signature: left bytes after parsing: ' + bytesToHex(rBytesLeft))
    return r, s


class Signature:
    def __init__(self, r, s):
        self.r = r
        self.s = s
        self.assertValidity()

    @staticmethod
    def fromCompact(hex):
        arr = isinstance(hex, bytearray)
        name = 'Signature.fromCompact'
        if not isinstance(hex, str) and not arr:
            raise TypeError(name + ': Expected string or Uint8Array')
        str_ = bytesToHex(hex) if arr else hex
        if len(str_) != 128:
            raise ValueError(name + ': Expected 64-byte hex')
        return Signature(hexToNumber(str_[0:64]), hexToNumber(str_[64:128]))

    @staticmethod
    def fromDER(hex):
        arr = isinstance(hex, bytearray)
        if not isinstance(hex, str) and not arr:
            raise TypeError('Signature.fromDER: Expected string or Uint8Array')
        r, s = parseDERSignature(hex if arr else hexToBytes(hex))
        return Signature(r, s)

    @staticmethod
    def fromHex(hex):
        return Signature.fromDER(hex)

    def assertValidity(self):
        if not isWithinCurveOrder(self.r):
            raise ValueError('Invalid Signature: r must be 0 < r < n')
        if not isWithinCurveOrder(self.s):
            raise ValueError('Invalid Signature: s must be 0 < s < n')

    def hasHighS(self):
        HALF = CURVE.n >> _1n
        return self.s > HALF

    def normalizeS(self):
        return Signature(self.r, CURVE.n - self.s) if self.hasHighS() else self

    def toDERRawBytes(self, isCompressed=False):
        return hexToBytes(self.toDERHex(isCompressed))

    def toDERHex(self, isCompressed=False):
        sHex = sliceDER(numberToHexUnpadded(self.s))
        if isCompressed:
            return sHex
        rHex = sliceDER(numberToHexUnpadded(self.r))
        rLen = numberToHexUnpadded(len(rHex) // 2)
        sLen = numberToHexUnpadded(len(sHex) // 2)
        length = numberToHexUnpadded(len(rHex) // 2 + len(sHex) // 2 + 4)
        return '30' + length + '02' + rLen + rHex + '02' + sLen + sHex

    def toRawBytes(self):
        return self.toDERRawBytes()

    def toHex(self):
        return self.toDERHex()

    def toCompactRawBytes(self):
        return hexToBytes(self.toCompactHex())

    def toCompactHex(self):
        return numTo32bStr(self.r) + numTo32bStr(self.s)


def concatBytes(*arrays):
    if not all(isinstance(b, bytearray) for b in arrays):
        raise ValueError('Uint8Array list expected')
    if len(arrays) == 1:
        return arrays[0]
    length = 0
    for arr in arrays:
        length += len(arr)
    result = bytearray(length)
    pad = 0
    for arr in arrays:
        result[pad:pad + len(arr)] = arr
        pad += len(arr)
    return result


hexes = ['%02x' % i for i in range(256)]


def bytesToHex(uint8a):
    if not isinstance(uint8a, bytearray):
        raise ValueError('Expected Uint8Array')
    hex = ''
    for b in uint8a:
        hex += hexes[b]
    return hex


POW_2_256 = 0x10000000000000000000000000000000000000000000000000000000000000000


def numTo32bStr(num):
    if not isinstance(num, int):
        raise ValueError('Expected bigint')
    if not (_0n <= num < POW_2_256):
        raise ValueError('Expected number < 2^256')
    return ('%x' % num).rjust(64, '0')


def numTo32b(num):
    b = hexToBytes(numTo32bStr(num))
    if len(b) != 32:
        raise ValueError('Error: expected 32 bytes')
    return b


def numberToHexUnpadded(num):
    hex = '%x' % num
    return '0' + hex if len(hex) & 1 else hex


def hexToNumber(hex):
    if not isinstance(hex, str):
        raise TypeError('hexToNumber: expected string, got ' + type(hex).__name__)
    return int('0x' + hex, 16)


def hexToBytes(hex):
    if not isinstance(hex, str):
        raise TypeError('hexToBytes: expected string, got ' + type(hex).__name__)
    if len(hex) % 2:
        raise ValueError('hexToBytes: received invalid unpadded hex%d' % len(hex))
    array = bytearray(len(hex) // 2)
    for i in range(len(array)):
        j = i * 2
        array[i] = int(hex[j:j + 2], 16)
    return array


def bytesToNumber(bytes_):
    return hexToNumber(bytesToHex(bytes_))


def ensureBytes(hex):
    return bytearray(hex) if isinstance(hex, bytearray) else hexToBytes(hex)


def normalizeScalar(num):
    if isinstance(num, int) and isWithinCurveOrder(num):
        return num
    raise TypeError('Expected valid private scalar: 0 < scalar < curve.n')


def mod(a, b=CURVE.P):
    # Python's % already gives the non-negative residue the JS computes from its remainder
    return a % b


def pow2(x, power):
    P = CURVE.P
    res = x
    while power > _0n:
        power -= 1
        res *= res
        res %= P
    return res


def sqrtMod(x):
    P = CURVE.P
    b2 = (x * x * x) % P
    b3 = (b2 * b2 * x) % P
    b6 = (pow2(b3, 3) * b3) % P
    b9 = (pow2(b6, 3) * b3) % P
    b11 = (pow2(b9, 2) * b2) % P
    b22 = (pow2(b11, 11) * b11) % P
    b44 = (pow2(b22, 22) * b22) % P
    b88 = (pow2(b44, 44) * b44) % P
    b176 = (pow2(b88, 88) * b88) % P
    b220 = (pow2(b176, 44) * b44) % P
    b223 = (pow2(b220, 3) * b3) % P
    t1 = (pow2(b223, 23) * b22) % P
    t2 = (pow2(t1, 6) * b2) % P
    return pow2(t2, 2)


def invert(number, modulo=CURVE.P):
    if number == _0n or modulo <= _0n:
        raise ValueError('invert: expected positive integers, got n=%d mod=%d' % (number, modulo))
    a = mod(number, modulo)
    b = modulo
    x, y, u, v = _0n, _1n, _1n, _0n
    while a != _0n:
        q = b // a
        r = b % a
        m = x - u * q
        n = y - v * q
        b, a, x, y, u, v = a, r, u, v, m, n
    gcd = b
    if gcd != _1n:
        raise ValueError('invert: does not exist')
    return mod(x, modulo)


def invertBatch(nums, p=CURVE.P):
    scratch = [None] * len(nums)
    acc = _1n
    for i, num in enumerate(nums):
        if num == _0n:
            continue
        scratch[i] = acc
        acc = mod(acc * num, p)
    acc = invert(acc, p)
    for i in range(len(nums) - 1, -1, -1):
        num = nums[i]
        if num == _0n:
            continue
        scratch[i] = mod(acc * scratch[i], p)
        acc = mod(acc * num, p)
    return scratch


def divNearest(a, b):
    # only ever given non-negative a, where BigInt's truncating / is Python's //
    return (a + b // _2n) // b


class ENDO:
    a1 = 0x3086d221a7d46bcde86c90e49284eb15
    b1 = -_1n * 0xe4437ed6010e88286f547fa90abfe4c3
    a2 = 0x114ca50f7a8e2f3f657c1108d9d44cfd8
    b2 = 0x3086d221a7d46bcde86c90e49284eb15
    POW_2_128 = 0x100000000000000000000000000000000


def splitScalarEndo(k):
    """(k1neg, k1, k2neg, k2)"""
    n = CURVE.n
    a1, b1, a2, b2, POW_2_128 = ENDO.a1, ENDO.b1, ENDO.a2, ENDO.b2, ENDO.POW_2_128
    c1 = divNearest(b2 * k, n)
    c2 = divNearest(-b1 * k, n)
    k1 = mod(k - c1 * a1 - c2 * a2, n)
    k2 = mod(-c1 * b1 - c2 * b2, n)
    k1neg = k1 > POW_2_128
    k2neg = k2 > POW_2_128
    if k1neg:
        k1 = n - k1
    if k2neg:
        k2 = n - k2
    if k1 > POW_2_128 or k2 > POW_2_128:
        raise ValueError('splitScalarEndo: Endomorphism failed, k=%d' % k)
    return k1neg, k1, k2neg, k2


def truncateHash(hash):
    n = CURVE.n
    byteLength = len(hash)
    delta = byteLength * 8 - 256
    h = bytesToNumber(hash)
    if delta > 0:
        h = h >> delta
    if h >= n:
        h -= n
    return h


_sha256Sync = None
_hmacSha256Sync = None


class HmacDrbg:
    def __init__(self):
        self.v = bytearray([1] * 32)
        self.k = bytearray(32)
        self.counter = 0

    def hmac(self, *values):
        return utils_hmacSha256(self.k, *values)

    def hmacSync(self, *values):
        return _hmacSha256Sync(self.k, *values)

    def checkSync(self):
        if not callable(_hmacSha256Sync):
            raise ShaError('hmacSha256Sync needs to be set')

    def incr(self):
        if self.counter >= 1000:
            raise ValueError('Tried 1,000 k values for sign(), all were invalid')
        self.counter += 1

    async def reseed(self, seed=None):
        if seed is None:
            seed = bytearray()
        self.k = await self.hmac(self.v, bytearray([0x00]), seed)
        self.v = await self.hmac(self.v)
        if len(seed) == 0:
            return
        self.k = await self.hmac(self.v, bytearray([0x01]), seed)
        self.v = await self.hmac(self.v)

    def reseedSync(self, seed=None):
        if seed is None:
            seed = bytearray()
        self.checkSync()
        self.k = self.hmacSync(self.v, bytearray([0x00]), seed)
        self.v = self.hmacSync(self.v)
        if len(seed) == 0:
            return
        self.k = self.hmacSync(self.v, bytearray([0x01]), seed)
        self.v = self.hmacSync(self.v)

    async def generate(self):
        self.incr()
        self.v = await self.hmac(self.v)
        return self.v

    def generateSync(self):
        self.checkSync()
        self.incr()
        self.v = self.hmacSync(self.v)
        return self.v


def isWithinCurveOrder(num):
    return _0n < num < CURVE.n


def isValidFieldElement(num):
    return _0n < num < CURVE.P


def kmdToSig(kBytes, m, d):
    """(sig, recovery), or None for a k to throw away"""
    k = bytesToNumber(kBytes)
    if not isWithinCurveOrder(k):
        return None
    n = CURVE.n
    q = Point.BASE.multiply(k)
    r = mod(q.x, n)
    if r == _0n:
        return None
    s = mod(invert(k, n) * mod(m + d * r, n), n)
    if s == _0n:
        return None
    sig = Signature(r, s)
    recovery = (0 if q.x == sig.r else 2) | (q.y & _1n)
    return sig, recovery


def normalizePrivateKey(key):
    if isinstance(key, int):
        num = key
    elif isinstance(key, str):
        if len(key) != 64:
            raise ValueError('Expected 32 bytes of private key')
        num = hexToNumber(key)
    elif isinstance(key, bytearray):
        if len(key) != 32:
            raise ValueError('Expected 32 bytes of private key')
        num = bytesToNumber(key)
    else:
        raise TypeError('Expected valid private key')
    if not isWithinCurveOrder(num):
        raise ValueError('Expected private key: 0 < key < n')
    return num


def normalizePublicKey(publicKey):
    if isinstance(publicKey, Point):
        publicKey.assertValidity()
        return publicKey
    else:
        return Point.fromHex(publicKey)


def normalizeSignature(signature):
    if isinstance(signature, Signature):
        signature.assertValidity()
        return signature
    try:
        return Signature.fromDER(signature)
    except Exception:
        return Signature.fromCompact(signature)


def getPublicKey(privateKey, isCompressed=False):
    return Point.fromPrivateKey(privateKey).toRawBytes(isCompressed)


def recoverPublicKey(msgHash, signature, recovery, isCompressed=False):
    return Point.fromSignature(msgHash, signature, recovery).toRawBytes(isCompressed)


def isProbPub(item):
    arr = isinstance(item, bytearray)
    str_ = isinstance(item, str)
    len_ = (arr or str_) and len(item)
    if arr:
        return len_ == 33 or len_ == 65
    if str_:
        return len_ == 66 or len_ == 130
    if isinstance(item, Point):
        return True
    return False


def getSharedSecret(privateA, publicB, isCompressed=False):
    if isProbPub(privateA):
        raise TypeError('getSharedSecret: first arg must be private key')
    if not isProbPub(publicB):
        raise TypeError('getSharedSecret: second arg must be public key')
    b = normalizePublicKey(publicB)
    b.assertValidity()
    return b.multiply(normalizePrivateKey(privateA)).toRawBytes(isCompressed)


def bits2int(bytes_):
    slice_ = bytes_[0:32] if len(bytes_) > 32 else bytes_
    return bytesToNumber(slice_)


def bits2octets(bytes_):
    z1 = bits2int(bytes_)
    z2 = mod(z1, CURVE.n)
    return int2octets(z1 if z2 < _0n else z2)


def int2octets(num):
    return numTo32b(num)


def initSigArgs(msgHash, privateKey, extraEntropy):
    """(seed, m, d)"""
    if msgHash is None:
        raise ValueError('sign: expected valid message hash, not "%s"' % msgHash)
    h1 = ensureBytes(msgHash)
    d = normalizePrivateKey(privateKey)
    seedArgs = [int2octets(d), bits2octets(h1)]
    if extraEntropy is not None:
        if extraEntropy is True:
            extraEntropy = utils_randomBytes(32)
        e = ensureBytes(extraEntropy)
        if len(e) != 32:
            raise ValueError('sign: Expected 32 bytes of extra data')
        seedArgs.append(e)
    seed = concatBytes(*seedArgs)
    m = bits2int(h1)
    return seed, m, d


def finalizeSig(recSig, opts):
    sig, recovery = recSig
    o = {'canonical': True, 'der': True}
    o.update(opts)
    canonical, der, recovered = o['canonical'], o['der'], o.get('recovered')
    if canonical and sig.hasHighS():
        sig = sig.normalizeS()
        recovery ^= 1
    hashed = sig.toDERRawBytes() if der else sig.toCompactRawBytes()
    return [hashed, recovery] if recovered else hashed


async def sign(msgHash, privKey, opts=None):
    opts = opts or {}
    seed, m, d = initSigArgs(msgHash, privKey, opts.get('extraEntropy'))
    drbg = HmacDrbg()
    await drbg.reseed(seed)
    while True:
        sig = kmdToSig(await drbg.generate(), m, d)
        if sig:
            break
        await drbg.reseed()
    return finalizeSig(sig, opts)


def signSync(msgHash, privKey, opts=None):
    opts = opts or {}
    seed, m, d = initSigArgs(msgHash, privKey, opts.get('extraEntropy'))
    drbg = HmacDrbg()
    drbg.reseedSync(seed)
    while True:
        sig = kmdToSig(drbg.generateSync(), m, d)
        if sig:
            break
        drbg.reseedSync()
    return finalizeSig(sig, opts)


vopts = {'strict': True}


def verify(signature, msgHash, publicKey, opts=vopts):
    try:
        sig = normalizeSignature(signature)
        msgHash = ensureBytes(msgHash)
    except Exception:
        return False
    r, s = sig.r, sig.s
    if opts.get('strict') and sig.hasHighS():
        return False
    h = truncateHash(msgHash)
    try:
        P = normalizePublicKey(publicKey)
    except Exception:
        return False
    n = CURVE.n
    sinv = invert(s, n)
    u1 = mod(h * sinv, n)
    u2 = mod(r * sinv, n)
    R = Point.BASE.multiplyAndAddUnsafe(P, u1, u2)
    if not R:
        return False
    v = mod(R.x, n)
    return v == r


def schnorrChallengeFinalize(ch):
    return mod(bytesToNumber(ch), CURVE.n)


class SchnorrSignature:
    def __init__(self, r, s):
        self.r = r
        self.s = s
        self.assertValidity()

    @staticmethod
    def fromHex(hex):
        bytes_ = ensureBytes(hex)
        if len(bytes_) != 64:
            raise TypeError('SchnorrSignature.fromHex: expected 64 bytes, not %d' % len(bytes_))
        r = bytesToNumber(bytes_[0:32])
        s = bytesToNumber(bytes_[32:64])
        return SchnorrSignature(r, s)

    def assertValidity(self):
        if not isValidFieldElement(self.r) or not isWithinCurveOrder(self.s):
            raise ValueError('Invalid signature')

    def toHex(self):
        return numTo32bStr(self.r) + numTo32bStr(self.s)

    def toRawBytes(self):
        return hexToBytes(self.toHex())


def schnorrGetPublicKey(privateKey):
    return Point.fromPrivateKey(privateKey).toRawX()


class InternalSchnorrSignature:
    def __init__(self, message, privateKey, auxRand=None):
        if auxRand is None:
            auxRand = utils_randomBytes()
        if message is None:
            raise TypeError('sign: Expected valid message, not "%s"' % message)
        self.m = ensureBytes(message)
        _, scalar, x = self.getScalar(normalizePrivateKey(privateKey))
        self.px = x
        self.d = scalar
        self.rand = ensureBytes(auxRand)
        if len(self.rand) != 32:
            raise TypeError('sign: Expected 32 bytes of aux randomness')

    def getScalar(self, priv):
        """(point, scalar, x)"""
        point = Point.fromPrivateKey(priv)
        scalar = priv if point.hasEvenY() else CURVE.n - priv
        return point, scalar, point.toRawX()

    def initNonce(self, d, t0h):
        return numTo32b(d ^ bytesToNumber(t0h))

    def finalizeNonce(self, k0h):
        k0 = mod(bytesToNumber(k0h), CURVE.n)
        if k0 == _0n:
            raise ValueError('sign: Creation of signature failed. k is zero')
        R, k, rx = self.getScalar(k0)
        return R, rx, k

    def finalizeSig(self, R, k, e, d):
        return SchnorrSignature(R.x, mod(k + e * d, CURVE.n)).toRawBytes()

    def error(self):
        raise ValueError('sign: Invalid signature produced')

    async def calc(self):
        m, d, px, rand = self.m, self.d, self.px, self.rand
        tag = utils_taggedHash
        t = self.initNonce(d, await tag(TAGS['aux'], rand))
        R, rx, k = self.finalizeNonce(await tag(TAGS['nonce'], t, px, m))
        e = schnorrChallengeFinalize(await tag(TAGS['challenge'], rx, px, m))
        sig = self.finalizeSig(R, k, e, d)
        if not (await schnorrVerify(sig, m, px)):
            self.error()
        return sig

    def calcSync(self):
        m, d, px, rand = self.m, self.d, self.px, self.rand
        tag = utils_taggedHashSync
        t = self.initNonce(d, tag(TAGS['aux'], rand))
        R, rx, k = self.finalizeNonce(tag(TAGS['nonce'], t, px, m))
        e = schnorrChallengeFinalize(tag(TAGS['challenge'], rx, px, m))
        sig = self.finalizeSig(R, k, e, d)
        if not schnorrVerifySync(sig, m, px):
            self.error()
        return sig


async def schnorrSign(msg, privKey, auxRand=None):
    return await InternalSchnorrSignature(msg, privKey, auxRand).calc()


def schnorrSignSync(msg, privKey, auxRand=None):
    return InternalSchnorrSignature(msg, privKey, auxRand).calcSync()


def initSchnorrVerify(signature, message, publicKey):
    """(r, s, m, P)"""
    raw = isinstance(signature, SchnorrSignature)
    sig = signature if raw else SchnorrSignature.fromHex(signature)
    if raw:
        sig.assertValidity()
    return sig.r, sig.s, ensureBytes(message), normalizePublicKey(publicKey)


def finalizeSchnorrVerify(r, P, s, e):
    R = Point.BASE.multiplyAndAddUnsafe(P, normalizePrivateKey(s), mod(-e, CURVE.n))
    if not R or not R.hasEvenY() or R.x != r:
        return False
    return True


async def schnorrVerify(signature, message, publicKey):
    try:
        r, s, m, P = initSchnorrVerify(signature, message, publicKey)
        e = schnorrChallengeFinalize(
            await utils_taggedHash(TAGS['challenge'], numTo32b(r), P.toRawX(), m))
        return finalizeSchnorrVerify(r, P, s, e)
    except Exception:
        return False


def schnorrVerifySync(signature, message, publicKey):
    try:
        r, s, m, P = initSchnorrVerify(signature, message, publicKey)
        e = schnorrChallengeFinalize(
            utils_taggedHashSync(TAGS['challenge'], numTo32b(r), P.toRawX(), m))
        return finalizeSchnorrVerify(r, P, s, e)
    except ShaError:
        raise
    except Exception:
        return False


class schnorr:
    Signature = SchnorrSignature
    getPublicKey = staticmethod(schnorrGetPublicKey)
    sign = staticmethod(schnorrSign)
    verify = staticmethod(schnorrVerify)
    signSync = staticmethod(schnorrSignSync)
    verifySync = staticmethod(schnorrVerifySync)


Point.BASE._setWindowSize(8)
TAGS = {
    'challenge': 'BIP0340/challenge',
    'aux': 'BIP0340/aux',
    'nonce': 'BIP0340/nonce',
}
TAGGED_HASH_PREFIXES = {}  # kept across iterations, as in the JS


def utils_hashToPrivateKey(hash):
    hash = ensureBytes(hash)
    if len(hash) < 40 or len(hash) > 1024:
        raise ValueError('Expected 40-1024 bytes of private key as per FIPS 186')
    num = mod(bytesToNumber(hash), CURVE.n - _1n) + _1n
    return numTo32b(num)


def utils_randomBytes(bytesLength=32):
    return get_random_values(bytearray(bytesLength))


def utils_randomPrivateKey():
    return utils_hashToPrivateKey(utils_randomBytes(40))


async def utils_sha256(*messages):
    return bytearray(await web_digest_sha256(concatBytes(*messages)))


async def utils_hmacSha256(key, *messages):
    ckey = await web_import_hmac_key(key)
    message = concatBytes(*messages)
    return bytearray(await web_sign_hmac(ckey, message))


async def utils_taggedHash(tag, *messages):
    tagP = TAGGED_HASH_PREFIXES.get(tag)
    if tagP is None:
        tagH = await utils_sha256(bytearray(ord(c) for c in tag))
        tagP = concatBytes(tagH, tagH)
        TAGGED_HASH_PREFIXES[tag] = tagP
    return await utils_sha256(tagP, *messages)


def utils_taggedHashSync(tag, *messages):
    if not callable(_sha256Sync):
        raise ShaError('sha256Sync is undefined, you need to set it')
    tagP = TAGGED_HASH_PREFIXES.get(tag)
    if tagP is None:
        tagH = _sha256Sync(bytearray(ord(c) for c in tag))
        tagP = concatBytes(tagH, tagH)
        TAGGED_HASH_PREFIXES[tag] = tagP
    return _sha256Sync(tagP, *messages)


def utils_precompute(windowSize=8, point=Point.BASE):
    cached = point if point is Point.BASE else Point(point.x, point.y)
    cached._setWindowSize(windowSize)
    cached.multiply(_3n)
    return cached


def set_sha256Sync(val):
    """utils.sha256Sync's setter: only the first assignment sticks"""
    global _sha256Sync
    if not _sha256Sync:
        _sha256Sync = val


def set_hmacSha256Sync(val):
    global _hmacSha256Sync
    if not _hmacSha256Sync:
        _hmacSha256Sync = val


# ---- the benchmark (noble-secp256k1-bundle.js's last module) ----

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'noble_secp256k1_data')
with open(os.path.join(DATA, 'points.txt')) as f:
    points = [a for a in f.read().split('\n') if a][0:1000]

# @noble/hashes' sha256 and hmac for the sync API
set_sha256Sync(lambda *msgs: bytearray(hashlib.sha256(bytes(concatBytes(*msgs))).digest()))
set_hmacSha256Sync(lambda key, *msgs: bytearray(
    hmac.new(bytes(key), bytes(concatBytes(*msgs)), hashlib.sha256).digest()))


def hx(v):
    """a result as the reference run records it"""
    if isinstance(v, bytearray):
        return bytesToHex(v)
    if isinstance(v, (bool, int)):
        return v
    return v.toHex()


async def runNobleBenchmark():
    """one JetStream iteration; the last result of each loop and some inputs to later ones"""
    windowSize = 8
    x = 2
    R = []

    utils_precompute(windowSize)

    for i in range(10 * x):
        v = getPublicKey(utils_randomPrivateKey())
    R.append(hx(v))

    priv = 'f6fc7fd5acaf8603709160d203253d5cd17daa307483877ad811ec8411df56d2'
    pub = getPublicKey(priv, False)
    priv2 = '2e63f49054e1e44ccc2e6ef6ce387936efb16158f89cc302a2426e0b7fd66f66'
    pub2 = getPublicKey(priv2, False)
    msg = 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef'
    signature = await sign(msg, priv)

    for i in range(5 * x):
        v = await sign(msg, priv)
    R.append(hx(v))
    for i in range(10 * x):
        v = signSync(msg, priv)
    R.append(hx(v))
    for i in range(2 * x):
        v = verify(signature, msg, pub)
    R.append(v)

    rsig, reco = await sign(msg, priv, {'canonical': True, 'recovered': True})
    for i in range(2 * x):
        v = recoverPublicKey(msg, rsig, reco)
    R.append(hx(v))
    for i in range(2 * x):
        v = getSharedSecret(priv, pub2)
    R.append(hx(v))

    R.extend([hx(pub), hx(pub2), hx(signature), hx(rsig), reco])
    pub2Pre = utils_precompute(windowSize, Point.fromHex(pub2))
    for i in range(10 * x):
        v = getSharedSecret(priv, pub2Pre)
    R.append(hx(v))

    # the JS's loop bumps i in its body as well, so it decodes every other point of 40
    for i in range(0, 20 * x, 2):
        p = points[i % len(points)]
        R.append(hx(Point.fromHex(p)))

    smsg = '0000000000000000000000000000000000000000000000000000000000000000'
    spri = '0000000000000000000000000000000000000000000000000000000000000003'
    for i in range(x):
        v = await schnorr.sign(smsg, spri)
    R.append(hx(v))

    spub = Point.fromPrivateKey(spri)
    ssig = await schnorr.sign(smsg, spri)
    R.extend([hx(spub), hx(ssig)])
    for i in range(2 * x):
        v = await schnorr.verify(ssig, smsg, spub)
    R.append(v)
    return R


def run_coroutine(coro):
    """run a coroutine that never really waits (the web crypto stand-in answers at once), as
    the JS's promises all settle in the same turn"""
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value
    raise RuntimeError('coroutine suspended')


def run_one_iteration():
    rng.reset()
    return run_coroutine(runNobleBenchmark())


with open(os.path.join(DATA, 'expected.txt')) as f:
    # from the JS run (node, JetStream's seeded Math.random), one result a line
    EXPECTED = [True if s == 'true' else False if s == 'false' else int(s) if s.isdigit()
                else s for s in f.read().split()]


def check(result):
    if result != EXPECTED:
        raise AssertionError('noble-secp256k1: got %r' % (result,))


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ('secp256k1 keys, ECDSA, ECDH and Schnorr with big '
                                      'integers (JetStream 3 bigint-noble-secp256k1)')
    runner.bench_time_func('noble_secp256k1', bench)
