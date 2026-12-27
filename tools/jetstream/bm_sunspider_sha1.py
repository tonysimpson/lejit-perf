"""
SHA-1 in pure Python on arrays of 32-bit big-endian words, as SunSpider's crypto-sha1 does it:
the string is packed into words a character at a time, each of the 80 steps calls sha1_ft,
sha1_kt, rol and safe_add, and the digest is turned into hex a nibble at a time. An iteration
hashes a 16-fold repeated prologue (about 10 KB) 25 times and checks the digest.

Python port of JetStream 3's crypto-sha1-SP (workloads/SunSpider/crypto-sha1.js), originally
Paul Johnston's SHA-1 2.1a (BSD); licence in licenses/sunspider_sha1.txt. Only the functions
hex_sha1 uses are ported (not the HMAC and base-64 ones).
"""
import pyperf

# Configurable variables. You may need to tweak these to be compatible with
# the server-side, but the defaults work in most cases.
hexcase = 0  # hex output format. 0 - lowercase; 1 - uppercase
chrsz = 8    # bits per input character. 8 - ASCII; 16 - Unicode

M32 = 0xffffffff  # words are kept as uint32 where the JS has int32; only the low 32 bits matter


def hex_sha1(s):
    return binb2hex(core_sha1(str2binb(s), len(s) * chrsz))


def core_sha1(x, len_):
    """the SHA-1 of an array of big-endian words, and a bit length"""
    # append padding (the JS array grows, with holes that read as 0)
    last = (((len_ + 64) >> 9) << 4) + 15
    x.extend([0] * (last + 1 - len(x)))
    x[len_ >> 5] |= 0x80 << (24 - len_ % 32)
    x[last] = len_

    w = [0] * 80
    a = 1732584193
    b = -271733879
    c = -1732584194
    d = 271733878
    e = -1009589776

    for i in range(0, len(x), 16):
        olda = a
        oldb = b
        oldc = c
        oldd = d
        olde = e

        for j in range(80):
            if j < 16:
                w[j] = x[i + j]
            else:
                w[j] = rol(w[j - 3] ^ w[j - 8] ^ w[j - 14] ^ w[j - 16], 1)
            t = safe_add(safe_add(rol(a, 5), sha1_ft(j, b, c, d)),
                         safe_add(safe_add(e, w[j]), sha1_kt(j)))
            e = d
            d = c
            c = rol(b, 30)
            b = a
            a = t

        a = safe_add(a, olda)
        b = safe_add(b, oldb)
        c = safe_add(c, oldc)
        d = safe_add(d, oldd)
        e = safe_add(e, olde)
    return [a, b, c, d, e]


def sha1_ft(t, b, c, d):
    """the triplet combination function for step t"""
    if t < 20:
        return (b & c) | ((~b) & d)
    if t < 40:
        return b ^ c ^ d
    if t < 60:
        return (b & c) | (b & d) | (c & d)
    return b ^ c ^ d


def sha1_kt(t):
    """the additive constant for step t"""
    return (1518500249 if t < 20 else 1859775393 if t < 40 else
            -1894007588 if t < 60 else -899497514)


def safe_add(x, y):
    """add integers, wrapping at 2^32"""
    return ((x & 0xffffffff) + (y & 0xffffffff)) & 0xffffffff


def rol(num, cnt):
    """bitwise rotate a 32-bit number to the left"""
    num &= M32
    return ((num << cnt) | (num >> (32 - cnt))) & M32


def str2binb(str_):
    """a string as an array of big-endian words; characters >255 have their hi-byte
    silently ignored"""
    bin_ = [0] * (((len(str_) * chrsz + 31) >> 5))
    mask = (1 << chrsz) - 1
    for i in range(0, len(str_) * chrsz, chrsz):
        bin_[i >> 5] |= (ord(str_[i // chrsz]) & mask) << (32 - chrsz - i % 32)
    return bin_


def binb2hex(binarray):
    """an array of big-endian words as a hex string"""
    hex_tab = "0123456789ABCDEF" if hexcase else "0123456789abcdef"
    str_ = ""
    for i in range(len(binarray) * 4):
        str_ += (hex_tab[(binarray[i >> 2] >> ((3 - i % 4) * 8 + 4)) & 0xF] +
                 hex_tab[(binarray[i >> 2] >> ((3 - i % 4) * 8)) & 0xF])
    return str_


def run():
    plainText = (
    "Two households, both alike in dignity,\n"
    "In fair Verona, where we lay our scene,\n"
    "From ancient grudge break to new mutiny,\n"
    "Where civil blood makes civil hands unclean.\n"
    "From forth the fatal loins of these two foes\n"
    "A pair of star-cross'd lovers take their life;\n"
    "Whole misadventured piteous overthrows\n"
    "Do with their death bury their parents' strife.\n"
    "The fearful passage of their death-mark'd love,\n"
    "And the continuance of their parents' rage,\n"
    "Which, but their children's end, nought could remove,\n"
    "Is now the two hours' traffic of our stage;\n"
    "The which if you with patient ears attend,\n"
    "What here shall miss, our toil shall strive to mend."
    )
    for i in range(4):
        plainText += plainText

    sha1Output = hex_sha1(plainText)

    expected = "2524d264def74cce2498bf112bedf00e6c0b796d"
    if sha1Output != expected:
        raise AssertionError("ERROR: bad result: expected " + expected + " but got " + sha1Output)
    return sha1Output


def run_one_iteration():
    for i in range(25):
        result = run()
    return result


def check(result):
    # run() has checked each digest already, as the JS does
    if result != "2524d264def74cce2498bf112bedf00e6c0b796d":
        raise AssertionError("bad digest " + result)


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'SHA-1 on 32-bit words (JetStream 3 crypto-sha1-SP)'
    runner.bench_time_func('sunspider_sha1', bench)
