import time

time.time()


DEFAULTS = {'timeout': 30, 'retries': 3, 'backoff': 2, 'limit': 100}


class Settings:
    # Attributes not set fall back to the defaults; only known names may be set.
    def __init__(self, **given):
        for name, value in given.items():
            setattr(self, name, value)

    def __getattr__(self, name):
        try:
            return DEFAULTS[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name, value):
        if name not in DEFAULTS:
            raise AttributeError(name)
        object.__setattr__(self, name, value)


def make_request(seed):
    s = Settings()
    if seed % 3 == 0:
        s.timeout = 5 + seed % 50
    if seed % 5 == 0:
        s.retries = seed % 7
    if seed % 11 == 0:
        s.limit = 10
    return s


def cost(s):
    # the worst-case wait of a request, in seconds
    wait = 0
    delay = s.timeout
    for attempt in range(s.retries + 1):
        wait += delay
        delay *= s.backoff
    return min(wait, s.limit * 10)


def run(n, rounds):
    check = 0
    for r in range(rounds):
        seed = r + 1
        for i in range(n):
            seed = (seed * 75 + 74) % 65537
            s = make_request(seed)
            check += cost(s)
            if hasattr(s, 'verbose'):
                check += 1
            if seed % 13 == 0:
                s.retries = 0
                del s.retries
                check += s.retries
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(20000, 60))
    print(time.time() - t1)
