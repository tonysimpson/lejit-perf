"""
Ed25519 and friends with big integers: noble-ed25519's twisted Edwards point arithmetic in
extended coordinates, wNAF multiplication with an 8-bit precomputed window for the base point,
field inversion by the extended Euclidean algorithm and square roots by an addition chain. An
iteration rebuilds the base point's window table, then makes public keys, signs, verifies,
decodes points, maps hashes to Ristretto points, does X25519 scalar multiplications (Montgomery
ladder) and shared secrets, then the sync API's keys, signatures and verifies.

Python port of JetStream 3's bigint-noble-ed25519 (workloads/bigint/noble-ed25519-bundle.js and
noble-benchmark.js), originally noble-ed25519 1.7 by Paul Miller (MIT), with JetStream's web
crypto stand-in (random bytes from its seeded Math.random); SHA-512 is hashlib's, as the JS uses
its bundled hash. Licence in licenses/noble_ed25519.txt
"""
import hashlib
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


def get_random_values(array):
    """web-crypto-sham's crypto.getRandomValues: four bytes from each Math.random()"""
    r = 0
    for i in range(len(array)):
        if (i & 0x03) == 0:
            r = int(rng.random() * 0x100000000)
        array[i] = (r >> ((i & 0x03) << 3)) & 0xff
    return array


async def web_digest_sha512(data):
    """web-crypto-sham's crypto.subtle.digest('SHA-512', data)"""
    return hashlib.sha512(bytes(data)).digest()


# ---- noble-ed25519 ----

_0n = 0
_1n = 1
_2n = 2
CU_O = 7237005577332262213973186563042994240857116359379907606001950938285454250989


class CURVE:
    a = -1
    d = 37095705934669439343138083508754565189542113879843219016388785533085940283555
    P = 57896044618658097711785492504343953926634992332820282019728792003956564819949
    l = CU_O
    n = CU_O
    h = 8
    Gx = 15112221349535400772501151409588531511454012693041857206046113283949847762202
    Gy = 46316835694926478169428394003475163141307993866256225615783033603165251855960


POW_2_256 = 0x10000000000000000000000000000000000000000000000000000000000000000
SQRT_M1 = 19681161376707505956807079304988542015446066515923890162744021073123829784752
SQRT_D = 6853475219497561581579357271197624642482790079785650197046958215289687604742
SQRT_AD_MINUS_ONE = 25063068953384623474111414158702152701244531502492656460079210482610430750235
INVSQRT_A_MINUS_D = 54469307008909316920995813868745141605393597292927456921205312896311721017578
ONE_MINUS_D_SQ = 1159843021668779879193775521855586647937357759715417654439879720876111806838
D_MINUS_ONE_SQ = 40440834346308536858101042469323190826248399146238708352240133220865137265952


class ExtendedPoint:
    def __init__(self, x, y, z, t):
        self.x = x
        self.y = y
        self.z = z
        self.t = t

    @staticmethod
    def fromAffine(p):
        if not isinstance(p, Point):
            raise TypeError('ExtendedPoint#fromAffine: expected Point')
        if p.equals(Point.ZERO):
            return ExtendedPoint.ZERO
        return ExtendedPoint(p.x, p.y, _1n, mod(p.x * p.y))

    @staticmethod
    def toAffineBatch(points):
        toInv = invertBatch([p.z for p in points])
        return [p.toAffine(toInv[i]) for i, p in enumerate(points)]

    @staticmethod
    def normalizeZ(points):
        return [ExtendedPoint.fromAffine(p) for p in ExtendedPoint.toAffineBatch(points)]

    def equals(self, other):
        assertExtPoint(other)
        X1, Y1, Z1 = self.x, self.y, self.z
        X2, Y2, Z2 = other.x, other.y, other.z
        X1Z2 = mod(X1 * Z2)
        X2Z1 = mod(X2 * Z1)
        Y1Z2 = mod(Y1 * Z2)
        Y2Z1 = mod(Y2 * Z1)
        return X1Z2 == X2Z1 and Y1Z2 == Y2Z1

    def negate(self):
        return ExtendedPoint(mod(-self.x), self.y, self.z, mod(-self.t))

    def double(self):
        X1, Y1, Z1 = self.x, self.y, self.z
        a = CURVE.a
        A = mod(X1 * X1)
        B = mod(Y1 * Y1)
        C = mod(_2n * mod(Z1 * Z1))
        D = mod(a * A)
        x1y1 = X1 + Y1
        E = mod(mod(x1y1 * x1y1) - A - B)
        G = D + B
        F = G - C
        H = D - B
        X3 = mod(E * F)
        Y3 = mod(G * H)
        T3 = mod(E * H)
        Z3 = mod(F * G)
        return ExtendedPoint(X3, Y3, Z3, T3)

    def add(self, other):
        assertExtPoint(other)
        X1, Y1, Z1, T1 = self.x, self.y, self.z, self.t
        X2, Y2, Z2, T2 = other.x, other.y, other.z, other.t
        A = mod((Y1 - X1) * (Y2 + X2))
        B = mod((Y1 + X1) * (Y2 - X2))
        F = mod(B - A)
        if F == _0n:
            return self.double()
        C = mod(Z1 * _2n * T2)
        D = mod(T1 * _2n * Z2)
        E = D + C
        G = B + A
        H = D - C
        X3 = mod(E * F)
        Y3 = mod(G * H)
        T3 = mod(E * H)
        Z3 = mod(F * G)
        return ExtendedPoint(X3, Y3, Z3, T3)

    def subtract(self, other):
        return self.add(other.negate())

    def precomputeWindow(self, W):
        windows = 1 + 256 // W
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
        if not affinePoint and self.equals(ExtendedPoint.BASE):
            affinePoint = Point.BASE
        W = (affinePoint and affinePoint._WINDOW_SIZE) or 1
        if 256 % W:
            raise ValueError('Point#wNAF: Invalid precomputation window, must be power of 2')
        precomputes = affinePoint and pointPrecomputes.get(affinePoint)
        if not precomputes:
            precomputes = self.precomputeWindow(W)
            if affinePoint and W != 1:
                precomputes = ExtendedPoint.normalizeZ(precomputes)
                pointPrecomputes[affinePoint] = precomputes
        p = ExtendedPoint.ZERO
        f = ExtendedPoint.ZERO
        windows = 1 + 256 // W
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
        return ExtendedPoint.normalizeZ([p, f])[0]

    def multiply(self, scalar, affinePoint=None):
        return self.wNAF(normalizeScalar(scalar, CURVE.l), affinePoint)

    def multiplyUnsafe(self, scalar):
        n = normalizeScalar(scalar, CURVE.l, False)
        G = ExtendedPoint.BASE
        P0 = ExtendedPoint.ZERO
        if n == _0n:
            return P0
        if self.equals(P0) or n == _1n:
            return self
        if self.equals(G):
            return self.wNAF(n)
        p = P0
        d = self
        while n > _0n:
            if n & _1n:
                p = p.add(d)
            d = d.double()
            n >>= _1n
        return p

    def isSmallOrder(self):
        return self.multiplyUnsafe(CURVE.h).equals(ExtendedPoint.ZERO)

    def isTorsionFree(self):
        return self.multiplyUnsafe(CURVE.l).equals(ExtendedPoint.ZERO)

    def toAffine(self, invZ=None):
        if invZ is None:
            invZ = invert(self.z)
        x, y, z = self.x, self.y, self.z
        ax = mod(x * invZ)
        ay = mod(y * invZ)
        zz = mod(z * invZ)
        if zz != _1n:
            raise ValueError('invZ was invalid')
        return Point(ax, ay)


ExtendedPoint.BASE = ExtendedPoint(CURVE.Gx, CURVE.Gy, _1n, CURVE.Gx * CURVE.Gy % CURVE.P)
ExtendedPoint.ZERO = ExtendedPoint(_0n, _1n, _1n, _0n)


def assertExtPoint(other):
    if not isinstance(other, ExtendedPoint):
        raise TypeError('ExtendedPoint expected')


def assertRstPoint(other):
    if not isinstance(other, RistrettoPoint):
        raise TypeError('RistrettoPoint expected')


class RistrettoPoint:
    def __init__(self, ep):
        self.ep = ep

    @staticmethod
    def calcElligatorRistrettoMap(r0):
        d = CURVE.d
        r = mod(SQRT_M1 * r0 * r0)
        Ns = mod((r + _1n) * ONE_MINUS_D_SQ)
        c = -1
        D = mod((c - d * r) * mod(r + d))
        Ns_D_is_sq, s = uvRatio(Ns, D)
        s_ = mod(s * r0)
        if not edIsNegative(s_):
            s_ = mod(-s_)
        if not Ns_D_is_sq:
            s = s_
        if not Ns_D_is_sq:
            c = r
        Nt = mod(c * (r - _1n) * D_MINUS_ONE_SQ - D)
        s2 = s * s
        W0 = mod((s + s) * D)
        W1 = mod(Nt * SQRT_AD_MINUS_ONE)
        W2 = mod(_1n - s2)
        W3 = mod(_1n + s2)
        return ExtendedPoint(mod(W0 * W3), mod(W2 * W1), mod(W1 * W3), mod(W0 * W2))

    @staticmethod
    def hashToCurve(hex):
        hex = ensureBytes(hex, 64)
        r1 = bytes255ToNumberLE(hex[0:32])
        R1 = RistrettoPoint.calcElligatorRistrettoMap(r1)
        r2 = bytes255ToNumberLE(hex[32:64])
        R2 = RistrettoPoint.calcElligatorRistrettoMap(r2)
        return RistrettoPoint(R1.add(R2))

    @staticmethod
    def fromHex(hex):
        hex = ensureBytes(hex, 32)
        a, d = CURVE.a, CURVE.d
        emsg = 'RistrettoPoint.fromHex: the hex is not valid encoding of RistrettoPoint'
        s = bytes255ToNumberLE(hex)
        if not equalBytes(numberTo32BytesLE(s), hex) or edIsNegative(s):
            raise ValueError(emsg)
        s2 = mod(s * s)
        u1 = mod(_1n + a * s2)
        u2 = mod(_1n - a * s2)
        u1_2 = mod(u1 * u1)
        u2_2 = mod(u2 * u2)
        v = mod(a * d * u1_2 - u2_2)
        isValid, I = invertSqrt(mod(v * u2_2))
        Dx = mod(I * u2)
        Dy = mod(I * Dx * v)
        x = mod((s + s) * Dx)
        if edIsNegative(x):
            x = mod(-x)
        y = mod(u1 * Dy)
        t = mod(x * y)
        if not isValid or edIsNegative(t) or y == _0n:
            raise ValueError(emsg)
        return RistrettoPoint(ExtendedPoint(x, y, _1n, t))

    def toRawBytes(self):
        x, y, z, t = self.ep.x, self.ep.y, self.ep.z, self.ep.t
        u1 = mod(mod(z + y) * mod(z - y))
        u2 = mod(x * y)
        u2sq = mod(u2 * u2)
        _, invsqrt = invertSqrt(mod(u1 * u2sq))
        D1 = mod(invsqrt * u1)
        D2 = mod(invsqrt * u2)
        zInv = mod(D1 * D2 * t)
        if edIsNegative(t * zInv):
            _x = mod(y * SQRT_M1)
            _y = mod(x * SQRT_M1)
            x = _x
            y = _y
            D = mod(D1 * INVSQRT_A_MINUS_D)
        else:
            D = D2
        if edIsNegative(x * zInv):
            y = mod(-y)
        s = mod((z - y) * D)
        if edIsNegative(s):
            s = mod(-s)
        return numberTo32BytesLE(s)

    def toHex(self):
        return bytesToHex(self.toRawBytes())

    def equals(self, other):
        assertRstPoint(other)
        a = self.ep
        b = other.ep
        one = mod(a.x * b.y) == mod(a.y * b.x)
        two = mod(a.y * b.y) == mod(a.x * b.x)
        return one or two

    def add(self, other):
        assertRstPoint(other)
        return RistrettoPoint(self.ep.add(other.ep))

    def subtract(self, other):
        assertRstPoint(other)
        return RistrettoPoint(self.ep.subtract(other.ep))

    def multiply(self, scalar):
        return RistrettoPoint(self.ep.multiply(scalar))

    def multiplyUnsafe(self, scalar):
        return RistrettoPoint(self.ep.multiplyUnsafe(scalar))


RistrettoPoint.BASE = RistrettoPoint(ExtendedPoint.BASE)
RistrettoPoint.ZERO = RistrettoPoint(ExtendedPoint.ZERO)
pointPrecomputes = weakref.WeakKeyDictionary()


class Point:
    _WINDOW_SIZE = None

    def __init__(self, x, y):
        self.x = x
        self.y = y

    def _setWindowSize(self, windowSize):
        self._WINDOW_SIZE = windowSize
        pointPrecomputes.pop(self, None)

    @staticmethod
    def fromHex(hex, strict=True):
        d, P = CURVE.d, CURVE.P
        hex = ensureBytes(hex, 32)
        normed = bytearray(hex)
        normed[31] = hex[31] & ~0x80
        y = bytesToNumberLE(normed)
        if strict and y >= P:
            raise ValueError('Expected 0 < hex < P')
        if not strict and y >= POW_2_256:
            raise ValueError('Expected 0 < hex < 2**256')
        y2 = mod(y * y)
        u = mod(y2 - _1n)
        v = mod(d * y2 + _1n)
        isValid, x = uvRatio(u, v)
        if not isValid:
            raise ValueError('Point.fromHex: invalid y coordinate')
        isXOdd = (x & _1n) == _1n
        isLastByteOdd = (hex[31] & 0x80) != 0
        if isLastByteOdd != isXOdd:
            x = mod(-x)
        return Point(x, y)

    @staticmethod
    async def fromPrivateKey(privateKey):
        return (await getExtendedPublicKey(privateKey))['point']

    def toRawBytes(self):
        bytes_ = numberTo32BytesLE(self.y)
        bytes_[31] |= 0x80 if self.x & _1n else 0
        return bytes_

    def toHex(self):
        return bytesToHex(self.toRawBytes())

    def toX25519(self):
        y = self.y
        u = mod((_1n + y) * invert(_1n - y))
        return numberTo32BytesLE(u)

    def isTorsionFree(self):
        return ExtendedPoint.fromAffine(self).isTorsionFree()

    def equals(self, other):
        return self.x == other.x and self.y == other.y

    def negate(self):
        return Point(mod(-self.x), self.y)

    def add(self, other):
        return ExtendedPoint.fromAffine(self).add(ExtendedPoint.fromAffine(other)).toAffine()

    def subtract(self, other):
        return self.add(other.negate())

    def multiply(self, scalar):
        return ExtendedPoint.fromAffine(self).multiply(scalar, self).toAffine()


Point.BASE = Point(CURVE.Gx, CURVE.Gy)
Point.ZERO = Point(_0n, _1n)


class Signature:
    def __init__(self, r, s):
        self.r = r
        self.s = s
        self.assertValidity()

    @staticmethod
    def fromHex(hex):
        bytes_ = ensureBytes(hex, 64)
        r = Point.fromHex(bytes_[0:32], False)
        s = bytesToNumberLE(bytes_[32:64])
        return Signature(r, s)

    def assertValidity(self):
        if not isinstance(self.r, Point):
            raise ValueError('Expected Point instance')
        normalizeScalar(self.s, CURVE.l, False)
        return self

    def toRawBytes(self):
        u8 = bytearray(64)
        u8[0:32] = self.r.toRawBytes()
        u8[32:64] = numberTo32BytesLE(self.s)
        return u8

    def toHex(self):
        return bytesToHex(self.toRawBytes())


def concatBytes(*arrays):
    if not all(isinstance(a, bytearray) for a in arrays):
        raise ValueError('Expected Uint8Array list')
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
        raise ValueError('Uint8Array expected')
    hex = ''
    for b in uint8a:
        hex += hexes[b]
    return hex


def hexToBytes(hex):
    if not isinstance(hex, str):
        raise TypeError('hexToBytes: expected string, got ' + type(hex).__name__)
    if len(hex) % 2:
        raise ValueError('hexToBytes: received invalid unpadded hex')
    array = bytearray(len(hex) // 2)
    for i in range(len(array)):
        j = i * 2
        array[i] = int(hex[j:j + 2], 16)
    return array


def numberTo32BytesBE(num):
    length = 32
    hex = ('%x' % num).rjust(length * 2, '0')
    return hexToBytes(hex)


def numberTo32BytesLE(num):
    b = numberTo32BytesBE(num)
    b.reverse()
    return b


def edIsNegative(num):
    return (mod(num) & _1n) == _1n


def bytesToNumberLE(uint8a):
    if not isinstance(uint8a, bytearray):
        raise ValueError('Expected Uint8Array')
    rev = bytearray(uint8a)
    rev.reverse()
    return int('0x' + bytesToHex(rev), 16)


MAX_255B = 0x7fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff


def bytes255ToNumberLE(bytes_):
    return mod(bytesToNumberLE(bytes_) & MAX_255B)


def mod(a, b=CURVE.P):
    # Python's % already gives the non-negative residue the JS computes from its remainder
    return a % b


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
    tmp = [None] * len(nums)
    acc = _1n
    for i, num in enumerate(nums):
        if num == _0n:
            continue
        tmp[i] = acc
        acc = mod(acc * num, p)
    acc = invert(acc, p)
    for i in range(len(nums) - 1, -1, -1):
        num = nums[i]
        if num == _0n:
            continue
        tmp[i] = mod(acc * tmp[i], p)
        acc = mod(acc * num, p)
    return tmp


def pow2(x, power):
    P = CURVE.P
    res = x
    while power > _0n:
        power -= 1
        res *= res
        res %= P
    return res


def pow_2_252_3(x):
    P = CURVE.P
    x2 = (x * x) % P
    b2 = (x2 * x) % P
    b4 = (pow2(b2, 2) * b2) % P
    b5 = (pow2(b4, 1) * x) % P
    b10 = (pow2(b5, 5) * b5) % P
    b20 = (pow2(b10, 10) * b10) % P
    b40 = (pow2(b20, 20) * b20) % P
    b80 = (pow2(b40, 40) * b40) % P
    b160 = (pow2(b80, 80) * b80) % P
    b240 = (pow2(b160, 80) * b80) % P
    b250 = (pow2(b240, 10) * b10) % P
    pow_p_5_8 = (pow2(b250, 2) * x) % P
    return pow_p_5_8, b2


def uvRatio(u, v):
    """(isValid, value)"""
    v3 = mod(v * v * v)
    v7 = mod(v3 * v3 * v)
    pow_ = pow_2_252_3(u * v7)[0]
    x = mod(u * v3 * pow_)
    vx2 = mod(v * x * x)
    root1 = x
    root2 = mod(x * SQRT_M1)
    useRoot1 = vx2 == u
    useRoot2 = vx2 == mod(-u)
    noRoot = vx2 == mod(-u * SQRT_M1)
    if useRoot1:
        x = root1
    if useRoot2 or noRoot:
        x = root2
    if edIsNegative(x):
        x = mod(-x)
    return useRoot1 or useRoot2, x


def invertSqrt(number):
    return uvRatio(_1n, number)


def modlLE(hash):
    return mod(bytesToNumberLE(hash), CURVE.l)


def equalBytes(b1, b2):
    if len(b1) != len(b2):
        return False
    for i in range(len(b1)):
        if b1[i] != b2[i]:
            return False
    return True


def ensureBytes(hex, expectedLength=None):
    bytes_ = bytearray(hex) if isinstance(hex, bytearray) else hexToBytes(hex)
    if expectedLength is not None and len(bytes_) != expectedLength:
        raise ValueError('Expected %d bytes' % expectedLength)
    return bytes_


def normalizeScalar(num, max, strict=True):
    if not max:
        raise TypeError('Specify max value')
    if isinstance(num, int) and num < max:
        if strict:
            if _0n < num:
                return num
        else:
            if _0n <= num:
                return num
    raise TypeError('Expected valid scalar: 0 < scalar < max')


def adjustBytes25519(bytes_):
    bytes_[0] &= 248
    bytes_[31] &= 127
    bytes_[31] |= 64
    return bytes_


def decodeScalar25519(n):
    return bytesToNumberLE(adjustBytes25519(ensureBytes(n, 32)))


def checkPrivateKey(key):
    key = (numberTo32BytesBE(normalizeScalar(key, POW_2_256)) if isinstance(key, int)
           else ensureBytes(key))
    if len(key) != 32:
        raise ValueError('Expected 32 bytes')
    return key


def getKeyFromHash(hashed):
    head = adjustBytes25519(hashed[0:32])
    prefix = hashed[32:64]
    scalar = modlLE(head)
    point = Point.BASE.multiply(scalar)
    pointBytes = point.toRawBytes()
    return {'head': head, 'prefix': prefix, 'scalar': scalar, 'point': point,
            'pointBytes': pointBytes}


_sha512Sync = None


def set_sha512Sync(val):
    """utils.sha512Sync's setter: only the first assignment sticks"""
    global _sha512Sync
    if not _sha512Sync:
        _sha512Sync = val


def sha512s(*m):
    if not callable(_sha512Sync):
        raise ValueError('utils.sha512Sync must be set to use sync methods')
    return _sha512Sync(*m)


async def getExtendedPublicKey(key):
    return getKeyFromHash(await utils_sha512(checkPrivateKey(key)))


def getExtendedPublicKeySync(key):
    return getKeyFromHash(sha512s(checkPrivateKey(key)))


async def getPublicKey(privateKey):
    return (await getExtendedPublicKey(privateKey))['pointBytes']


def getPublicKeySync(privateKey):
    return getExtendedPublicKeySync(privateKey)['pointBytes']


async def sign(message, privateKey):
    message = ensureBytes(message)
    e = await getExtendedPublicKey(privateKey)
    prefix, scalar, pointBytes = e['prefix'], e['scalar'], e['pointBytes']
    r = modlLE(await utils_sha512(prefix, message))
    R = Point.BASE.multiply(r)
    k = modlLE(await utils_sha512(R.toRawBytes(), pointBytes, message))
    s = mod(r + k * scalar, CURVE.l)
    return Signature(R, s).toRawBytes()


def signSync(message, privateKey):
    message = ensureBytes(message)
    e = getExtendedPublicKeySync(privateKey)
    prefix, scalar, pointBytes = e['prefix'], e['scalar'], e['pointBytes']
    r = modlLE(sha512s(prefix, message))
    R = Point.BASE.multiply(r)
    k = modlLE(sha512s(R.toRawBytes(), pointBytes, message))
    s = mod(r + k * scalar, CURVE.l)
    return Signature(R, s).toRawBytes()


def prepareVerification(sig, message, publicKey):
    message = ensureBytes(message)
    if not isinstance(publicKey, Point):
        publicKey = Point.fromHex(publicKey, False)
    sig = sig.assertValidity() if isinstance(sig, Signature) else Signature.fromHex(sig)
    SB = ExtendedPoint.BASE.multiplyUnsafe(sig.s)
    return sig.r, SB, message, publicKey


def finishVerification(publicKey, r, SB, hashed):
    k = modlLE(hashed)
    kA = ExtendedPoint.fromAffine(publicKey).multiplyUnsafe(k)
    RkA = ExtendedPoint.fromAffine(r).add(kA)
    return RkA.subtract(SB).multiplyUnsafe(CURVE.h).equals(ExtendedPoint.ZERO)


async def verify(sig, message, publicKey):
    r, SB, msg, pub = prepareVerification(sig, message, publicKey)
    hashed = await utils_sha512(r.toRawBytes(), pub.toRawBytes(), msg)
    return finishVerification(pub, r, SB, hashed)


def verifySync(sig, message, publicKey):
    r, SB, msg, pub = prepareVerification(sig, message, publicKey)
    hashed = sha512s(r.toRawBytes(), pub.toRawBytes(), msg)
    return finishVerification(pub, r, SB, hashed)


class sync:
    getExtendedPublicKey = staticmethod(getExtendedPublicKeySync)
    getPublicKey = staticmethod(getPublicKeySync)
    sign = staticmethod(signSync)
    verify = staticmethod(verifySync)


async def getSharedSecret(privateKey, publicKey):
    head = (await getExtendedPublicKey(privateKey))['head']
    u = Point.fromHex(publicKey).toX25519()
    return curve25519.scalarMult(head, u)


Point.BASE._setWindowSize(8)


def cswap(swap, x_2, x_3):
    dummy = mod(swap * (x_2 - x_3))
    x_2 = mod(x_2 - dummy)
    x_3 = mod(x_3 + dummy)
    return [x_2, x_3]


def montgomeryLadder(pointU, scalar):
    P = CURVE.P
    u = normalizeScalar(pointU, P)
    k = normalizeScalar(scalar, P)
    a24 = 121665
    x_1 = u
    x_2 = _1n
    z_2 = _0n
    x_3 = u
    z_3 = _1n
    swap = _0n
    t = 255 - 1
    while t >= _0n:
        k_t = (k >> t) & _1n
        swap ^= k_t
        sw = cswap(swap, x_2, x_3)
        x_2 = sw[0]
        x_3 = sw[1]
        sw = cswap(swap, z_2, z_3)
        z_2 = sw[0]
        z_3 = sw[1]
        swap = k_t
        A = x_2 + z_2
        AA = mod(A * A)
        B = x_2 - z_2
        BB = mod(B * B)
        E = AA - BB
        C = x_3 + z_3
        D = x_3 - z_3
        DA = mod(D * A)
        CB = mod(C * B)
        dacb = DA + CB
        da_cb = DA - CB
        x_3 = mod(dacb * dacb)
        z_3 = mod(x_1 * mod(da_cb * da_cb))
        x_2 = mod(AA * BB)
        z_2 = mod(E * (AA + mod(a24 * E)))
        t -= 1
    sw = cswap(swap, x_2, x_3)
    x_2 = sw[0]
    x_3 = sw[1]
    sw = cswap(swap, z_2, z_3)
    z_2 = sw[0]
    z_3 = sw[1]
    pow_p_5_8, b2 = pow_2_252_3(z_2)
    xp2 = mod(pow2(pow_p_5_8, 3) * b2)
    return mod(x_2 * xp2)


def encodeUCoordinate(u):
    return numberTo32BytesLE(mod(u, CURVE.P))


def decodeUCoordinate(uEnc):
    u = ensureBytes(uEnc, 32)
    u[31] &= 127
    return bytesToNumberLE(u)


class curve25519:
    BASE_POINT_U = '0900000000000000000000000000000000000000000000000000000000000000'

    @staticmethod
    def scalarMult(privateKey, publicKey):
        u = decodeUCoordinate(publicKey)
        p = decodeScalar25519(privateKey)
        pu = montgomeryLadder(u, p)
        if pu == _0n:
            raise ValueError('Invalid private or public key received')
        return encodeUCoordinate(pu)

    @staticmethod
    def scalarMultBase(privateKey):
        return curve25519.scalarMult(privateKey, curve25519.BASE_POINT_U)


def utils_randomBytes(bytesLength=32):
    return get_random_values(bytearray(bytesLength))


def utils_randomPrivateKey():
    return utils_randomBytes(32)


async def utils_sha512(*messages):
    message = concatBytes(*messages)
    return bytearray(await web_digest_sha512(message))


def utils_precompute(windowSize=8, point=Point.BASE):
    cached = point if point.equals(Point.BASE) else Point(point.x, point.y)
    cached._setWindowSize(windowSize)
    cached.multiply(_2n)
    return cached


def sha512(data):
    """@noble/hashes' sha512, for the sync API"""
    return bytearray(hashlib.sha512(bytes(data)).digest())


# ---- the benchmark (noble-ed25519-bundle.js's runNobleBenchmark) ----

def hx(v):
    """a result as the reference run records it"""
    if isinstance(v, bytearray):
        return bytesToHex(v)
    if isinstance(v, bool):
        return v
    return v.toHex()


ENCODINGS_OF_SMALL_MULTIPLES = [
    # This is the identity point
    '0000000000000000000000000000000000000000000000000000000000000000',
    # This is the basepoint
    'e2f2ae0a6abc4e71a884a961c500515f58e30b6aa582dd8db6a65945e08d2d76',
    # These are small multiples of the basepoint
    '6a493210f7499cd17fecb510ae0cea23a110e8d5b901f8acadd3095c73a3b919',
    '94741f5d5d52755ece4f23f044ee27d5d1ea1e2bd196b462166b16152a9d0259',
    'da80862773358b466ffadfe0b3293ab3d9fd53c5ea6c955358f568322daf6a57',
    'e882b131016b52c1d3337080187cf768423efccbb517bb495ab812c4160ff44e',
    'f64746d3c92b13050ed8d80236a7f0007c3b3f962f5ba793d19a601ebb1df403',
    '44f53520926ec81fbd5a387845beb7df85a96a24ece18738bdcfa6a7822a176d',
    '903293d8f2287ebe10e2374dc1a53e0bc887e592699f02d077d5263cdd55601c',
    '02622ace8f7303a31cafc63f8fc48fdc16e1c8c8d234b2f0d6685282a9076031',
    '20706fd788b2720a1ed2a5dad4952b01f413bcf0e7564de8cdc816689e2db95f',
    'bce83f8ba5dd2fa572864c24ba1810f9522bc6004afe95877ac73241cafdab42',
    'e4549ee16b9aa03099ca208c67adafcafa4c3f3e4e5303de6026e3ca8ff84460',
    'aa52e000df2e16f55fb1032fc33bc42742dad6bd5a8fc0be0167436c5948501f',
    '46376b80f409b29dc2b5f6f0c52591990896e5716f41477cd30085ab7f10301e',
    'e0c418f7c8d9c4cdd7395b93ea124f3ad99021bb681dfc3302a9d99a2e53e64e',
]


async def runNobleBenchmark():
    """one JetStream iteration; the last result of each loop"""
    x = 1
    R = []
    utils_precompute()

    def to64Bytes(numOrStr):
        hex = numOrStr if isinstance(numOrStr, str) else '%x' % numOrStr
        return hexToBytes(hex.rjust(64, '0'))

    priv1bit = to64Bytes(2)
    priv = to64Bytes(0x9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60)
    msg = to64Bytes('deadbeefdeadbeefdeadbeefdeadbeefdeadbeef')

    for i in range(30 * x):
        pubHex = await getPublicKey(priv1bit)
    R.append(hx(pubHex))
    for i in range(30 * x):
        pubHex = await getPublicKey(utils_randomPrivateKey())
    R.append(hx(pubHex))
    for i in range(20 * x):
        sigHex = await sign(msg, priv)
    R.append(hx(sigHex))
    for i in range(4 * x):
        v = await verify(sigHex, msg, pubHex)
    R.append(v)

    sigInst = Signature.fromHex(sigHex)
    pubInst = Point.fromHex(pubHex)
    for i in range(5 * x):
        v = await verify(sigInst, msg, pubInst)
    R.append(v)
    for i in range(65 * x):
        v = Point.fromHex(pubHex)
    R.append(hx(v))

    encodingsOfSmallMultiples = [hexToBytes(n) for n in ENCODINGS_OF_SMALL_MULTIPLES]
    hash = bytearray([0xde, 0xad, 0xbe, 0xef] * 16)
    for i in range(30 * x):
        v = RistrettoPoint.hashToCurve(hash)
    R.append(hx(v))
    for i in range(30 * x):
        v = RistrettoPoint.fromHex(encodingsOfSmallMultiples[2]).toHex()
    R.append(v)
    for i in range(6 * x):
        v = curve25519.scalarMultBase(
            'aeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef')
    R.append(hx(v))
    for i in range(5 * x):
        v = await getSharedSecret(
            0x12345, 'aeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef')
    R.append(hx(v))

    set_sha512Sync(lambda *m: sha512(concatBytes(*m)))
    for i in range(30 * x):
        v = sync.getPublicKey(utils_randomPrivateKey())
    R.append(hx(v))
    for i in range(20 * x):
        v = sync.sign(msg, priv)
    R.append(hx(v))
    for i in range(4 * x):
        v = sync.verify(sigHex, msg, pubHex)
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


# From the JS run (node, JetStream's seeded Math.random): the last result of each loop.
# The verifies are false in the JS too: the benchmark checks priv's signature against a
# random key's public key.
EXPECTED = [
    "7422b9887598068e32c4448a949adb290d0f4e35b9e01b0ee5f1a1e600fe2674",
    "9d987ce7bc1859bd6cf03d902f14364ab5e01237629d8190b103d6e37384406c",
    "fdb61073aa81f7bebe0b0a799b4bebd31c0cd9f1019628a481cb082dd280a55a"
    "9b28fe09dd532d59243b98b761304e6d87779874089d721ef4065622c796c001",
    False,
    False,
    "9d987ce7bc1859bd6cf03d902f14364ab5e01237629d8190b103d6e37384406c",
    "0ee9585d0e162a8836f99c4e80a052093f7d84010f4b6119ba5e914113278257",
    "6a493210f7499cd17fecb510ae0cea23a110e8d5b901f8acadd3095c73a3b919",
    "7515932e15f46f2c2ac9861d03e5eccb99b99d7685752245541261f169b9786b",
    "7f24e1edb464e9eca686d9523fd72a186596488f027f8cc7f5cf81d8e2ae8606",
    "c6af5d928683157dd44151edba03b25e8ac5f7c2e53fb71fa8d1be37e702a81a",
    "fdb61073aa81f7bebe0b0a799b4bebd31c0cd9f1019628a481cb082dd280a55a"
    "9b28fe09dd532d59243b98b761304e6d87779874089d721ef4065622c796c001",
    False,
]


def run_one_iteration():
    rng.reset()
    return run_coroutine(runNobleBenchmark())


def check(result):
    if result != EXPECTED:
        raise AssertionError('noble-ed25519: got %r' % (result,))


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ('Ed25519 keys, signatures, Ristretto and X25519 with '
                                      'big integers (JetStream 3 bigint-noble-ed25519)')
    runner.bench_time_func('noble_ed25519', bench)
