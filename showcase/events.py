import time

time.time()


class Event:
    def __init__(self, kind, user, value):
        self.kind = kind
        self.user = user
        self.value = value

    def __bool__(self):
        return self.value != 0


class EventSource:
    # A fixed pseudo-random stream of events, so every run gives the same answer.
    def __init__(self, n, seed):
        self.n = n
        self.seed = seed

    def __iter__(self):
        return self

    def __next__(self):
        if self.n == 0:
            raise StopIteration
        self.n -= 1
        seed = (self.seed * 75 + 74) % 65537
        self.seed = seed
        return Event(seed % 4, seed % 97, seed % 21 - 10)


def wanted(event):
    return event.kind != 3 and event


def weight(event):
    return event.value * (event.kind + 1)


def busiest(events, users):
    counts = [0] * users
    for event in events:
        if event:
            counts[event.user] += 1
    return max(counts)


def run(n, days):
    check = 0
    for day in range(days):
        check += sum(map(weight, filter(wanted, EventSource(n, day + 1))))
        check += max((e.value for e in EventSource(n, day + 7) if e.kind == 1), default=0)
        check += busiest(EventSource(n, day + 13), 97)
    return check


if __name__ == "__main__":
    t1 = time.time()
    print('check %d' % run(20000, 120))
    print(time.time() - t1)
