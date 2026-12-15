"""json.dumps and json.loads of the data the template programs render (2000
orders and 150 blog posts as plain dicts and lists), as an API would send
it: variant 'dumps', 'loads' or 'both' (a round trip).

    python strwork/json_page.py [dumps|loads|both]
"""
import json
import sys
import time

from pagedata import orders, posts

ITERATIONS = 20


def plain(o):
    if isinstance(o, dict):
        return {k: plain(v) for k, v in o.items()}
    if isinstance(o, list):
        return [plain(v) for v in o]
    if hasattr(o, '__dict__'):
        return plain(vars(o))
    return o


def make(variant='both'):
    data = {'orders': plain(orders(2000)), 'posts': plain(posts(150))}
    text = json.dumps(data)

    def run():
        n = 0
        if variant in ('dumps', 'both'):
            n += len(json.dumps(data))
        if variant in ('loads', 'both'):
            n += len(json.loads(text)['orders'])
        return n
    return run


if __name__ == '__main__':
    fn = make(sys.argv[1] if len(sys.argv) > 1 else 'both')
    t1 = time.time()
    check = 0
    for _ in range(ITERATIONS):
        check = fn()
    print('check %d' % check)
    print(time.time() - t1)
