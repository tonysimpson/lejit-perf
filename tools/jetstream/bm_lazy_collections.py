"""
A lazy-sequence library (map, filter, flat_map, chunk, flatten, take, take_while, unique,
windows ... composed with pipe) built from generators, run on nine pipelines over infinite
sequences: multiples, factorials, Fibonacci windows, Mersenne and other primes by trial
division, squares, prime factors, fizzbuzz and a binary tree's factors as letters.

Python port of JetStream 3's lazy-collections (workloads/lazy-collections), originally from
lazy-collections by Robin Malfait; licence in licenses/lazy_collections.txt. The library's
async-iterable branches, never taken here, are left out. Its JS quirks are kept: range is
inclusive (so is_prime(2) is false), strings count as not iterable, and doubling a Fibonacci
window (an array) gives NaN, which unique() keeps once, as a JS Set does.
"""

import pyperf

MIN_SAFE_INTEGER = -(2 ** 53 - 1)
MAX_SAFE_INTEGER = 2 ** 53 - 1
INFINITY = float('inf')
NAN = float('nan')
_NAN_KEY = object()


def ensure_function(value):
    return value if callable(value) else (lambda *args: value)


def pipe(*fns):
    fns = list(fns)
    f = ensure_function(fns.pop())
    for g in reversed(fns):
        f = (lambda f, g_: lambda *args: f(g_(*args)))(f, ensure_function(g))
    return f


def is_iterable(value):
    """JS's isIterable: an object with an iterator (so not a string)"""
    return not isinstance(value, str) and hasattr(value, '__iter__')


def to_number(value):
    """JS's ToNumber of a number or an array"""
    if isinstance(value, list):
        return to_number(value[0]) if len(value) == 1 else (0 if not value else NAN)
    return value


def every(predicate):
    def every_fn(data):
        if data is None:
            return False
        i = 0
        for datum in data:
            if not predicate(datum, i):
                return False
            i += 1
        return True
    return every_fn


def filter_(fn):
    def filter_fn(data):
        i = 0
        for datum in data:
            # ignore values that do not meet the criteria
            ok = fn(datum, i)
            i += 1
            if not ok:
                continue
            yield datum
    return filter_fn


def flat_map(fn):
    def flat_map_fn(data):
        i = 0
        for datum in data:
            result = fn(datum, i)
            i += 1
            if is_iterable(result):
                yield from result
            else:
                yield result
    return flat_map_fn


def reduce(fn, initial):
    def reduce_fn(data):
        if data is None:
            return None
        acc = initial
        i = 0
        for datum in data:
            acc = fn(acc, datum, i)
            i += 1
        return acc
    return reduce_fn


def map_(fn):
    def map_fn(data):
        i = 0
        for datum in data:
            yield fn(datum, i)
            i += 1
    return map_fn


def to_array():
    def to_array_fn(data):
        def push(acc, current, i):
            acc.append(current)
            return acc
        return reduce(push, [])(data)
    return to_array_fn


def slice_(begin=0, end=INFINITY):
    def slice_fn(data):
        iterator = iter(data)
        local_begin = begin
        local_end = end - local_begin
        # skip the first values
        while local_begin > 0:
            local_begin -= 1
            next(iterator)
        # then the rest until the end is reached
        for datum in iterator:
            yield datum
            local_end -= 1
            if local_end < 0:
                return
    return slice_fn


def chunk(size):
    def chunk_fn(data):
        current = []
        for datum in data:
            current.append(datum)
            if len(current) == size:
                yield current
                current = []
        # a last chunk that isn't full
        if len(current) > 0:
            yield current
    return chunk_fn


def flatten(shallow=False):
    def flatten_fn(data):
        if not is_iterable(data):
            yield data
        else:
            for datum in data:
                if shallow:
                    if is_iterable(datum):
                        yield from datum
                    else:
                        yield datum
                else:
                    yield from flatten_fn(datum)
    return flatten_fn


def clamp(value, lo=MIN_SAFE_INTEGER, hi=MAX_SAFE_INTEGER):
    return min(hi, max(lo, value))


def range_(lowerbound, upperbound, step=1):
    """lowerbound to upperbound inclusive, either way"""
    if lowerbound < upperbound:
        fixed_step = clamp(step if step > 0 else -step)
    else:
        fixed_step = clamp(-step if step > 0 else step)
    lower = clamp(lowerbound)
    upper = clamp(upperbound)
    i = lower
    if lower < upper:
        while i <= upper:
            yield i
            i += fixed_step
    else:
        while i >= upper:
            yield i
            i += fixed_step


def take(amount):
    return slice_(0, max(0, amount - 1))


def take_while(fn):
    def take_while_fn(data):
        i = 0
        for datum in data:
            if not fn(datum, i):
                return
            i += 1
            yield datum
    return take_while_fn


def unique():
    def unique_fn(data):
        seen = set()
        for datum in data:
            key = datum if datum == datum else _NAN_KEY  # NaN is one value in a JS Set
            if key not in seen:
                seen.add(key)
                yield datum
    return unique_fn


def windows(size):
    def windows_fn(data):
        result = []
        for item in data:
            result.append(item)
            if len(result) == size:
                yield result[-size:]
                result.pop(0)
        del result[:]
    return windows_fn


def natural_numbers():
    return range_(1, INFINITY)


def is_prime(n, i=0):
    return every(lambda x, i: n % x)(range_(2, n - 1))


def factors(n, i=0):
    # n % 0 is NaN in JS, so 0 counts as a factor of 0
    return filter_(lambda x, i: not (n % x) if x else True)(range_(1, n))


def powers(start, power):
    return map_(lambda x, i: x ** power)(range_(start, INFINITY))


def factorial():
    a, b = 1, 1
    while True:
        b *= a
        a += 1
        yield b


def fibonacci():
    a, b = 0, 1
    while True:
        yield a
        temp = a
        a = b
        b += temp


class BinaryTree:
    def __init__(self, value, left=None, right=None):
        self.value = value
        self.left = left
        self.right = right

    def __iter__(self):
        yield self.value
        if self.left is not None:
            yield from self.left
        if self.right is not None:
            yield from self.right


B = BinaryTree
binary_root = B(0,
                B(1,
                  B(2,
                    B(4,
                      B(6,
                        B(10)),
                      B(7,
                        B(3,
                          B(25)))),
                    B(5,
                      B(8),
                      B(9,
                        B(11,
                          B(24)))))),
                B(12,
                  B(13,
                    B(20,
                      B(15,
                        B(14,
                          B(22,
                            B(23)))),
                      B(21)),
                    B(19,
                      B(16),
                      B(18,
                        B(17))))))


def fizz(x, i):
    if not (x % 15):
        return "fizzbuzz"
    if not (x % 5):
        return "buzz"
    if not (x % 3):
        return "fizz"
    return x


def run_one_iteration():
    """the pipelines' results"""
    results = []

    example = pipe(
        range_(0, 10000000),
        filter_(lambda x, i: x % 100 == 0),
        filter_(lambda x, i: x % 4 == 0),
        filter_(lambda x, i: x % 400 == 0),
        take_while(lambda x, i: x < 1000),
        to_array(),
    )
    results.append(example())

    factorials = pipe(
        factorial(),
        chunk(3),
        flatten(),
        take(100),
        to_array(),
    )
    results.append(factorials())

    double_fibonaccis = pipe(
        fibonacci(),
        take(78),
        windows(3),
        flat_map(lambda x, i: to_number(x) * 2),  # JS's x * 2 of a 3-array: NaN
        unique(),
        to_array(),
    )
    results.append(double_fibonaccis())

    mersenne_primes = pipe(
        natural_numbers(),
        map_(lambda x, i: 2 ** (x + 1) - 1),
        filter_(is_prime),
        take(5),
        to_array(),
    )
    results.append(mersenne_primes())

    primes = pipe(
        natural_numbers(),
        filter_(is_prime),
        take(150),
        to_array(),
    )
    results.append(primes())

    powers_of_two = pipe(
        powers(1, 2),
        chunk(2),
        flatten(),
        take(100),
        to_array(),
    )
    results.append(powers_of_two())

    prime_factors = pipe(
        natural_numbers(),
        flat_map(factors),
        filter_(is_prime),
        unique(),
        take(150),
        to_array(),
    )
    results.append(prime_factors())

    fizzbuzz = pipe(
        natural_numbers(),
        map_(fizz),
        take(100),
        to_array(),
    )
    results.append(fizzbuzz())

    binary_tree = pipe(
        iter(binary_root),
        flat_map(factors),
        windows(4),
        flatten(),
        map_(lambda x, i: chr(ord("a") + x)),
        unique(),
        to_array(),
    )
    results.append(binary_tree())
    return results


def check(results):
    total_length = sum(len(r) for r in results)
    assert total_length == 635, total_length


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 lazy-collections: generator pipelines'
    runner.bench_time_func('lazy_collections', bench)
