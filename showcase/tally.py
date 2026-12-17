import time

time.time()


NAMES = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel',
         'india', 'juliet', 'kilo', 'lima', 'mike', 'november', 'oscar', 'papa',
         'quebec', 'romeo', 'sierra', 'tango', 'uniform', 'victor', 'whiskey',
         'xray', 'yankee', 'zulu']
HOSTS = ['web1', 'web2', 'db1', 'db2', 'cache']


class Hit:
    def __init__(self, user, host, ms):
        self.user = user
        self.host = host
        self.ms = ms


def hits(n, seed):
    # A fixed pseudo-random access log, so every run gives the same answer.
    for i in range(n):
        seed = (seed * 75 + 74) % 65537
        user = NAMES[seed % 26]
        seed = (seed * 75 + 74) % 65537
        yield Hit(user, HOSTS[seed % 5], seed % 300)


def summarise(log):
    per_user = {}
    slowest = {}
    by_host = {}
    for hit in log:
        per_user[hit.user] = per_user.get(hit.user, 0) + 1
        worst = slowest.get(hit.host)
        if worst is None or hit.ms > worst.ms:
            slowest[hit.host] = hit
        by_host.setdefault(hit.host, []).append(hit)
    top = sorted(per_user.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    busiest = max(by_host.values(), key=len)
    return top, sum(h.ms for h in slowest.values()), len(busiest)


def run(n, days):
    check = 0
    for day in range(days):
        top, slow, busiest = summarise(hits(n, day + 1))
        check += top[0][1] + slow + busiest + len(top[2][0])
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(20000, 240))
    print(time.time() - t1)
