import time

time.time()


class Point:
    def __init__(self, x, y):
        self.x = x
        self.y = y


class Edge:
    def __init__(self, a, b):
        self.a = a
        self.b = b

    def length2(self):
        dx = self.b.x - self.a.x
        dy = self.b.y - self.a.y
        return dx * dx + dy * dy


def make_mesh(points, edges, seed):
    # A fixed pseudo-random mesh, so every run gives the same answer.
    ps = []
    for i in range(points):
        seed = (seed * 75 + 74) % 65537
        x = seed / 65537.0
        seed = (seed * 75 + 74) % 65537
        y = seed / 65537.0
        ps.append(Point(x, y))
    es = []
    for i in range(edges):
        seed = (seed * 75 + 74) % 65537
        a = ps[seed % points]
        seed = (seed * 75 + 74) % 65537
        b = ps[seed % points]
        if a is not b:
            es.append(Edge(a, b))
    return es


def long_edges(edges, limit2):
    for e in edges:
        if e.length2() > limit2:
            yield e


def survey(edges, limit2):
    # the points the long edges touch, each counted once
    seen = set()
    total = 0.0
    for e in long_edges(edges, limit2):
        for p in (e.a, e.b):
            key = id(p)
            if key not in seen:
                seen.add(key)
                total += p.x + p.y
    return len(seen), total


def run(points, edges, meshes, surveys):
    check = 0.0
    for m in range(meshes):
        es = make_mesh(points, edges, m + 1)
        for s in range(surveys):
            count, total = survey(es, 0.05 + s * 0.01)
            check += count + total
    return check


t1 = time.time()
print('check %.6f' % run(500, 3000, 20, 200))
print(time.time() - t1)
