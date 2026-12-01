"""The hot loops smoke.py counts. Each takes n, runs n passes of its loop
and returns something that depends on every pass. LOOPS gives each one's
pass count for a measurement: big enough that the difference between two
runs is millions of instructions, small enough that a run is quick."""


# fast_class: from Tony's test (an instance made per pass by __add__, which
# should stay virtual)

class Test:
    def __init__(self, number):
        self.number = number

    def __add__(self, other):
        return Test(self.number + other.number)


def fast_class(n):
    a = Test(1)
    for i in range(n):
        a += Test(1)
    return a.number


class Point:
    def __init__(self, x, y):
        self.x = x
        self.y = y

    def norm2(self):
        return self.x * self.x + self.y * self.y


def point(n):
    """instances made and read: lejit-perf bench.py's points"""
    t = 0.0
    p = Point(1.0, 2.0)
    for i in range(n):
        q = Point(p.y, p.x + 0.5)
        t = t + q.x * q.y
        p = q
    return t


def int_arith(n):
    t = 0
    for i in range(n):
        t = (t + i * 7 - (i >> 2)) & 0xFFFFF
    return t


def float_arith(n):
    x = 0.5
    t = 0.0
    for i in range(n):
        x = x * 1.0001 + 0.25
        t = t + x * x / (x + 1.0)
        if x > 1000.0:
            x = 0.5
    return t


def listcomp(n):
    t = 0
    for k in range(n):
        xs = [i * i for i in range(20)]
        t = t + len(xs) + xs[-1]
    return t


def range_loop(n):
    t = 0
    for i in range(n):
        for j in range(0, 30, 3):
            t = t + (i ^ j)
    return t


def squares(n):
    for i in range(n):
        yield i * i


def generator(n):
    t = 0
    for k in range(n):
        t = t + sum(squares(20))
    return t


def inner():
    yield 1
    yield 2
    yield 3


def outer():
    yield from inner()
    yield from inner()


def yield_from(n):
    t = 0
    for k in range(n):
        for x in outer():
            t = t + x
    return t


def method_call(n):
    p = Point(3.0, 4.0)
    t = 0.0
    for i in range(n):
        t = t + p.norm2()
    return t


def attr_read(n):
    p = Point(3, 4)
    t = 0
    for i in range(n):
        t = t + p.x + p.y + p.x
    return t


def dict_get_set(n):
    d = {'a': 1, 'b': 2, 'c': 3}
    t = 0
    for i in range(n):
        d['a'] = d['b'] + i
        t = t + d.get('c', 0) + d['a']
    return t


def str_build(n):
    t = 0
    for i in range(n):
        s = 'ab' + str(i % 10) + 'cd'
        t = t + len(s) + (s[2] == '3')
    return t


def closure(n):
    k = 3

    def add(x):
        return x + k

    t = 0
    for i in range(n):
        t = add(t) & 0xFFFF
    return t


class Circle:
    def __init__(self, r):
        self.r = r


def isinstance_loop(n):
    items = [3, 2.5, 'abc', Circle(1.0), None, 7, b'xy', Circle(2.0)]
    t = 0.0
    for k in range(n):
        for x in items:
            if isinstance(x, int):
                t = t + x
            elif isinstance(x, float):
                t = t + x * 2.0
            elif isinstance(x, (str, bytes)):
                t = t + len(x)
            elif isinstance(x, Circle):
                t = t + x.r
    return t


def leaf(a, b):
    return a * 2 + b


def middle(a, b):
    return leaf(a, b) - leaf(b, a)


def nested_call(n):
    t = 0
    for i in range(n):
        t = (t + middle(i, 3)) & 0xFFFF
    return t


# name: (function, passes in a measured run)
LOOPS = {
    'fast_class': (fast_class, 100000),
    'point': (point, 100000),
    'int_arith': (int_arith, 200000),
    'float_arith': (float_arith, 200000),
    'listcomp': (listcomp, 20000),
    'range_loop': (range_loop, 50000),
    'generator': (generator, 20000),
    'yield_from': (yield_from, 50000),
    'method_call': (method_call, 200000),
    'attr_read': (attr_read, 200000),
    'dict_get_set': (dict_get_set, 200000),
    'str_build': (str_build, 100000),
    'closure': (closure, 200000),
    'isinstance': (isinstance_loop, 50000),
    'nested_call': (nested_call, 200000),
}
