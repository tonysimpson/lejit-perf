"""
MD5 in pure Python on arrays of 32-bit little-endian words, as SunSpider's crypto-md5 does
it: the string is packed into words a character at a time, each step is a call through
md5_cmn, safe_add and bit_rol, and the digest is turned into hex a nibble at a time. An
iteration hashes a 16-fold repeated speech from Romeo and Juliet (about 16 KB) 22 times and
checks the digest.

Python port of JetStream 3's crypto-md5-SP (workloads/SunSpider/crypto-md5.js), originally
Paul Johnston's MD5 2.1 (BSD); licence in licenses/sunspider_md5.txt. Only the functions
hex_md5 uses are ported (not the HMAC and base-64 ones).
"""
import pyperf

# Configurable variables. You may need to tweak these to be compatible with
# the server-side, but the defaults work in most cases.
hexcase = 0  # hex output format. 0 - lowercase; 1 - uppercase
chrsz = 8    # bits per input character. 8 - ASCII; 16 - Unicode

M32 = 0xffffffff  # words are kept as uint32 where the JS has int32; only the low 32 bits matter


def hex_md5(s):
    return binl2hex(core_md5(str2binl(s), len(s) * chrsz))


def core_md5(x, len_):
    """the MD5 of an array of little-endian words, and a bit length"""
    # append padding (the JS array grows, with holes that read as 0)
    last = (((len_ + 64) >> 9) << 4) + 14
    x.extend([0] * (last + 2 - len(x)))
    x[len_ >> 5] |= 0x80 << (len_ % 32)
    x[last] = len_

    a = 1732584193
    b = -271733879
    c = -1732584194
    d = 271733878

    for i in range(0, len(x), 16):
        olda = a
        oldb = b
        oldc = c
        oldd = d

        a = md5_ff(a, b, c, d, x[i + 0], 7, -680876936)
        d = md5_ff(d, a, b, c, x[i + 1], 12, -389564586)
        c = md5_ff(c, d, a, b, x[i + 2], 17, 606105819)
        b = md5_ff(b, c, d, a, x[i + 3], 22, -1044525330)
        a = md5_ff(a, b, c, d, x[i + 4], 7, -176418897)
        d = md5_ff(d, a, b, c, x[i + 5], 12, 1200080426)
        c = md5_ff(c, d, a, b, x[i + 6], 17, -1473231341)
        b = md5_ff(b, c, d, a, x[i + 7], 22, -45705983)
        a = md5_ff(a, b, c, d, x[i + 8], 7, 1770035416)
        d = md5_ff(d, a, b, c, x[i + 9], 12, -1958414417)
        c = md5_ff(c, d, a, b, x[i + 10], 17, -42063)
        b = md5_ff(b, c, d, a, x[i + 11], 22, -1990404162)
        a = md5_ff(a, b, c, d, x[i + 12], 7, 1804603682)
        d = md5_ff(d, a, b, c, x[i + 13], 12, -40341101)
        c = md5_ff(c, d, a, b, x[i + 14], 17, -1502002290)
        b = md5_ff(b, c, d, a, x[i + 15], 22, 1236535329)

        a = md5_gg(a, b, c, d, x[i + 1], 5, -165796510)
        d = md5_gg(d, a, b, c, x[i + 6], 9, -1069501632)
        c = md5_gg(c, d, a, b, x[i + 11], 14, 643717713)
        b = md5_gg(b, c, d, a, x[i + 0], 20, -373897302)
        a = md5_gg(a, b, c, d, x[i + 5], 5, -701558691)
        d = md5_gg(d, a, b, c, x[i + 10], 9, 38016083)
        c = md5_gg(c, d, a, b, x[i + 15], 14, -660478335)
        b = md5_gg(b, c, d, a, x[i + 4], 20, -405537848)
        a = md5_gg(a, b, c, d, x[i + 9], 5, 568446438)
        d = md5_gg(d, a, b, c, x[i + 14], 9, -1019803690)
        c = md5_gg(c, d, a, b, x[i + 3], 14, -187363961)
        b = md5_gg(b, c, d, a, x[i + 8], 20, 1163531501)
        a = md5_gg(a, b, c, d, x[i + 13], 5, -1444681467)
        d = md5_gg(d, a, b, c, x[i + 2], 9, -51403784)
        c = md5_gg(c, d, a, b, x[i + 7], 14, 1735328473)
        b = md5_gg(b, c, d, a, x[i + 12], 20, -1926607734)

        a = md5_hh(a, b, c, d, x[i + 5], 4, -378558)
        d = md5_hh(d, a, b, c, x[i + 8], 11, -2022574463)
        c = md5_hh(c, d, a, b, x[i + 11], 16, 1839030562)
        b = md5_hh(b, c, d, a, x[i + 14], 23, -35309556)
        a = md5_hh(a, b, c, d, x[i + 1], 4, -1530992060)
        d = md5_hh(d, a, b, c, x[i + 4], 11, 1272893353)
        c = md5_hh(c, d, a, b, x[i + 7], 16, -155497632)
        b = md5_hh(b, c, d, a, x[i + 10], 23, -1094730640)
        a = md5_hh(a, b, c, d, x[i + 13], 4, 681279174)
        d = md5_hh(d, a, b, c, x[i + 0], 11, -358537222)
        c = md5_hh(c, d, a, b, x[i + 3], 16, -722521979)
        b = md5_hh(b, c, d, a, x[i + 6], 23, 76029189)
        a = md5_hh(a, b, c, d, x[i + 9], 4, -640364487)
        d = md5_hh(d, a, b, c, x[i + 12], 11, -421815835)
        c = md5_hh(c, d, a, b, x[i + 15], 16, 530742520)
        b = md5_hh(b, c, d, a, x[i + 2], 23, -995338651)

        a = md5_ii(a, b, c, d, x[i + 0], 6, -198630844)
        d = md5_ii(d, a, b, c, x[i + 7], 10, 1126891415)
        c = md5_ii(c, d, a, b, x[i + 14], 15, -1416354905)
        b = md5_ii(b, c, d, a, x[i + 5], 21, -57434055)
        a = md5_ii(a, b, c, d, x[i + 12], 6, 1700485571)
        d = md5_ii(d, a, b, c, x[i + 3], 10, -1894986606)
        c = md5_ii(c, d, a, b, x[i + 10], 15, -1051523)
        b = md5_ii(b, c, d, a, x[i + 1], 21, -2054922799)
        a = md5_ii(a, b, c, d, x[i + 8], 6, 1873313359)
        d = md5_ii(d, a, b, c, x[i + 15], 10, -30611744)
        c = md5_ii(c, d, a, b, x[i + 6], 15, -1560198380)
        b = md5_ii(b, c, d, a, x[i + 13], 21, 1309151649)
        a = md5_ii(a, b, c, d, x[i + 4], 6, -145523070)
        d = md5_ii(d, a, b, c, x[i + 11], 10, -1120210379)
        c = md5_ii(c, d, a, b, x[i + 2], 15, 718787259)
        b = md5_ii(b, c, d, a, x[i + 9], 21, -343485551)

        a = safe_add(a, olda)
        b = safe_add(b, oldb)
        c = safe_add(c, oldc)
        d = safe_add(d, oldd)
    return [a, b, c, d]


# These functions implement the four basic operations the algorithm uses.

def md5_cmn(q, a, b, x, s, t):
    return safe_add(bit_rol(safe_add(safe_add(a, q), safe_add(x, t)), s), b)


def md5_ff(a, b, c, d, x, s, t):
    return md5_cmn((b & c) | ((~b) & d), a, b, x, s, t)


def md5_gg(a, b, c, d, x, s, t):
    return md5_cmn((b & d) | (c & (~d)), a, b, x, s, t)


def md5_hh(a, b, c, d, x, s, t):
    return md5_cmn(b ^ c ^ d, a, b, x, s, t)


def md5_ii(a, b, c, d, x, s, t):
    return md5_cmn(c ^ (b | (~d)), a, b, x, s, t)


def safe_add(x, y):
    """add integers, wrapping at 2^32"""
    return ((x & 0xffffffff) + (y & 0xffffffff)) & 0xffffffff


def bit_rol(num, cnt):
    """bitwise rotate a 32-bit number to the left"""
    num &= M32
    return ((num << cnt) | (num >> (32 - cnt))) & M32


def str2binl(str_):
    """a string as an array of little-endian words; characters >255 have their hi-byte
    silently ignored"""
    bin_ = [0] * (((len(str_) * chrsz + 31) >> 5))
    mask = (1 << chrsz) - 1
    for i in range(0, len(str_) * chrsz, chrsz):
        bin_[i >> 5] |= (ord(str_[i // chrsz]) & mask) << (i % 32)
    return bin_


def binl2hex(binarray):
    """an array of little-endian words as a hex string"""
    hex_tab = "0123456789ABCDEF" if hexcase else "0123456789abcdef"
    str_ = ""
    for i in range(len(binarray) * 4):
        str_ += (hex_tab[(binarray[i >> 2] >> ((i % 4) * 8 + 4)) & 0xF] +
                 hex_tab[(binarray[i >> 2] >> ((i % 4) * 8)) & 0xF])
    return str_


def run():
    plainText = (
    "Rebellious subjects, enemies to peace,\n"
    "Profaners of this neighbour-stained steel,--\n"
    "Will they not hear? What, ho! you men, you beasts,\n"
    "That quench the fire of your pernicious rage\n"
    "With purple fountains issuing from your veins,\n"
    "On pain of torture, from those bloody hands\n"
    "Throw your mistemper'd weapons to the ground,\n"
    "And hear the sentence of your moved prince.\n"
    "Three civil brawls, bred of an airy word,\n"
    "By thee, old Capulet, and Montague,\n"
    "Have thrice disturb'd the quiet of our streets,\n"
    "And made Verona's ancient citizens\n"
    "Cast by their grave beseeming ornaments,\n"
    "To wield old partisans, in hands as old,\n"
    "Canker'd with peace, to part your canker'd hate:\n"
    "If ever you disturb our streets again,\n"
    "Your lives shall pay the forfeit of the peace.\n"
    "For this time, all the rest depart away:\n"
    "You Capulet; shall go along with me:\n"
    "And, Montague, come you this afternoon,\n"
    "To know our further pleasure in this case,\n"
    "To old Free-town, our common judgment-place.\n"
    "Once more, on pain of death, all men depart."
    )
    for i in range(4):
        plainText += plainText

    md5Output = hex_md5(plainText)

    expected = "a831e91e0f70eddcb70dc61c6f82f6cd"
    if md5Output != expected:
        raise AssertionError("ERROR: bad result: expected " + expected + " but got " + md5Output)
    return md5Output


def run_one_iteration():
    for i in range(22):
        result = run()
    return result


def check(result):
    # run() has checked each digest already, as the JS does
    if result != "a831e91e0f70eddcb70dc61c6f82f6cd":
        raise AssertionError("bad digest " + result)


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'MD5 on 32-bit words (JetStream 3 crypto-md5-SP)'
    runner.bench_time_func('sunspider_md5', bench)
