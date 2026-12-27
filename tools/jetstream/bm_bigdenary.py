"""
Arbitrary-precision decimals as a big integer and a count of decimal places: an iteration does
each of plus, minus, negate, compare, multiply and divide 10,001 times on two fixed
25.25-digit numbers, copying both operands, rescaling them to common decimals (with rounding)
and trimming trailing zeros each time, and checks the first result equals the last.

Python port of JetStream 3's bigint-bigdenary (workloads/bigint/bigdenary-bundle.js and
bigdenary-benchmark.js), originally BigDenary 1.0 by U-Zyn Chua (MIT); licence in
licenses/bigdenary.txt
"""
import pyperf


def jsdiv(a, b):
    """BigInt a / b: truncates towards zero"""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def jsrem(a, b):
    """BigInt a % b: takes the sign of a"""
    return a - b * jsdiv(a, b)


def bigIntAbs(n):
    if n >= 0:
        return n
    return n * -1


def extractExp(n):
    mul, expStr = _splitString(n, "e")
    if expStr == "":
        return n, 0
    try:
        exp = int(expStr, 10)
    except ValueError:
        raise ValueError("InvalidNumber")
    return mul, exp


def getDecimals(n):
    """digits after the point of a numeric string (the JS takes a number or string)"""
    preDec, postDec = _splitString(str(n), ".")
    return len(postDec)


def countTrailingZeros(n, upTo):
    if n == 0:
        return 0
    count = 0
    c = n * -1 if n < 0 else n
    while c % 10 == 0 and count < upTo:  # c >= 0, so Python's % and // are BigInt's
        count += 1
        c = c // 10
    return count


def _splitString(input, char):
    pos = input.find(char)
    if pos == -1:
        return input, ""
    after = input[pos + 1:]
    if after.find(char) != -1:
        raise ValueError("InvalidNumber")  # Multiple occurences
    return input[0:pos], after


class BDCompare:
    Greater = 1
    Less = -1
    Equal = 0


class BigDenary:
    def __init__(self, n):
        # the benchmark only makes them from strings, other BigDenarys and {base, decimals}
        if isinstance(n, BigDenary):
            self.base = n.base
            self._decimals = n.decimals
        elif isinstance(n, str):
            mul, exp = extractExp(n)
            mulDec = getDecimals(mul)
            if exp > mulDec:
                self.base = int(mul.replace(".", "", 1)) * 10 ** (exp - mulDec)
                self._decimals = 0
            else:
                self.base = int(mul.replace(".", "", 1))
                self._decimals = mulDec - exp
        elif isinstance(n, dict):
            if n['decimals'] < 0:
                raise ValueError("InvalidBigDenaryRaw")
            self.base = n['base']
            self._decimals = n['decimals']
        else:
            raise TypeError("UnsupportedInput")
        self.trimTrailingZeros()

    def toString(self):
        if self.base == 0:
            return "0"
        negative = self.base < 0
        base = self.base
        if negative:
            base = base * -1
        baseStr = str(base)
        position = len(baseStr) - self._decimals
        if position < 0:
            pre = ""
            post = _strOfZeros(position * -1) + baseStr
        else:
            pre = baseStr[0:position]
            post = baseStr[position:]
        if len(pre) == 0:
            result = "0." + post
        elif len(post) == 0:
            result = pre
        else:
            result = pre + "." + post
        if negative:
            return "-" + result
        return result

    __str__ = toString

    def valueOf(self):
        return float(self.toString())

    def toFixed(self, digits):
        if not digits:
            return self.toString()
        temp = BigDenary(self)
        temp.scaleDecimalsTo(digits)
        return temp.toString()

    @property
    def decimals(self):
        return self._decimals

    def scaleDecimalsTo(self, _decimals):
        """alters the decimal places, actual underlying value does not change"""
        if _decimals > self._decimals:
            self.base = self.base * BigDenary.getDecimalMultiplier(_decimals - self._decimals)
        elif _decimals < self._decimals:
            adjust = self._decimals - _decimals
            multiplier = BigDenary.getDecimalMultiplier(adjust)
            remainder = jsrem(self.base, multiplier)
            self.base = jsdiv(self.base, multiplier)
            if bigIntAbs(remainder * 2) >= multiplier:
                if self.base >= 0:
                    self.base += 1
                else:
                    self.base -= 1
        self._decimals = _decimals

    @property
    def decimalMultiplier(self):
        return BigDenary.getDecimalMultiplier(self._decimals)

    @staticmethod
    def getDecimalMultiplier(decimals):
        return 10 ** decimals

    def trimTrailingZeros(self):
        trailingZerosCount = countTrailingZeros(self.base, self.decimals)
        if trailingZerosCount > 0:
            self.scaleDecimalsTo(self.decimals - trailingZerosCount)

    # Operations

    def plus(self, operand):
        curr = BigDenary(self)
        oper = BigDenary(operand)
        targetDecs = max(curr.decimals, oper.decimals)
        curr.scaleDecimalsTo(targetDecs)
        oper.scaleDecimalsTo(targetDecs)
        return BigDenary({'base': curr.base + oper.base, 'decimals': targetDecs})

    def minus(self, operand):
        return self.plus(BigDenary(operand).negated())

    def multipliedBy(self, operand):
        curr = BigDenary(self)
        oper = BigDenary(operand)
        targetDecs = curr.decimals + oper.decimals
        return BigDenary({'base': curr.base * oper.base, 'decimals': targetDecs})

    def dividedBy(self, operand):
        MIN_DIVIDE_DECIMALS = 20
        curr = BigDenary(self)
        oper = BigDenary(operand)
        targetDecs = max(curr.decimals * 2, oper.decimals * 2, MIN_DIVIDE_DECIMALS)
        curr.scaleDecimalsTo(targetDecs)
        return BigDenary({'base': jsdiv(curr.base, oper.base),
                          'decimals': curr.decimals - oper.decimals})

    def negated(self):
        return BigDenary({'base': self.base * -1, 'decimals': self.decimals})

    def absoluteValue(self):
        if self.base >= 0:
            return self
        return self.negated()

    # Comparisons

    def comparedTo(self, comparator):
        curr = BigDenary(self)
        comp = BigDenary(comparator)
        targetDecs = max(curr.decimals, comp.decimals)
        curr.scaleDecimalsTo(targetDecs)
        comp.scaleDecimalsTo(targetDecs)
        if curr.base > comp.base:
            return BDCompare.Greater
        elif curr.base < comp.base:
            return BDCompare.Less
        return BDCompare.Equal

    def equals(self, comparator):
        return self.comparedTo(comparator) == BDCompare.Equal

    def greaterThan(self, comparator):
        return self.comparedTo(comparator) == BDCompare.Greater

    def greaterThanOrEqualTo(self, comparator):
        return (self.comparedTo(comparator) == BDCompare.Greater or
                self.comparedTo(comparator) == BDCompare.Equal)

    def lessThan(self, comparator):
        return self.comparedTo(comparator) == BDCompare.Less

    def lessThanOrEqualTo(self, comparator):
        return (self.comparedTo(comparator) == BDCompare.Less or
                self.comparedTo(comparator) == BDCompare.Equal)


def _strOfZeros(count):
    return "0" * count


# ---- the benchmark (bigdenary-benchmark.js) ----

bd1 = BigDenary('8965168485622506189945604.1235068121348084163185216')
bd2 = BigDenary('2480986213549488579706531.6546845013548451265890628')


def bdEquals(a, b):
    return a.equals(b)


def jsObjectIs(a, b):
    return a == b


def areFirstAndLastResultsEqual(bdThunk, areEqual=bdEquals, results=None):
    firstResult = bdThunk()
    lastResult = None
    for i in range(10000):
        lastResult = bdThunk()
    results.append(lastResult)
    return areEqual(firstResult, lastResult)


def run_one_iteration():
    """(whether each op's first and last results are equal, as the JS checks; the last
    results)"""
    r = []
    ok = (areFirstAndLastResultsEqual(lambda: bd1.plus(bd2), results=r) and
          areFirstAndLastResultsEqual(lambda: bd1.minus(bd2), results=r) and
          areFirstAndLastResultsEqual(lambda: bd1.negated(), results=r) and
          areFirstAndLastResultsEqual(lambda: bd1.comparedTo(bd2), jsObjectIs, results=r) and
          areFirstAndLastResultsEqual(lambda: bd1.multipliedBy(bd2), results=r) and
          areFirstAndLastResultsEqual(lambda: bd1.dividedBy(bd2), results=r))
    return ok, [str(v) for v in r]


# From the JS run (node): the last result of each op, as strings
EXPECTED = [
    "11446154699171994769652135.7781913134896535429075844",
    "6484182272073017610239072.4688223107799632897294588",
    "-8965168485622506189945604.1235068121348084163185216",
    "1",
    "22242459414977784277756671231780478707994020113321."
    "23150840471075112427918006080333207646587562555648",
    "3.6135503037706326689001125",
]


def check(result):
    ok, strings = result
    if not ok:
        raise AssertionError("Expected all first and last results to be equal, but they aren't.")
    if strings != EXPECTED:
        raise AssertionError('bigdenary: got %r' % (strings,))


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = ('Decimal arithmetic on big integers '
                                      '(JetStream 3 bigint-bigdenary)')
    runner.bench_time_func('bigdenary', bench)
