"""
Paillier homomorphic encryption with big integers: an iteration generates a 1024-bit key pair
(random 513- and 512-bit probable primes by trial division and 16 Miller-Rabin rounds), then
encrypts two numbers, adds them and multiplies one by a constant under encryption, and decrypts
the three. All modular exponentiation is the library's own square-and-multiply loop. As in the
JS, key generation draws prime pairs until n has exactly 1024 bits (ten tries with this seed).
One iteration, as JetStream's, is about 0.7 s on CPython: a key generation can't be split.

Python port of JetStream 3's bigint-paillier (workloads/bigint/paillier-bundle.js and
paillier-benchmark.js), originally paillier-bigint 3 and bigint-crypto-utils by Juan Hernandez
Serrano (MIT), with JetStream's web crypto stand-in (random bytes from its seeded Math.random).
Licence in licenses/paillier.txt
"""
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


# ---- bigint-crypto-utils (bundled, minified, in paillier-bundle.js) ----

def abs_(a):
    return a if a >= 0 else -a


def bitLength(a):
    if 1 == a:
        return 1
    bits = 1
    while True:
        bits += 1
        a >>= 1
        if not a > 1:
            break
    return bits


def eGcd(a, b):
    """{g, x, y} with a*x + b*y = g"""
    if a <= 0 or b <= 0:
        raise ValueError('a and b MUST be > 0')
    x, y, u, v = 0, 1, 1, 0
    while 0 != a:
        q = b // a
        r = b % a
        m = x - u * q
        n = y - v * q
        b, a, x, y, u, v = a, r, u, v, m, n
    return {'g': b, 'x': x, 'y': y}


def gcd(a, b):
    """binary GCD"""
    aAbs = abs_(a)
    bAbs = abs_(b)
    if 0 == aAbs:
        return bAbs
    if 0 == bAbs:
        return aAbs
    shift = 0
    while 0 == (1 & (aAbs | bAbs)):
        aAbs >>= 1
        bAbs >>= 1
        shift += 1
    while 0 == (1 & aAbs):
        aAbs >>= 1
    while True:
        while 0 == (1 & bAbs):
            bAbs >>= 1
        if aAbs > bAbs:
            aAbs, bAbs = bAbs, aAbs
        bAbs -= aAbs
        if not 0 != bAbs:
            break
    return aAbs << shift


def jsdiv(a, b):
    """BigInt a / b: truncates towards zero"""
    q = abs_(a) // abs_(b)
    return q if (a < 0) == (b < 0) else -q


def lcm(a, b):
    if 0 == a and 0 == b:
        return 0
    return abs_(jsdiv(a, gcd(a, b)) * b)


def toZn(a, n):
    if n <= 0:
        raise ValueError('n must be > 0')
    return a % n  # Python's % is already the non-negative residue the JS fixes up


def modInv(a, n):
    egcd = eGcd(toZn(a, n), n)
    if 1 != egcd['g']:
        raise ValueError('%d does not have inverse modulo %d' % (a, n))
    return toZn(egcd['x'], n)


def modPow(b, e, n):
    if n <= 0:
        raise ValueError('n must be > 0')
    if 1 == n:
        return 0
    b = toZn(b, n)
    if e < 0:
        return modInv(modPow(b, abs_(e), n), n)
    r = 1
    while e > 0:
        if e % 2 == 1:
            r = r * b % n
        e //= 2
        b = b ** 2 % n
    return r


def fromBuffer(buf):
    ret = 0
    for i in buf:
        ret = (ret << 8) + i
    return ret


def randBytesSync(byteLength, forceLength=False):
    if byteLength < 1:
        raise ValueError('byteLength MUST be > 0')
    buf = bytearray(byteLength)
    get_random_values(buf)
    if forceLength:
        buf[0] = 128 | buf[0]
    return buf


def randBitsSync(bitLength, forceLength=False):
    if bitLength < 1:
        raise ValueError('bitLength MUST be > 0')
    byteLength = -(-bitLength // 8)
    rndBytes = randBytesSync(byteLength, False)
    bitLengthMod8 = bitLength % 8
    if bitLengthMod8 != 0:
        rndBytes[0] = rndBytes[0] & (2 ** bitLengthMod8 - 1)
    if forceLength:
        mask = 2 ** (bitLengthMod8 - 1) if bitLengthMod8 != 0 else 128
        rndBytes[0] = rndBytes[0] | mask
    return rndBytes


def randBetween(max, min=1):
    if max <= min:
        raise ValueError('Arguments MUST be: max > min')
    interval = max - min
    bitLen = bitLength(interval)
    while True:
        rnd = fromBuffer(randBitsSync(bitLen))
        if not rnd > interval:
            break
    return rnd + min


SMALL_PRIMES = [
    3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71, 73, 79, 83, 89, 97,
    101, 103, 107, 109, 113, 127, 131, 137, 139, 149, 151, 157, 163, 167, 173, 179, 181, 191,
    193, 197, 199, 211, 223, 227, 229, 233, 239, 241, 251, 257, 263, 269, 271, 277, 281, 283,
    293, 307, 311, 313, 317, 331, 337, 347, 349, 353, 359, 367, 373, 379, 383, 389, 397, 401,
    409, 419, 421, 431, 433, 439, 443, 449, 457, 461, 463, 467, 479, 487, 491, 499, 503, 509,
    521, 523, 541, 547, 557, 563, 569, 571, 577, 587, 593, 599, 601, 607, 613, 617, 619, 631,
    641, 643, 647, 653, 659, 661, 673, 677, 683, 691, 701, 709, 719, 727, 733, 739, 743, 751,
    757, 761, 769, 773, 787, 797, 809, 811, 821, 823, 827, 829, 839, 853, 857, 859, 863, 877,
    881, 883, 887, 907, 911, 919, 929, 937, 941, 947, 953, 967, 971, 977, 983, 991, 997, 1009,
    1013, 1019, 1021, 1031, 1033, 1039, 1049, 1051, 1061, 1063, 1069, 1087, 1091, 1093, 1097,
    1103, 1109, 1117, 1123, 1129, 1151, 1153, 1163, 1171, 1181, 1187, 1193, 1201, 1213, 1217,
    1223, 1229, 1231, 1237, 1249, 1259, 1277, 1279, 1283, 1289, 1291, 1297, 1301, 1303, 1307,
    1319, 1321, 1327, 1361, 1367, 1373, 1381, 1399, 1409, 1423, 1427, 1429, 1433, 1439, 1447,
    1451, 1453, 1459, 1471, 1481, 1483, 1487, 1489, 1493, 1499, 1511, 1523, 1531, 1543, 1549,
    1553, 1559, 1567, 1571, 1579, 1583, 1597,
]


def _isProbablyPrime(w, iterations):
    """trial division by small primes, then Miller-Rabin with random bases"""
    if 2 == w:
        return True
    if 0 == (1 & w) or 1 == w:
        return False
    for p in SMALL_PRIMES:
        if not p <= w:
            break
        if w == p:
            return True
        if w % p == 0:
            return False
    a = 0
    d = w - 1
    aux = d
    while aux % 2 == 0:
        aux //= 2
        a += 1
    m = d // 2 ** a
    while True:
        b = randBetween(d, 2)
        z = modPow(b, m, w)
        if not (1 == z or z == d):
            j = 1
            while j < a:
                z = modPow(z, 2, w)
                if z == d:
                    break
                if 1 == z:
                    return False
                j += 1
            if z != d:
                return False
        iterations -= 1
        if not 0 != iterations:
            break
    return True


def primeSync(bitLength, iterations=16):
    if bitLength < 1:
        raise ValueError('bitLength MUST be > 0')
    while True:
        rnd = fromBuffer(randBitsSync(bitLength, True))
        if _isProbablyPrime(rnd, iterations):
            return rnd


# ---- paillier-bigint ----

class PublicKey:
    def __init__(self, n, g):
        self.n = n
        self._n2 = self.n ** 2
        self.g = g

    @property
    def bitLength(self):
        return bitLength(self.n)

    def encrypt(self, m, r=None):
        if r is None:
            while True:
                r = randBetween(self.n)
                if 1 == gcd(r, self.n):
                    break
        return modPow(self.g, m, self._n2) * modPow(r, self.n, self._n2) % self._n2

    def addition(self, *ciphertexts):
        sum_ = 1
        for c in ciphertexts:
            sum_ = sum_ * c % self._n2
        return sum_

    def plaintextAddition(self, ciphertext, *ms):
        sum_ = ciphertext
        for m in ms:
            sum_ = sum_ * modPow(self.g, m, self._n2) % self._n2
        return sum_

    def multiply(self, c, k):
        return modPow(c, k, self._n2)


class PrivateKey:
    def __init__(self, lambda_, mu, publicKey, p=None, q=None):
        self.lambda_ = lambda_
        self.mu = mu
        self._p = p
        self._q = q
        self.publicKey = publicKey

    @property
    def bitLength(self):
        return bitLength(self.publicKey.n)

    @property
    def n(self):
        return self.publicKey.n

    def decrypt(self, c):
        return (L(modPow(c, self.lambda_, self.publicKey._n2), self.publicKey.n) * self.mu
                % self.publicKey.n)


def L(a, n):
    return (a - 1) // n


def getGenerator(n, n2):
    alpha = randBetween(n)
    beta = randBetween(n)
    return (alpha * n + 1) * modPow(beta, n, n2) % n2


def generateRandomKeysSync(bitLength_=3072, simpleVariant=False):
    while True:
        p = primeSync(bitLength_ // 2 + 1)
        q = primeSync(bitLength_ // 2)
        n = p * q
        if not (q == p or bitLength(n) != bitLength_):
            break
    if simpleVariant:
        g = n + 1
        lambda_ = (p - 1) * (q - 1)
        mu = modInv(lambda_, n)
    else:
        n2 = n ** 2
        g = getGenerator(n, n2)
        lambda_ = lcm(p - 1, q - 1)
        mu = modInv(L(modPow(g, lambda_, n2), n), n)
    publicKey = PublicKey(n, g)
    privateKey = PrivateKey(lambda_, mu, publicKey, p, q)
    return publicKey, privateKey


# ---- the benchmark (paillier-benchmark.js) ----

def run_one_iteration():
    rng.reset()
    publicKey, privateKey = generateRandomKeysSync(1024)

    m1 = 12345678901234567890
    m2 = 5

    c1 = publicKey.encrypt(m1)
    c1Decrypted = privateKey.decrypt(c1)

    c2 = publicKey.encrypt(m2)
    encryptedSum = publicKey.addition(c1, c2)
    c2Decrypted = privateKey.decrypt(encryptedSum)

    k = 10
    encryptedMul = publicKey.multiply(c1, k)
    decryptedMul = privateKey.decrypt(encryptedMul)
    return publicKey.n, c1, c1Decrypted, c2Decrypted, decryptedMul


# From the JS run (node, JetStream's seeded Math.random): the key's n and c1, mod 10**12
EXPECTED_N = 937447341227
EXPECTED_C1 = 135050824787


def check(result):
    n, c1, c1Decrypted, c2Decrypted, decryptedMul = result
    if c1Decrypted != 12345678901234567890:
        raise AssertionError('Bad value: c1Decrypted!')
    if c2Decrypted != 12345678901234567895:
        raise AssertionError('Bad value: c2Decrypted!')
    if decryptedMul != 123456789012345678900:
        raise AssertionError('Bad value: decryptedMul!')
    if n % 10 ** 12 != EXPECTED_N or c1 % 10 ** 12 != EXPECTED_C1:
        raise AssertionError('paillier: not the JS run\'s key or ciphertext')


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ('Paillier key generation, encryption and homomorphic '
                                      'sums with big integers (JetStream 3 bigint-paillier)')
    runner.bench_time_func('paillier', bench)
